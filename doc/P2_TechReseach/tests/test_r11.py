"""R11 uses the saved Flash profile for every model decision."""
import os
import unittest

if os.environ.get("ORBIT_LIVE") != "1":
    raise unittest.SkipTest("请使用 tests.batches --live R11 显式启用真实调用")

from tests.r11_acceptance import AcceptanceScenarios
from tests.r11_dispatch import DispatchScenarios
from tests.r11_recovery import RecoveryScenarios
from tests.r11_stress import PressureScenarios
from tests.r11_waits import WaitScenarios
