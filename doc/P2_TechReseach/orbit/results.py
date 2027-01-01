"""Read deliverable replies and host write or test receipts from the caller's transaction."""
import json

import demo
from . import dag
from .acceptance import completed_test
from .planning.targets import target_for


def _proof(db, task, path):
    report = completed_test(db, task, path)
    if (not path.lower().endswith(".py") or not report or report["exit_code"] != 0
            or not isinstance(report["revision"], str) or not isinstance(report["call_id"], str)
            or type(report["generation"]) is not int):
        raise ValueError(f"{path} 缺少有效的成功测试回执。")
    return {k: report[k] for k in ("path", "revision", "task_id", "call_id", "run_id", "generation")}


def _write_proof(path, revision, tool):
    extensions = (".md", ".txt") if tool == "write_file" else (".md", ".txt", ".json")
    if (not isinstance(path, str) or not path.lower().endswith(extensions)
            or not isinstance(revision, str) or not revision):
        raise ValueError("缺少有效的文件写入回执。")
    return dict(kind="write", source=tool, path=path, revision=revision)


def _chat(db, thread, source):
    run = db.execute("""SELECT t.root,x.filename,r.id,r.agent,r.state,
                        EXISTS(SELECT 1 FROM runs WHERE task_id=t.id AND wrote=1) AS wrote
                        FROM tasks t JOIN runs r ON r.task_id=t.id
                        LEFT JOIN task_targets x ON x.task_id=t.id
                        WHERE t.thread=? AND t.id=? AND NOT EXISTS
                            (SELECT 1 FROM plan_jobs WHERE task_id=t.id)
                        ORDER BY r.trigger_seq DESC LIMIT 1""", (thread, source)).fetchone()
    if not run or run["state"] != "done":
        raise ValueError("请选择本群已完成的普通任务或规划。")
    path = run["filename"] or demo.FILE
    writes = {}
    pending = intent = None
    needs_test = False
    text = expected = test = previous = None
    for row in db.execute("SELECT run_id,payload FROM events WHERE thread=? AND task_id=? ORDER BY seq",
                          (thread, source)):
        event = json.loads(row["payload"])
        kind = event.get("type")
        if kind == "message":
            text = None
            if row["run_id"] == run["id"] and isinstance(event.get("text"), str):
                body = event["text"].partition(" ")[2].strip()
                if (previous, event) == tuple(demo.handoff(run["agent"], demo.USER, body)):
                    text = body
        previous = event if row["run_id"] == run["id"] else None

        # A later write or unfinished tool call invalidates any preceding test.
        if kind in ("late_report", "release_ready"):
            needs_test = True
        if kind not in ("decision", "engineering", "file", "write_intent"):
            continue
        tool = event.get("action") if kind == "decision" else event.get("name")
        if (kind not in ("file", "write_intent")
                and tool not in ("edit_file", "write_file", "append_log", "run_tests")):
            continue
        if text:
            raise ValueError("工具执行晚于最终答复。")
        test = None
        if tool == "run_tests":
            needs_test = True
            if kind == "engineering":
                test = event
            continue
        if kind == "decision":
            # A rejected edit can be corrected before any write intent. A create
            # or an announced replacement must always have its own receipt.
            if (intent or tool == "append_log"
                    or (pending and (tool != "edit_file" or pending[2] != tool))):
                raise ValueError("缺少可验收的文件写入回执。")
            pending = (row["run_id"], event.get("call_id"), tool)
            continue
        if kind == "write_intent":
            if (intent or not pending or pending[0] != row["run_id"] or pending[2] != "edit_file"
                    or event.get("path") != path or not event.get("previous") or not event.get("expected")):
                raise ValueError("修改意图与目标不一致。")
            intent = event
            continue
        if event.get("state") or event.get("error"):
            continue  # Waiting or rejected operations cannot attest a write.
        if kind == "file":
            tool = "write_file"
        elif tool != "edit_file":
            raise ValueError("缺少文件创建回执。")
        if not event.get("call_id") or pending != (row["run_id"], event["call_id"], tool):
            raise ValueError("写入回执与工具调用不一致。")
        filename, revision = event.get("path"), event.get("revision")
        if tool == "edit_file":
            # The host records the full target in its intent and only a basename in the reply.
            if (not intent or filename != path.replace("\\", "/").split("/")[-1]
                    or event.get("previous") != intent["previous"] or revision != intent["expected"]
                    or revision == intent["previous"]):
                raise ValueError("修改回执与写入版本不一致。")
            filename = intent["path"]
        if isinstance(filename, str) and filename.lower().endswith(".py"):
            if filename != path or not revision:
                raise ValueError("写入与测试目标不一致。")
            needs_test, expected = True, revision
        else:
            writes[filename] = _write_proof(filename, revision, tool)
        pending = intent = None
    if not text:
        raise ValueError("任务缺少发给用户的最终答复。")
    if pending or (run["wrote"] and not writes and not expected):
        raise ValueError("缺少成功写入的文件回执。")
    evidence = list(writes.values())
    if needs_test:
        proof = _proof(db, source, path)
        if (not test or proof["run_id"] != run["id"] or not proof.items() <= test.items()
                or (expected and proof["revision"] != expected)):
            raise ValueError("缺少最后一次修改后的成功测试。")
        evidence.append(proof)
    return dict(root=run["root"], author=run["agent"], text=text, evidence=evidence)


