"""Build raw DAG nodes from a decomposition and the host's selected member IDs."""
from graphlib import CycleError, TopologicalSorter
import re

from .decompose import REQUIRED_TOOLS, Step


def _text(value, field):
    if not isinstance(value, str) or not value.strip() or re.search(r"[\0\ud800-\udfff]", value):
        raise ValueError(f"{field}必须是有效的非空文本。")


def _node(goal, step, owner):
    # Match registry ID syntax. Membership and routing belong to the host.
    if not isinstance(owner, str) or not re.fullmatch(r"[^\W_][\w-]{0,63}", owner):
        raise ValueError(f"{step.key} 的负责人 ID 无效。")
    tools = REQUIRED_TOOLS[step.kind]
    rule = f"必须依次调用宿主指定的工具 {' → '.join(tools)}。" if tools else "不要调用工具。"
    task = step.prompt
    if step.kind == "summary" or goal not in task:
        task += f"\n原始需求（仅作上下文）\n{goal}"
    prompt = (f"本步任务 {step.key}（{step.kind}）\n{task}\n"
              f"{rule}直接返回本步的实际结果和未解决的问题，不要转派。")
    return dict(node_id=step.key, agent_id=owner, prompt=prompt, depends_on=list(step.after))


def build_plan(goal: str, steps: list[Step], assignments: dict[str, str], *, leader: str) -> list[dict]:
    """Preserve step order and join every terminal result once on the leader."""
    _text(goal, "原始需求")
    if not isinstance(steps, (list, tuple)) or not 1 <= len(steps) <= 12:
        raise ValueError("计划必须包含 1 到 12 个工作步骤。")
    keys = [f"s{i}" for i in range(1, len(steps) + 1)]
    if not isinstance(assignments, dict) or assignments.keys() != set(keys):
        raise ValueError("负责人分配必须与工作步骤一一对应。")

    nodes = []
    graph = TopologicalSorter()
    predecessors = set()
    for key, step in zip(keys, steps):
        if not isinstance(step, Step) or step.key != key:
            raise ValueError(f"工作步骤必须从 s1 连续编号，当前应为 {key}。")
        if not isinstance(step.kind, str) or step.kind == "summary" or step.kind not in REQUIRED_TOOLS:
            raise ValueError(f"{key} 的步骤类型无效。")
        _text(step.prompt, f"{key} 的任务说明")
        if not isinstance(step.after, tuple) or any(dep not in keys for dep in step.after):
            raise ValueError(f"{key} 的前置步骤无效。")
        if len(set(step.after)) != len(step.after):
            raise ValueError(f"{key} 的前置步骤重复。")
        graph.add(key, *step.after)
        predecessors.update(step.after)
        nodes.append(_node(goal, step, assignments[key]))
    try:
        graph.prepare()
    except CycleError as exc:
        raise ValueError("循环依赖 " + " → ".join(exc.args[1])) from None

    terminals = tuple(key for key in keys if key not in predecessors)
    summary = Step("summary", "summary", "对照原始需求汇总各分支的实际成果，说明验证结果和未验证项。", terminals)
    nodes.append(_node(goal, summary, leader))
    return nodes
