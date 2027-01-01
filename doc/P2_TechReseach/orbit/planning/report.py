"""File and test facts for a Planner summary after automatic repair."""
import ast
import json

from .. import dag
from .targets import target_for


def _symbols(source):
    functions, increments = {}, {}
    for node in ast.walk(ast.parse(source.decode("utf8"))):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and len(node.name) <= 48:
            functions.setdefault(node.name, []).append(ast.dump(node))
        if (isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add)
                and isinstance(node.target, ast.Attribute) and isinstance(node.target.value, ast.Name)
                and node.target.value.id == "self" and len(node.target.attr) <= 48
                and isinstance(node.value, ast.Constant) and type(node.value.value) is int
                and 0 <= node.value.value <= 999999):
            increments.setdefault(node.target.attr, []).append(node.value.value)
    return functions, increments


def python_changes(before, after):
    """Describe only recognizable changes in the two locked snapshots. No source excerpts."""
    try:
        old, prior = _symbols(before)
        new, current = _symbols(after)
    except (SyntaxError, ValueError, RecursionError):
        return ""
    parts = [name for name in old if name in new and new[name] != old[name]][:4]
    for name, values in current.items():
        previous = prior.get(name, [])
        if len(previous) == len(values) == 1 and previous != values:
            parts.append(f"{name} 增量 {previous[0]} → {values[0]}")
    return "、".join(parts[:8])


def repair_facts(db, plan, rules):
    """Only accepted progress for this DAG and the current successful edits count."""
    receipts = db.execute("""SELECT r.detail FROM dag_receipts r JOIN dag_attempts a USING(attempt_id)
        WHERE a.graph_id=? AND a.state='suspended' AND r.accepted=1 AND r.kind='progress'
        AND json_extract(r.detail,'$.repair_id') IS NOT NULL ORDER BY r.seq""", (plan,))
    failures = {item["repair_id"]: item for item in (json.loads(row[0]) for row in receipts)}
    if not failures:
        return []
    nodes = dag.describe(db, plan)["nodes"]
    lines, retested = [], set()
    for node in sorted((n for n in nodes if n["state"] == "done"), key=lambda n: n["finished"]):
        key, result = node["node_id"], node["result"]
        kind = rules["kinds"].get(key)
        if key not in failures and kind not in ("edit", "test"):
            continue
        path = target_for(rules, key)
        version = result["revision"]
        if kind == "test":
            action = "复测" if key in retested else "测试"
            lines.append(f"{path} 版本 {version} {action}通过（退出码 {result['exit_code']}）")
            continue
        if key in failures:
            failed = failures[key]
            retested.add(node["parent_id"])
            names = "、".join(s.split()[0] for s in failed.get("failures", "").splitlines() if s.strip())
            line = f"{path} 版本 {failed['revision']} 测试失败（退出码 {failed['exit_code']}）"
            lines.append(line + (f"，失败用例 {names}" if names else ""))
        action = "返工修改" if key in failures else "修改"
        change = result.get("changes")
        versions = f"{result['previous']} → {version}" if result.get("previous") else version
        lines.append(f"{node['agent_id']} {action} {path}（{versions}）" + (f"，变更涉及 {change}" if change else ""))
    return lines if retested else []


def checked_summary(lines, body):
    """Allow ordering and bullet formatting, never additional unverified claims."""
    proposed = [s.strip().removeprefix("- ").rstrip("。") for s in body.splitlines() if s.strip()]
    if sorted(proposed) == sorted(lines):
        return body, "agent"
    return "宿主核验结果\n" + "\n".join(lines), "host"
