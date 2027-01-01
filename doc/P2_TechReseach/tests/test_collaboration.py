"""R07/R08 across real SQLite queue boundaries, including restart and web submission."""
from contextlib import closing
from http.client import HTTPConnection
from http.server import HTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from unittest import TestCase
from uuid import uuid4

import demo
import webapp
from orbit import dag, routing
from orbit.room import snapshot
from orbit.scheduler import Conflict, QueueFull, Scheduler
from tests.queue_harness import QueueHarness, race, reply
from tests.test_webapp import LocalModel, serving


class CollaborationTests(QueueHarness):
    def dispatch(self, key="K", thread="group"):
        return self.q.collaboration.dispatch(key, thread, "one @Atlas", {"Byte": "DEV", "Pico": "TEST"},
                                             join="Atlas", root=self.root)

    def scoped_scheduler(self):
        # The groups below intentionally have no skills or external tools.
        agents = {k: demo.PythonAgent(k, k) for k in demo.AGENTS}
        self.q = self.enterContext(closing(Scheduler(self.store, members=agents)))
        return self.q

    def test_direct_replies_to_named_join_wait_for_all_branches(self):
        q = self.scoped_scheduler()
        work = q.collaboration
        work.configure("G", self.root, {"Byte": "开发", "Atlas": "设计", "Pico": "统筹"})
        ticket = work.dispatch("K", "G", "协作", ["Byte", "Atlas"], join="@统筹", root=self.root)
        # A rename must not change the already resolved collector ID.
        work.configure("G", self.root, {"Byte": "开发", "Atlas": "统筹", "Pico": "验收"})
        self.model.side_effect = [reply("code-701", "Pico"), reply("plan-802", "Pico"), reply("ok")]
        q.execute(q.claim("Byte"))
        self.assertIsNone(q.claim("Pico"))
        q.execute(q.claim("Atlas"))
        join = q.claim("Pico")
        self.assertIsNotNone(join)
        q.execute(join)
        self.assertIsNone(q.claim("Pico"))
        result = work.describe("K")
        self.assertEqual(result["graph"]["state"], "done")
        self.assertEqual([j["agent_id"] for j in result["jobs"]], ["Byte", "Atlas", "Pico"])
        self.assertEqual(join["task_id"], result["jobs"][-1]["task_id"])
        history = self.model.call_args.args[0]["history"]
        self.assertEqual(len(history), 1)
        for value in ("code-701", "plan-802"):
            self.assertEqual(history[0]["text"].count(value), 1)
        with q.tx() as db:
            self.assertTrue(routing.message(db, ticket["message_id"])["all_delivered"])

    def test_foreign_agent_in_dynamic_batch_rolls_back_all_work(self):
        q = self.scheduler()
        work = q.collaboration
        work.configure("G", self.root, {"Byte": "开发", "Pico": "验收"})
        work.configure("other", self.root, {"Atlas": "开发"})
        work.plan("K", "G", "任务", [dict(node_id="S", agent_id="Byte", prompt="开始")],
                  root=self.root, auto_seal=False)
        local = dict(node_id="L", agent_id="Pico", prompt="核对")
        foreign = dict(node_id="X", agent_id="Atlas", prompt="汇总", depends_on=["L"])
        before = work.describe("K")
        with self.assertRaisesRegex(routing.RoutingError, "不在群"):
            with work.change("K") as db:
                dag.add(db, "K", "extend", [local, foreign])
        self.assertEqual(work.describe("K"), before)
        self.assertIsNone(q.claim("Pico"))
        with work.change("K") as db:
            dag.add(db, "K", "extend", [local])
        self.assertEqual([j["node_id"] for j in work.describe("K")["jobs"]], ["S", "L"])

    def test_removed_id_cannot_silently_turn_into_a_display_name(self):
        q = self.scoped_scheduler()
        work = q.collaboration
        work.configure("G", self.root, {"Byte": "开发", "Pico": "验收"})
        q.submit("K", "G", "Byte", "委派", root=self.root)

        def change_while_deciding(*_):
            work.configure("G", self.root, {"Byte": "开发", "Atlas": "Pico"})
            return reply("只交给原来的验收人", "Pico")

        self.model.side_effect = change_while_deciding
        q.execute(q.claim("Byte"))
        self.assertEqual(self.model.call_count, 1)
        self.assertIsNone(q.claim("Atlas"))
        self.assertEqual(self.rows("SELECT agent,state FROM runs"), [("Byte", "failed")])

    def test_revoked_sender_cannot_create_a_file_from_a_late_decision(self):
        q = self.scoped_scheduler()
        work = q.collaboration
        work.configure("G", self.root, {"Byte": "开发", "Pico": "验收"})
        ticket = work.dispatch("K", "G", "写入", ["Byte"], root=self.root)

        def revoke(*_):
            work.configure("G", self.root, {"Pico": "验收"})
            return dict(type="tool", name="write_file", path="late.py", content="v = 1")

        self.model.side_effect = revoke
        q.execute(q.claim("Byte"))
        self.assertEqual(self.model.call_count, 1)
        self.assertFalse((self.root / "late.py").exists())
        self.assertEqual(work.describe("K")["graph"]["state"], "blocked")
        with q.tx() as db:
            item, = routing.message(db, ticket["message_id"])["deliveries"]
            self.assertEqual(item["state"], "undeliverable")

    def test_removal_stops_queued_and_claimed_work_only_in_its_group(self):
        q = self.scoped_scheduler()
        work = q.collaboration
        roster = {"Byte": "开发", "Pico": "验收"}
        for group in ("G1", "G2"):
            work.configure(group, self.root, roster)
        q.submit("old", "G1", "Byte", "已经领取", root=self.root)
        claimed = q.claim("Byte")
        q.submit("queued", "G1", "Byte", "仍在排队", root=self.root)
        q.submit("other", "G2", "Byte", "独立派单", root=self.root)
        work.plan("P", "G1", "旧分支", [
            dict(node_id="S", agent_id="Byte", prompt="开发"),
            dict(node_id="J", agent_id="Pico", prompt="汇总", depends_on=["S"])], root=self.root)
        work.configure("G1", self.root, {"Pico": "验收"})
        work.configure("G1", self.root, roster)
        self.assertIsNone(q.claim("Byte"))  # The old claim still holds its slot.
        q.execute(claimed)
        self.model.assert_not_called()
        self.assertEqual(work.describe("P")["graph"]["state"], "blocked")
        self.assertIsNone(q.claim("Pico"))
        q.submit("new", "G1", "Byte", "重新派单", root=self.root)
        for key in ("other", "new"):
            job = q.claim("Byte")
            self.assertEqual(job["task_id"], key)
            q.execute(job)
        self.assertIsNone(q.active())
        self.assertEqual(self.model.call_count, 2)

    def test_tool_events_have_the_registered_id_not_the_shared_role(self):
        members = {"B1": demo.PythonAgent("Byte", "开发"), "B2": demo.PythonAgent("Byte", "开发")}
        q = self.enterContext(closing(Scheduler(self.store, members=members)))
        q.collaboration.configure("G", self.root, {"B1": "Byte", "B2": "Byte"})
        (self.root / demo.FILE).write_bytes(b"v = 1")
        self.model.side_effect = [dict(type="tool", name="read_file"), reply("v=1")]
        q.submit("K", "G", "B2", "读文件", root=self.root)
        q.execute(q.claim("B2"))
        events, _ = snapshot(self.store.path, "G")
        self.assertEqual([e["agent"] for e in events if "call_id" in e], ["B2", "B2"])
        self.assertEqual(events[-1]["agent"], "B2")

    def test_parallel_join_and_idempotence(self):
        q = self.scheduler()
        both = Barrier(2, timeout=8)
        seen = {}

        def work(req, creds):
            name = req["agent"]
            seen[name] = req["history"]
            if name != "Atlas":
                both.wait()
            return reply("result-" + name)

        self.model.side_effect = work
        a, b = race([1, 2], lambda _: self.dispatch(thread=""))
        self.assertEqual(a, b)
        self.assertEqual(len(a["jobs"]), 2)
        with self.assertRaises(Conflict):
            q.submit("K", "", "Byte", "override")
        with self.assertRaises(Conflict):
            q.collaboration.dispatch("K", a["thread"], "altered", ["Byte"], root=self.root)
        q.start()
        self.drained()
        self.assertEqual(self.model.call_count, 3)
        self.assertEqual(seen["Byte"], [dict(sender=demo.USER, text="@Byte DEV")])
        self.assertEqual(seen["Pico"], [dict(sender=demo.USER, text="@Pico TEST")])
        self.assertEqual(len(seen["Atlas"]), 1)
        for value in ("result-Byte", "result-Pico"):
            self.assertEqual(seen["Atlas"][0]["text"].count(value), 1)
        graph = q.collaboration.describe("K")["graph"]
        self.assertEqual(graph["state"], "done")
        with q.tx() as db:
            self.assertTrue(routing.message(db, a["message_id"])["all_delivered"])
        events, active = snapshot(self.store.path, a["thread"])
        self.assertFalse(active)
        self.assertEqual(sum(e.get("agent") == demo.USER and e["type"] == "message" for e in events), 1)
        self.assertEqual(self.dispatch(thread=""), a)
        self.assertIsNone(q.active())

    def test_restart_after_final_branch_before_join(self):
        q = self.q = Scheduler(self.store)
        with closing(q):
            self.dispatch()
            q.execute(q.claim("Pico"))
            self.assertIsNone(q.claim("Atlas"))
            q.execute(q.claim("Byte"))
        q = self.scheduler()
        self.assertIsNone(q.claim("Byte"))
        job = q.claim("Atlas")
        self.assertIsNotNone(job)
        q.execute(job)
        self.assertIsNone(q.claim("Atlas"))
        self.assertEqual(self.model.call_count, 3)
        self.assertEqual(q.collaboration.describe("K")["graph"]["state"], "done")

    def test_membership_rechecked_and_project_scoped(self):
        members = {key: demo.PythonAgent("Byte", "dev-" + key) for key in ("B1", "B2")}
        self.q = q = Scheduler(self.store, members=members)
        self.addCleanup(q.close)
        w = q.collaboration
        w.configure("G1", self.root, {"B1": "Byte"})
        w.configure("G2", self.root / "P2", {"B2": "Byte"})
        a = w.dispatch("X", "G1", "old", ["@Byte"], root=self.root)
        w.dispatch("Y", "G2", "new", ["@Byte"], root=self.root / "P2")
        w.configure("G1", self.root, {"B2": "Byte"})
        with self.assertRaises(ValueError):
            w.dispatch("Z", "G1", "wrong root", ["B2"], root=self.root / "P2")
        with self.assertRaises(ValueError):
            q.submit("Z", "G1", "B1", "removed", root=self.root)
        q.start()
        self.drained()
        self.assertEqual(self.model.call_count, 1)
        req = self.model.call_args.args[0]
        self.assertIn("dev-B2", req["system"])
        self.assertIn("P2", req["system"])
        self.assertEqual(req["history"], [dict(sender=demo.USER, text="@B2 new")])
        with q.tx() as db:
            first = routing.message(db, a["message_id"])["deliveries"][0]
            self.assertEqual((first["agent_id"], first["state"]), ("B1", "undeliverable"))
        self.assertEqual(w.describe("X")["graph"]["state"], "blocked")
        self.assertEqual(w.describe("Y")["graph"]["state"], "done")

    def test_failed_admission_rolls_back_original_and_both_nodes(self):
        self.q = q = Scheduler(self.store, queue_limit=1)
        self.addCleanup(q.close)
        self.submit("busy", agent="Pico")
        with self.assertRaises(QueueFull):
            self.dispatch()
        self.assertEqual(self.rows("SELECT id FROM tasks"), [("busy",)])
        self.assertFalse(self.rows("SELECT * FROM plans"))
        self.assertFalse(self.rows("SELECT * FROM routing_messages"))
        q.stop("busy")
        self.assertEqual(len(self.dispatch()["jobs"]), 2)

    def test_graph_cancel_during_execution_does_not_wake_join(self):
        self.q = q = Scheduler(self.store, global_limit=1)
        self.addCleanup(q.close)
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def work(req, creds):
            started.set()
            self.assertTrue(release.wait(8))
            return reply("late")

        self.model.side_effect = work
        self.dispatch()
        q.start()
        self.assertTrue(started.wait(8))
        q.collaboration.cancel("K")
        release.set()
        self.drained()
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual(q.collaboration.describe("K")["graph"]["state"], "cancelled")
        with q.tx() as db:
            msg = routing.history(db, "group")[0]
            self.assertEqual([d["state"] for d in msg["deliveries"]], ["cancelled", "cancelled"])
        self.assertEqual(self.rows("SELECT state FROM runs"), [("stopped",), ("stopped",)])

    def test_host_adds_new_dependency_before_last_completion(self):
        q = self.scheduler()
        w = q.collaboration
        w.plan("P", "group", "PET", [
            dict(node_id="S", agent_id="Byte", prompt="develop"),
            dict(node_id="I", agent_id="Atlas", prompt="integrate", depends_on=["S"])], root=self.root)
        with w.change("P") as db:
            dag.add(db, "P", "change", [dict(node_id="A", agent_id="Pico", prompt="review")])
            dag.depend(db, "P", "I", "A")
        q.execute(q.claim("Byte"))
        self.assertIsNone(q.claim("Atlas"))
        q.execute(q.claim("Pico"))
        q.execute(q.claim("Atlas"))
        self.assertEqual(w.describe("P")["graph"]["state"], "done")
        self.assertEqual(self.model.call_count, 3)

    def test_attempt_waits_for_own_child_on_one_slot(self):
        q = self.scheduler()
        w = q.collaboration
        parent = w.plan("P", "group", "clock", [
            dict(node_id="S", agent_id="Byte", prompt="develop")], root=self.root)
        initial = parent["jobs"][0]
        with w.change("P") as db:
            dag.wait_for(db, initial["attempt_id"], "new", [
                dict(node_id="C", agent_id="Byte", prompt="check")])
        self.model.side_effect = [reply("child-result"), reply("final")]
        q.start()
        self.drained()
        self.assertEqual(self.model.call_count, 2)
        self.assertIn("child-result", self.model.call_args.args[0]["history"][-1]["text"])
        out = w.describe("P")
        self.assertEqual([j["node_id"] for j in out["jobs"]], ["S", "C", "S"])
        self.assertEqual(out["graph"]["state"], "done")

    def test_contract_and_dynamic_branch_through_queue(self):
        q = self.scheduler()
        w = q.collaboration
        first = w.plan("P", "group", "release", [
            dict(node_id="measure", agent_id="Pico", prompt="measure", retries=1,
                 requires={"valid": True})], root=self.root, auto_seal=False)
        self.model.side_effect = [reply('{"valid":false}'), reply('{"valid":true,"error":1.01}'), reply("ok")]
        q.execute(q.claim("Pico"))
        self.assertIsNone(q.claim("Byte"))
        q.execute(q.claim("Pico"))
        measurement = w.describe("P")["jobs"][-1]["attempt_id"]
        self.assertNotEqual(first["jobs"][0]["attempt_id"], measurement)
        with w.change("P") as db:
            dag.branch(db, measurement, "route", lambda result: [
                dict(node_id="fix", agent_id="Byte" if result["error"] > 1 else "Atlas", prompt="repair")])
        self.assertIsNone(q.claim("Atlas"))
        q.execute(q.claim("Byte"))
        self.assertIn("1.01", self.model.call_args.args[0]["history"][0]["text"])
        with w.change("P") as db:
            dag.seal(db, "P")
        self.assertEqual(w.describe("P")["graph"]["state"], "done")

    def test_web_dispatch_replay_and_reject_fake_sender(self):
        self.model.side_effect = lambda req, creds: reply(req["agent"] + "-result")
        with serving(webapp.make_server(0, self.store.path, root=self.root)) as server:
            server.store.credentials = lambda: dict(api_key="test-secret")

            def post(payload, expected=200):
                with closing(HTTPConnection(*server.server_address, timeout=10)) as conn:
                    conn.request("POST", "/api/dispatch", json.dumps(payload), {"Content-Type": "application/json"})
                    with conn.getresponse() as res:
                        answer = json.load(res)
                        self.assertEqual(res.status, expected, answer)
                        return answer

            payload = dict(thread="", request_id=uuid4().hex,
                           targets={"Byte": "code @Pico", "Pico": "test"}, join="Atlas")
            post(dict(payload, sender="Pico"), 400)
            post(dict(payload, targets={"Byte": "test-secret", "Pico": "run"}), 400)
            receipt = post(payload)
            self.q = server.scheduler
            self.drained()
            self.assertEqual(post(payload)["thread"], receipt["thread"])
            self.assertEqual(self.model.call_count, 3)
            events, _ = snapshot(self.store.path, receipt["thread"])
            self.assertEqual(events[-1]["state"], "done")
            self.assertEqual([e["agent"] for e in events if e["type"] == "message"].count("Atlas"), 1)


