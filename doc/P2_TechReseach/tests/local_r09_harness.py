"""R09 local fixtures. Only the disposable child may exit at a crash boundary."""
from contextlib import closing, contextmanager
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import demo
import webapp
from orbit import engineering
from orbit.agent import PythonAgent
from orbit.scheduler import Conflict, Scheduler
from orbit.store import Store
from tests.queue_harness import reply

PROJECT = Path(__file__).resolve().parents[1]
CRASH = 73
SENTINEL = "only-a-local-volatile-marker"
VERSION = b"extension = 300\n"


class LocalStore(Store):
    def credentials(self):
        # No profile, key storage, or model connection in this harness.
        return {"api_key": ""}


def members(folder, decide):
    class LocalMember(PythonAgent):
        def decide(self, system, history, observations, credentials):
            return decide(self.name, history[-1]["text"], observations)

    return {name: LocalMember(name, name, suite=folder / "check.py") for name in demo.AGENTS}


def verify(observations, text, to=demo.USER):
    if not observations:
        return dict(type="tool", name="run_tests")
    return reply(text, to)


def edit(observations, old, new):
    if not observations:
        return dict(type="tool", name="read_file")
    if len(observations) == 1:
        return dict(type="tool", name="edit_file", edits=[dict(old=old, new=new)])
    return reply("验收 V4", "Pico")


def rows(path, sql, *params):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(sql, params).fetchall()


def wait_for(condition, timeout=12):
    end = monotonic() + timeout
    while not condition():
        if monotonic() >= end:
            raise TimeoutError(f"等待超时 {condition}")
        sleep(.01)


def command(folder, point):
    return [sys.executable, "-B", "-X", "utf8", "-X", "no_debug_ranges",
            "-m", "tests.local_r09_harness", str(folder), point]


