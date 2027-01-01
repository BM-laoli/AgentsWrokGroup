import unittest

from orbit.agent import PythonAgent
from orbit.planning.decompose import Step
from orbit.planning.select import choose_member, eligible


ANALYZE = Step("s1", "analyze", "分析需求")
INSPECT = Step("s2", "inspect", "检查代码")
EDIT = Step("s3", "edit", "修复问题")
TEST = Step("s4", "test", "运行测试")
TOOLS = ("read_file", "edit_file", "run_tests")


class PlannerSelectTests(unittest.TestCase):
    def test_filter_by_stable_id_before_ranking(self):
        expert = PythonAgent("明月", "开发", tool_grants=TOOLS)
        helper = PythonAgent("明月", "协作", tool_grants=TOOLS)
        members = {"outside": expert, "away": expert, "local": helper}
        allowed = iter(["unknown", "away", "local"])
        self.assertEqual(choose_member(EDIT, members, allowed=allowed, offline=iter(["away"])), "local")
        with self.assertRaises(ValueError):
            choose_member(EDIT, members, allowed=["unknown", "away"], offline=["away"])

    def test_role_skill_and_mcp_cannot_supply_missing_tools(self):
        member = PythonAgent("Iris", "开发与测试", skill="engineering", tool_grants=(),
                             mcp_tools={"measure": object(), "run_tests": object()})
        self.assertTrue(eligible(ANALYZE, member))
        for step in (INSPECT, EDIT, TEST):
            with self.subTest(kind=step.kind), self.assertRaises(ValueError):
                choose_member(step, {"iris": member}, allowed=["iris"])

    def test_edit_requires_one_member_for_the_whole_sequence(self):
        class FirstCallOnly(PythonAgent):
            def tools(self, observations):
                return [] if observations else super().tools(observations)

        members = {"first": FirstCallOnly("Echo", "开发", tool_grants=TOOLS),
                   "write": PythonAgent("Leaf", "开发", tool_grants=("edit_file",))}
        with self.assertRaises(ValueError):
            choose_member(EDIT, members, allowed=members)

    def test_staged_tools_and_live_plan_override(self):
        class Staged(PythonAgent):
            def tools(self, observations):
                if observations and observations[-1]["name"] == "read_file":
                    return ["edit_file"]
                return ["read_file", "run_tests"]

        member = Staged("Quill", "工程", tool_grants=TOOLS)
        self.assertTrue(eligible(EDIT, member))
        self.assertTrue(eligible(TEST, member))
        member.permissions.set_mode("Plan")
        self.assertTrue(eligible(INSPECT, member))
        self.assertFalse(eligible(EDIT, member))
        self.assertFalse(eligible(TEST, member))

    def test_plan_read_is_live(self):
        member = PythonAgent("Rain", "Reader", tool_grants=(), plan_read=True)
        self.assertFalse(eligible(INSPECT, member))
        member.permissions.set_mode("Plan")
        self.assertTrue(eligible(INSPECT, member))

    def test_role_fit_precedes_load_and_ignores_partial_words(self):
        for step, other, role in ((ANALYZE, "协作", "需求分析师"), (INSPECT, "Thread support", "Reviewer"),
                                  (EDIT, "Device support", "Python 开发"), (TEST, "Latest releases", "QA")):
            with self.subTest(kind=step.kind):
                members = {"a": PythonAgent("Kai", other, tool_grants=TOOLS),
                           "z": PythonAgent("Mira", role, tool_grants=TOOLS)}
                self.assertEqual(choose_member(step, members, allowed=members, loads={"z": 1}), "z")

    def test_skill_fit_breaks_a_role_tie(self):
        for step, skill in ((EDIT, "engineering"), (TEST, "timer-check")):
            with self.subTest(kind=step.kind):
                members = {"a": PythonAgent("Kai", "协作", tool_grants=TOOLS),
                           "z": PythonAgent("Mira", "协作", skill=skill, tool_grants=TOOLS)}
                self.assertEqual(choose_member(step, members, allowed=members), "z")

    def test_load_then_id_break_ties_independently_of_roster_order(self):
        members = {"z": PythonAgent("Aster", "测试", tool_grants=TOOLS),
                   "a": PythonAgent("Zephyr", "测试", tool_grants=TOOLS)}
        for roster in (members, dict(reversed(members.items()))):
            self.assertEqual(choose_member(TEST, roster, allowed=roster), "a")
            self.assertEqual(choose_member(TEST, roster, allowed=roster, loads={"a": 1}), "z")

    def test_summary_and_unknown_kinds_cannot_be_delegated(self):
        member = PythonAgent("Sky", "协作", tool_grants=TOOLS)
        for kind in ("summary", "unknown"):
            step = Step("end", kind, "交付")
            with self.subTest(kind=kind):
                self.assertFalse(eligible(step, member))
                with self.assertRaises(ValueError):
                    choose_member(step, {"sky": member}, allowed=["sky"])
