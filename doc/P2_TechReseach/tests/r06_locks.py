"""R06 host and tool cases. No model, external service or production workspace."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import asyncio
import errno
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from unittest import TestCase
from unittest.mock import patch
import _winapi

from orbit import engineering as eng, locks
from orbit.engineering import before_replace, invoke, revision
from orbit.locks import dispatch
from orbit.project import create_file, current_lease, locked_file, locked_files, mutation

READ = dict(name="read_file")
TIMER = "timer.py"
SUITE = """class Potato:
    version = 5
    def extend(self):
        if self.state == '待机': return
        self.remaining += 300
        if self.deadline is not None: self.deadline += 300
    def contextMenuEvent(self): self.extend()
""".encode()


def edit(old, new):
    return dict(name="edit_file", edits=[dict(old=old, new=new)])


class Parked(BaseException):
    pass


def suspend(ticket):
    raise Parked(ticket)


class LockTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.pool = self.enterContext(ThreadPoolExecutor(4))
        self.m = locks.manager

    def clock(self):
        self.now = 0
        self.m = locks.LockManager(lambda: self.now)
        self.enterContext(patch.object(locks, "manager", self.m))

    def at(self, second):
        self.now = second
        self.m.tick()

    def file(self, name=TIMER, data=b"v = 1\n"):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
        return path

    def wait(self, signal):
        self.assertTrue(signal.wait(8), "等待并发检查点超时")

    def gate(self):
        signal = Event()
        self.addCleanup(signal.set)
        return signal

    def request(self, run, *paths, **options):
        t = self.m.request(run, paths, **options)
        self.addCleanup(t.cancel)
        return t

    def claim(self, ticket):
        self.assertEqual(ticket.state, "ready")
        lease = self.m.claim(ticket)
        self.addCleanup(self.m.release, lease, ticket.run_id)
        return lease

    def release(self, lease):
        self.assertTrue(self.m.release(lease, lease.run_id))

    def records(self, path, state):
        return [e for e in self.m.history if e["state"] == state and locks.keys([path])[0] in e["paths"]]

    def parked(self, run, call, **options):
        with self.assertRaises(Parked) as caught, dispatch(run, suspend, **options):
            call()
        ticket = caught.exception.args[0]
        self.addCleanup(ticket.cancel)
        self.assertEqual(ticket.state, "waiting")
        return ticket

    def test_lck_003_readers_share_version_until_last_release(self):
        p = self.file("server.py", b"v = 4")
        started, done = [Event(), Event()], [self.gate(), self.gate()]
        versions = []

        def reader(i):
            with dispatch(f"R{i+1}", None), locked_file(self.root, p.name, write=False) as path:
                versions.append(revision(path.read_bytes()))
                started[i].set()
                self.wait(done[i])

        readers = [self.pool.submit(reader, i) for i in range(2)]
        for signal in started:
            self.wait(signal)
        self.assertEqual(versions, [revision(b"v = 4")] * 2)
        waiting = Event()
        writer = self.pool.submit(invoke, edit("4", "5"), self.root, versions[0],
                                  filename=p.name, on_wait=waiting.set)
        self.wait(waiting)
        done[0].set()
        readers[0].result(8)
        self.assertFalse(writer.done())
        self.assertEqual(p.read_bytes(), b"v = 4")
        done[1].set()
        readers[1].result(8)
        self.assertEqual(writer.result(8)["revision"], revision(b"v = 5"))

    def test_lck_004_partial_stage_never_reaches_test_suite(self):
        v7, v8 = [SUITE.replace(b"version = 5", b"version = " + x) for x in (b"7", b"8")]
        p = self.file(data=v7)
        half, resume, waiting = Event(), self.gate(), Event()
        original = Path.open

        @contextmanager
        def staged_open(path, mode, *args, **kwargs):
            with original(path, mode, *args, **kwargs) as stream:
                class SlowWrite:
                    def write(inner, data):
                        mid = len(data) // 2
                        stream.write(data[:mid])
                        stream.flush()
                        half.set()
                        self.wait(resume)
                        stream.write(data[mid:])

                    def close(inner):
                        stream.close()
                yield SlowWrite()

        def gated(path, mode="r", *args, **kwargs):
            opener = staged_open if path.suffix == ".tmp" and mode == "xb" else original
            return opener(path, mode, *args, **kwargs)

        with patch.object(Path, "open", gated):
            writer = self.pool.submit(invoke, edit("version = 7", "version = 8"), self.root,
                                      revision(v7), filename=TIMER)
            self.wait(half)
            reader = self.pool.submit(eng.run_snapshot, self.root, TIMER, on_wait=waiting.set)
            self.wait(waiting)
            self.assertFalse(reader.done())
            self.assertEqual(p.read_bytes(), v7)
            self.assertEqual(next(self.root.glob("*.tmp")).read_bytes(), v8[:len(v8)//2])
            resume.set()
            writer.result(8)
            report = reader.result(8)
        self.assertTrue(eng.verified(report, TIMER, revision(v8)), report)
        self.assertEqual(p.read_bytes(), v8)
        self.assertEqual(list(self.root.iterdir()), [p])

    def test_lck_005_queued_writer_precedes_ten_new_readers(self):
        p = self.file("assets.json", b"{}")
        first = self.claim(self.request("R1", p, write=False))
        writer = self.request("R2", p)
        readers = [self.request(f"R{i}", p, write=False) for i in range(3, 13)]
        self.assertTrue(all(t.state == "waiting" for t in [writer, *readers]))
        self.release(first)
        lease = self.claim(writer)
        self.assertTrue(all(t.state == "waiting" for t in readers))
        self.release(lease)
        held = [self.claim(t) for t in readers]
        self.assertTrue(all(not lease.write and t.state == "held" for t, lease in zip(readers, held)))

    def test_lck_006_wake_only_contiguous_readers(self):
        p = self.file("pet.py")
        first = self.claim(self.request("R1", p))
        a, b, c, d = queue = [self.request(f"R{i}", p, write=i == 4) for i in range(2, 6)]
        self.assertEqual([t.state for t in queue], ["waiting"] * 4)
        self.release(first)
        r2, r3 = self.claim(a), self.claim(b)
        self.release(r2)
        self.assertEqual((c.state, d.state), ("waiting", "waiting"))
        self.release(r3)
        r4 = self.claim(c)
        self.assertEqual(d.state, "waiting")
        self.release(r4)
        self.assertFalse(self.claim(d).write)

    def test_lck_007_urgent_writer_cannot_preempt_or_jump(self):
        p = self.file("server.py")
        raw = p.read_bytes()
        queued = []

        def during_commit(*_):
            for run, priority in (("R2", 0), ("R3", 100)):
                queued.append(self.request(run, p, priority=priority))
            self.assertEqual([t.state for t in queued], ["waiting", "waiting"])
            self.assertFalse(self.m.release(current_lease(), "R3"))
            self.assertEqual(p.read_bytes(), raw)

        with dispatch("R1", None), before_replace(during_commit):
            invoke(edit("1", "2"), self.root, revision(raw), filename=p.name, ttl=10)
        self.assertEqual(p.read_bytes(), b"v = 2\n")
        r2 = self.claim(queued[0])
        self.assertEqual(queued[1].state, "waiting")
        self.release(r2)
        self.claim(queued[1])
        self.assertEqual([r["priority"] for r in self.records(p, "granted")], [0, 0, 100])

    def test_lck_009_independent_project_roots(self):
        a, b = [self.file(f"{project}/src/timer.py") for project in ("stable", "lab")]
        base = revision(a.read_bytes())

        def concurrently(*_):
            with dispatch("R2", suspend), before_replace(None):
                invoke(edit("1", "202"), self.root / "lab", base, filename="src/timer.py")
            self.assertEqual(b.read_bytes(), b"v = 202\n")
            self.assertEqual(a.read_bytes(), b"v = 1\n")

        with dispatch("R1", None), before_replace(concurrently):
            invoke(edit("1", "101"), self.root / "stable", base, filename="src/timer.py")
        self.assertEqual((a.read_bytes(), b.read_bytes()), (b"v = 101\n", b"v = 202\n"))

    def test_lck_010_shared_project_records_both_groups_and_tasks(self):
        p = self.file("src/timer.py")
        name = "src/timer.py"
        call = lambda: invoke(edit("1", "2"), self.root, revision(b"v = 1\n"), filename=name)
        with dispatch("R1", None, group="研发", task="T1"), locked_file(self.root, name):
            t = self.parked("R2", call, group="修复", task="T2")
            self.assertEqual(p.read_bytes(), b"v = 1\n")
        with dispatch("R2", suspend, t):
            call()
        self.assertEqual(p.read_bytes(), b"v = 2\n")
        self.assertEqual([(e["run_id"], e["group"], e["task"]) for e in self.records(p, "granted")],
                         [("R1", "研发", "T1"), ("R2", "修复", "T2")])

    def test_lck_011_windows_aliases_conflict_or_are_denied(self):
        p = self.file("src/timer.py")
        base = revision(p.read_bytes())
        with locked_file(self.root, "src/timer.py"):
            for alias in ("SRC/TIMER.PY", "src\\timer.py"):
                t = self.parked("R2", lambda: invoke(edit("1", "2"), self.root, base, filename=alias))
                self.assertTrue(t.cancel())
            for alias in ("src/../src/timer.py", str(p)):
                with self.assertRaises(ValueError):
                    invoke(edit("1", "2"), self.root, base, filename=alias)
        self.assertEqual(p.read_bytes(), b"v = 1\n")

    def test_lck_012_junction_and_hard_link_are_denied(self):
        p = self.file("src/timer.py")
        _winapi.CreateJunction(str(p.parent), str(self.root / "alias"))
        copy = self.root / "copy.py"
        os.link(p, copy)
        self.assertTrue(copy.samefile(p))
        with dispatch("R1", None), locks.hold([p]):
            for name in ("alias/timer.py", "copy.py"):
                with dispatch("R2", suspend), self.assertRaisesRegex(ValueError, "重定向|链接"):
                    invoke(edit("1", "2"), self.root, revision(p.read_bytes()), filename=name)
                self.assertEqual((self.root / name).read_bytes(), b"v = 1\n")
            self.assertEqual(p.read_bytes(), b"v = 1\n")

    def test_lck_013_redirect_between_grant_and_commit(self):
        p = self.file("project/src/timer.py")
        other = self.file("outside/timer.py", b"external-799")
        backup = p.parent.with_name("backup")

        def redirect(*_):
            p.parent.rename(backup)
            _winapi.CreateJunction(str(other.parent), str(p.parent))

        with dispatch("R1", None), before_replace(redirect), self.assertRaisesRegex(ValueError, "重定向"):
            invoke(edit("1", "2"), self.root / "project", revision(p.read_bytes()), filename="src/timer.py")
        self.assertEqual(other.read_bytes(), b"external-799")
        self.assertEqual((backup / TIMER).read_bytes(), b"v = 1\n")
        self.assertEqual(self.records(p, "failed")[-1]["run_id"], "R1")

    def test_lck_014_concurrent_create_does_not_overwrite(self):
        folder = self.root / "tests"
        p = folder / "test_timer.py"
        opened, resume, waiting = Event(), self.gate(), Event()
        original = Path.open

        def gated(path, mode="r", *args, **kwargs):
            stream = original(path, mode, *args, **kwargs)
            if mode == "xb":
                opened.set()
                self.wait(resume)
            return stream

        with patch.object(Path, "open", gated):
            a = self.pool.submit(create_file, p.name, "A", folder)
            self.wait(opened)
            b = self.pool.submit(create_file, p.name, "B", folder, on_wait=waiting.set)
            self.wait(waiting)
            self.assertFalse(b.done() or p.exists())
            resume.set()
            a.result(8)
            with self.assertRaisesRegex(ValueError, "已存在"):
                b.result(8)
        self.assertEqual(list(folder.iterdir()), [p])
        self.assertEqual(p.read_bytes(), b"A\n")

    def test_lck_015_rename_waits_for_both_and_verifies_both(self):
        src, dst = self.file(), self.file("clock.py", b"old = 2")
        a, b = [revision(p.read_bytes()) for p in (src, dst)]
        for versions in [(b, b), (a, a)]:
            with self.assertRaisesRegex(ValueError, "重读"):
                eng.rename_file(self.root, TIMER, dst.name, *versions)
            self.assertEqual((src.read_bytes(), dst.read_bytes()), (b"v = 1\n", b"old = 2"))
        r1 = self.claim(self.request("R1", src))
        r2 = self.claim(self.request("R2", dst, write=False))
        call = lambda: eng.rename_file(self.root, TIMER, dst.name, a, b)
        t = self.parked("R3", call)
        self.assertEqual(t.paths, locks.keys([src, dst]))
        self.release(r1)
        self.assertEqual(t.state, "waiting")
        self.assertEqual((src.read_bytes(), dst.read_bytes()), (b"v = 1\n", b"old = 2"))
        self.release(r2)
        with dispatch("R3", suspend, t):
            call()
        self.assertFalse(src.exists())
        self.assertEqual(dst.read_bytes(), b"v = 1\n")

    def test_lck_016_delete_precedes_stale_patch_without_resurrection(self):
        p = self.file("animation.json", b'{"fps": 30}')
        rev = revision(p.read_bytes())
        delete = lambda: eng.delete_file(self.root, p.name, rev)
        update = lambda: invoke(edit("30", "60"), self.root, rev, filename=p.name)
        with dispatch("R1", None), locked_file(self.root, p.name, write=False):
            r2 = self.parked("R2", delete)
            r3 = self.parked("R3", update)
            self.assertEqual(p.read_bytes(), b'{"fps": 30}')
        with dispatch("R2", suspend, r2):
            delete()
        self.assertFalse(p.exists())
        with dispatch("R3", suspend, r3), self.assertRaisesRegex(ValueError, "已删除"):
            update()
        self.assertFalse(p.exists())

    def test_lck_017_reverse_multifile_order_is_atomic(self):
        paths = [self.file(name, b"") for name in ("server.py", "client.py")]
        start, queued, finish = Barrier(2), Event(), self.gate()
        order = []

        def run(run_id, files):
            start.wait(8)
            with dispatch(run_id, None), locked_files(self.root, [p.name for p in files],
                                                      on_wait=queued.set, timeout=6) as targets:
                self.assertEqual(current_lease().paths, locks.keys(paths))
                order.append(run_id)
                self.wait(finish)
                with mutation(*targets):
                    for path in targets:
                        with path.open("ab") as f:
                            f.write(run_id.encode())

        jobs = [self.pool.submit(run, "R1", paths), self.pool.submit(run, "R2", paths[::-1])]
        self.wait(queued)
        self.assertTrue(all(p.read_bytes() == b"" for p in paths))
        finish.set()
        for job in jobs:
            job.result(8)
        self.assertCountEqual(order, ["R1", "R2"])
        self.assertEqual([p.read_bytes() for p in paths], ["".join(order).encode()] * 2)

    def test_lck_018_three_way_cycle_rejects_new_edge(self):
        self.clock()
        a, b, c = [self.file(f"{name}.py") for name in "ABC"]
        owners = [self.request(f"R{i}", p) for i, p in enumerate((a, b, c), 1)]
        leases = [self.claim(t) for t in owners]
        x = self.request("R1", b, timeout=10)
        y = self.request("R2", c, timeout=10)
        self.assertEqual((x.state, y.state), ("waiting", "waiting"))
        with self.assertRaisesRegex(ValueError, "R3.*循环等待"):
            self.request("R3", a, timeout=10)
        self.assertEqual(self.records(a, "deadlock")[-1]["run_id"], "R3")
        self.assertTrue(all(t.state == "held" for t in owners))
        self.release(leases[2])
        self.release(self.claim(y))
        self.release(leases[1])
        self.release(self.claim(x))
        self.release(leases[0])
        self.at(11)
        self.assertTrue(all(t.state == "released" for t in [*owners, x, y]))
        self.assertTrue(all(p.read_bytes() == b"v = 1\n" for p in (a, b, c)))
        self.claim(self.request("R4", a, b, c))

    def test_lck_019_upgrade_conflicts_force_release_and_recheck(self):
        p = self.file("settings.json", b'{"v": 3}')
        readers, retry = Barrier(2), Barrier(2)

        def upgrade(run):
            with dispatch(run, None):
                with locked_file(self.root, p.name, write=False) as path:
                    base = revision(path.read_bytes())
                    readers.wait(8)
                    with self.assertRaisesRegex(ValueError, "无写权限"), mutation(path):
                        self.fail("读锁不能写入")
                    with self.assertRaisesRegex(ValueError, "升级冲突"):
                        invoke(edit("3", "4"), self.root, base, filename=p.name, timeout=5)
                retry.wait(8)
                try:
                    return invoke(edit("3", "4"), self.root, base, filename=p.name, timeout=5)
                except ValueError as exc:
                    self.assertIn("重读", str(exc))

        results = list(self.pool.map(upgrade, ("R1", "R2"), timeout=12))
        self.assertEqual(results.count(None), 1)
        self.assertEqual(p.read_bytes(), b'{"v": 4}')
        self.assertEqual(next(r for r in results if r)["revision"], revision(p.read_bytes()))

    def test_lck_020_batch_timeout_leaves_no_partial_holds(self):
        self.clock()
        a, b, c = [self.file(f"{name}.py") for name in "ABC"]
        first = self.request("R1", b)
        self.claim(first)
        batch = self.request("R2", a, b, c, timeout=2)
        self.assertEqual(batch.state, "waiting")
        self.assertIsNone(batch.lease)
        self.at(2.1)
        with self.assertRaises(TimeoutError):
            batch.wait()
        self.assertEqual(batch.state, "timeout")
        self.assertTrue(all(p.read_bytes() == b"v = 1\n" for p in (a, b, c)))
        with dispatch("R3", suspend), locked_files(self.root, [a.name, c.name]) as paths:
            with mutation(*paths):
                for p in paths:
                    p.write_bytes(b"v = 3")
        self.assertEqual(first.state, "held")
        self.assertEqual((a.read_bytes(), b.read_bytes(), c.read_bytes()), (b"v = 3", b"v = 1\n", b"v = 3"))

    def test_lck_021_repeated_request_has_one_grant(self):
        p = self.file()
        r1 = self.claim(self.request("R1", p))
        again = lambda: self.request("R2", p, request_id="Q2")
        q = again()
        for _ in range(2):
            self.assertIs(again(), q)
            self.assertEqual(q.state, "waiting")
        self.release(r1)
        lease = self.claim(q)
        self.assertIs(again().wait(), lease)
        self.assertEqual([r["request_id"] for r in self.records(p, "granted")].count("Q2"), 1)
        self.release(lease)
        self.claim(self.request("R3", p))

    def generation(self, path, number):
        for _ in range(number - 1):
            self.release(self.claim(self.request("previous", path)))

    def test_lck_022_foreign_and_delayed_release_cannot_unlock(self):
        p = self.file()
        self.generation(p, 7)
        old = self.claim(self.request("R1", p))
        self.assertEqual(old.generations, (7,))
        t = self.request("R2", p)
        self.assertFalse(self.m.release(old, "R2"))
        self.assertEqual(t.state, "waiting")
        self.release(old)
        current = self.claim(t)
        self.assertEqual(current.generations, (8,))
        self.assertFalse(self.m.release(old, "R1"))
        r3 = self.request("R3", p)
        self.assertEqual(r3.state, "waiting")
        self.release(current)
        self.claim(r3)

    def test_lck_023_timeout_notifies_once_and_never_grants(self):
        self.clock()
        p = self.file()
        owner = self.claim(self.request("R1", p, ttl=2))
        call = lambda: invoke(edit("1", "2"), self.root, revision(b"v = 1\n"), filename=TIMER, timeout=3)
        t = self.parked("R2", call)
        third = self.request("R3", p, timeout=30)
        signals = []
        t.arm(lambda: signals.append(t.state))
        third.arm(lambda: signals.append(third.state))
        for second in range(1, 6):
            self.at(second)
            self.assertTrue(self.m.renew(owner, "R1"))
            if second == 3:
                self.assertEqual(signals, ["timeout"])
                with self.assertRaises(TimeoutError), dispatch("R2", suspend, t):
                    call()
        self.release(owner)
        self.claim(third)
        self.assertEqual(signals, ["timeout", "ready"])
        self.assertEqual([e["run_id"] for e in self.records(p, "granted")], ["R1", "R3"])
        self.assertEqual(p.read_bytes(), b"v = 1\n")

    def test_lck_024_disk_full_releases_and_cleans_stage(self):
        p = self.file("server.py")
        raw = p.read_bytes()
        read = lambda: invoke(READ, self.root, None, filename=p.name)
        waiting = []

        def full(tmp, dest):
            self.assertEqual(dest, p)
            self.assertEqual(tmp.read_bytes(), b"v = 2\n")
            waiting.append(self.parked("R2", read))
            self.assertEqual(p.read_bytes(), raw)
            raise OSError(errno.ENOSPC, "disk full")

        with dispatch("R1", None), patch.object(os, "replace", full), self.assertRaises(OSError) as error:
            invoke(edit("1", "2"), self.root, revision(raw), filename=p.name)
        self.assertEqual(error.exception.errno, errno.ENOSPC)
        record = self.records(p, "failed")[-1]
        self.assertEqual(record["run_id"], "R1")
        self.assertIn("disk full", record["reason"])
        self.assertEqual(list(self.root.iterdir()), [p])
        self.assertEqual(p.read_bytes(), raw)
        with dispatch("R2", suspend, waiting[0]):
            obs = read()
            self.assertEqual(obs["content"], raw.decode())
            invoke(edit("1", "3"), self.root, obs["revision"], filename=p.name)
        self.assertEqual(p.read_bytes(), b"v = 3\n")

    def test_lck_025_renewed_lease_survives_initial_expiry(self):
        self.clock()
        p = self.file()
        ready = []

        def heartbeat(*_):
            nonlocal waiter
            lease = current_lease()
            self.at(2)
            waiter = self.request("R2", p)
            waiter.arm(lambda: ready.append(self.now))
            for second in (4, 8, 10, 12, 15):
                self.at(second)
                if second in (4, 8, 12):
                    self.assertTrue(self.m.renew(lease, "R1"))
                self.assertEqual(waiter.state, "waiting")
                self.assertEqual([r["run_id"] for r in self.records(p, "granted")], ["R1"])
                self.assertEqual(ready, [])

        waiter = None
        with dispatch("R1", None), before_replace(heartbeat):
            invoke(edit("1", "2"), self.root, revision(p.read_bytes()), filename=TIMER, ttl=10)
        self.assertEqual(ready, [15])
        self.claim(waiter)
        self.assertEqual(p.read_bytes(), b"v = 2\n")

    def test_lck_026_expired_worker_cannot_renew_replace_or_release(self):
        self.clock()
        p = self.file()
        self.generation(p, 20)
        raw = p.read_bytes()
        old = second = None
        holding, resume = Event(), self.gate()

        def new_worker(ticket):
            def pause_new(*_):
                self.assertEqual(current_lease().generations, (21,))
                holding.set()
                self.wait(resume)
            with dispatch("R2", suspend, ticket), before_replace(pause_new):
                return invoke(edit("1", "3"), self.root, revision(raw), filename=TIMER)

        def pause(*_):
            nonlocal old, second
            old = current_lease()
            self.assertEqual(old.generations, (20,))
            self.assertEqual(next(self.root.glob("*.tmp")).read_bytes(), b"v = 2\n")
            t = self.parked("R2", lambda: invoke(edit("1", "3"), self.root, revision(raw),
                                                 filename=TIMER, ttl=5))
            self.at(6)
            self.assertEqual(t.state, "ready")
            second = self.pool.submit(new_worker, t)
            self.wait(holding)
            self.assertFalse(self.m.renew(old, "R1"))
            self.assertEqual(p.read_bytes(), raw)

        with dispatch("R1", None), before_replace(pause), self.assertRaisesRegex(ValueError, "凭证失效"):
            invoke(edit("1", "2"), self.root, revision(raw), filename=TIMER, ttl=5)
        self.assertFalse(self.m.release(old, "R1"))
        self.assertEqual(p.read_bytes(), raw)
        self.assertEqual([t.read_bytes() for t in self.root.glob("*.tmp")], [b"v = 3\n"])
        resume.set()
        self.assertEqual(second.result(8)["previous"], revision(raw))
        self.assertEqual(list(self.root.iterdir()), [p])
        self.assertEqual(p.read_bytes(), b"v = 3\n")
        self.assertEqual(self.records(p, "granted")[-1]["generations"], (21,))

    def test_lck_029_same_size_and_timestamp_still_conflict(self):
        p = self.file(data=b"minutes = 25\n")
        obs = invoke(READ, self.root, None, filename=TIMER)
        original = p.stat()

        def external(*_):
            p.write_bytes(b"minutes = 30\n")
            os.utime(p, ns=(original.st_atime_ns, original.st_mtime_ns))
            self.assertEqual((p.stat().st_size, p.stat().st_mtime_ns), (original.st_size, original.st_mtime_ns))

        attempt = lambda: invoke(edit("25", "45"), self.root, obs["revision"], filename=TIMER)
        with before_replace(external), self.assertRaisesRegex(ValueError, "重读"):
            attempt()
        with self.assertRaisesRegex(ValueError, "重读"):
            attempt()
        self.assertEqual(p.read_bytes(), b"minutes = 30\n")
        latest = invoke(READ, self.root, None, filename=TIMER)
        self.assertNotEqual(latest["revision"], obs["revision"])

    def test_lck_030_windows_denied_delete_sharing_has_bounded_retries(self):
        p = self.file()
        raw = p.read_bytes()
        child = """
