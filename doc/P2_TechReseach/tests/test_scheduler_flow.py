"""One offline Web session spanning single work, a locked branch, replay and join."""
from collections import Counter
import json
from uuid import uuid4

import demo
import webapp
from orbit.project import locked_file
from tests.local_r09_harness import LocalCase, VERSION, wait_for
from tests.local_r09_web import watch
from tests.queue_harness import reply
from tests.test_webapp import serving


class SchedulerFlowTests(LocalCase):
    def test_same_room_lock_reconnect_and_join(self):
        def decide(name, text, obs):
            if name == "Byte":
                if text == "@Byte independent":
                    return reply("single-result")
                if not obs:
                    return dict(type="tool", name="read_file")
                return reply(obs[-1]["content"].strip(), "Atlas")
            if name == "Pico":
                return reply("peer-result", "Atlas")
            inputs = json.loads(text.splitlines()[-1])
            return reply(inputs["Byte"] + " / " + inputs["Pico"])

        self.answer = decide
        self.file.write_bytes(VERSION)
        self.app = self.enterContext(serving(webapp.make_server(
            0, self.path, root=self.root, members=self.members, global_limit=1)))
        q = self.app.scheduler
        self.assertEqual(q.capacities["Byte"], 1)
        # Force Byte to encounter the lock before Pico can run.
        q.set_online("Pico", False)
        plan = dict(request_id=uuid4().hex, thread="", join="Atlas",
                    targets={"Byte": "read source", "Pico": "check scope"})

        def dispatch():
            with self.http("dispatch", plan) as response:
                return json.load(response)

        events = []

        def read_snapshot(stream):
            self.assertEqual(json.loads(stream.readline()), dict(type="thread", id=thread))
            for line in stream:
                event = json.loads(line)
                if event["type"] == "tasks":
                    return {item["task_id"]: item for item in event["active"]}
                events.append(event)
            self.fail("Missing task snapshot")

        with locked_file(self.root, self.file.name):
            receipt = dispatch()
            thread = receipt["thread"]
            self.assertEqual(receipt["plan_id"], plan["request_id"])
            jobs = {j["agent_id"]: j["task_id"] for j in receipt["jobs"]}
            byte, pico = jobs["Byte"], jobs["Pico"]
            wait_for(lambda: (byte, "Byte", "waiting_lock", 1) in self.runs())
            with self.http(watch(thread)) as first:
                active = read_snapshot(first)
                self.assertEqual({k: v["state"] for k, v in active.items()},
                                 {byte: "waiting_lock", pico: "queued"})
                self.assertEqual(active[byte]["lock_path"], self.file.name)
                self.assertEqual(active[byte]["plan_id"], receipt["plan_id"])
            cursor = events[-1]["seq"]

            # While disconnected, replay both submissions. Only one global slot
            # and one Byte slot exist. Both must be free despite the waiting read.
            self.assertEqual(dispatch(), receipt)
            single = dict(request_id=uuid4().hex, thread=thread, at="Byte", text="independent")
            ack = self.post(single)
            self.assertEqual(ack, dict(task_id=single["request_id"], thread=thread))
            self.assertEqual(self.post(single), ack)
            q.set_online("Pico", True)
            wait_for(lambda: sum(state == "done" for _, _, state, _ in self.runs()) == 2)
            self.assertCountEqual(self.runs(), [(byte, "Byte", "waiting_lock", 1),
                                               (pico, "Pico", "done", 1),
                                               (ack["task_id"], "Byte", "done", 1)])
            self.assertEqual(self.rows("SELECT remaining FROM tasks WHERE id=?", byte),
                             [(demo.MAX_CALLS - 1,)])
            resumed = self.enterContext(self.http(watch(thread, cursor)))
            self.assertEqual(read_snapshot(resumed), {byte: active[byte]})

        tail = [json.loads(line) for line in resumed]
        self.assertEqual(tail[-2:], [dict(type="tasks", active=[]), dict(type="done")])
        events.extend(e for e in tail if "seq" in e)
        self.assertEqual(dispatch(), receipt)
        self.assertIsNone(q.active())
        reads = [e for e in events if e["type"] == "engineering" and e.get("name") == "read_file"]
        waiting, completed = reads
        self.assertEqual(waiting["state"], "waiting_read")
        self.assertEqual(completed["call_id"], waiting["call_id"])
        self.assertEqual(completed["run_id"], active[byte]["run_id"])
        join, = [e for e in events if e["type"] == "assignment" and e["node_id"] == "Atlas"]
        self.assertCountEqual(join["sources"], ["Byte", "Pico"])
        self.assertEqual(join["plan_id"], receipt["plan_id"])
        self.assertEqual([e["text"] for e in events if e["type"] == "message" and e["agent"] == "Atlas"],
                         ["@林一 extension = 300 / peer-result"])
        self.assertEqual([e["state"] for e in events if e["type"] == "plan"][-1], "done")
        self.assertEqual(Counter(name for name, _ in self.calls), {"Byte": 3, "Pico": 1, "Atlas": 1})
        self.assertEqual(self.rows("SELECT remaining FROM tasks WHERE id=?", byte),
                         [(demo.MAX_CALLS - 2,)])
        self.assertCountEqual(self.runs(), [(byte, "Byte", "done", 2), (pico, "Pico", "done", 1),
                                            (ack["task_id"], "Byte", "done", 1),
                                            (join["task_id"], "Atlas", "done", 1)])
        # Compare the concatenated HTTP streams with the persisted events in
        # order. A missing frame, duplicate, or misrouted task/run must fail.
        numbers = dict(self.rows("SELECT id,first_seq FROM tasks WHERE thread=?", thread))
        persisted = self.rows("SELECT seq,task_id,run_id,payload FROM events WHERE thread=? ORDER BY seq", thread)
        self.assertEqual(events, [
            dict(json.loads(raw), seq=seq, task_id=task, run_id=run, number=numbers.get(task))
            for seq, task, run, raw in persisted
        ])
