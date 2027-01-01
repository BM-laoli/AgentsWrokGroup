"""Live R11 cases. Gates observe real decisions and real filesystem operations."""
import os
import unittest

if os.environ.get("ORBIT_LIVE") != "1":
    raise unittest.SkipTest("R11 仅在 ORBIT_LIVE=1 时使用真实 DeepSeek Flash")

import multiprocessing

from orbit.agent import PythonAgent
from orbit.store import Store
from tests.live import PROFILE, Trial
from tests.r11_common import FlashCase
from tests.r11_contention import EXIT, RecoveryCases


class RecoveryScenarios(RecoveryCases, FlashCase):
    member = PythonAgent

    def crash(self, target):
        process = multiprocessing.get_context("spawn").Process(target=target, args=(self.root, self.store.path, child_store, PythonAgent, Trial))
        process.start()
        try:
            process.join(420)
            self.assertEqual(process.exitcode, EXIT, "服务未在指定边界退出")
        finally:
            if process.is_alive():
                process.kill()
                process.join()
            process.close()


def child_store(path):
    store = Store(path, profile_path=PROFILE)
    cfg = store.config()
    if not (cfg.get("read_only") and cfg["model"] == "deepseek-flash"
            and cfg["base_url"].rstrip("/") == "https://api.deepseek.com"):
        raise AssertionError("崩溃进程必须使用只读 Flash 配置")
    return store
