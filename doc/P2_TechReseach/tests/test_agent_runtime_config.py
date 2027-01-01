"""Exercise a JSON-only roster against the real queue and loopback HTTP server."""
from contextlib import closing
from http.client import HTTPConnection
import json
from unittest.mock import patch

import demo
import webapp
from orbit.registry import load_registry
from orbit.scheduler import Scheduler
from tests.queue_harness import QueueHarness, reply
from tests.test_webapp import serving

ROSTER = ("Iris", "Quill", "Lumen")


class AgentRuntimeConfigTests(QueueHarness):
    def setUp(self):
        super().setUp()  # Temporary store and patched orbit.agent.pi for every worker.
        bridge = self.enterContext(patch("orbit.agent.node", side_effect=AssertionError("offline only")))
        self.addCleanup(bridge.assert_not_called)
        path = self.root / "agents.json"
        path.write_text(json.dumps({"agents": [
            dict(id="Iris", role="Reader", prompt="Report the revision.", tools=["read_file"], capacity=2),
            dict(id="Quill", role="Reviewer"),
            dict(id="Lumen", role="Coordinator", dispatch_members=["Iris", "Quill"]),
        ]}), encoding="utf8")
        self.registry = load_registry(path)
        self.addCleanup(self.assert_custom_roster)

    def scheduler(self):
        self.q = self.enterContext(closing(Scheduler(self.store, registry=self.registry)))
        return self.q

    def assert_custom_roster(self):
        for call in self.model.call_args_list:
            request = call.args[0]
            self.assertIn(request["agent"], ROSTER)
            self.assertCountEqual(request["peers"], ROSTER)
            self.assertNotRegex(json.dumps(request, ensure_ascii=False), "Atlas|Byte|Pico")

    def claim(self, name):
        job = self.q.claim(name)
        self.assertIsNotNone(job, self.store.events("group"))
        self.assertEqual(job["agent"], name)
        return job

    def test_declared_read_and_handoff(self):
        q = self.scheduler()
        (self.root / demo.FILE).write_bytes(b"revision = 73\n")
        self.model.side_effect = [dict(type="tool", name="read_file"),
                                  reply("Check revision 73", "Quill"), reply("Verified")]
        self.submit("inspect", "Iris")
        q.execute(self.claim("Iris"))
        q.execute(self.claim("Quill"))

        first, after_read, review = [call.args[0] for call in self.model.call_args_list]
        self.assertIn("Report the revision.", first["system"])
        self.assertEqual(first["tools"], ["read_file"])
        self.assertEqual(after_read["observations"][0]["content"], "revision = 73\n")
        self.assertEqual(review["history"][-1], dict(sender="Iris", text="@Quill Check revision 73"))
        self.assertEqual(review["tools"], [])
        self.assertEqual(self.rows("SELECT agent,state FROM runs ORDER BY trigger_seq"),
                         [("Iris", "handed_off"), ("Quill", "done")])

    def test_host_rejects_undeclared_write(self):
        q = self.scheduler()
        self.model.return_value = dict(type="tool", name="write_file", path="blocked.txt", content="bad")
        self.submit("write", "Iris")
        q.execute(self.claim("Iris"))
        self.assertEqual(self.rows("SELECT state FROM runs"), [("failed",)])
        self.assertIn("未授权工具：write_file", self.store.events("group")[-1]["message"])
        self.assertFalse((self.root / "blocked.txt").exists())

    def test_configured_writer_can_only_save_its_own_previous_code(self):
        path = self.root / "agents.json"
        config = json.loads(path.read_text(encoding="utf8"))
        writer = next(a for a in config["agents"] if a["id"] == "Quill")
        writer["tools"] = ["write_file"]
        path.write_text(json.dumps(config), encoding="utf8")
        self.registry = load_registry(path)
        q = self.scheduler()
        self.model.side_effect = [
            reply("```python\nselected = 73\n```"), reply("```python\nselected = 0\n```"),
            dict(type="tool", name="write_file", path="saved.py", source="previous_python"),
            reply("Saved"),
        ]
        for task, member in [("draft", "Quill"), ("other", "Iris"), ("save", "Quill")]:
            self.submit(task, member)
            q.execute(self.claim(member))
        self.assertEqual((self.root / "saved.py").read_bytes(), b"selected = 73\n")
        self.assertIsNone(q.active())

    def test_no_implicit_dispatch_for_minimal_member(self):
        q = self.scheduler()
        self.model.return_value = dict(type="dispatch", targets={"Iris": "read", "Lumen": "check"})
        self.submit("denied", "Quill")
        q.execute(self.claim("Quill"))
        self.assertFalse(self.model.call_args.args[0].get("canDispatch"))
        self.assertEqual(self.rows("SELECT agent,state FROM runs"), [("Quill", "failed")])
        self.assertFalse(self.rows("SELECT id FROM plans"))

    def test_coordinator_dispatches_parallel_branches_and_joins_once(self):
        q = self.scheduler()
        targets = {"Iris": "find revision", "Quill": "check scope"}
        self.model.side_effect = [dict(type="dispatch", targets=targets), reply("rev-73", "Lumen"),
                                  reply("scope-ok", "Lumen"), reply("Verified revision 73")]
        self.submit("split", "Lumen")
        q.execute(self.claim("Lumen"))
        request = self.model.call_args.args[0]
        self.assertTrue(request["canDispatch"])
        self.assertCountEqual(request["dispatchMembers"], targets)

        # Both branches must be claimable before either one returns a result.
        reader, reviewer = self.claim("Iris"), self.claim("Quill")
        q.execute(reader)
        self.assertEqual(self.model.call_args.args[0]["history"][-1]["sender"], "Lumen")
        self.assertIsNone(q.claim("Lumen"))
        q.execute(reviewer)
        q.execute(self.claim("Lumen"))
        summary = self.model.call_args.args[0]
        self.assertFalse(summary.get("canDispatch"))
        self.assertEqual(json.loads(summary["history"][-1]["text"].splitlines()[-1]),
                         {"Iris": "rev-73", "Quill": "scope-ok"})
        graph = q.collaboration.describe("split")["graph"]
        self.assertEqual(graph["owner"], "Lumen")
        self.assertEqual(graph["state"], "done")
        self.assertIsNone(q.active())

    def test_http_submit_dispatch_and_unknown_ids(self):
        server = self.enterContext(serving(webapp.make_server(
            port=0, path=self.store.path, root=self.root, registry=self.registry)))
        server.store.credentials = lambda: {"api_key": ""}
        self.q = server.scheduler
        self.assertEqual(self.q.capacities, {"Iris": 2, "Quill": 1, "Lumen": 1})

        def request(route, status=200, **body):
            with closing(HTTPConnection(*server.server_address, timeout=5)) as conn:
                if body:
                    conn.request("POST", "/api/" + route, json.dumps(body), {"Content-Type": "application/json"})
                else:
                    conn.request("GET", "/api/" + route)
                with conn.getresponse() as response:
                    data = json.load(response)
                    self.assertEqual(response.status, status, data)
                    return data

        agents = request("status")["agents"]
        self.assertIsInstance(agents, list)
        self.assertCountEqual(agents, ROSTER)
        targets = {"Iris": "read", "Quill": "check"}
        request("submit", 400, at="Atlas", text="inspect")
        request("dispatch", 400, targets={"Iris": "read", "Missing": "check"})
        request("dispatch", 400, targets=targets, join="Missing")
        self.assertFalse(self.rows("SELECT id FROM runs"))
        self.model.assert_not_called()

        task = request("submit", at="Iris", text="inspect")
        self.drained()
        self.assertEqual(self.rows("SELECT task_id,agent,state FROM runs"), [(task["task_id"], "Iris", "done")])
        plan = request("dispatch", targets=targets, join="Lumen")
        self.drained()
        self.assertCountEqual([job["agent_id"] for job in plan["jobs"]], targets)
        self.assertEqual(self.q.collaboration.describe(plan["plan_id"])["graph"]["state"], "done")
        self.assertEqual(self.model.call_args.args[0]["agent"], "Lumen")
