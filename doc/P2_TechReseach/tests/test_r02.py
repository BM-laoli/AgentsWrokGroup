"""Run the R02 cases independently of other batches."""
import json
from threading import Barrier, Event
from unittest.mock import patch

import demo
from tests.queue_harness import QueueHarness, race, reply


class QueueTests(QueueHarness):
    def test_que_001_single_slot_fifo(self):
        keys = ["T1", "T2", "T3", "T4"]
        q = self.scheduler()
        self.block(keys)
        for key in keys:
            self.submit(key)
        q.start()
        for i, key in enumerate(keys):
            self.assertEqual(self.started.get(timeout=5), key)
            self.snapshot([key], keys[i+1:])
            self.assertEqual(self.calls, keys[:i+1])
            self.gates[key].set()
        self.completed(keys, 1)

    def test_que_002_three_slots_refill_in_order(self):
        keys = ["T1", "T2", "T3", "T4", "T5"]
        q = self.scheduler(3)
        self.block(keys)
        for key in keys:
            self.submit(key)
        q.start()
        self.assertCountEqual([self.started.get(timeout=5) for _ in range(3)], keys[:3])
        self.snapshot(keys[:3], keys[3:])
        self.gates["T2"].set()
        self.assertEqual(self.started.get(timeout=5), "T4")
        self.snapshot(["T1", "T3", "T4"], ["T5"])
        self.gates["T1"].set()
        self.assertEqual(self.started.get(timeout=5), "T5")
        self.snapshot(keys[2:], [])
        self.completed(keys, 3)

    def test_que_003_same_thread_independent_roots(self):
        q = self.scheduler()
        self.block(["T1", "T2"])
        q.start()
        self.assertEqual(self.submit("T1", "Atlas"), "group")
        self.assertEqual(self.started.get(timeout=5), "T1")
        self.assertEqual(self.submit("T2", "Pico"), "group")
        self.assertEqual(self.started.get(timeout=5), "T2")
        self.gates["T2"].set()
        events = list(q.stream("T2"))
        self.assertEqual([e["text"] for e in events if e["type"] == "message"],
                         ["@Pico T2", f"@{demo.USER} done-T2"])
        self.assertEqual(q.active("group"), "T1")
        self.snapshot(["T1"], [])
        self.completed(["T1", "T2"], 2)

    def test_que_008_twenty_submissions_one_free_slot(self):
        keys = [f"T{i}" for i in range(1, 23)]
        q = self.scheduler(3)
        self.block(keys)
        q.start()
        for key in keys[:2]:
            self.submit(key)
            self.assertEqual(self.started.get(timeout=5), key)
        race(keys[2:], self.submit)
        third = self.started.get(timeout=5)
        ordered = [k for k, in self.rows("SELECT id FROM tasks ORDER BY first_seq")]
        self.assertEqual(third, ordered[2])
        self.snapshot(ordered[:3], ordered[3:])
        self.assertIsNone(q.claim("Byte"))
        self.completed(keys, 3)

    def test_que_009_three_claimers_one_task(self):
        q = self.scheduler(3)
        self.submit("T1")
        jobs = [job for job in race(["Byte"] * 3, q.claim) if job]
        self.assertEqual([j["task_id"] for j in jobs], ["T1"])
        q.execute(jobs[0])
        self.model.assert_called_once()
        self.assertEqual(self.rows("SELECT state FROM runs"), [("done",)])

    def test_que_015_independent_call_budgets(self):
        q = self.scheduler(2)
        both = Barrier(2)
        calls = []

        def decide(req, creds):
            key = req["history"][-1]["text"].split()[-1]
            calls.append(key)
            if not req["observations"]:
                both.wait(5)
                return dict(type="tool", name="read_file")
            return reply("ok")

        self.model.side_effect = decide
        invoke = self.enterContext(patch("demo.invoke", return_value=dict(revision="v1")))
        self.submit("A", budget=1)
        self.submit("B", budget=4)
        q.start()
        self.drained()
        self.assertCountEqual(calls, ["A", "B", "B"])
        self.assertEqual([call.args[1] for call in invoke.call_args_list], [self.root, self.root])
        self.assertEqual(self.rows("""SELECT task_id,remaining,state FROM runs JOIN tasks
                                      ON task_id=tasks.id ORDER BY task_id"""),
                         [("A", 0, "failed"), ("B", 2, "done")])

    def test_que_026_submit_between_empty_check_and_wait(self):
        q = self.scheduler()
        empty, resume = Event(), Event()
        self.addCleanup(resume.set)
        claim = q.claim

        def pause(name):
            job = claim(name)
            if name == "Byte" and not job and not empty.is_set():
                empty.set()
                resume.wait(10)
            return job

        q.claim = pause
        q.start()
        self.assertTrue(empty.wait(5))
        self.submit("T1")
        resume.set()
        self.drained()
        self.model.assert_called_once()

    def test_rec_005_replay_only_original_task_after_restart(self):
        q = self.scheduler()
        self.model.side_effect = [reply("first"), reply("second")]
        for key, agent in (("K5", "Atlas"), ("K6", "Pico")):
            self.submit(key, agent)
            q.execute(q.claim(agent))
        q.close()
        q = self.scheduler()
        for _ in range(2):
            self.assertEqual(self.submit("K5", "Atlas"), "group")
            self.assertEqual(list(q.stream("K5")), self.store.events("group")[:3] + [dict(type="done")])
        self.assertIn("second", self.store.events("group")[-1]["text"])
        self.assertEqual(self.model.call_count, 2)

    def test_msg_002_handoff_new_run_same_budget(self):
        q = self.scheduler()
        self.model.side_effect = [reply("请测试 v2", "Pico"), reply("ok")]
        self.submit("T1", budget=3)
        first = q.claim("Byte")
        q.execute(first)
        second = q.claim("Pico")
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual((second["task_id"], second["remaining"]), ("T1", 2))
        q.execute(second)
        self.assertEqual(self.model.call_args.args[0]["history"][-1],
                         dict(sender="Byte", text="@Pico 请测试 v2"))
        self.assertEqual(self.rows("SELECT state FROM runs ORDER BY trigger_seq"),
                         [("handed_off",), ("done",)])
        self.assertEqual(self.rows("SELECT remaining FROM tasks"), [(1,)])
        events = self.rows("SELECT seq,task_id,run_id,payload FROM events ORDER BY seq")
        for job in (first, second):
            trigger = next(e for e in events if e[0] == job["trigger_seq"])
            self.assertEqual(trigger[1:3], ("T1", job["id"]))
        self.assertEqual(list(q.stream("T1")), [json.loads(e[3]) for e in events] + [dict(type="done")])
