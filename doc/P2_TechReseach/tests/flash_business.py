"""Opt-in P2 integration run. ORBIT_LIVE=1 python -m unittest tests.flash_business

The host reviews only the disposable plan, file and deliverable. All agent
decisions go through the saved Flash profile and the normal Pi bridge.
"""
import json
from pathlib import Path
from uuid import uuid4

from orbit import dag, memory
from orbit.engineering import FILE, revision, run_snapshot
from orbit.registry import load_registry
from tests.flash_audit import FlashCase


CAPS = {"BIZ-001": 7, "BIZ-002": 11}
GOAL = "修复番茄钟延长时长使其符合项目约定同时分析各计时状态的验收边界然后运行测试"
ROOM, PLAN = "group", "timer-fix"
ROSTER = Path(__file__).resolve().parents[1] / "agents.json"


class BusinessFlashTests(FlashCase):
    def prepare_plan(self):
        self.ticket = "TP-" + uuid4().hex[:6].upper()
        self.path = self.root / FILE
        self.path.write_bytes(self.source.replace("300", "60").encode())
        before = run_snapshot(self.root, FILE)
        self.assertEqual(before["exit_code"], 1)
        self.assertIn("FAILED (failures=2)", before["output"])
        self.original = before["revision"]

        q = self.start(registry=load_registry(ROSTER), manual=True, global_limit=1)
        config = json.loads(ROSTER.read_text(encoding="utf-8-sig"))
        agents = {agent["id"]: agent for agent in config["agents"]}
        agents["Atlas"]["mode"] = "Plan"
        agents["Atlas"]["dispatch_members"].append("Iris")
        agents["Atlas"]["prompt"] += " 最终报告须列出群记忆中的工单号、延长时长和实际验证范围。"
        agents["Byte"].update(access={"write": "ask"}, read_group_memory=False)
        agents["Pico"]["read_group_memory"] = False
        config["agents"].append(dict(id="Iris", role="需求分析", read_group_memory=False,
                                     read_project_memory=False))
        path = self.root / "roster.json"
        path.write_text(json.dumps(config), encoding="utf8")
        q.reload_agents(path)
        with q.tx() as db:
            memory.put(db, self.root, "番茄钟延长时长",
                       "每次延长 5 分钟。运行时剩余时间与截止时间同步增加，暂停只增加剩余时间，待机不变。")
            memory.put(db, self.root, "当前工单号", self.ticket, thread=ROOM)

        options = dict(leader="Atlas", root=self.root, filenames=[FILE],
                       budget=CAPS["BIZ-001"], max_repairs=0)
        preview = q.planner.preview(ROOM, GOAL, **options)
        self.assertEqual([(n["agent_id"], n["depends_on"]) for n in preview["nodes"]],
                         [("Byte", []), ("Iris", []), ("Pico", ["s1", "s2"]), ("Atlas", ["s3"])])
        q.planner.submit(PLAN, ROOM, GOAL, **options)
        plan, = q.human.pending(ROOM)
        self.assertEqual((plan["kind"], plan["plan_id"], plan["nodes"]),
                         ("plan", PLAN, preview["nodes"]))
        self.assertIsNone(q.active())
        q.human.decide(ROOM, plan["id"], "approve")
        tool, = q.human.pending(ROOM)
        self.assertEqual((tool["kind"], tool["agent"], tool["tools"], tool["path"]),
                         ("tool", "Byte", ["edit_file"], FILE))
        self.assertFalse(self.calls)
        self.t.say("baseline 2/4 passed, plan approved, write pending", self.ticket)
        return tool

    def test_biz_001_timer_repair(self):
        tool = self.prepare_plan()
        q = self.q
        q.start()
        self.t.drain()
        self.assertFalse(self.errors(), self.errors())
        self.assertEqual([c["agent"] for c in self.calls], ["Iris"])
        self.assertFalse(self.calls[0].get("memory"))
        self.assertEqual(revision(self.path.read_bytes()), self.original)
        self.assertEqual(q.human.pending(ROOM), [tool])
        self.t.say("Iris completed while Byte waited. Approving the scoped edit.")
        q.human.decide(ROOM, tool["id"], "approve")
        self.t.drain()
        self.t.trace()
        self.assertFalse(self.errors(), self.errors())
        graph = q.collaboration.describe(PLAN)["graph"]
        self.assertEqual(graph["state"], "done")
        nodes = {n["node_id"]: n for n in graph["nodes"]}
        self.assertEqual(set(nodes["s3"]["inputs"]), {"s1", "s2"})
        self.assertEqual([c["agent"] for c in self.calls],
                         ["Iris", "Byte", "Byte", "Byte", "Pico", "Pico", "Atlas"])
        self.assertEqual(self.meter.peak, 1)
        for call in self.calls[1:-1]:
            self.assertEqual(set(call["memory"]), {"project"})
            self.assertIn("5 分钟", call["memory"]["project"][0]["text"])
        self.assertEqual(self.calls[-1]["memory"]["group"][0]["text"], self.ticket)
        self.assertIn(self.ticket, nodes["summary"]["result"])

        after = revision(self.path.read_bytes())
        self.assertNotEqual(after, self.original)
        report, = [e for e in self.store.events(ROOM) if e.get("source") == "run_tests"]
        self.assertEqual((report["exit_code"], report["revision"]), (0, after))
        self.assertIn("Ran 4 tests", report["output"])
        self.assertEqual(nodes["s1"]["result"]["revision"], after)
        draft = q.acceptance.submit(ROOM, PLAN)
        proof, = draft["evidence"]
        self.assertEqual((draft["state"], proof["path"], proof["revision"]), ("pending", FILE, after))
        signed = q.acceptance.decide(ROOM, draft["id"], "approve")
        self.assertEqual((signed["version"], signed["state"]), (1, "accepted"))
        self.assertFalse(q.human.pending(ROOM) or q.acceptance.pending(ROOM) or q.active())
        self.t.say("suite 4/4 passed, accepted v1", self.original, "->", after, "pending=0")

    def test_biz_002_failed_regression(self):
        # Two independent defects. No fixture writes after admission, and the
        # same built-in pet_suite.py evaluates every version.
        path = self.root / FILE
        path.write_bytes(self.source.replace("self.extend()", "pass").replace("300", "60").encode())
        baseline = run_snapshot(self.root, FILE)
        self.assertIn("FAILED (failures=3)", baseline["output"])
        config = json.loads(ROSTER.read_text(encoding="utf-8-sig"))
        agents = {a["id"]: a for a in config["agents"]}
        agents["Atlas"]["mode"] = "Plan"
        agents["Byte"]["access"] = {"write": "ask"}
        roster = self.root / "roster.json"
        roster.write_text(json.dumps(config), encoding="utf8")
        q = self.start(registry=load_registry(roster), global_limit=1)
        with q.tx() as db:
            memory.put(db, self.root, "番茄钟延长功能验收约定",
                       "每次延长 5 分钟。运行时剩余时间与截止时间同步增加，暂停只增加剩余时间，待机不变。")
            memory.put(db, self.root, "当前工单", "菜单恢复与延长功能回归", thread=ROOM)

        goal = "修复右键菜单绑定以调用现有延长功能然后运行测试"
        q.planner.submit(PLAN, ROOM, goal, leader="Atlas", root=self.root, filename=FILE,
                         budget=CAPS["BIZ-002"], max_repairs=1)
        plan, = q.human.pending(ROOM)
        self.assertEqual([(n["node_id"], n["agent_id"]) for n in plan["nodes"]],
                         [("s1", "Byte"), ("s2", "Pico"), ("summary", "Atlas")])
        q.human.revise(ROOM, plan["id"],
                       "首轮改动仅限 contextMenuEvent 的菜单绑定，保持现有计时实现不变。"
                       "若收到本地测试失败的返工任务，允许对照项目验收约定修复计时逻辑，保留菜单修复。")
        approved, = q.human.pending(ROOM)
        q.human.decide(ROOM, approved["id"], "approve")

        def allow_write(node):
            # One-shot authorizations, no direct enqueue or manual retest.
            ticket, = q.human.pending(ROOM)
            self.assertEqual((ticket["plan_id"], ticket["node_id"], ticket["agent"],
                              ticket["path"], ticket["tools"]), (PLAN, node, "Byte", FILE, ["edit_file"]))
            q.human.decide(ROOM, ticket["id"], "approve")
            self.t.drain()
            self.assertFalse(self.errors(), self.errors())

        self.addCleanup(self.t.trace)
        self.t.say("Baseline 1/4. Plan approved. Allowing initial menu edit.")
        allow_write("s1")
        events = self.store.events(ROOM)
        failed, = [e for e in events if e.get("source") == "run_tests"]
        self.assertEqual(failed["exit_code"], 1)
        self.assertIn("FAILED (failures=2)", failed["output"])
        for name in ("test_running", "test_paused"):
            self.assertIn("FAIL: " + name, failed["output"])
        replan, = [e for e in events if e["type"] == "replan"]
        self.assertEqual((replan["node_id"], replan["repair"], replan["revision"]),
                         ("s2", "repair-s2-1", failed["revision"]))
        self.assertEqual(revision(path.read_bytes()), failed["revision"])
        with self.assertRaises(ValueError):
            q.acceptance.submit(ROOM, PLAN)
        self.assertFalse(q.acceptance.history(ROOM, PLAN))
        self.assertEqual(len(self.calls), 5)
        self.t.say("2/4. Running and paused failed.", failed["revision"],
                   "Delivery blocked. Automatic repair scheduled:", replan["repair"])

        allow_write(replan["repair"])
        events = self.store.events(ROOM)
        first, passed = [e for e in events if e.get("source") == "run_tests"]
        self.assertEqual(first, failed)
        self.assertEqual(passed["exit_code"], 0)
        self.assertIn("Ran 4 tests", passed["output"])
        edits = [e for e in events if e.get("name") == "edit_file" and e["type"] == "engineering"]
        self.assertEqual([(e["previous"], e["revision"]) for e in edits],
                         [(baseline["revision"], failed["revision"]), (failed["revision"], passed["revision"])])
        self.assertEqual(len({baseline["revision"], failed["revision"], passed["revision"]}), 3)
        self.assertEqual(revision(path.read_bytes()), passed["revision"])
        self.assertEqual([c["agent"] for c in self.calls], (["Byte"] * 3 + ["Pico"] * 2) * 2 + ["Atlas"])
        self.assertEqual(self.meter.peak, 1)
        repair_context = self.calls[5]["history"][-1]["text"]
        self.assertIn("本地测试失败", repair_context)
        self.assertIn(failed["revision"], repair_context)
        self.assertIn("test_paused 实际 (83.5, None)，期望 (323.5, None)", repair_context)
        self.assertIn("test_running 实际 (83.5, 183.5)，期望 (323.5, 423.5)", repair_context)
        self.assertNotIn("Traceback", repair_context)
        self.t.say("Byte received both failed assertions, without traceback.")
        assignment, = [e for e in events if e["type"] == "assignment" and e["node_id"] == "summary"]
        facts = assignment["repair_facts"]
        final, = [e for e in events if e.get("summary_source")]
        report = q.collaboration.describe(PLAN)["graph"]
        summary, = [n["result"] for n in report["nodes"] if n["node_id"] == "summary"]
        self.assertEqual(final["text"], "@林一 " + summary)
        self.t.say("Summary source", final["summary_source"], summary)
        for line in facts:
            self.assertIn(line, self.calls[-1]["history"][-1]["text"])
            self.assertIn(line, summary)
        for fact in (failed["revision"], "test_paused", "test_running", "返工修改",
                     "contextMenuEvent", "extend", "复测通过", passed["revision"]):
            self.assertIn(fact, summary)
        self.assertNotIn("未改", summary)
        with q.tx() as db:
            attempts = dag.history(db, PLAN, "s2")
            self.assertEqual([a["state"] for a in attempts], ["suspended", "done"])
            self.assertIn(replan["repair"], attempts[-1]["inputs"])
            self.assertEqual(len(dag.history(db, PLAN, "summary")), 1)
        draft = q.acceptance.submit(ROOM, PLAN)
        self.assertEqual(draft["text"], summary)
        proof, = draft["evidence"]
        self.assertEqual((proof["revision"], proof["call_id"]), (passed["revision"], passed["call_id"]))
        signed = q.acceptance.decide(ROOM, draft["id"], "approve")
        self.assertEqual(signed["text"], summary)
        self.assertEqual((signed["state"], signed["version"]), ("accepted", 1))
        self.assertFalse(q.human.pending(ROOM) or q.acceptance.pending(ROOM) or q.active())
        self.t.say("Retest 4/4, accepted v1, pending=0", baseline["revision"],
                   "->", failed["revision"], "->", passed["revision"])
