"""Offline checks for host-bound revisions of chat and Planner deliveries."""
from contextlib import closing

from orbit.acceptance import bind_rework
from orbit.agent import PythonAgent
from orbit.scheduler import Conflict, Scheduler
from tests.queue_harness import QueueHarness, reply


class LineageTests(QueueHarness):
    def setUp(self):
        super().setUp()
        members = {
            "Lead": PythonAgent("Lead", "统筹", tool_grants=(), dispatch_members=("Byte",)),
            "Byte": PythonAgent("Byte", "分析", tool_grants=()),
        }
        self.q = self.enterContext(closing(Scheduler(self.store, members=members)))
        self.review = self.q.acceptance

    def chat(self, key, **options):
        self.submit(key, **options)
        self.q.execute(self.q.claim("Byte"))

    def reject(self, key):
        self.chat(key)
        item = self.review.submit("group", key)
        self.review.decide("group", item["id"], "reject", note="补充时长")
        return item["id"]

    def test_cannot_relabel_an_old_task_or_an_unrelated_later_task(self):
        self.chat("draft")
        first = self.review.submit("group", "draft")["id"]
        self.submit("old")
        self.review.decide("group", first, "reject", note="补充时长")
        self.q.execute(self.q.claim("Byte"))  # Created before rejection, completed after.
        self.chat("unrelated")
        for key in ("old", "unrelated"):
            with self.subTest(key=key):
                with self.assertRaises(Conflict):
                    self.review.submit("group", key, replaces=first)
                with self.assertRaises(Conflict):
                    self.submit(key, rework_of=first)
                with self.assertRaises(Conflict), self.q.tx() as db:
                    bind_rework(db, key, "group", self.root, first)
                self.assertEqual(self.submit(key), "group")
        self.assertEqual(self.review.pending("group"), [])

    def test_binding_is_immutable_even_when_two_notes_are_identical(self):
        first, other = self.reject("draft"), self.reject("other")
        self.chat("revise", rework_of=first)
        self.assertIn("补充时长", self.model.call_args.args[0]["history"][-1]["text"])
        for wrong in (None, other):
            with self.assertRaises(Conflict):
                self.submit("revise", rework_of=wrong)
            with self.assertRaises(Conflict):
                self.review.submit("group", "revise", replaces=wrong)
        second = self.review.submit("group", "revise", replaces=first)
        self.assertEqual(self.review.submit("group", "revise", replaces=first), second)
        self.review.decide("group", second["id"], "reject", note="再补充单位")
        with self.assertRaises(Conflict):
            self.submit("stale", rework_of=first)
        with self.assertRaises(Conflict):
            self.review.submit("group", "revise", replaces=second["id"])
        self.chat("final", rework_of=second["id"])
        third = self.review.submit("group", "final", replaces=second["id"])
        self.review.decide("group", third["id"], "approve")
        self.assertEqual(self.submit("revise", rework_of=first), "group")
        self.assertEqual([(r["source"], r["version"]) for r in self.review.history("group", "draft")],
                         [("final", 3), ("revise", 2), ("draft", 1)])

    def test_only_current_rejection_in_same_room_and_project_can_bind(self):
        self.chat("draft")
        first = self.review.submit("group", "draft")["id"]
        with self.assertRaises(Conflict):
            self.submit("redo", rework_of=first)
        self.review.decide("group", first, "reject", note="修改")
        for room, root in (("elsewhere", self.root), ("group", self.root / "elsewhere")):
            with self.assertRaises(Conflict):
                self.q.submit("redo", room, "Byte", "redo", root=root, rework_of=first)
        self.assertIsNone(self.q.active())
        self.chat("redo", rework_of=first)
        second = self.review.submit("group", "redo", replaces=first)
        self.review.decide("group", second["id"], "approve")
        with self.assertRaises(Conflict):
            self.submit("again", rework_of=second["id"])

    def test_legacy_unbound_revision_cannot_be_approved_or_replayed(self):
        first = self.reject("draft")
        self.chat("unrelated")
        item = self.review.submit("group", "unrelated")
        # Simulate a pending v2 written by the previous implementation.
        with self.q.tx() as db:
            db.execute("UPDATE deliveries SET work_id='draft',version=2,replaces=? WHERE id=?",
                       (first, item["id"]))
        with self.assertRaises(Conflict):
            self.review.decide("group", item["id"], "approve")
        with self.assertRaises(Conflict):
            self.review.submit("group", "unrelated", replaces=first)
        self.assertEqual(self.review.pending("group")[0]["state"], "pending")

    def test_unbound_plan_can_replay_but_cannot_be_retrofitted(self):
        first = self.reject("draft")
        args = ("unrelated", "group", "分析其他问题")
        receipt = self.q.planner.submit(*args, leader="Lead", root=self.root)
        self.model.side_effect = [reply("分析结果", "Lead"), reply("汇总结果")]
        for member in ("Byte", "Lead"):
            self.q.execute(self.q.claim(member))
        with self.assertRaises(Conflict):
            self.q.planner.submit(*args, leader="Lead", root=self.root, rework_of=first)
        with self.assertRaises(Conflict):
            self.review.submit("group", "unrelated", replaces=first)
        self.assertEqual(self.q.planner.submit(*args, leader="Lead", root=self.root), receipt)
        self.assertEqual(self.review.submit("group", "unrelated")["version"], 1)

    def test_planner_rolls_back_failed_admission_and_replays_original_request(self):
        first = self.reject("draft")

        def plan(key, **options):
            return self.q.planner.submit(key, "group", "分析计时规则", leader="Lead",
                                         root=self.root, **options)

        with self.assertRaises(ValueError):
            plan("plan", rework_of=first, budget=1)
        self.assertEqual(self.rows("SELECT source FROM delivery_rework"), [])
        receipt = plan("plan", rework_of=first)
        with self.assertRaises(Conflict):
            plan("plan")
        self.model.side_effect = [reply("60 秒", "Lead"), reply("倒计时 60 秒")]
        for member in ("Byte", "Lead"):
            self.q.execute(self.q.claim(member))
            self.assertIn("补充时长", self.model.call_args.args[0]["history"][-1]["text"])
        second = self.review.submit("group", "plan", replaces=first)
        self.assertEqual((second["work_id"], second["version"]), ("draft", 2))
        self.review.decide("group", second["id"], "approve")
        self.assertEqual(plan("plan", rework_of=first), receipt)
        self.assertIsNone(self.q.active())
