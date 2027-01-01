"""R07 exercises the persistent router without a scheduler, server or real model."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import Mock

from orbit import routing as r


USER = "林一"
TEAM = {"Atlas": "Atlas", "Byte": "Byte", "Pico": "Pico"}


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.path = self.root / "router.sqlite"
        self.db = self.enterContext(closing(self.connect()))
        self.db.execute("BEGIN IMMEDIATE")
        r.prepare(self.db)
        self.configure(TEAM)
        self.model = Mock(return_value="完成")

    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def configure(self, members, thread="G1", **skills):
        r.configure(self.db, thread, self.root / thread, members, **skills)

    def send(self, key, text, targets, *, thread="G1", **options):
        return r.send(self.db, thread, key, text, targets, **options)["message_id"]

    def history(self, thread="G1"):
        return r.history(self.db, thread)

    def start(self, mid, agent, thread="G1"):
        ctx = r.claim(self.db, thread, agent, mid)
        self.assertIsNotNone(ctx)
        return ctx

    def drain(self, thread="G1"):
        for item in r.ready(self.db, thread):
            mid, agent = item["message_id"], item["agent_id"]
            ctx = r.claim(self.db, thread, agent, mid)
            if ctx:
                result = self.model(ctx)
                self.assertTrue(r.ack(self.db, mid, agent, result))

    def awakened(self):
        return [call.args[0]["agent_id"] for call in self.model.call_args_list]

    def test_msg_001_direct_user_dispatch(self):
        mid = self.send("M1", "实现倒计时暂停", "Byte")
        self.drain()
        self.assertEqual(self.awakened(), ["Byte"])
        ctx = self.model.call_args.args[0]
        self.assertEqual(ctx["history"][-1]["sender"], USER)
        self.assertEqual(ctx["history"][-1]["text"], "实现倒计时暂停")
        self.assertEqual([m["message_id"] for m in self.history()], [mid])
        self.assertEqual([d["agent_id"] for d in self.history()[0]["deliveries"]], ["Byte"])

    def test_msg_003_ask_upstream_then_resume(self):
        mid = self.send("M1", "测试最小专注时间", "Pico", task_id="T1")
        self.start(mid, "Pico")
        q = r.decide(self.db, mid, "Pico", "M2",
                     dict(to="Atlas", kind="question", question_id="Q1", text="最小时间？"))
        r.ack(self.db, mid, "Pico")
        self.assertEqual(r.task_status(self.db, "G1", "T1")["state"], "waiting_reply")
        self.model.return_value = dict(to="Pico", kind="answer", question_id="Q1", text="按 1 分钟验证")
        decision = self.model(self.start(q["message_id"], "Atlas"))
        answer = r.decide(self.db, q["message_id"], "Atlas", "M3", decision)
        r.ack(self.db, q["message_id"], "Atlas")
        self.drain()
        self.assertEqual(self.awakened(), ["Atlas", "Pico"])
        self.assertEqual(answer["reply_to"], q["message_id"])
        ctx = self.model.call_args.args[0]
        self.assertEqual((ctx["task_id"], ctx["history"][-1]["text"]), ("T1", "按 1 分钟验证"))
        self.assertEqual(r.task_status(self.db, "G1", "T1"), dict(state="active", waiting=[]))

    def test_msg_004_one_original_independent_assignments(self):
        jobs = {"Byte": "计时开发", "Pico": "编写验收用例"}
        mid = self.send("M1", "Byte 计时开发，Pico 编写验收用例", jobs, actor="Atlas")
        self.assertEqual(len(self.history()), 1)
        self.assertEqual(len(self.history()[0]["deliveries"]), 2)
        self.model.side_effect = ["开发中", "用例完成"]
        self.drain()
        self.assertEqual(self.awakened(), list(jobs))
        for call in self.model.call_args_list:
            ctx = call.args[0]
            self.assertEqual(ctx["message_id"], mid)
            self.assertEqual([m["text"] for m in ctx["history"]], [jobs[ctx["agent_id"]]])
        self.assertEqual([d["result"] for d in self.history()[0]["deliveries"]], ["开发中", "用例完成"])

    def test_msg_005_duplicate_targets_and_request_replay(self):
        targets = ["Pico", "Pico", "Byte", "Pico"]
        msg = r.send(self.db, "G1", "M1", "验收", targets)
        self.assertEqual(r.send(self.db, "G1", "M1", "验收", targets), msg)
        self.drain()
        self.assertEqual(self.send("M1", "验收", targets), msg["message_id"])
        self.drain()
        self.assertEqual(self.awakened(), ["Pico", "Byte"])
        self.assertEqual(len(self.history()), 1)
        with self.assertRaisesRegex(r.RoutingError, "请求编号"):
            self.send("M1", "不同内容", targets)

    def test_msg_006_mentions_are_plain_text(self):
        body = "按 @Atlas 的说明验收，失败时再找 @Byte"
        self.send("M1", body, "Pico", actor="Byte")
        self.drain()
        self.assertEqual(self.awakened(), ["Pico"])
        self.assertEqual(self.model.call_args.args[0]["history"][-1]["text"], body)

    def test_msg_007_log_has_no_work(self):
        body = "mail@Byte.com\n```\n@Atlas\n```\n> @Byte 重试"
        self.send("M1", body, [], kind="log", actor="Pico")
        self.assertEqual(self.history()[0]["text"], body)
        self.assertEqual(r.ready(self.db, "G1"), [])
        self.drain()
        self.model.assert_not_called()

    def test_msg_008_atomic_invalid_recipient(self):
        with self.assertRaisesRegex(r.RoutingError, "Missing"):
            self.send("M1", "验收", ["Byte", "Missing", "Pico"], actor="Atlas")
        self.assertEqual(self.history(), [])
        self.assertEqual(r.ready(self.db, "G1"), [])
        self.drain()
        self.model.assert_not_called()
        self.send("M1", "验收", ["Byte", "Pico"], actor="Atlas")
        self.drain()
        self.assertEqual(self.awakened(), ["Byte", "Pico"])

    def test_msg_009_self_alias_rejected_and_audited(self):
        self.configure(dict(TEAM, Byte="后端开发"))
        mid = self.send("M1", "开始开发", "Byte", task_id="T1")
        self.start(mid, "Byte")
        with self.assertRaisesRegex(r.RoutingError, "自己"):
            r.decide(self.db, mid, "Byte", "M2", dict(to="后端开发", text="继续"))
        self.assertEqual(r.ready(self.db, "G1"), [])
        self.assertEqual(len(self.history()), 1)
        error, = r.errors(self.db, "G1", "T1")
        self.assertEqual((error["actor"], error["request_id"]), ("Byte", "M2"))
        self.assertIn("自己", error["reason"])

    def test_msg_010_group_local_identity(self):
        self.configure({"Atlas": "Atlas", "B1": "Byte"})
        self.configure({"B2": "Byte"}, "G2")
        self.send("M1", "开发", "Byte", actor="Atlas")
        self.drain()
        self.assertEqual(self.awakened(), ["B1"])
        with self.assertRaisesRegex(r.RoutingError, "B2"):
            self.send("M2", "开发", [{"id": "B2"}], actor="Atlas")
        self.assertEqual(len(self.history()), 1)
        self.assertEqual(self.history("G2"), [])
        self.assertEqual(r.ready(self.db, "G1"), [])

    def test_msg_011_trusted_execution_scope(self):
        m1 = self.send("M1", "开发", "Byte", task_id="T1")
        self.start(m1, "Byte")
        m2 = self.send("M2", "请确认", USER, actor="Pico", task_id="T2",
                       kind="question", question_id="Q2")
        before = r.task_status(self.db, "G1", "T2")
        with self.assertRaisesRegex(r.RoutingError, "伪造"):
            r.decide(self.db, m1, "Byte", "M3", dict(to="Atlas", sender=USER, text="伪造"))
        with self.assertRaisesRegex(r.RoutingError, "当前任务"):
            r.decide(self.db, m1, "Byte", "M4", dict(to="Pico", reply_to=m2, text="越权"))
        self.assertEqual([m["sender"] for m in self.history()], [USER, "Pico"])
        self.assertEqual(r.task_status(self.db, "G1", "T2"), before)
        self.assertEqual(before["waiting"][0]["message_id"], m2)
        self.assertEqual(r.ready(self.db, "G1"), [])

    def test_msg_012_identical_text_distinct_versions(self):
        mids = [self.send(f"M{i}", "验证倒计时", "Pico", task_id=f"T{i}", version=f"v{i}")
                for i in [1, 2]]
        self.model.side_effect = lambda ctx: ctx["task_id"] + ":" + ctx["version"]
        for mid in reversed(mids):
            ctx = self.start(mid, "Pico")
            r.ack(self.db, mid, "Pico", self.model(ctx))
        self.drain()
        self.assertEqual([c.args[0]["message_id"] for c in self.model.call_args_list], mids[::-1])
        self.assertEqual([m["deliveries"][0]["result"] for m in self.history()], ["T1:v1", "T2:v2"])

    def test_msg_013_retry_only_unconfirmed(self):
        mid = self.send("M1", "验收", ["Byte", "Pico"])
        self.model(self.start(mid, "Byte"))
        self.assertTrue(r.ack(self.db, mid, "Byte", "首份结果"))
        self.assertTrue(r.fail(self.db, mid, "Pico", "离线"))
        self.assertFalse(r.message(self.db, mid)["all_delivered"])
        self.assertEqual(r.ready(self.db, "G1"), [])
        self.assertEqual([d["agent_id"] for d in r.retry(self.db, mid)], ["Pico"])
        self.assertEqual(r.retry(self.db, mid), [])
        self.assertFalse(r.ack(self.db, mid, "Byte", "迟到回执"))
        self.assertFalse(r.message(self.db, mid)["all_delivered"])
        self.drain()
        self.assertEqual(self.awakened(), ["Byte", "Pico"])
        msg = r.message(self.db, mid)
        self.assertTrue(msg["all_delivered"])
        self.assertEqual(msg["deliveries"][0]["result"], "首份结果")

    def test_msg_014_user_question_versus_final(self):
        mid = self.send("M1", "需要确认", USER, actor="Pico", task_id="T1",
                        kind="question", question_id="Q1")
        self.send("M2", "验收通过", USER, actor="Pico", task_id="T2", kind="final")
        self.assertEqual(r.task_status(self.db, "G1", "T1"),
                         dict(state="waiting_reply", waiting=[
                             dict(question_id="Q1", agent_id=USER, message_id=mid)]))
        self.assertEqual(r.task_status(self.db, "G1", "T2"), dict(state="archived", waiting=[]))
        self.drain()
        self.model.assert_not_called()

    def test_msg_015_notice_and_read_receipt(self):
        mid = self.send("M1", "已完成两个接口，还剩一个", ["Atlas", USER],
                        actor="Byte", task_id="T1", kind="notice")
        self.assertTrue(r.mark_read(self.db, mid, "Atlas"))
        self.assertFalse(r.mark_read(self.db, mid, "Atlas"))
        msg, = self.history()
        self.assertEqual((msg["task_id"], msg["text"]), ("T1", "已完成两个接口，还剩一个"))
        self.assertEqual([(d["state"], d["is_read"]) for d in msg["deliveries"]],
                         [("delivered", 1), ("delivered", 0)])
        self.assertEqual(r.task_status(self.db, "G1", "T1")["state"], "active")
        self.drain()
        self.model.assert_not_called()

    def test_msg_016_reverse_question_order(self):
        self.configure(dict(TEAM, Nova="Nova"))
        questions = {}
        for i in [1, 2]:
            questions[i] = self.send(f"M{i}", "接口字段是什么", "Nova", actor="Byte",
                                     task_id=f"T{i}", kind="question", question_id=f"Q{i}")
        for i, field in [(2, "duration"), (1, "seconds")]:
            mid = questions[i]
            self.start(mid, "Nova")
            decision = dict(to="Byte", text=field, kind="answer", question_id=f"Q{i}")
            answer = r.decide(self.db, mid, "Nova", f"A{i}", decision)
            self.assertEqual(answer["reply_to"], mid)
            self.assertEqual(r.decide(self.db, mid, "Nova", f"A{i}", decision), answer)
            with self.assertRaisesRegex(r.RoutingError, "已有答复"):
                r.decide(self.db, mid, "Nova", f"repeat{i}", decision)
            r.ack(self.db, mid, "Nova")
        self.drain()
        self.assertEqual(self.awakened(), ["Byte", "Byte"])
        self.assertEqual([(c.args[0]["task_id"], [m["text"] for m in c.args[0]["history"]])
                          for c in self.model.call_args_list],
                         [("T2", ["接口字段是什么", "duration"]), ("T1", ["接口字段是什么", "seconds"])])

    def test_msg_019_same_identity_isolated_projects(self):
        self.configure(TEAM, "P1", project_skills=["skills/pet"], global_skills=["private"])
        self.send("M1", "内部记录 PET-831", "Byte", thread="P1", task_id="T1")
        self.model.return_value = "PET-831"
        self.drain("P1")
        with self.assertRaisesRegex(r.RoutingError, "超出工程"):
            self.configure(TEAM, "P2", project_skills=["../P1/skills/pet"])
        allowed = self.root / "global" / "allowed"
        self.configure(TEAM, "P2", project_skills=["skills/new"], global_skills=[allowed])
        self.send("M1", "验证新工程", "Byte", thread="P2", task_id="T1")
        self.model.return_value = "完成"
        self.drain("P2")
        self.assertEqual(self.awakened(), ["Byte", "Byte"])
        ctx = self.model.call_args.args[0]
        self.assertEqual(ctx["root"], str(self.root / "P2"))
        self.assertEqual(ctx["skills"], [str(self.root / "P2/skills/new"), str(allowed)])
        self.assertEqual([m["text"] for m in ctx["history"]], ["验证新工程"])
        self.assertNotIn("PET-831", str(ctx))
        self.assertNotIn("P1", str(ctx))

    def test_msg_020_quote_does_not_redispatch(self):
        m1 = self.send("M1", "开发", "Byte", actor="Atlas", task_id="T1")
        self.drain()
        self.assertEqual(self.awakened(), ["Byte"])
        self.model.reset_mock()
        self.send("M2", "请说明验收条件", "Atlas", actor="Pico", task_id="T1",
                  reply_to=m1, kind="question", question_id="Q1")
        self.drain()
        self.assertEqual(self.awakened(), ["Atlas"])
        self.assertEqual(self.history()[1]["reply_to"], m1)
        self.assertEqual(r.message(self.db, m1)["deliveries"][0]["state"], "acked")

    def test_msg_021_ambiguous_name_requires_id(self):
        self.configure({"N1": "Nova", "N2": "Nova"})
        with self.assertRaisesRegex(r.RoutingError, "同名"):
            self.send("M1", "请处理", "@Nova")
        self.assertEqual(r.ready(self.db, "G1"), [])
        self.send("M1", "请处理", [{"id": "N2"}])
        self.drain()
        self.assertEqual(self.awakened(), ["N2"])

    def test_msg_022_queued_rename_survives_restart(self):
        self.configure({"B1": "Byte"})
        mid = self.send("M1", "开发", "Byte")
        self.configure({"B1": "Kernel", "B2": "Byte"})
        self.db.commit()
        self.db.close()
        self.db = self.enterContext(closing(self.connect()))
        self.db.execute("BEGIN IMMEDIATE")
        r.prepare(self.db)
        self.assertEqual(r.resolve(self.db, "G1", "Byte"), "B2")
        self.assertEqual(self.send("M1", "开发", "Byte"), mid)
        self.drain()
        self.assertEqual(self.awakened(), ["B1"])
        original, = r.message(self.db, mid)["deliveries"]
        self.assertEqual((original["agent_id"], original["name"]), ("B1", "Byte"))

    def test_msg_023_revoke_before_claim_only_in_one_group(self):
        self.configure(TEAM, "G2")
        mid = self.send("M1", "检查旧工程", "Pico")
        self.assertEqual(len(r.ready(self.db, "G1")), 1)
        self.configure({"Byte": "Byte"})
        self.assertIsNone(r.claim(self.db, "G1", "Pico", mid))
        item, = r.message(self.db, mid)["deliveries"]
        self.assertEqual(item["state"], "undeliverable")
        self.assertIn("G1", item["reason"])
        self.assertEqual(r.retry(self.db, mid), [])
        self.assertEqual(r.ready(self.db, "G1"), [])
        self.model.assert_not_called()
        self.send("M2", "检查新工程", "Pico", thread="G2")
        self.drain("G2")
        self.assertEqual(self.awakened(), ["Pico"])
        self.assertEqual(self.model.call_args.args[0]["root"], str(self.root / "G2"))

    def test_msg_024_model_selects_next_hop(self):
        inputs = []
        for to, expected in [("Pico", ["Pico"]), ("Byte", ["Byte"]), (USER, [])]:
            with self.subTest(to=to):
                self.db.execute("SAVEPOINT fresh")
                self.model.reset_mock()
                mid = self.send("M1", "评估桌宠计时", "Atlas")
                ctx = self.start(mid, "Atlas")
                inputs.append(ctx)
                self.model.return_value = dict(to=to, text="评估结果")
                result = r.decide(self.db, mid, "Atlas", "M2", self.model(ctx))
                self.assertEqual(result["deliveries"][0]["agent_id"], to)
                r.ack(self.db, mid, "Atlas")
                self.model.return_value = "完成"
                self.drain()
                self.assertEqual(self.awakened(), ["Atlas"] + expected)
                self.db.execute("ROLLBACK TO fresh")
                self.db.execute("RELEASE fresh")
        self.assertEqual(inputs, [inputs[0]] * 3)

    def test_msg_025_concurrent_commit_order_and_causality(self):
        self.configure(dict(TEAM, Nova="Nova"))
        self.db.commit()
        stamp = "2026-01-01T09:00:00"
        barrier = Barrier(2, timeout=5)

        def submit(i, sender):
            with closing(self.connect()) as conn, conn:
                barrier.wait()
                conn.execute("BEGIN IMMEDIATE")
                return r.send(conn, "G1", f"M{i}", "请验收", "Nova", actor=sender,
                              task_id=f"T{i}", client_time=stamp)["message_id"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(submit, 1, "Byte")
            second = pool.submit(submit, 2, "Pico")
            m1, m2 = first.result(), second.result()
        live = self.history()
        self.db.execute("BEGIN IMMEDIATE")
        m3 = self.send("M3", "验收成功", "Byte", actor="Nova", task_id="T1",
                       reply_to=m1, client_time=stamp)
        self.db.commit()
        live.extend(r.history(self.db, "G1", after=live[-1]["message_id"]))
        with closing(self.connect()) as reader:
            self.assertEqual(live, r.history(reader, "G1"))
        self.assertEqual([m["message_id"] for m in live], sorted([m1, m2]) + [m3])
        self.assertEqual({m["client_time"] for m in live}, {stamp})
        self.assertGreater(m3, m1)
        self.assertEqual(live[-1]["reply_to"], m1)
        self.assertNotEqual(live[-1]["reply_to"], m2)

    def test_bridge_recheck_and_independent_completion(self):
        targets = {"Byte": "计时", "Pico": "验收"}
        mid = self.send("M1", "分工", targets, task_id="T1")
        reversed_jobs = dict(reversed(list(targets.items())))
        self.assertEqual(self.send("M1", "分工", reversed_jobs, task_id="T1"), mid)
        self.assertIsNone(r.check(self.db, "G1", "Byte", mid))
        self.assertIsNone(r.check(self.db, "G1", "Byte"))
        self.assertIsNotNone(r.check(self.db, "G1", "Atlas", mid))
        self.start(mid, "Byte")
        self.assertIsNone(r.check(self.db, "G1", "Byte", mid))
        self.assertIsNone(r.claim(self.db, "G1", "Byte", mid))
        self.assertTrue(r.ack(self.db, mid, "Byte", "成功"))
        self.assertIsNotNone(r.check(self.db, "G1", "Byte", mid))
        self.send("M2", "报告", USER, task_id="T1", actor="Byte", kind="final")
        self.assertEqual(r.task_status(self.db, "G1", "T1")["state"], "active")
        self.assertTrue(r.ack(self.db, mid, "Pico", "成功"))
        self.assertEqual(r.task_status(self.db, "G1", "T1")["state"], "archived")

    def test_assignment_map_never_falls_back_to_another_groups_id_as_a_name(self):
        self.configure({"B1": "B2", "Pico": "Pico"})
        self.configure({"B2": "Byte"}, "G2")
        with self.assertRaisesRegex(r.RoutingError, "B2"):
            self.send("M1", "分工", {"Pico": "验收", "B2": "仅限 B2"})
        self.assertEqual(self.history(), [])
        self.assertEqual(r.ready(self.db, "G1"), [])
        self.assertEqual(r.resolve(self.db, "G1", "@B2"), "B1")
        mid = self.send("M1", "分工", {"B2": "仅限 B2"}, thread="G2")
        self.assertEqual(self.start(mid, "B2", "G2")["history"][0]["text"], "仅限 B2")

    def test_concurrent_replay_with_aliases_claims_one_delivery(self):
        self.configure({"B1": "Byte"})
        self.db.commit()
        barrier = Barrier(2, timeout=5)

        def submit():
            with closing(self.connect()) as conn, conn:
                barrier.wait()
                conn.execute("BEGIN IMMEDIATE")
                msg = r.send(conn, "G1", "M1", "开发", ["B1", "@Byte", {"id": "B1"}])
                return r.claim(conn, "G1", "B1", msg["message_id"])

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(submit) for _ in range(2)]
            self.assertEqual(sum(a.result() is not None for a in attempts), 1)
        msg, = self.history()
        delivery, = msg["deliveries"]
        self.assertEqual((delivery["agent_id"], delivery["state"]), ("B1", "running"))

    def test_rejoin_does_not_restore_pending_running_or_failed_work(self):
        self.configure(TEAM, "G2")
        pending = self.send("M1", "待处理", "Pico")
        running = self.send("M2", "执行中", "Pico")
        failed = self.send("M3", "离线", "Pico")
        other = self.send("M1", "另一个群", "Pico", thread="G2")
        self.start(running, "Pico")
        self.assertTrue(r.fail(self.db, failed, "Pico", "离线"))
        self.configure({"Byte": "Byte"})
        self.configure(TEAM)
        self.assertEqual(self.send("M1", "待处理", "Pico"), pending)
        self.assertIsNone(r.claim(self.db, "G1", "Pico", pending))
        with self.assertRaises(r.RoutingError):
            r.decide(self.db, running, "Pico", "M4", dict(to="Byte", text="迟到派单"))
        self.assertFalse(r.ack(self.db, running, "Pico", "迟到结果"))
        self.assertFalse(r.mark_read(self.db, pending, "Pico"))
        self.assertEqual(r.retry(self.db, failed), [])
        self.assertEqual([m["deliveries"][0]["state"] for m in self.history()],
                         ["undeliverable"] * 3)
        self.start(other, "Pico", "G2")

    def test_new_claim_omits_unreceived_and_revoked_assignments(self):
        revoked = self.send("M1", "已移出", "Byte", task_id="T1")
        self.configure({"Pico": "Pico"})
        self.assertIn("无法投递", r.check(self.db, "G1", "Byte", revoked))
        self.configure(TEAM)
        cancelled, failed, pending, current = [
            self.send(key, key, "Byte", task_id="T1")
            for key in ("已撤销", "暂时离线", "尚未领取", "当前任务")
        ]
        self.assertTrue(r.withdraw(self.db, cancelled, "Byte", "撤销"))
        self.assertTrue(r.fail(self.db, failed, "Byte", "离线"))
        ctx = self.start(current, "Byte")
        self.assertEqual([m["text"] for m in ctx["history"]], ["当前任务"])
        self.assertIsNone(r.check(self.db, "G1", "Byte", pending))

    def test_running_question_cannot_answer_a_sibling_in_the_same_task(self):
        first, second = [self.send(q, "请确认", "Pico", actor="Byte", task_id="T1",
                                   kind="question", question_id=q) for q in ("Q1", "Q2")]
        self.start(first, "Pico")
        self.start(second, "Pico")
        answer = dict(to="Byte", kind="answer", question_id="Q2", text="答复二")
        with self.assertRaises(r.RoutingError):
            r.decide(self.db, first, "Pico", "A2", answer)
        self.assertEqual(r.ready(self.db, "G1"), [])
        self.assertEqual(r.decide(self.db, second, "Pico", "A2", answer)["reply_to"], second)
        waiting, = r.task_status(self.db, "G1", "T1")["waiting"]
        self.assertEqual(waiting["message_id"], first)

    def test_withdrawn_or_revoked_questions_neither_wait_nor_accept_late_answers(self):
        first, second = [self.send(q, "请确认", "Pico", actor="Byte", task_id="T1",
                                   kind="question", question_id=q) for q in ("Q1", "Q2")]
        self.assertTrue(r.withdraw(self.db, first, "Pico", "撤销问题"))
        self.configure({"Byte": "Byte"})
        self.configure(TEAM)
        self.assertEqual(r.check(self.db, "G1", "Pico", first), "撤销问题")
        self.assertIn("无法投递", r.check(self.db, "G1", "Pico", second))
        self.assertEqual(r.task_status(self.db, "G1", "T1")["waiting"], [])
        for q in ("Q1", "Q2"):
            with self.subTest(q=q), self.assertRaises(r.RoutingError):
                self.send("A" + q, "迟到答复", "Byte", actor="Pico", task_id="T1",
                          kind="answer", question_id=q)
        self.assertEqual(r.ready(self.db, "G1"), [])

    def test_invalid_reply_ids_are_rejected_and_audited(self):
        mid = self.send("M1", "请确认", "Pico", actor="Byte", task_id="T1",
                        kind="question", question_id="Q1")
        self.start(mid, "Pico")
        answer = dict(kind="answer", question_id="Q1")
        for ref, fields in ((True, answer), (float(mid), answer), (2**63, {})):
            decision = dict(to="Byte", text="确认", reply_to=ref, **fields)
            with self.subTest(ref=ref), self.assertRaises(r.RoutingError):
                r.decide(self.db, mid, "Pico", str(ref), decision)
        self.assertEqual(len(r.errors(self.db, "G1", "T1")), 3)
        self.assertEqual(len(self.history()), 1)

    def test_answer_requires_authorized_identity_and_version(self):
        mid = self.send("M1", "是否通过", "Pico", actor="Byte", task_id="T1",
                        kind="question", question_id="Q1", version="v1")
        for actor, version in [("Atlas", "v1"), ("Pico", "v2")]:
            with self.subTest(actor=actor, version=version), self.assertRaises(r.RoutingError):
                self.send("M2", "通过", "Byte", actor=actor, task_id="T1",
                          kind="answer", question_id="Q1", version=version)
        self.assertEqual(r.task_status(self.db, "G1", "T1")["state"], "waiting_reply")
        self.assertEqual(len(self.history()), 1)
        self.start(mid, "Pico")
        decision = dict(kind="answer", question_id="Q1", to={"id": "Byte"}, text="通过")
        reply = r.decide(self.db, mid, "Pico", "M2", decision)
        self.assertEqual((reply["version"], reply["reply_to"]), ("v1", mid))
        self.assertEqual([d["agent_id"] for d in r.ready(self.db, "G1")], ["Byte"])

    def test_withdraw_only_unfinished_deliveries(self):
        self.configure(dict(TEAM, Nova="Nova", Kernel="Kernel"))
        mid = self.send("M1", "分工", ["Atlas", "Byte", "Pico", "Nova", "Kernel"])
        self.start(mid, "Byte")
        self.assertTrue(r.fail(self.db, mid, "Pico", "离线"))
        self.assertTrue(r.ack(self.db, mid, "Nova", "已完成"))
        self.configure(dict(TEAM, Nova="Nova"))
        revoked = r.check(self.db, "G1", "Kernel", mid)
        self.assertIn("无法投递", revoked)
        for agent in ("Atlas", "Byte", "Pico"):
            self.assertTrue(r.withdraw(self.db, mid, agent, "分工已撤销"))
            self.assertFalse(r.withdraw(self.db, mid, agent, "重复撤销"))
            self.assertFalse(r.ack(self.db, mid, agent, "迟到确认"))
            self.assertEqual(r.check(self.db, "G1", agent, mid), "分工已撤销")
            self.assertIsNone(r.claim(self.db, "G1", agent, mid))
        for agent in ("Nova", "Kernel"):
            self.assertFalse(r.withdraw(self.db, mid, agent, "分工已撤销"))
        self.assertEqual(r.retry(self.db, mid), [])
        self.assertEqual(r.ready(self.db, "G1"), [])
        msg = r.message(self.db, mid)
        self.assertFalse(msg["all_delivered"])
        self.assertEqual([(d["state"], d["reason"], d["result"]) for d in msg["deliveries"]],
                         [("cancelled", "分工已撤销", None)] * 3 +
                         [("acked", None, "已完成"), ("undeliverable", revoked, None)])

    def test_caller_can_rollback_schema_and_routing(self):
        self.send("M1", "未提交", "Byte")
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.db.execute("BEGIN IMMEDIATE")
        r.prepare(self.db)
        self.assertIsNone(r.group(self.db, "G1"))
        self.assertEqual(self.history(), [])