def collect(db, thread, source):
    """Resolve a chat task or a completed Planner graph, never an individual branch."""
    if not all(isinstance(key, str) and key.strip() for key in (thread, source)):
        raise ValueError("请指定会话和成果来源。")
    plan = db.execute("SELECT * FROM plans WHERE thread=? AND id=?", (thread, source)).fetchone()
    if not plan:
        return _chat(db, thread, source)
    rules = json.loads(plan["request"]).get("planner")
    if not rules or plan["state"] != "done":
        raise ValueError("请选择已完成的规划。")
    graph = dag.describe(db, source)
    nodes = {n["node_id"]: n for n in graph["nodes"] if n["state"] == "done"}
    summary = nodes.get("summary")
    if (graph["state"] != "done" or not rules["kinds"].keys() <= nodes.keys()
            or not summary or summary["agent_id"] != rules["leader"]
            or not isinstance(summary["result"], str) or not summary["result"].strip()):
        raise ValueError("规划未完成或缺少有效汇总。")

    # Repairs are added after their test in the graph, but finish before its retry.
    edits, proofs = {}, {}
    for node in sorted(nodes.values(), key=lambda n: n["finished"]):
        key, result = node["node_id"], node["result"]
        kind = "edit" if key.startswith("repair-") else rules["kinds"].get(key)
        if kind not in ("edit", "test"):
            continue
        path = target_for(rules, key)
        if not isinstance(result, dict) or result.get("path", path) != path or not result.get("revision"):
            raise ValueError("规划步骤缺少对应的文件版本。")
        if kind == "edit":
            edits[path] = result["revision"]
            if path.lower().endswith(".py"):
                proofs.pop(path, None)
            else:
                # execution._edit_result binds the host intent to this step's fixed target.
                proofs[path] = _write_proof(path, result["revision"], "edit_file")
            continue
        job = db.execute("""SELECT j.task_id FROM plan_jobs j JOIN tasks t ON t.id=j.task_id
                            WHERE j.plan_id=? AND j.node_id=? AND j.attempt_id=?
                              AND t.thread=? AND t.root=?""",
                         (source, key, node["attempt_id"], thread, plan["root"])).fetchone()
        if (not job or result.get("source") != "run_tests"
                or type(result.get("exit_code")) is not int or result["exit_code"] != 0):
            raise ValueError("当前测试步骤未通过。")
        proof = _proof(db, job["task_id"], path)
        if proof["revision"] != result["revision"] or edits.get(path, proof["revision"]) != proof["revision"]:
            raise ValueError(f"{path} 测试版本与规划不一致。")
        proofs[path] = proof
    if edits.keys() - proofs.keys():
        raise ValueError("修改后的文件缺少成功测试。")
    return dict(root=plan["root"], author=summary["agent_id"], text=summary["result"],
                evidence=list(proofs.values()))
