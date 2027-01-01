"""Queue cases with real SQLite transactions and controlled model responses."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from queue import Queue
import sqlite3
import tempfile
from threading import Barrier, Event, Lock
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import demo
from orbit.scheduler import Scheduler
from orbit.store import Store


def reply(text, to=demo.USER):
    return dict(type="message", to=to, text=text)


def race(items, action):
    barrier = Barrier(len(items))

    def run(item):
        barrier.wait(10)
        return action(item)

    with ThreadPoolExecutor(len(items)) as pool:
        return list(pool.map(run, items))


class QueueHarness(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root / "queue.sqlite")
        self.store.credentials = lambda: {}
        self.model = self.enterContext(patch("orbit.agent.pi"))
        self.model.return_value = reply("ok")

    def scheduler(self, slots=1):
        self.q = Scheduler(self.store, {"Byte": slots})
        self.addCleanup(self.q.close)
        return self.q

    def submit(self, key, agent="Byte", **options):
        return self.q.submit(key, "group", agent, key, root=self.root, **options)

    def rows(self, sql):
        with closing(sqlite3.connect(self.store.path)) as db:
            return db.execute(sql).fetchall()

    def drained(self):
        deadline = monotonic() + 10
        while self.q.active():
            if monotonic() > deadline:
                self.fail(self.rows("SELECT task_id,state FROM runs"))
            sleep(.01)

    def block(self, keys):
        """One gate per task, measuring actual overlapping calls inside the model."""
        self.started = Queue()
        self.gates = {key: Event() for key in keys}
        self.calls = []
        self.peak = 0
        lock = Lock()
        live = 0

        def decide(req, creds):
            nonlocal live
            key = req["history"][-1]["text"].split(" ", 1)[1]
            with lock:
                live += 1
                self.peak = max(self.peak, live)
                self.calls.append(key)
            try:
                self.started.put(key)
                if not self.gates[key].wait(15):
                    raise TimeoutError(key)
                return reply("done-" + key)
            finally:
                with lock:
                    live -= 1

        self.model.side_effect = decide
        self.addCleanup(self.release)

    def release(self):
        for gate in self.gates.values():
            gate.set()

    def snapshot(self, running, queued):
        rows = self.rows("SELECT task_id,state FROM runs ORDER BY trigger_seq")
        self.assertCountEqual([k for k, s in rows if s == "running"], running)
        self.assertEqual([k for k, s in rows if s == "queued"], queued)

    def completed(self, keys, peak):
        self.release()
        self.drained()
        self.assertEqual(self.peak, peak)
        self.assertCountEqual(self.calls, keys)
        self.assertCountEqual(self.rows("SELECT task_id,state FROM runs"), [(k, "done") for k in keys])
