from contextlib import closing
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
from time import monotonic, sleep

from orbit.engineering import FILE, revision
from orbit.project import locked_file
from orbit.room import snapshot
from orbit.scheduler import Scheduler
from tests.lock_harness import LockHarness, READ, change, create
from tests.queue_harness import reply
from tests.r06_locks import LockTests


class LockIntegrationTests(LockHarness):
    def crash_writer(self, phase):
        """Kill an actual scheduler process with R2 already waiting behind R1."""
        script = """
import os, sys, sqlite3, time
from contextlib import closing
from pathlib import Path
from threading import Barrier, Event
from orbit import agent, engineering
from orbit.scheduler import Scheduler
from orbit.store import Store

db, phase = sys.argv[1:]
store = Store(db)
store.credentials = lambda: {}
q = Scheduler(store, {'Byte': 2})
read, held = Barrier(2, timeout=8), Event()

def decide(request, creds):
    if not request['observations']:
        return dict(type='tool', name='read_file')
    key = request['history'][-1]['text'].split()[-1]
    read.wait()
    if key == 'R2':
        assert held.wait(8)
    field = 'pause' if key == 'R1' else 'reset'
    return dict(type='tool', name='edit_file', edits=[dict(old=field+' = 0', new=field+' = 1')])

edit = engineering._edit
replace = os.replace
def inside_lock(*args, **kwargs):
    held.set()
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        with closing(sqlite3.connect(db)) as conn:
            if conn.execute("SELECT state FROM runs WHERE task_id='R2'").fetchone()[0] == 'waiting_lock':
                if phase == 'before':
                    os._exit(42)
                return edit(*args, **kwargs)
        time.sleep(.01)
    os._exit(43)

def after_replace(src, dst):
    replace(src, dst)
    os._exit(42)

agent.pi = decide
engineering._edit = inside_lock
os.replace = after_replace
for key in ('R1', 'R2'):
    q.submit(key, 'group', 'Byte', key, root=Path(db).parent)
q.start()
q.stopping.wait(15)
"""
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", script,
                               str(self.store.path), phase],
                              cwd=Path(__file__).resolve().parents[1], timeout=30)
        self.assertEqual(proc.returncode, 42)
        self.assertEqual(self.rows("SELECT task_id,state FROM runs ORDER BY task_id"),
                         [("R1", "running"), ("R2", "waiting_lock")])
        return self.rows("SELECT task_id,id FROM runs ORDER BY task_id")

    def recover_edits(self, expected):
        initial_reads = []

        def decide(req, creds):
            key = req["history"][-1]["text"].split()[-1]
            obs = req["observations"]
            if not obs:
                initial_reads.append(key)
                return READ
            if len(obs) == 1:
                if key == "R2":
                    self.assertIn("pause = 1", obs[0]["content"])
                field = "pause" if key == "R1" else "reset"
                return change(field + " = 0", field + " = 1")
            return reply("done")

        self.model.side_effect = decide
        self.q = self.enterContext(closing(Scheduler(self.store)))
        self.q.start()
        self.drained()
        self.assertEqual(initial_reads, expected)
        self.assertEqual(self.source.read_bytes(), b"pause = 1\nreset = 1\n")

    def test_lck_027_crash_before_write_reacquires_without_orphan(self):
        original = self.crash_writer("before")
        self.assertEqual(self.source.read_bytes(), b"pause = 0\nreset = 0\n")
        self.recover_edits(["R1", "R2"])
        self.assertEqual(self.rows("SELECT task_id,id FROM runs ORDER BY task_id"), original)
        self.assertEqual(self.rows("SELECT state FROM runs ORDER BY task_id"), [("done",), ("done",)])

    def test_lck_028_crash_after_replace_reconciles_hash_without_replaying(self):
        self.crash_writer("after")
        raw = b"pause = 1\nreset = 0\n"
        self.assertEqual(self.source.read_bytes(), raw)
        self.recover_edits(["R2"])
        receipts = [e for e in self.events_for("R1") if e["type"] == "write_recovered"]
        self.assertEqual(len(receipts), 1)
        self.assertTrue(receipts[0]["confirmed"])
        self.assertEqual(receipts[0]["revision"], revision(raw))
        self.assertEqual(self.rows("SELECT state FROM runs ORDER BY task_id"), [("review",), ("done",)])

    def test_lck_032_two_parked_writers_keep_fifo_and_reacquire_a_slot(self):
        read = {key: Event() for key in ("R1", "R2")}
        resumed = []
        first_finished, tray_written = Event(), Event()

        def decide(key, obs):
            if key == "R3":
                if not obs:
                    return create("tray.py")
                tray_written.set()
                self.wait(finish_tray)
            elif not obs or "error" in obs[-1]:
                return READ
            elif obs[-1]["name"] == "read_file":
                read[key].set()
                self.wait(submit_write[key])
                field = "pause" if key == "R1" else "reset"
                return change(field + " = 0", field + " = 1")
            else:
                resumed.append(key)
                if key == "R1":
                    first_finished.set()
                    self.wait(finish_first)
            return reply(key)

        self.start(decide, slots=2, global_limit=2)
        submit_write = {key: self.gate() for key in read}
        finish_tray, finish_first = self.gate(), self.gate()
        for key in read:
            self.submit(key)
            self.wait(read[key])
        with locked_file(self.root, FILE):
            for key in read:
                submit_write[key].set()
                self.states(**{key: "waiting_lock"})
            self.submit("R3")
            self.wait(tray_written)
            self.states(R1="waiting_lock", R2="waiting_lock", R3="running")
            self.assertTrue((self.root / "tray.py").is_file())
        self.wait(first_finished)
        self.states(R1="running", R2="queued", R3="running")
        self.assertEqual(resumed, ["R1"])
        self.assertEqual(self.calls.count("R2"), 2)
        self.assertEqual(self.source.read_bytes(), b"pause = 1\nreset = 0\n")
        finish_first.set()
        self.states(R1="done", R2="done", R3="running")
        finish_tray.set()
        self.drained()
        self.assertEqual(resumed, ["R1", "R2"])
        self.assertEqual(self.source.read_bytes(), b"pause = 1\nreset = 1\n")
        self.assertEqual(sum("重读" in e.get("error", "") for e in self.events_for("R2")), 1)

    def test_lck_034_pico_wait_does_not_charge_or_duplicate_read(self):
        self.source.write_text("""class Potato:
    def extend(self):
        if self.state == '待机': return
        self.remaining += 300
        if self.deadline is not None: self.deadline += 300
    def contextMenuEvent(self): self.extend()
""", encoding="utf8")

        def decide(key, obs):
            if not obs:
                return dict(type="tool", name="run_tests")
            self.assertEqual(obs[0]["exit_code"], 0)
            return reply("ok")

        q = self.start(decide)
        with locked_file(self.root, FILE):
            self.submit("verify", "Pico", budget=5)
            self.states(verify="waiting_lock")
            duration = float(os.environ.get("ORBIT_TEST_LOCK_SECONDS", "30"))
            end = monotonic() + duration
            while True:
                for _ in range(3):
                    events, active = snapshot(self.store.path, "group")
                    self.assertEqual([t["state"] for t in active], ["waiting_lock"])
                    self.assertEqual(self.rows("SELECT remaining FROM tasks"), [(4,)])
                    self.assertEqual(sum(e.get("state") == "waiting_read" for e in events), 1)
                    self.assertEqual(self.calls, ["verify"])
                    self.assertEqual(q.active("group"), "verify")
                if monotonic() >= end:
                    break
                sleep(min(1, max(0, end - monotonic())))
        self.states(verify="done")
        self.assertEqual(self.calls, ["verify", "verify"])
        rows = self.events_for("verify")
        self.assertEqual(len({e["run_id"] for e in rows}), 1)
        self.assertEqual(len({e["call_id"] for e in rows if "call_id" in e}), 1)
        self.assertEqual(sum(e.get("exit_code") == 0 for e in rows), 1)
        self.assertEqual(self.rows("SELECT remaining FROM tasks"), [(3,)])
