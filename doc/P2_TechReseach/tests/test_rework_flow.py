"""From a rejected chat write to a reassigned and accepted Planner revision."""
from contextlib import closing
import json

from orbit.registry import load_registry
from orbit.scheduler import Scheduler
from tests.queue_harness import QueueHarness, reply


class ReworkFlowTests(QueueHarness):
    def test_approved_draft_and_reassigned_rework_share_one_history(self):
        path = self.root / "agents.json"
        lead = dict(id="Lead", role="统筹", dispatch_members=["A", "Writer"])
        writer = dict(id="Writer", role="撰稿", tools=["write_file"], access={"write": "ask"})
        editor = dict(id="A", role="编辑", tools=["read_file", "edit_file"])
        path.write_text(json.dumps({"agents": [lead, editor, writer]}), encoding="utf8")
        q = self.enterContext(closing(Scheduler(self.store, registry=load_registry(path))))
        self.model.side_effect = [
            dict(type="tool", name="write_file", path="notes.md", content="timer"),
            reply("初稿"),
            dict(type="tool", name="read_file"),
            dict(type="tool", name="edit_file", edits=[dict(old="timer", new="timer 60s")]),
            reply("已补充", "Lead"), reply("终稿"),
        ]

        def execute(name):
            job = q.claim(name)
            self.assertIsNotNone(job, self.store.events("room"))
            q.execute(job)

        q.submit("draft", "room", "Writer", "写说明", root=self.root)
        execute("Writer")
        original, = q.human.pending("room")
        q.human.decide("room", original["id"], "reject")
        q.human.retry("room", original["id"])
        retry, = q.human.pending("room")
        q.human.decide("room", retry["id"], "approve")
        execute("Writer")
        first = q.acceptance.submit("room", "draft")
        q.acceptance.decide("room", first["id"], "reject", note="补充 60s")

        lead["dispatch_members"].append("B")
        backup = dict(editor, id="B", access={"write": "ask"})
        path.write_text(json.dumps({"agents": [lead, editor, writer, backup]}), encoding="utf8")
        q.reload_agents(path)
        q.planner.submit("edit", "room", "修改说明文件", root=self.root, filename="notes.md",
                         leader="Lead", rework_of=first["id"])
        q.set_online("A", False)
        request, = q.human.pending("room")
        self.assertEqual((request["agent"], request["path"]), ("B", "notes.md"))
        q.human.decide("room", request["id"], "approve")
        execute("B")
        execute("Lead")
        self.assertIn("补充 60s", self.model.call_args_list[2].args[0]["history"][-1]["text"])
        second = q.acceptance.submit("room", "edit", replaces=first["id"])
        q.acceptance.decide("room", second["id"], "approve")
        self.assertEqual((self.root / "notes.md").read_bytes(), b"timer 60s\n")
        self.assertEqual([(v["version"], v["state"]) for v in q.acceptance.history("room", "draft")],
                         [(2, "accepted"), (1, "rejected")])
        self.assertIsNone(q.active())
