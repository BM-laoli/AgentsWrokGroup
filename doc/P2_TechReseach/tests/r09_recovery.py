"""R09. Real Pi, disposable projects and hard exits at persistence boundaries."""
import os
import unittest

if os.environ.get("ORBIT_LIVE") != "1":
    raise unittest.SkipTest("R09 使用已保存的真实模型，需显式设置 ORBIT_LIVE=1")

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import demo
import webapp
from orbit import engineering, queue_policy, tasks
from orbit.agent import BRIDGE
from orbit.engineering import FILE, revision
from orbit.recovery import StorageError, storage_boundary
from orbit.scheduler import JOB, Scheduler
from orbit.store import Store
from tests.live import PROFILE, SOURCE


CRASH = 73
PROJECT = Path(__file__).resolve().parents[1]
DIRECT = "只用一句话简短回答林一，不用任何工具，不用转交。"
HANDOFF = ("请你现在只给 Byte 发一条开发桌宠倒计时的任务消息，不要分工或回复林一。"
           "请明确要求 Byte 只提出一句倒计时设计建议，直接回复林一，不改文件，不用工具。")
K1 = "加入桌宠倒计时，说明你的设计建议。" + DIRECT


def command(folder, point):
    return [sys.executable, "-B", "-X", "utf8", "-m", "tests.r09_recovery", str(folder), point]


def read(path, sql, *params):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(sql, params).fetchall()


def evidence(folder, *values):
    with (folder / "trace").open("a", encoding="utf8") as f:
        print(json.dumps(values), file=f, flush=True)


def contender(folder, label):
    """Start two independent local servers behind a shared start gate."""
    path = folder / "jobs.db"
    with webapp.LocalServer((webapp.HOST, 0), webapp.Handler) as server:
        server.submit_lock = threading.Lock()
        server.root = folder / "Pet"
        server.store = Store(path, profile_path=PROFILE)
        (folder / label).write_text(str(server.server_port), encoding="ascii")
        end = monotonic() + 30
        while not (folder / "go").exists():
            if monotonic() >= end:
                raise TimeoutError("服务启动门超时")
            sleep(.02)
        try:
            server.scheduler = Scheduler(server.store, global_limit=1)
        except tasks.Conflict as exc:
            if "已有调度服务" not in str(exc):
                raise
            (folder / "busy").write_text(label, encoding="ascii")
            return

        def audit(event, args):
            if event == "subprocess.Popen" and str(BRIDGE) in args[1]:
                evidence(folder, "Pi", label)

        sys.addaudithook(audit)
        server.scheduler.start()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        end = monotonic() + 360
        while server.scheduler.active() or not (folder / "busy").exists():
            if monotonic() >= end:
                raise TimeoutError("未能完成服务竞争")
            sleep(.05)
        (folder / "winner").write_text(label, encoding="ascii")
        os._exit(CRASH)


