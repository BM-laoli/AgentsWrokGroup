"""Ordinary parallel branches ask through the same per-turn gate as direct calls."""
from contextlib import closing

from orbit.agent import Permissions, PythonAgent
from orbit.scheduler import Scheduler
from tests.queue_harness import QueueHarness, reply


class ParallelApprovalTests(QueueHarness):
    def setUp(self):
        super().setUp()
        self.source = self.root / "timer.py"
        self.source.write_bytes(b"seconds = 10\n")
        team = {
            "Lead": PythonAgent("Lead", "coordinator", tool_grants=(), dispatch_members=("Dev", "Scout")),
            "Dev": PythonAgent("Dev", "reader", tool_grants=("read_file",),
                               permissions=Permissions(access={"read": "ask"})),
            "Scout": PythonAgent("Scout", "review", tool_grants=()),
        }
        self.q = self.enterContext(closing(Scheduler(self.store, members=team, global_limit=1)))
        self.model.side_effect = [
            dict(type="dispatch", targets={"Dev": "read timer", "Scout": "review request"}),
            dict(type="tool", name="read_file"), reply("scope checked", "Lead"),
            reply("revision checked", "Lead"), reply("combined"),
        ]
        self.q.submit("split", "team", "Lead", "read and review", root=self.root, filename=self.source.name)
        self.run_one("Lead")
        self.run_one("Dev")
        self.assertIn("read_file", self.model.call_args.args[0]["tools"])
        self.ticket, = self.q.human.pending("team")
        self.assertEqual((self.ticket["agent"], self.ticket["tools"]), ("Dev", ["read_file"]))
        self.assertNotEqual(self.ticket["task_id"], "split")
        self.assertEqual((self.ticket["plan_id"], self.ticket["node_id"], self.ticket["path"]),
                         ("split", "Dev", self.source.name))
        self.assertFalse(self.reads())

    def run_one(self, agent):
        job = self.q.claim(agent)
        self.assertIsNotNone(job, self.store.events("team"))
        self.q.execute(job)

    def reads(self):
        return [e for e in self.store.events("team")
                if e["type"] == "engineering" and e.get("name") == "read_file"]

    def test_wait_does_not_hold_slot_and_approved_branch_joins_once(self):
        self.run_one("Scout")
        self.assertIsNone(self.q.claim("Lead"))
        self.assertIsNone(self.q.claim("Dev"))
        self.q.human.decide("team", self.ticket["id"], "approve")
        self.run_one("Dev")
        self.assertEqual(len(self.reads()), 1)
        self.assertEqual(self.model.call_args.args[0]["observations"][0]["content"], "seconds = 10\n")
        self.run_one("Lead")
        self.assertEqual(self.q.collaboration.describe("split")["graph"]["state"], "done")
        self.assertEqual(self.model.call_count, 5)
        self.assertIsNone(self.q.active())
        self.assertFalse(self.q.human.pending("team"))

    def test_cancelling_plan_revokes_pending_branch(self):
        self.q.stop("split")
        self.assertFalse(self.q.human.pending("team"))
        with self.assertRaises(ValueError):
            self.q.human.decide("team", self.ticket["id"], "approve")
        self.assertIsNone(self.q.active())
        self.assertFalse(self.reads())
        self.assertFalse(self.rows("SELECT * FROM human_turns"))

    def test_reject_does_not_deliver_an_incomplete_join(self):
        self.q.human.decide("team", self.ticket["id"], "reject")
        self.run_one("Scout")
        self.assertIsNone(self.q.claim("Lead"))
        self.assertFalse(self.reads())
        self.assertEqual(self.q.collaboration.describe("split")["graph"]["state"], "blocked")
