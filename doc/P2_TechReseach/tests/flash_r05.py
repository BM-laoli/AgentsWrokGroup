"""Live R05 scheduling checks. Gates hold delivery only after Pi returns."""
from queue import Queue
from threading import Event

from orbit.locks import dispatch, manager
from orbit.project import locked_file
from orbit.queue_policy import MAX_CAPACITY, RetryableError
from orbit.scheduler import QueueFull, _executing
from tests.flash_audit import FlashAgent, FlashCase
from tests.flash_r02 import race
from tests.flash_r04 import Member, key_of


CAPS = {
    "QUE-005": 3, "QUE-011": 3, "QUE-012": 5, "QUE-013": 4,
    "QUE-021": 5, "QUE-022": 10, "QUE-023": 4, "QUE-024": 4,
    "QUE-025": 4, "QUE-027": 3, "QUE-028": 3, "QUE-030": 3,
}


class FileMember(FlashAgent):
    def tools(self, observations):
        if not observations:
            return ["read_file"]
        if _executing.get()["task_id"] == "T1" and len(observations) == 1:
            return ["edit_file"]
        return []


class PolicyFlashTests(FlashCase):
    def queue(self, keys, slots=1, *, identities=("Byte",), instructions=None, **options):
        self.arrivals = Queue()
        self.gates = {k: Event() for k in keys}

        def hold(request):
            key = _executing.get()["task_id"]
            if key in self.gates:
                self.arrivals.put(key)
                if not self.gates[key].wait(900):
                    raise TimeoutError(f"{key} 等待放行超时")

        members = {k: Member("Pico" if k == "Pico" else "Byte", "桌宠研发",
            request_audit=hold, instruction=(instructions or {}).get(k,
            "只处理当前任务，直接用一句话回复林一，不转交。")) for k in identities}
        q = self.start(members, dict.fromkeys(identities, slots), manual=True, **options)
        for gate in self.gates.values():
            self.addCleanup(gate.set)
        return q

    def submit(self, key, agent="Byte", text="为桌宠取一个昵称。", budget=1, **options):
        return self.q.submit(key, "group", agent, f"{key} {text}", root=self.root,
                             budget=budget, **options)

    def expect(self, *keys):
        self.assertCountEqual([self.arrivals.get(timeout=300) for _ in keys], keys)

    def state(self, key, expected):
        self.t.wait(lambda: self.t.state(key) in (expected, "failed", "done"), key, 540)
        self.assertEqual(self.t.state(key), expected, self.errors())

    def snapshot(self, running, queued=(), **waiting):
        rows = self.t.rows("SELECT task_id,state FROM runs WHERE state!='done' ORDER BY trigger_seq")
        self.assertEqual([k for k, s in rows if s == "queued"], list(queued))
        self.assertCountEqual([(k, s) for k, s in rows if s != "queued"],
                              [(k, "running") for k in running] + list(waiting.items()))

    def ready(self):
        return self.t.rows("""SELECT task_id,ready_seq FROM runs JOIN run_policy ON id=run_id
                              WHERE state='queued' ORDER BY ready_seq""")

    def finish(self, keys, resumed=None):
        self.t.drain()
        self.assertCountEqual(self.t.rows("""SELECT task_id,state,generation,remaining FROM runs
            JOIN tasks ON tasks.id=task_id JOIN run_policy ON runs.id=run_id"""),
            [(k, "done", 2 if k == resumed else 1, 0) for k in keys])

    def ordered(self, first, rest):
        self.gates[first].set()
        for key in rest:
            self.expect(key)
            self.gates[key].set()
        order = [first, *rest]
        self.finish(order)
        self.assertEqual([key_of(c) for c in self.calls], order)

    def busy(self, keys, slots=1, **options):
        q = self.queue(keys, slots, **options)
        for key in keys:
            self.submit(key)
        q.start()
        self.expect(*keys[:slots])
        self.snapshot(keys[:slots], keys[slots:])
        return q

    def release_all(self):
        for gate in self.gates.values():
            gate.set()
        self.finish(self.gates)
        self.assertCountEqual([key_of(c) for c in self.calls], list(self.gates))

    def test_que_005_same_name_distinct_identities(self):
        q = self.queue("ABC", identities=("B1", "B2"))
        for name in q.members:
            root = self.root / ("project-" + name)
            root.mkdir()
            q.collaboration.configure(name, root, {name: "Byte"})
        q.start()
        for key, name in zip("ABC", ("B1", "B1", "B2")):
            q.submit(key, name, name, f"{key} 为桌宠取一个昵称。", budget=1,
                     root=self.root / ("project-" + name))
            if key == "A":
                self.expect("A")
        self.expect("C")
        self.gates["C"].set()
        self.state("C", "done")
        self.snapshot("A", "B")
        self.gates["A"].set()
        self.expect("B")
        self.release_all()
        for call, key, name in zip(self.calls, "ACB", ("B1", "B2", "B1")):
            self.assertEqual((call["agent"], call["identity"]), ("Byte", name))
            self.assertIn("project-" + name, call["system"])
            self.assertEqual(call["history"], [dict(sender="林一", text=f"@{name} {key} 为桌宠取一个昵称。")])

    def test_que_011_dependency_rejoins_tail(self):
        q = self.queue(["T1", "T2", "T3"], global_limit=1)
        self.submit("T1", text="给接口文档提一条建议。", dependency="接口文档")
        self.submit("T2", text="给托盘图标提一条建议。")
        self.submit("T3", text="给日志检查提一条建议。")
        q.start()
        self.expect("T2")
        self.snapshot(["T2"], ["T3"], T1="waiting_dependency")
        self.assertFalse(q.dependency_ready("T1", "其他文档"))
        self.assertCountEqual(race(["接口文档"] * 2, lambda d: q.dependency_ready("T1", d)),
                              [True, False])
        before, after = self.ready()
        self.assertEqual((before[0], after[0]), ("T3", "T1"))
        self.assertLess(before[1], after[1])
        self.ordered("T2", ["T3", "T1"])

    def test_que_012_read_while_writer_waits(self):
        timer = self.root / "timer.py"
        timer.write_bytes(b"pause = 0\nreset = 0\n")
        (self.root / "README.md").write_bytes(b"build: PET-731")
        editing, proceed = Event(), Event()

        def hold(request):
            if request["tools"] == ["edit_file"]:
                editing.set()
                if not proceed.wait(600):
                    raise TimeoutError("等待 Nova 持锁超时")

        member = FileMember("Byte", "开发", request_audit=hold, instruction=
            "先用无参数 read_file 读取宿主映射的目标。修改任务再用 edit_file 唯一替换，"
            "保留格式和换行。完成后直接简短回复林一，不转交。")
        q = self.start({"Byte": member}, global_limit=1)
        self.addCleanup(proceed.set)
        self.submit("T1", text="读取 timer.py，只把 reset = 0 改为 reset = 1。", filename=timer.name, budget=3)
        self.t.wait(lambda: editing.is_set() or self.t.state("T1") not in ("running", "queued"),
                    "等候编辑决策", 540)
        self.assertTrue(editing.is_set(), self.errors())
        run, = self.t.rows("SELECT id FROM runs WHERE task_id='T1'")[0]
        with dispatch("Nova", None, group="group"), locked_file(self.root, timer.name):
            proceed.set()
            self.state("T1", "waiting_lock")
            self.assertTrue(manager.blocking_paths(run, "Nova"))
            self.submit("T2", text="只读 README.md，告诉林一 build 的原始值。", filename="README.md", budget=2)
            self.state("T2", "done")
            self.snapshot([], T1="waiting_lock")
            self.assertEqual(timer.read_bytes(), b"pause = 0\nreset = 0\n")
            self.assertEqual([key_of(c) for c in self.calls], ["T1", "T1", "T2", "T2"])
            read, = self.calls[-1]["observations"]
            self.assertEqual((read["name"], read["path"], read["content"]),
                             ("read_file", "README.md", "build: PET-731"))
            self.assertIn("PET-731", self.t.events()[-1]["text"])
        self.finish(["T1", "T2"], resumed="T1")
        self.assertEqual(timer.read_bytes(), b"pause = 0\nreset = 1\n")
        read, edit = self.calls[-1]["observations"]
        self.assertEqual((read["name"], edit["name"], read["revision"]),
                         ("read_file", "edit_file", edit["previous"]))
        edits = [e for e in self.t.events() if e.get("name") == "edit_file" or e.get("action") == "edit_file"]
        self.assertEqual([e.get("state") for e in edits], [None, "waiting_write", None])
        self.assertEqual({(e["run_id"], e["call_id"]) for e in edits}, {(run, edit["call_id"])})

    def test_que_013_nova_replies_once(self):
        q = self.queue(["child", "T2"], identities=("Byte", "Nova"), instructions={
            "Byte": "T1 首次只向 Nova 发消息询问接口字段，收件人填 Nova。收到 Nova 回信后将字段原样发给林一。"
                    "独立的 T2 直接一句话回复林一。",
            "Nova": "你的 ID 是 Nova。接口中剩余秒数的字段是 remaining_sec。只发给 Byte，告知字段原名。"})
        self.bind()
        self.submit("T1", text="请向 Nova 询问剩余秒数的接口字段，等其答复后告诉我。", budget=3,
                    wait_for_reply="Nova")
        q.start()
        self.state("T1", "waiting_reply")
        run, = self.t.rows("SELECT id FROM runs WHERE task_id='T1'")[0]
        q.delegate(run, "child", budget=1)
        self.expect("child")
        self.submit("T2", text="独立任务，给日志取一个简短标题。")
        self.expect("T2")
        self.snapshot(["child", "T2"], T1="waiting_reply")
        self.gates["child"].set()
        self.state("child", "done")
        self.snapshot(["T2"], ["T1"])
        self.assertIsNone(q.claim("Byte"))
        self.gates["T2"].set()
        self.finish(["T1", "T2", "child"], resumed="T1")
        self.assertEqual(self.t.rows("SELECT id FROM runs WHERE task_id='T1'"), [(run,)])
        first, nova, other, last = self.calls
        self.assertEqual((nova["agent"], nova["identity"], key_of(other)), ("Byte", "Nova", "T2"))
        self.assertEqual(last["history"][:-1], first["history"] + nova["history"])
        answer = last["history"][-1]
        self.assertEqual(answer["sender"], "Nova")
        self.assertIn("remaining_sec", answer["text"])
        self.assertIn("remaining_sec", self.t.events()[-1]["text"])

    def test_que_021_non_preemptive_priority(self):
        q = self.queue("ABCDE")
        self.submit("A")
        q.start()
        self.expect("A")
        for key in "BCDE":
            self.submit(key, priority=int(key in "DE"))
        self.snapshot("A", "BCDE")
        self.assertIsNone(q.claim("Byte"))
        self.ordered("A", "DEBC")

    def test_que_022_bounded_overtakes(self):
        high = [f"H{i}" for i in range(1, 9)]
        q = self.queue(["A", "L", *high])
        self.submit("A")
        q.start()
        self.expect("A")
        self.submit("L", priority=-1)
        for key in high:
            self.submit(key, priority=1)
        self.snapshot("A", ["L", *high])
        self.ordered("A", [*high[:3], "L", *high[3:]])

    def test_que_023_expand_without_submission(self):
        q = self.busy("ABCD")
        original = self.t.rows("SELECT id FROM runs WHERE task_id='A'")
        q.set_capacity("Byte", 3)
        self.expect("B", "C")
        self.snapshot("ABC", "D")
        self.assertEqual(self.t.rows("SELECT id FROM runs WHERE task_id='A'"), original)
        self.assertIsNone(q.claim("Byte"))
        self.release_all()

    def test_que_024_shrink_without_preemption(self):
        q = self.busy("ABCD", 3)
        q.set_capacity("Byte", 1)
        self.snapshot("ABC", "D")
        for key, running in (("B", "AC"), ("C", "A")):
            self.gates[key].set()
            self.state(key, "done")
            self.assertIsNone(q.claim("Byte"))
            self.snapshot(running, "D")
        self.gates["A"].set()
        self.expect("D")
        self.snapshot("D")
        self.release_all()

    def test_que_025_reuse_rejected_key(self):
        q = self.queue("ABCK", queue_limit=2)
        self.submit("A")
        q.start()
        self.expect("A")
        for key in "BC":
            self.submit(key)

        def submit_d():
            return self.submit("K", text="任务 D，给桌宠取一个昵称。")

        with self.assertRaisesRegex(QueueFull, "队列已满"):
            submit_d()
        self.assertFalse(self.t.rows("SELECT id FROM tasks WHERE id='K'"))
        self.assertFalse(self.t.rows("SELECT seq FROM events WHERE task_id='K'"))
        self.snapshot("A", "BC")
        self.gates["A"].set()
        self.expect("B")
        self.assertEqual((submit_d(), submit_d()), ("group", "group"))
        self.assertEqual([k for k, _ in self.ready()], ["C", "K"])
        self.gates["B"].set()
        self.expect("C")
        self.gates["C"].set()
        self.expect("K")
        self.release_all()
        self.assertEqual([key_of(c) for c in self.calls], list("ABCK"))

    def test_que_027_offline_then_online_twice(self):
        q = self.queue(["T1", "T2", "T3"], identities=("Byte", "Pico"))
        q.set_online("Byte", False)
        q.start()
        workers = list(q.workers)
        self.submit("T1")
        self.submit("T2")
        self.submit("T3", "Pico")
        self.expect("T3")
        self.gates["T3"].set()
        self.state("T3", "done")
        self.snapshot([], ["T1", "T2"])
        self.assertIsNone(q.claim("Byte"))
        self.assertEqual([c["agent"] for c in self.calls], ["Pico"])
        for _ in range(2):
            q.set_online("Byte", True)
        self.assertEqual(q.workers, workers)
        self.expect("T1")
        self.gates["T1"].set()
        self.expect("T2")
        self.release_all()
        self.assertEqual([key_of(c) for c in self.calls], ["T3", "T1", "T2"])

    def test_que_028_backoff_until_deadline(self):
        now, delivered = 0, []

        def after_pi(request):
            delivered.append((key_of(request), now))
            if delivered == [("A", 0)] and self.meter.success == 1:
                raise RetryableError("宿主接收故障", delay=30)

        member = Member("Byte", "开发", request_audit=after_pi, instruction="只用一句话直接回复林一。")
        q = self.start({"Byte": member}, manual=True, global_limit=1, clock=lambda: now)
        self.submit("A", budget=2)
        self.submit("B")
        original = q.claim("Byte")
        q.execute(original)
        self.snapshot([], "B", A="backoff")
        self.assertEqual(self.t.rows("SELECT retry_at FROM run_policy WHERE retry_at IS NOT NULL"), [(30,)])
        now = 5
        other = q.claim("Byte")
        self.assertEqual(other["task_id"], "B")
        q.execute(other)
        self.snapshot([], A="backoff")
        self.assertIsNone(q.claim("Byte"))
        now = 29
        self.assertIsNone(q.claim("Byte"))
        self.assertEqual(delivered, [("A", 0), ("B", 5)])
        self.snapshot([], A="backoff")
        now = 30
        jobs = [job for job in race(["Byte"] * 3, q.claim) if job]
        self.assertEqual([job["id"] for job in jobs], [original["id"]])
        self.assertGreater(jobs[0]["ready_seq"], other["ready_seq"])
        q.execute(jobs[0])
        self.assertEqual(delivered, [("A", 0), ("B", 5), ("A", 30)])
        self.assertIsNone(q.claim("Byte"))
        self.finish("AB", resumed="A")

    def test_que_030_invalid_capacity_keeps_queue(self):
        q = self.busy("ABC", 2)
        workers = list(q.workers)
        for value in (0, -1, 1.5, None, MAX_CAPACITY + 1, True):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "并发上限"):
                    q.set_capacity("Byte", value)
                self.assertEqual(q.capacities["Byte"], 2)
                self.assertEqual(q.workers, workers)
                self.snapshot("AB", "C")
                self.assertIsNone(q.claim("Byte"))
        self.gates["A"].set()
        self.expect("C")
        self.snapshot("BC")
        self.release_all()
