"""Presence changes against a temporary queue and scripted local decisions."""
from contextlib import closing

from orbit import dag, memory
from orbit.agent import PythonAgent
from orbit.scheduler import Scheduler
from tests.queue_harness import QueueHarness, reply


class PlannerReassignTests(QueueHarness):
    def setUp(self):
        super().setUp()
        self.source = self.root / "timer.py"
        self.source.write_bytes(b"seconds = 10\n")
        members = {name: PythonAgent(name, "开发", tool_grants=("read_file", "edit_file"))
                   for name in ("DevA", "DevB", "DevC", "Outside")}
        members["Scout"] = PythonAgent("Scout", "分析", tool_grants=())
        members["Lead"] = PythonAgent("Lead", "统筹", tool_grants=(),
                                      dispatch_members=("DevA", "DevB", "DevC", "Scout"))
        self.q = self.enterContext(closing(Scheduler(self.store, members=members)))
        self.model.side_effect = self.decide

    @staticmethod
    def decide(request, credentials):
        tool = request.get("requiredTool")
        if tool == "edit_file":
            return dict(type="tool", name=tool, edits=[dict(old="seconds = 10", new="seconds = 60")])
        if tool:
            return dict(type="tool", name=tool)
        return reply("已确认计时偏差", request["replyTarget"])

    def plan(self, goal="修改计时误差", budget=4):
        return self.q.planner.submit("P", "room", goal, leader="Lead", root=self.root,
                                     filename=self.source.name, budget=budget)

    def execute(self, name):
        job = self.q.claim(name)
        self.assertIsNotNone(job, self.store.events("room"))
        self.q.execute(job)
        return job

    def test_reissue_once_with_fresh_context_and_replay_original_receipt(self):
        q = self.q
        receipt = self.plan()
        original, = receipt["jobs"]
        request = self.rows("SELECT request FROM plans")
        with q.tx() as db:
            memory.put(db, self.root, "timer", "计时单位为秒", thread="room")
        q.set_online("DevA", False)
        q.set_online("DevA", False)
        q.set_online("DevA", True)
        self.assertIsNone(q.claim("DevA"))
        self.assertEqual(self.rows("SELECT agent,state FROM runs ORDER BY rowid"),
                         [("DevA", "stopped"), ("DevB", "queued")])
        self.assertEqual(self.rows("SELECT remaining FROM plan_budget"), [(4,)])
        self.assertEqual(self.rows("SELECT request FROM plans"), request)
        self.assertEqual(self.plan(), receipt)
        with q.tx() as db:
            stale, current = dag.history(db, "P", "s1")
            self.assertEqual(stale["state"], "superseded")
            self.assertFalse(dag.complete(db, original["attempt_id"], "迟到回执"))
            self.assertTrue(dag.valid(db, current["attempt_id"]))
        changes = [e for e in self.store.events("room") if e["type"] == "reassign"]
        self.assertEqual([(e["from_agent"], e["to_agent"]) for e in changes], [("DevA", "DevB")])
        job = self.execute("DevB")
        self.assertNotEqual(job["task_id"], original["task_id"])
        self.assertEqual(job["filename"], self.source.name)
        decision = self.model.call_args_list[0].args[0]
        self.assertTrue(decision["history"][-1]["text"].startswith("@DevB "))
        self.assertIn("计时单位为秒", str(decision["memory"]))
        self.assertEqual(self.source.read_bytes(), b"seconds = 60\n")
        self.execute("Lead")
        self.assertEqual(q.collaboration.describe("P")["graph"]["state"], "done")
        self.assertEqual(self.rows("SELECT remaining FROM plan_budget"), [(0,)])
        self.assertIsNone(q.active())

    def test_offline_at_unlock_and_again_after_enqueue_preserves_inputs(self):
        q = self.q
        self.plan("分析计时风险，然后修改计时误差", budget=5)
        q.set_online("DevA", False)
        self.execute("Scout")
        plan = q.collaboration.describe("P")
        step = plan["graph"]["nodes"][1]
        self.assertEqual((step["agent_id"], plan["jobs"][-1]["agent_id"]), ("DevB", "DevB"))
        self.assertEqual(step["inputs"], {"s1": "已确认计时偏差"})
        q.set_online("DevB", False)
        moved = q.collaboration.describe("P")["graph"]["nodes"][1]
        self.assertEqual((moved["agent_id"], moved["sources"]), ("DevC", step["sources"]))
        self.assertEqual(self.rows("SELECT remaining FROM plan_budget"), [(4,)])
        self.execute("DevC")
        self.assertIn("已确认计时偏差", self.model.call_args.args[0]["history"][-1]["text"])
        self.execute("Lead")
        self.assertEqual(q.collaboration.describe("P")["graph"]["state"], "done")

    def test_no_eligible_worker_keeps_original_until_reconnect(self):
        q = self.q
        q.collaboration.configure("room", self.root, {n: n for n in ("DevA", "DevB", "Outside", "Lead")})
        original, = self.plan()["jobs"]
        q.members["DevB"].permissions.set_access("readonly")
        q.set_online("DevA", False)
        self.assertEqual(self.rows("SELECT agent,state FROM runs"), [("DevA", "queued")])
        self.assertIsNone(q.claim("DevA"))
        q.set_online("DevA", True)
        self.assertEqual(q.claim("DevA")["task_id"], original["task_id"])
        self.model.assert_not_called()

    def test_load_breaks_tie_and_running_work_stays_bound(self):
        q = self.q
        self.plan()
        q.submit("busy", "room", "DevB", "分析", root=self.root)
        q.set_online("DevA", False)
        job = q.claim("DevC")
        self.assertIsNotNone(job)
        q.set_online("DevC", False)
        self.assertEqual(self.rows("SELECT agent,state FROM runs WHERE state='running'"), [("DevC", "running")])
        self.assertEqual(len(q.collaboration.describe("P")["jobs"]), 2)

    def test_requeued_written_and_manual_work_stays_bound(self):
        q = self.q
        self.plan()
        q.claim("DevA")
        with q.tx() as db:
            db.execute("UPDATE runs SET state='queued' WHERE state='running'")
        q.planner.submit("W", "room", "修改计时误差", leader="Lead", root=self.root, filename=self.source.name)
        with q.tx() as db:
            db.execute("UPDATE runs SET wrote=1 WHERE agent='DevB'")
        q.collaboration.plan("M", "room", "手工", [dict(node_id="s1", agent_id="DevA", prompt="手工")],
                             root=self.root)
        q.set_online("DevA", False)
        q.set_online("DevB", False)
        self.assertEqual(self.rows("SELECT agent,state FROM runs ORDER BY rowid"),
                         [("DevA", "queued"), ("DevB", "queued"), ("DevA", "queued")])

    def test_new_worker_requires_own_approval_and_cannot_be_swapped_after_grant(self):
        q = self.q
        self.plan()
        q.members["DevB"].permissions.set_access({"write": "ask"})
        q.set_online("DevA", False)
        ticket, = q.human.pending("room")
        self.assertEqual((ticket["agent"], ticket["path"]), ("DevB", self.source.name))
        self.assertIsNone(q.claim("DevB"))
        q.set_online("DevB", False)
        q.human.decide("room", ticket["id"], "approve")
        q.set_online("DevA", True)
        self.assertIsNone(q.claim("DevA"))
        self.assertIsNone(q.claim("DevC"))
        q.set_online("DevB", True)
        self.execute("DevB")
        self.assertEqual(self.source.read_bytes(), b"seconds = 60\n")

    def test_plan_review_binds_original_roster_even_after_approval(self):
        q = self.q
        q.members["Lead"].permissions.set_mode("Plan")
        self.plan()
        ticket, = q.human.pending("room")
        q.members["Lead"].permissions.set_mode("Edit")
        q.set_online("DevA", False)
        self.assertEqual(q.human.pending("room"), [ticket])
        q.human.decide("room", ticket["id"], "approve")
        q.set_online("DevA", False)
        self.assertEqual(self.rows("SELECT agent,state FROM runs"), [("DevA", "queued")])
        self.model.assert_not_called()
