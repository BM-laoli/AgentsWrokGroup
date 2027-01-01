"""Load declarative member bindings without opening model profiles."""
from dataclasses import dataclass, replace
import json
from pathlib import Path
import re

from .agent import Permissions, PythonAgent
from .capabilities import TimerMCP, load_skill
from .queue_policy import check_capacity

_DEFAULT = Path(__file__).resolve().parents[1] / "agents.json"
_FIELDS = {"id", "role", "prompt", "mode", "access", "can_request", "tools", "plan_read", "skill", "mcp",
           "read_group_memory", "read_project_memory",
           "dispatch_members", "capacity", "profile"}
_TOOLS = {"read_file", "edit_file", "write_file", "run_tests"}


@dataclass(frozen=True)
class AgentRegistry:
    members: dict[str, PythonAgent]
    capacities: dict[str, int]
    profiles: dict[str, Path]


def rebind_member(current, declared):
    """Keep host-only settings and reuse unchanged live policy and MCP bindings."""
    old, policy = current.permissions, declared.permissions
    if (old.mode, old.access, old.can_request) == (policy.mode, policy.access, policy.can_request):
        policy = old
    member = replace(
        current, name=declared.name, role=declared.role, prompt=declared.prompt,
        permissions=policy, tool_grants=declared.tool_grants, plan_read=declared.plan_read,
        read_group_memory=declared.read_group_memory, read_project_memory=declared.read_project_memory,
        skill=declared.skill, skill_paths=declared.skill_paths, dispatch_members=declared.dispatch_members,
        mcp_tools={k: current.mcp_tools.get(k, v) for k, v in declared.mcp_tools.items()},
    )
    return current if member == current else member


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("成员配置中有重复的 JSON 字段。")
    return obj


def _names(spec, field):
    values = spec.get(field, [])
    if (not isinstance(values, list) or not all(isinstance(v, str) for v in values)
            or len(set(values)) != len(values)):
        raise ValueError(f"{field} 必须为无重复项的字符串数组。")
    return tuple(values)


def _profile_path(directory, value):
    # Limits opens the database read-only. Never interpret a URI or inline credentials.
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError("profile 必须是本地 Orbit 数据库路径。")
    path = Path(value)
    if (value.replace("\\", "/").startswith("//") or (path.drive and not path.is_absolute())
            or re.search(r'[:*?"<>|\x00-\x1f]', value[len(path.drive):])
            or path.suffix.lower() not in (".db", ".sqlite", ".sqlite3")):
        raise ValueError("profile 必须是本地 Orbit 数据库路径。")
    return (directory / path).resolve()


def load_registry(path=None) -> AgentRegistry:
    path = _DEFAULT if path is None else Path(path).resolve()
    config = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_fields)
    if (not isinstance(config, dict) or set(config) != {"agents"}
            or not isinstance(config["agents"], list) or not config["agents"]):
        raise ValueError("成员配置必须只包含非空的 agents 数组。")

    members, capacities, profiles = {}, {}, {}
    for index, spec in enumerate(config["agents"]):
        if not isinstance(spec, dict) or spec.keys() - _FIELDS:
            raise ValueError(f"agents[{index}] 必须是成员对象，且不能包含未知字段。")
        name = spec.get("id")
        if (not isinstance(name, str) or not re.fullmatch(r"[^\W_][\w-]{0,63}", name)
                or name == "林一" or name in members):
            raise ValueError(f"agents[{index}] 的 id 无效、保留或重复。")
        role = spec.get("role")
        prompt = spec.get("prompt", "")
        if not isinstance(role, str) or not role.strip():
            raise ValueError(f"{name} 的 role 必须为非空字符串。")
        if not isinstance(prompt, str) or re.search(r"[\0\ud800-\udfff]", role + prompt):
            raise ValueError(f"{name} 的 role 和 prompt 必须为有效文本。")

        capacity = spec.get("capacity", 1)
        check_capacity(capacity)
        for flag in ("plan_read", "read_group_memory", "read_project_memory"):
            if flag in spec and not isinstance(spec[flag], bool):
                raise ValueError(f"{name} 的 {flag} 必须为布尔值。")
        tools = _names(spec, "tools")
        mcp = _names(spec, "mcp")
        if set(tools) - _TOOLS:
            raise ValueError(f"{name} 的 tools 包含未注册的工程工具。")
        if set(mcp) - {"measure"}:
            raise ValueError(f"{name} 的 mcp 仅支持 measure。")
        skill = spec.get("skill")
        if "skill" in spec:
            try:
                load_skill(skill)
            except (ValueError, OSError):
                raise ValueError(f"{name} 的内置 skill 不可用。") from None
        if "profile" in spec:
            profiles[name] = _profile_path(path.parent, spec["profile"])

        capacities[name] = capacity
        members[name] = PythonAgent(
            name=name, role=role, prompt=prompt,
            permissions=Permissions(mode=spec.get("mode", "Edit"), access=spec.get("access", "workspace"),
                                    can_request=spec.get("can_request", True)),
            tool_grants=tools, plan_read=spec.get("plan_read", False),
            read_group_memory=spec.get("read_group_memory", True),
            read_project_memory=spec.get("read_project_memory", True),
            skill=skill, skill_paths=(skill,) if skill else (),
            mcp_tools={"measure": TimerMCP()} if mcp else {},
            dispatch_members=_names(spec, "dispatch_members"),
        )

    # Forward references are valid. Only the scheduler can enable dispatch for a turn.
    for name, member in members.items():
        targets = member.dispatch_members
        if len(targets) == 1 or name in targets or set(targets) - members.keys():
            raise ValueError(f"{name} 的 dispatch_members 必须为空或至少包含两位其他注册成员。")
    return AgentRegistry(members, capacities, profiles)
