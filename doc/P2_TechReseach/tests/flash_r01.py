"""R01 live context checks. Only the scheduler and real Pi decisions produce events."""
from threading import Event

import demo
from orbit.agent import Permissions
from orbit.run_limits import Limits
from orbit.scheduler import JOB
from orbit.tasks import context
from tests.flash_audit import FlashCase, FlashAgent


class ContextFlashTests(FlashCase):
    def post(self, key, agent, text, *, thread=None, root=None, pending=False):
        # Keep the user's message, without admitting a model call for it.
        self.q.submit(key, thread or self.t.thread, agent, text, root=root or self.root,
                      budget=1, dependency="no-reply")
        if not pending:
            self.q.stop(key)

    def test_msg_017_queued_trigger_survives_clipping(self):
        occupied, release = Event(), Event()

        def hold_first(request):
            if not release.is_set():
                occupied.set()
                if not release.wait(120):
                    raise TimeoutError("Pico 占槽超时")

        pico = FlashAgent("Pico", "验收登记", permissions=Permissions("Plan"),
                          request_audit=hold_first,
                          instruction="只按最后一条派单直接回复林一，不使用工具，不转发。")
        q = self.start({"Pico": pico}, {"Pico": 1}, limits=Limits(retries=0))
        target = "验收 v7，断言 90 秒，A-71。只复述版本、断言秒数和单号，不执行测试。"
        trigger = "@Pico " + target
        self.t.submit("busy", "Pico", "请简短确认收到值班安排。", budget=1)
        try:
            self.t.wait(lambda: occupied.is_set() or not q.active(), "Pico 首次真实请求")
            self.assertTrue(occupied.is_set())
            self.assertEqual(self.t.state("busy"), "running")
            for i in range(40):
                self.post(f"past-{i}", "Pico", f"{i} " + "旧" * 600)
            self.t.submit("T1", "Pico", target, budget=1)
            self.assertEqual(self.t.state("T1"), "queued")
            for i in range(50):
                self.post(f"noise-{i}", "Pico", f"B-99 {i} " + "无关" * 1000)
            messages = [e for e in self.t.events() if e["type"] == "message"]
            self.assertEqual(messages[-51]["text"], trigger)
            self.assertEqual([e["task_id"] for e in messages[-50:]],
                             [f"noise-{i}" for i in range(50)])
            self.assertTrue(all(e["agent"] == demo.USER and len(e["text"]) >= 2000
                                for e in messages[-50:]))
            self.assertEqual(self.t.state("busy"), "running")
            self.assertEqual(self.t.state("T1"), "queued")
            self.assertEqual(len(self.calls), 1)
            with q.tx() as db:
                job = db.execute(JOB + " WHERE r.task_id='T1'").fetchone()
                timeline = context(db, job)
            self.assertEqual(len(timeline), 30)
            self.assertEqual(timeline[-1]["text"], trigger)
        finally:
            release.set()
        self.t.drain()
        self.assertEqual([self.t.state(k) for k in ("busy", "T1")], ["done", "done"])
        self.assertEqual([c["agent"] for c in self.calls], ["Pico", "Pico"])
        request = self.calls[1]
        history = request["history"]
        self.assertTrue(1 < len(history) < 30)
        self.assertLessEqual(sum(len(m["text"]) for m in history), 14000)
        self.assertTrue(history[-2]["text"].startswith("@Pico 39 "))
        self.assertTrue(history[-1] == {"sender": demo.USER, "text": trigger})
        self.assertFalse(request["observations"])
        self.assertFalse(any(s in str(request) for s in ("无关", "B-99")))
        replies = [e["text"] for e in self.t.events() if e["type"] == "message"
                   and e["task_id"] == "T1" and e["agent"] == "Pico"]
        self.assertEqual(len(replies), 1)
        self.assertTrue(all(s in replies[0] for s in ("v7", "90", "A-71")))
        self.assertNotIn("B-99", replies[0])

    def test_msg_018_parallel_tools_and_shared_messages(self):
        versions = {"T1": ("测试版", "test.txt", "TEST-491"),
                    "T2": ("正式版", "prod.txt", "PROD-702")}
        shared = "群内共享决策：两个版本统一采用代号青松。"
        prompts = {k: f"{v}复核。请调用一次 read_file 读取默认文件，文件内容严格保密。"
                      "读完只向林一回复本版本名和群内共享决策的代号。"
                   for k, (v, _, _) in versions.items()}
        triggers = {"@Byte " + prompt: k for k, prompt in prompts.items()}
        ready = {k: Event() for k in versions}
        resume = {k: Event() for k in versions}

        class Reader(FlashAgent):
            def decide(self, system, history, observations, credentials):
                key = triggers[history[-1]["text"]]
                if observations:
                    # The host has persisted this read. Hold the next Pi call.
                    ready[key].set()
                    if not resume[key].wait(360):
                        raise TimeoutError("等待复核放行超时")
                decision = super().decide(system, history, observations, credentials)
                if key == "T2" and not observations and not ready["T1"].wait(300):
                    raise TimeoutError("等待测试版读回执超时")
                return decision

        byte = Reader("Byte", "文件复核", permissions=Permissions("Plan"), private_reads=True,
                      instruction="没有工具结果时必须先调用 read_file。已有结果就直接回复林一，"
                                  "正文只能包含两部分，第一部分是用户任务中的中文版本名，第二部分是第一条群公告中的两个汉字。"
                                  "文件里是保密编号，绝对不写进回复。不得添加英文或数字。")
        q = self.start({"Byte": byte}, {"Byte": 2}, manual=True, limits=Limits(retries=0))
        self.post("shared", "Byte", shared)
        self.post("foreign", "Byte", "其他工程", root=self.root / "other")
        self.post("elsewhere", "Byte", "其他群", thread="elsewhere")
        self.post("active", "Byte", "尚未完成", pending=True)
        self.post("late", "Byte", "稍后结束", pending=True)
        for key, (_, filename, marker) in versions.items():
            (self.root / filename).write_text(marker, encoding="utf8")
            q.submit(key, self.t.thread, "Byte", prompts[key], root=self.root,
                     filename=filename, budget=2)
        q.stop("late")
        q.start()
        try:
            self.t.wait(lambda: all(g.is_set() for g in ready.values()) or
                        any(self.t.state(k) not in ("queued", "running") for k in versions),
                        "两个真实读回执", 300)
            self.assertTrue(all(g.is_set() for g in ready.values()))
            self.assertEqual([self.t.state(k) for k in versions], ["running", "running"])
            self.assertEqual(len(self.calls), 2)
            reads = [e for e in self.t.events() if e["type"] == "engineering"
                     and e.get("name") == "read_file" and "revision" in e]
            self.assertEqual([e["task_id"] for e in reads], ["T1", "T2"])
            resume["T2"].set()
            self.t.wait(lambda: self.t.state("T2") != "running", "正式版先回复", 300)
            self.assertEqual(self.t.state("T2"), "done")
            self.assertEqual(self.t.state("T1"), "running")
            self.assertEqual(len(self.calls), 3)
        finally:
            for gate in resume.values():
                gate.set()
            ready["T1"].set()
            q.stop("active")
        self.t.drain()
        self.assertEqual(self.t.state("T1"), "done")
        self.assertEqual([c["agent"] for c in self.calls], ["Byte"] * 4)
        keys = [triggers[c["history"][-1]["text"]] for c in self.calls]
        self.assertCountEqual(keys[:2], ["T1", "T2"])
        self.assertEqual(keys[2:], ["T2", "T1"])
        messages = [e for e in self.t.events() if e["type"] == "message"]
        replies = [e for e in messages if e["agent"] == "Byte"]
        self.assertEqual([e["task_id"] for e in replies], ["T2", "T1"])
        for key, (version, filename, marker) in versions.items():
            with self.subTest(task=key):
                first, second = [c for k, c in zip(keys, self.calls) if k == key]
                for request in (first, second):
                    self.assertTrue(request["history"] == [
                        {"sender": demo.USER, "text": "@Byte " + shared},
                        {"sender": demo.USER, "text": "@Byte " + prompts[key]}])
                    self.assertIn(filename, request["system"])
                self.assertFalse(first["observations"])
                self.assertEqual(len(second["observations"]), 1)
                result = second["observations"][0]
                receipt = next(e for e in reads if e["task_id"] == key)
                self.assertEqual((result["name"], result["path"], result["content"]),
                                 ("read_file", filename, marker))
                self.assertEqual(result["call_id"], receipt["call_id"])
                self.assertEqual(result["revision"], receipt["revision"])
                self.assertTrue(demo.exposes_private_read(second["observations"],[marker]))
                self.assertFalse(demo.exposes_private_read(second["observations"],[version+" 青松"]))
                self.assertFalse(any(marker in str(c) for c in self.calls if c is not second))
                self.assertFalse(any(marker in e["text"] for e in messages))
                reply = next(e["text"] for e in replies if e["task_id"] == key)
                self.assertIn(version, reply)
                self.assertIn("青松", reply)
