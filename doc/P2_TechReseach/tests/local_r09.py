"""R09 persistence, recovery and idempotency. Run with python -m unittest tests.local_r09."""
from contextlib import closing, contextmanager
import json
import sqlite3
from threading import Event
from unittest.mock import patch

import demo
import webapp
from orbit.engineering import FILE, revision
from orbit.recovery import StorageError, storage_boundary
from orbit.scheduler import JOB, Scheduler
from orbit.store import Store
from tests.local_r09_harness import CRASH, SENTINEL, VERSION, LocalCase, verify
from tests.local_r09_web import WebRecoveryTests
from tests.queue_harness import reply


class RecoveryTests(LocalCase):
    def test_rec_001_submit_rolls_back_before_enqueue(self):
        self.crash("submit")
        self.assertEqual(self.trace(), [["submit", 1]])
        self.assertEqual(Store(self.path).sessions(), [])
        for table in ("tasks", "events", "runs", "run_policy"):
            self.assertEqual(self.rows(f"SELECT * FROM {table}"), [])
        thread = self.submit("K1", text="加入桌宠倒计时")
        self.restart()
        self.assertEqual(self.rows("SELECT id, thread FROM tasks"), [("K1", thread)])
        self.assertEqual(self.runs(), [("K1", "Byte", "done", 1)])
        self.assertEqual(self.calls, [("Byte", "@Byte 加入桌宠倒计时")])
        self.assertEqual(self.agents(), [demo.USER, "Byte"])

    def test_rec_006_rollback_preserves_fifo_and_slots(self):
        for key in ("K7", "K8"):
            self.submit(key, text=key, budget=2)
        order = "SELECT run_id,ready_seq,overtaken FROM run_policy ORDER BY ready_seq"
        original = self.rows(order)
        self.crash("claim")
        self.assertEqual(self.trace(), [["claim", "K7"]])
        self.assertEqual(self.rows(order), original)
        self.assertEqual(self.rows("SELECT remaining FROM tasks"), [(2,), (2,)])
        self.assertEqual(self.runs(), [(key, "Byte", "queued", 0) for key in ("K7", "K8")])
        self.restart()
        self.assertEqual(self.calls, [("Byte", "@Byte K7"), ("Byte", "@Byte K8")])
        self.assertEqual(self.runs(), [(key, "Byte", "done", 1) for key in ("K7", "K8")])

    def test_rec_007_reclaim_only_latest_recipient(self):
        self.file.write_bytes(VERSION)
        version = revision(VERSION)
        self.answer = lambda name, text, obs: reply(f"验收延长 5 分钟 {version}", "Pico")
        self.submit("K7")
        with closing(self.scheduler()) as q:
            q.execute(q.claim("Byte"))
        self.crash("pico")
        self.assertEqual(self.trace(), [["pico", "Pico"]])
        self.assertEqual(self.runs()[-1], ("K7", "Pico", "running", 1))
        self.answer = lambda name, text, obs: verify(obs, "通过")
        self.restart()
        self.assertEqual(self.runs(), [("K7", "Byte", "handed_off", 1), ("K7", "Pico", "done", 2)])
        self.assertEqual(self.agents(), [demo.USER, "Byte", "Pico"])
        self.assertEqual(self.calls[1], ("Pico", f"@Pico 验收延长 5 分钟 {version}"))
        self.assertEqual([(e["exit_code"], e["revision"]) for e in self.events("engineering")], [(0, version)])

    def test_rec_008_each_attempt_spends_before_decision(self):
        self.submit("K8", "Pico", budget=3)
        for left in (2, 1):
            self.crash("inflight")
            self.assertEqual(self.rows("SELECT remaining FROM tasks"), [(left,)])
            self.assertEqual(self.agents(), [demo.USER])
        self.assertEqual([e[1] for e in self.trace() if e[0] == "inflight"], [2, 1])
        seen = []

        def answer(*args):
            seen.extend(self.rows("SELECT remaining FROM tasks"))
            return reply("最后一次")

        self.answer = answer
        self.restart()
        self.assertEqual(seen, [(0,)])
        self.assertEqual(self.runs(), [("K8", "Pico", "done", 3)])
        self.assertEqual(self.agents(), [demo.USER, "Pico"])
        self.assertEqual(self.events("message")[-1]["text"], "@林一 最后一次")

    def test_rec_009_no_retry_with_zero_budget(self):
        self.submit("K9", "Atlas", budget=1)
        self.crash("inflight")
        self.assertEqual(self.trace()[-1], ["inflight", 0])
        self.restart(3)
        self.assertFalse(self.calls)
        self.assertEqual(self.rows("SELECT remaining FROM tasks"), [(0,)])
        self.assertEqual(self.runs(), [("K9", "Atlas", "failed", 1)])
        self.assertEqual(len(self.events("error")), 1)
        self.assertIn("耗尽", self.events("error")[0]["message"])

    def review(self, key):
        self.restart(2)
        self.assertFalse(self.calls)
        self.assertEqual(self.runs(), [(key, "Byte", "review", 1)])
        self.assertEqual(len(self.events("error")), 1)
        self.assertIn("核对", self.events("error")[0]["message"])
        self.assertEqual(self.agents(), [demo.USER])

    def test_rec_010_create_intent_without_execution(self):
        self.submit("K10", text="新建 timer.py")
        self.crash("create")
        self.assertEqual([e["action"] for e in self.events("decision")], ["write_file"])
        self.assertEqual(self.rows("SELECT wrote FROM runs"), [(1,)])
        with patch.object(demo, "write_project") as tool:
            self.review("K10")
            tool.assert_not_called()
        self.assertFalse((self.root / "timer.py").exists())
        self.assertFalse(self.events("file"))

    def test_rec_011_replace_without_receipt(self):
        before, after = b"default_minutes = 25\n", b"default_minutes = 30\n"
        self.file.write_bytes(before)
        self.submit("K11", text="默认时长增加 5 分钟")
        self.crash("replace")
        self.assertEqual(self.file.read_bytes(), after)
        self.assertEqual([e["previous"] for e in self.events("write_intent")], [revision(before)])
        self.assertNotIn("edit_file", [e["name"] for e in self.events("engineering")])
        self.review("K11")
        self.assertEqual(self.file.read_bytes(), after)
        self.assertEqual(self.trace().count(["replace-file"]), 1)
        self.assertEqual([(e["confirmed"], e["revision"]) for e in self.events("write_recovered")],
                         [(True, revision(after))])

    def test_rec_012_durable_receipt_is_not_a_handoff(self):
        self.file.write_bytes(b'menu_label = "V2"\n')
        self.submit("K12", text="修改托盘菜单到 V3 后请 Pico 验收")
        self.crash("receipt")
        after = b'menu_label = "V3"\n'
        self.assertEqual(self.trace()[-1], ["receipt", revision(after)])
        self.review("K12")
        self.assertEqual(self.file.read_bytes(), after)
        self.assertEqual(self.trace().count(["replace-file"]), 1)
        receipts = [e for e in self.events("engineering") if e["name"] == "edit_file"]
        self.assertEqual([(e["path"], e["revision"]) for e in receipts], [(FILE, revision(after))])

    def test_rec_013_handoff_message_and_run_roll_back_together(self):
        self.submit("K13", "Atlas")
        self.crash("transfer")
        self.assertEqual(self.trace()[-1], ["transfer", 3])
        self.assertEqual(self.runs(), [("K13", "Atlas", "running", 1)])
        self.assertEqual(self.rows("SELECT seq FROM events"), [(1,)])
        self.answer = lambda name, text, obs: reply("开发桌宠倒计时", "Byte") if name == "Atlas" else reply("完成")
        self.restart()
        self.assertEqual(self.runs(), [("K13", "Atlas", "handed_off", 2), ("K13", "Byte", "done", 1)])
        self.assertEqual(self.agents(), [demo.USER, "Atlas", "Byte"])
        self.assertEqual(self.calls[-1], ("Byte", "@Byte 开发桌宠倒计时"))

    def test_rec_014_recover_after_committed_edit_and_handoff(self):
        self.file.write_bytes(b'build = "V3"\n' + VERSION)
        self.submit("K14", text="改为 V4 再验收")
        self.crash("wakeup")
        self.assertEqual(self.runs(), [("K14", "Byte", "handed_off", 1), ("K14", "Pico", "queued", 0)])
        self.assertEqual(self.rows("SELECT wrote FROM runs ORDER BY trigger_seq"), [(1,), (0,)])
        expected = b'build = "V4"\n' + VERSION
        self.assertEqual(self.file.read_bytes(), expected)
        self.answer = lambda name, text, obs: verify(obs, "V4 通过")
        self.restart()
        self.assertEqual(self.calls, [("Pico", "@Pico 验收 V4")] * 2)
        self.assertEqual(self.runs()[-1], ("K14", "Pico", "done", 1))
        self.assertEqual(self.agents(), [demo.USER, "Byte", "Pico"])
        self.assertEqual(self.file.read_bytes(), expected)
        self.assertEqual(self.trace().count(["replace-file"]), 1)
        self.assertFalse(self.events("error"))
        self.assertEqual([(e["revision"], e["exit_code"]) for e in self.events("engineering")
                          if e["name"] == "run_tests"], [(revision(expected), 0)])

    def test_rec_016_committed_stop_beats_recovery(self):
        self.submit("K16", "Atlas", budget=3)
        self.crash("stop")
        self.assertEqual(self.trace()[-1], ["stop", 2])
        self.assertEqual(self.runs(), [("K16", "Atlas", "stopping", 1)])
        for _ in range(2):
            with closing(self.scheduler()) as q:
                q.stop("K16")
                self.drain(q)
        self.assertEqual(self.runs(), [("K16", "Atlas", "stopped", 1)])
        self.assertFalse(self.calls)
        self.assertEqual(self.agents(), [demo.USER])
        self.assertEqual(len(self.events("error")), 1)
        self.assertIn("已停止", self.events("error")[0]["message"])

    def test_rec_017_interrupted_mixed_scan_is_atomic(self):
        with closing(self.scheduler(capacities={"Byte": 3})) as q:
            for key in ("done", "failed", "running", "writing", "stopping", "queued"):
                q.submit(key, None, "Byte", key, root=self.root)
                if key == "queued":
                    break
                job = q.claim("Byte")
                if key == "done":
                    q.execute(job)
                if key == "failed":
                    with q.tx() as db:
                        q.finish(db, job, "工程不可用", "failed")
                if key == "writing":
                    with q.tx() as db:
                        db.execute("UPDATE runs SET wrote=1 WHERE id=?", (job["id"],))
                if key == "stopping":
                    q.stop(key)
        self.calls.clear()
        states = self.runs()
        self.assertEqual([s[2] for s in states], ["done", "failed", "running", "running", "stopping", "queued"])
        terminal = "SELECT * FROM events WHERE task_id IN ('done','failed') ORDER BY seq"
        original = self.rows(terminal)
        history = self.rows("SELECT * FROM events ORDER BY seq")
        self.crash("scan")
        self.assertEqual(self.trace(), [["scan", "running"]])
        self.assertEqual(self.runs(), states)
        self.assertEqual(self.rows("SELECT * FROM events ORDER BY seq"), history)
        self.restart(2)
        self.assertEqual(self.calls, [("Byte", "@Byte running"), ("Byte", "@Byte queued")])
        self.assertEqual([s[2] for s in self.runs()], ["done", "failed", "done", "review", "stopped", "done"])
        self.assertEqual(self.rows(terminal), original)
        errors = self.events("error")
        self.assertEqual(len(errors), 3)
        self.assertEqual(sum("核对" in e["message"] for e in errors), 1)
        self.assertEqual(sum("已停止" in e["message"] for e in errors), 1)

    def test_rec_018_one_owner_across_processes_and_failover(self):
        thread = self.submit("K18")
        with self.process("server1") as (a, port_a), self.process("server2") as (b, port_b):
            self.assertNotEqual(port_a, port_b)
            (self.folder / "go").touch()
            self.assertCountEqual([a.wait(timeout=20), b.wait(timeout=20)], [0, CRASH])
        self.assertIn("已有调度服务", (self.folder / "busy").read_text(encoding="utf8"))
        self.assertEqual([e for e in self.trace() if e[0] == "call"], [["call", "Byte", "@Byte 倒计时"]])
        self.assertEqual(self.runs(), [("K18", "Byte", "done", 1)])
        q = self.serve()
        self.assertIsNone(q.active())
        with self.http("history/" + thread) as response:
            self.assertEqual(json.load(response), q.store.events(thread))
        self.assertEqual(self.agents(), [demo.USER, "Byte"])
        self.assertFalse(self.calls)

    def test_rec_019_old_attempt_and_misrouted_receipts_are_fenced(self):
        self.file.write_bytes(b"extension = 30\n")
        self.submit("K19", "Pico", "验收 V6")
        self.crash("old")
        _, to, body = self.trace()[-1]
        self.assertEqual((to, body), ("Byte", "V6 返工"))
        self.assertNotEqual(self.events("engineering")[0]["exit_code"], 0)
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            old = db.execute(JOB).fetchone()
        self.file.write_bytes(VERSION)
        self.answer = lambda name, text, obs: verify(obs, "V6 通过", "Atlas")

        def snapshot():
            return (self.runs(), self.rows("SELECT * FROM events ORDER BY seq"),
                    self.rows("SELECT remaining FROM tasks"), list(self.calls))

        with closing(self.scheduler()) as q:
            new = q.claim("Pico")
            self.assertEqual((old["id"], old["generation"] + 1), (new["id"], new["generation"]))
            for stage in ("running", "handed_off"):
                self.assertEqual(self.runs()[0][2], stage)
                before = snapshot()
                for stale in (old, dict(new, thread="other"), dict(new, filename="other.py"),
                              dict(new, root=str(self.folder)), dict(new, trigger_seq=0)):
                    q.execute(stale)
                    with q.tx() as db:
                        q._deliver(db, stale, to, body)
                    self.assertEqual(snapshot(), before)
                if stage == "running":
                    q.execute(new)
        self.assertEqual(self.runs(), [("K19", "Pico", "handed_off", 2), ("K19", "Atlas", "queued", 0)])
        self.assertEqual(self.agents(), [demo.USER, "Pico"])
        self.assertEqual(self.events("message")[-1]["text"], "@Atlas V6 通过")
        self.assertEqual([(e["generation"], e["exit_code"]) for e in self.events("engineering")], [(1, 1), (2, 0)])

    def test_rec_026_sqlite_full_before_transfer_commit(self):
        thread = self.submit("K26", "Atlas")
        self.answer = lambda *args: reply("开发倒计时", "Byte")
        faults = []

        class LimitedDisk(Scheduler):
            @contextmanager
            def tx(inner):
                with super().tx() as db:
                    yield db
                    if not faults and db.execute("SELECT 1 FROM runs WHERE agent='Byte'").fetchone():
                        pages = db.execute("PRAGMA page_count").fetchone()[0]
                        db.execute(f"PRAGMA max_page_count={pages}")
                        try:
                            db.execute("CREATE TABLE overflow AS SELECT zeroblob(1048576) AS payload")
                        except sqlite3.Error as exc:
                            faults.append((exc.sqlite_errorcode, self.agents(), list(self.calls)))
                            raise

        with closing(self.scheduler(LimitedDisk)) as q:
            self.drain(q)
        self.assertEqual(faults, [(sqlite3.SQLITE_FULL, [demo.USER], [("Atlas", "@Atlas 倒计时")])])
        with closing(self.scheduler()) as q:
            self.assertEqual(q.submit("K26", None, "Atlas", "倒计时", root=self.root, budget=5), thread)
            self.drain(q)
            replay = list(q.stream("K26"))
        self.assertEqual(self.runs(), [("K26", "Atlas", "failed", 1)])
        self.assertEqual([e["type"] for e in replay], ["message", "error", "done"])
        self.assertIn("重试", replay[1]["message"])
        self.assertEqual(len(self.calls), 1)

    def test_rec_027_lost_commit_ack_wakes_original_work(self):
        idle = Event()

        class LostAck(Scheduler):
            armed = False

            def _retry_timeout(inner, name):
                timeout = super()._retry_timeout(name)
                if name == "Byte":
                    idle.set()
                return timeout

            @contextmanager
            def tx(inner):
                with storage_boundary():
                    with super().tx() as db:
                        yield db
                        fail = inner.armed and db.execute("SELECT 1 FROM tasks WHERE id='K27'").fetchone()
                        if fail:
                            inner.armed = False
                    if fail:
                        raise ConnectionError("commit acknowledgement lost")

        with closing(self.scheduler(LostAck)) as q:
            q.start()
            self.assertTrue(idle.wait(5))
            q.armed = True
            args = ("K27", None, "Byte", "检查桌宠主题")
            with self.assertRaises(StorageError) as caught:
                q.submit(*args, root=self.root)
            self.assertTrue(caught.exception.retryable)
            self.assertEqual(self.runs(), [("K27", "Byte", "queued", 0)])
            self.assertFalse(self.calls)
            thread, = self.rows("SELECT thread FROM tasks")[0]
            self.assertEqual(q.submit(*args, root=self.root), thread)
            self.drain(q)
        self.assertEqual(self.runs(), [("K27", "Byte", "done", 1)])
        self.assertEqual(self.agents(), [demo.USER, "Byte"])
        self.assertEqual(self.calls, [("Byte", "@Byte 检查桌宠主题")])

    def test_rec_028_history_only_upgrade_never_dispatches_old_mentions(self):
        old = Store(self.path)
        for text in ("查看桌宠配置", "@Byte 覆盖桌宠配置"):
            old.append("old", dict(type="message", agent=demo.USER, text=text))
        self.assertEqual(self.rows("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"),
                         [("config",), ("events",)])
        sql = "SELECT seq,thread,payload FROM events WHERE thread='old' ORDER BY seq"
        history = self.rows(sql)
        self.restart(2)
        self.assertFalse(self.calls)
        self.assertFalse(self.runs())
        self.assertFalse(self.rows("SELECT * FROM tasks"))
        self.submit("K28", text="介绍桌宠配置")
        self.restart()
        self.assertEqual(self.rows(sql), history)
        self.assertEqual(self.calls, [("Byte", "@Byte 介绍桌宠配置")])
        self.assertEqual(self.runs(), [("K28", "Byte", "done", 1)])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_rec_029_in_memory_marker_lost_on_restart(self):
        self.crash("volatile")
        self.assertEqual(self.runs(), [("K29", "Byte", "queued", 0)])
        store = Store(self.path)
        self.assertFalse(store.config()["has_key"])
        with closing(Scheduler(store, members=self.members)) as q:
            self.drain(q)
            self.assertFalse(self.calls)
            self.assertEqual(self.runs(), [("K29", "Byte", "failed", 1)])
            self.assertEqual(self.rows("SELECT remaining FROM tasks"), [(demo.MAX_CALLS,)])
            self.assertIn("密钥", self.events("error")[0]["message"])
            with patch("orbit.store.win32crypt", None):
                store.save_config("http://127.0.0.1", "local", SENTINEL)
            q.submit("again", None, "Byte", "介绍计时", root=self.root)
            self.drain(q)
        self.assertEqual(self.calls, [("Byte", "@Byte 介绍计时")])
        self.assertEqual(self.runs()[-1], ("again", "Byte", "done", 1))
        self.assertNotIn(SENTINEL.encode(), self.path.read_bytes())

    def test_rec_030_damage_preserved_without_silent_rebuild(self):
        thread = self.submit("K30")
        original = self.path.read_bytes()
        header, dropped = self.folder / "broken.db", self.folder / "missing-events.db"
        header.write_bytes(b"!" * 16 + original[16:])
        dropped.write_bytes(original)
        with closing(sqlite3.connect(dropped)) as db, db:
            db.execute("DROP TABLE events")
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))
        for damaged in (header, dropped):
            before = damaged.read_bytes()
            for _ in range(2):
                with self.assertRaises(StorageError) as caught:
                    with webapp.make_server(0, damaged, root=self.root, members=self.members) as server:
                        server.store.events(thread)
                self.assertTrue(caught.exception.corrupt)
                self.assertFalse(caught.exception.retryable)
                self.assertIn("存储不可用", str(caught.exception))
                self.assertEqual(damaged.read_bytes(), before)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.runs(), [("K30", "Byte", "queued", 0)])
        self.assertEqual(len(Store(self.path).events(thread)), 1)
        self.assertFalse(self.calls)
        self.assertEqual(list(self.root.iterdir()), [])
