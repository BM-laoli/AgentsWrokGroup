"""Local R11 E2E-001 through E2E-012. Use python -m unittest -v tests.local_r11."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from unittest.mock import patch

import webapp
from tests.local_r11_crash import FileMember
from tests.local_r11_harness import LocalCase, LocalMember, LocalStore, edit, reply, tool
from tests.r11_contention import EXIT, RecoveryCases
from tests.r11_subscriptions import DispatchCases, PressureCases
from tests.r11_workflows import AcceptanceCases, WaitCases


class RecoveryScenarios(RecoveryCases, LocalCase):
    """E2E-001, 006, 007, 009 and 011 use actual scheduler workers."""
    member = FileMember

    def crash(self, target):
        command = [sys.executable, "-s", "-B", "-X", "utf8", "-X", "no_debug_ranges",
                   "-m", "tests.local_r11_crash", str(self.folder), target.__name__]
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR")
               if k in os.environ}
        child = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], env=env, timeout=30)
        self.assertEqual(child.returncode, EXIT, target.__name__)


class Delegate(LocalMember):
    def action(self, latest, obs):
        if self.role == "方案":
            return reply("倒计时方案采用截止时间。")
        if self.name == "Atlas":
            if latest["sender"] == "林一":
                return reply("请在方案中补齐接口并回信", "Byte")
            return reply(obs[-1]["content"]) if obs else tool("read_file")
        if self.identity == "Nova":
            return reply(obs[-1]["content"], "Byte") if obs else tool("read_file")
        if self.role == "接口咨询":
            if "独立任务" in latest["text"]:
                return reply("你好")
            if latest["sender"] == "林一":
                return reply("请读取计时接口名称", "Nova")
            return reply(latest["text"])
        if not obs:
            return tool("read_file")
        if len(obs) == 1:
            return edit("【待补】", "【接口 start_timer】")
        return reply("请重读方案 " + obs[-1]["revision"], "Atlas")


class WaitScenarios(WaitCases, LocalCase):
    """E2E-002 and 003."""
    member = agenda_member = Delegate


class Engineer(LocalMember):
    def action(self, latest, obs):
        text = latest["text"]
        if self.name == "Atlas":
            if "执行记录" in text:
                codes = re.search(r"退出码分别为 (\d+)、(\d+)", text)
                return reply(" ".join(f"T{i} {'通过' if code == '0' else '返工'}"
                                      for i, code in enumerate(codes.groups(), 1)))
            return reply(text, "Mika" if "Mika" in text else "Byte")
        if self.name == "Pico":
            if "独立问候" in text:
                return reply("你好")
            if not obs:
                return tool("run_tests")
            report = obs[-1]
            if report["exit_code"] == 0:
                return reply(report["revision"] + " 通过")
            return reply(report["revision"] + " 失败，请修复到 seconds = 60 后送验", "Byte")
        if not obs:
            return tool("read_file")
        if len(obs) == 1:
            old = obs[-1]["content"].strip()
            new = re.search(r"seconds = \d+|smile = True", text)[0]
            return edit(old, new + "  # repaired" if old == "seconds = 61" else new)
        return reply("请验收 " + obs[-1]["revision"], "Pico")


class AcceptanceScenarios(AcceptanceCases, LocalCase):
    """E2E-004, 005 and 010 run the host-selected suite in a subprocess."""
    member = Engineer


class Calculator(LocalMember):
    def action(self, latest, obs):
        text = latest["text"]
        if self.can_dispatch:
            return dict(type="dispatch", targets=dict(re.findall(r"(\w+) 计算 (\d+\+\d+)", text)))
        if self.name == "Atlas":
            inputs = json.loads(text.splitlines()[-1])
            return reply(" ".join(f"{name} {inputs[name]}" for name in self.dispatch_members))
        a, b = re.search(r"(\d+)\+(\d+)", text).groups()
        return reply(str(int(a) + int(b)), "Atlas")


class DispatchScenarios(DispatchCases, LocalCase):
    """E2E-008 uses the real loopback submit and watch endpoints."""
    member = Calculator

    def make_server(self, members):
        self.enterContext(patch.object(webapp, "Store", LocalStore))
        self.enterContext(patch.object(webapp.Handler, "log_message", lambda *args: None))
        return webapp.make_server(0, self.store.path, root=self.root, members=members)


class BatchMember(LocalMember):
    def action(self, latest, obs):
        text = latest["text"]
        if obs:
            return reply(re.search(r"JOB\w+", text)[0])
        if self.name == "Pico":
            return tool("run_tests")
        if "append_log" in text:
            return tool("append_log", marker=re.search(r"LOG\d+", text)[0])
        return tool("read_file")


class PressureScenarios(PressureCases, LocalCase):
    """E2E-012 runs all sixty tasks, including twenty real snapshot suites."""
    member = BatchMember
    decision_label = "local decisions"
