"""Host-only checks for automatic repair evidence and publication rules."""
import unittest

from orbit.planning.report import checked_summary, python_changes


class ReportTests(unittest.TestCase):
    def test_locked_snapshots_show_changed_method_and_increment_only(self):
        old = b"def extend(self):\n    self.remaining += 60\n    return 'private'\n"
        changes = python_changes(old, old.replace(b"60", b"300"))
        self.assertEqual(changes, "extend、remaining 增量 60 → 300")
        self.assertFalse(python_changes(old, old))
        self.assertFalse(python_changes(b"def broken(", old))

    def test_receipts_override_missing_duplicate_or_contradictory_claims(self):
        lines = ["测试失败", "返工修改", "复测通过"]
        for invalid in (lines[1:], lines + ["未修改计时逻辑"], lines + lines):
            text, origin = checked_summary(lines, "\n".join(invalid))
            self.assertEqual(origin, "host")
            self.assertEqual(text.splitlines()[1:], lines)

    def test_verified_order_and_bullets_are_preserved(self):
        lines = ["测试失败", "返工修改", "复测通过"]
        text = "- 复测通过。\n- 测试失败。\n- 返工修改。"
        self.assertEqual(checked_summary(lines, text), (text, "agent"))
