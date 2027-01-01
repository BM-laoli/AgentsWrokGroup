"""R09 loopback protocol tests against real schedulers and temporary SQLite files."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, ExitStack
from http.client import RemoteDisconnected
import json
import sqlite3
import subprocess
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

import demo
import webapp
from orbit import engineering
from tests.local_r09_harness import CRASH, VERSION, LocalCase, edit, verify, wait_for
from tests.queue_harness import race, reply


def payload(number, at, text):
    return dict(request_id=f"{number:02d}" * 16, at=at, text=text)


def watch(thread, after=0):
    return f"watch/{thread}?after={after}"


class WebRecoveryTests(LocalCase):
    def finish_stream(self, stream):
        frames = [json.loads(line) for line in stream]
        self.assertEqual(frames[-2:], [dict(type="tasks", active=[]), dict(type="done")])
        self.assertEqual(sum(e["type"] == "done" for e in frames), 1)
        return [e for e in frames if "seq" in e]

    def read(self, thread, after=0):
        with self.http(watch(thread, after)) as stream:
            self.assertEqual(json.loads(stream.readline()), dict(type="thread", id=thread))
            return self.finish_stream(stream)

    def test_rec_002_retry_after_commit_without_first_frame(self):
        body = payload(2, "Byte", "说明计时算法")
        with self.process("commit") as (proc, port):
            with self.assertRaises((RemoteDisconnected, ConnectionResetError)):
                with self.http("submit", body, port=port):
                    self.fail("提交已返回响应头")
            self.assertEqual(proc.wait(timeout=10), CRASH)
        self.assertEqual(self.trace(), [["commit", "Byte"]])
        self.assertEqual(self.runs(), [(body["request_id"], "Byte", "queued", 0)])
        thread, = self.rows("SELECT thread FROM tasks")[0]
        self.serve()
        self.assertEqual(self.post(body), dict(thread=thread, task_id=body["request_id"]))
        events = self.read(thread)
        self.assertEqual([e["agent"] for e in events if e["type"] == "message"], [demo.USER, "Byte"])
        self.assertEqual(self.calls, [("Byte", "@Byte 说明计时算法")])
        self.assertEqual(self.rows("SELECT remaining FROM tasks"), [(demo.MAX_CALLS - 1,)])

    def test_rec_003_twenty_clients_share_one_execution(self):
        self.file.write_bytes(VERSION)
        self.answer = lambda name, text, obs: verify(obs, "暂停计时通过")
        self.serve()
        body = payload(3, "Pico", "测试暂停计时")
        entered, release = Event(), Event()
        run = engineering.run_snapshot

        def gated(*args, **kwargs):
            entered.set()
            if not release.wait(20):
                raise TimeoutError
            return run(*args, **kwargs)

        with patch.object(engineering, "run_snapshot", side_effect=gated) as suite, ExitStack() as clients:
            try:
                receipts = race(range(20), lambda _: self.post(body))
                self.assertEqual(receipts, [receipts[0]] * 20)
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.rows("SELECT id,remaining FROM tasks"),
                                 [(body["request_id"], demo.MAX_CALLS - 1)])
                self.assertEqual(self.agents(), [demo.USER])
                self.assertEqual(self.runs(), [(body["request_id"], "Pico", "running", 1)])
                streams = [clients.enter_context(self.http(watch(r["thread"]))) for r in receipts]
            finally:
                release.set()
            results = [self.finish_stream(s) for s in streams]
            self.assertEqual(results, [results[0]] * 20)
            self.assertEqual(sum(e.get("exit_code") == 0 for e in results[0]), 1)
            suite.assert_called_once()
        self.assertEqual(self.agents(), [demo.USER, "Pico"])
        self.assertEqual(self.rows("SELECT remaining FROM tasks"), [(demo.MAX_CALLS - 2,)])

    def test_rec_004_id_collisions_preserve_both_sessions(self):
        q = self.serve()
        q.set_online("Byte", False)
        body = payload(4, "Byte", "修改桌宠菜单 PRIVATE_A")
        a = self.post(body)
        b = self.post(payload(40, "Byte", "另一项 PRIVATE_B"))
        before = self.rows("SELECT * FROM events ORDER BY seq")
        for fields in (dict(at="Pico"), dict(text="删除菜单"), dict(thread=b["thread"])):
            error = self.post(dict(body, **fields), 409)
            self.assertEqual(error["type"], "error")
            self.assertNotIn("PRIVATE", str(error))
            self.assertNotIn(a["thread"], str(error))
        self.assertEqual(self.post(dict(body, thread=a["thread"])), a)
        self.assertEqual(self.rows("SELECT * FROM events ORDER BY seq"), before)
        self.assertEqual(self.agents(), [demo.USER, demo.USER])
        self.assertEqual(len(self.runs()), 2)
        self.assertFalse(self.calls)

    def test_rec_015_reopen_after_terminal_commit_before_done(self):
        self.file.write_bytes(VERSION)
        body = payload(15, "Pico", "验收 V5")
        with self.process("final") as (proc, port):
            frames = []
            with self.http("run", body, port=port) as stream:
                try:
                    frames.extend(json.loads(line) for line in stream)
                except ConnectionResetError:
                    pass  # Windows may reset the last in-flight frame on hard exit.
            self.assertNotIn("done", [e["type"] for e in frames])
            self.assertEqual(proc.wait(timeout=10), CRASH)
        self.assertEqual(self.trace()[-1], ["final"])
        self.assertEqual(self.runs(), [(body["request_id"], "Pico", "done", 1)])
        q = self.serve()
        thread = self.post(body)["thread"]
        events = self.read(thread)
        self.assertEqual([e["text"] for e in events if e.get("type") == "message" and e["agent"] == "Pico"],
                         ["@林一 版本 V5 验收通过"])
        self.assertEqual(sum(e.get("exit_code") == 0 for e in events), 1)
        self.assertFalse(q.active())
        self.assertFalse(self.calls)

    def test_rec_020_handoff_continues_without_subscribers(self):
        self.file.write_bytes(b"extension = 60\n")
        started, release = Event(), Event()

        def answer(name, text, obs):
            if name == "Pico":
                return verify(obs, "通过")
            if not obs:
                started.set()
                if not release.wait(10):
                    raise TimeoutError
            return edit(obs, "60", "300")

        self.answer = answer
        q = self.serve()
        try:
            thread = self.post(payload(20, "Byte", "实现右键延长 5 分钟"))["thread"]
            with self.http(watch(thread)) as stream:
                self.assertEqual(json.loads(stream.readline())["id"], thread)
                self.assertEqual(json.loads(stream.readline())["agent"], demo.USER)
                self.assertTrue(started.wait(5))
        finally:
            release.set()
        self.drain(q)
        events = self.read(thread)
        self.assertEqual([e["agent"] for e in events if e["type"] == "message"], [demo.USER, "Byte", "Pico"])
        self.assertEqual([e["exit_code"] for e in events if e.get("name") == "run_tests"], [0])
        self.assertEqual(self.file.read_bytes(), VERSION)
        self.assertFalse(self.events("error"))
        self.assertEqual([r[2] for r in self.runs()], ["handed_off", "done"])

    def test_rec_021_slow_reader_and_two_refreshes(self):
        start, finish, stalled, resume = Event(), Event(), Event(), Event()
        emit = webapp.Handler.emit

        def pause_first_reader(handler, event):
            # Simulate a blocked socket write on B. The other client and the
            # worker must both make progress while that handler is suspended.
            if handler.path.endswith("?after=0") and event["type"] == "progress":
                stalled.set()
                if not resume.wait(12):
                    raise TimeoutError
            emit(handler, event)

        def answer(*args):
            if not start.wait(10):
                raise TimeoutError
            for mark in ("P1", "P2", "P3"):
                if mark == "P3" and not finish.wait(10):
                    raise TimeoutError
                self.app.store.append(thread, dict(type="progress", agent="Pico", text=mark))
            return reply("完成")

        self.answer = answer
        q = self.serve()
        thread = self.post(payload(21, "Pico", "报告进度"))["thread"]
        fast = []
        with patch.object(webapp.Handler, "emit", pause_first_reader), self.http(watch(thread)) as slow:
            try:
                with self.http(f"watch/{thread}") as stream:
                    start.set()
                    while len(fast) < 3:
                        frame = json.loads(stream.readline())
                        if "seq" in frame:
                            fast.append(frame)
                self.assertTrue(stalled.wait(5))
                self.assertEqual([e["text"] for e in fast[1:]], ["P1", "P2"])
                cursor = fast[-1]["seq"]
                with self.http(watch(thread, cursor)) as refresh:
                    self.assertEqual(json.loads(refresh.readline())["type"], "thread")
                    self.assertTrue(json.loads(refresh.readline())["active"])
                with self.http(watch(thread, cursor)) as again:
                    finish.set()
                    fast.extend(self.finish_stream(again))
                self.assertFalse(q.active())
            finally:
                start.set()
                finish.set()
                resume.set()
            self.assertEqual(self.finish_stream(slow), fast)
        self.assertEqual(self.read(thread), fast)
        self.assertEqual([e["text"] for e in fast if e["type"] == "progress"], ["P1", "P2", "P3"])
        self.assertEqual([e["text"] for e in fast if e["type"] == "message"], ["@Pico 报告进度", "@林一 完成"])
        self.assertEqual(self.calls, [("Pico", "@Pico 报告进度")])

    def test_rec_022_interleaved_global_sequence_and_room_cursor(self):
        q = self.serve()
        q.set_online("Byte", False)
        q.set_online("Pico", False)
        self.answer = lambda name, text, obs: reply("A3" if name == "Byte" else "B3")
        a = self.post(payload(22, "Byte", "A1"))["thread"]
        b = self.post(payload(42, "Pico", "B1"))["thread"]
        with self.http(watch(b)) as live_b:
            with self.http(watch(a)) as live_a:
                self.assertEqual(json.loads(live_a.readline())["id"], a)
                first = json.loads(live_a.readline())
                self.app.store.append(b, dict(type="message", agent=demo.USER, text="B2"))
            with self.http(watch(a, first["seq"])) as resumed:
                self.app.store.append(a, dict(type="message", agent=demo.USER, text="A2"))
                q.set_online("Pico", True)
                events_b = self.finish_stream(live_b)
                q.set_online("Byte", True)
                events_a = [first, *self.finish_stream(resumed)]
        for thread, events, expected in ((a, events_a, ["A1", "A2", "A3"]), (b, events_b, ["B1", "B2", "B3"])):
            self.assertEqual(self.read(thread), events)
            self.assertEqual([e["text"].split()[-1] for e in events if e["type"] == "message"], expected)
            self.assertEqual([e["text"].split()[-1] for e in q.store.events(thread) if e["type"] == "message"],
                             expected)
        self.assertEqual([e["text"].split()[-1] for e in self.events("message")],
                         ["A1", "B1", "B2", "A2", "B3", "A3"])

    def test_rec_023_resume_after_torn_utf8_frame(self):
        self.answer = lambda *args: reply("🍅 土豆计时通过")
        q = self.serve()
        thread = self.post(payload(23, "Pico", "发送计时结果"))["thread"]
        self.drain(q)
        before = self.rows("SELECT * FROM events ORDER BY seq")
        emit = webapp.Handler.emit
        tomato = "🍅".encode()

        def truncate(handler, event):
            if event["type"] == "message" and event["agent"] == "Pico":
                raw = json.dumps(event, ensure_ascii=False).encode()
                handler.wfile.write(raw[:raw.index(tomato) + 2])
                raise webapp.Disconnected
            emit(handler, event)

        with patch.object(webapp.Handler, "emit", truncate), self.http(watch(thread)) as stream:
            partial = stream.read()
        self.assertTrue(partial.endswith(tomato[:2]))
        # Execute just the browser's local NDJSON decoder. No Pi runtime or HTTP fetch.
        app = (webapp.WEB / "app.js").read_text(encoding="utf8")
        parser = app[app.index("async function* readEvents"):app.index("async function api")]
        script = parser + """
