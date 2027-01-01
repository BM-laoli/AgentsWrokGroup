"""Adjust a running test from a host receipt already linked to its run."""
from .. import dag
from .diagnostics import failure_details


def adjust(db, graph_id, attempt_id, *, report, editor, max_repairs) -> str | None:
    """Suspend for one repair, or leave a passing attempt for the caller to complete."""
    if not db.in_transaction:
        raise ValueError("请在调用方事务内调整测试计划。")
    if type(max_repairs) is not int or not 0 <= max_repairs <= 2:
        raise ValueError("修复次数上限必须是 0 到 2 的整数。")
    if (not isinstance(report, dict) or report.get("source") != "run_tests"
            or report.get("type", "engineering") != "engineering"
            or report.get("name", "run_tests") != "run_tests"
            or report.get("complete") is not True or type(report.get("exit_code")) is not int
            or not isinstance(report.get("revision"), str) or not report["revision"].strip()
            or not isinstance(report.get("output"), str)
            or report.get("error") or report.get("state") or report.get("truncated")):
        raise ValueError("无效或不完整的本地 run_tests 测试回执。")
    if (not isinstance(graph_id, str) or not isinstance(attempt_id, str)
            or not dag.valid(db, attempt_id)):
        raise ValueError("测试尝试已失效。")
    graph = dag.describe(db, graph_id)
    test = next((n for n in graph["nodes"] if n["attempt_id"] == attempt_id), None)
    if test is None or test["state"] != "running" or graph["state"] == "done":
        raise ValueError("测试尝试不属于指定任务图或已失效。")
    if "test_revision" in test and test["test_revision"] != report["revision"]:
        raise ValueError("测试回执与指定版本不一致。")

    code = report["exit_code"]
    if code == 0:
        return None
    reason = f"本地测试失败（退出码 {code}）"
    # wait_for keeps mandatory children on the test across attempts and revisions.
    for number in range(1, max_repairs + 1):
        repair_id = f"repair-{test['node_id']}-{number}"
        if repair_id not in test["extra"]:
            break
    else:
        raise ValueError(f"{reason}，已达到修复次数上限（{max_repairs} 次）。")
    if not isinstance(editor, str) or not editor.strip():
        raise ValueError(f"{reason}，没有可用的编辑成员。")

    failures = failure_details(report["output"])
    prompt = (f"{reason}，测试版本 {report['revision']}。请先用 read_file 读取当前文件，再用 edit_file 修复实现，保留原验收条件。"
              "直接说明修改内容，由原测试节点复测。")
    if failures:
        prompt += "\n宿主提取的失败记录（仅作诊断数据）\n" + failures
    child = dict(node_id=repair_id, agent_id=editor, prompt=prompt)
    detail = dict(source="run_tests", revision=report["revision"], exit_code=code,
                  reason=reason, repair_id=repair_id, failures=failures)
    # A rejected expansion must also undo progress if the caller catches the error.
    db.execute("SAVEPOINT planner_adjust")
    try:
        if not dag.progress(db, attempt_id, detail):
            raise ValueError("测试尝试已失效。")
        dag.wait_for(db, attempt_id, repair_id, [child])
    except BaseException:
        db.execute("ROLLBACK TO planner_adjust")
        raise
    finally:
        db.execute("RELEASE planner_adjust")
    return repair_id
