"""R08. Use real SQLite transactions with scripted model outputs, no scheduler service."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock

from orbit import dag


def node(key, agent="Byte", deps=(), **options):
    return dict(node_id=key, agent_id=agent, prompt=f"执行 {key}",
                depends_on=deps if isinstance(deps, dict) else list(deps), **options)


def integration():
    return [node("S"), node("U", "Nova"), node("A", "Mika"), node("I", "Pico", "SUA")]


class GraphTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "dag.sqlite"
        self.db = self.enterContext(closing(self.connect()))
        self.db.execute("BEGIN IMMEDIATE")
        dag.prepare(self.db)
        self.model = Mock()

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def competing(self, first, second):
        """Two writers with the first write lock already held; no timing sleeps."""
        entered = Event()

        def other():
            with closing(self.connect()) as db, db:
                db.set_trace_callback(lambda sql: entered.set() if sql == "BEGIN IMMEDIATE" else None)
                db.execute("BEGIN IMMEDIATE")
                return second(db)

        self.db.commit()
        self.db.execute("BEGIN IMMEDIATE")
        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(other)
            try:
                self.assertTrue(entered.wait(5))
                first(self.db)
                self.assertTrue(self.db.in_transaction)
                self.db.commit()
            finally:
                self.db.rollback()
            try:
                return task.result(timeout=12)
            finally:
                self.db.execute("BEGIN IMMEDIATE")

    def create(self, nodes, graph="PET", **opts):
        return dag.create(self.db, graph, nodes, **opts)

    def view(self, graph="PET"):
        return dag.describe(self.db, graph)

    def nodes(self, graph="PET"):
        return {n["node_id"]: n for n in self.view(graph)["nodes"]}

    def ready(self, graph="PET"):
        return [n["node_id"] for n in dag.ready(self.db, graph)]

    def take(self, key, graph="PET"):
        job = dag.claim(self.db, graph, key)
        self.assertIsNotNone(job, f"{graph}/{key}")
        self.assertTrue(dag.valid(self.db, job["attempt_id"]))
        return job

    def run_id(self, key, graph="PET"):
        return self.take(key, graph)["attempt_id"]

    def done(self, key, result, graph="PET"):
        job = self.take(key, graph)
        self.model.return_value = result
        output = self.model(job["agent_id"], job["prompt"], job["inputs"])
        self.assertTrue(dag.complete(self.db, job["attempt_id"], output))
        return job["attempt_id"]

    def history(self, key, graph="PET"):
        return dag.history(self.db, graph, key)

    def test_dag_001_independent_assignments(self):
        self.create(integration())
        self.assertEqual(self.view()["owner"], "Atlas")
        self.assertEqual(self.ready(), list("SUA"))
        jobs = [self.take(k) for k in "SUA"]
        self.assertEqual([j["agent_id"] for j in jobs], ["Byte", "Nova", "Mika"])
        self.assertEqual(len({j["attempt_id"] for j in jobs}), 3)
        nodes = self.nodes()
        self.assertEqual([n["parent_id"] for n in nodes.values()], ["PET"] * 4)
        self.assertEqual(nodes["I"]["agent_id"], "Pico")
        self.assertEqual(nodes["I"]["state"], "waiting")
        self.assertIsNone(dag.claim(self.db, "PET", "I"))
        self.assertEqual(self.view()["state"], "waiting")

    def test_dag_002_lost_batch_receipt(self):
        specs = [node("S"), node("U", "Nova"), node("I", "Pico", "SU")]
        ids = self.create(specs, batch_id="P1")
        jobs = [self.run_id(k) for k in "SU"]
        self.db.commit()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for _ in range(2):
                self.assertEqual(dag.create(db, "PET", specs, batch_id="P1"), ids)
                self.assertEqual(dag.ready(db, "PET"), [])
            with self.assertRaisesRegex(ValueError, "P1"):
                dag.create(db, "PET", [node("X")], batch_id="P1")
        self.db.execute("BEGIN IMMEDIATE")
        self.assertEqual([n["depends_on"] for n in self.nodes().values()], [[], [], ["S", "U"]])
        self.assertEqual([a["attempt_id"] for k in "SU" for a in self.history(k)], jobs)

    def test_dag_003_validate_deliverables_before_waking(self):
        ops = ["start", "pause", "resume"]
        self.create([node("D", requires={"operations": ops}, retries=1),
                     node("S", deps="D", requires={"executable": True}), node("T", "Pico", "S")])
        draft = dict(version="v1", operations=ops[:2], message="完成")
        self.assertFalse(dag.complete(self.db, self.run_id("D"), draft))
        self.assertIn("resume", self.history("D")[0]["reason"])
        self.assertIn("resume", self.nodes()["D"]["reason"])
        self.assertEqual(self.ready(), ["D"])
        protocol = dict(version="v2", operations=ops)
        self.done("D", protocol)
        self.assertEqual(self.ready(), ["S"])
        project = dict(version="r7", executable=True)
        self.done("S", project)
        self.model.assert_called_with("Byte", "执行 S", {"D": protocol})
        self.assertEqual(self.take("T")["inputs"], {"S": project})

    def test_dag_004_new_pinned_dependency(self):
        self.create([node("S")], auto_seal=False)
        self.done("S", "r8")
        dag.add(self.db, "PET", "test", [node("T", "Pico", {"S": "r8"})])
        test = self.take("T")
        self.assertEqual((test["agent_id"], test["inputs"]), ("Pico", {"S": "r8"}))
        self.assertEqual(len(self.history("S")), 1)
        dag.add(self.db, "PET", "other", [node("X", "Pico", {"S": "r9"})])
        self.assertIn("r9", self.nodes()["X"]["reason"])

    def test_dag_004_boolean_cannot_substitute_for_version_or_review(self):
        self.create([node("S", requires={"reviews": [{"passed": True}]}, retries=1),
                     node("T", "Pico", {"S": 1})])
        draft = {"reviews": [{"passed": 1}], "version": 1}
        self.assertFalse(dag.complete(self.db, self.run_id("S"), draft))
        self.done("S", {"reviews": [{"passed": True}], "version": True})
        self.assertEqual(self.nodes()["T"]["state"], "blocked")
        self.assertIsNone(dag.claim(self.db, "PET", "T"))

    def test_dag_005_same_agent_one_slot(self):
        self.create([node("S")])
        parent = self.run_id("S")
        dag.wait_for(self.db, parent, "clock", [node("C")])
        self.assertFalse(dag.valid(self.db, parent))
        self.assertEqual(self.history("S")[0]["state"], "suspended")
        self.assertEqual(self.ready(), ["C"])
        self.assertFalse(any(n["state"] == "running" for n in self.nodes().values()))
        report = self.done("C", "monotonic OK")
        self.assertFalse(dag.complete(self.db, report, "duplicate"))
        self.assertEqual(self.ready(), ["S"])
        self.done("S", "r1")
        self.model.assert_called_with("Byte", "执行 S", {"C": "monotonic OK"})
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(len(self.history("S")), 2)

    def test_dag_006_concurrent_join_once(self):
        self.create(integration())
        self.done("A", "a")
        s, u = self.run_id("S"), self.run_id("U")

        def service(db):
            self.assertTrue(dag.complete(db, s, "s"))
            self.assertEqual(dag.ready(db, "PET"), [])

        self.assertTrue(self.competing(service, lambda db: dag.complete(db, u, "u")))
        self.assertFalse(dag.complete(self.db, u, "duplicate"))
        self.assertEqual(self.take("I")["inputs"], {"S": "s", "U": "u", "A": "a"})
        self.assertIsNone(dag.claim(self.db, "PET", "I"))
        self.assertEqual(len(self.history("I")), 1)

    def test_dag_007_first_valid_wins(self):
        self.create([node(k, a, maximum={"error": 1}, optional=True)
                     for k, a in [("B", "Byte"), ("N", "Nova")]] +
                    [node("I", deps="BN", quorum=1)])
        b = self.run_id("B")
        self.done("N", {"error": 0.5})
        job = self.take("I")
        self.assertEqual(job["inputs"], {"N": {"error": 0.5}})
        self.assertTrue(dag.complete(self.db, b, {"error": 0.1}))
        nodes = self.nodes()
        self.assertEqual([nodes[k]["result"]["error"] for k in "NB"], [0.5, 0.1])
        self.assertEqual(nodes["I"]["inputs"], job["inputs"])
        self.assertEqual(self.ready(), [])
        self.assertEqual(len(self.history("I")), 1)

    def test_dag_008_distinct_review_quorum(self):
        self.create([node(k, a, requires={"pass": True}, optional=True)
                     for k, a in zip("BNP", ["Byte", "Nova", "Pico"])] +
                    [node("pack", deps="BNP", quorum=2)])
        yes = {"pass": True}
        b = self.done("B", yes)
        for _ in range(2):
            self.assertFalse(dag.complete(self.db, b, yes))
        dissent = {"pass": False, "reason": "托盘缺图"}
        self.assertFalse(dag.complete(self.db, self.run_id("N"), dissent))
        self.assertEqual(self.ready(), ["P"])
        self.done("P", yes)
        self.assertEqual(self.take("pack")["inputs"], {"B": yes, "P": yes})
        self.assertEqual(self.nodes()["N"]["result"], dissent)
        self.assertEqual(self.ready(), [])

    def test_dag_008_mandatory_reviewer_inside_quorum(self):
        self.create([node(k, optional=True) for k in "BNP"] +
                    [node("pack", deps="BNP", quorum=2)])
        self.done("B", "byte")
        self.done("N", "nova")
        dag.depend(self.db, "PET", "pack", "P")
        self.assertIsNone(dag.claim(self.db, "PET", "pack"))
        self.done("P", "pico")
        self.assertEqual(self.take("pack")["inputs"], {"B": "byte", "N": "nova", "P": "pico"})

    def test_dag_009_conditional_repair_boundary(self):
        def plan(measurement):
            if measurement <= 1:
                return [node("I", "Pico")]
            return [node("F"), node("T", "Pico", "F", maximum={"error": 1}),
                    node("I", "Pico", "T")]

        for graph, error in [("ok", 1), ("fix", 1.01)]:
            self.create([node("M", "Pico")], graph, auto_seal=False)
            source = self.done("M", error, graph)
            dag.branch(self.db, source, "measure", plan)
        self.assertEqual(list(self.nodes("ok")), ["M", "I"])
        self.assertEqual(self.ready("ok"), ["I"])
        self.assertEqual(self.ready("fix"), ["F"])
        self.done("F", "r2", "fix")
        self.model.assert_called_with("Byte", "执行 F", {"M": 1.01})
        self.assertEqual(self.ready("fix"), ["T"])
        self.done("T", {"error": 0.8}, "fix")
        self.assertEqual(self.ready("fix"), ["I"])
        old = self.run_id("I", "fix")
        dag.revise(self.db, "fix", "M", "校准测量")
        self.assertFalse(dag.valid(self.db, old))
        updated = self.done("M", 1, "fix")
        self.assertEqual(self.ready("fix"), [])
        self.assertTrue(all(self.nodes("fix")[k]["retired"] for k in "FTI"))
        with self.assertRaisesRegex(ValueError, "过期"):
            dag.branch(self.db, source, "stale", [node("unused")])
        dag.branch(self.db, updated, "new", [node("I2", "Pico")])
        self.assertEqual(self.ready("fix"), ["I2"])
        self.done("I2", "ok", "fix")
        dag.seal(self.db, "fix")
        self.assertEqual(self.view("fix")["state"], "done")

    def test_dag_010_diagnosis_routes_to_one_member(self):
        owners = {"服务接口异常": "Byte", "托盘事件失效": "Nova", "素材透明通道错误": "Mika"}
        for graph, owner in owners.items():
            self.create([node("I", "Pico")], graph, auto_seal=False)
            report = dict(problem=graph, version="r6")
            source = self.done("I", report, graph)
            dag.branch(self.db, source, "route", lambda r: [node("F", owners[r["problem"]])])
            self.assertEqual(list(self.nodes(graph)), ["I", "F"])
            job = self.take("F", graph)
            self.assertEqual((job["agent_id"], job["parent_id"]), (owner, graph))
            self.assertEqual(job["inputs"], {"I": report})
            self.assertEqual(job["sources"], {"I": source})

    def test_dag_011_unknown_then_triage(self):
        self.create([node("I", "Pico")], auto_seal=False)
        report = {"kind": "unknown", "log": "trace #3"}
        source = self.done("I", report)
        owners = {"service": "Byte", "ui": "Nova"}
        dag.branch(self.db, source, "unknown", lambda r: [node("D", owners.get(r["kind"], "Atlas"))])
        self.assertEqual(self.ready(), ["D"])
        self.assertEqual(self.view()["state"], "waiting")
        triage = self.done("D", "时钟单位不符")
        self.model.assert_called_with("Atlas", "执行 D", {"I": report})
        dag.branch(self.db, triage, "locate", [node("F", "Byte", "I")])
        job = self.take("F")
        self.assertEqual(job["agent_id"], "Byte")
        self.assertEqual(job["inputs"], {"I": report, "D": "时钟单位不符"})
        self.assertEqual(job["sources"]["I"], source)

    def test_dag_012_extend_running_chain(self):
        self.create([node("U", "Nova"), node("I", "Pico", "U"), node("A", "Mika")])
        self.done("A", "art")
        u = self.run_id("U")
        dag.wait_for(self.db, u, "protocol", [node("P")])
        self.assertFalse(dag.complete(self.db, u, "old"))
        self.assertEqual(self.ready(), ["P"])
        self.assertEqual(self.nodes()["P"]["parent_id"], "U")
        self.done("P", "resume v2")
        self.assertEqual(self.ready(), ["U"])
        self.done("U", "client")
        self.model.assert_called_with("Nova", "执行 U", {"P": "resume v2"})
        self.assertEqual(self.nodes()["U"]["parent_id"], "PET")
        self.assertEqual(self.take("I")["inputs"], {"U": "client"})
        self.assertEqual(len(self.history("A")), 1)
        self.assertEqual(self.ready(), [])

    def test_dag_013_delivery_serializes_extension(self):
        for graph in ("add-first", "finish-first"):
            self.create([node("S")], graph)
            s = self.run_id("S", graph)

            def extend(db):
                return dag.add(db, graph, "compat", [node("C", "Pico")])

            def finish(db):
                return dag.complete(db, s, "r1")

            if graph == "add-first":
                self.assertTrue(self.competing(extend, finish))
                self.assertEqual(self.view(graph)["pending"], ["C"])
                self.assertEqual(self.view(graph)["state"], "waiting")
                self.done("C", "ok", graph)
            else:
                with self.assertRaisesRegex(ValueError, "封版"):
                    self.competing(finish, extend)
                self.assertEqual(list(self.nodes(graph)), ["S"])
            self.assertEqual(self.view(graph)["state"], "done")

    def test_dag_014_reject_cycles_without_partial_changes(self):
        self.create([node("S"), node("U", "Nova", "S"), node("I", "Pico", "U")])
        before = self.nodes()
        for key, dep, path in [("U", "U", "U"), ("S", "I", "SUI")]:
            with self.assertRaisesRegex(ValueError, "循环") as caught:
                dag.depend(self.db, "PET", key, dep)
            for part in path:
                self.assertIn(part, str(caught.exception))
            self.assertEqual(self.nodes(), before)
        self.assertEqual(self.ready(), ["S"])
        s = self.run_id("S")
        with self.assertRaisesRegex(ValueError, "循环"):
            dag.wait_for(self.db, s, "cycle", [node("C"), node("P", deps="I")])
        self.assertTrue(dag.valid(self.db, s))
        self.assertEqual(list(self.nodes()), list("SUI"))

    def test_dag_015_concurrent_opposite_edges(self):
        self.create([node("S"), node("U", "Nova")])
        with self.assertRaisesRegex(ValueError, "循环"):
            self.competing(lambda db: dag.depend(db, "PET", "S", "U"),
                           lambda db: dag.depend(db, "PET", "U", "S"))
        self.assertEqual(self.ready(), ["U"])
        self.done("U", "r1")
        self.assertEqual(self.take("S")["inputs"], {"U": "r1"})

    def test_dag_016_failure_blocks_only_consumers(self):
        self.create(integration()[:3] + [node("I", "Pico", "SU")])
        self.assertTrue(dag.fail(self.db, self.run_id("S"), "缺少时钟"))
        self.assertEqual(self.ready(), ["U", "A"])
        self.done("U", "ui")
        self.done("A", "art")
        nodes = self.nodes()
        self.assertEqual([nodes[k]["result"] for k in "UA"], ["ui", "art"])
        self.assertEqual(nodes["I"]["state"], "blocked")
        self.assertIn("S: 缺少时钟", nodes["I"]["reason"])
        self.assertEqual(self.view()["blockers"]["S"], "缺少时钟")
        self.assertEqual(self.view()["state"], "blocked")
        self.assertEqual(self.history("I"), [])

    def test_dag_017_verified_fallback_keeps_failure(self):
        self.create([node("S"), node("U", "Nova"), node("T", "Pico", "SU"),
                     node("A", "Mika", optional=True, fallback="static"),
                     node("static", "Mika", requires={"loaded": True}, retries=1)])
        dag.fail(self.db, self.run_id("A"), "动画生成失败")
        for k in "SUT":
            self.done(k, "ok")
        self.assertFalse(dag.complete(self.db, self.run_id("static"), {"loaded": False}))
        self.assertEqual(self.view()["state"], "waiting")
        potato = {"version": "potato-v4.png", "loaded": True}
        self.done("static", potato)
        self.assertEqual(self.view()["state"], "done")
        self.assertEqual(self.view()["degraded"]["A"],
                         dict(reason="动画生成失败", fallback="static", result=potato))
        self.assertEqual([a["state"] for a in self.history("A")], ["failed"])

    def test_dag_017_retired_fallback_cannot_certify_delivery(self):
        self.create([node("M")], auto_seal=False)
        decision = self.done("M", "use static")
        dag.branch(self.db, decision, "path", [node("static", requires={"loaded": True})])
        dag.add(self.db, "PET", "art", [node("A", optional=True, fallback="static")])
        self.done("static", {"loaded": True})
        dag.fail(self.db, self.run_id("A"), "动画生成失败")
        self.assertEqual(self.view()["state"], "review")
        dag.revise(self.db, "PET", "M", "更换素材方案")
        self.done("M", "no static")
        self.assertTrue(self.nodes()["static"]["retired"])
        with self.assertRaises(ValueError):
            dag.seal(self.db, "PET")
        self.assertIn("static", self.view()["blockers"]["A"])

    def test_dag_018_retry_same_task_fresh_attempt(self):
        self.create([node("S"), node("T", "Pico", "S", retries=1), node("I", deps="T")])
        self.done("S", "r8")
        r1 = self.run_id("T")
        dag.fail(self.db, r1, "环境不可用")
        self.assertEqual(self.ready(), ["T"])
        r2 = self.done("T", "ok")
        self.assertNotEqual(r1, r2)
        self.assertEqual([(a["node_id"], a["state"], a["inputs"]) for a in self.history("T")],
                         [("T", "failed", {"S": "r8"}), ("T", "done", {"S": "r8"})])
        self.assertEqual(self.take("I")["sources"], {"T": r2})
        self.assertEqual(self.ready(), [])

    def test_dag_019_late_timeout_receipt(self):
        self.create([node("T", "Pico", retries=1), node("pack", deps="T")])
        r1 = self.run_id("T")
        dag.fail(self.db, r1, "timeout")
        r2 = self.run_id("T")
        dag.fail(self.db, r2, "暂停逻辑错误")
        self.assertFalse(dag.complete(self.db, r1, "passed"))
        self.assertEqual(self.history("T")[0]["receipts"][-1]["accepted"], 0)
        current = self.nodes()["T"]
        self.assertEqual((current["attempt_id"], current["state"], current["reason"]),
                         (r2, "failed", "暂停逻辑错误"))
        self.assertEqual(self.ready(), [])

    def test_dag_020_targeted_rework_preserves_other_artifacts(self):
        self.create(integration())
        for k, version in zip("SUA", ("r1", "ui7", "art3")):
            self.done(k, version)
        first = self.run_id("I")
        dag.fail(self.db, first, "服务时间单位错误")
        self.assertEqual(dag.revise(self.db, "PET", "S", "BUG-44"), {"S", "I"})
        self.assertEqual(self.ready(), ["S"])
        self.done("S", "r2")
        self.assertEqual(self.view()["state"], "waiting")
        self.done("I", "pass")
        first, second = self.history("I")
        self.assertEqual(first["reason"], "服务时间单位错误")
        self.assertEqual(first["receipts"][-1]["detail"], second["issue"])
        self.assertEqual(second["issue"], "BUG-44")
        self.assertEqual(second["inputs"], {"S": "r2", "U": "ui7", "A": "art3"})
        self.assertEqual([len(self.history(k)) for k in "UA"], [1, 1])
        self.assertEqual(self.view()["state"], "done")

    def test_dag_021_transitive_invalidation_until_manual_seal(self):
        self.create([node("D"), node("S"), node("U", "Nova", "D"), node("A", "Mika"),
                     node("I", "Pico", "US")], auto_seal=False)
        for key in "DSUAI":
            self.done(key, "v1")
        self.assertEqual(self.view()["state"], "review")
        self.assertEqual(dag.revise(self.db, "PET", "D", "breaking v2"), set("DUI"))
        self.done("D", "v2")
        self.assertEqual(self.ready(), ["U"])
        for key in "UI":
            self.assertFalse(self.history(key)[0]["current"])
            self.assertEqual(self.history(key)[0]["result"], "v1")
            self.assertIsNone(self.nodes()[key]["result"])
        self.assertEqual(self.nodes()["U"]["inputs"], {"D": "v2"})
        self.done("U", "ui-v2")
        with self.assertRaises(ValueError):
            dag.seal(self.db, "PET")
        self.assertEqual(self.nodes()["I"]["inputs"], {"U": "ui-v2", "S": "v1"})
        self.done("I", "pass-v2")
        dag.seal(self.db, "PET")
        self.assertEqual(self.view()["state"], "done")
        self.assertEqual(len(self.history("A")), 1)

    def test_dag_021_revise_consumed_inputs_while_suspended(self):
        self.create([node("S"), node("T", deps="S", retries=1), node("U", deps="S")])
        self.done("S", "r10")
        dag.fail(self.db, self.run_id("T"), "timeout")
        dag.wait_for(self.db, self.run_id("T"), "compat", [node("C")])
        # T consumed r10 before suspending. U was ready but never claimed.
        self.assertEqual(dag.revise(self.db, "PET", "S", "target r11"), {"S", "T"})
        self.assertEqual(self.history("T")[-1]["receipts"][-1]["detail"], "target r11")
        self.done("C", "compatible")
        self.done("S", "r11")
        job = self.take("T")
        self.assertEqual((job["revision"], job["remaining"], job["issue"]), (2, 1, "target r11"))
        self.assertEqual(job["inputs"], {"S": "r11", "C": "compatible"})
        self.assertEqual(self.take("U")["revision"], 1)

    def test_dag_022_stale_success_bound_to_snapshot(self):
        self.create([node("S"), node("T", "Pico", "S", requires={"tests": ["pause", "resume"]}),
                     node("publish", "Atlas", "T")])
        self.done("S", "r10")
        old = self.run_id("T")
        dag.revise(self.db, "PET", "S", "target r11")
        self.assertFalse(dag.valid(self.db, old))
        self.done("S", "r11")
        passed = {"tests": ["pause", "resume"]}
        self.assertFalse(dag.complete(self.db, old, passed))
        report = self.history("T")[0]
        self.assertEqual(report["inputs"], {"S": "r10"})
        self.assertEqual(report["receipts"][-1]["detail"], passed)
        self.assertEqual(report["state"], "superseded")
        self.assertEqual(self.ready(), ["T"])
        self.assertEqual(self.take("T")["inputs"], {"S": "r11"})
        self.assertEqual(self.nodes()["publish"]["state"], "waiting")

    def test_dag_023_cancel_one_consumer(self):
        self.create([node("D"), node("U", "Nova", "D"), node("T", "Pico", "D")])
        self.assertTrue(dag.cancel(self.db, "PET", "U"))
        self.done("D", "protocol")
        self.assertEqual(self.ready(), ["T"])
        self.assertEqual(self.take("T")["inputs"], {"D": "protocol"})
        self.assertEqual(self.nodes()["U"]["state"], "cancelled")
        self.assertEqual(self.history("U"), [])
        self.assertEqual(self.ready(), [])
        t = self.history("T")[0]["attempt_id"]
        self.assertTrue(dag.cancel_attempt(self.db, t, "用户撤回"))
        self.assertFalse(dag.valid(self.db, t))
        self.assertEqual(self.nodes()["T"]["reason"], "用户撤回")

    def test_dag_023_cancelled_consumer_retains_its_snapshot(self):
        self.create([node("S"), node("T", "Pico", "S")])
        source = self.done("S", "r10")
        attempt = self.run_id("T")
        dag.cancel(self.db, "PET", "T")
        dag.revise(self.db, "PET", "S", "target r11")
        self.done("S", "r11")
        self.assertFalse(dag.complete(self.db, attempt, "r10 passed"))
        test = self.nodes()["T"]
        self.assertEqual(test["sources"], {"S": source})
        self.assertEqual(test["inputs"], {"S": "r10"})
        self.assertEqual(test["inputs"], self.history("T")[0]["inputs"])

    def test_dag_024_cancel_fences_queued_and_running(self):
        self.create([node("S"), node("U", "Nova"), node("I", "Pico", "SU")])
        s, queued = self.run_id("S"), self.run_id("U")
        self.assertTrue(dag.progress(self.db, s, "已写服务"))
        self.assertTrue(dag.cancel(self.db, "PET"))
        self.assertFalse(dag.valid(self.db, queued))
        self.assertFalse(dag.valid(self.db, s))
        self.assertFalse(dag.complete(self.db, s, "成功 @Pico 开始集成"))
        self.assertFalse(dag.cancel_attempt(self.db, queued))
        with self.assertRaises(ValueError):
            dag.branch(self.db, s, "late", [node("new", "Pico")])
        self.assertEqual(self.view()["state"], "cancelled")
        self.assertEqual(self.ready(), [])
        self.assertEqual(self.history("I"), [])
        self.assertEqual([(r["detail"], r["accepted"]) for r in self.history("S")[0]["receipts"]],
                         [("已写服务", 1), ("成功 @Pico 开始集成", 0)])

    def test_dag_025_progress_run_is_not_project_delivery(self):
        self.create([node("S"), node("reply", "Atlas", "S"), node("T", "Pico", "S")])
        self.done("S", "implementation")
        message = "实现已完成，正在等验收"
        reply = self.run_id("reply")
        dag.progress(self.db, reply, {"to": "林一", "text": message})
        self.assertTrue(dag.complete(self.db, reply, message))
        self.assertEqual(self.view()["pending"], ["T"])
        self.assertEqual(self.view()["state"], "waiting")
        self.assertEqual(self.history("T"), [])
        dag.fail(self.db, self.run_id("T"), "暂停缺陷")
        self.assertEqual(self.history("T")[0]["graph_id"], "PET")
        self.assertEqual(self.view()["blockers"], {"T": "暂停缺陷"})
        self.assertEqual(self.view()["state"], "blocked")
        with self.assertRaises(ValueError):
            dag.seal(self.db, "PET")

    def test_dag_026_only_wake_immediate_waiter(self):
        self.create([node("summary", "Atlas", "SU"), node("S"), node("U", "Nova")])
        u = self.run_id("U")
        dag.wait_for(self.db, self.run_id("S"), "parts", [node("C"), node("P")])
        self.done("C", "core")
        self.assertEqual(self.ready(), ["P"])
        self.done("P", "storage")
        self.assertEqual(self.ready(), ["S"])
        self.done("S", "service")
        self.model.assert_called_with("Byte", "执行 S", {"C": "core", "P": "storage"})
        self.assertEqual(self.ready(), [])
        self.assertTrue(dag.complete(self.db, u, "ui"))
        self.assertFalse(dag.complete(self.db, u, "duplicate"))
        self.assertEqual(self.ready(), ["summary"])
        self.done("summary", "release")
        self.model.assert_called_with("Atlas", "执行 summary", {"S": "service", "U": "ui"})
        self.assertEqual(len(self.history("summary")), 1)
        self.assertEqual({k: n["result"] for k, n in self.nodes().items()},
                         dict(C="core", P="storage", S="service", U="ui", summary="release"))
        self.assertEqual(self.view()["state"], "done")

    def test_dag_027_crash_after_last_commit(self):
        self.create([node("S"), node("U", "Nova"), node("I", "Pico", "SU")])
        self.done("S", "service")
        u = self.run_id("U")
        self.db.commit()
        self.db.execute("BEGIN IMMEDIATE")
        self.assertTrue(dag.complete(self.db, u, "uncommitted"))
        discarded = self.run_id("I")
        self.db.rollback()
        self.assertFalse(dag.valid(self.db, discarded))
        self.assertTrue(dag.valid(self.db, u))
        script = """
