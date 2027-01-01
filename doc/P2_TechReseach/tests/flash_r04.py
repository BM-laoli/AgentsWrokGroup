"""R04 live capacity checks. Gate delivery after Pi and trace actual slot claims."""
from dataclasses import dataclass
from threading import Event
from unittest.mock import patch

from orbit.agent import ModelError
from orbit.engineering import FILE
from orbit.run_limits import Limits
from orbit.store import Store
from tests.flash_audit import FlashAgent, FlashCase
from tests.live import PROFILE


@dataclass(frozen=True)
class Member(FlashAgent):
    tool: str = ""

    def tools(self, observations):
        return [self.tool] if self.tool and not observations else []


def key_of(request):
    return request["history"][-1]["text"].split()[1]


class CapacityFlashTests(FlashCase):
    def queue(self, keys, slots=1, *, tool="", budget=1, others=None, **options):
        self.arrived = {k: Event() for k in keys}
        self.gates = {k: Event() for k in keys}
        self.offset, self.budget = len(self.calls), budget

        def hold(request):
            if budget == 2 and not request["observations"]:
                return
            key = key_of(request)
            self.arrived[key].set()
            if not self.gates[key].wait(600 * budget):
                raise TimeoutError(f"{key} 等待放行超时")

        capacities = dict(Byte=slots, **(others or {}))
        members = {k: Member("Byte" if k == "Nova" else k, "桌宠研发", tool=tool,
            request_audit=hold, instruction="只处理当前任务。明确要求读写时先实际调用一次对应工具。"
            "无需工具或已有回执时用一句话直接回复林一，带上任务编号，不转交。")
            for k in capacities}
        q = self.start(members, capacities, manual=True, limits=Limits(retries=0), **options)
        for gate in self.gates.values():
            self.addCleanup(gate.set)
        with q.tx() as db:
            db.execute("CREATE TABLE claims(task, agent, personal, total)")
            db.execute("""CREATE TRIGGER count_claim AFTER UPDATE OF state ON runs
                WHEN new.state='running' BEGIN
                INSERT INTO claims SELECT new.task_id,new.agent,sum(agent=new.agent),count(*)
                FROM runs WHERE state IN ('running','stopping');
                END""")
        return q

    def submit(self, key, agent="Byte", text="为桌宠取一个简短昵称，直接回复林一。"):
        self.t.submit(key, agent, f"{key} {text}", self.budget)

    def snapshot(self, running, queued=(), **other):
        self.t.wait(lambda: all(self.arrived[k].is_set() or
            self.t.state(k) not in ("running", "queued") for k in running),
            f"等待 {running} 的真实响应", 540)
        for k in running:
            if not self.arrived[k].is_set():
                state = self.t.state(k)
                errors = [e["message"] for e in self.q.stream(k) if e["type"] == "error"] \
                    if state == "failed" else []
                self.fail(f"{k} 提前结束，状态 {state}，错误 {errors}")
        rows = self.t.rows("SELECT task_id,state FROM runs WHERE state!='done' ORDER BY trigger_seq")
        self.assertEqual([k for k, s in rows if s == "queued"], list(queued))
        self.assertCountEqual([(k, s) for k, s in rows if s != "queued"],
                              [(k, "running") for k in running] + list(other.items()))

    def release(self):
        for gate in self.gates.values():
            gate.set()

    def finish(self, *, unclaimed=(), **states):
        self.release()
        self.t.drain()
        errors = self.t.rows("""SELECT task_id,json_extract(payload,'$.message') FROM events
                              WHERE json_extract(payload,'$.type')='error'""")
        self.assertCountEqual(self.t.rows("SELECT task_id,state FROM runs"),
                              [(k, states.get(k, "done")) for k in self.gates], errors)
        expected = [k for k in self.gates if k not in unclaimed]
        calls = self.calls[self.offset:]
        self.assertCountEqual([key_of(c) for c in calls], expected * self.budget)
        trace = self.t.rows("SELECT * FROM claims ORDER BY rowid")
        self.assertCountEqual([k for k, *_ in trace], expected)
        for agent, slots in self.q.capacities.items():
            actual = [k for k, a, _, _ in trace if a == agent]
            ordered = self.t.rows("SELECT task_id FROM runs WHERE agent=? ORDER BY trigger_seq", agent)
            self.assertEqual(actual, [k for k, in ordered if k not in unclaimed])
            self.assertTrue(all(n <= slots for _, a, n, _ in trace if a == agent))
        if self.q.global_limit:
            self.assertLessEqual(max(row[3] for row in trace), self.q.global_limit)
        return calls

    def test_que_004_shared_slots_keep_group_context(self):
        groups = dict(A="G1", B="G2", C="G1", D="G2")
        q = self.queue(groups, 2, tool="read_file", budget=2)
        markers = {"G1": "PET-731", "G2": "KIT-942"}
        for group, marker in markers.items():
            root = self.root / group
            root.mkdir()
            (root / FILE).write_bytes(f'build = "{marker}"'.encode())
            q.collaboration.configure(group, root, {"Byte": "Byte"})
        q.start()
        for key, group in groups.items():
            q.submit(key, group, "Byte", f"{key} 请先用无参数的 read_file 读取一次 {FILE}，"
                     "再直接告诉林一 build 的原始值。", budget=2, root=self.root / group)
            if key == "B":
                self.snapshot("AB")
        self.snapshot("AB", "CD")
        self.assertIsNone(q.claim("Byte"))
        self.gates["B"].set()
        self.snapshot("AC", "D")
        self.gates["A"].set()
        self.snapshot("CD")
        calls = self.finish()
        receipts = set()
        for key, group in groups.items():
            first, last = [c for c in calls if key_of(c) == key]
            self.assertEqual(first["observations"], [])
            self.assertEqual(first["history"], last["history"])
            self.assertEqual(len(last["history"]), 1)
            self.assertIn(group, last["system"])
            item, = last["observations"]
            self.assertEqual((item["name"], item["content"]),
                             ("read_file", f'build = "{markers[group]}"'))
            receipts.add(item["call_id"])
            reply, = [e["text"] for e in self.t.events(group) if e["task_id"] == key
                      and e["type"] == "message" and e["agent"] == "Byte"]
            self.assertIn(markers[group], reply)
        self.assertEqual(len(receipts), 4)

    def test_que_006_independent_agent_limits(self):
        keys = ("B1", "B2", "B3", "P1", "P2", "A1")
        q = self.queue(keys, 2, others=dict(Pico=1, Atlas=1))
        for key in keys:
            self.submit(key, {"B": "Byte", "P": "Pico", "A": "Atlas"}[key[0]])
        q.start()
        self.snapshot(["B1", "B2", "P1", "A1"], ["B3", "P2"])
        self.assertIsNone(q.claim("Pico"))
        self.gates["P1"].set()
        self.snapshot(["B1", "B2", "P2", "A1"], ["B3"])
        self.assertIsNone(q.claim("Byte"))
        self.finish()

    def test_que_007_global_limit_wakes_other_agent(self):
        q = self.queue(["B1", "B2", "N1", "N2"], 2, others=dict(Nova=2), global_limit=3)
        self.bind()
        self.submit("B1")
        self.submit("B2")
        q.start()
        self.snapshot(["B1", "B2"])
        self.submit("N1", "Nova")
        self.submit("N2", "Nova")
        self.snapshot(["B1", "B2", "N1"], ["N2"])
        self.assertIsNone(q.claim("Nova"))
        self.gates["B1"].set()
        self.snapshot(["B2", "N1", "N2"])
        calls = self.finish()
        self.assertEqual([(c["agent"], c["identity"]) for c in calls if key_of(c).startswith("N")],
                         [("Byte", "Nova")] * 2)

    def test_que_010_two_releases_refill_both_slots(self):
        q = self.queue("ABCDEFG", 3)
        self.gates["B"] = self.gates["A"]
        for key in self.gates:
            self.submit(key)
        q.start()
        self.snapshot("ABC", "DEFG")
        self.gates["A"].set()
        self.snapshot("CDE", "FG")
        self.finish()

    def abc(self, request):
        self.submit("A", text=request)
        self.submit("B", text="直接告诉林一编号 B 的验收标记是 SKY-812，无需工具。")
        self.submit("C")
        self.q.start()
        slots = self.q.capacities["Byte"]
        self.snapshot("ABC"[:slots], "ABC"[slots:])

    def test_que_016_tool_exception_releases_one_slot(self):
        raw = b'build = "DEV-190"'
        (self.root / FILE).write_bytes(raw)
        failed = Event()

        def fail_revision(data):
            if data == raw:
                failed.set()
            raise RuntimeError("读取文件后无法计算版本")

        self.queue("ABC", 2, tool="read_file")
        with patch("orbit.engineering.revision", new=fail_revision):
            self.abc(f"请实际用无参数的 read_file 读取 {FILE} 确认 build 值。工具申请只含 type 和 name。")
            self.gates["A"].set()
            self.snapshot("BC", A="failed")
        self.assertTrue(failed.is_set(), self.errors())
        self.finish(A="failed")
        events = [e for e in self.t.events() if e["task_id"] == "A"]
        self.assertEqual([e["action"] for e in events if e["type"] == "decision"], ["read_file"])
        self.assertEqual(sum(e["type"] == "error" for e in events), 1)

    def test_que_017_cancel_queued_twice(self):
        q = self.queue("ABC")
        self.abc("给番茄钟起一个名字，直接回复林一。")
        q.stop("B")
        q.stop("B")
        self.snapshot("A", "C", B="stopped")
        self.assertIsNone(q.claim("Byte"))
        self.gates["A"].set()
        self.snapshot("C", B="stopped")
        self.finish(unclaimed="B", B="stopped")
        self.assertEqual(self.t.remaining("B"), 1)
        self.assertEqual([e["type"] for e in q.stream("B")], ["message", "error", "done"])

    def test_que_018_stop_discards_late_write(self):
        q = self.queue("ABC", 2, tool="write_file")
        rejected = Event()
        turn = q.continuations.turn

        def observe(job, member, timeline, credentials, publish, remaining, *, root):
            def record(event):
                try:
                    return publish(event)
                except ModelError:
                    if (job["task_id"] == "A" and event["type"] == "decision"
                            and event["action"] == "write_file"):
                        rejected.set()
                    raise
            return turn(job, member, timeline, credentials, record, remaining, root=root)

        q.continuations.turn = observe
        self.abc("请立即实际调用 write_file 在工程根目录创建新文件 late.py，内容为 x = 1。")
        q.stop("A")
        self.snapshot("B", "C", A="stopping")
        self.assertIsNone(q.claim("Byte"))
        self.gates["A"].set()
        self.snapshot("BC", A="stopped")
        self.finish(A="stopped")
        self.assertTrue(rejected.is_set(), "未观察到宿主拦截真实 write_file 决策")
        self.assertFalse((self.root / "late.py").exists())
        self.assertEqual(self.t.rows("SELECT wrote FROM runs WHERE task_id='A'"), [(0,)])
        self.assertEqual([e["type"] for e in q.stream("A")], ["message", "error", "done"])
        self.assertIn("SKY-812", [e["text"] for e in q.stream("B") if e["type"] == "message"][-1])

    def test_que_019_first_terminal_commit_wins(self):
        for cancel_first in (False, True):
            if cancel_first:
                self.store = Store(self.root / "second.sqlite3", profile_path=PROFILE)
            q = self.queue(["T1", "T2"])
            self.submit("T1")
            self.submit("T2")
            q.start()
            self.snapshot(["T1"], ["T2"])
            if cancel_first:
                q.stop("T1")
                self.snapshot([], ["T2"], T1="stopping")
            self.gates["T1"].set()
            if cancel_first:
                self.snapshot(["T2"], T1="stopped")
            else:
                self.snapshot(["T2"])
                q.stop("T1")
            self.finish(T1="stopped" if cancel_first else "done")
            self.assertEqual([e["type"] for e in q.stream("T1") if e["type"] in ("message", "error")],
                             ["message", "error" if cancel_first else "message"])
            q.close()

    def test_que_020_fifo_with_frozen_clock(self):
        now = 1700000000
        q = self.queue("BCA", clock=lambda: now)
        with patch("time.time", return_value=now), patch("time.time_ns", return_value=now * 10**9):
            for key in "BCA":
                self.submit(key)
        self.assertEqual(self.t.rows("SELECT task_id,ready_seq FROM runs JOIN run_policy ON id=run_id "
                                     "ORDER BY ready_seq"), [("B", 1), ("C", 2), ("A", 3)])
        q.start()
        for i, key in enumerate("BCA"):
            self.snapshot(key, "BCA"[i+1:])
            self.gates[key].set()
        self.assertEqual([key_of(c) for c in self.finish()], list("BCA"))
