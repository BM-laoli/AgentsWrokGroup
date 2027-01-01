import unittest
from unittest.mock import patch

from demo import MAX_CALLS, run
from orbit.agent import ModelError


def message(to, text="继续核对"):
    return dict(type="message", to=to, text=text)


class DemoTests(unittest.TestCase):
    def invoke(self, steps, previous=()):
        self.events = []
        with patch("orbit.agent.pi", side_effect=steps) as self.pi:
            run("Atlas", "怎么办？", thread="sample", previous=previous,
                credentials={}, emit=self.events.append)
        return [e["agent"] for e in self.events if e["type"] == "message"]

    def test_same_input_different_destinations(self):
        self.assertEqual(self.invoke([message("林一")]), ["林一", "Atlas"])
        senders = self.invoke([message("Byte", "请评估 @Pico 的方案"), message("Pico"),
                               message("Atlas"), message("林一")])
        self.assertEqual(senders, ["林一", "Atlas", "Byte", "Pico", "Atlas"])
        for call in self.pi.call_args_list:
            req = call.args[0]
            self.assertEqual("桌宠唤醒计时检查" in req["system"], req["agent"] == "Pico")
            self.assertEqual(req["tools"], ["measure","run_tests"] if req["agent"] == "Pico" else ["read_file","edit_file","write_file"] if req["agent"] == "Byte" else [])

    def test_bounded_context_and_arbitrary_followup(self):
        history = [dict(type="message", agent="林一", text=f"@Byte 上轮消息 {i}") for i in range(40)]
        self.invoke([message("林一")], history)
        sent = self.pi.call_args.args[0]["history"]
        self.assertEqual(len(sent), 30)
        self.assertIn("上轮消息 39", sent[-2]["text"])
        self.assertEqual(sent[-1]["text"], "@Atlas 怎么办？")

    def test_reject_self_unknown_and_unbound_tool(self):
        for step in (message("Atlas"), message("外人"), dict(type="tool", name="measure")):
            with self.subTest(step=step), self.assertRaises(ModelError):
                self.invoke([step])

    def test_agents_cannot_loop_without_limit(self):
        with self.assertRaisesRegex(ModelError, "暂停"):
            self.invoke([message("Byte"), message("Atlas")] * MAX_CALLS)
        self.assertEqual(self.pi.call_count, MAX_CALLS)
