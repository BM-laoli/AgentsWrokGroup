"""Orbit's web and API entry points share this bounded group conversation."""
from dataclasses import replace
import json
from pathlib import Path
from uuid import uuid4

from orbit.agent import ModelError, PythonAgent, ReviewRequired, SuiteTimeout, check_action
from orbit.capabilities import TimerMCP, UnknownEffect, timer_arguments, timer_receipt
from orbit.context import select_history
from orbit.engineering import FILE, RejectedEdit, invoke
from orbit.project import write_project, ROOT
from orbit.registry import load_registry

USER = "林一"
REGISTRY = load_registry()
AGENTS = REGISTRY.members
ROSTER = "、".join([f"{a.name}（{a.role}）" for a in AGENTS.values()] + [f"{USER}（用户）"])
MAX_CALLS = 18


def recent(events, *, limit=14000):
    """Bound the prompt, not the stored conversation."""
    return select_history(events, limit=limit)


def turn(member, timeline, credentials, emit, remaining, root=ROOT, *, filename=FILE):
    """Synchronous adapter for callers without a scheduler."""
    if member.tool_grants is not None and not member.identity and member.name in AGENTS:
        member = replace(member, identity=member.name, peers=tuple(AGENTS))
    steps = turn_steps(member, timeline, credentials, emit, remaining, root, filename=filename)
    try:
        operation = next(steps)
        while True:
            result = operation()
            operation = steps.send(result)
    except StopIteration as done:
        return done.value
    finally:
        steps.close()


