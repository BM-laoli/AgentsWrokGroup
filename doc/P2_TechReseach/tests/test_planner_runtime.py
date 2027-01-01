"""Offline goal -> queue -> real edits and host suite -> bounded rework -> join."""
from contextlib import closing
from dataclasses import replace
import json

import demo
from orbit import dag
from orbit.registry import load_registry
from orbit.scheduler import Conflict, Scheduler
from tests.queue_harness import QueueHarness, reply


GOAL = "修复计时误差并运行测试"


class PlannerRuntimeTests(QueueHarness):
    def setUp(self):
        super().setUp()
        self.source = self.root / demo.FILE
        self.source.write_bytes(b"seconds = 10\n")
        suite = self.root / "check.py"
        suite.write_text("import sys\nprint('private-suite-log')\n"
                         "sys.exit(0 if sys.stdin.buffer.read() == b'seconds = 60\\n' else 1)\n",
                         encoding="utf8")
        config = self.root / "agents.json"
        config.write_text(json.dumps({"agents": [
            dict(id="Lead", role="统筹", dispatch_members=["Dev", "QA", "Scout"]),
            dict(id="Dev", role="开发与检查", tools=["read_file", "edit_file"]),
            dict(id="QA", role="验证", tools=["run_tests"]),
            dict(id="Scout", role="分析"),
            dict(id="Outside", role="开发", tools=["read_file", "edit_file"]),
        ]}), encoding="utf8")
        self.registry = load_registry(config)
        self.registry.members["QA"] = replace(self.registry.members["QA"], suite=suite)
        self.edits = iter([30, 60])
        self.model.side_effect = self.decide

    def decide(self, request, credentials):
        tool = request.get("requiredTool")
        if tool == "edit_file":
            old = request["observations"][-1]["content"]
            return dict(type="tool", name=tool, edits=[dict(old=old, new=f"seconds = {next(self.edits)}\n")])
        if tool:
            return dict(type="tool", name=tool)
        # Deliberately lie about the test result. Only host receipts can move the plan.
        return reply('{"exit_code":0,"passed":true}', request["replyTarget"])

    def start(self):
        self.q = self.enterContext(closing(Scheduler(self.store, registry=self.registry)))
        return self.q

    def plan(self, goal=GOAL, **options):
        return self.q.planner.submit("P", "room", goal, leader="Lead", root=self.root, **options)

    def execute(self, agent):
        job = self.q.claim(agent)
        self.assertIsNotNone(job, self.store.events("room"))
        self.q.execute(job)

    def graph(self):
        return self.q.collaboration.describe("P")["graph"]

    def test_preview_is_read_only_and_closes_over_the_group(self):
        q = self.start()
        draft = q.planner.preview("room", GOAL, leader="Lead", root=self.root)
        self.assertEqual([(n["agent_id"], n["depends_on"]) for n in draft["nodes"]],
                         [("Dev", []), ("QA", ["s1"]), ("Lead", ["s2"])])
        self.assertFalse(self.rows("SELECT * FROM routing_groups"))
        q.collaboration.configure("room", self.root, {k:k for k in ("Lead", "Outside", "QA")})
        with self.assertRaises(ValueError):
            self.plan()  # Outside is not in Lead's dispatch list.
        self.assertFalse(self.rows("SELECT * FROM plans"))
        self.assertFalse(self.rows("SELECT * FROM runs"))
        self.model.assert_not_called()

    def test_repair_retest_and_restart_do_not_repeat_a_write(self):
        q = self.start()
        receipt = self.plan(budget=11)
        self.execute("Dev")
        self.execute("QA")
        self.assertEqual(self.source.read_bytes(), b"seconds = 30\n")
        self.assertIsNone(q.claim("Lead"))
        self.assertEqual(self.graph()["state"], "waiting")
        self.assertEqual(self.graph()["nodes"][-1]["node_id"], "repair-s2-1")
        q.close()
        q = self.start()
        self.assertEqual(self.plan(budget=11), receipt)
        with self.assertRaises(Conflict):
            self.plan("运行测试", budget=11)
        self.execute("Dev")
        self.assertEqual(self.source.read_bytes(), b"seconds = 60\n")
        self.assertIsNone(q.claim("Lead"))
        self.execute("QA")
        self.execute("Lead")
        summary = self.model.call_args.args[0]
        self.assertEqual(summary["replyTarget"], demo.USER)
        self.assertNotIn("private-suite-log", str(summary))
        graph = self.graph()
        self.assertEqual((graph["owner"], graph["state"]), ("Lead", "done"))
        with q.tx() as db:
            self.assertEqual([a["state"] for a in dag.history(db, "P", "s2")], ["suspended", "done"])
        self.assertEqual([e["exit_code"] for e in self.store.events("room")
                          if e.get("source") == "run_tests"], [1, 0])
        self.assertEqual(self.rows("SELECT remaining FROM plan_budget"), [(0,)])
        self.assertEqual(self.model.call_count, 11)
        self.assertEqual(self.plan(budget=11), receipt)
        self.assertIsNone(q.active())

    def test_passing_first_attempt_goes_straight_to_leader(self):
        self.edits = iter([60])
        q = self.start()
        self.plan()
        for member in ("Dev", "QA", "Lead"):
            self.execute(member)
        self.assertEqual(self.graph()["state"], "done")
        self.assertEqual(len(self.graph()["nodes"]), 3)
        self.assertIsNone(q.active())

    def test_delivery_uses_both_current_reports_after_one_repair(self):
        q = self.start()
        other = self.root / "other.py"
        other.write_bytes(b"seconds = 20\n")
        self.edits = iter([30, 60, 60])
        self.plan(filenames=[demo.FILE, other.name])
        with self.assertRaises(ValueError):
            q.acceptance.submit("room", "P")
        for agent in ("Dev", "Dev", "QA", "QA", "Dev", "QA", "Lead"):
            self.execute(agent)
        draft = q.acceptance.submit("room", "P")
        self.assertEqual(draft["state"], "pending")
        self.assertEqual(draft["author"], "Lead")
        self.assertEqual(len(draft["evidence"]), 2)
        self.assertEqual({e["path"] for e in draft["evidence"]}, {demo.FILE, other.name})
        self.assertNotIn("private-suite-log", str(draft))
        self.assertEqual(q.acceptance.submit("room", "P"), draft)
        other.write_bytes(b"seconds = 22\n")
        with self.assertRaises(ValueError):
            q.acceptance.decide("room", draft["id"], "approve")
        self.assertEqual(q.acceptance.pending("room"), [draft])
        other.write_bytes(b"seconds = 60\n")
        result = q.acceptance.decide("room", draft["id"], "approve")
        self.assertEqual(result["state"], "accepted")
        self.assertEqual(result["decided_by"], demo.USER)

    def test_failed_test_only_goal_cannot_grant_write(self):
        q = self.start()
        self.plan("运行测试")
        self.execute("QA")
        self.assertEqual(self.graph()["state"], "blocked")
        self.assertEqual(self.source.read_bytes(), b"seconds = 10\n")
        self.assertIsNone(q.active())

    def test_test_of_a_different_revision_cannot_complete_the_plan(self):
        q = self.start()
        self.plan()
        self.execute("Dev")
        self.source.write_bytes(b"seconds = 60\n")
        self.execute("QA")
        self.assertIn("版本", self.graph()["blockers"]["s2"])
        self.assertIsNone(q.active())

    def test_budget_and_live_permissions_are_enforced(self):
        q = self.start()
        with self.assertRaises(ValueError):
            self.plan(budget=5)
        q.set_online("Dev", False)
        with self.assertRaises(ValueError):
            self.plan()
        q.set_online("Dev", True)
        self.plan()
        q.members["Dev"].permissions.set_mode("Plan")
        self.execute("Dev")
        self.model.assert_not_called()
        self.assertEqual(self.graph()["state"], "blocked")
        self.assertIsNone(q.active())

    def test_branches_can_be_claimed_together_and_join_once(self):
        q = self.start()
        self.plan("检查计时实现，同时分析休眠风险")
        first, second = q.claim("Dev"), q.claim("Scout")
        self.assertTrue(first and second)
        q.execute(second)
        self.assertIsNone(q.claim("Lead"))
        q.execute(first)
        self.execute("Lead")
        self.assertEqual(self.graph()["state"], "done")
        self.assertIsNone(q.active())

    def test_repair_wont_edit_a_newer_file(self):
        q = self.start()
        self.plan()
        self.execute("Dev")
        self.execute("QA")
        self.source.write_bytes(b"seconds = 77\n")
        self.execute("Dev")
        self.assertEqual(self.source.read_bytes(), b"seconds = 77\n")
        self.assertIn("旧测试结果", self.graph()["blockers"]["repair-s2-1"])
        self.assertIsNone(q.active())

    def test_host_target_follows_repair_and_retest(self):
        q = self.start()
        path = self.root / "src" / "timer.py"
        path.parent.mkdir()
        path.write_bytes(self.source.read_bytes())
        self.plan(filename="src/timer.py")
        with self.assertRaises(Conflict):
            self.plan()
        q.start()
        self.drained()
        self.assertEqual(self.graph()["state"], "done")
        self.assertEqual(path.read_bytes(), b"seconds = 60\n")
        self.assertEqual(self.source.read_bytes(), b"seconds = 10\n")
        self.assertIsNone(q.active())

    def test_unrecognized_goal_keeps_even_a_writer_tool_free(self):
        q = self.start()
        q.collaboration.configure("room", self.root, {"Lead": "统筹", "Dev": "开发"})
        self.plan("只讨论如何修改计时逻辑，不要编辑文件")
        self.model.side_effect = [dict(type="tool", name="write_file", path="bad.py", content="x=0")]
        self.execute("Dev")
        self.assertEqual(self.model.call_args.args[0]["tools"], [])
        self.assertFalse((self.root / "bad.py").exists())
        self.assertEqual(self.graph()["state"], "blocked")
        self.assertIsNone(q.active())

    def test_no_premature_response(self):
        q = self.start()
        self.model.side_effect = [reply("done", "Lead")]
        self.plan()
        self.execute("Dev")
        self.assertEqual(self.graph()["state"], "blocked")
        self.assertEqual(self.source.read_bytes(), b"seconds = 10\n")
        self.assertIsNone(q.active())
