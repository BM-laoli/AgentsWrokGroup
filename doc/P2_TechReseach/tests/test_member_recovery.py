"""Offline and missing members at file, handoff and restart boundaries."""
from contextlib import closing
from dataclasses import replace
from threading import Event
from unittest.mock import patch

from orbit import tasks
from orbit.agent import Permissions
from orbit.engineering import FILE
from orbit.project import locked_file
from orbit.scheduler import Scheduler
from tests.lock_harness import LockHarness, READ, change
from tests.queue_harness import reply


class OfflineLocks(LockHarness):
    def test_offline_between_tool_suspension_and_database_commit(self):
        # Hold a real worker at the point where its continuation exists but
        # the DB still says running. Neither unlock nor reconnect may lose it.
        q = self.start(lambda key, obs: reply("ok") if obs else READ, global_limit=1)
        parked, proceed = Event(), self.gate()
        turn = q.continuations.turn

        def pause(*args, **kwargs):
            result = turn(*args, **kwargs)
            if result is None:
                parked.set()
                self.wait(proceed)
            return result

        self.enterContext(patch.object(q.continuations, "turn", pause))
        with locked_file(self.root, FILE):
            self.submit("A", budget=2)
            self.wait(parked)
            q.set_online("Byte", False)
            proceed.set()
            self.states(A="queued")
        with locked_file(self.root, FILE, timeout=1):
            self.assertEqual(self.calls, ["A"])
        q.set_online("Byte", True)
        self.states(A="done")
        self.assertEqual(self.calls, ["A", "A"])

    def test_offline_writer_yields_to_other_group_and_rechecks_revision(self):
        q = self.scheduler()
        self.model.side_effect = [READ, change("reset = 0", "reset = 1"), READ, reply("ok"), reply("ok")]
        with locked_file(self.root, FILE, write=False):
            self.submit("edit")
            q.execute(q.claim("Byte"))
            # Atlas in Plan mode can read through the same project tool.
            q.members["Atlas"] = replace(q.members["Atlas"], permissions=Permissions("Plan"))
            q.submit("peer", "different", "Atlas", "read", root=self.root)
            q.execute(q.claim("Atlas"))
            self.states(edit="waiting_lock", peer="waiting_lock")
            q.set_online("Byte", False)
            q.set_online("Byte", False)
            self.states(edit="queued", peer="queued")
            self.assertIsNone(q.claim("Byte"))
            q.execute(q.claim("Atlas"))
        with locked_file(self.root, FILE, timeout=1):
            self.source.write_bytes(b"reset = 9\n")
        q.set_online("Byte", True)
        q.set_online("Byte", True)
        q.execute(q.claim("Byte"))
        self.states(edit="done", peer="done")
        self.assertEqual(self.source.read_bytes(), b"reset = 9\n")
        self.assertIn("重读", self.model.call_args.args[0]["observations"][-1]["error"])
        self.assertEqual(self.model.call_count, 5)
        self.assertIsNone(q.active())

    def test_ready_ticket_yields_then_same_turn_waits_again(self):
        q = self.scheduler()
        self.model.side_effect = [READ, reply("ok")]
        with locked_file(self.root, FILE):
            self.submit("T", budget=2)
            run = q.claim("Byte")
            q.execute(run)
        self.states(T="queued")
        q.set_online("Byte", False)
        with locked_file(self.root, FILE, timeout=1):
            q.set_online("Byte", True)
            q.execute(q.claim("Byte"))
            q.lock_ready(run["id"])
            self.states(T="waiting_lock")
        q.execute(q.claim("Byte"))
        self.states(T="done")
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(self.rows("SELECT remaining FROM tasks"), [(0,)])

    def test_go_offline_during_turn_and_cancel_before_reconnect(self):
        q = self.scheduler()

        def offline(*args):
            q.set_online("Byte", False)
            return READ

        self.model.side_effect = offline
        with locked_file(self.root, FILE):
            self.submit("T")
            q.execute(q.claim("Byte"))
            self.states(T="queued")
        with locked_file(self.root, FILE, timeout=1):
            q.stop("T")
        q.set_online("Byte", True)
        self.assertIsNone(q.claim("Byte"))
        self.states(T="stopped")
        self.model.assert_called_once()


