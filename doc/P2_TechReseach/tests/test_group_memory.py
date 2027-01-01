import sqlite3
import unittest
from pathlib import Path

from orbit import memory


class GroupMemoryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(self.db.close)
        self.root = Path(__file__).resolve().parent
        memory.prepare(self.db)

    def test_scope_includes_canonical_root_and_exact_thread(self):
        db, root = self.db, self.root
        alias = root / ".." / root.name
        project = memory.put(db, root, "规则", "工程")
        first = memory.put(db, root, "规则", "一群", thread="a")
        second = memory.put(db, root, "规则", "二群", thread="b")
        other = memory.put(db, root.parent, "规则", "另一个工程", thread="a")
        self.assertEqual(memory.entries(db, str(alias), thread="a"), [first])
        self.assertIs(memory.remove(db, alias, "规则", thread="a"), True)
        self.assertIs(memory.remove(db, root, "规则", thread="a"), False)
        self.assertEqual(memory.entries(db, root, thread="a"), [])
        self.assertEqual(memory.entries(db, root, thread="b"), [second])
        self.assertEqual(memory.entries(db, root.parent, thread="a"), [other])
        self.assertEqual(memory.entries(db, alias, thread=None), [project])
        self.assertEqual(memory.entries(db, root.parent), [])

    def test_edit_replaces_entry_and_revisions_survive_deletion(self):
        db, root = self.db, self.root
        first = memory.put(db, root, " a ", " 初稿\n")
        self.assertIs(type(first["revision"]), int)
        self.assertEqual(first, dict(key="a", text="初稿", author="林一", revision=first["revision"]))
        second = memory.put(db, root, "b", "第二条")
        edit = memory.put(db, root, "a", " 修改 ", author=" Pico ")
        self.assertGreater(edit["revision"], second["revision"])
        self.assertEqual((edit["text"], edit["author"]), ("修改", "Pico"))
        self.assertEqual(memory.entries(db, root), [edit, second])
        self.assertEqual(memory.entries(db, root, limit=1), [edit])
        self.assertTrue(memory.remove(db, root, " a "))
        self.assertEqual(memory.entries(db, root), [second])
        new = memory.put(db, root, "a", "重建")
        self.assertGreater(new["revision"], edit["revision"])

    def test_invalid_thread_never_accesses_project_memory(self):
        db, root = self.db, self.root
        project = memory.put(db, root, "a", "工程")
        for thread in ("", " \t", "\x00", False, 1):
            with self.subTest(thread=thread):
                with self.assertRaises(ValueError):
                    memory.entries(db, root, thread=thread)
                with self.assertRaises(ValueError):
                    memory.put(db, root, "a", "群", thread=thread)
                with self.assertRaises(ValueError):
                    memory.remove(db, root, "a", thread=thread)
        self.assertEqual(memory.entries(db, root), [project])

    def test_required_fields_text_length_and_list_bounds(self):
        db, root = self.db, self.root
        body = "文" * 1500
        saved = memory.put(db, root, "a", " " + body + "\n")
        self.assertEqual(saved["text"], body)
        for field in ("root", "key", "text", "author"):
            for value in ("", " \n", "\x00", 42):
                args = dict(root=root, key="a", text="正文", author="林一")
                args[field] = value
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    memory.put(db, **args)
        with self.assertRaises(ValueError):
            memory.put(db, root, "a", body + "字")
        with self.assertRaises(ValueError):
            memory.remove(db, root, " ")
        for limit in (-1, 0, 65, True, 1.5, "2"):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                memory.entries(db, root, limit=limit)
        self.assertEqual(memory.entries(db, root), [saved])

    def test_caller_can_roll_back_all_changes(self):
        db, root = self.db, self.root
        original = memory.put(db, root, "a", "原文", thread="g")
        db.execute("BEGIN IMMEDIATE")
        memory.prepare(db)
        memory.remove(db, root, "a", thread="g")
        memory.put(db, root, "a", "工程")
        self.assertEqual(memory.entries(db, root, thread="g"), [])
        db.rollback()
        self.assertEqual(memory.entries(db, root, thread="g"), [original])
        self.assertEqual(memory.entries(db, root), [])
