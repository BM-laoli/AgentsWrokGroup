"""Byte edits an existing project file. Pico runs the fixed host-side suite."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import sys
from time import sleep

from .locks import _environment
from .project import locked_file, locked_files, mutation, staged

FILE = 'tomato_potato.py'
_intent = ContextVar("project_intent", default=None)


class RejectedEdit(ValueError):
    """The proposed replacement failed validation before any write intent."""


@contextmanager
def before_replace(callback):
    """Notify the host with (path, raw, data) before final checks and replacement."""
    token = _intent.set(callback)
    try:
        yield
    finally:
        _intent.reset(token)


def revision(raw):
    return hashlib.sha256(raw).hexdigest()[:12]


def invoke(action, root, seen, *, filename=FILE, on_wait=None, timeout=None, ttl=None, suite=None):
    """Only the host selects the target. Model actions cannot redirect it."""
    name = action['name']
    if name == "run_tests" and filename.lower().endswith(".py"):
        return run_snapshot(root, filename, on_wait=on_wait, timeout=timeout, suite=suite)
    with locked_file(root, filename, on_wait=on_wait, write=name in ("edit_file","append_log"),
                     timeout=timeout, ttl=ttl) as path:
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            raise ValueError("目标已删除或不存在，不能自动重建") from None
        rev = revision(raw)
        if name == "append_log":
            marker = action.get("marker")
            if (path.suffix.lower() != ".txt" or not isinstance(marker,str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",marker)):
                raise ValueError("只允许向指定文本日志追加单行标记")
            text = raw.decode("utf8")
            if marker in text.splitlines():
                return dict(path=filename, revision=rev, marker=marker, duplicate=True)
            prefix = "" if not text or text.endswith("\n") else "\n"
            return dict(_replace(path,raw,rev,text+prefix+marker+"\n"), marker=marker)
        if name == 'read_file':
            return dict(path=filename, revision=rev, content=raw.decode('utf8'))
        if name == 'edit_file':
            if seen != rev:
                raise ValueError("请先读取当前版本，文件变动后须重读")
            return _edit(path, raw, rev, action["edits"])
        raise ValueError("工具不适用于此文件")


def run_snapshot(root, filename, *, on_wait=None, timeout=None, suite=None):
    # Only a trusted host can bind a suite. Its input is the locked snapshot,
    # never an import from the project or a model-supplied executable.
    with locked_file(root, filename, write=False, on_wait=on_wait, timeout=timeout) as path:
        raw = path.read_bytes()
        rev = revision(raw)
    runner = suite or Path(__file__).with_name("pet_suite.py")
    report = dict(path=filename, revision=rev, source="run_tests", complete=True)
    dispatch = _environment.get()
    if dispatch:
        report.update(run_id=dispatch[0], task_id=dispatch[4])
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR") if k in os.environ}
    try:
        result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(runner)],
                                input=raw, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10, env=env)
        output = result.stdout
        report.update(exit_code=result.returncode)
    except subprocess.TimeoutExpired as exc:
        # subprocess.run kills and waits for the child before raising.
        output = exc.stdout or b""
        report.update(exit_code=None, complete=False, state="timeout", error="测试超时，未完成")
    report["output"] = output.decode("utf8", "replace")
    return report


def test_context(observations, limit=4000):
    """Keep complete logs in the event store, bound serialized suite feedback."""
    if not any(o.get("source") == "run_tests" for o in observations):
        return observations
    items = [dict(o) for o in observations]

    def size():
        return len(json.dumps(items, ensure_ascii=False))

    if size() <= limit:
        return items
    # Reserve room for every receipt before assigning space to any one log.
    logs = []
    for item in items:
        if item.get("source") == "run_tests" and item.get("output"):
            logs.append((item, item["output"], item.get("truncated", False)))
            item.update(output="", truncated=True)
    room = limit - size()
    if room < 0:
        raise ValueError("测试回执元数据超出上下文限额")
    logs.sort(key=lambda entry: len(entry[1]))
    for index, (item, output, already_truncated) in enumerate(logs):
        share = room // (len(logs) - index)
        # Each extra character adds at least one JSON character. Count escaping
        # on the bounded prefix/suffix instead of repeatedly serializing megabytes.
        low, high = 0, min(share, len(output))
        while low < high:
            count = (low + high + 1) // 2
            tail = count // 4
            excerpt = output[:count-tail] + (output[-tail:] if tail else "")
            if len(json.dumps(excerpt, ensure_ascii=False)) - 2 <= share:
                item["output"] = excerpt
                low = count
            else:
                high = count - 1
        if low == len(output) and not already_truncated:
            del item["truncated"]
        room = limit - size()
    return items


def verified(report, filename, current_revision):
    return (isinstance(report, dict) and report.get("source") == "run_tests"
            and report.get("path") == filename and report.get("complete") is True
            and type(report.get("exit_code")) is int and report["exit_code"] == 0
            and not report.get("error") and not report.get("state") and not report.get("truncated")
            and isinstance(current_revision, str) and bool(current_revision)
            and report.get("revision") == current_revision)


def _baseline(path, seen):
    raw = path.read_bytes()
    if revision(raw) != seen:
        raise ValueError(f"{path.name} 版本已变更，请重读")
    return raw


def rename_file(root, source, target, source_rev, target_rev, *, on_wait=None):
    """Host operation replacing an existing destination."""
    with locked_files(root, (source, target), on_wait=on_wait) as (src, dst):
        if src == dst:
            raise ValueError("源与目标相同")
        _baseline(src, source_rev)
        _baseline(dst, target_rev)
        with mutation(src, dst):
            os.replace(src, dst)


def delete_file(root, filename, seen, *, on_wait=None):
    with locked_file(root, filename, on_wait=on_wait) as path:
        _baseline(path, seen)
        with mutation(path):
            path.unlink()


def managed_mcp_writer(root, filename, *, on_wait=None):
    """Host-bound replace handler for a managed MCP tool. No model registration."""
    def replace(seen: str, content: str) -> dict:
        with locked_file(root, filename, on_wait=on_wait) as path:
            raw = _baseline(path, seen)
            return _edit(path, raw, seen, [dict(old=raw.decode("utf8"), new=content)])
    return replace


def _reject_constant(value):
    raise ValueError(f"JSON 不支持 {value}")


def _edit(path, raw, rev, edits):
    source = raw.decode("utf8")
    for edit in edits:
        old, new = edit["old"], edit["new"]
        if not old or source.count(old) != 1:
            raise RejectedEdit("old 必须精确匹配唯一片段，尚未写入")
        source = source.replace(old, new, 1)
    return _replace(path, raw, rev, source)


def _replace(path, raw, rev, source):
    data = source.encode("utf8")
    if raw == data or len(data) > 64000:
        raise RejectedEdit("修改为空或超出大小限制")
    if path.suffix.lower() == ".json":
        json.loads(source, parse_constant=_reject_constant)
    elif path.suffix.lower() == ".py":
        try:
            compile(source, path.name, "exec")
        except SyntaxError as exc:
            raise ValueError(f"第{exc.lineno}行语法错误，尚未写入") from exc
    with staged(path, data) as prepared:
        callback = _intent.get()
        if callback:
            callback(path, raw, data)
        for attempt in range(3):
            try:
                with mutation(path, pending=prepared, baseline=raw):
                    os.replace(prepared.path, path)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (5, 32, 33):
                    raise
                if attempt == 2:
                    raise PermissionError("文件被占用或拒绝替换，已停止重试") from exc
                sleep(.025)
    return dict(path=path.name, previous=rev, revision=revision(data), lines=len(source.splitlines()))
