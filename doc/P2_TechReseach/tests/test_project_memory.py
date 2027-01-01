from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from orbit import context, memory, project_memory, tasks


class ProjectMemoryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "project"
        self.open_db()
        memory.put(self.db, self.root, "群约定", "发布前复核", thread="A")
        memory.put(self.db, self.root, "工程约定", "发布版本 v1", author="Byte")
        self.group = memory.entries(self.db, self.root, thread="A")
        self.project = memory.entries(self.db, self.root)

    def open_db(self):
        self.db = sqlite3.connect(self.root.parent / "runs.db")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("BEGIN IMMEDIATE")
        tasks.prepare(self.db)
        memory.prepare(self.db)
        project_memory.prepare(self.db)

    def add_run(self, run, thread="A", root=None):
        task = "task-" + run
        seq = tasks.append(self.db, thread, task, run, dict(type="message", text="发布"))
        self.db.execute("INSERT INTO tasks(id,thread,first_seq,root) VALUES (?,?,?,?)",
                        (task, thread, seq, str(root or self.root)))
        self.db.execute("INSERT INTO runs(id,task_id,trigger_seq,state) VALUES (?,?,?,'queued')",
                        (run, task, seq))

    def capture(self, run, group=True, project=True):
        project_memory.capture(self.db, run, read_group=group, read_project=project)
        return project_memory.load(self.db, run)

    def test_canonical_project_shared_across_groups_only_within_root(self):
        alias = self.root / "subdir" / ".."
        self.add_run("other-group", thread="B", root=alias)
        self.assertEqual(self.capture("other-group"), dict(group=[], project=self.project))
        self.add_run("other-project", root=self.root / "subdir")
        self.assertEqual(self.capture("other-project"), dict(group=[], project=[]))

    def test_permissions_are_independent(self):
        self.add_run("group")
        self.add_run("project")
        with patch.object(memory, "entries", wraps=memory.entries) as entries:
            self.assertEqual(self.capture("group", project=False), dict(group=self.group, project=[]))
            entries.assert_called_once_with(self.db, str(self.root), thread="A")
            entries.reset_mock()
            self.assertEqual(self.capture("project", group=False), dict(group=[], project=self.project))
            entries.assert_called_once_with(self.db, str(self.root))

    def test_only_bounded_trigger_selection_is_saved(self):
        memory.put(self.db, self.root, "复核", "甲" * 1500)
        memory.put(self.db, self.root, "发布", "乙" * 1500)
        self.add_run("r")
        seq = tasks.append(self.db, "A", "task-r", "r", dict(type="assignment", text="复核"))
        self.db.execute("UPDATE runs SET trigger_seq=? WHERE id='r'", (seq,))
        selected = self.capture("r")
        self.assertEqual([e["key"] for e in selected["project"]], ["复核", "工程约定"])
        size, = self.db.execute("SELECT length(snapshot) FROM run_memory WHERE run_id='r'").fetchone()
        self.assertLessEqual(size, 3000)

    def test_missing_trigger_uses_empty_query(self):
        self.add_run("r")
        self.db.execute("UPDATE runs SET trigger_seq=NULL WHERE id='r'")
        with patch.object(context, "select_memory", wraps=context.select_memory) as select:
            self.capture("r")
            select.assert_called_once_with(self.group, self.project, "")

    def test_snapshot_rolls_back_with_run(self):
        self.db.commit()
        self.db.execute("BEGIN IMMEDIATE")
        self.add_run("r")
        self.assertEqual(self.capture("r")["project"], self.project)
        self.db.rollback()
        self.assertEqual(project_memory.load(self.db, "r"), dict(group=[], project=[]))

    def test_snapshot_survives_edits_deletion_and_restart(self):
        self.add_run("r")
        expected = dict(group=self.group, project=self.project)
        self.assertEqual(self.capture("r"), expected)
        memory.put(self.db, self.root, "工程约定", "发布版本 v2")
        memory.remove(self.db, self.root, "群约定", thread="A")
        self.db.commit()
        self.db.close()
        self.open_db()
        with patch.object(context, "select_memory") as select:
            self.assertEqual(self.capture("r"), expected)
            select.assert_not_called()

    def test_legacy_and_empty_runs_stay_empty(self):
        empty = dict(group=[], project=[])
        self.add_run("legacy")
        self.assertEqual(project_memory.load(self.db, "legacy"), empty)
        project_memory.prepare(self.db)
        self.add_run("denied")
        self.assertEqual(self.capture("denied", False, False), empty)
        self.add_run("empty", thread="B")
        self.assertEqual(self.capture("empty", project=False), empty)
        memory.put(self.db, self.root, "新增", "发布后补充", thread="B")
        with patch.object(memory, "entries") as entries:
            for run in ("legacy", "denied", "empty"):
                self.assertEqual(self.capture(run), empty)
            entries.assert_not_called()