class LocalCase(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.folder / "Pet"
        self.root.mkdir()
        self.file = self.root / engineering.FILE
        self.path = self.folder / "jobs.db"
        # Run a real, tiny, host-selected snapshot suite only on temporary bytes.
        (self.folder / "check.py").write_text(
            "import sys\nassert b'extension = 300\\n' in sys.stdin.buffer.read().splitlines(True)\n",
            encoding="utf8")
        self.calls = []
        self.answer = lambda name, text, obs: reply("完成")

        def decide(name, text, obs):
            self.calls.append((name, text))
            return self.answer(name, text, obs)

        self.members = members(self.folder, decide)
        self.enterContext(patch.object(webapp, "Store", LocalStore))
        self.enterContext(patch.object(webapp.Handler, "log_message", lambda *args: None))
        self.enterContext(patch("orbit.agent.pi", side_effect=AssertionError("禁止模型桥接")))

    def scheduler(self, cls=Scheduler, **kwargs):
        return cls(LocalStore(self.path), members=self.members, **kwargs)

    def submit(self, key, name="Byte", text="倒计时", budget=5):
        with closing(self.scheduler()) as q:
            return q.submit(key, None, name, text, root=self.root, budget=budget)

    def drain(self, q):
        q.start()
        wait_for(lambda: not q.active())
        self.assertTrue(all(t.is_alive() for t in q.workers))

    def restart(self, count=1):
        for _ in range(count):
            with closing(self.scheduler(global_limit=1)) as q:
                self.drain(q)

    def rows(self, sql, *params):
        return rows(self.path, sql, *params)

    def runs(self):
        return self.rows("""SELECT task_id, agent, state, generation FROM runs
                            JOIN run_policy ON run_id=runs.id ORDER BY trigger_seq""")

    def events(self, kind):
        return [json.loads(raw) for raw, in self.rows(
            "SELECT payload FROM events WHERE json_extract(payload,'$.type')=? ORDER BY seq", kind)]

    def agents(self):
        return [e["agent"] for e in self.events("message")]

    def trace(self):
        return [json.loads(line) for line in (self.folder / "trace").read_text(encoding="utf8").splitlines()]

    def crash(self, point):
        proc = subprocess.run(command(self.folder, point), cwd=PROJECT, timeout=30)
        self.assertEqual(proc.returncode, CRASH, point)
        self.assertEqual(self.trace()[-1][0], point)

    @contextmanager
    def process(self, point):
        with subprocess.Popen(command(self.folder, point), cwd=PROJECT) as child:
            try:
                port = self.folder / point
                wait_for(lambda: port.exists() or child.poll() is not None, 25)
                self.assertIsNone(child.poll(), point)
                yield child, int(port.read_text(encoding="ascii"))
            finally:
                if child.poll() is None:
                    child.kill()

    def serve(self):
        app = self.enterContext(webapp.make_server(
            0, self.path, root=self.root, members=self.members))
        server = Thread(target=app.serve_forever, args=(.02,), daemon=True)
        server.start()
        self.addCleanup(server.join)
        self.addCleanup(app.shutdown)
        self.app = app
        return app.scheduler

    @contextmanager
    def http(self, path, body=None, status=200, port=None):
        port = port or self.app.server_port
        with closing(HTTPConnection(webapp.HOST, port, timeout=15)) as conn:
            if body is None:
                conn.request("GET", "/api/" + path)
            else:
                conn.request("POST", "/api/" + path, json.dumps(body), {"Content-Type": "application/json"})
            with conn.getresponse() as response:
                self.assertEqual(response.status, status)
                yield response

    def post(self, body, status=200):
        with self.http("submit", body, status) as response:
            return json.load(response)


def child(folder, point):
    path, root = folder / "jobs.db", folder / "Pet"

    def trace(*items):
        with (folder / "trace").open("a", encoding="utf8") as f:
            print(json.dumps(items), file=f)

    def crash(*items):
        trace(point, *items)
        os._exit(CRASH)

    def decide(name, text, obs):
        trace("call", name, text)
        if point in ("inflight", "stop"):
            remaining, = rows(path, "SELECT remaining FROM tasks")[0]
            if point == "stop":
                q.stop(job["task_id"])
            crash(remaining)
        if point == "transfer":
            return reply("开发桌宠倒计时", "Byte")
        if point == "create":
            return dict(type="tool", name="write_file", path="timer.py", content="seconds = 300\n")
        if point in ("replace", "receipt", "wakeup"):
            old, new = {"replace": ("25", "30"), "receipt": ("V2", "V3"), "wakeup": ("V3", "V4")}[point]
            return edit(obs, old, new)
        if point == "old":
            return verify(obs, "V6 返工", "Byte")
        if point == "final":
            return verify(obs, "版本 V5 验收通过")
        return reply("完成")

    registry = members(folder, decide)

    def ready(server):
        tmp = folder / (point + ".tmp")
        tmp.write_text(str(server.server_port), encoding="ascii")
        tmp.replace(folder / point)

    if point.startswith("server"):
        with webapp.LocalServer((webapp.HOST, 0), webapp.Handler) as server:
            server.store = LocalStore(path)
            ready(server)
            wait_for((folder / "go").exists, 25)
            try:
                server.scheduler = Scheduler(server.store, members=registry)
            except Conflict as exc:
                (folder / "busy").write_text(str(exc), encoding="utf8")
                return
            server.scheduler.start()
            Thread(target=server.serve_forever, daemon=True).start()
            wait_for(lambda: not server.scheduler.active() and (folder / "busy").exists())
            crash()
    if point in ("commit", "final"):
        webapp.Store = LocalStore
        webapp.Handler.log_message = lambda *args: None
        with webapp.make_server(0, path, root=root, members=registry) as server:
            if point == "commit":
                server.scheduler.set_online("Byte", False)
                server.scheduler.notify = crash
            else:
                emit = webapp.Handler.emit

                def interrupt(handler, event):
                    if event["type"] == "done":
                        crash()
                    emit(handler, event)

                webapp.Handler.emit = interrupt
            ready(server)
            server.serve_forever()
    if point == "volatile":
        store = Store(path)
        with patch("orbit.store.win32crypt", None):
            store.save_config("http://127.0.0.1", "local", SENTINEL)
        assert store.config()["has_key"] and not store.config()["key_saved"]
        Scheduler(store, members=registry).submit("K29", None, "Byte", "介绍计时", root=root)
        crash()

    class Interrupted(Scheduler):
        # A TEMP trigger dies with this connection. The child exits inside
        # SQLite, without Python cleanup or a simulated rollback.
        def interrupt(self, db):
            db.create_function("interrupt_test", 1, crash)
            if point in ("scan", "claim"):
                db.execute("""CREATE TEMP TRIGGER interrupted AFTER UPDATE OF state ON runs
                              BEGIN SELECT interrupt_test(NEW.task_id); END""")
            else:
                db.execute("""CREATE TEMP TRIGGER interrupted AFTER INSERT ON events
                              WHEN json_extract(NEW.payload,'$.type')='message'
                              BEGIN SELECT interrupt_test(NEW.seq); END""")

        def recover(self, db):
            if point == "scan":
                self.interrupt(db)
            super().recover(db)

        @contextmanager
        def tx(self):
            with super().tx() as db:
                if point in ("submit", "transfer", "claim") and getattr(self, "armed", False):
                    self.interrupt(db)
                yield db
                if point in ("create", "receipt"):
                    raw = db.execute("SELECT payload FROM events ORDER BY seq DESC LIMIT 1").fetchone()
                    event = json.loads(raw[0]) if raw else {}
            if point == "create" and event.get("action") == "write_file":
                crash()
            if point == "receipt" and event.get("name") == "edit_file" and "revision" in event:
                crash(event["revision"])

    q = Interrupted(LocalStore(path), members=registry)
    q.armed = True
    if point == "submit":
        q.submit("K1", None, "Byte", "加入桌宠倒计时", root=root)
    else:
        name, = rows(path, "SELECT agent FROM runs WHERE state='queued' ORDER BY trigger_seq LIMIT 1")[0]
        job = q.claim(name)
        if point == "pico":
            crash(job["agent"])
        if point == "old":
            q._deliver = lambda db, run, to, body, *, repair_facts=None: crash(to, body)
        if point == "wakeup":
            q.notify = crash
        if point in ("replace", "receipt", "wakeup"):
            replace = os.replace

            def observe_replace(src, dst):
                replace(src, dst)
                if Path(dst) == root / engineering.FILE:
                    trace("replace-file")
                    if point == "replace":
                        crash()

            os.replace = observe_replace
        q.execute(job)
    raise AssertionError(f"未抵达 {point}")


if __name__ == "__main__":
    with patch("orbit.agent.pi", side_effect=AssertionError("禁止模型桥接")):
        child(Path(sys.argv[1]), sys.argv[2])
