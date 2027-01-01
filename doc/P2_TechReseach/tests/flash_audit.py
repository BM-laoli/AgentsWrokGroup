"""Meter real one-shot Pi subprocesses. No provider shims or stored replies."""
from copy import deepcopy
from dataclasses import dataclass
import os
import re
import sys
import threading
from time import monotonic
import unittest

if os.environ.get("ORBIT_LIVE") != "1":
    raise unittest.SkipTest("请显式启用 DeepSeek Flash 复验")

from orbit.agent import BRIDGE, ModelError, PythonAgent, pi
from orbit.run_limits import Limits
from tests.r11_common import FlashCase as IsolatedCase


CAPS = {
    "MSG-017": 2, "MSG-018": 4,
    "QUE-001": 4, "QUE-002": 5, "QUE-003": 2, "QUE-008": 22,
    "QUE-009": 1, "QUE-015": 3, "QUE-026": 1, "REC-005": 2, "MSG-002": 2,
    "QUE-014": 6, "LCK-001": 8, "LCK-002": 6, "LCK-008": 9,
    "QUE-004": 8, "QUE-006": 6, "QUE-007": 4, "QUE-010": 7, "QUE-016": 3,
    "QUE-017": 2, "QUE-018": 3, "QUE-019": 4, "QUE-020": 3,
    "QUE-029": 303,
}


@dataclass(frozen=True)
class FlashAgent(PythonAgent):
    instruction: str = ""

    def instructions(self, roster):
        return super().instructions(roster) + "\n" + self.instruction


_active = None
_installed = False


def _before_spawn(event, args):
    # Python audit hooks cannot be removed. Register once per test process
    # and stay dormant outside the metered cases.
    if event != "subprocess.Popen" or _active is None:
        return
    _, argv, _, env = args
    # CPython passes a joined command line on Windows and argv on POSIX.
    if isinstance(argv,(str,list,tuple)) and str(BRIDGE) in argv:
        _active.admit(env)


class Meter:
    def __init__(self, case):
        self.case = case
        self.calls = []
        self.limit = CAPS[case]
        self.local = threading.local()
        self.lock = threading.Lock()
        self.blocked = self.running = self.peak = self.success = 0

    def observe(self, frame, event, result):
        # Snapshot the same sanitized request the real SDK receives. Capture
        # end time before the test's request_audit response barrier can hold it.
        if event not in ("call","return") or frame.f_code is not pi.__code__:
            return
        if event == "call":
            self.local.pending = deepcopy(frame.f_locals["request"])
            self.local.current = None
        elif self.local.current is not None:
            with self.lock:
                self.local.current["ended"] = monotonic()
                self.running -= 1
                self.success += int(isinstance(result,dict) and result.get("type") in ("message","tool","dispatch"))
            self.local.current = None

    def admit(self, env):
        with self.lock:
            request = getattr(self.local,"pending",None)
            if (not request or len(self.calls)>=self.limit or not env
                    or env.get("ORBIT_MODEL")!="deepseek-flash"
                    or env.get("ORBIT_API_BASE","").rstrip("/")!="https://api.deepseek.com"
                    or not env.get("ORBIT_API_KEY")):
                self.blocked += 1
                raise ModelError("Flash 复验调用已拦截，请检查配置或用例调用上限。")
            self.local.pending = None
            self.local.current = dict(request,started=monotonic(),ended=None)
            self.calls.append(self.local.current)
            self.running += 1
            self.peak = max(self.peak,self.running)


class FlashCase(IsolatedCase):
    def setUp(self):
        super().setUp()
        CAPS.update(getattr(sys.modules[type(self).__module__], "CAPS", {}))
        global _active, _installed
        if not _installed:
            sys.addaudithook(_before_spawn)
            _installed = True
        case = re.match(r"test_([a-z]+_\d{3})",self._testMethodName)[1].upper().replace("_","-")
        self.assertIsNone(_active,"请在不同进程运行并行批次")
        self.meter = _active = Meter(case)
        self.calls = self.meter.calls
        self.addCleanup(self._finish_meter)
        self.addCleanup(threading.setprofile,threading.getprofile())
        self.addCleanup(sys.setprofile,sys.getprofile())
        threading.setprofile(self.meter.observe)
        sys.setprofile(self.meter.observe)

    def start(self,*args,**kwargs):
        kwargs.setdefault("limits",Limits(retries=0))
        return super().start(*args,**kwargs)

    def _finish_meter(self):
        global _active
        _active = None
        m = self.meter
        print(f"{m.case} deepseek-flash started={len(m.calls)}/{m.limit} "
              f"valid={m.success} peak={m.peak} blocked={m.blocked}",flush=True)
        self.assertEqual((len(m.calls),m.success,m.running,m.blocked),(m.limit,m.limit,0,0))
