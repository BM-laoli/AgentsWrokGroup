"""Room subscriptions during HTTP request replay and shared-project pressure."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, ExitStack
from http.client import HTTPConnection
import json
import re
from threading import Condition, Event, Thread
from time import monotonic, sleep
from uuid import uuid4

from orbit.locks import keys, manager
from orbit.room import watch as room_watch


def connect(port):
    return HTTPConnection("127.0.0.1", port, timeout=60)


def request(port, body):
    with closing(connect(port)) as conn:
        conn.request("POST", "/api/submit", json.dumps(body), {"Content-Type": "application/json"})
        with conn.getresponse() as response:
            if response.status != 200:
                raise AssertionError(response.status)
            return json.load(response)


@contextmanager
def watch(port, thread, after):
    with closing(connect(port)) as conn:
        conn.request("GET", f"/api/watch/{thread}?after={after}")
        with conn.getresponse() as response:
            if response.status != 200:
                raise AssertionError(response.status)
            yield response


class HttpView:
    """Keep one cursor and one independent, long-lived HTTP stream per page."""
    def __init__(self, port, thread):
        self.port, self.thread = port, thread
        self.events = []
        self.opens = 0
        self.resources = ExitStack()

    def subscribe(self):
        self.resources.close()
        after = self.events[-1]["seq"] if self.events else 0
        self.stream = self.resources.enter_context(watch(self.port, self.thread, after))
        self.opens += 1
        self.consume("tasks")

    def consume(self, boundary):
        for line in self.stream:
            event = json.loads(line)
            if event["type"] == boundary:
                return
            if "seq" in event:
                self.events.append(event)
        raise AssertionError(f"订阅提前结束，未收到 {boundary}")


class DispatchCases:
    def test_e2e_008_three_way_fanout_http(self):
        names = ("Byte","Nova","Pico")
        release = {n:Event() for n in names}
        calls = []
        def audit(req):
            name = req.get("identity",req["agent"])
            calls.append(name)
            if name in release:
                release[name].wait(60)
        members = {n:self.member("Byte" if n=="Nova" else n, "计算",request_audit=audit,
                            dispatch_members=names) for n in (*names,"Atlas")}
        app = self.enterContext(self.make_server(members))
        server = Thread(target=app.serve_forever,kwargs={"poll_interval":.05},daemon=True)
        server.start()
        self.addCleanup(server.join)
        self.addCleanup(app.shutdown)
        port = app.server_port
        trial = self.trial(app.scheduler,self.root)
        body = dict(at="Atlas", request_id=uuid4().hex, text="请一次并行派发三个独立计算任务。Byte 计算 121+7，Nova 计算 212+9，"
                       "Pico 计算 303+5。各自直接回复 Atlas，全部完成后汇总三个结果回复林一。")
        key = body["request_id"]
        with closing(connect(port)) as conn:
            conn.request("POST","/api/submit",json.dumps(body),{"Content-Type":"application/json"})
        try:
            trial.wait(lambda:trial.rows("SELECT 1 FROM tasks WHERE id=?",key),"断开后提交",10)
            with ThreadPoolExecutor(2) as pool:
                pages = list(pool.map(lambda _:request(port,body),range(2)))
            self.assertEqual(pages[0],pages[1])
            trial.thread = pages[0]["thread"]
            trial.wait(lambda:all(n in calls for n in names) or not app.scheduler.active(),"三份分支决策",40)
            self.assertCountEqual(calls,["Atlas",*names])
            views = [HttpView(port, trial.thread) for _ in pages]
            for view in views:
                self.addCleanup(view.resources.close)
                view.subscribe()
            self.assertEqual(views[0].events, views[1].events)
            # The five reopens are shared by the two pages. Reuse the last
            # connections to receive the join without a sixth reconnect.
            for member, reopen in (("Pico", (0,)), ("Byte", (0, 1)), ("Nova", (1, 0))):
                for index in reopen:
                    views[index].subscribe()
                self.assertEqual(views[0].events, views[1].events)
                self.assertEqual(calls.count("Atlas"), 1)
                release[member].set()
                trial.wait(lambda: trial.rows("SELECT 1 FROM runs WHERE agent=? AND state='done'", member),
                           "分支返回 " + member, 15)
        finally:
            for signal in release.values():
                signal.set()
        trial.drain()
        for view in views:
            view.consume("done")
            self.assertEqual(view.events, trial.events())
        reopens = sum(v.opens - 1 for v in views)
        self.assertEqual(reopens, 5)
        ev = views[0].events
        self.assertEqual(sum(e["type"]=="decision" and e.get("action")=="dispatch" for e in ev),1)
        self.assertEqual([e["agent"] for e in ev if e["type"]=="message"],
                         ["林一","Atlas","Pico","Byte","Nova","Atlas"])
        plan = app.scheduler.collaboration.describe(key)
        self.assertCountEqual([j["agent_id"] for j in plan["jobs"]], [*names, "Atlas"])
        self.assertEqual(plan["graph"]["state"], "done")
        nodes = {n["node_id"]: n for n in plan["graph"]["nodes"]}
        self.assertEqual(nodes["Atlas"]["inputs"], {name: nodes[name]["result"] for name in names})
        self.assertCountEqual(calls,["Atlas","Atlas",*names])
        summary = [e["text"] for e in ev if e["type"]=="message"][-1]
        for answer in ("128","221","308"):
            self.assertIn(answer,summary)
        print(f"E2E-008 HTTP views={len(views)}, reconnects={reopens}, events/page={len(ev)}, "
              f"branches={len(nodes['Atlas']['inputs'])}, joins={calls.count('Atlas') - 1}", flush=True)


class RoomCursor:
    """One initial subscription, at most five reopens per room."""
    def __init__(self):
        self.sequences = []
        self.opens = 0

    def read(self, scheduler, group):
        if self.opens >= 6:
            raise AssertionError("每群只允许首次订阅和五次重连")
        self.opens += 1
        stream = room_watch(scheduler, group, self.sequences[-1] if self.sequences else 0)
        try:
            for event in stream:
                if event["type"] == "tasks":
                    break
                self.sequences.append(event["seq"])
        finally:
            stream.close()


class PressureCases:
    def test_e2e_012_shared_project_fairness(self):
        started = monotonic()
        log = self.root / "shared.txt"
        log.write_bytes(b"")
        timer = self.root / "timer.py"
        timer.write_bytes(self.source.encode())
        project_paths = set(keys([log, timer]))
        capacity = {"Byte":3,"Nova":2,"Pico":1}
        groups = ("G1","G2")
        submitted, markers = {k:[] for k in capacity}, {}
        gate, seen, leaked = {}, Counter(), []
        rooms, peaks, tools = {}, {}, Counter()
        progress = Condition()

        def audit(request):
            history = request["history"]
            key = re.search(r"JOB\w+",history[-1]["text"])[0]
            with progress:
                seen[key] += 1
                if any("PRIVATE_"+g in str(request) for g in groups if g not in key):
                    leaked.append(key)
                progress.notify_all()
            if key in gate and not request["observations"]:
                if not gate[key].wait(90):
                    raise AssertionError("首批放行超时")

        members = {k:self.member("Pico" if k=="Pico" else "Byte","批处理",request_audit=audit,
                                can_append_log=k!="Pico") for k in capacity}
        q = self.start(members,capacity,manual=True)
        for g in groups:
            self.bind(g)
        with q.tx() as db:
            db.execute("CREATE TABLE claims(task,agent,active,ready)")
            db.execute("""CREATE TRIGGER claim_trace AFTER UPDATE OF state ON runs
                WHEN new.state='running' BEGIN
                INSERT INTO claims SELECT new.task_id,new.agent,
                    (SELECT count(*) FROM runs WHERE state IN ('running','stopping') AND agent=new.agent),
                    (SELECT ready_seq FROM run_policy WHERE run_id=new.id);
                END""")
        for i in range(1,11):
            for agent,slots in capacity.items():
                for g in groups:
                    key = f"JOB{g}{agent}{i:02}"
                    submitted[agent].append(key)
                    if len(submitted[agent])<=slots:
                        gate[key] = Event()
                    if agent=="Pico":
                        operation = "用 run_tests 验收指定计时快照。"
                    elif i<=2:
                        marker = f"LOG{len(markers)+1:02}"
                        markers[key] = marker
                        operation = f"只用 append_log 追加标记 {marker}，不要先读取。"
                    else:
                        operation = "只用 read_file 读一次宿主指定文件，不修改。"
                    q.submit(key,g,agent,f"编号 {key}。{operation}完成后向林一回复编号。PRIVATE_{g}",
                             root=self.root,budget=4,filename="timer.py" if agent=="Pico" else log.name)
        cursors = {g:RoomCursor() for g in groups}
        q.start()
        try:
            with progress:
                self.assertTrue(progress.wait_for(lambda:len(seen)>=6,60),"首批六个任务未全部启动")
            self.assertEqual(set(seen),set(gate))
            self.assertEqual(self.t.rows("SELECT state,count(*) FROM runs GROUP BY state ORDER BY state"),
                             [("queued",54),("running",6)])
            self.assertFalse(any(e["type"]=="engineering" for g in groups for e in self.t.events(g)))
            with manager._change():
                self.assertFalse(any(project_paths.intersection(t.paths) for t in manager._requests.values()))
            self.assertFalse(any(project_paths.intersection(row["paths"]) for row in manager.history))
            for g in groups:
                cursors[g].read(q,g)
            for i in (4,1,5,2,0,3):
                list(gate.values())[i].set()
                sleep(.025)
        finally:
            for signal in gate.values():
                signal.set()
        # Reopen on progress only. A slow provider must not increase the count.
        for target in (12,24,36,48):
            with progress:
                self.assertTrue(progress.wait_for(lambda:sum(n>=2 for n in seen.values())>=target,
                                                   max(0,360-(monotonic()-started))),"批次进度")
            for g in groups:
                cursors[g].read(q,g)
        self.t.drain()
        self.assertFalse(q.active())
        self.assertLess(monotonic()-started,360)
        self.assertFalse(leaked)
        self.assertEqual(len(seen),60)
        self.assertEqual(seen, Counter({k: 2 for jobs in submitted.values() for k in jobs}))
        self.assertEqual(timer.read_bytes(), self.source.encode())
        for g in groups:
            cursors[g].read(q,g)
            self.assertEqual(cursors[g].opens,6)
            events = self.t.events(g)
            self.assertEqual(cursors[g].sequences,[e["seq"] for e in events])
            self.assertFalse(self.errors(g))
            self.assertNotIn("PRIVATE_"+("G1" if g=="G2" else "G2"),str(events))
            results = [e for e in events if e["type"]=="message" and e["agent"]!="林一"]
            self.assertEqual(len(results),30)
            ids = {k for jobs in submitted.values() for k in jobs if k.startswith("JOB" + g)}
            self.assertEqual({e["task_id"] for e in results}, ids)
            counts = Counter(e["agent"] for e in results)
            self.assertEqual(counts, dict.fromkeys(capacity, 10))
            self.assertTrue(all(e["task_id"] in ids for e in events))
            rooms[g] = dict(results=len(results), by_agent=counts, events=len(events),
                            reconnects=cursors[g].opens - 1)
            self.assertTrue(all(e["task_id"] in e["text"] for e in results))
            receipts = [e for e in events if e["type"]=="engineering" and not e.get("state")]
            self.assertCountEqual((r["task_id"] for r in receipts), ids)
            tools.update(r["name"] for r in receipts)
            self.assertEqual(Counter(r["name"] for r in receipts),dict(append_log=4,read_file=16,run_tests=10))
            self.assertTrue(all(r.get("complete") and r["exit_code"] == 0
                                for r in receipts if r["name"] == "run_tests"))
            self.assertFalse(any(r.get("error") or r.get("exit_code",0)!=0 for r in receipts))
            self.assertTrue(all(r["marker"]==markers[r["task_id"]] for r in receipts if r["name"]=="append_log"))
        terminal = dict(self.t.rows("SELECT state,count(*) FROM runs GROUP BY state"))
        self.assertEqual(terminal, {"done": 60})
        claims_count = 0
        for agent,slots in capacity.items():
            claims = self.t.rows("SELECT task,active,ready FROM claims WHERE agent=? ORDER BY rowid",agent)
            claims_count += len(claims)
            peaks[agent] = max(n for _,n,_ in claims)
            self.assertEqual(peaks[agent],slots)
            self.assertEqual([r for _,_,r in claims],sorted(r for _,_,r in claims))
            self.assertEqual(list(dict.fromkeys(k for k,_,_ in claims)),submitted[agent])
        lines = log.read_text(encoding="utf8").splitlines()
        self.assertCountEqual(lines, markers.values())
        writers = set()
        grants = writer_peak = 0
        for row in list(manager.history):
            if not project_paths.intersection(row["paths"]) or not row.get("write"):
                continue
            if row["state"]=="granted":
                self.assertEqual(row["paths"], keys([log]))
                self.assertIn(row["task"], markers)
                self.assertFalse(writers)
                writers.add(row["request_id"])
                writer_peak = max(writer_peak, len(writers))
                grants+=1
            elif row["state"]=="released":
                writers.remove(row["request_id"])
        self.assertFalse(writers)
        self.assertEqual(grants,8)
        with manager._change():
            pending = sum(bool(project_paths.intersection(t.paths)) for t in manager._requests.values())
        self.assertEqual(pending, 0)
        stats = dict(terminal=terminal, rooms=rooms, peaks=peaks, claims=claims_count,
                     tools=tools, writes=grants, unique_markers=len(set(lines)), writer_peak=writer_peak,
                     pending_locks=pending, private_leaks=len(leaked), seconds=round(monotonic()-started, 2))
        stats[self.decision_label] = sum(seen.values())
        print("E2E-012 " + json.dumps(stats, ensure_ascii=False), flush=True)