def turn_steps(member, timeline, credentials, emit, remaining, root=ROOT, *, filename=FILE, approval=None):
    """Yield before a file operation, keeping model state local to this turn."""
    def record(event):
        timeline.append(event)
        emit(event)

    system = member.instructions(ROSTER)
    root = Path(root)
    if root != ROOT:
        system = system.replace("workspace/TomatoPotato", root.name)
    if filename != FILE:
        system += f"\n宿主将本轮读写及测试的默认目标映射到 {filename}，请求中不要传路径。"
    saved = approval.saved if approval else None
    if member.skill and not saved:
        record(dict(type="skill", agent=member.name, name=member.skill))
    # Only messages cross turns. Tool results are private to this invocation.
    notes = member.memory_snapshot
    reserved = len(json.dumps(notes, ensure_ascii=False, separators=(",", ":"))) if notes else 0
    history = recent(timeline, limit=14000 - reserved)
    if notes and history and len(history[-1]["sender"]) + len(history[-1]["text"]) > 14000 - reserved:
        # The exact trigger takes precedence over optional memory on oversized assignments.
        member = replace(member, memory_snapshot=None)
        history = recent(timeline)
    observations = saved["observations"] if saved else []
    seen = saved["seen"] if saved else None
    corrected_edit = saved["corrected_edit"] if saved else False
    while remaining > 0 or saved:
        required, target = member.constraints(history, observations)
        if saved:
            # This decision was already charged before the human was asked.
            result, saved = saved["action"], None
        else:
            emit(dict(type="busy", agent=member.name))
            remaining -= 1
            result = member.decide(system, history, observations, credentials)
        check_action(result)
        if required and (result["type"] != "tool" or result["name"] != required):
            raise ModelError(f"尚未执行必需工具 {required}，拒绝提前结束或转交。")
        if target and (result["type"] != "message" or result["to"] != target):
            raise ModelError("答复与宿主指定的收件人不符。")
        if result["type"] == "dispatch":
            targets = result.get("targets")
            if (not member.can_dispatch or not member.dispatch_enabled
                    or len(targets) < 2 or USER in targets or (member.identity or member.name) in targets
                    or not set(targets) <= set(member.peers or AGENTS)
                    or set(targets) != set(member.dispatch_members)
                    or not all(isinstance(t, str) and t.strip() and len(t) <= 4000 for t in targets.values())):
                raise ModelError("本轮不能发起并行派单或分工无效。")
            if member.private_reads and exposes_private_read(observations, targets.values()):
                raise ModelError("回复包含私有文件原文，已阻止发送。")
            return targets
        if result["type"] == "message":
            to, body = result["to"], result["text"].strip()
            peers = member.peers if member.identity else AGENTS
            if to == (member.identity or member.name) or to not in [USER, *peers] or not body:
                raise ModelError("模型给出的接收人或正文无效，本轮已停止。")
            if member.private_reads and exposes_private_read(observations, [body]):
                raise ModelError("回复包含私有文件原文，已阻止发送。")
            return to, body, remaining
        tool = result.get("name")
        executor = member
        if approval and member.can_request(tool, observations):
            if not approval.allows(member, result, observations, seen, corrected_edit):
                return approval
            # Scope a grant to the selected action, never the rest of the conversation.
            executor = replace(member, approved_tools=(tool,))

        def authorize():
            # A role can narrow its advertised tools for a task, but cannot
            # use a custom list to override the live read-only policy.
            if ((member.permissions.mode == "Plan" and tool != "read_file")
                    or tool not in executor.tools(observations)):
                raise ModelError(f"未授权工具：{tool}，未绑定或权限已变化，已拒绝执行。")

        authorize()
        if tool in ("read_file","edit_file","run_tests","append_log"):
            call_id = uuid4().hex
            record(dict(type="decision", agent=member.name, action=tool, to="project", call_id=call_id))

            def waiting():
                state = "waiting_write" if tool in ("edit_file","append_log") else "waiting_read"
                record(dict(type="engineering", agent=member.name, name=tool, call_id=call_id,
                            path=filename, state=state))

            def access():
                authorize()
                try:
                    return invoke(result, root, seen, filename=filename, on_wait=waiting, suite=member.suite)
                except RejectedEdit as exc:
                    if required == "edit_file":
                        return dict(error=str(exc), rejected=True)
                    return dict(error=str(exc))
                except OSError:
                    return dict(error="无法访问目标文件或启动本地工具，请检查路径和权限。")
                except ValueError as exc:
                    return dict(error=str(exc))

            info = yield access
            if tool == "run_tests" and member.receipt_delivery and info.get("complete"):
                try:
                    member.receipt_delivery(dict(info,call_id=call_id))
                except TimeoutError:
                    info = dict(info,complete=False,state="timeout",exit_code=None,
                                output="",error="测试回执超时，未完成")
            if tool != "run_tests" and "revision" in info:
                seen = info["revision"]
            record(dict(type="engineering", agent=member.name, name=tool, call_id=call_id,
                        **{k:v for k,v in info.items() if k != "content"}))
            # Only a known pre-write rejection may request one budgeted correction.
            # Keep the successful read and its version. Never replay an uncertain write.
            if required == "edit_file" and info.get("rejected") and not corrected_edit and remaining >= 2:
                corrected_edit = True
                system += f"\n上次编辑未写入。{info['error']}。请根据本次读取结果修正替换内容。"
                continue
            observations.append(dict(name=tool, call_id=call_id, **info))
            if info.get("state") == "timeout":
                raise SuiteTimeout(info["error"])
            if required and (info.get("error") or not info.get("revision") or
                             (tool == "edit_file" and (not info.get("previous") or info["previous"] == info["revision"])) or
                             (tool == "run_tests" and (info.get("complete") is not True or type(info.get("exit_code")) is not int))):
                raise ModelError(info.get("error") or f"必需工具 {tool} 没有有效回执，已停止交接。")
            continue
        if tool == "write_file" and not observations:
            call_id = uuid4().hex
            record(dict(type="decision", agent=member.name, action=tool, to="project", call_id=call_id))

            def create():
                authorize()
                def waiting():
                    record(dict(type="engineering", agent=member.name, name=tool, call_id=call_id,
                                path=result.get("path"), state="waiting_write"))

                try:
                    # Only the model sees shortened history. A save must use the
                    # original code from this member's scoped messages.
                    originals = [{"sender": e["agent"], "text": e["text"]}
                                 for e in timeline if e["type"] == "message"][-30:]
                    return write_project(result, originals, root, on_wait=waiting,
                                         author=member.identity or member.name)
                except (ValueError, OSError) as exc:
                    raise ModelError(str(exc) if isinstance(exc, ValueError) else "无法写入目标工程") from None

            info = yield create
            record(dict(type="file", agent=member.name, call_id=call_id, **info))
            observations.append(dict(name=tool, call_id=call_id, **info))
            continue
        if tool not in ("measure", "append_timer") or tool not in member.mcp_tools or len(observations) >= 2:
            raise ModelError("模型请求的工具不可用，本轮已停止。")
        call_id = uuid4().hex
        record(dict(type="decision", agent=member.name, action=tool, to="mcp", call_id=call_id))
        try:
            args = timer_arguments(result["slept"], result["elapsed"])
        except ValueError:
            reason = "MCP 参数错误，要求非负整数秒。"
            record(dict(type="mcp", agent=member.name, name=tool, call_id=call_id, state="invalid", error=reason))
            raise ModelError(reason) from None
        authorize()
        endpoint = member.mcp_tools[tool]
        if tool == "append_timer":
            if not isinstance(endpoint, TimerMCP):
                raise ModelError("未绑定计时记录服务。")
            # Recovery must not re-issue an unacknowledged mutation.
            record(dict(type="write_intent", agent=member.name, name=tool, call_id=call_id))
            authorize()
            if member.mcp_tools.get(tool) is not endpoint:
                raise ModelError("计时记录服务绑定已变化，已拒绝执行。")
        try:
            if isinstance(endpoint, TimerMCP):
                data = endpoint.call(tool, result["slept"], result["elapsed"], call_id)
            else:
                data = timer_receipt(tool, args, endpoint(result["slept"], result["elapsed"]))
        except Exception as exc:
            if isinstance(exc, UnknownEffect):
                state, reason = "review", "MCP 写入结果待核对，未自动重试。"
            else:
                state, reason = "unavailable", "MCP 工具不可用，请检查本地服务。"
            record(dict(type="mcp", agent=member.name, name=tool, call_id=call_id, state=state, error=reason))
            if state == "review":
                raise ReviewRequired(reason) from None
            raise ModelError(reason) from None
        observations.append(dict(name=tool, call_id=call_id, **data))
        record(dict(type="mcp", agent=member.name, name=tool, call_id=call_id, **data))
    raise ModelError("本任务模型调用预算已耗尽，已暂停自动接力。可点名成员继续。")


