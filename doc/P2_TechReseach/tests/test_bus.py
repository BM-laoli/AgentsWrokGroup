import unittest

from orbit.bus import Bus, Message


class BusTests(unittest.TestCase):
    def setUp(self):
        self.bus = Bus(["Atlas", "Byte", "Pico", "林一"], user="林一", limit=3)

    def test_user_intervenes_after_agent_handoff(self):
        first = self.bus.send("林一", "@Atlas 规划时钟")
        handlers = {
            "Atlas": lambda m: ("@Byte 接入计时器", {"plan": m.id}),
            "Byte": lambda m: ("@林一 请批准", m.data) if m.sender == "Atlas" else None,
            "林一": lambda m: self.fail("应等待用户发言"),
        }
        self.bus.run(handlers)
        self.assertIsInstance(first, Message)
        self.assertEqual(first.data, {})
        self.assertEqual(self.bus.history[-1].data, {"plan": first.id})
        self.assertEqual(self.bus.history[-1].targets, ("林一",))
        self.bus.send("林一", "@Pico 复核")
        self.bus.run({"Pico": lambda m: ("@Byte 已核对", {}), "Byte": handlers["Byte"]})
        self.assertEqual([m.sender for m in self.bus.history], ["林一", "Atlas", "Byte", "林一", "Pico"])

    def test_order_and_deduplication(self):
        msg = self.bus.send("Atlas", "＠Pico、@Byte 评审，@Pico 先看")
        self.assertEqual(msg.targets, ("Pico", "Byte"))
        self.assertEqual(msg.thread, "pet")
        self.bus.run({name: lambda m: ("收到", None) for name in msg.targets})
        self.assertEqual([m.sender for m in self.bus.history], ["Atlas", "Pico", "Byte"])
        self.bus.run({})  # Already delivered.

    def test_ordinary_chat_does_not_wake_agents(self):
        msg = self.bus.send("林一", "请查看邮件 dev@example.com")
        self.bus.run({})
        self.assertEqual(msg.targets, ())
        self.assertEqual(self.bus.history, [msg])

    def test_bad_recipient_rejects_entire_message(self):
        for sender, text in [("林一", "@Byte @未知"), ("Atlas", "@Atlas"), ("陌生人", "@Byte")]:
            with self.subTest(sender=sender, text=text), self.assertRaises(ValueError):
                self.bus.send(sender, text)
        self.bus.run({})
        self.assertEqual(self.bus.history, [])

    def test_threads_keep_their_own_data_and_reply_budget(self):
        for thread in ("pet", "sdd"):
            self.bus.send("林一", "@Atlas 分工", thread=thread, data={"job": thread})
        self.bus.run({
            "Atlas": lambda m: ("@Byte 开始", m.data),
            "Byte": lambda m: ("@林一 完成", m.data),
        })
        self.assertEqual(len(self.bus.history), 6)
        for m in self.bus.history:
            self.assertEqual(m.data["job"], m.thread)

    def test_loop_stops_and_user_can_continue(self):
        self.bus.send("林一", "@Atlas 开始")
        with self.assertRaisesRegex(RuntimeError, "pet.*3"):
            self.bus.run({"Atlas": lambda m: ("@Byte 继续", {}), "Byte": lambda m: ("@Atlas 继续", {})})
        self.assertEqual(len(self.bus.history), 4)
        self.bus.send("林一", "@Pico 检查")
        self.bus.run({"Pico": lambda m: ("@林一 已检查", {})})
        self.assertEqual(self.bus.history[-1].sender, "Pico")