class PiCollaborationTests(TestCase):
    def test_real_pi_parallel_measurement_and_summary_handoff(self):
        with TemporaryDirectory() as tmp, serving(HTTPServer(("127.0.0.1", 0), LocalModel)) as model:
            model.calls = []
            with serving(webapp.make_server(0, Path(tmp) / "test.db", root=Path(tmp))) as app:
                app.store.credentials = lambda: dict(api_key="local-test-key", model="mock",
                    base_url=f"http://127.0.0.1:{model.server_port}/v1")
                payload = dict(targets={"Byte": "计时原理", "Pico": "休眠 60 秒扣 18 秒"}, join="Atlas")
                with closing(HTTPConnection(*app.server_address, timeout=60)) as conn:
                    conn.request("POST", "/api/dispatch", json.dumps(payload), {"Content-Type": "application/json"})
                    receipt = json.load(conn.getresponse())
                    conn.request("GET", "/api/watch/" + receipt["thread"])
                    events = [json.loads(line) for line in conn.getresponse()]
                self.assertEqual(events[-1]["type"], "done")
                graph = app.scheduler.collaboration.describe(receipt["plan_id"])["graph"]
                self.assertEqual(graph["state"], "done", graph["blockers"])
                self.assertEqual([c["agent"] for c in model.calls[-2:]], ["Atlas", "Byte"])
                self.assertEqual(len(model.calls), 5)
                summary = model.calls[-2]["history"][-1]["text"]
                self.assertIn("误差 42 秒", summary)
                self.assertIn("截止时间", summary)
