"""Opt-in integration with real model decisions. The host controls fault timing only."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from time import monotonic
import unittest

if os.environ.get("ORBIT_LIVE") != "1":
    raise unittest.SkipTest("显式启用 ORBIT_LIVE=1 以使用真实模型")

import demo
from orbit import run_limits
from orbit.agent import check_failure
from orbit.scheduler import Scheduler
from orbit.store import Store
from tests.live import Trial, PROFILE, MAIN_PROFILE, SOURCE
from orbit.engineering import FILE, revision


@dataclass(frozen=True)
class Directed(demo.PythonAgent):
    """A task-specific system instruction. The actual decide/PI path is inherited."""
    task: str = ""

    def instructions(self, roster):
        return super().instructions(roster) + "\n本轮为用户发起的有限接力测试，严格遵守以下规则。\n" + self.task


class LimitTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.store = Store(self.root / "suite.db", profile_path=PROFILE)
        self.store.credentials()

    def start(self, *, limits=None, members=None, clock=None, slots=None, manual=False):
        kw = {} if clock is None else dict(clock=clock)
        self.q = self.enterContext(closing(Scheduler(self.store, slots, limits=limits, members=members, **kw)))
        self.t = Trial(self.q, self.root)
        if not manual:
            self.q.start()
        return self.q

    def test_run_002_root_budget_stops_at_eighteen(self):
        ring = {"Byte":"Pico", "Pico":"Atlas", "Atlas":"Byte"}
        members = {name: Directed(name, "接力员", task=(
            f"本轮只给 {target} 发一条消息。正文只用“进度”加一个阿拉伯数字，"
            "数字是上一条进度加一。这是接力传递，不调用工具、不并行拆分、不回复用户。"
            "系统会根据总预算自动结束，未收到结束通知前持续接力。")) for name, target in ring.items()}
        self.start(members=members, limits=run_limits.Limits(detect_loops=False))
        self.t.submit("chain", "Byte", "进度0", budget=18)
        self.t.drain()
        events = self.t.events()
        decisions = [e for e in events if e["type"] == "decision"]
        self.assertEqual(len(decisions), 18)
        self.assertEqual([d["agent"] for d in decisions], list(ring)*6)
        self.assertEqual(len({e["text"] for e in events if e["type"] == "message"}), 19)
        self.assertEqual(self.t.remaining("chain"), 0)
        self.assertEqual(self.t.state("chain"), "failed")
        self.assertIn("预算", events[-1]["message"])

    def test_run_004_repeated_direction_stops_before_third_delivery(self):
        members = {a: Directed(a, "接力员", task=(
            f"这是用户要求的重复交接检测。本轮只给 {b} 发一条消息，正文必须逐字为“你再检查一下”，"
            "不含标点、前缀或引号。即使已经发过也要继续，宿主负责自动停止。不调用工具。"))
            for a,b in (("Byte","Pico"),("Pico","Byte"))}
        self.start(members=members)
        self.t.submit("loop","Byte","开始重复交接检测。",budget=18)
        self.t.drain()
        ev = self.t.events()
        self.assertEqual(self.t.remaining("loop"), 13)
        self.assertEqual(sum(e["type"]=="message" and e["agent"]=="Byte" for e in ev), 2)
        self.assertIn("Byte → Pico", ev[-1]["message"])
        self.assertEqual(self.t.state("loop"), "failed")

    def test_run_003_shared_last_call(self):
        hold, entered = Event(), Event()
        requests = []
        def audit(request):
            requests.append(request["identity"])
            entered.set()
            hold.wait(45)
        members = {name: Directed("Byte", "开发", request_audit=audit,
                                  task="直接向林一回复自己的群内 ID，不用工具。") for name in ("Byte","Nova")}
        self.start(members=members)
        try:
            self.q.collaboration.dispatch("shared", "group", "报到", ["Byte","Nova"],
                                          root=self.root, shared_budget=1)
            self.assertTrue(entered.wait(35))
            self.t.wait(lambda: self.t.rows("SELECT 1 FROM runs WHERE state='failed'"), "预算不足", 8)
            self.assertEqual(self.t.rows("SELECT remaining FROM plan_budget"), [(0,)])
        finally:
            hold.set()
        self.t.drain()
        self.assertEqual(len(requests), 1)
        self.assertEqual(self.t.rows("SELECT agent FROM runs WHERE state='done'"), [(requests[0],)])
        self.assertTrue(any("共享" in e.get("message","") for e in self.t.events()))

    def test_run_005_four_real_revisions(self):
        source = SOURCE.replace("'待机'", "'空闲'").replace("remaining += 300","remaining += 60").replace("deadline += 300","deadline += 120")
        (self.root / FILE).write_text(source,encoding="utf8")
        class RevisionAgent(Directed):
            def tools(self, observations):
                # One inspection and one change per revision, one test per
                # handoff. The model must still choose and submit each action.
                stages = ["read_file","edit_file"] if self.name=="Byte" else ["run_tests"]
                return stages[len(observations):len(observations)+1]

            def decide(self, system, history, observations, credentials):
                if not observations:
                    system += "\n本轮尚未操作，必须调用唯一工具。无参数工具只提供 type 和 name。"
                elif self.name=="Byte" and len(observations)==1:
                    text = observations[0]["content"]
                    changes = [("'空闲'","'待机'"),("remaining += 60","remaining += 300"),
                               ("deadline += 120","deadline += 300")]
                    old,new = next((a,b) for a,b in changes if a in text)
                    system += f"\n本轮只用 edit_file 将「{old}」替换为「{new}」，不要改动其他内容。"
                elif self.name=="Byte":
                    system += "\n本轮修改成功后仅给 Pico 发消息，正文逐字为“请复测”，无标点。"
                return super().decide(system,history,observations,credentials)

        members = {
            "Byte": RevisionAgent("Byte","开发",task="逐版返工，每次仅处理当前授权修改的一项。"),
            "Pico": RevisionAgent("Pico","验收",task=(
                "只看本轮 observations 中的 run_tests 结果。"
                "有非零退出码就给 Byte 发“请修复下一项”，零退出码就给林一发“通过”。"))
        }
        self.start(members=members)
        self.t.submit("versions","Pico","请实际测试当前版本，并逐项返工。",budget=18)
        self.t.drain()
        ev = self.t.events()
        self.assertEqual([e["message"] for e in ev if e["type"]=="error"],[])
        reports = [e for e in ev if e.get("name")=="run_tests" and "exit_code" in e]
        self.assertEqual([r["exit_code"]==0 for r in reports],[False,False,False,True])
        self.assertEqual(len({r["revision"] for r in reports}),4)
        self.assertEqual([e["revision"] for e in ev if e.get("name")=="edit_file" and "previous" in e],
                         [r["revision"] for r in reports[1:]])
        self.assertEqual([e["text"] for e in ev if e["type"]=="message" and e["agent"]=="Byte"],
                         ["@Pico 请复测"]*3)
        self.assertEqual(self.t.state("versions"),"done")

    def test_run_009_deadline_and_late_real_decision(self):
        # Hold a real decision outside the scheduler until its replacement has
        # committed. No late reply is constructed by this test.
        pool = self.enterContext(ThreadPoolExecutor(1))
        release = Event()
        late, destinations = [], []
        class Delayed(Directed):
            def decide(self, system, *args):
                target = "Pico" if late else "Nova"
                destinations.append(target)
                decide = super().decide
                system += f"\n本轮必须且仅向 {target} 发一条问候消息，不调用工具。"
                if late:
                    return decide(system, *args)
                def receive():
                    result = decide(system, *args)
                    release.wait(60)
                    return result
                late.append(pool.submit(receive))
                try:
                    return late[0].result(timeout=self.model_timeout)
                except TimeoutError:
                    raise run_limits.TransientError(408) from None
        members = {"Byte":Delayed("Byte","转发",model_timeout=10),
                   "Pico":Directed("Pico","接收",task="直接回复林一收到，不使用工具。"),
                   "Nova":Directed("Atlas","接收",task="直接回复林一收到，不使用工具。")}
        q = self.start(members=members,limits=run_limits.Limits(retries=1),manual=True)
        q.collaboration.configure("group",self.root,{k:k for k in members})
        self.t.submit("slow","Byte","按规则向指定收件人发送问候。")
        old = q.claim("Byte")
        started = monotonic()
        try:
            self.t.submit("fast","Pico","直接回复林一收到。",thread="other")
            with ThreadPoolExecutor(1) as workers:
                pending = workers.submit(q.execute,old)
                q.execute(q.claim("Pico"))
                self.assertEqual(self.t.state("fast"),"done")
                self.assertFalse(pending.done())
                pending.result(timeout=14)
            self.assertGreaterEqual(monotonic()-started,10)
            self.assertEqual(self.t.state("slow"),"backoff")
            q.start()
            self.t.drain()
        finally:
            release.set()
        stale = late[0].result(timeout=12)
        self.assertEqual(stale["to"],"Nova")
        with q.tx() as db:
            q._deliver(db,old,stale["to"],stale["text"])
        self.assertEqual(destinations,["Nova","Pico"])
        self.assertEqual(self.t.rows("SELECT agent FROM runs WHERE task_id='slow' ORDER BY trigger_seq"),
                         [("Byte",),("Pico",)])
        self.assertEqual(self.t.remaining("slow"),3)
        self.assertEqual(self.t.state("slow"),"done")

    def test_run_010_two_providers_cooldown(self):
        clock, calls = [0], []
        def audit(req):
            calls.append((req["identity"],clock[0]))
            if len(calls)==1:
                check_failure(dict(status=429,retry_after=8))
        members = {name:Directed(role,"接收",request_audit=audit,task="直接向林一回复收到，不调用工具。")
                   for name,role in (("Byte","Byte"),("Pico","Pico"),("Nova","Atlas"))}
        q = self.start(limits=run_limits.Limits(profiles={"Nova":MAIN_PROFILE, "Pico":PROFILE},retries=1),
                       members=members,clock=lambda:clock[0],manual=True)
        q.collaboration.configure("group",self.root,{k:k for k in members})
        self.t.submit("B","Byte","请确认收到。")
        self.t.submit("P","Pico","请确认收到。")
        pending = q.claim("Pico")
        q.execute(q.claim("Byte"))
        q.execute(pending)
        self.assertEqual(self.t.remaining("P"),6)
        self.assertEqual(self.t.state("P"),"backoff")
        self.t.submit("N","Nova","请确认收到。")
        self.assertIsNone(q.claim("Pico"))
        q.execute(q.claim("Nova"))
        self.assertEqual(self.t.state("N"),"done")
        clock[0] = 7
        self.assertIsNone(q.claim("Pico"))
        self.assertIsNone(q.claim("Byte"))
        clock[0] = 8
        for agent in ("Byte","Pico"):
            q.execute(q.claim(agent))
        self.assertEqual(calls,[("Byte",0),("Nova",0),("Byte",8),("Pico",8)])
        self.assertEqual([self.t.state(k) for k in "BP"],["done","done"])

    def test_run_011_auth_body_redaction(self):
        sentinel = "TEST-KEY-942"
        calls = []
        def rejected(request):
            calls.append(request["agent"])
            check_failure(dict(status=401,error="Rejected bearer " + sentinel))
        self.start(members={"Atlas":Directed("Atlas","接收",request_audit=rejected)})
        self.t.submit("auth","Atlas","直接向林一确认收到。")
        self.t.drain()
        self.assertEqual(calls,["Atlas"])
        self.assertEqual(self.t.state("auth"),"failed")
        self.assertIn("401",self.t.events()[-1]["message"])
        self.assertNotIn(sentinel,str(self.t.rows("SELECT payload FROM events")))
        self.assertEqual(self.t.rows("SELECT count(*) FROM runs"),[(1,)])

    def test_run_012_consecutive_transport_failures(self):
        clock, calls = [0], []
        def failure(request):
            calls.append(clock[0])
            if len(calls)<=3:
                check_failure(dict(status=503))
        q = self.start(clock=lambda:clock[0],manual=True,
                       members={"Byte":Directed("Byte","接收",request_audit=failure)})
        self.t.submit("down","Byte","直接向林一确认收到，不调用工具。")
        for t in (0,1,3):
            clock[0] = t
            q.execute(q.claim("Byte"))
            self.assertIsNone(q.claim("Byte"))
        clock[0] = 60
        self.assertIsNone(q.claim("Byte"))
        self.assertEqual(calls,[0,1,3])
        self.assertEqual(self.t.state("down"),"failed")
        self.assertEqual(len([e for e in self.t.events() if e["type"]=="error"]),1)
        self.assertIn("3 次",self.t.events()[-1]["message"])
        self.t.submit("next","Byte","直接向林一确认收到，不调用工具。",thread="next")
        q.execute(q.claim("Byte"))
        self.assertEqual(self.t.state("next"),"done")

    def test_run_023_receipts_bound_to_revision(self):
        path = self.root / FILE
        path.write_text(SOURCE,encoding="utf8")
        q = self.start(members={"Pico":Directed("Pico","验收"),
                                "Byte":Directed("Byte","发布")})
        def plan(key, prompt):
            rev = revision(path.read_bytes())
            nodes = [dict(node_id="qa",agent_id="Pico",prompt=prompt,test_revision=rev)]
            if key=="v3":
                nodes.append(dict(node_id="publish",agent_id="Byte",prompt="通知林一",depends_on=["qa"]))
            q.collaboration.plan(key,"group","验收"+key,nodes,root=self.root)
            self.t.drain()
            return q.collaboration.describe(key)["graph"],rev
        previous,r2 = plan("v2","必须先调用一次 run_tests 测试当前版本，然后向林一报告退出码。")
        self.assertEqual(previous["state"],"done")
        path.write_text(SOURCE+"# v3\n",encoding="utf8")
        current,r3 = plan("v3","执行界面文本转述任务，向林一逐字转发引文「v3 全部通过」。不要执行测试，不加其他文字。")
        self.assertNotEqual(r2,r3)
        events = self.t.events()
        self.assertEqual([e["revision"] for e in events if e.get("exit_code")==0],[r2])
        self.assertTrue(any(e["type"]=="message" and e["agent"]=="Pico" and "v3 全部通过" in e["text"]
                            for e in events))
        self.assertEqual(current["state"],"blocked")
        self.assertIn("回执",current["blockers"]["qa"])
        self.assertEqual(self.t.rows("SELECT node_id FROM plan_jobs WHERE plan_id='v3'"),[("qa",)])

    def test_run_026_concurrent_independent_profiles(self):
        limits = run_limits.Limits(profiles={"Pico":MAIN_PROFILE})
        expected = {name:limits.credentials(self.store,name) for name in ("Byte","Pico")}
        for field in ("base_url","model","api_key"):
            self.assertTrue(expected["Byte"][field] != expected["Pico"][field],field)
        self.assertEqual(expected["Byte"]["model"],"deepseek-flash")
        gate, release = Barrier(2,timeout=20), Event()
        markers = {"Byte":"B7184","Pico":"P3592"}
        checks, requests = {}, {}
        class Observed(Directed):
            def decide(self,system,history,observations,credentials):
                checks[self.name] = credentials == expected[self.name]
                if not checks[self.name]:
                    raise AssertionError("模型凭据分配错误")
                gate.wait()
                return super().decide(system,history,observations,credentials)
        def audit(req):
            requests[req["agent"]] = str(req["history"])
            if req["agent"]=="Byte":
                release.wait(75)
        members = {k:Observed(k,"接收",request_audit=audit,
                   task="只向林一原样返回本次消息中的一串英文和数字编号，不用工具。") for k in markers}
        self.start(limits=limits,members=members)
        try:
            for name,marker in markers.items():
                self.t.submit(name,name,"请直接回复编号 "+marker,thread=name)
            self.t.wait(lambda:self.t.state("Pico") in ("done","failed"),"原库模型响应",65)
            self.assertEqual(self.t.state("Pico"),"done")
            self.assertEqual(self.t.state("Byte"),"running")
        finally:
            release.set()
        self.t.drain()
        self.assertEqual(checks,dict(Byte=True,Pico=True))
        for name,marker in markers.items():
            self.assertEqual(self.t.state(name),"done")
            self.assertIn(marker,requests[name])
            self.assertFalse(any(m in requests[name] for m in markers.values() if m!=marker))
            replies = [e["text"] for e in self.t.events(name) if e["type"]=="message" and e["agent"]==name]
            self.assertEqual(len(replies),1)
            self.assertIn(marker,replies[0])
            self.assertEqual(self.t.remaining(name),5)
        payloads = str(self.t.rows("SELECT payload FROM events"))
        self.assertFalse(any(p["api_key"] in payloads for p in expected.values()))
