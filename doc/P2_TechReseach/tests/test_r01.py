import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

import demo
from orbit.tasks import context, prepare


class TaskTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("BEGIN IMMEDIATE")

    def job(self, key):
        return self.db.execute("""
            SELECT r.*,t.thread,t.first_seq,t.remaining,t.root
            FROM runs r JOIN tasks t ON t.id=r.task_id
            WHERE task_id=? ORDER BY trigger_seq DESC LIMIT 1""", (key,)).fetchone()

    def event(self, key, text, kind="message", thread="g", run=None):
        payload = dict(type=kind, agent="Byte", text=text)
        return self.db.execute("INSERT INTO events(thread,payload,task_id,run_id) VALUES (?,?,?,?)",
                               (thread, json.dumps(payload), key, run)).lastrowid

    def dispatch(self, key, text, agent="Byte", state="queued", root=demo.ROOT, thread="g"):
        run = uuid4().hex
        seq = self.event(key, text, thread=thread, run=run)
        if self.job(key):
            self.db.execute("UPDATE runs SET state='handed_off' WHERE task_id=?", (key,))
        else:
            self.db.execute("INSERT INTO tasks VALUES (?,?,?,?,?)", (key, thread, seq, 7, str(root)))
        self.db.execute("INSERT INTO runs VALUES (?,?,?,?,?,0)", (run, key, agent, seq, state))
        return run

    def history(self, key):
        job = self.job(key)
        with patch("orbit.agent.pi", return_value=dict(type="message", to=demo.USER, text="ok")) as pi:
            demo.turn(demo.AGENTS[job["agent"]], context(self.db, job), {}, lambda e: None,
                      job["remaining"], root=Path(job["root"]))
        return pi.call_args.args[0]["history"]

    def test_msg_017_queued_trigger_survives_clipping(self):
        prepare(self.db)
        run = self.dispatch("past", "历史", state="done")
        for i in range(40):
            self.event("past", f"{i} " + "旧" * 600, run=run)
        target = "@Pico 验收 v7，断言 90 秒，A-71"
        self.dispatch("T1", target, "Pico")
        for i in range(50):
            self.dispatch(f"other-{i}", "无关" * 1000, state="done")
        timeline = context(self.db, self.job("T1"))
        self.assertEqual(len(timeline), 30)
        self.assertEqual(timeline[-1]["text"], target)
        history = self.history("T1")
        self.assertTrue(1 < len(history) < 30)
        self.assertLessEqual(sum(len(m["text"]) for m in history), 14000)
        self.assertTrue(history[-2]["text"].startswith("39 "))
        self.assertEqual(history[-1]["text"], target)
        self.assertNotIn("无关", str(history))

    def test_msg_018_parallel_tools_and_shared_messages(self):
        prepare(self.db)
        shared = self.dispatch("past", "共享决策", state="done")
        self.event("past", "历史私有", "engineering", run=shared)
        self.dispatch("foreign", "其他工程", state="done", root=demo.ROOT.parent)
        self.dispatch("elsewhere", "其他群", state="done", thread="elsewhere")
        self.dispatch("active", "尚未完成", state="running")
        late = self.dispatch("late", "稍后完成")
        a = self.dispatch("T1", "测试版", "Pico")
        b = self.dispatch("T2", "正式版", "Pico")
        self.event("T1", "TEST-491", "engineering", run=a)
        self.event("T2", "PROD-702", "engineering", run=b)
        self.event("late", "交付", run=late)
        self.db.execute("UPDATE runs SET state='done' WHERE task_id='late'")
        self.dispatch("T2", "@Byte 正式版复核")
        last = self.dispatch("T1", "@Byte 测试版复核")
        self.event("T1", "触发后", "engineering", run=last)
        for key, version, marker in (("T2", "正式版", "PROD-702"), ("T1", "测试版", "TEST-491")):
            with self.subTest(key=key):
                texts = [e["text"] for e in context(self.db, self.job(key))]
                self.assertEqual(texts, ["共享决策", version, marker, f"@Byte {version}复核"])
                # The task timeline owns its tool record. A handoff carries
                # only messages, never the previous run's private observation.
                history = self.history(key)
                self.assertEqual([m["text"] for m in history],
                                 ["共享决策", version, f"@Byte {version}复核"])
                self.assertNotIn("TEST-491", str(history))
                self.assertNotIn("PROD-702", str(history))

    def test_history_without_runs_is_public_only_in_original_project(self):
        db = self.db
        db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, thread TEXT, payload TEXT)")
        for kind in ("message", "file", "mcp", "engineering"):
            db.execute("INSERT INTO events(thread,payload) VALUES ('g',?)",
                       (json.dumps(dict(type=kind, agent="Byte", text="旧记录")),))
        prepare(db)
        self.dispatch("default", "@Byte 继续")
        self.dispatch("other", "@Byte 开始", root=demo.ROOT.parent)
        for key, expected in (("default", ["旧记录", "@Byte 继续"]), ("other", ["@Byte 开始"])):
            self.assertEqual([e["text"] for e in context(db, self.job(key))], expected)

    def test_legacy_migration_is_atomic_and_preserves_interrupted_write(self):
        db = self.db
        db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, thread TEXT, payload TEXT)")
        db.execute("""CREATE TABLE runs(id TEXT PRIMARY KEY, thread TEXT, first_seq INTEGER,
                   last_seq INTEGER, agent TEXT, state TEXT, remaining INTEGER, wrote INTEGER DEFAULT 0)""")
        db.execute("""CREATE UNIQUE INDEX active_thread ON runs(thread)
                   WHERE state IN ('queued','running','stopping')""")
        for thread, kind, text in [
            ("g", "message", "旧群聊"), ("g", "engineering", "旧私有"),
            ("g", "message", "@Pico 开始"), ("g", "message", "@Byte 交接"),
            ("other", "message", "跨群"), ("g", "decision", "edit_file"),
        ]:
            db.execute("INSERT INTO events(thread,payload) VALUES (?,?)",
                       (thread, json.dumps(dict(type=kind, agent="Pico", text=text))))
        db.execute("INSERT INTO runs VALUES ('x','g',3,6,'Byte','running',4,1)")
        db.execute("INSERT INTO runs VALUES ('y','other',5,5,'Pico','stopping',1,0)")
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        self.assertTrue(db.in_transaction)
        db.rollback()
        self.assertEqual(db.execute("SELECT last_seq FROM runs WHERE id='x'").fetchone()[0], 6)
        self.assertEqual(len(db.execute("PRAGMA table_info(events)").fetchall()), 3)
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        job = self.job("x")
        self.assertEqual(UUID(job["id"]).version, 4)
        self.assertEqual((job["root"], job["first_seq"], job["remaining"]), (str(demo.ROOT), 3, 4))
        self.assertEqual((job["state"], job["wrote"], job["trigger_seq"]), ("running", 1, 4))
        self.assertEqual(self.job("y")["state"], "stopping")
        self.assertEqual([e["text"] for e in context(db, job)], ["旧群聊", "@Pico 开始", "@Byte 交接"])
        owned = db.execute("SELECT seq FROM events WHERE run_id=? ORDER BY seq", (job["id"],))
        self.assertEqual([row["seq"] for row in owned], [3, 4, 6])
        prepare(db)
        self.assertEqual(self.job("x")["id"], job["id"])
        self.dispatch("z", "新任务")
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("INSERT INTO runs VALUES ('duplicate','x','Pico',4,'queued',0)")
