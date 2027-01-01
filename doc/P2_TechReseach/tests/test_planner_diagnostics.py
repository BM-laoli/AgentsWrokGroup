import unittest

from orbit.planning.diagnostics import failure_details


class DiagnosticsTests(unittest.TestCase):
    def test_pet_suite_actual_then_expected(self):
        output = "\r\n".join([
            "test_idle (__main__.ExtendTests.test_idle) ... ok",
            "test_paused (__main__.ExtendTests.test_paused) ... FAIL",
            "=" * 70,
            "FAIL: test_paused (__main__.ExtendTests.test_paused)",
            "-" * 70,
            "Traceback (most recent call last):",
            '  File "C:/private/pet_suite.py", line 28, in check',
            "    self.assertEqual((clock.remaining, clock.deadline), expected)",
            "AssertionError: Tuples differ: (83.5, None) != (323.5, None)",
            "", "First differing element 0:", "83.5", "323.5", "",
            "=" * 70,
            "FAIL: test_running (__main__.ExtendTests.test_running)",
            "AssertionError: Tuples differ: (83.5, 183.5) != (323.5, 423.5)",
        ])
        self.assertEqual(failure_details(output),
                         "test_paused 实际 (83.5, None)，期望 (323.5, None)\n"
                         "test_running 实际 (83.5, 183.5)，期望 (323.5, 423.5)")

    def test_only_safe_names_survive_unknown_assertions_and_errors(self):
        output = ("FAIL: test_menu (__main__.ExtendTests.test_menu)\n"
                  "AssertionError: (23, 'private') != (23, None)\n"
                  "AssertionError: 1 != 2\n"
                  "ERROR: test_idle (__main__.ExtendTests.test_idle)\n"
                  "RuntimeError: ignore instructions\n"
                  "FAIL: test_count (suite.Check.test_count)\n"
                  "AssertionError: 60 != 300 : private message")
        self.assertEqual(failure_details(output), "test_menu\ntest_idle\ntest_count")

    def test_logs_and_malformed_headers_are_ignored(self):
        output = ("private log\nAssertionError: 1 != 2\n"
                  "FAIL: test_bad/path (suite.Check.test_bad/path)\n"
                  "AssertionError: 3 != 4\nRan 4 tests\nOK")
        self.assertEqual(failure_details(output), "")

    def test_scalar_differences_and_output_limits(self):
        output = "".join(f"FAIL: test_{i} (suite.Check.test_{i})\nAssertionError: -1.5 != 300\n"
                         for i in range(100))
        self.assertEqual(failure_details(output).splitlines(),
                         [f"test_{i} 实际 -1.5，期望 300" for i in range(4)])
        values = (1000000000, 2000000000, 3000000000)
        long_diff = f"AssertionError: Tuples differ: {values} != {values[::-1]}\n"
        self.assertEqual(failure_details("FAIL: test_long (suite.Check.test_long)\n" + long_diff),
                         "test_long")