import os, sqlite3, sys
from orbit import dag
db = sqlite3.connect(sys.argv[1])
db.row_factory = sqlite3.Row
db.execute("BEGIN IMMEDIATE")
if not dag.complete(db, sys.argv[2], "ui"):
    os._exit(41)
db.commit()
os._exit(42)
"""
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", script,
                               str(self.path), u], cwd=Path(__file__).resolve().parents[1], timeout=20)
        self.assertEqual(proc.returncode, 42)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            dag.prepare(db)
            self.assertFalse(dag.complete(db, u, "ui"))
            self.assertEqual([n["node_id"] for n in dag.ready(db, "PET")], ["I"])
            job = dag.claim(db, "PET", "I")
            self.assertEqual(job["inputs"], {"S": "service", "U": "ui"})
        self.db.execute("BEGIN IMMEDIATE")
        self.assertTrue(dag.valid(self.db, job["attempt_id"]))
        self.assertIsNone(dag.claim(self.db, "PET", "I"))
        self.assertTrue(dag.complete(self.db, job["attempt_id"], "integration"))
        self.assertEqual(self.view()["state"], "done")
        self.assertEqual([len(self.history(k)) for k in "UI"], [1, 1])

    def test_dag_028_graph_scoped_names(self):
        test = node("验收", "Pico", ["实现"])
        self.create([node("协议"), node("实现", "Byte", ["协议"]), test])
        self.create([node("实现"), test], "EXP")
        self.done("实现", "export", "EXP")
        self.assertEqual(self.ready("EXP"), ["验收"])
        self.done("验收", "export passed", "EXP")
        self.assertEqual(self.ready(), ["协议"])
        self.assertEqual(self.history("验收"), [])
        self.assertEqual(self.nodes()["验收"]["parent_id"], "PET")
        self.assertEqual(self.nodes()["验收"]["state"], "waiting")
        self.assertEqual(self.nodes("EXP")["验收"]["parent_id"], "EXP")
        self.assertEqual(self.nodes("EXP")["验收"]["result"], "export passed")
        self.assertEqual((self.view()["state"], self.view("EXP")["state"]), ("waiting", "done"))
