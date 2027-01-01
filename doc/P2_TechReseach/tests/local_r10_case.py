"""R10 fixtures. QueueHarness replaces the model entry before creating a scheduler."""
from contextlib import closing
from dataclasses import replace
import json
import sqlite3

import demo
from orbit.agent import PythonAgent
from orbit.engineering import FILE
from orbit.scheduler import Scheduler
from tests.queue_harness import QueueHarness, reply

V1 = b"seconds = 18\n"
V2 = b"seconds = 60\n"
READ = dict(type="tool", name="read_file")
TEST = dict(type="tool", name="run_tests")


def edit(old="18", new="60"):
    return dict(type="tool", name="edit_file", edits=[dict(old=old, new=new)])


class LocalCase(QueueHarness):
    def setUp(self):
        super().setUp()
        self.root = self.root.resolve()
        self.path = self.root / FILE
        self.path.write_bytes(V1)
        self.now = 0
        self.requests = []
        self.members = {name: PythonAgent(name, name, request_audit=self.requests.append)
                        for name in demo.AGENTS}
        self.model.return_value = reply("收到")

    def member(self, name, **kw):
        self.members[name] = replace(self.members[name], **kw)
        return self.members[name]

    def start(self, *, limits=None, slots=1):
        # Claim runs explicitly so fault injection never depends on a polling interval.
        self.q = self.enterContext(closing(Scheduler(
            self.store, {"Pico": slots}, members=self.members, limits=limits, clock=lambda: self.now)))
        return self.q

    def submit(self, key, agent="Byte", *, text=None, thread=None, budget=6, root=None, **kw):
        self.q.submit(key, thread or key, agent, text or key, root=root or self.root, budget=budget, **kw)

    def step(self, agent, key=None):
        job = self.q.claim(agent)
        self.assertIsNotNone(job, (agent, self.rows("SELECT task_id,agent,state FROM runs")))
        if key is not None:
            self.assertEqual(job["task_id"], key)
        self.q.execute(job)
        return job

    def rows(self, sql, *args):
        with closing(sqlite3.connect(self.store.path)) as db:
            return db.execute(sql, args).fetchall()

    def events(self, key=None, kind=None):
        rows = self.rows("""SELECT task_id,run_id,payload FROM events
                            WHERE (? IS NULL OR task_id=?) ORDER BY seq""", key, key)
        events = [dict(json.loads(payload), task_id=task, run_id=run) for task, run, payload in rows]
        return [e for e in events if kind is None or e["type"] == kind]

    def runs(self, key):
        return self.rows("SELECT agent,state FROM runs WHERE task_id=? ORDER BY trigger_seq", key)

    def remaining(self, key):
        return self.rows("SELECT remaining FROM tasks WHERE id=?", key)[0][0]

    def suite(self, source):
        path = self.root / "suite.py"
        path.write_text("import sys\nsys.stdin.buffer.read()\n" + source, encoding="utf8")
        self.member("Pico", suite=path)

    def failed(self, key, reason):
        self.assertEqual(self.runs(key)[-1][1], "failed", self.events(key, "error"))
        error, = self.events(key, "error")
        self.assertRegex(error["message"], reason)
