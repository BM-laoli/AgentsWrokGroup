"""Shared capacity, failure and cancellation against the real SQLite scheduler."""
from threading import Event
from unittest.mock import patch

import demo
from orbit.engineering import FILE
from orbit.scheduler import Scheduler
from orbit.store import Store
from tests.queue_harness import QueueHarness, race


class CapacityTests(QueueHarness):
    def queue(self, keys, slots=1, *, global_limit=None, **others):
        self.q = Scheduler(self.store, dict(Byte=slots, **others), global_limit=global_limit)
        self.addCleanup(self.q.close)
        self.block(keys)
        return self.q

    def expect(self, *keys):
        self.assertCountEqual([self.started.get(timeout=5) for _ in keys], keys)

    def states(self):
        return self.rows("SELECT task_id,state FROM runs ORDER BY trigger_seq")

    def start_abc(self, slots, action=None):
        q = self.queue("ABC", slots)
        blocked = self.model.side_effect

        def decide(req, creds):
            result = blocked(req, creds)
            if action and req["history"][-1]["text"] == "@Byte A":
                return action
            return result

        self.model.side_effect = decide
        for key in "ABC":
            self.submit(key)
        q.start()
        self.expect(*"ABC"[:slots])
        self.snapshot("ABC"[:slots], list("ABC"[slots:]))
        return q

    def finish_after_a(self, state):
        self.gates["A"].set()
        self.expect("C")
        self.assertEqual(self.states(), [("A", state), ("B", "running"), ("C", "running")])
        self.release()
        self.drained()
        self.assertEqual(self.states(), [("A", state), ("B", "done"), ("C", "done")])
        self.assertCountEqual(self.calls, "ABC")
        self.assertEqual(self.peak, 2)

    def test_que_004_shared_slots_keep_group_context(self):
        q = self.queue("ABCD", 2)
        groups = dict(A="G1", B="G2", C="G1", D="G2")
        for group in ("G1", "G2"):
            root = self.root / group
            root.mkdir()
            (root / FILE).write_text(f"# marker-{group}", encoding="utf8")

        blocked = self.model.side_effect
        inputs = {}

        def read_then_wait(req, creds):
            if not req["observations"]:
                return dict(type="tool", name="read_file")
            key = req["history"][-1]["text"].split()[-1]
            inputs[key] = req
            return blocked(req, creds)

        self.model.side_effect = read_then_wait
        q.start()
        for key, group in groups.items():
            q.submit(key, group, "Byte", key, root=self.root / group)
            if key == "B":
                self.expect("A", "B")
        self.snapshot("AB", ["C", "D"])
        self.assertIsNone(q.claim("Byte"))
        self.gates["B"].set()
        self.expect("C")
        self.snapshot("AC", ["D"])
        self.gates["A"].set()
        self.expect("D")
        self.snapshot("CD", [])
        self.completed("ABCD", 2)
        for key, group in groups.items():
            req = inputs[key]
            self.assertIn(group, req["system"])
            self.assertEqual(req["history"], [dict(sender=demo.USER, text=f"@Byte {key}")])
            self.assertEqual([o["content"] for o in req["observations"]], [f"# marker-{group}"])
        self.assertEqual(len({r["observations"][0]["call_id"] for r in inputs.values()}), 4)

    def test_que_006_independent_agent_limits(self):
        keys = ["B1", "B2", "B3", "P1", "P2", "A1"]
        q = self.queue(keys, 2)
        for key in keys:
            self.submit(key, {"B": "Byte", "P": "Pico", "A": "Atlas"}[key[0]])
        q.start()
        self.expect("B1", "B2", "P1", "A1")
        self.snapshot(["B1", "B2", "P1", "A1"], ["B3", "P2"])
        self.assertIsNone(q.claim("Pico"))
        self.gates["P1"].set()
        self.expect("P2")
        self.snapshot(["B1", "B2", "P2", "A1"], ["B3"])
        self.assertIsNone(q.claim("Byte"))
        self.completed(keys, 4)

    def test_que_007_global_limit_wakes_other_agent(self):
        self.enterContext(patch.dict(demo.AGENTS, Nova=demo.PythonAgent("Nova", "开发")))
        for invalid in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                Scheduler(self.store, global_limit=invalid)
        keys = ["B1", "B2", "N1", "N2"]
        q = self.queue(keys, 2, Nova=2, global_limit=3)
        self.submit("B1")
        self.submit("B2")
        # Start both Nova workers after submission so they clear the initial
        # signals before competing. Only a release can then wake the idle one.
        ready, checked = Event(), Event()
        self.addCleanup(ready.set)
        worker, claim = q.worker, q.claim

        def start_worker(name, signal):
            if name == "Nova":
                ready.wait(10)
            worker(name, signal)

        def observe(name):
            job = claim(name)
            if name == "Nova" and not job:
                checked.set()
            return job

        q.worker = start_worker
        q.claim = observe
        q.start()
        self.expect("B1", "B2")
        self.submit("N1", "Nova")
        self.submit("N2", "Nova")
        ready.set()
        self.expect("N1")
        self.assertTrue(checked.wait(5))
        self.snapshot(["B1", "B2", "N1"], ["N2"])
        self.assertIsNone(claim("Nova"))
        self.gates["B1"].set()
        self.expect("N2")
        self.snapshot(["B2", "N1", "N2"], [])
        self.completed(keys, 3)

    def test_que_010_two_releases_refill_both_slots(self):
        q = self.queue("ABCDEFG", 3)
        for key in "ABCDEFG":
            self.submit(key)
        q.start()
        self.expect("A", "B", "C")
        self.snapshot("ABC", list("DEFG"))
        race("AB", lambda key: self.gates[key].set())
        self.expect("D", "E")
        self.snapshot("CDE", ["F", "G"])
        self.completed("ABCDEFG", 3)

    def test_que_016_tool_exception_releases_one_slot(self):
        invoke = self.enterContext(patch("demo.invoke", side_effect=RuntimeError("tool failed")))
        q = self.start_abc(2, dict(type="tool", name="read_file"))
        self.finish_after_a("failed")
        invoke.assert_called_once()
        self.assertEqual(sum(e["type"] == "error" for e in q.stream("A")), 1)

    def test_que_017_cancel_queued_twice(self):
        invoke = self.enterContext(patch("demo.invoke"))
        write = self.enterContext(patch("demo.write_project"))
        q = self.start_abc(1)
        q.stop("B")
        q.stop("B")
        self.snapshot("A", ["C"])
        self.assertIsNone(q.claim("Byte"))
        self.gates["A"].set()
        self.expect("C")
        self.release()
        self.drained()
        self.assertEqual(self.calls, ["A", "C"])
        invoke.assert_not_called()
        write.assert_not_called()
        self.assertEqual(self.states(), [("A", "done"), ("B", "stopped"), ("C", "done")])
        self.assertEqual([e["type"] for e in q.stream("B")], ["message", "error", "done"])
        self.assertEqual(self.rows("SELECT remaining FROM tasks WHERE id='B'"), [(demo.MAX_CALLS,)])

    def test_que_018_stop_discards_late_write(self):
        write = self.enterContext(patch("demo.write_project", wraps=demo.write_project))
        q = self.start_abc(2, dict(type="tool", name="write_file", path="late.py", content="x = 1"))
        q.stop("A")
        self.assertEqual(self.states(), [("A", "stopping"), ("B", "running"), ("C", "queued")])
        self.assertIsNone(q.claim("Byte"))
        self.finish_after_a("stopped")
        write.assert_not_called()
        self.assertFalse((self.root / "late.py").exists())
        self.assertEqual(self.rows("SELECT wrote FROM runs WHERE task_id='A'"), [(0,)])
        self.assertEqual([e["text"] for e in q.stream("B") if e["type"] == "message"],
                         ["@Byte B", f"@{demo.USER} done-B"])

    def test_que_019_first_terminal_commit_wins(self):
        for cancel_first in (False, True):
            with self.subTest(cancel_first=cancel_first):
                self.store = Store(self.root / f"order-{cancel_first}.sqlite")
                self.store.credentials = lambda: {}
                q = self.queue(["T1", "T2"])
                self.submit("T1")
                self.submit("T2")
                q.start()
                self.expect("T1")
                self.snapshot(["T1"], ["T2"])
                if cancel_first:
                    q.stop("T1")
                self.gates["T1"].set()
                self.expect("T2")
                if not cancel_first:
                    q.stop("T1")
                self.release()
                self.drained()
                expected = "stopped" if cancel_first else "done"
                self.assertEqual(self.states(), [("T1", expected), ("T2", "done")])
                self.assertEqual(self.calls, ["T1", "T2"])
                events = [e["type"] for e in q.stream("T1") if e["type"] in ("message", "error")]
                self.assertEqual(events, ["message", "error" if cancel_first else "message"])

    def test_que_020_fifo_with_frozen_clock(self):
        q = self.queue("BCA")
        with patch("time.time", return_value=1700000000), patch("time.time_ns", return_value=1700000000 * 10**9):
            for key in "BCA":
                self.submit(key)
        q.start()
        for key in "BCA":
            self.expect(key)
            self.gates[key].set()
        self.completed("BCA", 1)
        self.assertEqual(self.calls, list("BCA"))
