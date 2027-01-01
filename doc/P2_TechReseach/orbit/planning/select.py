"""Choose a worker by live tool access, then role, skill, load and stable ID."""
from dataclasses import replace
import re

from .decompose import REQUIRED_TOOLS, Step


_HINTS = {
    "analyze": r"分析|调研|评估|需求|方案|架构|规划|\b(analy|research|architect|planner)",
    "inspect": r"审查|审阅|评审|检查|排查|阅读|读取|\b(inspect|review|read|audit)",
    "edit": r"开发|编程|编码|编辑|修改|修复|实现|程序员|\b(dev\b|develop|coder|coding|edit|engineer|implement|programmer)",
    "test": r"测试|验收|验证|回归|质检|\b(test|qa\b|verif|quality|timer-check)",
}


def eligible(step: Step, member, *, can_ask=False) -> bool:
    """Recheck each tool in order. The leader handles summary outside selection."""
    if step.kind == "summary" or step.kind not in REQUIRED_TOOLS or member.permissions.mode == "Chat":
        return False
    if can_ask:
        # Check whether a grant could suffice. Never change a registered member.
        member = replace(member, approved_tools=REQUIRED_TOOLS[step.kind])
    observations = []
    for tool in REQUIRED_TOOLS[step.kind]:
        if member.permissions.mode == "Plan" and tool != "read_file":
            return False
        if tool not in member.tools(observations):
            return False
        observations.append({"name": tool})
    return True


def _matches(kind, label):
    text = (label or "").replace("_", " ")
    return re.search(_HINTS[kind], text, re.I | re.ASCII) is not None


def choose_member(step: Step, members, *, allowed, offline=(), loads=None) -> str:
    available = set(allowed).difference(offline)
    loads = loads or {}
    candidates = []
    for member_id, member in members.items():
        if member_id not in available or not eligible(step, member, can_ask=True):
            continue
        candidates.append((not _matches(step.kind, member.role),
                           not _matches(step.kind, member.skill),
                           loads.get(member_id, 0), member_id))
    if not candidates:
        raise ValueError(f"步骤 {step.key}（{step.kind}）没有符合条件的成员。")
    return min(candidates)[-1]
