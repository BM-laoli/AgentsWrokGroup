import os
from contextlib import closing, contextmanager
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from orbit import acceptance, tasks
from orbit.agent import PythonAgent, ReviewRequired
from orbit.engineering import FILE, revision
from orbit.recovery import StorageError
from orbit.room import snapshot
from orbit.run_limits import TransientError
from orbit.scheduler import Conflict, Scheduler
from orbit.store import Store
from tests.queue_harness import race, reply


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.sqlite"
        self.store = Store(self.path)
        self.store.credentials = lambda: {}

    def scheduler(self):
        q = Scheduler(self.store)
        self.addCleanup(q.close)
        return q

    def test_request_replay_and_shared_thread(self):
        q = self.scheduler()
        root = self.path.parent
        thread = q.submit("x", "", "Pico", "test", root=root)
        self.assertEqual(thread, q.submit("x", "", "Pico", "test", root=root))
        with self.assertRaises(Conflict):
            q.submit("x", "", "Byte", "different", root=root)
        self.assertEqual(q.submit("y", thread, "Byte", "other", root=root), thread)
        with self.assertRaises(Conflict):
            Scheduler(self.store)
        self.assertEqual(len(self.store.events(thread)), 2)
        q.stop("x")
        self.assertFalse(q.claim("Pico"))
        self.assertEqual(q.active(thread), "y")
        q.stop("y")
        self.assertIsNone(q.active())

    def test_missing_database_is_never_recreated_by_runtime_access(self):
        q = self.scheduler()
        thread = q.submit("K", "", "Byte", "original")
        backup = self.path.with_suffix(".saved")
        original = self.path.read_bytes()
        self.path.rename(backup)
        for operation in (q.active, lambda: q.claim("Byte"), lambda: snapshot(self.path, thread),
                          lambda: next(q.stream("K")), lambda: q.submit("other", thread, "Byte", "retry")):
            with self.assertRaises(StorageError):
                operation()
            self.assertFalse(self.path.exists())
        self.assertEqual(backup.read_bytes(), original)
        backup.rename(self.path)
        self.assertEqual(q.active(), "K")
        self.assertEqual(q.claim("Byte")["generation"], 1)

    def test_replay_matches_original_budget_not_spent_balance(self):
        args = ("once", "", "Byte", "one")
        with closing(Scheduler(self.store)) as q:
            thread = q.submit(*args, budget=3)
            with patch("orbit.agent.pi", return_value=reply("ok")):
                q.execute(q.claim("Byte"))
        q = self.scheduler()
        self.assertEqual(q.submit(*args, budget=3), thread)
        for budget in (2, 4):
            with self.assertRaises(Conflict):
                q.submit(*args, budget=budget)
        self.assertIsNone(q.active())
        with q.tx() as db:
            self.assertEqual(db.execute("SELECT remaining FROM tasks").fetchone()[0], 2)

    def test_lost_claim_ack_is_reconciled_without_double_claiming(self):
        q = self.scheduler()
        q.submit("one", "", "Byte", "one")
        q.submit("two", "", "Byte", "two")
        transaction = q.tx

        @contextmanager
        def uncertain():
            with transaction() as db:
                yield db
                if not committed:
                    raise StorageError("rollback", retryable=True)
            raise StorageError("lost commit acknowledgement", retryable=True)

        for committed, key in ((True, "one"), (False, "two")):
            with patch.object(q, "tx", uncertain), self.assertRaises(StorageError):
                q.claim("Byte")
            claims = [job for job in race(["Byte"] * 3, q.claim) if job]
            self.assertEqual([(job["task_id"], job["generation"]) for job in claims], [(key, 1)])
            with patch("orbit.agent.pi", return_value=reply("ok")) as decide:
                q.execute(claims[0])
                decide.assert_called_once()
        self.assertIsNone(q.active())

    def test_delegation_replay_after_lost_ack_reserves_budget_once(self):
        q = self.scheduler()
        q.submit("root", "G", "Atlas", "ask", root=self.path.parent, budget=5, wait_for_reply="Byte")
        parent = q.claim("Atlas")
        with patch("orbit.agent.pi", return_value=reply("question", "Byte")):
            q.execute(parent)
        transaction = q.tx

        @contextmanager
        def lost_ack():
            with transaction() as db:
                yield db
            raise StorageError("lost commit acknowledgement", retryable=True)

        def retry():
            return q.delegate(parent["id"], "child", budget=3)

        with patch.object(q, "tx", lost_ack), self.assertRaises(StorageError):
            retry()
        ids = race(range(3), lambda _: retry())
        child = q.claim("Byte")
        self.assertEqual(ids, [child["id"]] * 3)
        self.assertIsNone(q.claim("Byte"))
        with patch("orbit.agent.pi", return_value=reply("answer", "Atlas")):
            q.execute(child)
        q.close()
        q = self.scheduler()
        self.assertEqual(retry(), child["id"])
        for args in (dict(child="other"), dict(child="child", filename="other.py"),
                     dict(child="child", budget=2)):
            with self.assertRaises(Conflict):
                q.delegate(parent["id"], **(dict(budget=3) | args))
        with q.tx() as db:
            self.assertEqual(dict(db.execute("SELECT id, remaining FROM tasks")), {"root": 1, "child": 2})
            self.assertEqual(db.execute("SELECT COUNT(*) FROM delegated").fetchone()[0], 1)
        with patch("orbit.agent.pi", return_value=reply("finished")):
            q.execute(q.claim("Atlas"))
        self.assertIsNone(q.active())

    def test_legacy_request_migration_preserves_spent_balance(self):
        with closing(Scheduler(self.store)) as old:
            thread = old.submit("history", "", "Byte", "original", budget=5)
            with patch("orbit.agent.pi", return_value=reply("ok")):
                old.execute(old.claim("Byte"))
            with old.tx() as db:
                db.execute("ALTER TABLE run_policy DROP COLUMN initial_budget")
        q = self.scheduler()
        self.assertEqual(q.submit("history", "", "Byte", "original", budget=5), thread)
        with self.assertRaises(Conflict):
            q.submit("history", "", "Byte", "different", budget=5)
        with q.tx() as db:
            row = db.execute("""SELECT t.remaining,p.initial_budget FROM tasks t
                JOIN runs r ON r.task_id=t.id JOIN run_policy p ON p.run_id=r.id""").fetchone()
            self.assertEqual(tuple(row), (4, None))
        self.assertIsNone(q.active())

    def test_review_does_not_retry_a_branch_or_release_its_join(self):
        q = self.scheduler()
        for key in ("crash", "runtime"):
            q.collaboration.plan(key, "G", "write", [
                dict(node_id="create", agent_id="Byte", prompt="write", retries=2),
                dict(node_id="verify", agent_id="Pico", prompt="check", depends_on=["create"])
            ], root=self.path.parent)
            job = q.claim("Byte")
            if key == "crash":
                with q.tx() as db:
                    tasks.append(db, "G", job["task_id"], job["id"],
                                 dict(type="decision", agent="Byte", action="write_file"))
                    db.execute("UPDATE runs SET wrote=1 WHERE id=?", (job["id"],))
                q.close()
                q = self.scheduler()
            else:
                with patch("orbit.agent.pi", side_effect=ReviewRequired("unknown tool result")):
                    q.execute(job)
            info = q.collaboration.describe(key)
            self.assertEqual(len(info["jobs"]), 1)
            self.assertEqual(info["graph"]["state"], "blocked")
            with q.tx() as db:
                self.assertEqual(db.execute("SELECT state FROM runs WHERE id=?", (job["id"],)).fetchone()[0],
                                 "review")
            self.assertIsNone(q.claim("Byte"))
            self.assertIsNone(q.claim("Pico"))

    def test_branch_does_not_replay_a_write_after_later_failure(self):
        self._assert_no_write_replay(TransientError(503))

    def test_branch_does_not_replay_a_write_after_contract_rejection(self):
        self._assert_no_write_replay(reply('{"valid":false}'))

    def _assert_no_write_replay(self, outcome):
        root = self.path.parent
        path = root / FILE
        path.write_bytes(b"v = 0\n")
        q = self.scheduler()
        q.collaboration.plan("change", "G", "change", [
            dict(node_id="edit", agent_id="Byte", prompt="edit", retries=1, requires={"valid": True}),
            dict(node_id="verify", agent_id="Pico", prompt="check", depends_on=["edit"]),
        ], root=root)
        with patch("orbit.agent.pi", side_effect=[
            dict(type="tool", name="read_file"),
            dict(type="tool", name="edit_file", edits=[dict(old="0", new="1")]),
            outcome,
        ]):
            q.execute(q.claim("Byte"))
        self.assertEqual(path.read_bytes(), b"v = 1\n")
        info = q.collaboration.describe("change")
        self.assertEqual(len(info["jobs"]), 1)
        self.assertEqual(info["graph"]["state"], "blocked")
        self.assertIsNone(q.claim("Byte"))
        self.assertIsNone(q.claim("Pico"))

    def test_reclaimed_verifier_needs_a_current_test_receipt(self):
        root = self.path.parent
        data = b"v = 3\n"
        (root / FILE).write_bytes(data)
        suite = root / "verify.py"
        suite.write_text("import sys\nassert sys.stdin.buffer.read() == b'v = 3\\n'\n", encoding="utf8")
        now = 0
        agents = {"Pico": PythonAgent("Pico", "验收", suite=suite), "Byte": PythonAgent("Byte", "发布")}
        q = self.enterContext(closing(Scheduler(self.store, members=agents, clock=lambda: now)))
        q.collaboration.plan("test", "G", "验收", [
            dict(node_id="qa", agent_id="Pico", prompt="test", test_revision=revision(data)),
            dict(node_id="ship", agent_id="Byte", prompt="ship", depends_on=["qa"]),
        ], root=root)
        with patch("orbit.agent.pi", side_effect=[
            dict(type="tool", name="run_tests"), TransientError(503), reply("passed")
        ]) as decide:
            first = q.claim("Pico")
            q.execute(first)
            self.assertIsNone(q.claim("Pico"))
            now = 1
            second = q.claim("Pico")
            self.assertEqual((second["id"], second["generation"]), (first["id"], 2))
            q.execute(second)
            self.assertEqual(decide.call_count, 3)
        report, = [e for e in self.store.events("G") if e.get("source") == "run_tests"]
        self.assertEqual((report["generation"], report["exit_code"]), (1, 0))
        self.assertIsNone(q.claim("Byte"))
        self.assertEqual(q.collaboration.describe("test")["graph"]["state"], "blocked")
        self.assertFalse(acceptance.release(q, first["task_id"]))
        q.collaboration.plan("fresh", "G", "复验", [
            dict(node_id="qa", agent_id="Pico", prompt="test", test_revision=revision(data))
        ], root=root)
        with patch("orbit.agent.pi", side_effect=[dict(type="tool", name="run_tests"), reply("ok")]):
            current = q.claim("Pico")
            q.execute(current)
        self.assertEqual(q.collaboration.describe("fresh")["graph"]["state"], "done")
        self.assertTrue(acceptance.release(q, current["task_id"]))
        self.assertFalse(acceptance.release(q, current["task_id"]))

    def test_process_exit_after_handoff_and_claim(self):
        self.crash("""
def decide(req, creds):
    if req['agent']=='Pico':
        os._exit(42)
    return dict(type='message', to='Pico', text='test')
""")
        q = self.scheduler()
        self.assertIsNone(q.claim("Byte"))
        job = q.claim("Pico")
        self.assertEqual(job["remaining"], 16)
        with patch("orbit.agent.pi", return_value=dict(type="message", to="林一", text="ok")):
            q.execute(job)
        messages = [e["text"] for e in q.stream("x") if e["type"] == "message"]
        self.assertEqual(messages, ["@Byte start", "@Pico test", "@林一 ok"])
        self.assertIsNone(q.active())

    def crash(self, callback):
        script = """
import os, sys
from pathlib import Path
import demo, orbit.agent
from orbit.scheduler import Scheduler
from orbit.store import Store
store=Store(sys.argv[1])
store.credentials=lambda: {}
q=Scheduler(store)
q.submit("x", "", "Byte", "start", root=Path(sys.argv[1]).parent)
""" + callback + """
orbit.agent.pi=decide
q.execute(q.claim('Byte'))
q.execute(q.claim('Pico'))
"""
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", script, str(self.path)],
                              cwd=Path(__file__).resolve().parents[1], timeout=20)
        self.assertEqual(proc.returncode, 42)

    def test_crash_during_write_requires_review(self):
        self.crash("""
def decide(req, creds):
    return dict(type='tool', name='write_file')
demo.write_project=lambda *args, **kwargs: os._exit(42)
""")
        q = self.scheduler()
        self.assertIsNone(q.active())
        self.assertIsNone(q.claim("Byte"))
        self.assertIn("核对工程版本", list(q.stream("x"))[-2]["message"])

    def test_detach_parallel_queue_and_stop(self):
        entered, release, peer = Event(), Event(), Event()
        calls = []

        def decide(req, creds):
            calls.append(req["agent"])
            if req["agent"] == "Byte":
                entered.set()
                release.wait(5)
            else:
                peer.set()
            return dict(type="message", to="林一", text="ok")

        q = self.scheduler()
        with patch("orbit.agent.pi", side_effect=decide):
            q.start()
            thread = q.submit("a", "", "Byte", "one", root=self.path.parent)
            reader = q.stream("a")
            self.assertEqual(next(reader)["type"], "message")
            reader.close()
            self.assertTrue(entered.wait(2))
            q.submit("b", "", "Byte", "two", root=self.path.parent)
            q.submit("c", "", "Pico", "three", root=self.path.parent)
            self.assertTrue(peer.wait(2))
            self.assertEqual(calls, ["Byte", "Pico"])
            q.stop("a")
            release.set()
            for key in ("a", "b", "c"):
                self.assertEqual(list(q.stream(key))[-1]["type"], "done")
        self.assertIn("已停止", self.store.events(thread)[-1]["message"])
        self.assertEqual(calls, ["Byte", "Pico", "Byte"])
