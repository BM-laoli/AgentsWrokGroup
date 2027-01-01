from threading import Event

from orbit.engineering import FILE
from orbit.project import locked_file
from orbit.room import snapshot
from tests.lock_harness import LockHarness, READ, change
from tests.queue_harness import reply
from tests.r05_policy import PolicyTests


class LockSchedulingTests(LockHarness):
    def test_que_012_only_worker_reused_while_waiting_for_write(self):
        ready = Event()
        (self.root / "README.md").write_text("instructions", encoding="utf8")

        def decide(key, observations):
            if key == "T2":
                return reply((self.root / "README.md").read_text(encoding="utf8"))
            if not observations:
                return READ
            if len(observations) == 1:
                ready.set()
                self.wait(request_write)
                return change("reset = 0", "reset = 1")
            return reply("ok")

        q = self.start(decide, global_limit=1)
        request_write = self.gate()
        self.submit("T1", budget=3)
        self.wait(ready)
        with locked_file(self.root, FILE):
            request_write.set()
            self.states(T1="waiting_lock")
            self.assertEqual(q.active(), "T1")
            self.submit("T2")
            self.states(T2="done", T1="waiting_lock")
            self.assertEqual(self.events_for("T2")[-1]["text"], "@林一 instructions")
            self.assertEqual(self.calls, ["T1", "T1", "T2"])
            _, active = snapshot(self.store.path, "group")
            self.assertEqual([t["state"] for t in active], ["waiting_lock"])
            self.assertEqual(len(q.workers), 3)
        self.states(T1="done")
        self.assertEqual(self.source.read_bytes(), b"pause = 0\nreset = 1\n")
        self.assertEqual(self.calls, ["T1", "T1", "T2", "T1"])
        events = self.events_for("T1")
        self.assertEqual(len({e["run_id"] for e in events}), 1)
        edits = [e for e in events if e.get("name") == "edit_file" or e.get("action") == "edit_file"]
        self.assertEqual([e["type"] for e in edits], ["decision", "engineering", "engineering"])
        self.assertEqual(len({e["call_id"] for e in edits}), 1)