import sys, win32file
handle = win32file.CreateFile(sys.argv[1], win32file.GENERIC_READ,
    win32file.FILE_SHARE_READ | win32file.FILE_SHARE_WRITE, None, win32file.OPEN_EXISTING, 0, None)
print('held', flush=True)
sys.stdin.readline()
handle.Close()
"""
        with subprocess.Popen([sys.executable, "-B", "-X", "utf8", "-c", child, str(p)],
                              stdout=subprocess.PIPE, stdin=subprocess.PIPE) as proc:
            try:
                self.assertEqual(proc.stdout.readline(), b"held\r\n")
                with dispatch("R1", None), patch.object(os, "replace", wraps=os.replace) as replace:
                    with self.assertRaisesRegex(PermissionError, "占用"):
                        invoke(edit("1", "2"), self.root, revision(raw), filename=TIMER)
                    self.assertEqual(replace.call_count, 3)
                self.assertEqual(p.read_bytes(), raw)
                self.assertEqual(list(self.root.iterdir()), [p])
            finally:
                proc.communicate(b"\n", timeout=8)
        self.assertEqual(proc.returncode, 0)
        with dispatch("R2", suspend):
            obs = invoke(READ, self.root, None, filename=TIMER)
            self.assertEqual(obs["revision"], revision(raw))
            invoke(edit("1", "3"), self.root, obs["revision"], filename=TIMER)
        self.assertEqual(p.read_bytes(), b"v = 3\n")

    def test_lck_031_old_passing_snapshot_does_not_verify_new_revision(self):
        p = self.file(data=SUITE)
        started, resume = Event(), self.gate()
        run = subprocess.run

        def gated(*args, **kwargs):
            self.assertEqual(kwargs["input"], SUITE)
            started.set()
            self.wait(resume)
            return run(*args, **kwargs)

        with patch.object(subprocess, "run", gated):
            testing = self.pool.submit(eng.run_snapshot, self.root, TIMER)
            self.wait(started)
            with dispatch("Byte", suspend):
                update = invoke(edit("version = 5", "version = 6"), self.root, revision(SUITE), filename=TIMER)
            self.assertFalse(testing.done())
            self.assertEqual(p.read_bytes(), SUITE.replace(b"version = 5", b"version = 6"))
            resume.set()
            report = testing.result(10)
        self.assertEqual(report["exit_code"], 0, report)
        self.assertTrue(eng.verified(report, TIMER, revision(SUITE)))
        self.assertFalse(eng.verified(report, TIMER, update["revision"]))

    def test_lck_033_builtin_writer_and_managed_mcp_share_queue_and_baseline(self):
        from mcp.server.fastmcp import FastMCP
        from mcp.shared.memory import create_connected_server_and_client_session

        p = self.file("pet.py")
        raw = p.read_bytes()
        waiting = Event()
        server = FastMCP("test-project", log_level="WARNING")
        server.add_tool(eng.managed_mcp_writer(self.root, p.name, on_wait=waiting.set))

        async def replace(seen, content):
            with dispatch("Nova", None):
                async with create_connected_server_and_client_session(server) as session:
                    return await session.call_tool("replace", {"seen": seen, "content": content})

        def submit(*_):
            nonlocal pending
            pending = self.pool.submit(asyncio.run, replace(revision(raw), "v = 3\n"))
            self.wait(waiting)
            self.assertFalse(pending.done())
            self.assertEqual(p.read_bytes(), raw)

        pending = None
        with dispatch("Byte", None), before_replace(submit):
            info = invoke(edit("1", "2"), self.root, revision(raw), filename=p.name)
        rejected = pending.result(8)
        self.assertTrue(rejected.isError)
        self.assertIn("重读", rejected.content[0].text)
        self.assertEqual([e["run_id"] for e in self.records(p, "granted")], ["Byte", "Nova"])
        self.assertEqual(p.read_bytes(), b"v = 2\n")
        current = invoke(READ, self.root, None, filename=p.name)
        self.assertEqual(current["revision"], info["revision"])
        result = asyncio.run(replace(current["revision"], "v = 4\n"))
        self.assertFalse(result.isError)
        self.assertEqual(p.read_bytes(), b"v = 4\n")

    def test_dispatch_reservation_and_cancel_races(self):
        p = self.file()
        signals = []
        read = lambda: invoke(READ, self.root, None, filename=TIMER,
                              on_wait=lambda: signals.append("waiting"))
        with locked_file(self.root, TIMER):
            t = self.parked("R2", read)
            cancelled = self.parked("R3", read)
            self.assertTrue(cancelled.cancel())
            cancelled.arm(lambda: signals.append("cancelled"))
            writer = self.request("R4", p)
            writer.arm(lambda: signals.append("writer"))
        self.assertEqual(t.state, "ready")
        self.assertIsNone(t.lease)
        self.assertEqual(writer.state, "waiting")
        t.arm(lambda: (self.m.tick(), signals.append("reader")))
        t.arm(lambda: signals.append("duplicate"))
        self.assertTrue(t.cancel())
        self.assertEqual(signals, ["waiting", "waiting", "reader", "writer"])
        self.claim(writer)

    def test_idle_timer_and_late_arm(self):
        p = self.file()
        with locked_file(self.root, TIMER):
            t = self.request("timer", p, timeout=.05)
            self.wait(t.signal)
            signals = []
            t.arm(lambda: signals.append(t.state))
            t.arm(lambda: signals.append("duplicate"))
            self.assertEqual(signals, ["timeout"])
            with self.assertRaises(TimeoutError):
                t.wait()
        self.claim(self.request("next", p))
