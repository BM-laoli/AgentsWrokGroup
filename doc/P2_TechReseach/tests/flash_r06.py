"""R06 live scheduler, lock and crash recovery scenarios."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Event
from time import monotonic, sleep

from orbit.engineering import revision
from orbit.locks import dispatch, keys, manager
from orbit.project import locked_file
from orbit.room import snapshot
from orbit.scheduler import _executing
from tests.flash_audit import FlashAgent, FlashCase
from tests.live import SOURCE


CAPS = {"LCK-027": 6, "LCK-028": 3, "LCK-032": 10, "LCK-034": 2}
CHILD_CAPS = {"LCK-027": 4, "LCK-028": 4}

TIMER = "timer.py"
ORIGINAL = b"remaining = 60\nremaining += 0\nreset = 0\n"
EXTENDED = ORIGINAL.replace(b"remaining += 0", b"remaining += 300")
FINAL = EXTENDED.replace(b"reset = 0", b"reset = 1")
CHANGES = {
    "R1": "延长五分钟，只把 remaining += 0 改成 remaining += 300。",
    "R2": "只把 reset = 0 改成 reset = 1，保留最新的计时逻辑。",
}


class Writer(FlashAgent):
    def tools(self, observations):
        if _executing.get()["task_id"] == "R3":
            return [] if observations else ["write_file"]
        if not observations or "重读" in observations[-1].get("error", ""):
            return ["read_file"]
        return ["edit_file"] if observations[-1]["name"] == "read_file" else []


class Verifier(FlashAgent):
    def tools(self, observations):
        return [] if observations else ["run_tests"]


def writer(audit=None):
    return Writer("Byte", "开发", request_audit=audit, instruction=(
        "只执行最后一个任务。修改已有文件先用 read_file，再用 edit_file 最小替换，保持其他字符和换行。"
        "若版本变动提示重读，立即 read_file，按最新内容重新编辑。新建文件直接用 write_file。"
        "写成功后简短回复林一，不转交。"))


def submit_edit(q, root, key, budget):
    q.submit(key, "group", "Byte", f"{key} 读取并修改 {TIMER}，{CHANGES[key]}",
             root=root, filename=TIMER, budget=budget)


def task(request):
    return request["history"][-1]["text"].split()[1]


class LockFlashTests(FlashCase):
    def grants(self, write):
        return [e for e in manager.history if e["state"] == "granted" and e["write"] == write
                and e["paths"] == keys([self.root / TIMER])]

    def completed(self, key, count):
        self.assertEqual(self.t.state(key), "done", self.errors())
        calls = [c for c in self.calls if task(c) == key]
        self.assertEqual((len(calls), self.t.remaining(key)), (count, 0))
        obs = calls[-1]["observations"]
        self.assertEqual([c["observations"] for c in calls], [obs[:i] for i in range(count)])
        return obs

    def crash(self, case):
        path = self.root / TIMER
        path.write_bytes(ORIGINAL)
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "tests.flash_r06_child",
                               case, str(self.store.path)], cwd=Path(__file__).resolve().parents[1],
                              capture_output=True, encoding="utf8", timeout=650)
        lines = [line for line in proc.stdout.splitlines() if line.startswith("R06_CHILD ")]
        for line in lines:
            print(line, flush=True)
        self.assertEqual(proc.returncode, 42, proc.stderr[-1000:])
        self.assertEqual(len(lines), 1)
        report = json.loads(lines[0].split(" ", 1)[1])
        n = CHILD_CAPS[case]
        self.assertEqual((report["case"], report["started"], report["limit"], report["valid"],
                          report["running"], report["blocked"]), (case, n, n, n, 0, 0))
        self.assertEqual(report["tasks"], ["R1", "R1", "R2", "R2"])
        with closing(sqlite3.connect(self.store.path)) as db:
            rows = db.execute("""SELECT r.task_id,r.id,r.state,r.wrote,t.remaining,p.generation
                FROM runs r JOIN tasks t ON t.id=r.task_id JOIN run_policy p ON r.id=p.run_id
                ORDER BY r.task_id""").fetchall()
        after = case == "LCK-028"
        self.assertEqual([(k, *status) for k, _, *status in rows],
                         [("R1", "running", int(after), 3, 1), ("R2", "waiting_lock", 0, 3, 1)])
        ids = {row[0]: row[1] for row in rows}
        self.assertEqual(report["owner"], ids["R1"])
        self.assertEqual(report["waiter"], ids["R2"])
        events, _ = snapshot(self.store.path, "group")
        for key in ids:
            decisions = [e for e in events if e["type"] == "decision" and e["run_id"] == ids[key]]
            self.assertEqual([e["action"] for e in decisions], ["read_file", "edit_file"])
            receipts = [e for e in events if e["type"] == "engineering"
                        and e["call_id"] == decisions[1]["call_id"]]
            self.assertEqual([e.get("state") for e in receipts], [] if key == "R1" else ["waiting_write"])
        self.assertEqual([(e["run_id"], e["previous"], e["expected"]) for e in events
                          if e["type"] == "write_intent"],
                         [(ids["R1"], revision(ORIGINAL), revision(EXTENDED))] if after else [])
        self.assertEqual(path.read_bytes(), EXTENDED if after else ORIGINAL)
        if not after:
            # The old process can no longer renew its finite write lease.
            sleep(max(0, report["expires"] - monotonic()))
        return ids

    def recover(self, ids, order):
        self.start({"Byte": writer()}, {"Byte": 1}, manual=True)
        self.q.start()
        self.t.drain()
        self.assertEqual([task(c) for c in self.calls], [k for k in order for _ in range(3)])
        self.assertEqual(self.t.rows("""SELECT task_id,id,state,generation FROM runs
            JOIN run_policy ON run_id=id ORDER BY task_id"""),
            [(k, ids[k], "done", 2) if k in order else (k, ids[k], "review", 1) for k in ids])
        for key in order:
            read, edit = self.completed(key, 3)
            old, new = (ORIGINAL, EXTENDED) if key == "R1" else (EXTENDED, FINAL)
            self.assertEqual((read["name"], read["content"], read["revision"]),
                             ("read_file", old.decode(), revision(old)))
            self.assertEqual((edit["name"], edit["previous"], edit["revision"]),
                             ("edit_file", revision(old), revision(new)))
        self.assertEqual([(e["task"], e["run_id"]) for e in self.grants(True)],
                         [(k, ids[k]) for k in order])
        self.assertEqual((self.root / TIMER).read_bytes(), FINAL)

    def test_lck_027_crash_before_write_reacquires_without_orphan(self):
        ids = self.crash("LCK-027")
        self.recover(ids, ["R1", "R2"])
        self.assertFalse(any(e["type"] == "write_recovered" for e in self.t.events()))

    def test_lck_028_crash_after_replace_reconciles_without_replay(self):
        ids = self.crash("LCK-028")
        self.recover(ids, ["R2"])
        events = self.t.events()
        receipt, = [e for e in events if e["type"] == "write_recovered"]
        self.assertTrue(receipt["confirmed"])
        self.assertEqual((receipt["run_id"], receipt["path"], receipt["revision"], receipt["expected"]),
                         (ids["R1"], TIMER, revision(EXTENDED), revision(EXTENDED)))
        self.assertEqual(sum(e["type"] == "write_intent" and e["task_id"] == "R1" for e in events), 1)
        self.assertLess(receipt["seq"], max(e["seq"] for e in events if e.get("action") == "read_file"))

    def test_lck_032_parked_writers_keep_fifo_and_reacquire_slots(self):
        path = self.root / TIMER
        path.write_bytes(ORIGINAL)
        # Hold the real first edits, then the two final messages occupying Byte's slots.
        gates = {pair: (Event(), Event()) for pair in (("R1", 1), ("R2", 1), ("R3", 1), ("R1", 2))}

        def pause(request):
            pair = (task(request), len(request["observations"]))
            if pair in gates:
                arrived, release = gates[pair]
                arrived.set()
                if not release.wait(1200):
                    raise TimeoutError(f"{pair} 等待放行超时")

        def reached(key, step):
            arrived, release = gates[key, step]
            self.t.wait(lambda: arrived.is_set() or self.t.state(key) not in ("queued", "running", "waiting_lock"),
                        f"{key} 第 {step + 1} 次决策", 540)
            self.assertTrue(arrived.is_set(), self.errors())
            return release

        q = self.start({"Byte": writer(pause)}, {"Byte": 2}, global_limit=2, manual=True)
        for _, release in gates.values():
            self.addCleanup(release.set)
        with q.tx() as db:
            db.execute("CREATE TABLE claims(task, busy)")
            db.execute("""CREATE TRIGGER slots AFTER UPDATE OF state ON runs WHEN new.state='running'
                BEGIN INSERT INTO claims SELECT new.task_id,count(*) FROM runs
                WHERE state IN ('running','stopping'); END""")
        for key, budget in (("R1", 3), ("R2", 5)):
            submit_edit(q, self.root, key, budget)
        q.start()
        ready = {k: reached(k, 1) for k in CHANGES}
        with dispatch("Nova", None), locked_file(self.root, TIMER):
            for key, release in ready.items():
                release.set()
                self.t.until_waiting(key)
                (run_id,), = self.t.rows("SELECT id FROM runs WHERE task_id=?", key)
                self.assertTrue(manager.blocking_paths(run_id, "Nova"))
            self.t.submit("R3", "Byte", "R3 请用 write_file 在工程根目录新建 tray.py，内容仅为 tray = 1。", 2)
            finish_tray = reached("R3", 1)
            self.assertEqual((self.root / "tray.py").read_bytes(), b"tray = 1\n")
            self.assertEqual([self.t.state(k) for k in ("R1", "R2", "R3")],
                             ["waiting_lock", "waiting_lock", "running"])
            self.assertEqual(path.read_bytes(), ORIGINAL)
        finish_first = reached("R1", 2)
        self.assertEqual([self.t.state(k) for k in ("R1", "R2", "R3")], ["running", "queued", "running"])
        self.assertEqual(sum(task(c) == "R2" for c in self.calls), 2)
        self.assertEqual(path.read_bytes(), EXTENDED)
        finish_first.set()
        self.t.wait(lambda: self.t.state("R2") not in ("queued", "running", "waiting_lock"), "R2 重读提交", 800)
        self.assertEqual(self.t.state("R3"), "running")
        finish_tray.set()
        self.t.drain()
        first, written = self.completed("R1", 3)
        old, denied, fresh, merged = self.completed("R2", 5)
        created, = self.completed("R3", 2)
        self.assertEqual((created["name"], created["path"]), ("write_file", "tray.py"))
        self.assertEqual((first["revision"], old["revision"]), (revision(ORIGINAL),) * 2)
        self.assertIn("重读", denied["error"])
        self.assertEqual([(e["task_id"], e["call_id"]) for e in self.t.events()
                          if e.get("state") == "waiting_write"],
                         [("R1", written["call_id"]), ("R2", denied["call_id"])])
        self.assertEqual((written["revision"], fresh["revision"], merged["previous"]), (revision(EXTENDED),) * 3)
        self.assertEqual((merged["revision"], path.read_bytes()), (revision(FINAL), FINAL))
        self.assertEqual([e["task"] for e in self.grants(True)], [None, "R1", "R2", "R2"])
        self.assertEqual(self.t.rows("SELECT task,busy FROM claims ORDER BY rowid"),
                         [("R1", 1), ("R2", 2), ("R3", 1), ("R1", 2), ("R2", 2)])

    def test_lck_034_pico_wait_does_not_charge_or_duplicate_read(self):
        path = self.root / TIMER
        path.write_bytes(SOURCE.encode())
        pico = Verifier("Pico", "验收", instruction="实际执行一次 run_tests，收到结果后直接回复林一，不转交。")
        q = self.start({"Pico": pico}, {"Pico": 1})
        with dispatch("Byte", None), locked_file(self.root, TIMER):
            q.submit("R1", "group", "Pico", "R1 现在对 timer.py 运行延长五分钟验收套件并报告结果。",
                     root=self.root, filename=TIMER, budget=5)
            self.t.until_waiting("R1")
            (run_id,), = self.t.rows("SELECT id FROM runs")
            self.assertTrue(manager.blocking_paths(run_id, "Byte"))
            end = monotonic() + 30
            while True:
                events, active = snapshot(self.store.path, "group")
                self.assertEqual([(a["run_id"], a["state"], a["lock_path"]) for a in active],
                                 [(run_id, "waiting_lock", TIMER)])
                self.assertEqual(sum(e.get("state") == "waiting_read" for e in events), 1)
                self.assertEqual((q.active("group"), self.t.remaining("R1"), len(self.calls)), ("R1", 4, 1))
                if monotonic() >= end:
                    break
                sleep(min(.5, max(0, end - monotonic())))
        self.t.drain()
        self.assertEqual((self.t.state("R1"), self.t.remaining("R1")), ("done", 3), self.errors())
        self.assertEqual([task(c) for c in self.calls], ["R1", "R1"])
        self.assertEqual(self.calls[0]["observations"], [])
        report, = self.calls[1]["observations"]
        self.assertEqual((report["name"], report["run_id"], report["revision"], report["exit_code"]),
                         ("run_tests", run_id, revision(path.read_bytes()), 0))
        self.assertTrue(report["complete"])
        self.assertEqual([e["run_id"] for e in self.grants(False)], [run_id])
        self.assertEqual([(e["type"], e["call_id"], e["run_id"]) for e in self.t.events() if "call_id" in e],
                         [(kind, report["call_id"], run_id) for kind in ("decision", "engineering", "engineering")])
