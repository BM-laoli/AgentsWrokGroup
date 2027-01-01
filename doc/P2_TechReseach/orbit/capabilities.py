import asyncio
import os
import re
import sys
from threading import Event
from uuid import uuid4
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

_HERE = Path(__file__).resolve().parent
_BUILTINS = _HERE.parent / "skills"


def load_skill(name: str, paths=None) -> str:
    """Select only the member binding. A missing local override fails closed."""
    if (not isinstance(name, str) or not name or Path(name).name != name
            or name in (".", "..") or any(c in name for c in "\\/:\0")):
        raise ValueError("Unknown skill")
    if paths is None:
        if name not in ("engineering", "timer-check"):
            raise ValueError("Unknown skill")
        paths = (_BUILTINS / name,)
    for entry in paths:
        directory = Path(entry)
        if directory.name != name:
            continue
        if directory == Path(name):
            directory = _BUILTINS / name
        path = directory / "SKILL.md"
        if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("Invalid skill path")
        text = path.read_text(encoding="utf-8-sig")
        body = text.partition("\n---\n")[2].strip() if text.startswith("---\n") else text.strip()
        if not body:
            raise ValueError("Empty skill")
        return body
    raise ValueError("Missing skill binding")


class UnknownEffect(RuntimeError):
    """A mutation crossed the process boundary without a valid receipt."""


def confirmed_minutes(text, *, seconds):
    """Canonicalize an explicit whole-minute answer only if it agrees with policy."""
    if type(seconds) is not int or seconds <= 0 or seconds % 60:
        raise ValueError("时长下限必须是正整数分钟。")
    values = set(re.findall(r"([-+−]?\d+(?:\.\d+)?)\s*分钟", text))
    minutes = seconds // 60
    if values != {str(minutes)}:
        raise ValueError("答复缺少明确分钟数或与时长下限不一致。")
    return f"{minutes} 分钟"


def timer_arguments(slept, elapsed):
    if any(type(n) is not int or not 0 <= n <= 2**53 - 1 for n in (slept, elapsed)):
        raise ValueError("MCP 参数错误，要求非负整数秒")
    return dict(slept=slept, elapsed=elapsed)


def timer_receipt(name, args, data):
    """Accept only the result fields for the requested operation, never arbitrary metadata."""
    if name == "append_timer":
        if not isinstance(data, dict) or set(data) != {"recorded"} or data["recorded"] is not True:
            raise UnknownEffect("MCP 写入结果待核对，未自动重试。")
        return {"recorded": True}
    expected = dict(args, driftSeconds=abs(args["slept"] - args["elapsed"]))
    if (name != "measure" or not isinstance(data, dict) or data != expected
            or not all(type(n) is int for n in data.values())):
        raise RuntimeError("MCP 测量与请求不匹配")
    return expected


class TimerMCP:
    """Trusted timer endpoint, either per-call stdio or a shared SDK session.

    The SDK correlates and consumes each JSON-RPC response once by request ID.
    Orbit's call ID is also sent in metadata for cross-process auditing.
    """

    def __init__(self, server=None, *, session=None):
        self.server = server or StdioServerParameters(
            command=sys.executable, args=["-I", "-B", "-X", "utf8", str(_HERE / "pet_server.py")])
        self.session = session
        self.loop = asyncio.get_running_loop() if session is not None else None

    def call(self, name, slept, elapsed, call_id):
        if name not in ("measure", "append_timer"):
            raise ValueError("未注册的 MCP 工具")
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValueError("MCP 调用标识无效")
        args = timer_arguments(slept, elapsed)
        sent = Event()

        async def send(session):
            sent.set()
            return await session.call_tool(name, args, meta={"orbitCall": call_id})

        async def invoke():
            async with asyncio.timeout(60):
                if self.session is not None:
                    return await send(self.session)
                # An untrusted process must not print arbitrary error bodies to host logs.
                with open(os.devnull, "w") as errors:
                    async with stdio_client(self.server, errlog=errors) as (read, write):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            if not any(t.name == name for t in (await session.list_tools()).tools):
                                raise RuntimeError("未找到 MCP 工具")
                            return await send(session)

        try:
            if self.loop is None:
                result = asyncio.run(invoke())
            else:
                if not self.loop.is_running():
                    raise RuntimeError("MCP 会话已关闭")
                pending = asyncio.run_coroutine_threadsafe(invoke(), self.loop)
                try:
                    result = pending.result(timeout=65)
                finally:
                    pending.cancel()
            if result.isError:
                raise RuntimeError("MCP 回执无效")
            return timer_receipt(name, args, result.structuredContent)
        except (Exception, asyncio.CancelledError):
            if name == "append_timer" and sent.is_set():
                raise UnknownEffect("MCP 写入结果待核对，未自动重试。") from None
            raise RuntimeError("MCP 工具不可用，请检查本地服务。") from None


def measure(slept: int, elapsed: int) -> dict[str, int]:
    return TimerMCP().call("measure", slept, elapsed, uuid4().hex)