def child(folder, point):
    """Observe real calls, never substitute decisions. Exit without __exit__."""
    path, root = folder / "jobs.db", folder / "Pet"
    store = Store(path, profile_path=PROFILE)
    if point == "volatile":
        credentials = store.credentials()
        store = Store(path)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("INSERT INTO config VALUES(1,?,?,NULL)", (credentials["base_url"], credentials["model"]))
        store._temporary = credentials["base_url"], credentials["api_key"]
        if not store.config()["has_key"]:
            raise AssertionError("未设置内存密钥")
        q = Scheduler(store)
        q.submit("K29", None, "Byte", "介绍计时。" + DIRECT, root=root)
        os._exit(CRASH)
    job = None

    def audit(event, args):
        if event == "subprocess.Popen" and str(BRIDGE) in args[1]:
            evidence(folder, "Pi", *read(path, "SELECT remaining FROM tasks WHERE id=?", job["task_id"])[0])
        if event == "os.rename" and Path(args[1]) == root / FILE:
            evidence(folder, "replace")

    def observe(frame, action, value):
        code = frame.f_code
        if point == "old" and action == "call" and code is Scheduler._deliver.__code__:
            # Preserve the actual late submission from this failed test run.
            evidence(folder, "late", frame.f_locals["to"], frame.f_locals["body"])
            os._exit(CRASH)
        if action == "call" and code is Scheduler.notify.__code__ and point == "wakeup":
            os._exit(CRASH)
        if action == "c_return" and point == "scan" and code is Scheduler.recover.__code__:
            if getattr(value, "__name__", "") == "execute" and "row" in frame.f_locals:
                evidence(folder, "scan", frame.f_locals["row"]["task_id"])
                os._exit(CRASH)
        if action != "return":
            return
        if code is tasks.append.__code__:
            event = frame.f_locals["event"]
            if event["type"] == "message" and (
                    (point == "submit" and event["agent"] == demo.USER) or
                    (point == "transfer" and event["text"].startswith("@Byte "))):
                evidence(folder, point, value)
                os._exit(CRASH)
        if code is queue_policy.take.__code__ and point == "claim" and value:
            db = frame.f_locals["db"]
            evidence(folder, point, *db.execute("SELECT task_id,state FROM runs WHERE id=?", (value,)).fetchone())
            os._exit(CRASH)
        if point == "create" and code is demo.turn_steps.__code__ and getattr(value, "__name__", "") == "create":
            os._exit(CRASH)
        if point == "replace" and code is engineering._edit.__code__ and value:
            os._exit(CRASH)
        if point == "receipt" and code.co_name == "record" and code.co_filename == demo.__file__:
            event = frame.f_locals["event"]
            if event.get("name") == "edit_file" and "revision" in event:
                os._exit(CRASH)
        if code is subprocess.run.__code__ and point in ("inflight", "stop"):
            if value and str(BRIDGE) in value.args and value.returncode == 0:
                # Pi has a real provider response, Python's pi() has not yet
                # received it. No paid child is left behind by the hard exit.
                evidence(folder, point, json.loads(value.stdout)["type"])
                if point == "stop":
                    q.stop(job["task_id"])
                os._exit(CRASH)

    sys.addaudithook(audit)
    sys.setprofile(observe)
    q = Scheduler(store, global_limit=1)
    if point == "submit":
        q.submit("K1", None, "Byte", K1, root=root)
    elif point == "pico":
        job = q.claim("Pico")
        if job:
            os._exit(CRASH)
    else:
        name = read(path, "SELECT agent FROM runs WHERE state='queued' ORDER BY trigger_seq LIMIT 1")[0][0]
        job = q.claim(name)
        if job:
            q.execute(job)
    raise AssertionError("未抵达指定崩溃点 " + point)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.folder / "Pet"
        self.root.mkdir()
        self.file = self.root / FILE
        self.path = self.folder / "jobs.db"
        self.calls = []
        self.idle = set()

        def observe(frame, action, value):
            if action == "return" and frame.f_code is Scheduler._retry_timeout.__code__:
                self.idle.add(threading.current_thread())
            if action == "call" and frame.f_code is subprocess.run.__code__:
                args = frame.f_locals["popenargs"]
                if args and str(BRIDGE) in args[0]:
                    self.calls.append(self.rows("""SELECT task_id,remaining FROM runs r
                        JOIN tasks t ON r.task_id=t.id WHERE state='running'"""))

        self.addCleanup(threading.setprofile, threading.getprofile())
        self.addCleanup(sys.setprofile, sys.getprofile())
        threading.setprofile(observe)
        sys.setprofile(observe)

    def open(self):
        return Scheduler(Store(self.path, profile_path=PROFILE), global_limit=1)

    def submit(self, key, name, text, budget=5):
        with closing(self.open()) as q:
            return q.submit(key, None, name, text, root=self.root, budget=budget)

    def rows(self, sql, *params):
        return read(self.path, sql, *params)

    def runs(self):
        return self.rows("""SELECT task_id,agent,state,generation FROM runs r
                            JOIN run_policy p ON p.run_id=r.id ORDER BY trigger_seq""")

    def events(self, kind=None):
        events = [json.loads(row[0]) for row in self.rows("SELECT payload FROM events ORDER BY seq")]
        return [e for e in events if not kind or e["type"] == kind]

    def trace(self):
        path = self.folder / "trace"
        return [json.loads(row) for row in path.read_text(encoding="utf8").splitlines()] if path.exists() else []

    def crash(self, point):
        proc = subprocess.run(command(self.folder, point), cwd=PROJECT, timeout=650)
        self.assertEqual(proc.returncode, CRASH, point)

    def drain(self, q):
        q.start()
        end = monotonic() + 420
        while q.active():
            if monotonic() >= end:
                self.fail("未排空 " + str(self.runs()))
            sleep(.08)

    def restart(self, times=1):
        for _ in range(times):
            with closing(self.open()) as q:
                self.drain(q)

    def review(self, key):
        self.restart(2)
        self.assertFalse(self.calls)
        self.assertEqual(self.runs(), [(key, "Byte", "review", 1)])
        self.assertEqual(len(self.events("error")), 1)
        self.assertIn("核对", self.events("error")[0]["message"])
        self.assertEqual(len(self.events("message")), 1)

    def test_rec_001_initial_atomicity(self):
        self.crash("submit")
        self.assertEqual(self.trace(), [["submit", 1]])
        self.assertFalse(self.events())
        self.assertFalse(self.rows("SELECT * FROM tasks"))
        self.assertFalse(self.runs())
        with closing(self.open()) as q:
            self.assertEqual(q.store.sessions(), [])
            thread = q.submit("K1", None, "Byte", K1, root=self.root, budget=2)
            self.drain(q)
        self.assertEqual(self.rows("SELECT id,thread FROM tasks"), [("K1", thread)])
        self.assertEqual(self.runs(), [("K1", "Byte", "done", 1)])
        self.assertEqual([e["agent"] for e in self.events("message")], [demo.USER, "Byte"])
        self.assertEqual(self.calls, [[("K1", 1)]])

    def test_rec_006_fifo_after_claim_rollback(self):
        for key in ("K7", "K8"):
            self.submit(key, "Byte", f"{key} 计时器的单位是什么？" + DIRECT, 2)
        before = self.rows("SELECT ready_seq FROM run_policy ORDER BY ready_seq")
        self.crash("claim")
        self.assertEqual(self.trace(), [["claim", "K7", "running"]])
        self.assertEqual(self.runs(), [(k, "Byte", "queued", 0) for k in ("K7", "K8")])
        self.assertEqual(self.rows("SELECT remaining FROM tasks"), [(2,), (2,)])
        self.assertEqual(self.rows("SELECT ready_seq FROM run_policy ORDER BY ready_seq"), before)
        self.restart()
        self.assertEqual(self.calls, [[("K7", 1)], [("K8", 1)]])
        self.assertEqual(self.runs(), [(k, "Byte", "done", 1) for k in ("K7", "K8")])

    def test_rec_007_reclaim_latest_recipient(self):
        self.file.write_bytes(SOURCE.encode())
        version = revision(self.file.read_bytes())
        self.submit("K7", "Byte", f"版本 {version} 已实现延长 5 分钟。现在只给 Pico 发一条验收消息，"
                    "写明版本号和延长 5 分钟，要求他跑套件并回复林一，不需你读写或测试。")
        with closing(self.open()) as q:
            q.execute(q.claim("Byte"))
        self.crash("pico")
        self.assertFalse(self.trace())
        self.assertEqual(self.runs(), [("K7", "Byte", "handed_off", 1), ("K7", "Pico", "running", 1)])
        self.restart()
        self.assertEqual(self.runs(), [("K7", "Byte", "handed_off", 1), ("K7", "Pico", "done", 2)])
        self.assertEqual([e["agent"] for e in self.events("message")], [demo.USER, "Byte", "Pico"])
        self.assertIn(version, self.events("message")[1]["text"])
        self.assertEqual([(e["revision"], e["exit_code"]) for e in self.events("engineering")
                          if e["name"] == "run_tests"], [(version, 0)])

    def test_rec_008_durable_debit_before_pi(self):
        self.submit("K8", "Pico", "只讨论设计，计时器的最小单位可以用秒吗？" + DIRECT, 3)
        for left in (2, 1):
            self.crash("inflight")
            self.assertEqual(self.rows("SELECT remaining FROM tasks"), [(left,)])
            self.assertEqual(len(self.events("message")), 1)
        self.restart()
        self.assertEqual(self.trace(), [["Pi", 2], ["inflight", "message"], ["Pi", 1], ["inflight", "message"]])
        self.assertEqual(self.calls, [[("K8", 0)]])
        self.assertEqual(self.runs(), [("K8", "Pico", "done", 3)])
        self.assertEqual([e["agent"] for e in self.events("message")], [demo.USER, "Pico"])

    def test_rec_009_exhaustion_is_terminal(self):
        self.submit("K9", "Atlas", "用什么单位表示时长？" + DIRECT, 1)
        self.crash("inflight")
        self.assertEqual(self.trace(), [["Pi", 0], ["inflight", "message"]])
        self.restart(3)
        self.assertFalse(self.calls)
        self.assertEqual(self.rows("SELECT remaining FROM tasks"), [(0,)])
        self.assertEqual(self.runs(), [("K9", "Atlas", "failed", 1)])
        self.assertEqual(len(self.events("error")), 1)
        self.assertIn("预算已耗尽", self.events("error")[0]["message"])

    def test_rec_010_create_before_tool(self):
        self.submit("K10", "Byte", "实际新建文件 timer.py，只写一行 seconds = 300。"
                    "这是新文件，请立即使用 write_file，不要先读取或修改其他文件。")
        self.crash("create")
        self.assertEqual([e["action"] for e in self.events("decision")], ["write_file"])
        self.assertEqual(self.rows("SELECT wrote FROM runs"), [(1,)])
        self.review("K10")
        self.assertFalse((self.root / "timer.py").exists())
        self.assertFalse(self.events("file"))

    def test_rec_011_replace_without_receipt(self):
        self.file.write_bytes(b"default_minutes = 25\n")
        before = revision(self.file.read_bytes())
        self.submit("K11", "Byte", "请实际修改 tomato_potato.py，把 default_minutes 的默认分钟数增加 5，"
                    "只改数字，不改格式。")
        self.crash("replace")
        raw = self.file.read_bytes()
        self.assertEqual(raw, b"default_minutes = 30\n")
        self.assertEqual([e["previous"] for e in self.events("write_intent")], [before])
        self.assertFalse([e for e in self.events("engineering") if e["name"] == "edit_file"])
        self.review("K11")
        self.assertEqual(self.trace().count(["replace"]), 1)
        self.assertEqual(self.file.read_bytes(), raw)
        self.assertEqual([(e["revision"], e["confirmed"]) for e in self.events("write_recovered")],
                         [(revision(raw), True)])

    def test_rec_012_receipt_before_handoff(self):
        self.file.write_bytes(b'menu_label = "V2"\n')
        self.submit("K12", "Byte", "请实际修改 tomato_potato.py 的托盘菜单，只把 menu_label 字符串中的"
                    " V2 改为 V3，修改成功后交给 Pico。")
        self.crash("receipt")
        raw = self.file.read_bytes()
        self.assertIn(b"V3", raw)
        self.review("K12")
        self.assertEqual(self.file.read_bytes(), raw)
        self.assertEqual(self.trace().count(["replace"]), 1)
        self.assertEqual([(e["path"], e["revision"]) for e in self.events("engineering")
                          if e["name"] == "edit_file"], [(FILE, revision(raw))])

    def test_rec_013_atomic_handoff(self):
        self.submit("K13", "Atlas", HANDOFF)
        self.crash("transfer")
        self.assertEqual(self.trace()[-1][0], "transfer")
        self.assertEqual(self.runs(), [("K13", "Atlas", "running", 1)])
        self.assertEqual(len(self.events()), 1)
        self.restart()
        self.assertEqual(self.runs(), [("K13", "Atlas", "handed_off", 2), ("K13", "Byte", "done", 1)])
        self.assertEqual([e["agent"] for e in self.events("message")], [demo.USER, "Atlas", "Byte"])
        self.assertTrue(self.events("message")[1]["text"].startswith("@Byte "))

    def test_rec_014_commit_before_wakeup(self):
        self.file.write_bytes(('build = "V3"\n' + SOURCE).encode())
        self.submit("K14", "Byte", "请实际编辑 tomato_potato.py，仅把 build 的 V3 改为 V4。"
                    "修改成功后直接发给 Pico，写明版本 V4，请他运行延长 5 分钟套件并向林一汇报。", 7)
        self.crash("wakeup")
        self.assertEqual(self.runs(), [("K14", "Byte", "handed_off", 1), ("K14", "Pico", "queued", 0)])
        self.assertEqual(self.rows("SELECT wrote FROM runs ORDER BY trigger_seq"), [(1,), (0,)])
        raw = self.file.read_bytes()
        self.assertIn(b"V4", raw)
        self.assertIn("V4", self.events("message")[1]["text"])
        self.restart()
        self.assertEqual(self.runs(), [("K14", "Byte", "handed_off", 1), ("K14", "Pico", "done", 1)])
        self.assertEqual(self.file.read_bytes(), raw)
        self.assertEqual([(e["revision"], e["exit_code"]) for e in self.events("engineering")
                          if e["name"] == "run_tests"], [(revision(raw), 0)])
        self.assertFalse(self.events("error"))

    def test_rec_016_stop_before_return(self):
        self.submit("K16", "Atlas", HANDOFF, 3)
        self.crash("stop")
        self.assertEqual(self.trace(), [["Pi", 2], ["stop", "message"]])
        self.assertEqual(self.runs(), [("K16", "Atlas", "stopping", 1)])
        for _ in range(2):
            with closing(self.open()) as q:
                q.stop("K16")
                self.drain(q)
        self.assertEqual(self.runs(), [("K16", "Atlas", "stopped", 1)])
        self.assertFalse(self.calls)
        self.assertEqual(len(self.events("message")), 1)
        self.assertEqual(len(self.events("error")), 1)
        self.assertIn("已停止", self.events("error")[0]["message"])

    def test_rec_017_atomic_mixed_scan(self):
        with closing(Scheduler(Store(self.path, profile_path=PROFILE), {"Byte": 3})) as q:
            for key in ("done", "failed", "running", "write", "stopping", "queued"):
                q.submit(key, None, "Byte", "一分钟有几秒？" + DIRECT, root=self.root, budget=2)
                if key == "queued":
                    continue
                job = q.claim("Byte")
                if key == "done":
                    q.execute(job)
                if key == "failed":
                    with q.tx() as db:
                        q.finish(db, job, "工程目录不可用。", "failed")
                if key == "write":
                    # Persist the same conservative write marker used by the
                    # scanner. REC-010/011 exercise actual writes separately.
                    with q.tx() as db:
                        db.execute("UPDATE runs SET wrote=1 WHERE id=?", (job["id"],))
                if key == "stopping":
                    q.stop(key)
        states = self.runs()
        self.assertEqual([r[2] for r in states], ["done", "failed", "running", "running", "stopping", "queued"])
        history = self.rows("SELECT * FROM events ORDER BY seq")
        terminal = "SELECT * FROM events WHERE task_id IN ('done','failed') ORDER BY seq"
        original = self.rows(terminal)
        self.calls.clear()
        self.crash("scan")
        self.assertEqual(self.trace(), [["scan", "running"]])
        self.assertEqual(self.runs(), states)
        self.assertEqual(self.rows("SELECT * FROM events ORDER BY seq"), history)
        self.restart(2)
        self.assertEqual(self.calls, [[("running", 1)], [("queued", 1)]])
        self.assertEqual([r[2] for r in self.runs()], ["done", "failed", "done", "review", "stopped", "done"])
        self.assertEqual(self.rows(terminal), original)
        self.assertEqual(len(self.events("error")), 3)
        self.assertEqual(sum("核对" in e["message"] for e in self.events("error")), 1)

    def test_rec_018_exclusive_service(self):
        self.submit("K18", "Byte", "一分钟有几秒？" + DIRECT, 2)
        labels = ("server1", "server2")
        procs = []
        try:
            for label in labels:
                procs.append(subprocess.Popen(command(self.folder, label), cwd=PROJECT))
            end = monotonic() + 25
            while not all((self.folder / label).exists() for label in labels):
                if monotonic() >= end or any(p.poll() is not None for p in procs):
                    self.fail("两个临时服务未全部就绪")
                sleep(.03)
            (self.folder / "go").touch()
            self.assertCountEqual([p.wait(timeout=375) for p in procs], [0, CRASH])
        finally:
            for proc in procs:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
        winner, busy = [(self.folder / name).read_text(encoding="ascii") for name in ("winner", "busy")]
        self.assertCountEqual([winner, busy], labels)
        self.assertNotEqual((self.folder / winner).read_bytes(), (self.folder / busy).read_bytes())
        self.assertEqual(self.trace(), [["Pi", winner]])
        self.assertEqual(self.runs(), [("K18", "Byte", "done", 1)])
        history = self.events()
        with webapp.make_server(0, self.path, root=self.root, profile_path=PROFILE, global_limit=1) as server:
            self.assertFalse(server.scheduler.active())
            self.assertEqual(list(server.scheduler.stream("K18")), history + [dict(type="done")])
        self.assertFalse(self.calls)

    def test_rec_019_reject_late_receipt(self):
        # Same V6 label, different real snapshots. Preserve A's actual request
        # for rework, then let B validate the corrected implementation.
        source = 'build = "V6"\n' + SOURCE
        self.file.write_bytes(source.replace("+= 300", "+= 30").encode())
        self.submit("K19", "Pico", "请用 run_tests 验收 V6 的延长 5 分钟功能。"
                    "失败直接交 Byte 返工，通过直接交 Atlas 汇总，别发给林一。", 6)
        self.crash("old")
        kind, target, body = self.trace()[-1]
        self.assertEqual((kind, target), ("late", "Byte"))
        self.assertNotEqual(self.events("engineering")[-1]["exit_code"], 0)
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            old = db.execute(JOB).fetchone()
        self.file.write_bytes(source.encode())
        with closing(self.open()) as q:
            new = q.claim("Pico")
            self.assertEqual((old["id"], old["generation"] + 1), (new["id"], new["generation"]))
            for stage in ("running", "handed_off"):
                history, runs, count = self.events(), self.runs(), len(self.calls)
                self.assertEqual(runs[0][2], stage)
                budget = self.rows("SELECT remaining FROM tasks")
                q.execute(old)
                with q.tx() as db:
                    q._deliver(db, old, target, body)
                self.assertEqual(self.events(), history)
                self.assertEqual(self.runs(), runs)
                self.assertEqual(len(self.calls), count)
                self.assertEqual(self.rows("SELECT remaining FROM tasks"), budget)
                if stage == "running":
                    q.execute(new)
        self.assertEqual(self.runs(), [("K19", "Pico", "handed_off", 2), ("K19", "Atlas", "queued", 0)])
        self.assertEqual(self.events("engineering")[-1]["exit_code"], 0)
        self.assertEqual(len(self.events("message")), 2)
        self.assertTrue(self.events("message")[-1]["text"].startswith("@Atlas "))

    def wait_idle(self, q):
        end = monotonic() + 10
        while not self.idle.issuperset(q.workers):
            if monotonic() >= end:
                self.fail("工作线程未进入等待")
            sleep(.02)

    def locked_submission(self, long):
        # Map the K24/K25 test labels to the HTTP protocol's 32 hex digits.
        key = ("25" if long else "24") * 16
        payload = dict(at="Byte", text="说明桌宠的一般启动方式。" + DIRECT, request_id=key)

        def post(body):
            with closing(HTTPConnection(*server.server_address, timeout=20)) as conn:
                conn.request("POST", "/api/submit", json.dumps(body), {"Content-Type": "application/json"})
                with conn.getresponse() as resp:
                    return resp.status, json.loads(resp.read())

        with webapp.make_server(0, self.path, root=self.root, profile_path=PROFILE, global_limit=1) as server:
            q = server.scheduler
            self.wait_idle(q)
            http = threading.Thread(target=server.serve_forever, args=(.03,), daemon=True)
            http.start()
            try:
                with ThreadPoolExecutor(1) as pool, closing(sqlite3.connect(self.path)) as blocker:
                    blocker.execute("BEGIN IMMEDIATE")
                    start = monotonic()
                    future = pool.submit(post, payload)
                    while not q._writer.locked() and monotonic() - start < 3:
                        sleep(.005)
                    self.assertTrue(q._writer.locked())
                    sleep(.2)
                    self.assertFalse(future.done())
                    if long:
                        status, error = future.result(10)
                        self.assertGreaterEqual(monotonic() - start, 5)
                        self.assertEqual(status, 503)
                        self.assertTrue(error["retryable"])
                        self.assertIn("繁忙", error["message"])
                    self.assertFalse(self.events())
                    self.assertFalse(self.rows("SELECT * FROM tasks"))
                    self.assertFalse(self.runs())
                    self.assertFalse(self.calls)
                    blocker.rollback()
                    status, receipt = post(payload) if long else future.result(10)
                    self.assertEqual((status, receipt["task_id"]), (200, key))
                    if long:
                        self.assertEqual(post(dict(at="Pico", request_id="ab"*16,
                                                   text="一分钟有几秒？" + DIRECT))[0], 200)
                self.drain(q)
            finally:
                server.shutdown()
                http.join()
        expected = [(key, "Byte", "done", 1)]
        if long:
            expected.append(("ab"*16, "Pico", "done", 1))
        self.assertEqual(self.runs(), expected)
        self.assertEqual(len(self.calls), len(expected))
        self.assertEqual(self.rows("SELECT thread FROM tasks WHERE id=?", key), [(receipt["thread"],)])
        self.assertEqual(sum(e["agent"] == demo.USER for e in self.events("message")), len(expected))

    def test_rec_024_short_write_lock(self):
        self.locked_submission(False)

    def test_rec_025_retry_http_after_busy(self):
        self.locked_submission(True)

    def test_rec_026_full_during_transfer(self):
        budget = 5
        thread = self.submit("K26", "Atlas", HANDOFF, budget=budget)
        faults = []

        class LimitedDisk(Scheduler):
            @contextmanager
            def tx(inner):
                with super().tx() as db:
                    yield db
                    if not faults and db.execute("SELECT 1 FROM runs WHERE agent='Byte'").fetchone():
                        # At the pre-commit boundary cap this connection to the
                        # current page count. SQLite itself aborts the transaction.
                        visible = self.events("message")
                        pages = db.execute("PRAGMA page_count").fetchone()[0]
                        db.execute(f"PRAGMA max_page_count={pages}")
                        try:
                            db.execute("CREATE TABLE overflow AS SELECT zeroblob(1048576) AS payload")
                        except sqlite3.Error as exc:
                            faults.append((exc.sqlite_errorcode, [e["agent"] for e in visible], len(self.calls)))
                            raise

        with closing(LimitedDisk(Store(self.path, profile_path=PROFILE), global_limit=1)) as q:
            self.drain(q)
        self.assertEqual(faults, [(sqlite3.SQLITE_FULL, [demo.USER], 1)])
        self.assertEqual(self.runs(), [("K26", "Atlas", "failed", 1)])
        self.assertEqual(len(self.events("message")), 1)
        with closing(self.open()) as q:
            with self.assertRaises(tasks.Conflict):
                q.submit("K26", None, "Atlas", HANDOFF, root=self.root, budget=budget + 1)
            self.assertEqual(q.submit("K26", None, "Atlas", HANDOFF, root=self.root, budget=budget), thread)
            self.drain(q)
            replay = list(q.stream("K26"))
        self.assertEqual([e["type"] for e in replay], ["message", "error", "done"])
        self.assertIn("重试", replay[1]["message"])
        self.assertEqual(len(self.calls), 1)

    def test_rec_027_lost_commit_ack(self):
        class LostAck(Scheduler):
            armed = False

            @contextmanager
            def tx(inner):
                with storage_boundary():
                    with super().tx() as db:
                        yield db
                    if inner.armed:
                        inner.armed = False
                        raise ConnectionError("lost acknowledgement")

        with closing(LostAck(Store(self.path, profile_path=PROFILE), global_limit=1)) as q:
            q.start()
            self.wait_idle(q)
            q.armed = True
            args = ("K27", None, "Byte", "检查桌宠主题时要看什么？" + DIRECT)
            with self.assertRaises(StorageError) as caught:
                q.submit(*args, root=self.root)
            self.assertTrue(caught.exception.retryable)
            self.assertEqual(self.runs(), [("K27", "Byte", "queued", 0)])
            self.assertFalse(self.calls)
            thread = self.rows("SELECT thread FROM tasks")[0][0]
            self.assertEqual(q.submit(*args, root=self.root), thread)
            self.drain(q)
        self.assertEqual(self.runs(), [("K27", "Byte", "done", 1)])
        self.assertEqual([e["agent"] for e in self.events("message")], [demo.USER, "Byte"])
        self.assertEqual(len(self.calls), 1)

    def test_rec_028_history_only_migration(self):
        old = Store(self.path, profile_path=PROFILE)
        for text in ("查看桌宠配置", "@Byte 覆盖桌宠配置"):
            old.append("old", dict(type="message", agent=demo.USER, text=text))
        original = self.rows("SELECT seq,thread,payload FROM events ORDER BY seq")
        self.assertEqual(self.rows("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"),
                         [("config",), ("events",)])
        self.restart(2)
        self.assertFalse(self.calls)
        self.assertFalse(self.runs())
        self.assertFalse(self.rows("SELECT * FROM tasks"))
        self.submit("K28", "Byte", "桌宠一般有哪些配置项？" + DIRECT)
        self.restart()
        self.assertEqual(self.runs(), [("K28", "Byte", "done", 1)])
        self.assertEqual(self.rows("SELECT seq,thread,payload FROM events WHERE thread='old' ORDER BY seq"), original)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_rec_029_volatile_credentials(self):
        self.crash("volatile")
        self.assertEqual(self.runs(), [("K29", "Byte", "queued", 0)])
        store = Store(self.path)
        self.assertFalse(store.config()["has_key"])
        with closing(Scheduler(store)) as q:
            self.drain(q)
            self.assertIsNone(q.active())
        self.assertFalse(self.calls)
        self.assertEqual(self.runs(), [("K29", "Byte", "failed", 1)])
        self.assertEqual(self.rows("SELECT remaining FROM tasks"), [(demo.MAX_CALLS,)])
        self.assertIn("密钥", self.events("error")[0]["message"])
        restored = Store(self.path, profile_path=PROFILE)
        self.assertFalse(restored.credentials()["api_key"].encode() in self.path.read_bytes())
        with closing(Scheduler(restored, global_limit=1)) as q:
            q.submit("again", None, "Byte", "介绍计时。" + DIRECT, root=self.root, budget=2)
            self.drain(q)
        self.assertEqual(self.calls, [[("again", 1)]])
        self.assertEqual(self.runs()[-1], ("again", "Byte", "done", 1))

    def test_rec_030_preserve_corrupt_copy(self):
        thread = self.submit("K30", "Byte", "查询桌宠主题。" + DIRECT)
        original = self.path.read_bytes()
        broken = self.folder / "damaged" / "copy.db"
        broken.parent.mkdir()
        broken.write_bytes(b"!" * 16 + original[16:])
        digest = sha256(broken.read_bytes()).digest()
        for _ in range(2):
            with self.assertRaises(StorageError) as caught:
                with webapp.make_server(0, broken, root=self.root, profile_path=PROFILE) as server:
                    server.store.events(thread)
            self.assertTrue(caught.exception.corrupt)
            self.assertFalse(caught.exception.retryable)
            self.assertIn("存储不可用", str(caught.exception))
            self.assertEqual(sha256(broken.read_bytes()).digest(), digest)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.runs(), [("K30", "Byte", "queued", 0)])
        self.assertEqual(len(Store(self.path, profile_path=PROFILE).events(thread)), 1)
        self.assertFalse(self.calls)
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == "__main__":
    entry = contender if sys.argv[2].startswith("server") else child
    entry(Path(sys.argv[1]), sys.argv[2])