def exposes_private_read(observations, texts):
    """Block verbatim disclosure of a private read, including a single-line ID."""
    bodies = [body.casefold() for body in texts]
    return any(line.strip().casefold() in body
               for item in observations if item.get("name")=="read_file"
               for line in item.get("content","").splitlines() if line.strip()
               for body in bodies)


def handoff(sender, target, text):
    if sender != USER:
        yield dict(type="decision", agent=sender, action="message", to=target)
    yield dict(type="message", agent=sender, text=f"@{target} {text}")


def run(at, text, *, thread, credentials, previous, emit, root=ROOT):
    """Synchronous harness for isolated model/tool tests."""
    timeline = list(previous)
    sender, remaining = USER, MAX_CALLS
    while True:
        for event in handoff(sender, at, text):
            timeline.append(event)
            emit(event)
        if at == USER:
            return
        sender = at
        at, text, remaining = turn(AGENTS[at], timeline, credentials, emit, remaining, root)


def probe(credentials, members=None):
    task = "只做一次连接测试，请给林一发送一句简短问候。"
    members = AGENTS if members is None else members
    identity = next(iter(members))
    member = replace(members[identity], identity=identity, peers=tuple(members))
    result = member.decide(task, [{"sender": USER, "text": "连接测试"}], [], credentials)
    if result.get("type") != "message" or result.get("to") != USER:
        raise ModelError("接口可达，但模型未按约定回复。")
