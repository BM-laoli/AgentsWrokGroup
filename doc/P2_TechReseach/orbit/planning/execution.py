"""Bind an admitted plan to the current run and act on host tool receipts."""
from dataclasses import replace
import json

import demo
from .. import dag, human, tasks
from ..acceptance import completed_test
from ..agent import ModelError
from .adjust import adjust
from .decompose import Step, REQUIRED_TOOLS
from .select import eligible
from .targets import target_for


def _kind(rules, key):
    return "edit" if key.startswith("repair-") else rules["kinds"].get(key)


def bind(db, job, member, registry):
    """Only planner jobs get a fixed tool sequence and return address."""
    row = db.execute("""SELECT j.node_id, json_extract(p.request,'$.planner'), j.plan_id
                        FROM plan_jobs j JOIN plans p ON j.plan_id=p.id
                        WHERE j.task_id=?""", (job["task_id"],)).fetchone()
    if not row or not row[1]:
        return member
    key, rules = row[0], json.loads(row[1])
    leader = rules["leader"]
    kind = _kind(rules, key)
    owner = registry.get(leader)
    if not owner or leader not in member.peers:
        raise ModelError("计划统筹人已离开，停止执行。")
    member = replace(member, approved_tools=human.granted_tools(db, job, member))
    if kind == "summary":
        if job["agent"] != leader:
            raise ModelError("只有原统筹人可以汇总。")
        target = demo.USER
    else:
        if (not owner.dispatch_enabled or job["agent"] not in owner.dispatch_members
                or not eligible(Step(key, kind, ""), member)):
            raise ModelError("计划成员或执行权限已变化，停止执行。")
        target = leader
    required = REQUIRED_TOOLS[kind]
    if required and (job["filename"] or demo.FILE) != target_for(rules, key):
        raise ModelError("任务目标文件与计划不一致。")
    if ((member.required_tools and member.required_tools != required)
            or member.reply_target not in (None, target)):
        raise ModelError("计划与已有的执行约束冲突。")
    if key.startswith("repair-"):
        # The failing test, not the next read, determines which version is repairable.
        receipt = db.execute("""SELECT json_extract(r.detail,'$.revision') FROM dag_receipts r
                                JOIN dag_attempts a USING(attempt_id)
                                WHERE a.graph_id=? AND a.state='suspended' AND r.accepted=1
                                AND r.kind='progress' AND json_extract(r.detail,'$.repair_id')=?
                                ORDER BY r.seq DESC LIMIT 1""", (row[2], key)).fetchone()
        if not receipt or not receipt[0] or member.edit_base_revision not in (None, receipt[0]):
            raise ModelError("缺少与本次返工匹配的测试版本。")
        member = replace(member, edit_base_revision=receipt[0])
    return replace(member, required_tools=required, reply_target=target, can_dispatch=False)


def _edit_result(db, job, body):
    # edit_file returns a basename. Its host write intent binds both revisions to the full path.
    rows = db.execute("""SELECT payload FROM events WHERE task_id=? AND run_id=?
                         AND (json_extract(payload,'$.type')='write_intent' OR
                              (json_extract(payload,'$.type')='engineering'
                               AND json_extract(payload,'$.name')='edit_file'))
                         ORDER BY seq DESC LIMIT 2""", (job["task_id"], job["id"])).fetchall()
    if len(rows) != 2:
        raise ValueError("缺少本步骤的文件修改回执。")
    report, intent = (json.loads(row[0]) for row in rows)
    filename = job["filename"] or demo.FILE
    if (intent["type"] != "write_intent" or intent.get("path") != filename
            or report["type"] != "engineering" or report.get("path") != filename.replace("\\", "/").split("/")[-1]
            or not report.get("previous") or not report.get("revision")
            or report["revision"] == report["previous"] or report["previous"] != intent.get("previous")
            or report["revision"] != intent.get("expected")):
        raise ValueError("缺少本步骤的文件修改回执。")
    return dict(previous=report["previous"], revision=report["revision"], message=body,
                changes=intent.get("changes", ""))


def _upstream_edit(db, plan, test, rules):
    """Only an edit consumed by this test can authorize a repair."""
    filename = target_for(rules, test)
    nodes = {n["node_id"]: n for n in dag.describe(db, plan)["nodes"]}
    pending = list(nodes[test]["sources"])
    seen, edits = set(), []
    while pending:
        key = pending.pop()
        if key not in seen:
            seen.add(key)
            node = nodes[key]
            if _kind(rules, key) == "edit" and target_for(rules, key) == filename:
                edits.append(node)
            pending.extend(node["sources"])
    return max(edits, key=lambda n: n["finished"], default=None)


def complete(db, job, link, body):
    """Complete or suspend before the scheduler scans ready nodes. No model verdicts."""
    rules = json.loads(link["planner"])
    plan, key, attempt = link["plan_id"], link["node_id"], link["attempt_id"]
    kind = _kind(rules, key)
    result = body
    if kind == "edit":
        result = _edit_result(db, job, body)
    elif kind == "test":
        report = completed_test(db, job["task_id"], job["filename"] or demo.FILE)
        if not report or report["run_id"] != job["id"] or report["generation"] != job["generation"]:
            raise ValueError("缺少当前执行轮次的完整测试回执。")
        edit = _upstream_edit(db, plan, key, rules)
        if edit and (report["revision"] != edit["result"]["revision"]
                     or ("filenames" in rules and report["path"] != edit["result"].get("path"))):
            raise ValueError("测试路径或版本与上游修改不一致，停止自动处理。")
        if report["exit_code"] and edit and rules["max_repairs"]:
            remaining = db.execute("SELECT remaining FROM plan_budget WHERE plan_id=?", (plan,)).fetchone()[0]
            # One edit (read, edit, reply), one retest (test, reply), one summary.
            if remaining < 6:
                raise ValueError("共享预算不足以完成修复、复测和汇总。")
        child = adjust(db, plan, attempt, report=report, editor=edit and edit["agent_id"],
                       max_repairs=rules["max_repairs"])
        if child:
            tasks.append(db, job["thread"], job["task_id"], job["id"],
                         dict(type="replan", plan_id=plan, node_id=key, repair=child,
                              revision=report["revision"], exit_code=report["exit_code"]))
            return
        result = dict(source="run_tests", revision=report["revision"], exit_code=report["exit_code"])
    if "filenames" in rules and kind in ("edit", "test"):
        result["path"] = job["filename"] or demo.FILE
    dag.complete(db, attempt, result)
