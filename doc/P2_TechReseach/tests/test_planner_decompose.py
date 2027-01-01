from dataclasses import FrozenInstanceError
import unittest

from orbit.planning.decompose import REQUIRED_TOOLS, Step, decompose


class DecomposeTests(unittest.TestCase):
    def test_step_contract(self):
        self.assertEqual(REQUIRED_TOOLS, {
            "analyze": (), "inspect": ("read_file",), "edit": ("read_file", "edit_file"),
            "test": ("run_tests",), "summary": (),
        })
        step = Step("s1", "inspect", "读取文件")
        self.assertEqual(step.after, ())
        with self.assertRaises(FrozenInstanceError):
            step.kind = "edit"

    def test_ordered_steps(self):
        for goal, kinds in (
            ("修复计时误差", ["edit"]),
            ("修复计时误差并运行测试", ["edit", "test"]),
            ("读取计时文件，然后修复误差并复测", ["inspect", "edit", "test"]),
            ("运行测试", ["test"]),
            ("分析计时逻辑", ["analyze"]),
            ("  请先检查计时实现，再修复计时不准的问题，最后跑单元测试。 ", ["inspect", "edit", "test"]),
            ("Read timer.py, then fix drift and run tests.", ["inspect", "edit", "test"]),
        ):
            with self.subTest(goal=goal):
                steps = decompose(goal)
                self.assertEqual(steps, decompose(goal))
                self.assertEqual([s.kind for s in steps], kinds)
                for i, step in enumerate(steps):
                    self.assertEqual(step.key, f"s{i + 1}")
                    self.assertEqual(step.after, (f"s{i}",) if i else ())
                    self.assertTrue(step.prompt.strip())

    def test_prompts_keep_context_and_separate_actions(self):
        read, edit, test = decompose("读取计时文件，然后修复误差并复测")
        self.assertIn("读取计时文件", read.prompt)
        self.assertNotIn("修复", read.prompt)
        self.assertIn("计时文件", edit.prompt)
        self.assertIn("修复误差", edit.prompt)
        self.assertNotIn("复测", edit.prompt)
        self.assertIn("复测", test.prompt)
        self.assertIn("误差", test.prompt)

    def test_parallel_steps_and_join(self):
        parallel = "检查计时实现，同时分析休眠风险"
        steps = decompose(parallel)
        self.assertEqual([(s.kind, s.after) for s in steps], [("inspect", ()), ("analyze", ())])
        self.assertNotIn("休眠风险", steps[0].prompt)
        self.assertNotIn("计时实现", steps[1].prompt)
        steps = decompose("读取计时文件，然后" + parallel + "，再修复计时误差并复测")
        self.assertEqual([s.after for s in steps], [(), ("s1",), ("s1",), ("s2", "s3"), ("s4",)])

    def test_unclear_goal_never_grants_tools_even_for_part_of_the_request(self):
        for goal in (
            "计时误差修复和测试", "修改记录", "修复", "修复计时误差的风险", "如何修复计时误差？",
            "分析是否需要修改文件", "请不要修改代码，只讨论修复方案", "举例：修复误差并运行测试",
            "检查计时实现，例如修复误差", "修复误差（仅作示例）", "修复误差但不能改动文件",
            "修复误差，然后等我确认", "修复误差，同时运行测试", "告诉我「修复误差并复测」是什么意思",
            "修复计时误差但不做修改", "修复计时误差仅作分析", "修改：", "计时文件里的 edit_file 和 run_tests",
            "Don't fix timer drift", "Fix timer drift or run tests?", "Discuss fixes and run tests",
        ):
            with self.subTest(goal=goal):
                steps = decompose(goal)
                self.assertEqual([(s.key, s.kind, s.after) for s in steps], [("s1", "analyze", ())])
                self.assertIn("分析", steps[0].prompt)
                self.assertNotIn(goal, steps[0].prompt)

    def test_invalid_and_oversized_goals(self):
        for goal in (None, 42, [], "", "\t \n", "读取\0文件", "修复\ud800", "字" * 513, "，".join(["复测"] * 9)):
            with self.subTest(goal=goal), self.assertRaises(ValueError):
                decompose(goal)
