"""Shared filesystem races, injected process exits and the two-page DOM observer."""
import os
from contextlib import closing
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import threading
from threading import Event, Thread
from time import sleep
from uuid import uuid4

import demo
import webapp
from orbit import engineering, project
from orbit.engineering import revision
from orbit.locks import Lease, keys, manager
from orbit.room import snapshot
from orbit.scheduler import Scheduler


TIMER = "timer.py"
V1 = b"pause = 0\nreset = 0\n"
V2 = b"pause = 1\nreset = 0\n"
V3 = b"pause = 1\nreset = 1\n"
EXIT = 73
CHECK = "请现在调用 run_tests 执行延长 5 分钟套件，将实测结果直接回复林一，不转交。"


def edit(field):
    return (f"请实际修改宿主绑定的已有文件，仅把 {field} = 0 改成 {field} = 1，不改空格、换行和其他行。"
            "先 read_file 再 edit_file。若版本已变化，重新 read_file 后合并修改。成功后直接回复林一，不转交。")


def wait(gate):
    if not gate.wait(180):
        raise AssertionError("未抵达同步点")


class Pair:
    """Let the second reader finish deciding its v1 edit before the first writer commits."""
    def __init__(self):
        self.second = Event()
        self.held = Event()
        self.commit = Event()
        self.requests = []

    def audit(self, request):
        self.requests.append(request)
        if len(request["observations"]) == 1:
            if "reset = 0" in request["history"][-1]["text"]:
                self.second.set()
                wait(self.held)
            else:
                wait(self.second)

    def hold(self, frame, action, value):
        if (action == "call" and frame.f_code is engineering._edit.__code__
                and frame.f_locals["path"].name == TIMER and not self.held.is_set()):
            self.held.set()
            wait(self.commit)


def developer(member, audit=None):
    return member("Byte", "开发，工具均操作当前宿主绑定的目标文件", request_audit=audit)


