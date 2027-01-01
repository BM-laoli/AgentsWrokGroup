"""Deterministic planning for short engineering requests."""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Step:
    key: str
    kind: str
    prompt: str
    after: tuple[str, ...] = ()
    filename: str | None = None


REQUIRED_TOOLS = {
    "analyze": (),
    "inspect": ("read_file",),
    "edit": ("read_file", "edit_file"),
    "test": ("run_tests",),
    "summary": (),
}


_MAX_GOAL = 512
_MAX_STEPS = 8

# A qualification anywhere can change the meaning of an earlier imperative.
_CAUTION = re.compile(
    r"[?？“”‘’「」\"'\x60]|无需|禁止|别|勿|不(?:要|用|必|得|允许|能|应|许|可|改|修|动|写|执行|做|作|跑|测)"
    r"|只读|仅供|[只仅](?:做|作)?分析|举例|为例|例子|示例|例如|比如|示范|讨论|建议|方案|思路|计划|方法|步骤|可行性"
    r"|如何|怎么|什么|是否|能否|如果|假设|若|必要时|或|还是|吗|呢"
    r"|\b(?:no|not|never|without|example|discuss|plan|how|whether|if|or)\b", re.I)

# Preserve the connector to distinguish parallel work from the next stage.
_SPLIT = re.compile(
    r"\s*(?:[，,；;。\n]\s*)?(同时|并行|然后|接着|随后|最后|再|并且|并(?!发)"
    r"|\b(?:and then|and|then|meanwhile|in parallel)\b)\s*|\s*[，,；;。\n]\s*", re.I)
_PARALLEL = ("同时", "并行", "meanwhile", "in parallel")
_ACTION = re.compile(
    r"(?:请帮我|请|帮我|麻烦|please\s+)?\s*(?:首先|先|first\s+)?\s*"
    r"(?:(?P<analyze>(?:分析|评估|梳理|analy[sz]e\s+).+)"
    r"|(?P<inspect>(?:检查|查看|读取|阅读|排查|(?:inspect|read|check)\s+).+)"
    r"|(?P<edit>(?:修复|修正|修改|调整|(?:fix|edit|modify)\s+)\s*[\w./\\-]*\w[\w ./\\-]*)"
    r"|(?P<test>复测|重测|(?:运行|执行|跑)(?:单元|回归)?测试|(?:re)?run (?:the )?tests?|retest))", re.I)


def decompose(goal: str) -> list[Step]:
    """Plan only explicit actions. Unclear requests stay entirely tool-free."""
    return _decompose(goal, None)


def decompose_files(goal: str, filenames: list[str]) -> list[Step]:
    """Expand tool actions within the host's normalized file scope."""
    if not isinstance(filenames, (list, tuple)) or not filenames:
        raise ValueError("请指定非空的文件列表。")
    return _decompose(goal, filenames)


# Match whole path-like tokens, including unknown names and traversal attempts.
_PATH = re.compile(r"[a-zA-Z0-9_-]*[./\\][a-zA-Z0-9_./\\-]*")


def _decompose(goal, filenames):
    if not isinstance(goal, str) or len(goal) > _MAX_GOAL or not goal.strip():
        raise ValueError(f"规划目标必须是非空字符串，最多 {_MAX_GOAL} 个字符")
    if any(not c.isprintable() and c not in "\r\n\t" for c in goal):
        raise ValueError("规划目标包含无效字符")
    goal = goal.strip()
    fallback = [Step("s1", "analyze", "仅分析原始需求，不执行任何操作。")]
    if _CAUTION.search(goal):
        return fallback

    parts = _SPLIT.split(goal.rstrip("。.!！"))
    clauses, connectors = parts[::2], [None] + parts[1::2]
    if len(clauses) > _MAX_STEPS:
        raise ValueError(f"规划目标最多可拆为 {_MAX_STEPS} 步")

    steps = []
    previous, stage = {}, {}
    for clause, connector in zip(clauses, connectors):
        clause = clause.strip()
        refs = list(_PATH.finditer(clause)) if filenames is not None else []
        paths = [ref.group().replace("\\", "/") for ref in refs]
        if paths:
            if any(path not in filenames for path in paths) or len(set(paths)) != len(paths):
                return fallback
            if any(clause[a.end():b.start()].strip() not in ("和", "与", "、", "及")
                   for a, b in zip(refs, refs[1:])):
                return fallback
            head, tail = clause[:refs[0].start()], clause[refs[-1].end():]
            match = _ACTION.fullmatch(head + paths[0] + tail)
            if not match:
                # 运行 src/a.py 的测试 / 对 src/a.py 运行测试 / 运行测试 src/a.py
                test = head.rstrip().removesuffix("对") + tail.lstrip().removeprefix("的")
                match = _ACTION.fullmatch(test.strip())
                if not match or match.lastgroup != "test":
                    return fallback
        else:
            match = _ACTION.fullmatch(clause)
        if not match:
            return fallback
        kind = match.lastgroup
        if kind == "edit" and clause.endswith(("记录", "历史", "说明", "风险", "影响", "原因")):
            return fallback

        # Siblings share all predecessors. Never assume a concurrent edit is independent.
        if (connector or "").lower() in _PARALLEL:
            if filenames is None and "edit" in (kind, steps[-1].kind):
                return fallback
        else:
            previous, stage = stage, {}
        targets = [None]
        if filenames is not None and kind != "analyze":
            targets = paths or filenames
            if kind == "test" and not paths:
                targets = [p for p in filenames if p.lower().endswith(".py")]
                if not targets:
                    raise ValueError("已有本地测试工具需要 Python 文件。")
        if len(steps) + len(targets) > _MAX_STEPS:
            raise ValueError(f"规划目标最多可拆为 {_MAX_STEPS} 步")
        for target in targets:
            if filenames is not None and any(
                s.key in stage and s.filename == target and "edit" in (kind, s.kind) for s in steps
            ):
                return fallback
            key = f"s{len(steps) + 1}"
            prompt = clause
            if target is not None:
                prompt = head + target + tail if paths else f"{clause}（仅操作 {target}）"
            stage[key] = prompt
            if previous and kind in ("edit", "test"):
                prompt += f"（前置任务为「{'、'.join(previous.values())}」）"
            steps.append(Step(key, kind, prompt, tuple(previous), target))
    return steps
