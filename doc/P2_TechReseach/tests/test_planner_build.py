import sqlite3
import unittest

from orbit import dag
from orbit.planning.build import build_plan
from orbit.planning.decompose import Step, decompose


class BuildPlanTests(unittest.TestCase):
    goal = "修复计时误差并测试。\n保留现有接口。"
    steps = [
        Step("s1", "inspect", "检查计时逻辑"),
        Step("s2", "analyze", "分析兼容性风险"),
        Step("s3", "edit", "修正计时误差", ("s1",)),
        Step("s4", "test", "验证计时精度", ("s3",)),
    ]
    owners = {"s4": "qa", "s3": "dev-1", "s2": "乙", "s1": "dev-1"}

    def test_nodes_retain_context_and_only_join_terminals(self):
        nodes = build_plan(self.goal, self.steps, self.owners, leader="主控")
        self.assertEqual([n["node_id"] for n in nodes], ["s1", "s2", "s3", "s4", "summary"])
        self.assertEqual([n["agent_id"] for n in nodes], ["dev-1", "乙", "dev-1", "qa", "主控"])
        self.assertEqual([n["depends_on"] for n in nodes], [[], [], ["s1"], ["s3"], ["s2", "s4"]])
        for node in nodes:
            self.assertEqual(set(node), {"node_id", "agent_id", "prompt", "depends_on"})
            self.assertIn(self.goal, node["prompt"])
            self.assertIn("直接返回", node["prompt"])
        for step, node in zip(self.steps, nodes):
            self.assertIn(step.prompt, node["prompt"])
        self.assertIn("read_file", nodes[0]["prompt"])
        self.assertIn("read_file → edit_file", nodes[2]["prompt"])
        self.assertIn("run_tests", nodes[3]["prompt"])
        for node in (nodes[1], nodes[-1]):
            self.assertIn("不要调用工具", node["prompt"])

    def test_decomposed_parallel_steps_keep_one_copy_of_the_goal(self):
        goal = "检查计时逻辑，同时分析兼容性，然后运行测试"
        steps = decompose(goal)
        owners = {"s1": "甲", "s2": "乙", "s3": "qa"}
        nodes = build_plan(goal, steps, owners, leader="主控")
        self.assertEqual(nodes[2]["depends_on"], ["s1", "s2"])
        self.assertEqual(nodes[-1]["depends_on"], ["s3"])
        for node in nodes:
            self.assertEqual(node["prompt"].count(goal), 1)

    def test_dag_rolls_forward_through_repair_and_summary(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        dag.prepare(db)
        nodes = build_plan(self.goal, self.steps, self.owners, leader="主控")
        dag.create(db, "plan", nodes, owner="主控")

        def finish(key, result):
            node = dag.claim(db, "plan", key)
            self.assertIsNotNone(node, key)
            self.assertTrue(dag.complete(db, node["attempt_id"], result))
            return node["inputs"]

        self.assertEqual([n["node_id"] for n in dag.ready(db, "plan")], ["s1", "s2"])
        finish("s1", "原因")
        self.assertEqual(finish("s3", "v1"), {"s1": "原因"})
        test = dag.claim(db, "plan", "s4")
        repair = dict(node_id="repair-s4-1", agent_id="dev-1", prompt="修复测试失败")
        dag.wait_for(db, test["attempt_id"], "fix", [repair])
        self.assertIsNone(dag.claim(db, "plan", "s4"))
        finish("repair-s4-1", "v2")
        self.assertEqual(finish("s4", "通过"), {"s3": "v1", "repair-s4-1": "v2"})
        self.assertIsNone(dag.claim(db, "plan", "summary"))
        finish("s2", "兼容")
        self.assertEqual(finish("summary", "完成"), {"s2": "兼容", "s4": "通过"})
        self.assertEqual(dag.describe(db, "plan")["state"], "done")

    def test_step_count_excludes_summary(self):
        for count in (0, 12, 13):
            steps = [Step(f"s{i}", "analyze", "分析") for i in range(1, count + 1)]
            owners = {s.key: "乙" for s in steps}
            if count == 12:
                nodes = build_plan(self.goal, steps, owners, leader="甲")
                self.assertEqual(nodes[-1]["depends_on"], list(owners))
            else:
                with self.assertRaises(ValueError):
                    build_plan(self.goal, steps, owners, leader="甲")

    def test_rejects_invalid_steps_and_dependencies(self):
        first, second = self.steps[:2]
        for steps in (
            [first, first], [second, first], [Step("summary", "analyze", "分析")],
            [Step("repair-s1-1", "edit", "修复")], [Step("s01", "test", "测试")],
            [Step("s1", "summary", "汇总")], [Step("s1", "other", "未知")],
            [Step("s1", "test", " ")], [Step("s1", "test", "测试", ("missing",))],
            [Step("s1", "test", "测试", ("s1",))],
            [first, Step("s2", "edit", "编辑", ("s1", "s1"))],
            [Step("s1", "edit", "编辑", ("s2",)), Step("s2", "test", "测试", ("s1",))],
        ):
            owners = {f"s{i}": "乙" for i in range(1, len(steps) + 1)}
            with self.subTest(steps=steps), self.assertRaises(ValueError):
                build_plan(self.goal, steps, owners, leader="甲")

    def test_rejects_invalid_goal_or_assignments(self):
        steps = self.steps[:1]
        for owners in (None, {}, {"s2": "乙"}, {"s1": "乙", "summary": "甲"},
                       {"s1": ""}, {"s1": "  "}, {"s1": "@乙"}, {"s1": None}):
            with self.subTest(owners=owners), self.assertRaises(ValueError):
                build_plan(self.goal, steps, owners, leader="甲")
        for goal, leader in ((" ", "甲"), (None, "甲"), (self.goal, " "), (self.goal, None)):
            with self.subTest(goal=goal, leader=leader), self.assertRaises(ValueError):
                build_plan(goal, steps, {"s1": "乙"}, leader=leader)
