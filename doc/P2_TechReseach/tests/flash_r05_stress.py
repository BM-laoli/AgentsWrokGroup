"""QUE-029. Ten rounds of 30 real decisions, admitted in groups of ten."""
from queue import Queue
from threading import Event

from orbit.agent import ModelError
from orbit.scheduler import _executing
from tests.flash_audit import FlashCase
from tests.flash_r02 import QueueAgent, key_of, race


class StressMember(QueueAgent):
    def decide(self, *args, **kwargs):
        result = super().decide(*args, **kwargs)
        # Fail delivery only after the provider returned a valid decision.
        if _executing.get()["task_id"].endswith("-10"):
            raise ModelError("指定的交付异常")
        return result


class StressFlashTests(FlashCase):
    def test_que_029_recycle_three_slots(self):
        self.run_groups(30)

    def run_groups(self, count):
        arrived = Queue()
        keys = [f"G{g:02}-{i:02}" for g in range(1, count+1) for i in range(1, 11)]
        probes = ["P1", "P2", "P3"]
        gates = {k: Event() for k in keys + probes}

        def hold(request):
            key = key_of(request)
            arrived.put(key)
            if not gates[key].wait(300):
                raise TimeoutError("等待释放任务超时")

        agent = StressMember("Byte", "开发", request_audit=hold,
            instruction="每条独立任务只需要直接回复林一，正文只写一个简短昵称，不转交。")
        q = self.start({"Byte": agent}, {"Byte": 3}, manual=True)
        for gate in gates.values():
            self.addCleanup(gate.set)
        with q.tx() as db:
            db.execute("CREATE TABLE claims(task, active)")
            db.execute("""CREATE TRIGGER trace_claim AFTER UPDATE OF state ON runs
                WHEN new.state='running' BEGIN
                INSERT INTO claims SELECT new.task_id,count(*) FROM runs WHERE state='running';
                END""")
        q.start()

        def submit(key):
            self.t.submit(key, "Byte", f"{key} 请给桌宠取个两字昵称，直接回复林一。", 1)

        for i in range(0, len(keys), 10):
            group = keys[i:i+10]
            race(group, submit)
            first, second, third = [arrived.get(timeout=280) for _ in range(3)]
            gates[third].set()
            fourth = arrived.get(timeout=280)
            self.assertEqual([self.t.state(k) for k in (first, second, fourth)], ["running"]*3)
            self.assertIn(self.t.state(third), ("done","failed"))
            for key in group:
                gates[key].set()
            self.t.drain()
            self.assertCountEqual([first, second, third, fourth] +
                                  [arrived.get_nowait() for _ in range(6)], group)
            rows = self.t.rows("SELECT task_id,state FROM runs WHERE task_id LIKE ?", group[0][:4]+"%")
            print(f"QUE-029 {i+10}/{len(keys)} valid={self.meter.success} "
                  f"done={sum(s=='done' for _,s in rows)} failed={sum(s=='failed' for _,s in rows)} "
                  f"peak={self.meter.peak}", flush=True)
            if self.meter.success < i+8:
                self.fail("多次真实请求失败，停止后续组")
        race(probes, submit)
        self.assertCountEqual([arrived.get(timeout=280) for _ in probes], probes)
        self.assertEqual([self.t.state(k) for k in probes], ["running"] * 3)
        self.assertIsNone(q.claim("Byte"))
        for k in probes:
            gates[k].set()
        self.t.drain()
        self.assertEqual(q.capacities["Byte"], 3)
        self.assertIsNone(q.active())
        self.assertCountEqual([key_of(c) for c in self.calls], keys + probes)
        self.assertCountEqual([k for k, in self.t.rows("SELECT task FROM claims")], keys + probes)
        self.assertEqual(self.t.rows("SELECT max(active) FROM claims"), [(3,)])
        self.assertLessEqual(self.meter.peak, 3)
        terminal = self.t.rows("""SELECT task_id FROM events
            WHERE json_extract(payload,'$.type')='error'
              OR (json_extract(payload,'$.type')='message' AND json_extract(payload,'$.agent')='Byte')""")
        self.assertCountEqual([k for k, in terminal], keys + probes)
        self.assertCountEqual(self.t.rows("SELECT task_id,state FROM runs"),
            [(k, "failed" if k.endswith("-10") else "done") for k in keys + probes])
        self.assertCountEqual(self.t.rows("""SELECT task_id,json_extract(payload,'$.message') FROM events
            WHERE json_extract(payload,'$.type')='error'"""),
            [(k, "指定的交付异常") for k in keys if k.endswith("-10")])
