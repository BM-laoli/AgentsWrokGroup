"""Offline file delivery through the scheduler, using only a temporary project."""
from contextlib import closing

from orbit.agent import PythonAgent
from orbit.engineering import revision
from orbit.scheduler import Conflict, Scheduler
from tests.queue_harness import QueueHarness, reply


def edit(old, new):
    return dict(type="tool", name="edit_file", edits=[dict(old=old, new=new)])


class FileDeliveryTests(QueueHarness):
    def setUp(self):
        super().setUp()
        suite = self.root / "check.py"
        suite.write_text("import sys\nsys.exit(sys.stdin.buffer.read() != b'x = 2\\n')\n", encoding="utf8")
        members = {
            "Dev": PythonAgent("Dev", "开发", tool_grants=("read_file", "edit_file", "write_file")),
            "QA": PythonAgent("QA", "测试", tool_grants=("run_tests",), suite=suite),
            "Lead": PythonAgent("Lead", "统筹", tool_grants=(), dispatch_members=("Dev", "QA")),
        }
        self.q = self.enterContext(closing(Scheduler(self.store, members=members)))

    def execute(self, *agents):
        for agent in agents:
            job = self.q.claim(agent)
            self.assertIsNotNone(job, self.store.events("room"))
            self.q.execute(job)

    def chat(self, task, *tools, **options):
        self.model.side_effect = [*tools, reply('{"path":"fake.md","revision":"fake","exit_code":0}')]
        self.q.submit(task, "room", "Dev", "更新工程文件", root=self.root, **options)
        self.execute("Dev")
        self.assertEqual(self.rows("SELECT state FROM runs ORDER BY trigger_seq")[-1], ("done",))

    def test_create_uses_actual_path_and_verified_bytes(self):
        for name in ("notes.md", "notes.txt"):
            with self.subTest(name=name):
                self.chat(name, dict(type="tool", name="write_file", path=name, content="\n说明\n\n"))
                raw = (self.root / name).read_bytes()
                self.assertEqual(raw, "说明\n".encode())
                event, = [e for e in self.store.events("room") if e["type"] == "file" and e["path"] == name]
                self.assertEqual((event["revision"], event["bytes"], event["lines"]), (revision(raw), len(raw), 1))
                item = self.q.acceptance.submit("room", name)
                proof, = item["evidence"]
                self.assertEqual((proof["kind"], proof["source"]), ("write", "write_file"))
                self.assertEqual((proof["path"], proof["revision"]), (name, revision(raw)))
                self.assertNotIn("exit_code", proof)
                self.assertEqual(self.q.acceptance.decide("room", item["id"], "approve")["state"], "accepted")

    def test_changes_block_both_submission_and_signoff(self):
        path = self.root / "draft.md"
        self.chat("draft", dict(type="tool", name="write_file", path=path.name, content="draft"))
        path.write_bytes(b"other\n")
        with self.assertRaises(Conflict):
            self.q.acceptance.submit("room", "draft")
        path.write_bytes(b"draft\n")
        item = self.q.acceptance.submit("room", "draft")
        path.write_bytes(b"revised\n")
        with self.assertRaises(Conflict):
            self.q.acceptance.decide("room", item["id"], "approve")
        self.assertEqual(self.q.acceptance.pending("room"), [item])

    def test_last_edit_binds_full_target(self):
        (self.root / "docs").mkdir()
        for name in ("docs/readme.md", "guide.txt", "config.json"):
            with self.subTest(name=name):
                path = self.root / name
                path.write_bytes(b'{"value":1}\n')
                self.chat(name, dict(type="tool", name="read_file"), edit("1", "2"), edit("2", "3"),
                          filename=name)
                item = self.q.acceptance.submit("room", name)
                proof, = item["evidence"]
                self.assertEqual((proof["path"], proof["revision"]), (name, revision(b'{"value":3}\n')))
                self.assertEqual((proof["kind"], proof["source"]), ("write", "edit_file"))
                self.q.acceptance.decide("room", item["id"], "approve")

    def test_failed_edit_cannot_use_final_message_as_receipt(self):
        (self.root / "draft.md").write_bytes(b"draft\n")
        self.chat("edit", dict(type="tool", name="read_file"), edit("absent", "new"), filename="draft.md")
        with self.assertRaises(ValueError):
            self.q.acceptance.submit("room", "edit")

    def test_missing_creation_revision_cannot_be_recovered_from_disk_or_reply(self):
        self.chat("create", dict(type="tool", name="write_file", path="draft.md", content="draft"))
        with self.q.tx() as db:
            db.execute("""UPDATE events SET payload=json_remove(payload,'$.revision')
                          WHERE task_id='create' AND json_extract(payload,'$.type')='file'""")
        with self.assertRaises(ValueError):
            self.q.acceptance.submit("room", "create")

    def test_python_create_and_edit_still_require_a_successful_test(self):
        self.chat("create", dict(type="tool", name="write_file", path="app.py", content="x = 1"),
                  filename="app.py")
        with self.assertRaises(ValueError):
            self.q.acceptance.submit("room", "create")
        self.chat("edit", dict(type="tool", name="read_file"), edit("1", "2"), filename="app.py")
        with self.assertRaises(ValueError):
            self.q.acceptance.submit("room", "edit")
        self.assertFalse(self.q.acceptance.pending("room"))

    def test_planner_single_edit_uses_bound_file(self):
        (self.root / "prefs.json").write_bytes(b'{"x":1}')
        self.model.side_effect = [dict(type="tool", name="read_file"), edit("1", "2"),
                                  reply("已完成", "Lead"), reply("汇总")]
        self.q.planner.submit("P", "room", "修改配置", leader="Lead", root=self.root, filename="prefs.json")
        self.execute("Dev", "Lead")
        item = self.q.acceptance.submit("room", "P")
        proof, = item["evidence"]
        self.assertEqual((proof["path"], proof["revision"]), ("prefs.json", revision(b'{"x":2}')))
        self.q.acceptance.decide("room", item["id"], "approve")

    def mixed_plan(self, *, test):
        for name in ("app.py", "guide.md"):
            (self.root / name).write_bytes(b"x = 1\n")
        actions = [dict(type="tool", name="read_file"), edit("1", "2"), reply("改好", "Lead")] * 2
        if test:
            actions.extend([dict(type="tool", name="run_tests"), reply("完成测试", "Lead")])
        self.model.side_effect = [*actions, reply("汇总")]
        goal = "修改文件并运行测试" if test else "修改文件"
        self.q.planner.submit("P", "room", goal, leader="Lead", root=self.root,
                              filenames=["app.py", "guide.md"])
        self.execute("Dev", "Dev")
        if test:
            self.execute("QA")
        self.execute("Lead")
        self.assertEqual(self.q.collaboration.describe("P")["graph"]["state"], "done")

    def test_document_cannot_cover_untested_python_in_same_plan(self):
        self.mixed_plan(test=False)
        with self.assertRaisesRegex(ValueError, "缺少成功测试"):
            self.q.acceptance.submit("room", "P")

    def test_planner_keeps_both_write_and_python_test_evidence(self):
        self.mixed_plan(test=True)
        item = self.q.acceptance.submit("room", "P")
        proofs = {p["path"]: p for p in item["evidence"]}
        self.assertEqual(set(proofs), {"app.py", "guide.md"})
        self.assertEqual(proofs["guide.md"]["source"], "edit_file")
        report, = [e for e in self.store.events("room") if e.get("source") == "run_tests"]
        self.assertEqual(proofs["app.py"]["call_id"], report["call_id"])
        (self.root / "guide.md").write_bytes(b"changed\n")
        with self.assertRaises(Conflict):
            self.q.acceptance.decide("room", item["id"], "approve")
