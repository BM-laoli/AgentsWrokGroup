import unittest

from orbit.capabilities import load_skill, measure


class CapabilitiesTests(unittest.TestCase):
    def test_skill_rule(self):
        body = load_skill("timer-check")
        self.assertTrue(body.startswith("# 桌宠唤醒计时检查"))
        self.assertIn("误差大于 1 秒", body)
        self.assertNotIn("@", body)

    def test_unknown_skill(self):
        for name in ("unknown", "../timer-check", "timer-check/SKILL.md"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                load_skill(name)

    def test_real_stdio_measurements(self):
        for elapsed, drift in ((18, 42), (61, 1)):
            with self.subTest(elapsed=elapsed):
                self.assertEqual(
                    measure(60, elapsed),
                    {"slept": 60, "elapsed": elapsed, "driftSeconds": drift},
                )

    def test_invalid_seconds(self):
        for invalid in (-1, True, "18"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                measure(60, invalid)
