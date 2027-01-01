"""R11 live fixtures. Keep projects, transcripts and credentials isolated."""
from contextlib import closing
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

if os.environ.get("ORBIT_LIVE") != "1":
    raise unittest.SkipTest("R11 需要显式启用真实 Flash 请求")

from orbit.scheduler import Scheduler
from orbit.store import Store
from tests.live import PROFILE, SOURCE, Trial


class FlashCase(unittest.TestCase):
    trial = Trial
    source = SOURCE

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.store = Store(self.root / "r11.sqlite3", profile_path=PROFILE)
        cfg = self.store.config()
        self.assertTrue(cfg["has_key"] and cfg.get("read_only"))
        self.assertEqual(cfg["model"], "deepseek-flash")
        self.assertTrue(cfg["base_url"].rstrip("/") == "https://api.deepseek.com")

    def start(self, members=None, capacities=None, *, manual=False, **kwargs):
        self.q = self.enterContext(closing(Scheduler(self.store, capacities, members=members, **kwargs)))
        self.t = Trial(self.q, self.root)
        if not manual:
            self.q.start()
        return self.q

    def bind(self, thread="group"):
        self.q.collaboration.configure(thread, self.root, {k:k for k in self.q.members},
            global_skills=[Path(__file__).resolve().parents[1] / "skills" / v.skill
                           for v in self.q.members.values() if v.skill])

    def errors(self, thread="group"):
        return [e["message"] for e in self.t.events(thread) if e["type"]=="error"]
