"""Offline checks at the Scheduler -> PythonAgent request boundary."""
from contextlib import closing
import json

from orbit import memory
from orbit.registry import load_registry
from orbit.scheduler import Scheduler
from tests.queue_harness import QueueHarness, reply


class MemoryRuntimeTests(QueueHarness):
    def step(self, name):
        job = self.q.claim(name)
        self.assertIsNotNone(job)
        before = self.model.call_count
        self.q.execute(job)
        self.assertEqual(self.model.call_count, before + 1, self.store.events(job["thread"]))
        return self.model.call_args.args[0]

    def test_group_and_project_isolation_after_restart_and_replay(self):
        other = self.root / "another"
        other.mkdir()
        with closing(Scheduler(self.store)) as q:
            with q.tx() as db:
                memory.put(db, self.root, "policy", "shared-v1")
                memory.put(db, self.root, "policy", "private-v1", thread="a")
            q.submit("first", "a", "Byte", "inspect", root=self.root)
            q.submit("peer", "b", "Byte", "inspect", root=self.root)
            q.submit("other", "a", "Byte", "inspect", root=other)
            with q.tx() as db:
                memory.put(db, self.root, "policy", "shared-v2")
                memory.remove(db, self.root, "policy", thread="a")
        q = self.scheduler()
        q.submit("first", "a", "Byte", "inspect", root=self.root)
        q.submit("next", "a", "Byte", "inspect", root=self.root)
        first, peer, other, latest = [self.step("Byte") for _ in range(4)]
        self.assertEqual(first["memory"]["group"][0]["text"], "private-v1")
        self.assertEqual(first["memory"]["project"][0]["text"], "shared-v1")
        self.assertEqual(peer["memory"], {"project": first["memory"]["project"]})
        self.assertNotIn("memory", other)
        self.assertEqual(list(latest["memory"]), ["project"])
        self.assertEqual(latest["memory"]["project"][0]["text"], "shared-v2")
        self.assertNotIn("private-v1", str(first["history"]) + first["system"] + str(self.store.events("a")))
        self.assertIsNone(q.active())

    def test_handoff_and_graph_use_the_receiving_members_permissions(self):
        path = self.root / "agents.json"
        path.write_text(json.dumps({"agents": [
            dict(id="Lead", role="review", read_group_memory=False, read_project_memory=False),
            dict(id="A", role="editor", read_project_memory=False),
            dict(id="B", role="editor", read_group_memory=False),
        ]}), encoding="utf8")
        self.q = q = self.enterContext(closing(Scheduler(self.store, registry=load_registry(path))))
        with q.tx() as db:
            memory.put(db, self.root, "local", "group-only", thread="group")
            memory.put(db, self.root, "shared", "project-only")
        self.model.side_effect = [reply("handoff", "B"), reply("done"), reply("A"), reply("B"), reply("joined")]
        self.submit("direct", "A")
        a, b = self.step("A"), self.step("B")
        self.assertEqual(list(a["memory"]), ["group"])
        self.assertEqual(list(b["memory"]), ["project"])
        self.assertNotIn("group-only", str(b))
        q.collaboration.dispatch("plan", "group", "split", {"A": "one", "B": "two"},
                                 join="Lead", root=self.root)
        self.assertEqual(self.step("A")["memory"], a["memory"])
        self.assertEqual(self.step("B")["memory"], b["memory"])
        self.assertNotIn("memory", self.step("Lead"))
        self.assertEqual(q.collaboration.describe("plan")["graph"]["state"], "done")

    def test_delegation_takes_a_new_snapshot_and_resumes_the_original_one(self):
        q = self.scheduler()
        with q.tx() as db:
            memory.put(db, self.root, "standard", "original", thread="group")
        self.submit("parent", "Byte", wait_for_reply="Pico")
        self.model.side_effect = [reply("review", "Pico"), reply("ready", "Byte"), reply("done")]
        initial = self.step("Byte")
        parent, = self.rows("SELECT id FROM runs WHERE task_id='parent'")[0]
        with q.tx() as db:
            memory.put(db, self.root, "standard", "updated", thread="group")
        q.delegate(parent, "child")
        child = self.step("Pico")
        resumed = self.step("Byte")
        self.assertEqual(child["memory"]["group"][0]["text"], "updated")
        self.assertEqual(initial["memory"]["group"][0]["text"], "original")
        self.assertEqual(resumed["memory"], initial["memory"])
        self.assertEqual(resumed["history"][-1]["text"], "@Byte ready")
        self.assertIsNone(q.active())

    def test_history_and_memory_share_budget_without_rewriting_events(self):
        q = self.scheduler()
        with q.tx() as db:
            for i in range(20):
                memory.put(db, self.root, f"note{i}", "约定" * 220, thread="group")
        self.model.return_value = reply("旧稿" * 3500)
        self.submit("past")
        self.step("Byte")
        self.model.return_value = reply("done")
        self.submit("review")
        request = self.step("Byte")
        history = request["history"]
        notes = json.dumps(request["memory"], ensure_ascii=False, separators=(",", ":"))
        self.assertLessEqual(len(notes), 3000)
        self.assertLessEqual(len(notes) + sum(len(m["sender"]) + len(m["text"]) for m in history), 14000)
        self.assertEqual(history[-1]["text"], "@Byte review")
        self.assertIn("旧稿" * 3500, str(self.store.events("group")))
        self.assertEqual(self.model.call_count, 2)

    def test_reusing_code_reads_original_instead_of_the_compressed_prompt(self):
        q = self.scheduler()
        source = "payload = '" + "x" * 2000 + "'"
        self.model.side_effect = [
            reply(f"```python\n{source}\n```"),
            dict(type="tool", name="write_file", path="result.py", source="previous_python"),
            reply("saved"),
        ]
        self.submit("draft")
        self.step("Byte")
        self.submit("save")
        q.execute(q.claim("Byte"))
        self.assertNotIn(source, str(self.model.call_args.args[0]["history"]))
        self.assertEqual((self.root / "result.py").read_text(encoding="utf8"), source + "\n")
        self.assertIsNone(q.active())
