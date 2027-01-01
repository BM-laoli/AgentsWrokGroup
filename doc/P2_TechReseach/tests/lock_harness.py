"""Drive real workers, SQLite and temporary files. Only the model is scripted."""
from threading import Event
from time import monotonic, sleep

from orbit.engineering import FILE
from orbit.room import snapshot
from orbit.scheduler import Scheduler
from tests.queue_harness import QueueHarness


READ = dict(type="tool", name="read_file")


def change(old, new):
    return dict(type="tool", name="edit_file", edits=[dict(old=old, new=new)])


def create(name):
    return dict(type="tool", name="write_file", path=name, content="enabled = True")


class LockHarness(QueueHarness):
    def setUp(self):
        super().setUp()
        self.source = self.root / FILE
        self.source.write_bytes(b"pause = 0\nreset = 0\n")

    def start(self, decide, slots=1, **kwargs):
        self.q = Scheduler(self.store, {"Byte": slots}, **kwargs)
        self.addCleanup(self.q.close)
        self.calls = []

        def model(request, credentials):
            label = request["history"][-1]["text"].split()[-1]
            self.calls.append(label)
            return decide(label, request["observations"])

        self.model.side_effect = model
        self.q.start()
        return self.q

    def gate(self):
        event = Event()
        self.addCleanup(event.set)
        return event

    def wait(self, event):
        self.assertTrue(event.wait(10), "synchronization point not reached")

    def states(self, **expected):
        deadline = monotonic() + 10
        while True:
            actual = dict(self.rows("SELECT task_id,state FROM runs ORDER BY trigger_seq"))
            if all(actual.get(k) == v for k, v in expected.items()):
                return actual
            if monotonic() > deadline:
                self.fail(f"expected {expected}, got {actual}; model calls {self.calls}")
            sleep(.01)

    def events_for(self, key):
        events, _ = snapshot(self.store.path, "group")
        return [e for e in events if e["task_id"] == key]
