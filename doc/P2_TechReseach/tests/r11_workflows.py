"""Provider-independent acceptance, self-delegation and reply/lock scenarios."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
import os
from threading import Event

from orbit import acceptance
from orbit.agent import Permissions
from orbit.engineering import _replace, revision
from orbit.locks import dispatch, manager
from orbit.project import locked_file

SUITE = """
from pathlib import Path
import os,sys,time
root = Path(__file__).parent
data = sys.stdin.buffer.read().strip()
if (root/"hold").exists():
    (root/"snapshot").write_bytes(data)
    for _ in range(360):
        if not (root/"hold").exists(): break
        time.sleep(.025)
    else: sys.exit(2)
if (root/"resource").exists():
    # The environment can change independently of the source revision.
    marker = root/"slot"
    ok = not marker.exists()
    marker.write_text(str(os.getpid()))
else:
    ok = data in (b"seconds = 60", b"seconds = 60  # repaired", b"smile = True")
print("PASS" if ok else "FAIL one case")
sys.exit(0 if ok else 1)
"""


class AcceptanceCases:
    def setUp(self):
        super().setUp()
        self.timer = self.root/"timer.py"
        self.timer.write_bytes(b"seconds = 0\n")
        suite = self.root/"suite.py"
        suite.write_text(SUITE,encoding="utf8")
        self.members = {name:self.member("Byte" if name=="Mika" else name,"工程成员",
                                         suite=suite if name=="Pico" else None)
                        for name in ("Atlas","Byte","Mika","Pico")}

    def step(self, agent, task):
        job = self.q.claim(agent)
        self.assertIsNotNone(job,(agent,task,self.errors()))
        self.assertEqual(job["task_id"],task)
        self.q.execute(job)
        self.assertFalse(self.errors())
        return job

    def submit(self,key,agent,text,filename="timer.py",priority=0):
        self.q.submit(key,"group",agent,text,root=self.root,budget=18,filename=filename,priority=priority)

    def receipts(self,key):
        return [e for e in self.t.events() if e.get("name")=="run_tests" and
                e["type"]=="engineering" and e["task_id"]==key and "exit_code" in e]

    def test_e2e_004_independent_goals(self):
        face = self.root/"face.py"
        face.write_bytes(b"smile = False\n")
        paused, resume = Event(),Event()
        def block_fix(req):
            if req["history"][-1]["sender"]=="Pico" and not req["observations"]:
                paused.set()
                resume.wait(60)
        for owner in ("Byte", "Mika"):
            self.members[owner] = replace(self.members[owner], required_tools=("read_file", "edit_file"),
                                          reply_target="Pico")
        self.members["Byte"] = replace(self.members["Byte"],request_audit=block_fix)
        self.members["Pico"] = replace(
            self.members["Pico"], required_tools=("run_tests",),
            reply_target=lambda history, obs: "林一" if obs[-1]["exit_code"] == 0 else history[-1]["sender"])
        q = self.start(self.members,manual=True)
        self.bind()
        self.submit("T1","Atlas","只向 Byte 派发倒计时工作，指定将代码改为 seconds = 30，修改后交 Pico 测试。",priority=1)
        self.submit("T2","Atlas","只向 Mika 派发表情工作，指定将代码改为 smile = True，修改后交 Pico 测试。","face.py")
        self.step("Atlas","T1")
        self.step("Atlas","T2")
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.step,"Byte","T1")
            second = pool.submit(self.step,"Mika","T2")
            first.result()
            second.result()
            self.step("Pico","T1")
            self.assertEqual(self.receipts("T1")[0]["exit_code"],1)
            repair = pool.submit(self.step,"Byte","T1")
            try:
                self.assertTrue(paused.wait(25))
                self.step("Pico","T2")
                self.assertTrue(acceptance.release(q,"T2"))
                self.assertFalse(acceptance.release(q,"T1"))
                self.assertEqual(self.t.state("T1"),"running")
                self.assertEqual(self.t.state("T2"),"done")
                rows = self.t.rows("""SELECT r.task_id,r.agent,r.state FROM runs r
                      WHERE r.task_id IN ('T1','T2') ORDER BY trigger_seq""")
                self.submit("status","Atlas",f"直接向林一总结 T1 倒计时和 T2 表情，分别说明正在返工或通过交付。执行记录 {rows}，"
                            f"两项首次测试退出码分别为 {self.receipts('T1')[0]['exit_code']}、{self.receipts('T2')[0]['exit_code']}。")
                self.step("Atlas","status")
                summary = [e["text"] for e in self.t.events() if e["type"]=="message" and
                           e["task_id"]=="status" and e["agent"]=="Atlas"][-1]
                self.assertRegex(summary,r"(?s)T1(?:(?!T2).)*?(返工|修复|修正)")
                self.assertRegex(summary,r"(?s)T2(?:(?!T1).)*?(通过|交付)")
            finally:
                resume.set()
            repair.result()
        self.step("Pico","T1")
        self.assertTrue(acceptance.release(q,"T1"))
        failed, retested = self.receipts("T1")
        self.assertEqual([failed["exit_code"], retested["exit_code"]], [1, 0])
        self.assertNotEqual(failed["revision"], retested["revision"])
        self.assertEqual(retested["revision"], revision(self.timer.read_bytes()))
        self.assertEqual(self.timer.read_bytes(), b"seconds = 60\n")
        self.assertEqual(face.read_bytes(), b"smile = True\n")
        self.assertEqual(len(self.receipts("T2")),1)
        self.assertEqual(self.t.rows("SELECT task_id FROM released_versions ORDER BY rowid"),[("T2",),("T1",)])
        self.assertFalse(q.active())

    def test_e2e_005_current_revision_only(self):
        proposed, commit = Event(), Event()
        def before_edit(req):
            if "另一项需求" in req["history"][-1]["text"] and len(req["observations"])==1:
                proposed.set()
                commit.wait(45)
        self.members["Byte"] = replace(self.members["Byte"],request_audit=before_edit)
        q = self.start(self.members,manual=True)
        self.bind()
        self.submit("v1","Byte","请修改倒计时代码为 seconds = 60 并交给 Pico 测试。")
        self.step("Byte","v1")
        v1 = revision(self.timer.read_bytes())
        hold = self.root/"hold"
        hold.touch()
        with ThreadPoolExecutor(2) as pool:
            self.submit("v2","Byte","另一项需求，修改倒计时代码为 seconds = 61 并交给 Pico 测试。")
            edit = pool.submit(self.step,"Byte","v2")
            try:
                self.assertTrue(proposed.wait(35))
                test = pool.submit(self.step,"Pico","v1")
                self.t.wait(lambda:(self.root/"snapshot").exists() or test.done(),"快照已被子进程读取",30)
                self.assertEqual((self.root/"snapshot").read_bytes(),b"seconds = 60")
                commit.set()
                self.t.wait(lambda:revision(self.timer.read_bytes())!=v1 or edit.done(),"开发提交新版",6)
                v2 = revision(self.timer.read_bytes())
                self.assertNotEqual(v1,v2)
                self.assertFalse(test.done())
            finally:
                commit.set()
                hold.unlink()
            test.result()
            edit.result()
        self.assertEqual([(r["revision"],r["exit_code"]) for r in self.receipts("v1")],[(v1,0)])
        self.assertFalse(acceptance.release(q,"v1"))
        self.step("Pico","v2")
        self.assertEqual(self.receipts("v2")[0]["exit_code"],1)
        self.assertFalse(acceptance.release(q,"v2"))
        self.step("Byte","v2")
        v3 = revision(self.timer.read_bytes())
        self.assertEqual(len({v1,v2,v3}),3)
        self.step("Pico","v2")
        self.assertEqual([(r["revision"],r["exit_code"]) for r in self.receipts("v2")],[(v2,1),(v3,0)])
        self.assertTrue(acceptance.release(q,"v2"))
        self.assertFalse(acceptance.release(q,"v2"))
        events = self.t.events()
        self.assertEqual([e["revision"] for e in events if e["type"]=="release_ready"],[v3])
        messages = [e["text"] for e in events if e["type"]=="message" and e["agent"]=="Byte"]
        for message,rev in zip(messages,(v1,v2,v3),strict=True):
            self.assertIn(rev,message)
        self.assertFalse(q.active())

    def test_e2e_010_late_suite_reply(self):
        clock = [0]
        delayed = []
        (self.root/"resource").touch()
        def transport(report):
            if not delayed:
                # The real suite exited successfully. Hold its complete result
                # past the delivery deadline without changing the payload.
                delayed.append(report)
                if not Event().wait(.25):
                    raise TimeoutError
        self.members["Pico"] = replace(self.members["Pico"],receipt_delivery=transport,suite_retries=1)
        q = self.start(self.members,manual=True,clock=lambda:clock[0])
        self.bind()
        self.submit("v5","Pico","对版本 v5 实际运行测试，失败交给 Byte 修复。")
        self.submit("S","Pico","独立问候，直接给林一问好。")
        first = self.step("Pico","v5")
        self.assertEqual(self.t.state("v5"),"backoff")
        self.assertEqual(delayed[0]["exit_code"],0)
        pid = int((self.root/"slot").read_text())
        if os.name=="nt":
            import win32api,win32event
            try:
                proc = win32api.OpenProcess(0x100000,False,pid)
            except win32api.error as exc:
                self.assertEqual(exc.winerror,87)
            else:
                try:
                    self.assertEqual(win32event.WaitForSingleObject(proc,0),0)
                finally:
                    proc.Close()
        else:
            with self.assertRaises(ProcessLookupError):
                os.kill(pid,0)
        self.step("Pico","S")
        self.assertEqual(self.t.state("S"),"done")
        self.assertIsNone(q.claim("Pico"))
        clock[0]=1
        second = self.step("Pico","v5")
        self.assertGreater(second["generation"],first["generation"])
        self.assertEqual(self.t.state("v5"),"queued")
        self.assertTrue(acceptance.late_report(q,delayed[0]))
        self.assertFalse(acceptance.late_report(q,delayed[0]))
        self.assertFalse(acceptance.release(q,"v5"))
        reports = self.receipts("v5")
        self.assertEqual([r["exit_code"] for r in reports],[None,1])
        self.assertEqual([r["generation"] for r in reports],[first["generation"],second["generation"]])
        self.assertEqual(reports[0]["revision"],reports[1]["revision"])
        self.assertNotEqual(reports[0]["call_id"],reports[1]["call_id"])
        self.assertEqual(self.t.rows("SELECT state FROM runs WHERE agent='Byte'"),[("queued",)])
        self.assertEqual([e["accepted"] for e in self.t.events() if e["type"]=="late_report"],[False])
        q.stop("v5")


class WaitCases:
    def test_e2e_002_checkpoint_then_child(self):
        plan = self.root/"plan.md"
        plan.write_text("初稿",encoding="utf8")
        observed = []
        members = {"Atlas":self.member("Atlas","主编",permissions=Permissions("Plan"),request_audit=observed.append),
                   "Byte":self.member("Byte","文档")}
        q = self.start(members,manual=True)
        self.bind()
        q.submit("T1","group","Atlas","现有方案已保存，委派 Byte 补充接口后回信，再读最新方案。",
                 filename=plan.name,wait_for_reply="Byte",root=self.root)
        parent = q.claim("Atlas")
        with dispatch(parent["id"],None,group="group",task="T1"), locked_file(self.root,plan.name) as held:
            agenda = self.agenda_member("Atlas","方案").decide("直接给林一一句简短的中文倒计时方案。",
                     [{"sender":"林一","text":"写一句倒计时方案"}],[],self.store.credentials())
            self.assertEqual(agenda["to"],"林一")
            draft = agenda["text"]+"\n【待补】\n"
            old = held.read_bytes()
            check = _replace(held,old,revision(old),draft)
        q.execute(parent)
        self.assertEqual(self.t.state("T1"),"waiting_reply",self.errors())
        self.assertFalse(any(t.run_id==parent["id"] for t in manager._requests.values()))
        q.delegate(parent["id"],"child",filename=plan.name)
        q.execute(q.claim("Byte"))
        self.assertEqual(self.t.state("child"),"done",self.errors())
        self.assertEqual(self.t.state("T1"),"queued")
        q.execute(q.claim("Atlas"))
        self.assertEqual(self.t.state("T1"),"done",self.errors())
        result = plan.read_bytes()
        self.assertEqual(result.decode(),draft.replace("【待补】","【接口 start_timer】"))
        self.assertEqual(observed[-1]["observations"][-1]["content"],result.decode())
        reads = [e["revision"] for e in self.t.events() if e.get("name")=="read_file"]
        self.assertEqual(reads,[check["revision"],revision(result)])

    def test_e2e_003_reply_and_file_cycle(self):
        for name in ("timer.py","api.py"):
            (self.root/name).write_bytes(b"interface = 'timer_sync'\n")
        members = {"Byte": self.member("Byte", "接口咨询"),
                   "Nova": self.member("Byte", "接口资料", required_tools=("read_file",))}
        now = [0]
        q = self.start(members,manual=True,clock=lambda:now[0])
        self.bind()
        q.submit("A","group","Byte","向 Nova 询问计时接口名称，等回信后回复林一。",root=self.root,
                 wait_for_reply="Nova",filename="timer.py")
        owner = q.claim("Byte")
        with ExitStack() as stack:
            lease = manager.request(owner["id"],[self.root/"timer.py"],group="group",task="A").wait()
            stack.callback(manager.release,lease,owner["id"])
            q.execute(owner)
            self.assertEqual(self.t.state("A"),"waiting_reply",self.errors())
            child = q.delegate(owner["id"],"B",filename="timer.py")
            api = manager.request(child,[self.root/"api.py"],group="group",task="B").wait()
            stack.callback(manager.release,api,child)
            q.execute(q.claim("Nova"))
            self.assertEqual(self.t.state("B"),"waiting_lock",self.errors())
            self.t.submit("C","Byte","独立任务，简单问候林一。")
            q.execute(q.claim("Byte"))
            self.assertEqual(self.t.state("C"),"done")
            def notices():
                return [e["message"] for e in self.t.events() if e["type"]=="blocked"]
            now[0]=9
            self.assertIsNone(q.claim("Nova"))
            self.assertFalse(notices())
            now[0]=10
            for _ in range(2):
                self.assertIsNone(q.claim("Nova"))
            self.assertEqual(len(notices()),1)
            for word in ("A","B","timer.py"):
                self.assertIn(word,notices()[0])
            self.assertEqual([self.t.state(k) for k in ("A","B")],["waiting_reply","waiting_lock"])
            self.assertTrue(manager.blocking_paths(child,owner["id"]))
        resumed = q.claim("Nova")
        self.assertIsNotNone(resumed, (self.t.state("B"), self.errors()))
        self.assertEqual(resumed["id"], child)
        q.execute(resumed)
        self.assertEqual((self.t.state("B"), self.t.state("A")), ("done", "queued"), self.errors())
        answer, = [e for e in self.t.events() if e.get("child") == "B" and e["type"] == "message"]
        self.assertEqual((answer["agent"], answer["task_id"], answer["run_id"]), ("Nova", "A", owner["id"]))
        self.assertIn("timer_sync", answer["text"])
        parent = q.claim("Byte")
        self.assertIsNotNone(parent, (self.t.state("A"), self.errors()))
        self.assertEqual((parent["id"], parent["trigger_seq"]), (owner["id"], answer["seq"]))
        q.execute(parent)
        self.assertEqual([self.t.state(k) for k in ("A","B")],["done","done"],self.errors())
        self.assertIsNone(q.active())
        self.assertEqual((self.root/"timer.py").read_bytes(),b"interface = 'timer_sync'\n")
