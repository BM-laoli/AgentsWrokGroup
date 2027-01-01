"""Reload a running local queue using only temporary rosters and scripted turns."""
import json

from orbit.registry import load_registry
from orbit.routing import RoutingError
from orbit.scheduler import Scheduler
from orbit.tasks import Conflict
from tests.queue_harness import QueueHarness, reply


class RegistryReloadTests(QueueHarness):
    def config(self, *agents):
        path = self.root / "agents.json"
        path.write_text(json.dumps({"agents": agents}), encoding="utf8")
        return path

    def setUp(self):
        super().setUp()
        self.reader = dict(id="Iris", role="记录", mcp=["measure"])
        self.reviewer = dict(id="Nova", role="复核", tools=["read_file"])
        self.q = Scheduler(self.store, registry=load_registry(self.config(self.reader)))
        self.addCleanup(self.q.close)

    def test_add_during_turn_without_restart_or_group_expansion(self):
        q = self.q
        q.collaboration.configure("group", self.root, {"Iris": "记录员"})
        q.start()
        worker, member = q.workers[0], q.members["Iris"]
        self.block(["original", "new"])
        self.submit("original", "Iris")
        self.assertEqual(self.started.get(timeout=5), "original")
        with self.assertRaises(Conflict):
            q.reload_agents(self.config(dict(self.reader, mode="Chat"), self.reviewer))
        self.assertNotIn("Nova", q.members)
        q.reload_agents(self.config(self.reader, self.reviewer))
        self.assertIs(q.members["Iris"], member)
        self.assertIs(q.workers[0], worker)
        self.assertTrue(worker.is_alive())
        with self.assertRaises(RoutingError):
            self.submit("outside", "Nova")
        q.submit("new", "direct", "Nova", "new", root=self.root)
        self.assertEqual(self.started.get(timeout=5), "new")
        self.completed(["original", "new"], peak=2)

    def test_update_definition_and_handoff_preserve_presence(self):
        q = self.q
        q.start()
        q.set_online("Iris", False)
        reader = dict(id="Iris", role="审阅", prompt="核对版本", mode="Plan", plan_read=True)
        q.reload_agents(self.config(reader, self.reviewer))
        self.assertIn("Iris", q.offline)
        self.assertFalse(q.members["Iris"].mcp_tools)
        self.model.side_effect = [reply("转交", "Nova"), reply("完成")]
        self.submit("read", "Iris")
        q.set_online("Iris", True)
        self.drained()
        first, second = [call.args[0] for call in self.model.call_args_list]
        self.assertIn("审阅", first["system"])
        self.assertIn("核对版本", first["system"])
        self.assertEqual(first["tools"], ["read_file"])
        self.assertEqual(second["agent"], "Nova")
        self.assertEqual(self.rows("SELECT state FROM runs ORDER BY trigger_seq"), [("handed_off",), ("done",)])

    def test_live_capacity_growth_shrink_and_reuse(self):
        q = self.q
        q.start()
        self.block(["one", "two"])
        self.submit("one", "Iris")
        self.assertEqual(self.started.get(timeout=5), "one")
        self.submit("two", "Iris")
        self.snapshot(["one"], ["two"])
        larger = dict(self.reader, capacity=2)
        q.reload_agents(self.config(larger))
        self.assertEqual(self.started.get(timeout=5), "two")
        workers = q.workers.copy()
        q.reload_agents(self.config(self.reader))
        self.assertEqual(q.capacities["Iris"], 1)
        self.snapshot(["one", "two"], [])
        q.reload_agents(self.config(larger))
        self.assertEqual(q.workers, workers)
        self.completed(["one", "two"], peak=2)

    def test_invalid_roster_deletion_and_profile_change_leave_old_worker_usable(self):
        q = self.q
        q.start()
        members, capacities, wake = q.members, q.capacities, q.wake
        worker, = q.workers
        for specs in (
            (dict(self.reader, capacity=2), self.reviewer, dict(id="Bad", role="x", capacity=0)),
            (self.reviewer,),
            (self.reader, dict(self.reviewer, profile="unused.sqlite")),
        ):
            with self.subTest(specs=specs), self.assertRaises(ValueError):
                q.reload_agents(self.config(*specs))
            self.assertIs(q.members, members)
            self.assertIs(q.capacities, capacities)
            self.assertIs(q.wake, wake)
            self.assertEqual(q.workers, [worker])
        q.notify_all()
        self.submit("still-live", "Iris")
        self.drained()
        self.assertEqual(self.rows("SELECT agent,state FROM runs"), [("Iris", "done")])

    def test_pending_reply_target_protected_before_start(self):
        q = self.q
        q.reload_agents(self.config(self.reader, self.reviewer))
        self.assertFalse(q.workers)
        self.submit("question", "Iris", wait_for_reply="Nova")
        with self.assertRaisesRegex(Conflict, "Nova"):
            q.reload_agents(self.config(self.reader, dict(self.reviewer, tools=[])))
        q.start()
        self.drained()
        self.assertEqual(self.rows("SELECT state FROM runs"), [("done",)])

    def test_downstream_member_protected_until_plan_finishes(self):
        q = self.q
        q.reload_agents(self.config(self.reader, self.reviewer))
        q.collaboration.dispatch("plan", "team", "核对", ["Iris"], join="Nova", root=self.root)
        self.assertEqual(self.rows("SELECT agent FROM runs"), [("Iris",)])
        path = self.config(self.reader, dict(self.reviewer, tools=[]))
        with self.assertRaisesRegex(Conflict, "Nova"):
            q.reload_agents(path)
        q.start()
        self.drained()
        self.assertEqual(q.collaboration.describe("plan")["graph"]["state"], "done")
        q.reload_agents(path)
        self.assertEqual(q.members["Nova"].tool_grants, ())
