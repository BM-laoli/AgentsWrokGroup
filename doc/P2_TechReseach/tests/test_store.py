import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from orbit.store import Store, win32crypt

URL = "https://example.invalid/v1"
KEY = "only-a-local-unit-test-value"


class StoreTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "data" / "test.sqlite"
        self.store = Store(self.path)

    def test_config_reuse_requires_same_endpoint(self):
        self.assertEqual(self.store.config(), dict(base_url="", model="", has_key=False, key_saved=False))
        with self.assertRaises(ValueError):
            self.store.credentials()
        with self.assertRaises(ValueError):
            self.store.save_config(URL, "first")
        self.store.save_config(URL, "first", KEY)
        self.store.save_config(URL, "second")
        with self.assertRaises(ValueError):
            self.store.save_config(URL + "/other", "third", " ")
        self.assertEqual(self.store.credentials(), dict(base_url=URL, model="second", api_key=KEY))
        self.store.save_config(URL + "/other", "third", "replacement")
        self.assertEqual(self.store.credentials()["api_key"], "replacement")

    @unittest.skipIf(win32crypt is None, "Windows DPAPI unavailable")
    def test_dpapi_reopen_and_endpoint_binding(self):
        self.store.save_config(URL, "demo", KEY)
        other = Store(self.path)
        self.assertEqual(other.config(), dict(base_url=URL, model="demo", has_key=True, key_saved=True))
        self.assertEqual(other.credentials()["api_key"], KEY)
        self.assertNotIn(KEY.encode(), self.path.read_bytes())
        with closing(sqlite3.connect(self.path)) as db, db:
            blob = db.execute("SELECT protected_key FROM config").fetchone()[0]
            self.assertIsInstance(blob, bytes)
            db.execute("UPDATE config SET base_url = ?", (URL + "/other",))
        self.assertFalse(other.config()["has_key"])
        with self.assertRaises(ValueError):
            other.credentials()

    @patch("orbit.store.win32crypt", None)
    def test_memory_only_without_dpapi(self):
        self.store.save_config(URL, "demo", KEY)
        self.store.save_config(URL, "next")
        self.assertEqual(self.store.config(), dict(base_url=URL, model="next", has_key=True, key_saved=False))
        self.assertEqual(self.store.credentials()["api_key"], KEY)
        self.assertNotIn(KEY.encode(), self.path.read_bytes())
        other = Store(self.path)
        self.assertFalse(other.config()["has_key"])
        with self.assertRaises(ValueError):
            other.save_config(URL, "again")
        self.store.clear_config()
        with self.assertRaises(ValueError):
            self.store.credentials()

    @unittest.skipIf(win32crypt is None, "Windows DPAPI unavailable")
    def test_failed_protection_cannot_reuse_previous_blob(self):
        self.store.save_config(URL, "demo", "previous")
        with patch.object(win32crypt, "CryptProtectData", side_effect=OSError):
            self.store.save_config(URL, "demo", KEY)
        self.assertEqual(self.store.credentials()["api_key"], KEY)
        self.assertFalse(self.store.config()["key_saved"])
        self.assertFalse(Store(self.path).config()["has_key"])
        self.assertNotIn(KEY.encode(), self.path.read_bytes())

    def test_history_survives_clear_and_reopen(self):
        first = dict(type="message", agent="林一", text="@Pico " + "计时" * 24)
        second = dict(type="message", agent="林一", text="@Atlas 另一条")
        reply = dict(type="message", agent="Pico", text="@Byte 修复", data={"driftSeconds": 42})
        self.store.append("a", first)
        self.store.append("b", second)
        self.store.append("a", reply)
        self.store.save_config(URL, "demo", KEY)
        self.store.clear_config()
        other = Store(self.path)
        self.assertFalse(other.config()["has_key"])
        self.assertEqual(other.events("a"), [first, reply])
        self.assertEqual(other.events("b"), [second])
        self.assertEqual(other.events("missing"), [])
        self.assertEqual(other.sessions(), [
            dict(id="a", title=first["text"][:40]), dict(id="b", title=second["text"])
        ])

    def test_parallel_writers(self):
        def post(index):
            self.store.append("same", dict(type="message", agent="林一", text=str(index)))

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(post, range(12)))
        self.assertCountEqual([e["text"] for e in self.store.events("same")], map(str, range(12)))
