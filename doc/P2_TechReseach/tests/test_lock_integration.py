"""End-to-end probes using the real scheduler, tool loop, lock manager and filesystem."""
from contextlib import ExitStack
from threading import Event
from unittest.mock import patch

from orbit import engineering
from orbit.engineering import FILE
from orbit.project import locked_file
from tests.lock_harness import LockHarness, READ, change, create
from tests.queue_harness import reply


class CombinedSchedulingTests(LockHarness):
    """Manually claim slots to hit the exact transaction and lock boundaries."""

    def test_stop_parent_cancels_delegated_waiter_only(self):
        q = self.scheduler()
        self.model.side_effect = [reply("edit", "Byte"), READ, READ, reply("finished")]
        self.submit("parent", "Atlas", wait_for_reply="Byte")
        parent = q.claim("Atlas")
        q.execute(parent)
        child = q.delegate(parent["id"], "child")
        with locked_file(self.root, FILE):
            q.execute(q.claim("Byte"))
            self.submit("peer")
            q.execute(q.claim("Byte"))
            self.states(parent="waiting_reply", child="waiting_lock", peer="waiting_lock")
            q.stop("parent")
            q.stop("parent")
            q.lock_ready(child)
            self.assertEqual(dict(self.rows("SELECT task_id,state FROM runs")),
                             dict(parent="stopped", child="stopped", peer="waiting_lock"))
        q.lock_ready(child)
        peer = q.claim("Byte")
        self.assertEqual(peer["task_id"], "peer")
        q.execute(peer)
        self.assertIsNone(q.active())
        self.assertEqual(self.model.call_count, 4)
        self.assertFalse(any(e.get("revision") for e in self.events_for("child")))

    def test_stale_lock_notification_cannot_resume_a_second_wait(self):
        q = self.scheduler()
        self.model.side_effect = [create("tray.py"), READ, reply("ok")]
        with locked_file(self.root, FILE):
            with locked_file(self.root, "tray.py"):
                self.submit("two", budget=3)
                first = q.claim("Byte")
                q.execute(first)
            second = q.claim("Byte")
            self.assertEqual(first["id"], second["id"])
            q.execute(second)
            self.states(two="waiting_lock")
            q.lock_ready(first["id"])
            self.assertIsNone(q.claim("Byte"))
        q.execute(q.claim("Byte"))
        self.states(two="done")
        self.assertEqual(self.model.call_count, 3)

    def test_lock_release_during_storage_outage_is_reconciled(self):
        q = self.scheduler()
        self.model.side_effect = [READ, reply("ok")]
        with ExitStack() as held:
            held.enter_context(locked_file(self.root, FILE))
            self.submit("waiting", budget=2)
            original = q.claim("Byte")
            q.execute(original)
            self.states(waiting="waiting_lock")
            backup = self.store.path.with_suffix(".offline")
            self.store.path.rename(backup)
            try:
                held.close()
                self.assertFalse(self.store.path.exists())
            finally:
                backup.rename(self.store.path)
        resumed = q.claim("Byte")
        self.assertIsNotNone(resumed)
        self.assertEqual((resumed["id"], resumed["generation"]), (original["id"], 2))
        q.execute(resumed)
        self.states(waiting="done")
        self.assertEqual(self.model.call_count, 2)
        self.assertIsNone(q.claim("Byte"))
        with locked_file(self.root, FILE, timeout=1):
            pass


