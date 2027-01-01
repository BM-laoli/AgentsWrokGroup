"""Live decisions for the shared R11 pressure scenarios."""
from tests.r11_common import FlashCase
from tests.r11_subscriptions import PressureCases
from orbit.agent import PythonAgent


class LoadMember(PythonAgent):
    def tools(self, observations):
        if observations:
            return []
        allowed = super().tools(observations)
        return [k for k in allowed if k in ("append_log","read_file","run_tests")]

    def instructions(self, roster):
        return super().instructions(roster) + (
            "\n独立批处理。仅处理最后一条任务。observations 为空时必须先按要求使用一个工具。"
            "无参数工具只用 type、name。得到回执后直接发给林一，正文只包含本任务编号。不要转派。")


class PressureScenarios(PressureCases, FlashCase):
    member = LoadMember

    decision_label = "Flash calls"
