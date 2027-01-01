"""Real local HTTP clients, process exits and the configured model, no replay server."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from contextlib import closing, contextmanager, ExitStack
from http.client import HTTPConnection, RemoteDisconnected
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Thread
import unittest
from uuid import uuid4

if os.environ.get("ORBIT_LIVE") != "1":
    raise unittest.SkipTest("需要 ORBIT_LIVE=1 获取真实模型回复")

import demo
import webapp
from orbit.agent import node
from orbit.engineering import FILE
from orbit.project import locked_file
from tests.live import PROFILE, SOURCE, Trial

ROOT = Path(__file__).resolve().parents[1]

# Only this temporary child process exits. No intervention in model outputs.
CRASH = """
import os, sys
from pathlib import Path
import webapp
from tests.live import PROFILE
root = Path(sys.argv[1])
app = webapp.make_server(0, root / "web.db", root=root, profile_path=PROFILE)
if sys.argv[2] == "commit":
    app.scheduler.set_online("Byte", False)
    app.scheduler.notify = lambda name: os._exit(72)
else:
    emit = webapp.Handler.emit
    def until_end(self, event):
        if event["type"] == "done":
            os._exit(72)
        emit(self, event)
    webapp.Handler.emit = until_end
print(app.server_port, flush=True)
app.serve_forever()
"""


def connect(port):
    return HTTPConnection("127.0.0.1", port, timeout=210)


def request(port, body, path="submit", status=200):
    with closing(connect(port)) as conn:
        conn.request("POST", "/api/" + path, json.dumps(body), {"Content-Type":"application/json"})
        with conn.getresponse() as res:
            assert res.status == status, (res.status, status)
            return json.load(res)


@contextmanager
def watch(port, thread, after=0):
    with closing(connect(port)) as conn:
        conn.request("GET", f"/api/watch/{thread}?after={after}")
        with conn.getresponse() as res:
            assert res.status == 200
            yield res


def read(port, thread, after=0):
    with watch(port, thread, after) as stream:
        items = [json.loads(line) for line in stream]
    assert items[-1]["type"] == "done"
    return [e for e in items if "seq" in e]


def payload(at, text, **fields):
    return dict(at=at, text=text, request_id=uuid4().hex, **fields)


class WebRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.db = self.root / "web.db"
        (self.root / FILE).write_text(SOURCE, encoding="utf8")

    def start(self):
        app = self.enterContext(webapp.make_server(0, self.db, root=self.root, profile_path=PROFILE))
        thread = Thread(target=app.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(app.shutdown)
        self.app = app
        self.t = Trial(app.scheduler, self.root)
        return app.server_port

    def crash(self, phase, body):
        with subprocess.Popen([sys.executable, "-B", "-X", "utf8", "-c", CRASH, str(self.root), phase],
                              stdout=subprocess.PIPE, cwd=ROOT) as proc:
            try:
                port = int(proc.stdout.readline())
                with closing(connect(port)) as conn:
                    path = "submit" if phase=="commit" else "run"
                    conn.request("POST", "/api/"+path, json.dumps(body), {"Content-Type":"application/json"})
                    if phase == "commit":
                        with self.assertRaises((RemoteDisconnected, ConnectionResetError)):
                            conn.getresponse()
                    else:
                        data = []
                        with conn.getresponse() as stream:
                            try:
                                data.extend(json.loads(line) for line in stream)
                            except ConnectionResetError:
                                pass  # Windows resets the open stream on os._exit.
                        self.assertNotIn("done", [e["type"] for e in data])
                self.assertEqual(proc.wait(timeout=20), 72)
            finally:
                if proc.poll() is None:
                    proc.kill()

    def test_rec_002_recover_after_commit_before_ack(self):
        body = payload("Byte", "用一句话向林一说明桌宠的倒计时算法，不调用工具。")
        self.crash("commit", body)
        with closing(sqlite3.connect(self.db)) as db:
            thread, = db.execute("SELECT thread FROM tasks").fetchone()
            self.assertEqual(db.execute("SELECT state FROM runs").fetchall(), [("queued",)])
        port = self.start()
        self.assertEqual(request(port, body)["thread"], thread)
        events = read(port, thread)
        self.assertEqual([e["agent"] for e in events if e["type"]=="message"], [demo.USER, "Byte"])
        self.assertEqual(self.t.remaining(body["request_id"]), 17)

    def test_rec_003_twenty_concurrent_resubmissions(self):
        port = self.start()
        body = payload("Pico", "请立即运行延长 5 分钟验收套件，包含暂停计时，回报退出码。")
        barrier = Barrier(20, timeout=15)
        def submit(i):
            barrier.wait()
            return request(port, body)
        with ThreadPoolExecutor(20) as pool, locked_file(self.root, FILE):
            answers = list(pool.map(submit, range(20)))
            self.assertTrue(all(a == answers[0] for a in answers))
            self.t.until_waiting(body["request_id"])
            self.assertEqual(self.t.rows("SELECT count(*) FROM tasks"), [(1,)])
            self.assertEqual(self.t.remaining(body["request_id"]), 17)
        with ThreadPoolExecutor(20) as pool:
            streams = list(pool.map(lambda _: read(port, answers[0]["thread"]), range(20)))
        self.assertTrue(all(s == streams[0] for s in streams))
        self.assertEqual(sum(e.get("exit_code")==0 for e in streams[0]), 1)
        self.assertEqual(self.t.remaining(body["request_id"]), 16)

    def test_rec_004_no_content_disclosed_on_collisions(self):
        port = self.start()
        q = self.app.scheduler
        q.set_online("Byte",False)
        a = payload("Byte","修改桌宠菜单 A_PRIVATE")
        b = payload("Byte","另一项 B_PRIVATE")
        ack = request(port,a)
        other = request(port,b)
        for change in (dict(at="Pico"), dict(text="删除菜单"), dict(thread=other["thread"])):
            err = request(port,dict(a,**change),status=409)
            self.assertNotIn("PRIVATE",str(err))
            self.assertNotIn(ack["thread"],str(err))
        self.assertEqual(request(port,dict(a, thread=ack["thread"])),ack)
        self.assertEqual(self.t.rows("SELECT count(*) FROM events"),[(2,)])
        self.assertEqual(self.t.rows("SELECT count(*) FROM runs"),[(2,)])

    def test_rec_015_reopen_after_final_commit(self):
        body = payload("Pico","请为版本 V5 真实运行延长五分钟的验收测试，直接向林一报告带版本号的结果。")
        self.crash("final",body)
        port = self.start()
        ack = request(port,body)
        events = read(port,ack["thread"])
        reports = [e for e in events if e["type"]=="message" and e["agent"]=="Pico"]
        self.assertEqual(len(reports),1)
        self.assertIn("V5",reports[0]["text"].upper())
        self.assertEqual(sum(e.get("exit_code")==0 for e in events),1)
        self.assertEqual(self.t.remaining(body["request_id"]),16)
        self.assertFalse(self.app.scheduler.active())

    def test_rec_020_detach_before_handoff(self):
        (self.root / FILE).write_text(SOURCE.replace("+= 300","+= 60"),encoding="utf8")
        port = self.start()
        entered, release = Event(), Event()
        def pause(request):
            entered.set()
            release.wait(40)
        registry = self.app.scheduler.members
        registry["Byte"] = replace(registry["Byte"], request_audit=pause)
        body = payload("Byte","实际实现桌宠右键延长 5 分钟。先用无参数 read_file 读默认文件。"
                       "再用一次 edit_file 把 self.remaining 和 self.deadline 的两处 += 60 分别改为 += 300，"
                       "每个 old 使用完整表达式。两种工具均不加 path。保留待机逻辑。"
                       "修改成功后必须交给 Pico 实际运行一次延长 5 分钟套件，Pico 直接向林一报告。")
        try:
            ack = request(port, body)
            with watch(port,ack["thread"]) as stream:
                self.assertEqual(json.loads(stream.readline())["type"],"thread")
                self.assertEqual(json.loads(stream.readline())["agent"],demo.USER)
                self.assertTrue(entered.wait(35))
        finally:
            release.set()
        self.t.drain()
        events = read(port,ack["thread"])
        self.assertEqual([e.get("message") for e in events if e["type"]=="error"],[])
        self.assertEqual([e["agent"] for e in events if e["type"]=="message"], [demo.USER,"Byte","Pico"])
        self.assertEqual([e["exit_code"] for e in events if "exit_code" in e],[0])
        self.assertEqual(self.t.state(body["request_id"]),"done")

    def test_rec_021_slow_and_reconnecting_clients(self):
        port = self.start()
        body = payload("Pico","运行延长 5 分钟验收套件，直接答复林一。")
        with ExitStack() as stack:
            with locked_file(self.root, FILE):
                thread = request(port,body)["thread"]
                slow = stack.enter_context(watch(port,thread))
                self.t.until_waiting(body["request_id"])
                a = []
                for target in (2,4):
                    with watch(port,thread,a[-1]["seq"] if a else 0) as stream:
                        while len(a)<target:
                            event = json.loads(stream.readline())
                            if "seq" in event:
                                a.append(event)
            a.extend(read(port,thread,a[-1]["seq"]))
            self.assertFalse(self.app.scheduler.active())
            b = [e for e in map(json.loads,slow) if "seq" in e]
        self.assertEqual(b, a)
        self.assertEqual(a,read(port,thread))
        self.assertEqual(len(a),len({e["seq"] for e in a}))
        self.assertEqual(sum(e.get("exit_code")==0 for e in a),1)
        self.assertEqual(sum(e["type"]=="message" and e["agent"]=="Pico" for e in a),1)

    def test_rec_022_nonconsecutive_cursors(self):
        port = self.start()
        groups = {k:uuid4().hex for k in "AB"}
        # These are user-authored progress notes, not fabricated agent replies.
        for note in ("A1","B1","B2"):
            self.app.store.append(groups[note[0]],dict(type="message", agent=demo.USER, text=note))
        a = read(port,groups["A"])
        for note in ("A2","B3","A3"):
            self.app.store.append(groups[note[0]],dict(type="message", agent=demo.USER, text=note))
        a.extend(read(port,groups["A"],a[-1]["seq"]))
        self.assertEqual([e["text"] for e in a],["A1","A2","A3"])
        self.assertEqual([e["text"] for e in read(port,groups["B"])],["B1","B2","B3"])
        self.assertEqual(self.app.store.events(groups["A"])[-1]["text"],"A3")

    def test_rec_023_stream_split_inside_real_emoji(self):
        port = self.start()
        body = payload("Pico","请直接把这条界面测试短语发给林一，原样保留表情，不需要验收或调用工具。短语为「🍅 土豆计时通过」。")
        thread = request(port,body)["thread"]
        with watch(port,thread) as stream:
            raw = stream.read()
        pos = raw.rindex("🍅".encode()) + 2
        # Exercise the UI parser with the real HTTP bytes, including a torn UTF-8 codepoint.
        parser = (ROOT / "web"/"app.js").read_text(encoding="utf8").split("async function* readEvents",1)[1].split("async function api",1)[0]
        script = "async function* readEvents" + parser + """
import {buffer} from 'node:stream/consumers';
const got=[];
try {for await (const e of readEvents(new Response(await buffer(process.stdin)))) if (e.seq) got.push(e.seq)}
catch { process.stdout.write(JSON.stringify(got)) }
"""
        partial = json.loads(subprocess.check_output([node(),"--input-type=module","-e",script],input=raw[:pos],timeout=15))
        whole = [json.loads(line) for line in raw.splitlines()]
        completed = read(port,thread,partial[-1])
        self.assertEqual(partial + [e["seq"] for e in completed], [e["seq"] for e in whole if "seq" in e])
        self.assertEqual([e["text"] for e in completed if e["type"]=="message"],["@林一 🍅 土豆计时通过"])
        self.assertEqual(self.t.remaining(body["request_id"]),17)
