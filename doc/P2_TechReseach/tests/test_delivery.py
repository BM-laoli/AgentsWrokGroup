"""Offline delivery and acceptance of ordinary chat results."""
from contextlib import closing

import demo
from orbit.agent import Permissions, PythonAgent
from orbit.scheduler import Scheduler
from tests.queue_harness import QueueHarness, reply


class DeliveryTests(QueueHarness):
    def _tested_chat(self, seconds=60, exit_code=0):
        self.source = self.root / demo.FILE
        self.source.write_bytes(f"seconds = {seconds}\n".encode())
        suite = self.root / "suite.py"
        suite.write_text("import sys\nsys.exit(sys.stdin.buffer.read() != b'seconds = 60\\n')\n",
                         encoding="utf8")
        qa = PythonAgent("QA", "测试", tool_grants=("run_tests",), suite=suite,
                         permissions=Permissions(access={"terminal": "ask"}))
        q = self.enterContext(closing(Scheduler(self.store, members={"QA": qa})))
        self.model.side_effect = [dict(type="tool", name="run_tests"), reply("测试通过")]
        q.submit("check", "room", "QA", "运行测试", root=self.root)
        q.execute(q.claim("QA"))
        request, = q.human.pending("room")
        self.assertEqual(request["tools"], ["run_tests"])
        self.assertEqual(q.acceptance.pending("room"), [])
        q.human.decide("room", request["id"], "approve")
        q.execute(q.claim("QA"))
        events = self.store.events("room")
        report, = [e for e in events if e.get("source") == "run_tests"]
        self.assertEqual(report["exit_code"], exit_code)
        self.assertIn(dict(type="message", agent="QA", text=f"@{demo.USER} 测试通过"), events)
        self.assertEqual(q.acceptance.pending("room"), [])
        return q, report

    def test_tool_approval_leaves_delivery_for_separate_acceptance(self):
        q, report = self._tested_chat()
        first = q.acceptance.submit("room", "check")
        self.assertEqual((first["state"], first["author"]), ("pending", "QA"))
        evidence, = first["evidence"]
        for key in ("path", "revision", "task_id", "call_id", "run_id", "generation"):
            self.assertEqual(evidence[key], report[key], key)
        self.assertEqual(q.human.pending("room"), [])
        pending, = q.acceptance.pending("room")
        self.assertEqual(pending["id"], first["id"])
        q.acceptance.decide("room", first["id"], "approve")
        self.assertEqual(q.acceptance.history("room", "check")[0]["state"], "accepted")

    def test_failed_suite_blocks_submission_despite_success_message(self):
        q, _ = self._tested_chat(seconds=10, exit_code=1)
        with self.assertRaises(ValueError):
            q.acceptance.submit("room", "check")
        self.assertEqual(q.acceptance.pending("room"), [])

    def test_file_change_during_review_invalidates_approval(self):
        q, _ = self._tested_chat()
        first = q.acceptance.submit("room", "check")
        self.source.write_bytes(b"seconds = 30\n")
        with self.assertRaises(ValueError):
            q.acceptance.decide("room", first["id"], "approve")
        self.assertNotEqual(q.acceptance.history("room", "check")[0]["state"], "accepted")

    def test_rework_must_retest_the_original_file_even_for_identical_bytes(self):
        q, _ = self._tested_chat()
        first = q.acceptance.submit("room", "check")["id"]
        q.acceptance.decide("room", first, "reject", note="补充测试说明")
        (self.root / "other.py").write_bytes(self.source.read_bytes())
        for task, filename in (("different", "other.py"), ("same", demo.FILE)):
            self.model.side_effect = [dict(type="tool", name="run_tests"), reply("测试通过并补充说明")]
            q.submit(task, "room", "QA", "复测", root=self.root, filename=filename, rework_of=first)
            q.execute(q.claim("QA"))
            request, = q.human.pending("room")
            q.human.decide("room", request["id"], "approve")
            q.execute(q.claim("QA"))
            if task == "different":
                with self.assertRaisesRegex(ValueError, "原验收文件"):
                    q.acceptance.submit("room", task, replaces=first)
        second = q.acceptance.submit("room", "same", replaces=first)
        self.assertEqual((second["work_id"], second["version"]), ("check", 2))
        q.acceptance.decide("room", second["id"], "approve")

    def test_text_revision_can_be_accepted_once_in_its_own_room(self):
        q = self.scheduler()

        def deliver(task, text, replaces=None):
            self.model.return_value = reply(text)
            q.submit(task, "room", "Byte", "说明计时规则", root=self.root, rework_of=replaces)
            q.execute(q.claim("Byte"))
            return q.acceptance.submit("room", task, replaces=replaces)

        first = deliver("draft", "倒计时")
        self.assertEqual(first["evidence"], [])
        q.acceptance.decide("room", first["id"], "reject", note="补充时长")
        second = deliver("rewrite", "倒计时 60 秒", first["id"])
        self.assertEqual((second["work_id"], second["source"], second["state"]),
                         ("draft", "rewrite", "pending"))
        self.assertIn("倒计时 60 秒", second["text"])
        with self.assertRaises(ValueError):
            q.acceptance.decide("other", second["id"], "approve")
        with self.assertRaises(ValueError):
            q.acceptance.decide("room", first["id"], "approve")
        q.acceptance.decide("room", second["id"], "approve")
        with self.assertRaises(ValueError):
            q.acceptance.decide("room", second["id"], "approve")
        self.assertEqual(q.acceptance.pending("room"), [])
        history = q.acceptance.history("room", "draft")
        self.assertEqual([(v["version"], v["state"]) for v in history],
                         [(2, "accepted"), (1, "rejected")])
        self.assertEqual(history[1]["note"], "补充时长")