class RecoveryCases:
    def park_writer(self, pair):
        self.addCleanup(threading.setprofile, threading.getprofile())
        threading.setprofile(pair.hold)
        self.addCleanup(pair.commit.set)
        self.addCleanup(pair.held.set)
        self.addCleanup(pair.second.set)

    def states(self, **expected):
        rows = self.t.rows("SELECT task_id,state FROM runs")
        self.assertEqual(len(rows), len(expected))
        self.assertEqual(dict(rows), expected)

    def receipts(self, key, kind="engineering", thread="group"):
        return [e for e in self.t.events(thread) if e["task_id"] == key and e["type"] == kind]

    def test_e2e_001_three_slots_and_stale_writer(self):
        pair = Pair()
        gates = {field: (Event(), Event()) for field in ("tray", "log", "theme")}

        def audit(request):
            text = request["history"][-1]["text"]
            for field, (entered, release) in gates.items():
                if field + " = 0" in text:
                    entered.set()
                    wait(release)
                    return
            pair.audit(request)

        q = self.start({"Byte": developer(self.member, audit)}, {"Byte": 3}, manual=True, global_limit=3)
        self.park_writer(pair)
        (self.root / TIMER).write_bytes(V1)
        for name, (_, release) in gates.items():
            self.addCleanup(release.set)
            (self.root / (name + ".py")).write_bytes(f"{name} = 0\n".encode())
        for i, field in enumerate(("pause", "reset", *gates), 1):
            q.submit(f"T{i}", "group", "Byte", edit(field), root=self.root, budget=7,
                     filename=TIMER if i <= 2 else field + ".py")
        # Observe every state transition, including changes between samples.
        with q.tx() as db:
            db.execute("CREATE TABLE transitions(task, state, busy, total, distinct_tasks)")
            db.execute("""CREATE TRIGGER record_state AFTER UPDATE OF state ON runs BEGIN
                INSERT INTO transitions SELECT NEW.task_id, NEW.state, sum(state IN ('running','stopping')),
                count(*), count(DISTINCT task_id) FROM runs; END""")
        q.start()
        wait(gates["tray"][0])
        wait(gates["log"][0])
        self.states(T1="running", T2="waiting_lock", T3="running", T4="running", T5="queued")
        self.assertFalse(gates["theme"][0].is_set())
        self.assertEqual((self.root / TIMER).read_bytes(), V1)
        gates["log"][1].set()
        wait(gates["theme"][0])
        self.states(T1="running", T2="waiting_lock", T3="running", T4="done", T5="running")
        pair.commit.set()
        self.t.wait(lambda: self.t.state("T2") in ("done", "failed", "review"), "T2 重读合并")
        self.states(T1="done", T2="done", T3="running", T4="done", T5="running")
        for _, gate in gates.values():
            gate.set()
        self.t.drain()
        self.states(**{f"T{i}": "done" for i in range(1, 6)})
        self.assertEqual(self.t.rows("SELECT task FROM transitions WHERE state='running' ORDER BY rowid"),
                         [(f"T{i}",) for i in (1, 2, 3, 4, 5, 2)])
        self.assertEqual(self.t.rows("""SELECT * FROM transitions WHERE total<>5 OR distinct_tasks<>5
            OR busy>3 OR state NOT IN ('queued','running','waiting_lock','done')"""), [])
        self.assertEqual(self.t.rows("SELECT state FROM transitions WHERE task='T2' ORDER BY rowid"),
                         [(s,) for s in ("running", "waiting_lock", "queued", "running", "done")])
        first, second = self.receipts("T1"), self.receipts("T2")
        self.assertEqual([e.get("revision") for e in first], [revision(V1), revision(V2)])
        self.assertEqual([e.get("revision") for e in second],
                         [revision(V1), None, None, revision(V2), revision(V3)])
        self.assertEqual(second[1]["state"], "waiting_write")
        self.assertEqual(second[1]["call_id"], second[2]["call_id"])
        self.assertIn("重读", second[2]["error"])
        self.assertEqual(second[-1]["previous"], revision(V2))
        self.assertEqual((self.root / TIMER).read_bytes(), V3)
        for name in gates:
            self.assertEqual((self.root / (name + ".py")).read_bytes(), f"{name} = 1\n".encode())
        self.assertEqual([(h["task"], h["state"]) for h in manager.history
                          if h["paths"] == keys([self.root / TIMER]) and h.get("write")],
                         [(task, state) for task in ("T1", "T2", "T2") for state in ("granted", "released")])

    def test_e2e_009_cancel_waiter_tree(self):
        pair = Pair()
        q = self.start({"Byte": developer(self.member, pair.audit), "Nova": developer(self.member, pair.audit),
                        "Pico": self.member("Pico", "测试")}, manual=True)
        self.bind()
        self.park_writer(pair)
        path = self.root / TIMER
        path.write_bytes(V1 + self.source.encode())
        q.submit("A", "group", "Byte", edit("pause"), root=self.root, filename=TIMER)
        tree = q.collaboration.plan("root-B", "group", "修改重置开关后复核", [
            dict(node_id="B", agent_id="Nova", prompt=edit("reset")),
            dict(node_id="verify", agent_id="Pico", depends_on=["B"], prompt=CHECK)], root=self.root)
        b = tree["jobs"][0]["task_id"]
        # Plan submissions have no filename argument. Bind B before any claim.
        with q.tx() as db:
            db.execute("INSERT INTO task_targets(task_id,filename) VALUES(?,?)", (b, TIMER))
        q.start()
        self.t.until_waiting(b)
        self.assertEqual(self.receipts(b)[-1]["state"], "waiting_write")
        q.submit("C", "group", "Pico", CHECK, root=self.root, filename=TIMER)
        self.t.until_waiting("C")
        self.assertEqual(self.receipts("C")[-1]["state"], "waiting_read")
        self.states(A="running", C="waiting_lock", **{b: "waiting_lock"})
        run = self.receipts(b)[-1]["run_id"]
        q.stop("root-B")
        self.states(A="running", C="waiting_lock", **{b: "stopped"})
        self.assertEqual([h["state"] for h in manager.history if h["run_id"] == run], ["granted", "released", "cancelled"])
        self.assertEqual(q.collaboration.describe("root-B")["graph"]["state"], "cancelled")
        before = self.t.remaining(b)
        pair.commit.set()
        self.t.wait(lambda: self.t.state("C") != "waiting_lock", "C 获得读锁")
        q.lock_ready(run)
        self.t.drain()
        self.states(A="done", C="done", **{b: "stopped"})
        self.assertEqual(self.t.remaining(b), before)
        self.assertFalse(self.receipts(b, "write_intent"))
        self.assertEqual(len(q.collaboration.describe("root-B")["jobs"]), 1)
        self.assertEqual(path.read_bytes(), V2 + self.source.encode())
        test_wait, tested = self.receipts("C")
        self.assertEqual(test_wait["call_id"], tested["call_id"])
        self.assertEqual((tested["path"], tested["revision"], tested["exit_code"]),
                         (TIMER, revision(path.read_bytes()), 0))
        self.assertEqual(tested["revision"], self.receipts("A")[-1]["revision"])


    def test_e2e_006_cross_room_replace_crash(self):
        path = self.root / TIMER
        path.write_bytes(V1)
        requests = []
        members = {"Byte": developer(self.member), "Nova": developer(self.member, requests.append)}
        with closing(Scheduler(self.store, members=members)) as seed:
            self.t = self.trial(seed, self.root)
            for thread, name in (("G1", "Byte"), ("G2", "Nova")):
                seed.collaboration.configure(thread, self.root, {name: name})
            seed.submit("private-A", "G1", "Byte", "私单号 RED-287。" + edit("pause"),
                        root=self.root, filename=TIMER, budget=6)
            seed.submit("N", "G2", "Nova", "私单号 BLUE-492。" + edit("reset"),
                        root=self.root, filename=TIMER, budget=6)
        self.crash(crash_after_replace)
        self.states(**{"private-A": "running", "N": "waiting_lock"})
        self.assertEqual(path.read_bytes(), V2)
        before = path.stat()
        first = self.receipts("private-A", "write_intent", "G1")
        self.assertEqual([(e["path"], e["previous"], e["expected"]) for e in first],
                         [(TIMER, revision(V1), revision(V2))])
        self.assertEqual([e["name"] for e in self.receipts("private-A", thread="G1")], ["read_file"])
        read, waiting = self.receipts("N", thread="G2")
        self.assertEqual((read["revision"], waiting["state"]), (revision(V1), "waiting_write"))
        token = json.loads((self.root / "lease.json").read_text(encoding="utf8"))
        old = Lease(token["run_id"], tuple(token["paths"]), token["write"], tuple(token["generations"]))
        self.assertEqual((old.run_id, old.paths, old.write), (first[0]["run_id"], keys([path]), True))

        q = self.start(members, manual=True)
        self.states(**{"private-A": "review", "N": "queued"})
        recovery, = self.receipts("private-A", "write_recovered", "G1")
        self.assertEqual((recovery["path"], recovery["confirmed"], recovery["expected"], recovery["revision"]),
                         (TIMER, True, revision(V2), revision(V2)))
        self.assertEqual((path.stat().st_ino, path.stat().st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        q.start()
        self.t.drain()
        self.states(**{"private-A": "review", "N": "done"})
        self.assertEqual(self.t.remaining("private-A"), 4)
        self.assertEqual(self.t.remaining("N"), 1)
        self.assertEqual([e.get("revision") for e in self.receipts("N", thread="G2")],
                         [revision(V1), None, revision(V2), revision(V3)])
        merged, = self.receipts("N", "write_intent", "G2")
        self.assertLess(recovery["seq"], merged["seq"])
        self.assertEqual((merged["previous"], merged["expected"]), (revision(V2), revision(V3)))
        self.assertEqual(path.read_bytes(), V3)
        with self.assertRaisesRegex(ValueError, "凭证失效"):
            with manager.fence(old, old.run_id, [path]):
                path.write_bytes(V2)
        self.assertEqual(path.read_bytes(), V3)
        self.assertEqual(len(requests), 3)
        self.assertEqual(requests[1]["observations"][0]["content"].encode(), V2)
        public = str((requests, self.t.events("G2")))
        for private in ("RED-287", "private-A", old.run_id, "write_recovered"):
            self.assertNotIn(private, public)
        self.assertNotIn("BLUE-492", str(self.t.events("G1")))

    def test_e2e_007_three_slots_restart_twice(self):
        (self.root / "read.py").write_bytes(b"minutes = 25\n")
        (self.root / TIMER).write_bytes(V1)
        (self.root / demo.FILE).write_bytes(self.source.encode())
        members = {"Byte": developer(self.member), "Pico": self.member("Pico", "验收")}
        with closing(Scheduler(self.store, {"Byte": 3}, members=members)) as seed:
            self.t = self.trial(seed, self.root)
            for key, filename, prompt, budget in [
                ("A", "read.py", "请调用 read_file 读取当前文件，直接告诉林一 minutes 的值。不要修改。", 3),
                ("B", TIMER, edit("pause"), 5),
                ("C", demo.FILE, "开发已完成。请你现在只给 Pico 发一条验收任务消息，要求他" + CHECK
                 + "你自己不要使用工具或回复林一。", 4),
                ("D", "tray.py", "托盘按钮有什么用？一句话直接答林一，不调工具，不交接。", 2),
                ("E", "theme.py", "深色主题有什么用？一句话直接答林一，不调工具，不交接。", 2),
            ]:
                seed.submit(key, "group", "Byte", prompt, root=self.root, budget=budget, filename=filename)
        self.crash(crash_three_slots)

        def runs():
            return self.t.rows("""SELECT task_id,agent,state,generation,remaining FROM runs r
                JOIN run_policy p ON p.run_id=r.id JOIN tasks t ON t.id=r.task_id ORDER BY trigger_seq""")

        initial = [("A", "Byte", "running", 1, 2), ("B", "Byte", "running", 1, 3),
                   ("C", "Byte", "handed_off", 1, 3), ("D", "Byte", "queued", 0, 2),
                   ("E", "Byte", "queued", 0, 2), ("C", "Pico", "queued", 0, 3)]
        self.assertEqual(runs(), initial)
        self.assertEqual([e["action"] for e in self.receipts("A", "decision")], ["read_file"])
        self.assertFalse(self.receipts("A"))
        self.assertEqual([e["name"] for e in self.receipts("B")], ["read_file"])
        self.assertEqual([e["expected"] for e in self.receipts("B", "write_intent")], [revision(V2)])
        self.assertFalse(self.receipts("C"))
        # Hold the three first post-restart responses until all three slots are occupied.
        arrived, release = threading.Barrier(4, timeout=180), Event()

        def audit(request):
            if not request["observations"]:
                arrived.wait()
                wait(release)

        with closing(Scheduler(self.store, {"Byte": 3}, members={**members, "Byte": developer(self.member, audit)})) as q:
            self.t = self.trial(q, self.root)
            self.assertEqual(runs(), [("A", "Byte", "queued", 1, 2), ("B", "Byte", "review", 1, 3),
                                      *initial[2:]])
            check, = self.receipts("B", "write_recovered")
            self.assertEqual((check["confirmed"], check["revision"], check["expected"]),
                             (False, revision(V1), revision(V2)))
            q.start()
            try:
                arrived.wait()
                self.assertEqual({k for k, a, s, _, _ in runs() if a == "Byte" and s == "running"}, set("ADE"))
            finally:
                release.set()
            self.t.drain()
            final = [("A", "Byte", "done", 2, 0), ("B", "Byte", "review", 1, 3),
                     ("C", "Byte", "handed_off", 1, 1), ("D", "Byte", "done", 1, 1),
                     ("E", "Byte", "done", 1, 1), ("C", "Pico", "done", 1, 1)]
            self.assertEqual(runs(), final)
            read, = self.receipts("A")
            self.assertEqual((read["path"], read["revision"]), ("read.py", revision(b"minutes = 25\n")))
            interrupted, resumed = [e["call_id"] for e in self.receipts("A", "decision")
                                    if e["action"] == "read_file"]
            self.assertNotEqual(interrupted, resumed)
            self.assertEqual(read["call_id"], resumed)
            self.assertEqual([e["name"] for e in self.receipts("B")], ["read_file"])
            self.assertEqual([e["agent"] for e in self.receipts("C", "message")], [demo.USER, "Byte", "Pico"])
            tested, = self.receipts("C")
            self.assertEqual((tested["agent"], tested["name"], tested["revision"], tested["exit_code"]),
                             ("Pico", "run_tests", revision(self.source.encode()), 0))
            events = self.t.events()
        self.start(members, {"Byte": 3})
        self.t.drain()
        self.assertEqual(runs(), final)
        self.assertEqual(self.t.events(), events)
        self.assertEqual((self.root / TIMER).read_bytes(), V1)


    def test_e2e_011_two_task_panels(self):
        thread = uuid4().hex
        gates = {key: (Event(), Event()) for key in "ABCD"}

        def audit(request):
            text = request["history"][-1]["text"]
            for key, (entered, release) in gates.items():
                if f"工单-{key}" in text:
                    entered.set()
                    wait(release)

        q = self.start({"Byte": developer(self.member, audit)}, {"Byte": 3})
        for _, release in gates.values():
            self.addCleanup(release.set)
        (self.root / TIMER).write_bytes(V1)
        with project.locked_file(self.root, TIMER):
            q.submit("F", thread, "Byte", "请 read_file 读取当前文件，仅回复林一开关值。",
                     root=self.root, filename=TIMER)
            self.t.until_waiting("F")
            for key in "ABCDEG":
                q.submit(key, thread, "Byte", f"工单-{key}，一分钟有几秒？直接一句话回复林一，不用工具。",
                         root=self.root, dependency="design-v7" if key == "G" else None)
            for key in "ABC":
                wait(gates[key][0])
            _, active = snapshot(self.store.path, thread)
            numbers = {r["task_id"]: "T" + str(r["number"]) for r in active}
            self.assertEqual(set(numbers), set("ABCDEFG"))
            pages = self.open_pages()

            def check(running, queued, blocked, refreshed=False):
                expected = {k: "running" for k in running} | {k: "queued" for k in queued}
                if blocked:
                    expected.update(F="waiting_lock", G="waiting_dependency")
                done = [] if "B" in running else [numbers["B"]]
                self.states(**expected, **({"B": "done"} if done else {}))
                self.assertEqual(len(expected) + len(done), 7)
                states = {numbers[k]: v for k, v in expected.items()}

                def updated():
                    changed, views = pages.views
                    return changed == refreshed and len(views) == 2 and all(
                        len(v["rows"]) == len(states) and {n:s for n,s,_ in v["rows"]} == states
                        and v["done"] == done for v in views)

                self.t.wait(updated, "两个网页状态一致", timeout=100)
                for view in pages.views[1]:
                    self.assertIn("3 执行中", view["roster"])
                    self.assertIn(f"{len(queued)} 排队", view["roster"])
                    titles = {n: text for n, _, text in view["rows"]}
                    if blocked:
                        self.assertIn("1 等待文件锁", view["roster"])
                        self.assertIn("1 等待依赖", view["roster"])
                        self.assertIn(TIMER, titles[numbers["F"]])
                        self.assertIn("design-v7", titles[numbers["G"]])
                    else:
                        self.assertNotIn("等待", view["roster"])
                        self.assertNotIn("design-v7", titles[numbers["G"]])
                        self.assertNotIn(TIMER, titles[numbers["F"]])

            check("ABC", "DE", True)
            gates["B"][1].set()
            wait(gates["D"][0])
            check("ACD", "E", True)
            pages.refresh = True
            check("ACD", "E", True, refreshed=True)
        self.assertTrue(q.dependency_ready("G", "design-v7"))
        check("ACD", "EFG", False, refreshed=True)
        for _, release in gates.values():
            release.set()
        self.t.drain()
        self.states(**dict.fromkeys("ABCDEFG", "done"))
        self.t.wait(lambda: all(not v["rows"] and set(v["done"]) == set(numbers.values())
                                for v in pages.views[1]), "两端完成全部任务", timeout=35)

    def open_pages(self):
        server = self.enterContext(webapp.LocalServer((webapp.HOST, 0), PanelHandler))
        server.store, server.root, server.scheduler = self.store, self.root, self.q
        self.addCleanup(delattr, server, "scheduler")  # FlashCase owns this scheduler
        server.refresh, server.views = False, (False, [])
        service = Thread(target=server.serve_forever, args=(.05,), daemon=True)
        service.start()
        self.addCleanup(service.join)
        self.addCleanup(server.shutdown)
        browser = next((exe for exe in (
            shutil.which("chromium"), shutil.which("google-chrome"),
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
            if exe and Path(exe).is_file()), None)
        self.assertIsNotNone(browser, "双网页验证需要本机 Chrome 或 Edge")
        profile = TemporaryDirectory(prefix="orbit-r11-browser-")

        def cleanup():
            # Windows Crashpad can briefly keep the metrics file mapped even
            # after the headless browser's main process has exited.
            for _ in range(50):
                try:
                    profile.cleanup()
                    return
                except OSError:
                    sleep(.1)
            profile.cleanup()

        self.addCleanup(cleanup)
        args = [browser, "--headless", "--disable-popup-blocking", "--no-first-run",
            "--disable-background-networking", "--disable-background-timer-throttling",
            "--disable-component-update", "--disable-sync", "--disable-extensions",
            "--disable-default-apps", "--disable-domain-reliability", "--disable-breakpad",
            "--disable-client-side-phishing-detection", "--disable-quic", "--metrics-recording-only",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            "--proxy-server=http://127.0.0.1:1", "--proxy-bypass-list=127.0.0.1",
            "--no-default-browser-check", f"--user-data-dir={profile.name}",
            f"http://{webapp.HOST}:{server.server_port}/observe"]
        if os.name == "nt":
            # Own the whole disposable browser tree before Chrome can launch
            # Crashpad, renderers or utility processes. Never target user PIDs.
            import win32con, win32job, win32process
            group = win32job.CreateJobObject(None, uuid4().hex)
            self.addCleanup(group.Close)
            kind = win32job.JobObjectExtendedLimitInformation
            info = win32job.QueryInformationJobObject(group, kind)
            info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(group, kind, info)
            proc, main, _, _ = win32process.CreateProcess(
                browser, subprocess.list2cmdline(args), None, None, False,
                win32process.CREATE_SUSPENDED | win32con.CREATE_NO_WINDOW,
                None, None, win32process.STARTUPINFO())
            try:
                win32job.AssignProcessToJobObject(group, proc)
                win32process.ResumeThread(main)
            except BaseException:
                win32process.TerminateProcess(proc, 1)
                raise
            finally:
                proc.Close()
                main.Close()
        else:
            proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(proc.wait, 10)
            self.addCleanup(proc.terminate)
        return server


def crash_after_replace(root, path, child_store, member, trial):
    pair = Pair()

    def observe(frame, action, result):
        pair.hold(frame, action, result)
        if action == "return" and frame.f_code is engineering._edit.__code__ and result:
            # The real replacement completed. The write lease is still held,
            # and demo.turn_steps has not yet received the tool receipt.
            lease = project.current_lease()
            (root / "lease.json").write_text(json.dumps(vars(lease)), encoding="utf8")
            os._exit(EXIT)

    threading.setprofile(observe)
    q = Scheduler(child_store(path), members={"Byte": developer(member, pair.audit), "Nova": developer(member, pair.audit)})
    t = trial(q, root)
    q.start()
    t.until_waiting("N")
    wait(pair.held)
    for request in pair.requests:
        if ("RED-287" if request["identity"] == "Nova" else "BLUE-492") in str(request):
            raise AssertionError("跨群泄漏")
    pair.commit.set()
    t.drain()
    raise AssertionError("未在替换后退出")


def crash_three_slots(root, path, child_store, member, trial):
    reading, writing, blocked = Event(), Event(), Event()

    def observe(frame, action, result):
        if action != "call":
            return
        if frame.f_code is Path.read_bytes.__code__ and frame.f_locals["self"] == root / "read.py":
            reading.set()
            wait(blocked)
        elif frame.f_code is project.mutation.__wrapped__.__code__:
            # _edit has already persisted the intent, but has not replaced the file.
            writing.set()
            wait(blocked)

    q = Scheduler(child_store(path), {"Byte": 3}, members={"Byte": developer(member), "Pico": member("Pico", "验收")})
    a, b, c = [q.claim("Byte") for _ in range(3)]
    threading.setprofile(observe)
    for job in (a, b):
        Thread(target=q.execute, args=(job,), daemon=True).start()
    wait(reading)
    wait(writing)
    q.execute(c)
    if trial(q, root).state("C") != "queued":
        raise AssertionError("C 未成功交接")
    os._exit(EXIT)



# Two unmodified Orbit pages subscribe independently. A local observer reads
# only their rendered task rows, roster counts and completed message numbers.
OBSERVER = b"""
const pages = [window.open("/", "chat"), window.open("/", "tasks")];
function inspect({document: doc}) {
  const rows = [...doc.querySelectorAll("#progress .task-row")].map(row =>
    [row.querySelector("b").textContent, row.classList[1], row.querySelector("span").title]);
  const done = [...doc.querySelectorAll("orbit-message:not(.mine) .name small")].map(n=>n.textContent);
  const roster = doc.querySelector("agent-roster [data-name=Byte] span")?.textContent;
  return {rows,done,roster};
}
let previous;
async function observe() {
  const refreshed = !!previous && previous !== pages[1].document;
  const response = await fetch("/panel", {method:"POST",body:JSON.stringify([refreshed,pages.map(inspect)])});
  if (!previous && await response.json()) {
    previous = pages[1].document;
    pages[1].location.reload();
  }
  setTimeout(observe, 100);
}
observe();
"""


class PanelHandler(webapp.Handler):
    def read_page(self):
        if self.local() and self.path == "/observe":
            self.start(200, "text/html")
            self.wfile.write(b'<script src="/observe.js"></script>')
        elif self.local() and self.path == "/observe.js":
            self.start(200, "text/javascript")
            self.wfile.write(OBSERVER)
        else:
            super().read_page()

    def do_POST(self):
        if self.path != "/panel" or not self.local():
            return self.error(403, "只读观察")
        self.server.views = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.json(self.server.refresh)

    def log_message(self, *args):
        pass
