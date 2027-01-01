"""Offline plan and tool approvals against a temporary queue and project."""
from contextlib import closing
from dataclasses import replace
import json

import demo
from orbit.registry import load_registry
from orbit.scheduler import Scheduler
from tests.queue_harness import QueueHarness, reply


def decide(request, credentials):
    tool = request.get("requiredTool")
    if tool == "edit_file":
        old = request["observations"][-1]["content"]
        return dict(type="tool", name=tool, edits=[dict(old=old, new="seconds = 60\n")])
    if tool:
        return dict(type="tool", name=tool)
    return reply("完成", request["replyTarget"])


class HumanReviewTests(QueueHarness):
    def setUp(self):
        super().setUp()
        self.source = self.root / demo.FILE
        self.source.write_bytes(b"seconds = 10\n")
        config = self.root / "agents.json"
        config.write_text(json.dumps({"agents": [
            dict(id="Lead", role="统筹", mode="Plan", dispatch_members=["Dev", "Scout", "QA"]),
            dict(id="Dev", role="开发", tools=["read_file", "edit_file"], access={"write": "ask"}),
            dict(id="Scout", role="分析"),
            dict(id="QA", role="测试", tools=["run_tests"]),
        ]}), encoding="utf8")
        self.model.side_effect = decide
        self.q = q = self.enterContext(closing(Scheduler(self.store, registry=load_registry(config))))
        q.planner.submit("P", "room", "修改计时误差", leader="Lead", root=self.root)
        self.plan = self.pending("plan", "Lead")
        self.assertIsNone(q.claim("Dev"))

    def pending(self, kind, agent):
        items = self.q.human.pending("room")
        self.assertIsInstance(items, list)
        self.assertEqual(len(items), 1, items)
        item = items[0]
        self.assertEqual((item["kind"], item["plan_id"], item["agent"]), (kind, "P", agent))
        self.assertTrue(item["id"])
        self.assertIsNotNone(item["revision"])
        return item

    def execute(self, agent):
        job = self.q.claim(agent)
        self.assertIsNotNone(job, self.store.events("room"))
        self.q.execute(job)

    def approve_plan(self, plan):
        self.q.human.decide("room", plan["id"], "approve")
        tool = self.pending("tool", "Dev")
        self.assertNotEqual(tool["id"], plan["id"])
        self.assertIsNone(self.q.claim("Dev"))
        self.assertEqual(self.source.read_bytes(), b"seconds = 10\n")
        return tool["id"]

    def assert_no_write(self):
        self.assertEqual(self.q.human.pending("room"), [])
        self.assertIsNone(self.q.claim("Dev"))
        self.assertEqual(self.source.read_bytes(), b"seconds = 10\n")

    def test_revised_plan_and_write_need_separate_approvals(self):
        q = self.q
        q.human.revise("room", self.plan["id"], "保留接口")
        revised = self.pending("plan", "Lead")
        self.assertEqual(revised["revision"], self.plan["revision"] + 1)
        self.assertNotEqual(revised["id"], self.plan["id"])
        with self.assertRaises(ValueError):
            q.human.decide("room", self.plan["id"], "approve")
        tool_id = self.approve_plan(revised)
        q.human.decide("room", tool_id, "approve")
        self.execute("Dev")
        self.assertIn("保留接口", self.model.call_args.args[0]["history"][-1]["text"])
        self.assertEqual(self.source.read_bytes(), b"seconds = 60\n")
        self.execute("Lead")
        self.assertEqual(q.collaboration.describe("P")["graph"]["state"], "done")
        self.assertEqual(q.human.pending("room"), [])

    def test_reject_plan(self):
        self.q.human.decide("room", self.plan["id"], "reject")
        self.assert_no_write()

    def test_reject_write(self):
        tool_id = self.approve_plan(self.plan)
        self.q.human.decide("room", tool_id, "reject")
        self.assert_no_write()
        self.q.human.retry("room", tool_id)
        new = self.pending("tool", "Dev")
        self.assertNotEqual(new["id"], tool_id)
        with self.assertRaises(ValueError):
            self.q.human.decide("room", tool_id, "approve")
        self.q.human.decide("room", new["id"], "approve")
        self.execute("Dev")
        self.assertEqual(self.source.read_bytes(), b"seconds = 60\n")

    def test_stop_invalidates_pending_plan(self):
        self.q.stop("P")
        with self.assertRaises(ValueError):
            self.q.human.decide("room", self.plan["id"], "approve")
        self.assert_no_write()

    def test_stop_invalidates_pending_tool(self):
        token = self.approve_plan(self.plan)
        self.q.stop("P")
        with self.assertRaises(ValueError):
            self.q.human.decide("room", token, "approve")
        self.assert_no_write()

    def test_decision_survives_restart_and_stays_in_its_group(self):
        token = self.approve_plan(self.plan)
        self.assertIsNone(self.q.active())
        self.q.close()
        self.q = q = self.enterContext(closing(Scheduler(
            self.store, registry=load_registry(self.root / "agents.json"))))
        self.assertEqual(self.pending("tool", "Dev")["id"], token)
        with self.assertRaises(ValueError):
            q.human.decide("other", token, "approve")
        q.human.decide("room", token, "approve")
        with self.assertRaises(ValueError):
            q.human.decide("room", token, "approve")
        self.execute("Dev")
        self.execute("Lead")
        self.assertEqual(len(self.rows("SELECT * FROM human_grants")), 1)
        self.assertEqual(self.source.read_bytes(), b"seconds = 60\n")

    def test_permission_revocation_overrides_a_pending_or_queued_write(self):
        token = self.approve_plan(self.plan)
        policy = self.q.members["Dev"].permissions
        policy.set_access("readonly")
        with self.assertRaises(ValueError):
            self.q.human.decide("room", token, "approve")
        policy.set_access({"write": "ask"})
        self.q.human.decide("room", token, "approve")
        policy.set_access("readonly")
        self.execute("Dev")
        self.model.assert_not_called()
        self.assertEqual(self.source.read_bytes(), b"seconds = 10\n")

    def test_waiting_branch_does_not_hold_other_work_or_grant_another_path(self):
        q = self.q
        q.stop("P")
        other = self.root / "other.py"
        other.write_bytes(b"seconds = 20\n")
        suite = self.root / "suite.py"
        suite.write_text("import sys\nsys.exit(sys.stdin.buffer.read() != b'seconds = 60\\n')\n",
                         encoding="utf8")
        q.members["QA"] = replace(q.members["QA"], suite=suite)
        q.planner.submit("M", "room", "修复计时误差并运行测试", leader="Lead", root=self.root,
                         filenames=[demo.FILE, other.name])
        plan, = q.human.pending("room")
        q.human.decide("room", plan["id"], "approve")
        first, second = q.human.pending("room")
        self.assertEqual((first["path"], second["path"]), (demo.FILE, other.name))
        q.human.decide("room", first["id"], "task")

        def one_bad_edit(request, credentials):
            result = decide(request, credentials)
            if result.get("name") == "edit_file" and "10" in result["edits"][0]["old"]:
                result["edits"][0]["new"] = "seconds = 30\n"
            return result

        self.model.side_effect = one_bad_edit
        self.execute("Dev")
        self.assertEqual(self.source.read_bytes(), b"seconds = 30\n")
        self.assertEqual(other.read_bytes(), b"seconds = 20\n")
        self.assertIsNone(q.claim("Dev"))
        self.assertIsNone(q.claim("QA"))
        self.assertEqual(q.human.pending("room"), [second])
        q.human.decide("room", second["id"], "approve")
        for agent in ("Dev", "QA", "QA", "Dev", "QA", "Lead"):
            self.execute(agent)
        self.assertEqual(q.collaboration.describe("M")["graph"]["state"], "done")
        self.assertEqual([self.source.read_bytes(), other.read_bytes()], [b"seconds = 60\n"] * 2)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM human_grants"), [(3,)])
        self.assertEqual(q.human.pending("room"), [])
        q.planner.submit("N", "room", "修改计时误差", leader="Lead", root=self.root)
        plan, = q.human.pending("room")
        q.human.decide("room", plan["id"], "approve")
        fresh, = q.human.pending("room")
        self.assertEqual((fresh["kind"], fresh["plan_id"]), ("tool", "N"))
