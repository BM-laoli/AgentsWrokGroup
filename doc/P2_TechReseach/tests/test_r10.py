"""Real provider integration, enabled explicitly by tests.batches --live."""
import os
import unittest

if os.environ.get("ORBIT_LIVE") != "1":
    raise unittest.SkipTest("请显式启用真实模型测试")

from tests.r10_runtime import RuntimeTests
from tests.r10_limits import LimitTests
