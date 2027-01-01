"""R05 policy cases. Use real scheduler transactions and gate only model responses."""
from threading import Event, Lock
from time import monotonic, sleep
from unittest.mock import patch

import demo
from orbit.agent import ModelError
from orbit.queue_policy import MAX_CAPACITY, RetryableError
from orbit.scheduler import QueueFull, Scheduler
from tests.queue_harness import QueueHarness, race, reply


class PolicyTests(QueueHarness):
    def queue(self, keys=(), slots=1, **options):
        self.q = Scheduler(self.store, {"Byte": slots}, **options)
        self.addCleanup(self.q.close)
        if keys:
            self.block(keys)
        return self.q

    def expect(self, *keys):
        self.assertCountEqual([self.started.get(timeout=8) for _ in keys], keys)

    def state(self, key, expected):
        deadline = monotonic() + 8
        while True:
            result = dict(self.rows("SELECT task_id,state FROM runs"))
            if result.get(key) == expected or monotonic() >= deadline:
                self.assertEqual(result.get(key), expected, result)
                return
            sleep(.01)

    def ready(self):
        return self.rows("""SELECT task_id,ready_seq FROM runs JOIN run_policy ON id=run_id
                            WHERE state='queued' ORDER BY ready_seq""")

    def start_busy(self, keys, slots=1):
        q = self.queue(keys, slots)
        for key in keys:
            self.submit(key)
        q.start()
        self.expect(*keys[:slots])
        self.snapshot(keys[:slots], list(keys[slots:]))
        return q

    def release_in_order(self, keys):
        for key in keys:
            self.expect(key)
            self.gates[key].set()

    def test_que_005_same_display_name_distinct_ids(self):
        members = {key: demo.PythonAgent("Byte", "dev-" + key) for key in ("B1", "B2")}
        self.q = q = Scheduler(self.store, members=members)
        self.addCleanup(q.close)
        self.block("ABC")
        q.start()
        for key, agent in zip("ABC", ("B1", "B1", "B2")):
            root = self.root / ("project-" + agent)
            root.mkdir(exist_ok=True)
            q.submit(key, "group", agent, key, root=root)
            if key == "A":
                self.expect("A")
        self.expect("C")
        self.gates["C"].set()
        self.state("C", "done")
        self.snapshot("A", ["B"])
        self.assertEqual(self.rows("SELECT task_id,agent FROM runs ORDER BY trigger_seq"),
                         [("A", "B1"), ("B", "B1"), ("C", "B2")])
        self.gates["A"].set()
        self.expect("B")
        self.completed("ABC", 2)
        self.assertEqual(self.calls, list("ACB"))
        for key, call in zip("ACB", self.model.call_args_list):
            req = call.args[0]
            agent = "B2" if key == "C" else "B1"
            self.assertEqual(req["agent"], "Byte")
            self.assertIn("dev-" + agent, req["system"])
            self.assertIn("project-" + agent, req["system"])
            self.assertEqual(req["history"], [dict(sender=demo.USER, text=f"@{agent} {key}")])

    def test_que_011_dependency_gets_new_ready_position(self):
        keys = ["T1", "T2", "T3"]
        q = self.queue(keys, global_limit=1)
        self.submit("T1", dependency="接口文档")
        self.assertEqual(q.active(), "T1")
        self.submit("T2")
        self.submit("T3")
        q.start()
        self.expect("T2")
        self.state("T1", "waiting_dependency")
        self.snapshot(["T2"], ["T3"])
        self.assertFalse(q.dependency_ready("T1", "错误文档"))
        self.assertCountEqual(race(["接口文档"] * 2, lambda d: q.dependency_ready("T1", d)),
                              [True, False])
        before, after = self.ready()
        self.assertEqual((before[0], after[0]), ("T3", "T1"))
        self.assertLess(before[1], after[1])
        self.gates["T2"].set()
        self.release_in_order(["T3", "T1"])
        self.completed(keys, 1)
        self.assertEqual(self.calls, ["T2", "T3", "T1"])

    def test_que_013_wait_for_nova_reply_once(self):
        self.enterContext(patch.dict(demo.AGENTS, Nova=demo.PythonAgent("Nova", "开发")))
        q = self.queue(global_limit=1)
        logging, release = Event(), Event()
        self.addCleanup(release.set)
        histories = []

        def decide(req, creds):
            histories.append(req["history"])
            text = req["history"][-1]["text"]
            if text == "@Byte T1":
                return reply("接口字段是什么？", "Nova")
            if text == "@Byte T2":
                logging.set()
                if not release.wait(12):
                    raise TimeoutError("T2")
            return reply("ok")

        self.model.side_effect = decide
        self.submit("T1", wait_for_reply="Nova")
        q.start()
        self.state("T1", "waiting_reply")
        self.assertEqual(q.active(), "T1")
        run_id, = self.rows("SELECT id FROM runs")[0]
        self.assertEqual(self.store.events("group")[-1]["text"], "@Nova 接口字段是什么？")
        self.submit("T2")
        self.assertTrue(logging.wait(8))
        self.snapshot(["T2"], [])
        self.state("T1", "waiting_reply")
        self.assertFalse(q.reply(run_id, "Pico", "错误答复"))
        self.assertCountEqual(race(["seconds"] * 2, lambda text: q.reply(run_id, "Nova", text)),
                              [True, False])
        self.snapshot(["T2"], ["T1"])
        self.assertIsNone(q.claim("Byte"))
        self.assertEqual(len(histories), 2)
        release.set()
        self.drained()
        self.assertEqual([h[-1]["text"] for h in histories], ["@Byte T1", "@Byte T2", "@Byte seconds"])
        self.assertEqual(histories[-1], [dict(sender=demo.USER, text="@Byte T1"),
                                        dict(sender="Byte", text="@Nova 接口字段是什么？"),
                                        dict(sender="Nova", text="@Byte seconds")])
        self.assertEqual(self.rows("SELECT id,state FROM runs WHERE task_id='T1'"), [(run_id, "done")])
        self.state("T2", "done")

    def test_que_021_priority_is_non_preemptive(self):
        q = self.queue("ABCDE")
        self.submit("A")
        q.start()
        self.expect("A")
        for key in "BCDE":
            self.submit(key, priority=1 if key in "DE" else 0)
        self.snapshot("A", list("BCDE"))
        self.assertIsNone(q.claim("Byte"))
        self.gates["A"].set()
        self.release_in_order("DEBC")
        self.completed("ABCDE", 1)
        self.assertEqual(self.calls, list("ADEBC"))

    def test_que_022_bound_high_priority_overtakes(self):
        high = [f"H{i}" for i in range(1, 9)]
        keys = ["A", "L", *high]
        q = self.queue(keys)
        self.submit("A")
        q.start()
        self.expect("A")
        self.submit("L", priority=-1)
        for key in high:
            self.submit(key, priority=1)
        self.snapshot("A", keys[1:])
        self.gates["A"].set()
        self.release_in_order([*high[:3], "L", *high[3:]])
        self.completed(keys, 1)
        self.assertLess(self.calls.index("L"), self.calls.index("H4"))
        self.assertEqual([k for k in self.calls if k.startswith("H")], high)

    def test_que_023_expand_without_new_submission(self):
        q = self.start_busy("ABCD")
        original = self.rows("SELECT id FROM runs WHERE task_id='A'")
        q.set_capacity("Byte", 3)
        self.expect("B", "C")
        self.snapshot("ABC", ["D"])
        self.assertEqual(self.rows("SELECT id FROM runs WHERE task_id='A'"), original)
        self.assertIsNone(q.claim("Byte"))
        self.completed("ABCD", 3)

    def test_que_024_shrink_after_running_jobs_finish(self):
        q = self.start_busy("ABCD", 3)
        q.set_capacity("Byte", 1)
        self.snapshot("ABC", ["D"])
        for key, running in (("B", "AC"), ("C", "A")):
            self.gates[key].set()
            self.state(key, "done")
            self.assertIsNone(q.claim("Byte"))
            self.snapshot(running, ["D"])
            self.assertNotIn("D", self.calls)
        self.gates["A"].set()
        self.expect("D")
        self.snapshot("D", [])
        self.completed("ABCD", 3)

    def test_que_025_reject_full_queue_then_retry_same_key(self):
        q = self.queue("ABCD", queue_limit=2)
        self.submit("A")
        q.start()
        self.expect("A")
        self.submit("B")
        self.submit("C")
        self.snapshot("A", ["B", "C"])

        def submit_d():
            return q.submit("K", "group", "Byte", "D", root=self.root)

        with self.assertRaisesRegex(QueueFull, "队列已满"):
            submit_d()
        self.assertFalse(self.rows("SELECT id FROM tasks WHERE id='K'"))
        self.assertFalse(self.rows("SELECT seq FROM events WHERE task_id='K'"))
        self.snapshot("A", ["B", "C"])
        self.gates["A"].set()
        self.expect("B")
        self.assertEqual(submit_d(), "group")
        self.assertEqual(submit_d(), "group")
        self.assertEqual([key for key, _ in self.ready()], ["C", "K"])
        self.gates["B"].set()
        self.release_in_order("CD")
        self.drained()
        self.assertEqual(self.calls, list("ABCD"))
        self.assertEqual(self.peak, 1)
        self.assertEqual(self.rows("SELECT task_id,state FROM runs ORDER BY trigger_seq"),
                         [(key, "done") for key in "ABCK"])

    def test_que_027_offline_queue_survives_repeated_online_notification(self):
        keys = ["T1", "T2", "T3"]
        q = self.queue(keys)
        q.set_online("Byte", False)
        q.start()
        workers = list(q.workers)
        self.submit("T1")
        self.submit("T2")
        self.submit("T3", "Pico")
        self.expect("T3")
        self.gates["T3"].set()
        self.state("T3", "done")
        self.snapshot([], keys[:2])
        self.assertIsNone(q.claim("Byte"))
        self.assertEqual(self.calls, ["T3"])
        for _ in range(2):
            q.set_online("Byte", True)
        self.assertEqual(q.workers, workers)
        self.release_in_order(keys[:2])
        self.completed(keys, 1)
        self.assertEqual(self.calls, ["T3", "T1", "T2"])

    def test_que_028_retry_at_virtual_deadline(self):
        now = 0
        q = self.queue(clock=lambda: now, global_limit=1)
        calls = []

        def decide(req, creds):
            calls.append((req["history"][-1]["text"], now))
            if len(calls) == 1:
                raise RetryableError("稍后重试", delay=30)
            return reply("ok")

        self.model.side_effect = decide
        self.submit("A", budget=2)
        self.submit("B")
        original = q.claim("Byte")
        q.execute(original)
        self.state("A", "backoff")
        self.assertEqual(self.rows("SELECT retry_at FROM run_policy WHERE retry_at IS NOT NULL"), [(30,)])
        other = q.claim("Byte")
        self.assertEqual(other["task_id"], "B")
        now = 5
        q.execute(other)
        self.state("B", "done")
        self.assertIsNone(q.claim("Byte"))
        self.assertEqual(q.active(), "A")
        now = 29
        self.assertIsNone(q.claim("Byte"))
        self.assertEqual(calls, [("@Byte A", 0), ("@Byte B", 5)])
        self.state("A", "backoff")
        now = 30
        retries = [job for job in race(["Byte"] * 3, q.claim) if job]
        self.assertEqual([job["id"] for job in retries], [original["id"]])
        self.assertGreater(retries[0]["ready_seq"], other["ready_seq"])
        q.execute(retries[0])
        self.assertEqual(calls, [("@Byte A", 0), ("@Byte B", 5), ("@Byte A", 30)])
        self.assertIsNone(q.claim("Byte"))
        self.assertIsNone(q.active())
        self.state("A", "done")
        self.assertEqual(self.rows("SELECT remaining FROM tasks WHERE id='A'"), [(0,)])

    def test_que_029_ten_batches_restore_all_three_slots(self):
        batches = [[f"{batch}-{i}" for i in range(1, 31)] for batch in range(10)]
        tasks = [key for batch in batches for key in batch]
        failures = set(tasks[9::10])
        probes = ["P1", "P2", "P3"]
        q = self.queue(tasks + probes, 3)
        blocked = self.model.side_effect
        lock = Lock()
        finished = []

        def decide(req, creds):
            key = req["history"][-1]["text"].split()[-1]
            response = blocked(req, creds)
            with lock:
                finished.append(key)
            if key in failures:
                raise ModelError("不可重试")
            return response

        self.model.side_effect = decide
        q.start()
        for batch in batches:
            race(batch, self.submit)
            first, second, third = [self.started.get(timeout=8) for _ in range(3)]
            self.assertTrue({first, second, third} <= set(batch))
            # The first two calls stay gated while the third frees a slot.
            self.gates[third].set()
            fourth = self.started.get(timeout=8)
            self.assertIn(fourth, batch)
            self.assertEqual(finished[-1], third)
            for key in batch:
                self.gates[key].set()
            for _ in range(26):
                self.assertIn(self.started.get(timeout=8), batch)
            self.drained()
            self.assertEqual(self.peak, 3)
        self.assertCountEqual(self.calls, tasks)
        self.assertCountEqual(finished, tasks)
        self.assertCountEqual(self.rows("SELECT task_id,state FROM runs"),
                              [(k, "failed" if k in failures else "done") for k in tasks])
        self.assertEqual(self.rows("SELECT state,COUNT(*) FROM runs GROUP BY state ORDER BY state"),
                         [("done", 270), ("failed", 30)])
        self.assertCountEqual(self.rows("""SELECT task_id FROM events
            WHERE json_extract(payload,'$.type')='error'
               OR (json_extract(payload,'$.type')='message' AND json_extract(payload,'$.agent')='Byte')"""),
                              [(k,) for k in tasks])
        for key in probes:
            self.submit(key)
        self.expect(*probes)
        self.snapshot(probes, [])
        self.assertIsNone(q.claim("Byte"))
        self.release()
        self.drained()
        self.assertEqual(self.peak, 3)
        self.assertCountEqual(self.calls, tasks + probes)
        self.assertEqual(q.capacities["Byte"], 3)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM runs WHERE state='done'"), [(273,)])
        self.assertIsNone(q.active())

    def test_que_030_invalid_capacity_preserves_queue(self):
        q = self.start_busy("ABC", 2)
        workers = list(q.workers)
        for value in (0, -1, 1.5, None, MAX_CAPACITY + 1, True):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "并发上限"):
                    q.set_capacity("Byte", value)
                self.assertEqual(q.capacities["Byte"], 2)
                self.assertEqual(q.workers, workers)
                self.snapshot("AB", ["C"])
                self.assertIsNone(q.claim("Byte"))
        self.gates["A"].set()
        self.expect("C")
        self.snapshot("BC", [])
        self.completed("ABC", 2)