class MissingMembers(LockHarness):
    def reopen_without(self, name):
        self.q.close()
        self.q = Scheduler(self.store, members={k: v for k, v in self.q.members.items() if k != name})
        self.addCleanup(self.q.close)
        return self.q

    def test_missing_writer_after_restart_releases_same_file_reader(self):
        q = self.scheduler()
        q.members["Atlas"] = replace(q.members["Atlas"], permissions=Permissions("Plan"))
        original = self.source.read_bytes()
        self.model.side_effect = [READ, change("reset = 0", "reset = 1"), READ, READ, reply("ok")]
        # The shared reader blocks Byte's edit. Only Byte's FIFO position blocks Atlas.
        with locked_file(self.root, FILE, write=False):
            self.submit("edit")
            q.execute(q.claim("Byte"))
            q.submit("peer", "different", "Atlas", "read", root=self.root)
            q.execute(q.claim("Atlas"))
            self.states(edit="waiting_lock", peer="waiting_lock")
            q = self.reopen_without("Byte")
            self.states(edit="review", peer="queued")
            q.execute(q.claim("Atlas"))
            self.states(edit="review", peer="done")
            self.assertEqual(self.model.call_args.args[0]["observations"][-1]["content"], original.decode())
            self.assertIsNone(q.active())

        # Re-registering Byte must not replay the edit or add another review.
        q.close()
        with closing(Scheduler(self.store)) as restored:
            self.assertIsNone(restored.active())
            errors = [e["message"] for e in self.events_for("edit") if e["type"] == "error"]
            self.assertEqual(len(errors), 1)
            self.assertIn("Byte", errors[0])
            with locked_file(self.root, FILE, timeout=1):
                self.assertEqual(self.source.read_bytes(), original)

    def test_all_wait_states_and_claimed_work_settle_once(self):
        q = self.scheduler()
        for key in ("claimed", "ready", "delayed", "wait", "lock"):
            self.submit(key, dependency="file" if key == "wait" else None)
        q.claim("Byte")
        with q.tx() as db:
            db.execute("UPDATE runs SET state='backoff' WHERE task_id='delayed'")
            db.execute("UPDATE runs SET state='waiting_lock' WHERE task_id='lock'")
        self.submit("healthy", "Pico")
        for _ in range(2):
            q = self.reopen_without("Byte")
            self.assertEqual(self.rows("SELECT state,count(*) FROM runs GROUP BY state"),
                             [("queued", 1), ("review", 5)])
            for key in ("claimed", "ready", "delayed", "wait", "lock"):
                errors = [e["message"] for e in self.events_for(key) if e["type"] == "error"]
                self.assertEqual(len(errors), 1)
                self.assertIn("Byte", errors[0])
            self.assertFalse(q.dependency_ready("wait", "file"))
        self.assertEqual(q.claim("Pico")["task_id"], "healthy")
        self.model.assert_not_called()

    def test_missing_recipient_or_parent_cannot_leave_a_delegation_running(self):
        for missing in ("Atlas", "Byte"):
            with self.subTest(missing=missing):
                with closing(Scheduler(self.store)) as q:
                    q.submit(missing, "group", "Atlas", "ask", wait_for_reply="Byte", root=self.root)
                    job = q.claim("Atlas")
                    self.model.return_value = reply("ask", "Byte")
                    q.execute(job)
                    q.delegate(job["id"], "child-" + missing)
                registry = {k: v for k, v in q.members.items() if k != missing}
                with closing(Scheduler(self.store, members=registry)) as new:
                    self.assertIsNone(new.active())
                    self.assertFalse(new.reply(job["id"], "Byte", "late"))

    def test_missing_respondent_only_blocks_unanswered_questions(self):
        q = self.scheduler()
        self.model.return_value = reply("ask", "Byte")
        for key in ("answered", "pending"):
            self.submit(key, "Atlas", wait_for_reply="Byte")
            job = q.claim("Atlas")
            q.execute(job)
            if key == "answered":
                answered = job["id"]
        self.assertTrue(q.reply(answered, "Byte", "ready"))
        q = self.reopen_without("Byte")
        self.states(answered="queued", pending="review")
        self.assertFalse(q.reply(job["id"], "Byte", "late"))
        self.assertEqual(q.claim("Atlas")["id"], answered)

    def test_unregistered_branch_stops_without_retry_but_independent_branch_completes(self):
        q = self.scheduler()
        q.collaboration.plan("P", "group", "plan", [
            dict(node_id="A", agent_id="Byte", prompt="A", retries=2),
            dict(node_id="B", agent_id="Pico", prompt="B"),
            dict(node_id="C", agent_id="Atlas", prompt="join", depends_on=["A", "B"]),
        ], root=self.root)
        q = self.reopen_without("Byte")
        q.execute(q.claim("Pico"))
        plan = q.collaboration.describe("P")
        self.assertEqual(len(plan["jobs"]), 2)
        self.assertEqual({n["node_id"]: n["state"] for n in plan["graph"]["nodes"]},
                         {"A": "failed", "B": "done", "C": "blocked"})
        self.assertIsNone(q.active())
        self.model.assert_called_once()

    def test_missing_branch_blocks_join_without_consuming_retry_or_replaying_write(self):
        q = self.scheduler()
        q.collaboration.plan("P", "group", "plan", [
            dict(node_id="develop", agent_id="Byte", prompt="edit", retries=2),
            dict(node_id="verify", agent_id="Pico", prompt="check", depends_on=["develop"]),
        ], root=self.root)
        job = q.claim("Byte")
        with q.tx() as db:
            tasks.append(db, "group", job["task_id"], job["id"],
                         dict(type="write_intent", path=FILE, expected="unknown"))
            db.execute("UPDATE runs SET wrote=1 WHERE id=?", (job["id"],))
        q = self.reopen_without("Byte")
        self.assertIsNone(q.active())
        self.assertEqual(q.collaboration.describe("P")["graph"]["state"], "blocked")
        self.assertEqual(self.rows("SELECT state FROM runs"), [("review",)])
        self.assertTrue(any(e["type"] == "write_recovered" for e in self.events_for(job["task_id"])))
        q.collaboration.cancel("P")
        self.model.assert_not_called()

    def test_missing_downstream_member_does_not_crash_finishing_worker(self):
        q = self.scheduler()
        q.collaboration.plan("P", "group", "plan", [
            dict(node_id="develop", agent_id="Byte", prompt="edit"),
            dict(node_id="verify", agent_id="Pico", prompt="check", depends_on=["develop"]),
        ], root=self.root)
        q = self.reopen_without("Pico")
        q.execute(q.claim("Byte"))
        self.assertIsNone(q.active())
        graph = q.collaboration.describe("P")["graph"]
        self.assertEqual(graph["state"], "blocked")
        self.assertIn("Pico", str(graph["blockers"]))
        q.collaboration.cancel("P")
        self.model.assert_called_once()
