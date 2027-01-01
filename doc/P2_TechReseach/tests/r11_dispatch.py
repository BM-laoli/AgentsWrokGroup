"""Live decisions for the shared R11 dispatch scenarios."""
from tests.r11_common import FlashCase
from tests.r11_subscriptions import DispatchCases
from orbit.agent import PythonAgent


class Fanout(PythonAgent):
    def instructions(self, roster):
        if self.can_dispatch:
            return "本轮必须一次 dispatch 给 Byte、Nova、Pico，各自计算用户给的算式并直接发给 Atlas，禁止转交或使用工具。"
        if self.name=="Atlas":
            return "你已收齐三份计算结果，请将三个成员名字及各自结果汇总成一句话直接发给林一。"
        return f"你的群内编号为 {self.identity}，只计算自己的算式，直接给 Atlas 发一条带结果的消息，不使用工具。"


class DispatchScenarios(DispatchCases, FlashCase):
    member = Fanout

    def make_server(self, members):
        import webapp
        from tests.live import PROFILE
        return webapp.make_server(0, self.root / "web.db", root=self.root,
                                  profile_path=PROFILE, members=members)
