"""Temporary, credential-free fixtures for the R11 scenarios and crash children."""
from contextlib import closing, contextmanager, ExitStack
from copy import deepcopy
from dataclasses import dataclass
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from orbit.agent import PythonAgent
from orbit.engineering import test_context
from orbit.room import snapshot
from orbit.scheduler import Scheduler
from orbit.store import Store


# Input to the host's real pet_suite.py. Never copy an existing project.
SOURCE = """class Potato:
    def extend(self):
        if self.state == '待机':
            return
        self.remaining += 300
        if self.deadline is not None:
            self.deadline += 300

    def contextMenuEvent(self):
        self.extend()
"""


@contextmanager
def offline():
    if os.environ.get("ORBIT_LIVE") == "1":
        raise AssertionError("本地 R11 不接受实测环境")
    with ExitStack() as stack:
        for target in ("orbit.agent.pi", "orbit.store.saved_profile", "orbit.run_limits.saved_profile"):
            guard = stack.enter_context(patch(target, side_effect=AssertionError(target)))
            stack.callback(guard.assert_not_called)
        yield


class LocalStore(Store):
    def __init__(self, path, *, profile_path=None):
        if profile_path is not None:
            raise AssertionError("本地 R11 不使用配置库")
        super().__init__(path)

    def credentials(self):
        # The submit endpoint checks this field before enqueueing.
        return {"api_key": ""}


class LocalMember(PythonAgent):
    """Supply only actions. Production turn_steps validates and executes each action."""
    def decide(self, system, history, observations, credentials):
        if credentials != {"api_key": ""}:
            raise AssertionError("仅允许本地空凭据")
        request = dict(agent=self.name, system=system, history=history,
                       observations=test_context(observations), tools=self.tools(observations))
        if self.identity:
            request.update(identity=self.identity, peers=self.peers)
        action = self.action(history[-1], request["observations"])
        if self.request_audit:
            self.request_audit(deepcopy(request))
        return action


def reply(text, to="林一"):
    return dict(type="message", to=to, text=text)


def tool(name, **kwargs):
    return dict(type="tool", name=name, **kwargs)


def edit(old, new):
    return tool("edit_file", edits=[dict(old=old, new=new)])


@dataclass
class LocalTrial:
    q: Scheduler
    root: Path
    thread: str = "group"

    def rows(self, sql, *params):
        with closing(sqlite3.connect(self.q.store.path)) as db:
            return db.execute(sql, params).fetchall()

    def events(self, thread=None):
        return snapshot(self.q.store.path, thread or self.thread)[0]

    def wait(self, condition, label, timeout=15):
        end = monotonic() + min(timeout, 30)
        while not condition():
            if monotonic() >= end:
                runs = self.rows("SELECT task_id,agent,state FROM runs ORDER BY trigger_seq")
                raise AssertionError(f"{label} 超时，运行记录 {runs}")
            sleep(.01)

    def drain(self):
        self.wait(lambda: not self.q.active(), "等待调度完成", 30)
        if not all(worker.is_alive() for worker in self.q.workers):
            raise AssertionError("调度线程意外退出")

    def submit(self, key, agent, text):
        self.q.submit(key, self.thread, agent, text, budget=6, root=self.root)

    def state(self, key):
        return self.rows("SELECT state FROM runs WHERE task_id=? ORDER BY trigger_seq DESC LIMIT 1", key)[0][0]

    def remaining(self, key):
        return self.rows("SELECT remaining FROM tasks WHERE id=?", key)[0][0]

    def until_waiting(self, key):
        self.wait(lambda: self.state(key) not in ("queued", "running"), "等待文件锁 " + key)
        if self.state(key) != "waiting_lock":
            raise AssertionError((key, self.state(key), self.events()))


class LocalCase(unittest.TestCase):
    source = SOURCE
    trial = LocalTrial

    def setUp(self):
        self.enterContext(offline())
        self.folder = Path(self.enterContext(TemporaryDirectory(prefix="orbit-r11-"))).resolve()
        self.root = self.folder / "project"
        self.root.mkdir()
        self.store = LocalStore(self.folder / "jobs.db")

    def start(self, members, capacities=None, *, manual=False, **kwargs):
        self.q = self.enterContext(closing(Scheduler(self.store, capacities, members=members, **kwargs)))
        self.t = self.trial(self.q, self.root)
        if not manual:
            self.q.start()
        return self.q

    def bind(self, thread="group"):
        self.q.collaboration.configure(thread, self.root, {k: k for k in self.q.members})

    def errors(self, thread="group"):
        return [e["message"] for e in self.t.events(thread) if e["type"] == "error"]