class SchedulingIntegrationTests(LockHarness):
    def test_one_run_parks_twice_for_create_and_read(self):
        def decide(key, obs):
            if key == "other":
                return reply("ok")
            if not obs:
                return create("tray.py")
            if len(obs) == 1:
                return READ
            return reply("ok")

        self.start(decide, global_limit=1)
        with locked_file(self.root, FILE):
            with locked_file(self.root, "tray.py"):
                self.submit("T", budget=3)
                self.states(T="waiting_lock")
                self.assertFalse((self.root / "tray.py").exists())
            self.submit("other")
            self.states(other="done", T="waiting_lock")
            self.assertEqual((self.root / "tray.py").read_bytes(), b"enabled = True\n")
            self.assertEqual(self.calls.count("T"), 2)
        self.states(T="done")
        events = self.events_for("T")
        self.assertEqual(len({e["run_id"] for e in events}), 1)
        waits = [e for e in events if e.get("state") in ("waiting_read", "waiting_write")]
        self.assertEqual([e["name"] for e in waits], ["write_file", "read_file"])
        for wait in waits:
            self.assertEqual(sum(e.get("call_id") == wait["call_id"] for e in events), 3)
        self.assertEqual(self.calls.count("T"), 3)

    def test_e2e_001_three_slots_five_tasks_two_writers(self):
        # Pause the first writer *inside* the actual critical section. Both
        # tasks already read v1, so T2 must be rejected on resumption.
        original = engineering._edit
        both_read = Event()
        held = Event()
        started = {k: Event() for k in ("T3", "T4", "T5")}
        files = {"T3": "tray.py", "T4": "log.py", "T5": "theme.py"}

        def gated(path, raw, rev, edits):
            if edits[0]["new"] == "pause = 1":
                held.set()
                self.wait(commit)
            return original(path, raw, rev, edits)

        def decide(key, obs):
            if key in files:
                if not obs:
                    started[key].set()
                    self.wait(go[key])
                    return create(files[key])
                return reply("done")
            if not obs or "error" in obs[-1]:
                return READ
            if obs[-1]["name"] == "read_file":
                if key == "T1":
                    self.wait(both_read)
                    return change("pause = 0", "pause = 1")
                both_read.set()
                self.wait(held)
                if len(obs) > 1:
                    self.assertIn("pause = 1", obs[-1]["content"])
                return change("reset = 0", "reset = 1")
            return reply("done")

        self.enterContext(patch.object(engineering, "_edit", gated))
        q = self.start(decide, slots=3, global_limit=3)
        commit = self.gate()
        go = {k: self.gate() for k in started}
        for i in range(1, 6):
            self.submit(f"T{i}")
        self.wait(started["T3"])
        self.wait(started["T4"])
        self.states(T1="running", T2="waiting_lock", T3="running", T4="running", T5="queued")
        self.assertIsNone(q.claim("Byte"))
        go["T4"].set()
        self.wait(started["T5"])
        self.states(T1="running", T2="waiting_lock", T3="running", T4="done", T5="running")
        commit.set()
        self.states(T1="done", T2="done", T3="running", T5="running")
        go["T3"].set()
        go["T5"].set()
        self.drained()
        self.assertEqual(self.rows("SELECT state,COUNT(*) FROM runs GROUP BY state"), [("done", 5)])
        self.assertEqual(self.source.read_bytes(), b"pause = 1\nreset = 1\n")
        for name in files.values():
            self.assertEqual((self.root / name).read_bytes(), b"enabled = True\n")
        edits = [e for e in self.events_for("T2") if e.get("name") == "edit_file"]
        self.assertEqual(len(edits), 3)
        self.assertEqual(edits[0]["state"], "waiting_write")
        self.assertEqual(edits[0]["call_id"], edits[1]["call_id"])
        self.assertIn("重读", edits[1]["error"])
        self.assertEqual(edits[2]["revision"], engineering.revision(self.source.read_bytes()))
        self.assertEqual(self.calls.count("T2"), 5)

    def test_cancel_head_and_ignore_late_notification(self):
        def decide(key, obs):
            return READ if not obs else reply("ok")

        q = self.start(decide)
        with locked_file(self.root, FILE):
            for key in ("B", "C"):
                self.submit(key)
                self.states(**{key: "waiting_lock"})
            old = self.events_for("B")[0]["run_id"]
            q.stop("B")
            q.lock_ready(old)
            self.states(B="stopped", C="waiting_lock")
            self.source.write_bytes(b"pause = 1\n")
        self.states(C="done")
        q.lock_ready(old)
        self.assertEqual(self.calls, ["B", "C", "C"])
        self.assertEqual(self.model.call_args.args[0]["observations"][0]["content"], "pause = 1\n")
        self.assertIsNone(q.active())

    def test_cancel_ready_reservation_while_slot_is_busy(self):
        busy = Event()

        def decide(key, obs):
            if key == "tray":
                busy.set()
                self.wait(finish)
                return reply("ok")
            return READ if not obs else reply("ok")

        q = self.start(decide)
        finish = self.gate()
        with locked_file(self.root, FILE):
            self.submit("timer")
            self.states(timer="waiting_lock")
            self.submit("tray")
            self.wait(busy)
        self.states(timer="queued", tray="running")
        q.stop("timer")
        with locked_file(self.root, FILE, timeout=1):
            self.states(timer="stopped")
        finish.set()
        self.drained()
        self.assertEqual(self.calls.count("timer"), 1)

    def test_resume_failure_releases_reservation_for_next_writer(self):
        self.start(lambda key, obs: reply("ok") if obs else READ)
        with locked_file(self.root, FILE):
            self.submit("T")
            self.states(T="waiting_lock")
            self.enterContext(patch.object(self.store, "credentials", side_effect=ValueError("unavailable")))
        self.states(T="failed")
        with locked_file(self.root, FILE, timeout=1):
            self.assertEqual(self.calls, ["T"])

    def test_unlock_before_arm_does_not_lose_notification(self):
        q = self.start(lambda key, obs: reply("ok") if obs else READ)
        arm = q.continuations.arm
        arming = Event()
        allow = self.gate()

        def delayed(run_id, ready):
            arming.set()
            self.wait(allow)
            arm(run_id, ready)

        q.continuations.arm = delayed
        with locked_file(self.root, FILE):
            self.submit("T")
            self.wait(arming)
        allow.set()
        self.states(T="done")
        self.assertEqual(self.calls, ["T", "T"])