import {buffer} from "node:stream/consumers";
const seen = [];
try {
  for await (const e of readEvents(new Response(await buffer(process.stdin)))) {
    if (e.seq) seen.push(e);
  }
} catch (error) {
  if (!error.message.includes("连接中断")) throw error;
  process.stdout.write(JSON.stringify(seen));
}
"""
        decoded = json.loads(subprocess.check_output(
            ["node", "--input-type=module", "-e", script], input=partial, timeout=12))
        self.assertEqual([e["agent"] for e in decoded if e["type"] == "message"], [demo.USER])
        recovered = self.read(thread, decoded[-1]["seq"])
        self.assertEqual([e["text"] for e in recovered if e["type"] == "message"], ["@林一 🍅 土豆计时通过"])
        self.assertEqual(decoded + recovered, self.read(thread))
        self.assertEqual(self.rows("SELECT * FROM events ORDER BY seq"), before)
        self.assertEqual(self.calls, [("Pico", "@Pico 发送计时结果")])

    def locked_submit(self, long):
        # Wait for the three initial claims to finish. Otherwise the external
        # lock can stall startup workers for 5s each ahead of the HTTP writer.
        idle = {name: Event() for name in self.members}
        timeout = webapp.Scheduler._retry_timeout

        def on_idle(scheduler, name):
            delay = timeout(scheduler, name)
            idle[name].set()
            return delay

        with patch.object(webapp.Scheduler, "_retry_timeout", on_idle):
            q = self.serve()
            for ready in idle.values():
                self.assertTrue(ready.wait(5))
        body = payload(25 if long else 24, "Byte", "说明桌宠启动方式")
        with ThreadPoolExecutor(1) as pool, closing(sqlite3.connect(self.path)) as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            start = monotonic()
            result = pool.submit(self.post, body, 503 if long else 200)
            wait_for(q._writer.locked, timeout=3)
            sleep(.2)
            self.assertFalse(result.done())
            if long:
                error = result.result(timeout=10)
                self.assertGreaterEqual(monotonic() - start, 5)
                self.assertTrue(error["retryable"])
                self.assertIn("繁忙", error["message"])
            self.assertFalse(self.rows("SELECT * FROM tasks"))
            self.assertFalse(self.rows("SELECT * FROM events"))
            self.assertFalse(self.runs())
            self.assertFalse(self.calls)
            blocker.rollback()
            receipt = self.post(body) if long else result.result(timeout=10)
        self.assertEqual(receipt["task_id"], body["request_id"])
        if long:
            self.post(payload(45, "Pico", "独立检查"))
        self.drain(q)
        expected = [(body["request_id"], "Byte", "done", 1)]
        if long:
            expected.append(("45" * 16, "Pico", "done", 1))
        self.assertEqual(self.runs(), expected)
        self.assertEqual(len(self.calls), len(expected))
        self.assertEqual(self.agents().count(demo.USER), len(expected))
        self.assertEqual(self.rows("SELECT thread FROM tasks WHERE id=?", body["request_id"]), [(receipt["thread"],)])
        return receipt["thread"]

    def test_rec_024_short_lock_waits_before_dispatch(self):
        self.locked_submit(False)

    def test_rec_025_busy_returns_retryable_error_then_recovers(self):
        thread = self.locked_submit(True)
        # A failed initial snapshot must not start a successful stream either.
        with closing(sqlite3.connect(self.path)) as blocker:
            blocker.execute("BEGIN EXCLUSIVE")
            with closing(sqlite3.connect(self.path, timeout=0)) as reader:
                with self.assertRaises(sqlite3.OperationalError) as caught:
                    reader.execute("SELECT * FROM events")
            blocker.rollback()
        with patch("orbit.room.snapshot", side_effect=caught.exception):
            with self.http(watch(thread), status=503) as response:
                problem = json.load(response)
        self.assertEqual(problem["type"], "error")
        self.assertTrue(problem["retryable"])
        self.assertIn("繁忙", problem["message"])
        self.assertEqual([e["agent"] for e in self.read(thread) if e["type"] == "message"], [demo.USER, "Byte"])
