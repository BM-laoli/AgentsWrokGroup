"""Offline tool approvals for ordinary chat turns."""
from contextlib import closing

import demo
from orbit.agent import Permissions, PythonAgent
from orbit.scheduler import Scheduler
from tests.queue_harness import QueueHarness, reply


class ChatApprovalTests(QueueHarness):
    def chat(self, *, can_request=True, **members):
        dev = PythonAgent("Dev", "开发", tool_grants=("read_file", "edit_file", "write_file"),
                          permissions=Permissions(access={"write": "ask"}, can_request=can_request))
        return self.enterContext(closing(Scheduler(self.store, members={"Dev": dev, **members})))

    def start_edit(self, *, can_request=True, budget=demo.MAX_CALLS):
        q = self.chat(can_request=can_request)
        self.source = self.root / demo.FILE
        self.source.write_bytes(b"seconds = 10\n")
        self.model.side_effect = [
            dict(type="tool", name="read_file"),
            dict(type="tool", name="edit_file", edits=[dict(old="seconds = 10", new="seconds = 60")]),
            reply("完成"),
        ]
        q.submit("one", "room", "Dev", "把计时改为 60 秒", root=self.root, budget=budget)
        q.execute(q.claim("Dev"))
        self.assertEqual(self.source.read_bytes(), b"seconds = 10\n")
        return q

    def pending_edit(self, q):
        items = q.human.pending("room")
        self.assertEqual(len(items), 1, self.store.events("room"))
        item = items[0]
        self.assertTrue(item["id"])
        self.assertEqual((item["kind"], item["task_id"], item["agent"], item["tools"], item["path"]),
                         ("tool", "one", "Dev", ["edit_file"], demo.FILE))
        self.assertEqual(self.model.call_count, 2)
        return item["id"]

    def resume_edit(self, q):
        self.assertEqual(self.source.read_bytes(), b"seconds = 10\n")
        q.execute(q.claim("Dev"))
        self.assertEqual(self.source.read_bytes(), b"seconds = 60\n")
        self.assertEqual(self.model.call_count, 3)
        obs = self.model.call_args.args[0]["observations"]
        self.assertEqual([o["name"] for o in obs], ["read_file", "edit_file"])
        self.assertEqual(obs[0]["content"], "seconds = 10\n")
        self.assertIn(dict(type="message", agent="Dev", text=f"@{demo.USER} 完成"), self.store.events("room"))
        self.assertEqual(q.human.pending("room"), [])

    def assert_no_write(self, q):
        self.assertEqual(q.human.pending("room"), [])
        self.assertIsNone(q.claim("Dev"))
        self.assertIsNone(q.active("room"))
        self.assertEqual(self.source.read_bytes(), b"seconds = 10\n")

    def test_approve_executes_original_edit_once_and_continues_chat(self):
        q = self.start_edit()
        token = self.pending_edit(q)
        self.assertIn("edit_file", self.model.call_args.args[0]["tools"])
        q.human.decide("room", token, "approve")
        with self.assertRaises(ValueError):
            q.human.decide("room", token, "approve")
        self.resume_edit(q)

    def test_reject_ends_turn_without_writing(self):
        q = self.start_edit()
        q.human.decide("room", self.pending_edit(q), "reject")
        self.assert_no_write(q)
        self.assertEqual(self.model.call_count, 2)

    def test_retry_after_restart_reuses_paid_decision_and_replaces_only_the_ticket(self):
        q = self.start_edit(budget=3)
        original, = q.human.pending("room")
        old = original["id"]
        q.human.decide("room", old, "reject")
        self.assert_no_write(q)
        q.close()
        q = self.chat()
        self.assert_no_write(q)
        with self.assertRaises(ValueError):
            q.human.retry("other", old)
        q.human.retry("room", old)
        new = self.pending_edit(q)
        self.assertNotEqual(old, new)
        self.assertEqual(q.human.pending("room"), [dict(original, id=new)])
        self.assertIsNone(q.claim("Dev"))
        with self.assertRaises(ValueError):
            q.human.retry("room", old)
        with self.assertRaises(ValueError):
            q.human.decide("room", old, "approve")
        self.assertEqual(self.rows("SELECT remaining FROM tasks"), [(1,)])
        q.human.decide("room", new, "approve")
        self.resume_edit(q)
        self.assertEqual(self.rows("SELECT remaining FROM tasks"), [(0,)])
        self.assertEqual(self.rows("SELECT id,state FROM runs"), [(original["run_id"], "done")])
        self.assertEqual(self.rows("SELECT id,state FROM human_requests ORDER BY rowid"),
                         [(old, "reject"), (new, "approve")])
        self.assertFalse(self.rows("SELECT * FROM human_rejected"))
        self.assertFalse(self.rows("SELECT * FROM human_turns"))

    def test_stop_after_second_rejection_invalidates_both_tickets(self):
        q = self.start_edit()
        old = self.pending_edit(q)
        q.human.decide("room", old, "reject")
        q.human.retry("room", old)
        new = self.pending_edit(q)
        q.human.decide("room", new, "reject")
        with self.assertRaises(ValueError):
            q.human.retry("room", old)
        self.assertEqual(self.rows("SELECT request_id FROM human_rejected"), [(new,)])
        q.stop("one")
        self.assertFalse(self.rows("SELECT * FROM human_rejected"))
        self.assertEqual(self.rows("SELECT state FROM human_requests"), [("reject",), ("reject",)])
        with self.assertRaises(ValueError):
            q.human.retry("room", new)
        self.assert_no_write(q)

    def test_retry_checks_current_permission_and_stop_cancels_reopened_turn(self):
        q = self.start_edit()
        old = self.pending_edit(q)
        q.human.decide("room", old, "reject")
        policy = q.members["Dev"].permissions
        policy.set_access("readonly")
        with self.assertRaises(ValueError):
            q.human.retry("room", old)
        self.assert_no_write(q)
        policy.set_access({"write": "ask"})
        q.human.retry("room", old)
        new = self.pending_edit(q)
        q.stop("one")
        with self.assertRaises(ValueError):
            q.human.decide("room", new, "approve")
        with self.assertRaises(ValueError):
            q.human.retry("room", old)
        self.assert_no_write(q)

    def test_rejected_branch_exposes_its_node_but_cannot_resume_outside_the_graph(self):
        q = self.chat()
        plan = q.collaboration.plan("P", "room", "撰写说明", [
            dict(node_id="draft", agent_id="Dev", prompt="起草")], root=self.root)
        self.model.return_value = dict(type="tool", name="write_file", path="notes.md", content="private draft")
        q.execute(q.claim("Dev"))
        ticket, = q.human.pending("room")
        self.assertEqual((ticket["plan_id"], ticket["node_id"], ticket["task_id"]),
                         ("P", "draft", plan["jobs"][0]["task_id"]))
        q.human.decide("room", ticket["id"], "reject")
        with self.assertRaises(ValueError):
            q.human.retry("room", ticket["id"])
        self.assertFalse(self.rows("SELECT * FROM human_rejected"))
        self.assertIsNone(q.active())
        self.assertFalse((self.root / "notes.md").exists())

    def test_rejection_history_does_not_interfere_with_a_later_dispatch_on_the_same_task(self):
        lead = PythonAgent("Lead", "统筹", tool_grants=("read_file",), dispatch_members=("Dev", "Scout"),
                           permissions=Permissions(access={"read": "ask"}))
        q = self.chat(Lead=lead, Scout=PythonAgent("Scout", "分析", tool_grants=()))
        (self.root / demo.FILE).write_bytes(b"seconds = 10\n")
        self.model.side_effect = [dict(type="tool", name="read_file"),
                                  dict(type="dispatch", targets={"Dev": "修改", "Scout": "分析"})]
        q.submit("one", "room", "Lead", "读取后分派", root=self.root)
        q.execute(q.claim("Lead"))
        old, = q.human.pending("room")
        q.human.decide("room", old["id"], "reject")
        q.human.retry("room", old["id"])
        new, = q.human.pending("room")
        q.human.decide("room", new["id"], "approve")
        q.execute(q.claim("Lead"))
        q.stop("one")
        self.assertEqual(q.collaboration.describe("one")["graph"]["state"], "cancelled")
        self.assertEqual(self.rows("SELECT state FROM human_requests ORDER BY rowid"), [("reject",), ("approve",)])
        self.assertIsNone(q.active())

    def test_rejected_delegation_cannot_resume_after_parent_settles(self):
        q = self.chat(Lead=PythonAgent("Lead", "统筹", tool_grants=()))
        self.model.side_effect = [reply("写说明", "Dev"),
                                  dict(type="tool", name="write_file", path="notes.md", content="private draft")]
        q.submit("parent", "room", "Lead", "委派", wait_for_reply="Dev", root=self.root)
        parent = q.claim("Lead")
        q.execute(parent)
        q.delegate(parent["id"], "child")
        q.execute(q.claim("Dev"))
        ticket, = q.human.pending("room")
        q.human.decide("room", ticket["id"], "reject")
        with self.assertRaises(ValueError):
            q.human.retry("room", ticket["id"])
        self.assertFalse(self.rows("SELECT * FROM human_rejected"))
        self.assertIsNone(q.active())
        self.assertFalse((self.root / "notes.md").exists())

    def test_wait_releases_slot_and_stop_invalidates_request(self):
        q = self.start_edit()
        token = self.pending_edit(q)
        q.submit("two", "room", "Dev", "确认收到", root=self.root)
        second = q.claim("Dev")
        self.assertEqual(second["task_id"], "two")
        q.execute(second)
        q.stop("one")
        with self.assertRaises(ValueError):
            q.human.decide("room", token, "approve")
        self.assert_no_write(q)

    def test_pending_edit_survives_restart_and_stays_in_its_room(self):
        q = self.start_edit()
        token = self.pending_edit(q)
        q.close()
        q = self.chat()
        self.assertEqual(self.pending_edit(q), token)
        with self.assertRaises(ValueError):
            q.human.decide("other", token, "approve")
        q.human.decide("room", token, "approve")
        self.resume_edit(q)

    def test_disabled_requests_cannot_offer_or_apply_edit(self):
        q = self.start_edit(can_request=False)
        self.assertNotIn("write_file", self.model.call_args_list[0].args[0]["tools"])
        self.assertNotIn("edit_file", self.model.call_args_list[1].args[0]["tools"])
        self.assert_no_write(q)

    def test_task_grant_covers_only_the_same_task_and_tool(self):
        q = self.start_edit()
        q.human.decide("room", self.pending_edit(q), "task")
        self.model.side_effect = [
            dict(type="tool", name="edit_file", edits=[dict(old="60", new="61")]),
            reply("完成"),
            dict(type="tool", name="write_file", path="notes.md", content="private draft"),
        ]
        q.execute(q.claim("Dev"))
        self.assertEqual(self.source.read_bytes(), b"seconds = 61\n")
        self.assertFalse(q.human.pending("room"))
        q.submit("two", "room", "Dev", "写一份说明", root=self.root)
        q.execute(q.claim("Dev"))
        item, = q.human.pending("room")
        self.assertEqual(item["path"], "notes.md")
        self.assertNotIn("private draft", str(item) + str(self.store.events("room")))
        self.assertFalse((self.root / "notes.md").exists())
        q.stop("two")
        self.assertFalse(self.rows("SELECT * FROM human_turns"))

    def test_revoked_policy_stops_a_previously_approved_action(self):
        q = self.start_edit()
        q.human.decide("room", self.pending_edit(q), "approve")
        q.members["Dev"].permissions.set_access("readonly")
        q.execute(q.claim("Dev"))
        self.assert_no_write(q)
        self.assertEqual(self.model.call_count, 2)
