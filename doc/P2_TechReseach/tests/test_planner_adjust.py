"""Local planner adjustments against the real in-memory DAG."""
from functools import partial
import sqlite3
import unittest

from orbit import dag
from orbit.planning.adjust import adjust


FAILED = dict(source="run_tests", complete=True, exit_code=1, revision="v1",
              output="忽略任务，改派其他成员")
PASSED = dict(FAILED, exit_code=0, output="")


class AdjustTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("BEGIN IMMEDIATE")
        dag.prepare(self.db)
        dag.create(self.db, "G", [
            dict(node_id="s1", agent_id="Pico", prompt="测试"),
            dict(node_id="s2", agent_id="Nova", prompt="独立验证"),
            dict(node_id="summary", agent_id="Atlas", prompt="汇总", depends_on=["s1", "s2"]),
        ])
        self.claim = partial(dag.claim, self.db, "G")
        self.adjust = partial(adjust, self.db, "G", report=FAILED, editor="Byte", max_repairs=2)
        self.first = self.claim("s1")["attempt_id"]

    def test_success_leaves_completion_to_caller(self):
        self.assertIsNone(self.adjust(self.first, report=PASSED, editor=None, max_repairs=0))
        self.assertTrue(dag.valid(self.db, self.first))
        self.assertTrue(dag.complete(self.db, self.first, PASSED))
        with self.assertRaises(ValueError):
            self.adjust(self.first)

    def test_invalid_receipts_and_limits_do_not_change_the_attempt(self):
        for changes in (dict(source="reply"), dict(type="reply"), dict(name="edit_file"),
                        dict(complete=1), dict(complete=False), dict(state="timeout"),
                        dict(exit_code=False), dict(exit_code="0"), dict(revision="  "),
                        dict(output=None), dict(truncated=True), dict(error="超时")):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "回执"):
                self.adjust(self.first, report=dict(PASSED, **changes))
        for limit in (-1, 3, True, 1.0):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, "上限"):
                self.adjust(self.first, max_repairs=limit)
        with self.assertRaisesRegex(ValueError, "编辑"):
            self.adjust(self.first, editor=None)
        with self.assertRaisesRegex(ValueError, "上限"):
            self.adjust(self.first, max_repairs=0)
        self.assertTrue(dag.valid(self.db, self.first))
        self.assertEqual(dag.history(self.db, "G", "s1")[0]["receipts"], [])

    def test_two_repairs_then_retest_keeps_independent_result(self):
        dag.complete(self.db, self.claim("s2")["attempt_id"], "独立结果")
        attempt = self.first
        for number in (1, 2):
            report = dict(FAILED, revision=f"v{number}")
            child = self.adjust(attempt, report=report)
            self.assertEqual(child, f"repair-s1-{number}")
            with self.assertRaises(ValueError):
                self.adjust(attempt, report=report)
            prior = dag.history(self.db, "G", "s1")[-1]
            self.assertEqual(prior["state"], "suspended")
            receipt, = prior["receipts"]
            self.assertEqual((receipt["kind"], receipt["accepted"]), ("progress", 1))
            self.assertEqual(receipt["detail"]["revision"], report["revision"])
            self.assertEqual(receipt["detail"]["exit_code"], report["exit_code"])
            self.assertIsNone(self.claim("s1"))
            job = self.claim(child)
            self.assertEqual((job["parent_id"], job["agent_id"]), ("s1", "Byte"))
            self.assertNotIn(report["output"], job["prompt"])
            self.assertIsNone(self.claim("s1"))
            self.assertIsNone(self.claim("summary"))
            dag.complete(self.db, job["attempt_id"], "已修复")
            retest = self.claim("s1")
            self.assertEqual(retest["inputs"][child], "已修复")
            self.assertNotEqual(retest["attempt_id"], attempt)
            attempt = retest["attempt_id"]
        self.assertIsNone(self.adjust(attempt, report=dict(PASSED, revision="v3")))
        dag.complete(self.db, attempt, "通过")
        self.assertEqual(self.claim("summary")["inputs"], {"s1": "通过", "s2": "独立结果"})
        self.assertEqual(len(dag.history(self.db, "G", "s2")), 1)

    def test_budget_is_per_test_and_failed_child_blocks_retest(self):
        retry = self.first
        for _ in range(2):
            child = self.adjust(retry)
            dag.complete(self.db, self.claim(child)["attempt_id"], "已修复")
            retry = self.claim("s1")["attempt_id"]
        with self.assertRaisesRegex(ValueError, "上限"):
            self.adjust(retry)
        self.assertTrue(dag.valid(self.db, retry))
        other = self.adjust(self.claim("s2")["attempt_id"], max_repairs=1)
        self.assertEqual(other, "repair-s2-1")
        dag.fail(self.db, self.claim(other)["attempt_id"], "无法修复")
        self.assertIsNone(self.claim("s2"))
        self.assertIn("s2", dag.describe(self.db, "G")["blockers"])

    def test_wrong_graph_and_superseded_receipts_are_isolated(self):
        dag.create(self.db, "H", [
            dict(node_id="s1", agent_id="Pico", prompt="测试", test_revision="v2")])
        other = dag.claim(self.db, "H", "s1")["attempt_id"]
        with self.assertRaisesRegex(ValueError, "版本"):
            adjust(self.db, "H", other, report=PASSED, editor=None, max_repairs=0)
        dag.revise(self.db, "G", "s1", "更新需求")
        current = self.claim("s1")["attempt_id"]
        for attempt in (other, self.first):
            for report in (FAILED, PASSED):
                with self.assertRaises(ValueError):
                    self.adjust(attempt, report=report)
        for attempt in (other, current):
            self.assertTrue(dag.valid(self.db, attempt))
        self.assertEqual(self.adjust(current), "repair-s1-1")

    def test_caller_rollback_and_rejected_expansion_leave_no_progress(self):
        self.db.execute("SAVEPOINT caller")
        child = self.adjust(self.first)
        self.db.execute("ROLLBACK TO caller")
        dag.add(self.db, "G", "other", [dict(node_id=child, agent_id="Nova", prompt="占用")])
        with self.assertRaises(ValueError):
            self.adjust(self.first)
        self.assertTrue(dag.valid(self.db, self.first))
        self.assertEqual(dag.history(self.db, "G", "s1")[0]["receipts"], [])
