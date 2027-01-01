"""R02 live queue, replay and handoff checks. Only the host controls timing."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

from orbit.engineering import FILE, revision
from orbit.run_limits import Limits
from orbit.store import Store
from tests.flash_audit import FlashCase, FlashAgent
from tests.live import PROFILE


def race(items, action):
    ready = Barrier(len(items))

    def run(item):
        ready.wait(30)
        return action(item)

    with ThreadPoolExecutor(len(items)) as pool:
        return list(pool.map(run, items))


def key_of(request):
    return request["history"][-1]["text"].split()[1]


class QueueAgent(FlashAgent):
    def tools(self, observations):
        return []


class Reader(FlashAgent):
    def tools(self, observations):
        return [] if observations else ["read_file"]


class QueueFlashTests(FlashCase):
    def open_queue(self, slots=1, keys=(), members=None):
        self.gates = {k: Event() for k in keys}

        def hold(request):
            gate = self.gates.get(key_of(request))
            if gate and not gate.wait(300):
                raise TimeoutError("等待放行超时")

        if members is None:
            members = {"Byte": QueueAgent("Byte", "开发", request_audit=hold,
                instruction="只处理最后一条独立任务，直接用一句话答复林一，带上任务编号，不转发。")}
        q = self.start(members, {k: slots for k in members}, manual=True, limits=Limits(retries=0))
        if keys:
            with q.tx() as db:
                db.execute("CREATE TABLE slot_trace(task, active)")
                db.execute("""CREATE TRIGGER slot_claim AFTER UPDATE OF state ON runs
                    WHEN new.state='running' BEGIN
                    INSERT INTO slot_trace SELECT new.task_id,count(*) FROM runs WHERE state='running';
                    END""")
        for gate in self.gates.values():
            self.addCleanup(gate.set)
        return q

    def submit(self, key, topic="桌宠", filename=FILE):
        return self.q.submit(key, "group", "Byte", f"{key} 为{topic}提一条简短设计建议。",
                             budget=1, root=self.root, filename=filename)

    def snapshot(self, running, queued, started):
        self.t.wait(lambda: len(self.calls) >= len(started), "等待真实请求进入")
        rows = self.t.rows("SELECT task_id,state FROM runs ORDER BY trigger_seq")
        self.assertCountEqual([k for k, s in rows if s == "running"], running)
        self.assertEqual([k for k, s in rows if s == "queued"], queued)
        self.assertCountEqual([key_of(c) for c in self.calls], started)
        self.assertFalse(any(e["type"] in ("engineering", "mcp", "file") for e in self.t.events()))

    def peak(self, expected):
        # Only pi intervals count. Time spent at a post-response gate is excluded.
        edges = [(c[field], delta) for c in self.calls
                 for field, delta in (("started", 1), ("ended", -1))]
        active = high = 0
        for _, delta in sorted(edges):
            active += delta
            high = max(high, active)
        self.assertEqual(high, expected)

    def complete(self, keys, slots):
        for gate in self.gates.values():
            gate.set()
        self.t.drain()
        self.assertCountEqual([key_of(c) for c in self.calls], keys)
        self.peak(slots)
        if self.gates:
            claims = self.t.rows("SELECT task,active FROM slot_trace ORDER BY rowid")
            self.assertEqual([k for k, _ in claims],
                             [k for k, in self.t.rows("SELECT id FROM tasks ORDER BY first_seq")])
            self.assertEqual(max(n for _, n in claims), slots)
        self.assertCountEqual(self.t.rows("""SELECT task_id,state,generation FROM runs
            JOIN run_policy ON runs.id=run_id"""), [(k, "done", 1) for k in keys])
        self.assertCountEqual([e["task_id"] for e in self.t.events()
                               if e["type"] == "message" and e["agent"] == "Byte"], keys)

    def test_que_001_single_slot_fifo(self):
        keys = ["T1", "T2", "T3", "T4"]
        q = self.open_queue(1, keys)
        for key, topic in zip(keys, ("计时器", "设置页", "托盘", "日志")):
            self.submit(key, topic)
        q.start()
        for i, key in enumerate(keys):
            self.snapshot([key], keys[i+1:], keys[:i+1])
            self.gates[key].set()
        self.complete(keys, 1)
        self.assertEqual([key_of(c) for c in self.calls], keys)

    def test_que_002_three_slots_refill_in_order(self):
        keys = ["T1", "T2", "T3", "T4", "T5"]
        q = self.open_queue(3, keys)
        for key, topic in zip(keys, ("计时器", "托盘", "配色", "日志", "关于页")):
            path = self.root / f"{key}.py"
            path.write_text(f'# {topic}\n', encoding="utf8")
            self.submit(key, topic, path.name)
        q.start()
        self.snapshot(keys[:3], keys[3:], keys[:3])
        self.gates["T2"].set()
        self.snapshot(["T1", "T3", "T4"], ["T5"], keys[:4])
        self.assertEqual(self.t.state("T2"), "done")
        self.gates["T1"].set()
        self.snapshot(keys[2:], [], keys)
        self.assertEqual(self.t.state("T1"), "done")
        self.complete(keys, 3)

    def test_que_003_same_thread_independent_roots(self):
        release = Event()
        q = self.open_queue(members={
            "Atlas": QueueAgent("Atlas", "规划", request_audit=lambda _: release.wait(300)),
            "Pico": QueueAgent("Pico", "复核输入样本的算术，不需要实测")})
        self.addCleanup(release.set)
        q.start()
        self.assertEqual(q.submit("T1", "group", "Atlas", "T1 一句话规划桌宠功能，直接答复林一。",
                                  budget=1, root=self.root), "group")
        self.snapshot(["T1"], [], ["T1"])
        self.assertEqual(q.submit("T2", "group", "Pico",
            "T2 仅按样本心算：应扣60秒，实扣18秒，少扣多少秒？直接用阿拉伯数字回答林一。",
            budget=1, root=self.root), "group")
        self.t.wait(lambda: self.t.state("T2") in ("done", "failed"), "Pico 独立交付")
        self.assertEqual(self.t.state("T2"), "done")
        messages = [e for e in q.stream("T2") if e["type"] == "message"]
        self.assertEqual([e["agent"] for e in messages], ["林一", "Pico"])
        self.assertIn("42", messages[-1]["text"])
        self.assertEqual(q.active("group"), "T1")
        self.snapshot(["T1"], [], ["T1", "T2"])
        release.set()
        self.t.drain()
        self.assertEqual(self.t.state("T1"), "done")
        self.assertEqual([c["agent"] for c in self.calls], ["Atlas", "Pico"])
        self.peak(2)

    def test_que_008_twenty_submissions_one_free_slot(self):
        keys = [f"T{i}" for i in range(1, 23)]
        q = self.open_queue(3, keys)
        q.start()
        for key in keys[:2]:
            self.submit(key)
        self.snapshot(keys[:2], [], keys[:2])
        self.assertEqual(race(keys[2:], self.submit), ["group"] * 20)
        ordered = [k for k, in self.t.rows("SELECT id FROM tasks ORDER BY first_seq")]
        self.snapshot(ordered[:3], ordered[3:], ordered[:3])
        self.assertIsNone(q.claim("Byte"))
        self.complete(keys, 3)

    def test_que_009_three_claimers_one_task(self):
        q = self.open_queue(3)
        self.submit("T1")
        claims = race(["Byte"] * 3, q.claim)
        self.assertEqual(claims.count(None), 2)
        job = next(j for j in claims if j is not None)
        self.assertEqual(job["task_id"], "T1")
        self.assertEqual(len(self.calls), 0)
        q.execute(job)
        self.complete(["T1"], 1)

    def test_que_015_independent_call_budgets(self):
        both = Barrier(2)

        def sync(request):
            if not request["observations"]:
                both.wait(270)

        path = self.root / FILE
        path.write_bytes(b'build = "QA-731"\n')
        q = self.open_queue(2, members={"Byte": Reader("Byte", "开发", request_audit=sync,
            instruction="每个任务先用 read_file 读一次文件，有回执后直接答复林一，不转发。")})
        for key, budget in (("A", 1), ("B", 4)):
            self.t.submit(key, "Byte", f"{key} 先读取 tomato_potato.py，再告诉我 build 的值。", budget)
        q.start()
        self.t.drain()
        self.assertCountEqual([key_of(c) for c in self.calls], ["A", "B", "B"])
        self.peak(2)
        self.assertEqual(self.t.rows("""SELECT task_id,remaining,state FROM runs JOIN tasks
            ON task_id=tasks.id ORDER BY task_id"""), [("A", 0, "failed"), ("B", 2, "done")])
        events = self.t.events()
        self.assertCountEqual([e["task_id"] for e in events if e["type"] == "engineering"
            and e["name"] == "read_file" and e.get("revision") == revision(path.read_bytes())], ["A", "B"])
        self.assertEqual([e["task_id"] for e in events if e["type"] == "error"
                          and "预算已耗尽" in e["message"]], ["A"])
        self.assertEqual(key_of(self.calls[-1]), "B")
        self.assertIn("QA-731", self.calls[-1]["observations"][0]["content"])

    def test_que_026_submit_between_empty_check_and_wait(self):
        q = self.open_queue()
        empty, resume = Event(), Event()
        self.addCleanup(resume.set)
        claim, attempts = q.claim, []

        def pause(name):
            job = claim(name)
            attempts.append(job and job["task_id"])
            if not job and not empty.is_set():
                empty.set()
                resume.wait(30)
            return job

        q.claim = pause
        q.start()
        self.assertTrue(empty.wait(10))
        self.submit("T1")
        self.assertEqual(self.t.state("T1"), "queued")
        resume.set()
        self.t.wait(lambda: len(attempts) >= 2, "入队通知唤醒", 10)
        self.assertEqual(attempts[:2], [None, "T1"])
        self.complete(["T1"], 1)

    def test_rec_005_replay_only_original_task_after_restart(self):
        members = {k: QueueAgent(k, role, instruction="用一句话直接回复林一，包含本轮指定标记。")
                   for k, role in (("Atlas", "规划"), ("Pico", "评估"))}
        q = self.open_queue(members=members)
        first = ("K5", "A", "Atlas", "规划桌宠，标记 PET-501")
        for payload in (first, ("K6", "A", "Pico", "评估桌宠待机动画，标记 ANI-602")):
            q.submit(*payload, root=self.root, budget=1)
            q.execute(q.claim(payload[2]))
            self.assertEqual(self.t.state(payload[0]), "done")
        history = self.store.events("A")
        self.assertEqual(len(history), 6)
        self.assertIn("PET-501", history[2]["text"])
        self.assertIn("ANI-602", history[-1]["text"])
        self.assertEqual(len(self.calls), 2)
        q.close()
        self.store = Store(self.store.path, profile_path=PROFILE)
        q = self.open_queue(members=members)
        q.start()
        for _ in range(2):
            self.assertEqual(q.submit(*first, root=self.root, budget=1), "A")
            self.assertEqual(list(q.stream("K5")), history[:3] + [dict(type="done")])
        self.assertEqual(self.store.events("A"), history)
        self.assertFalse(q.active())
        self.assertEqual(len(self.calls), 2)

    def test_msg_002_handoff_new_run_same_budget(self):
        path = self.root / FILE
        path.write_bytes(b'version = "v2"\ndef resume(timer):\n    timer.paused = False\n')
        q = self.open_queue(members={
            "Byte": QueueAgent("Byte", "开发", instruction="根据需求直接向负责测试的同事发交接消息。"),
            "Pico": QueueAgent("Pico", "测试", instruction="只向林一确认收到任务，注明版本号，不执行测试。")})
        self.t.submit("T1", "Byte", "T1 你的 tomato_potato.py 源码 v2 已备好。请直接交接给测试同事，"
                      "正文写明 T1 和“请测试 v2 暂停后恢复”。本轮只需对方确认接收。", 3)
        first = q.claim("Byte")
        q.execute(first)
        second = q.claim("Pico")
        self.assertIsNotNone(second)
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual((second["task_id"], second["remaining"]), ("T1", 2))
        q.execute(second)
        self.assertEqual([c["agent"] for c in self.calls], ["Byte", "Pico"])
        self.assertEqual(self.t.rows("SELECT state FROM runs ORDER BY trigger_seq"),
                         [("handed_off",), ("done",)])
        self.assertEqual(self.t.remaining("T1"), 1)
        messages = [e for e in self.t.events() if e["type"] == "message"]
        self.assertEqual([m["agent"] for m in messages], ["林一", "Byte", "Pico"])
        for job, message in zip((first, second), messages):
            self.assertEqual((message["seq"], message["task_id"], message["run_id"]),
                             (job["trigger_seq"], "T1", job["id"]))
        text = messages[1]["text"]
        self.assertTrue(text.startswith("@Pico "))
        for token in ("T1", "v2", "暂停", "恢复"):
            self.assertIn(token, text)
        self.assertEqual(self.calls[1]["history"][-1], dict(sender="Byte", text=text))
        self.assertIn("v2", messages[2]["text"])
        self.assertEqual(list(q.stream("T1")), self.store.events("group") + [dict(type="done")])
