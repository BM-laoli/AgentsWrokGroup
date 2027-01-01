"""Exercise actual files and turns, replacing only the model and timing gates."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

import demo
from orbit import engineering
from orbit.engineering import FILE, invoke, revision
from orbit.project import create_file

READ = dict(type="tool", name="read_file")
DONE = dict(type="message", to=demo.USER, text="结束")
TIMEOUT = 8


def edit(old, new):
    return dict(type="tool", name="edit_file", edits=[dict(old=old, new=new)])


class Editor(demo.PythonAgent):
    """Test-only second editor, without changing the production roster."""

    def tools(self, observations):
        return demo.AGENTS["Byte"].tools(observations)


class EngineeringTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch("orbit.agent.pi", new=lambda request, model: model(request)))
        self.pool = self.enterContext(ThreadPoolExecutor(max_workers=3))

    def wait(self, signal):
        self.assertTrue(signal.wait(TIMEOUT), "未到达预期的并发检查点")

    def play(self, path, steps, emit=lambda event: None, agent="Byte"):
        inputs = []

        def model(request):
            inputs.append(deepcopy(request))
            step = steps[len(inputs) - 1]
            return step(request["observations"]) if callable(step) else step

        member = demo.AGENTS["Byte"] if agent == "Byte" else Editor(agent, "开发")
        history = [dict(type="message", agent=demo.USER, text=f"@{agent} 修改文件")]
        demo.turn(member, history, model, emit, len(steps), root=path.parent, filename=path.name)
        return inputs

    def pause_edits(self, *values):
        """Hold selected real edits after version validation and before writing."""
        original = engineering._edit
        gates = {value: (Event(), Event()) for value in values}

        def gated(path, raw, rev, edits):
            value = edits[0]["new"]
            if value in gates:
                entered, release = gates[value]
                entered.set()
                self.wait(release)
            return original(path, raw, rev, edits)

        self.enterContext(patch.object(engineering, "_edit", gated))
        for _, release in gates.values():
            self.addCleanup(release.set)
        return list(gates.values())

    def test_que_014_reversed_settings_reads_and_edits(self):
        a, b = [self.root / project / "settings.json" for project in ("P1", "P2")]
        markers = {a: "A-731", b: "B-864"}
        sources = {}
        events = {a: [], b: []}
        for path, marker in markers.items():
            path.parent.mkdir()
            sources[path] = ('{"id": "' + marker + '", "keep": true}\r\n').encode()
            path.write_bytes(sources[path])

        started, b_received = Event(), Event()
        order = []
        read = Path.read_bytes

        def delayed(path):
            if path == a and not started.is_set():
                started.set()
                self.wait(b_received)
            return read(path)

        def run(path):
            def after_read(observations):
                order.append(path)
                if path == b:
                    b_received.set()
                return edit(markers[path], markers[path] + "-ok")

            return self.play(path, [READ, after_read, DONE], events[path].append)

        with patch.object(Path, "read_bytes", delayed):
            first = self.pool.submit(run, a)
            self.wait(started)
            second = self.pool.submit(run, b)
            results = {b: second.result(TIMEOUT), a: first.result(TIMEOUT)}
        self.assertEqual(order, [b, a])
        all_ids = set()
        for path, other in ((a, b), (b, a)):
            inputs = results[path]
            original = sources[path]
            marker = markers[path].encode()
            expected = original.replace(marker, marker + b"-ok")
            self.assertEqual(path.read_bytes(), expected)
            self.assertNotIn(markers[other], str(inputs))
            self.assertNotIn(revision(sources[other]), str(inputs))
            self.assertIn(path.parent.name, inputs[1]["system"])
            self.assertNotIn(other.parent.name, inputs[1]["system"])
            obs = inputs[1]["observations"]
            self.assertEqual(len(obs), 1)
            self.assertEqual(obs[0]["content"], original.decode())
            self.assertEqual(obs[0]["revision"], revision(original))
            read_info, written = inputs[2]["observations"]
            self.assertEqual(read_info, obs[0])
            self.assertEqual(written["previous"], revision(original))
            self.assertEqual(written["revision"], revision(expected))
            ids = [read_info["call_id"], written["call_id"]]
            for kind in ("decision", "engineering"):
                self.assertEqual([e["call_id"] for e in events[path] if e["type"] == kind], ids)
            all_ids.update(ids)
        self.assertEqual(len(all_ids), 4)

    def test_lck_001_stale_writer_must_reread(self):
        path = self.root / "timer.py"
        path.write_bytes(b"x = 1\ny = 1\n")
        (held, release), = self.pause_edits("x = 2")
        ready, waiting = Event(), Event()

        def stale(obs):
            ready.set()
            self.wait(held)
            return edit("y = 1", "y = 9")  # still matches v2, but based on v1

        def observe(event):
            if event.get("state") == "waiting_write":
                waiting.set()

        def retry(obs):
            self.assertIn("重读", obs[-1]["error"])
            self.assertEqual(path.read_bytes(), b"x = 2\ny = 1\n")
            return READ

        def regenerate(obs):
            self.assertEqual(obs[-1]["content"], "x = 2\ny = 1\n")
            return edit("y = 1", "y = 2")

        r2 = self.pool.submit(self.play, path, [READ, stale, retry, regenerate, DONE], observe, "Nova")
        self.wait(ready)
        r1 = self.pool.submit(self.play, path, [READ, edit("x = 1", "x = 2"), DONE])
        self.wait(waiting)
        self.assertFalse(r2.done())
        release.set()
        first = r1.result(TIMEOUT)[-1]["observations"]
        second = r2.result(TIMEOUT)[-1]["observations"]
        self.assertEqual(first[0]["revision"], second[0]["revision"])
        self.assertEqual(first[1]["revision"], second[-1]["previous"])
        self.assertEqual(path.read_bytes(), b"x = 2\ny = 2\n")

    def test_lck_002_byte_writers_then_reader_in_registration_order(self):
        path = self.root / "pet.py"
        path.write_bytes(b"v = 1\n")
        (held1, release1), (held2, release2) = self.pause_edits("3", "2")
        ready, writer_waiting, reader_waiting = Event(), Event(), Event()

        def second_edit(obs):
            ready.set()
            self.wait(held1)
            return edit("1", "2")

        def observe(event):
            if event.get("state") == "waiting_write":
                writer_waiting.set()
            if event.get("state") == "waiting_read":
                reader_waiting.set()

        r2 = self.pool.submit(self.play, path, [READ, second_edit, DONE], observe)
        self.wait(ready)
        # R1's unmatched patch releases without changing the baseline for R2.
        r1 = self.pool.submit(self.play, path, [READ, edit("missing", "3"), DONE])
        self.wait(writer_waiting)
        r3 = self.pool.submit(self.play, path, [READ, DONE], observe)
        self.wait(reader_waiting)
        self.assertFalse(held2.is_set() or r2.done() or r3.done())
        release1.set()
        self.wait(held2)
        self.assertIn("唯一", r1.result(TIMEOUT)[-1]["observations"][-1]["error"])
        self.assertFalse(r3.done())
        release2.set()
        written = r2.result(TIMEOUT)[-1]["observations"][-1]
        read = r3.result(TIMEOUT)[-1]["observations"][0]
        self.assertEqual(read["content"], "v = 2\n")
        self.assertEqual(read["revision"], written["revision"])

    def test_lck_008_independent_byte_writes_finish_while_server_locked(self):
        paths = [self.root / name for name in ("server.py", "timer.py", "pet.py")]
        for path in paths:
            path.write_bytes(b"v = 0\n")
        (held, release), = self.pause_edits("1")
        r1 = self.pool.submit(self.play, paths[0], [READ, edit("0", "1"), DONE])
        self.wait(held)
        others = [self.pool.submit(self.play, path, [READ, edit("0", str(i)), DONE])
                  for i, path in enumerate(paths[1:], 2)]
        for i, future in enumerate(others, 2):
            future.result(TIMEOUT)
            self.assertEqual(paths[i - 1].read_bytes(), f"v = {i}\n".encode())
        waiting = Event()
        probe = self.pool.submit(invoke, READ, self.root, None, filename="server.py", on_wait=waiting.set)
        self.wait(waiting)
        self.assertFalse(r1.done() or probe.done())
        release.set()
        r1.result(TIMEOUT)
        self.assertEqual(probe.result(TIMEOUT)["content"], "v = 1\n")

    def test_only_host_selects_target_and_invalid_json_is_not_written(self):
        path = self.root / "settings.json"
        path.write_bytes(b'{"n": 1}')
        (self.root / FILE).write_bytes(b"n = 1")
        forged = dict(path=path.name, filename=path.name, root="other")
        default = invoke(dict(READ, **forged), self.root, None)
        self.assertEqual(default["content"], "n = 1")
        invoke(dict(edit("1", "2"), **forged), self.root, default["revision"])
        self.assertEqual((self.root / FILE).read_bytes(), b"n = 2")
        for name in ("../settings.json", str(path), "CON.py", "other.txt"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                invoke(READ, self.root, None, filename=name)
        rev = invoke(READ, self.root, None, filename=path.name)["revision"]
        for value in ("NaN", "Infinity", "True", "1,"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                invoke(edit("1", value), self.root, rev, filename=path.name)
        self.assertEqual(path.read_bytes(), b'{"n": 1}')

    def test_create_and_read_share_lock(self):
        opened, release, waiting = Event(), Event(), Event()
        original = Path.open

        def gated(path, mode="r", *args, **kwargs):
            stream = original(path, mode, *args, **kwargs)
            if mode == "xb":
                opened.set()
                self.wait(release)
            return stream

        with patch.object(Path, "open", gated):
            writer = self.pool.submit(create_file, FILE, "x = 1", self.root)
            try:
                self.wait(opened)
                reader = self.pool.submit(invoke, READ, self.root, None, on_wait=waiting.set)
                self.wait(waiting)
                self.assertFalse(reader.done())
            finally:
                release.set()
            writer.result(TIMEOUT)
            self.assertEqual(reader.result(TIMEOUT)["content"], "x = 1\n")

    def test_suite_runs_on_unlocked_snapshot(self):
        raw = """class Potato:
    def extend(self):
        if self.state == '待机': return
        self.remaining += 300
        if self.deadline is not None: self.deadline += 300
    def contextMenuEvent(self): self.extend()
""".encode()
        path = self.root / FILE
        path.write_bytes(raw)
        started, release = Event(), Event()
        original = engineering.subprocess.run

        def gated(*args, **kwargs):
            self.assertEqual(kwargs["input"], raw)
            started.set()
            self.wait(release)
            return original(*args, **kwargs)

        with patch.object(engineering.subprocess, "run", gated):
            suite = self.pool.submit(invoke, dict(name="run_tests"), self.root, None)
            try:
                self.wait(started)
                writer = self.pool.submit(invoke, edit("remaining += 300", "remaining += 1"),
                                          self.root, revision(raw))
                changed = writer.result(TIMEOUT)
            finally:
                release.set()
            report = suite.result(TIMEOUT)
        self.assertEqual(report["exit_code"], 0, report["output"])
        self.assertEqual(report["revision"], revision(raw))
        self.assertNotEqual(changed["revision"], report["revision"])
