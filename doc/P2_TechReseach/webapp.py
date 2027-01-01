"""Single-user, loopback-only Orbit group chat."""
import argparse
import errno
import json
import os
from pathlib import Path
import re
import select
import socket
import sqlite3
import sys
import threading
import webbrowser
from urllib.parse import urlsplit
from uuid import uuid4
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# pythonw has no console. The HTTP and MCP libraries expect writable streams.
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")

import demo
from orbit.agent import ModelError
from orbit.store import Store
from orbit.scheduler import Scheduler, Conflict
from orbit.room import watch
from orbit.recovery import StorageError, storage_error
from orbit.project import create_file
from orbit.registry import load_registry

HOST = "127.0.0.1"
WEB = Path(__file__).resolve().parent / "web"
ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/style.css": ("style.css", "text/css")}



def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def configuration(body, store):
    fields = {"base_url", "model", "api_key"}
    if set(body) - fields or not all(isinstance(v, str) for v in body.values()):
        raise ValueError("请检查模型配置。")
    base, model, key = (body.get(k, "").strip() for k in ("base_url", "model", "api_key"))
    base = base.rstrip("/").removesuffix("/chat/completions").rstrip("/")
    if any(c.isspace() or c in "#?\\@" or ord(c) < 32 for c in base) or len(base) > 1000:
        raise ValueError("Base URL 不可带凭据、空格、片段或查询参数。")
    try:
        url = urlsplit(base)
        if not url.hostname or url.port == 0:
            raise ValueError
    except ValueError:
        raise ValueError("请填写完整的 Base URL。") from None
    local = url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost", "::1")
    if not local and url.scheme != "https":
        raise ValueError("请使用 HTTPS 或本机回环 HTTP 地址。")
    if not 1 <= len(model) <= 200 or not model.isprintable():
        raise ValueError("请填写模型 ID。")
    if not key:
        current = store.credentials()
        if current["base_url"] != base:
            raise ValueError("更换 Base URL 后需重新输入 API Key。")
        key = current["api_key"]
    if len(key) > 4096 or not key.isascii() or any(not 33 <= ord(c) <= 126 for c in key):
        raise ValueError("API Key 不能包含空格、换行或非 ASCII 字符。")
    if len(key) >= 8 and (key in base or key in model):
        raise ValueError("请只在 API Key 输入框中填写密钥。")
    return dict(base_url=base, model=model, api_key=key)


def parse_run(body, members=None):
    members = demo.AGENTS if members is None else members
    at = body.get("at")
    if set(body) - {"at", "text", "thread", "request_id"} or not isinstance(at, str) or at not in members:
        raise ValueError("请点名一位群成员。")
    return at, checked_text(body.get("text")), checked_thread(body)


def checked_text(text):
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000:
        raise ValueError("请输入 1 至 4000 字的消息。")
    return text.strip()


def checked_thread(body):
    thread = body.get("thread", "")
    if not isinstance(thread, str) or (thread and not re.fullmatch("[0-9a-f]{32}", thread)):
        raise ValueError("会话编号无效。")
    return thread


def parse_dispatch(body, members=None):
    members = demo.AGENTS if members is None else members
    targets, join = body.get("targets"), body.get("join")
    if set(body) - {"targets", "join", "thread", "request_id"} or not isinstance(targets, dict):
        raise ValueError("请指定分工，发件人由服务确定。")
    if len(targets) < 2 or targets.keys() - members.keys():
        raise ValueError("请为至少两位群成员分别指定任务。")
    if join is not None and (not isinstance(join, str) or join not in members or join in targets):
        raise ValueError("请选择分支以外的汇总成员。")
    work = {agent: checked_text(task) for agent, task in targets.items()}
    return work, join, checked_thread(body)


class Disconnected(Exception):
    pass


class Handler(BaseHTTPRequestHandler):
    timeout = 10
    streaming = False

    def unavailable(self, exc):
        error = storage_error(exc)
        if self.streaming:
            self.close_connection = True
            return
        self.json(dict(type="error", message=str(error), retryable=error.retryable), 503)

    def local(self):
        host = f"{HOST}:{self.server.server_port}" if self.server.server_port != 80 else HOST
        return (self.headers.get_all("Host") == [host]
                and self.headers.get_all("Origin") in (None, ["http://" + host])
                and self.headers.get("Sec-Fetch-Site") in (None, "none", "same-origin"))

    def start(self, status, mime):
        self.streaming = mime == "application/x-ndjson"
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        self.end_headers()

    def json(self, data, status=200):
        self.start(status, "application/json")
        self.wfile.write(json.dumps(data).encode())

    def error(self, status, message):
        self.json({"type": "error", "message": message}, status)

    def do_GET(self):
        try:
            self.read_page()
        except (StorageError, sqlite3.Error) as exc:
            self.unavailable(exc)
        except (Disconnected, ConnectionError):
            pass

    def read_page(self):
        if not self.local():
            return self.error(403, "仅允许本机同源访问")
        if self.path == "/favicon.ico":
            return self.start(204, "image/x-icon")
        store = self.server.store
        if self.path == "/api/status":
            return self.json(dict(app="orbit-p2", multi_task=True, collaboration=True, workspace=str(self.server.root),
                                  agents=list(self.server.scheduler.members),
                                  config=store.config(), sessions=store.sessions()))
        room = re.fullmatch(r"/api/watch/([0-9a-f]{32})(?:\?after=([0-9]{1,18}))?", self.path)
        if room:
            events = watch(self.server.scheduler, room[1], int(room[2] or 0))
            return self.send_events(dict(type="thread", id=room[1]), events)
        history = re.fullmatch(r"/api/history/([0-9a-f]{32})", self.path)
        if history:
            return self.json(store.events(history[1]))
        if self.path not in ASSETS:
            return self.error(404, "没有此资源")
        name, mime = ASSETS[self.path]
        try:
            content = (WEB / name).read_bytes()
        except OSError:
            return self.error(404, "页面文件缺失")
        self.start(200, mime)
        self.wfile.write(content)

    def do_OPTIONS(self):
        self.error(403, "不支持跨域请求")

    def send_events(self, header, events):
        # Both iterators release the SQLite snapshot before yielding. Read it
        # before committing HTTP 200 so the first read can still return a 503.
        first = next(events)
        self.start(200, "application/x-ndjson")
        self.emit(header)
        self.emit(first)
        for event in events:
            self.emit(event)

    def emit(self, event):
        try:
            if select.select([self.connection], [], [], 0)[0] and not self.connection.recv(1, socket.MSG_PEEK):
                raise Disconnected
            self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode())
            self.wfile.flush()
        except OSError as exc:
            raise Disconnected from exc

    def do_POST(self):
        if not self.local():
            return self.error(403, "仅允许本机同源访问")
        if self.path not in ("/api/run", "/api/submit", "/api/dispatch", "/api/stop", "/api/config", "/api/test", "/api/clear-config"):
            return self.error(404, "没有此接口")
        if len(self.headers.get_all("Content-Type", [])) != 1 or self.headers.get_content_type() != "application/json":
            return self.error(415, "只接受 application/json")
        lengths = self.headers.get_all("Content-Length", [])
        if "Transfer-Encoding" in self.headers or len(lengths) != 1 or not lengths[0].isdecimal():
            return self.error(400, "请求长度无效")
        if len(lengths[0]) > 5 or int(lengths[0]) > 32768:
            return self.error(413, "请求过大")
        try:
            size = int(lengths[0])
            raw = self.rfile.read(size)
            if len(raw) != size:
                return
            body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
            if not isinstance(body, dict):
                raise ValueError
            json.dumps(body, ensure_ascii=False).encode()
        except (ValueError, RecursionError):
            return self.error(400, "请求格式无效。")
        store, scheduler = self.server.store, self.server.scheduler
        try:
            if self.path == "/api/stop":
                key = body.get("request_id")
                if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key):
                    raise ValueError("请求编号无效。")
                if body.get("plan") is True:
                    scheduler.collaboration.cancel(key)
                else:
                    scheduler.stop(key)
                return self.json({"ok": True})
            if self.path == "/api/test":
                demo.probe(configuration(body, store), scheduler.members)
                return self.json({"ok": True})
            with self.server.submit_lock:
                if self.path not in ("/api/run", "/api/submit", "/api/dispatch"):
                    if scheduler.active():
                        raise Conflict("仍有任务在执行，结束后可修改模型配置。")
                    if self.path == "/api/clear-config":
                        store.clear_config()
                    else:
                        store.save_config(**configuration(body, store))
                    return self.json(store.config())
                dispatch = self.path == "/api/dispatch"
                if dispatch:
                    targets, join, thread = parse_dispatch(body, scheduler.members)
                    text = "\n".join(f"{name}  {work}" for name, work in sorted(targets.items()))
                else:
                    at, text, thread = parse_run(body, scheduler.members)
                key = body.get("request_id", uuid4().hex)
                if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key):
                    raise ValueError("请求编号无效。")
                recipients = [*targets, *([join] if join else [])] if dispatch else [at]
                for name in recipients:
                    secret = scheduler.limits.credentials(store, name)["api_key"]
                    if len(secret) >= 8 and secret in text:
                        return self.error(400, "消息疑似包含 API Key，已阻止发送。")
                if thread and not store.has_thread(thread):
                    return self.error(404, "会话不存在，请新建对话。")
                if dispatch:
                    receipt = scheduler.collaboration.dispatch(key, thread, text, targets,
                                                                join=join, root=self.server.root)
                else:
                    thread = scheduler.submit(key, thread, at, text, root=self.server.root)
            if dispatch:
                return self.json(receipt)
            if self.path == "/api/submit":
                return self.json(dict(thread=thread, task_id=key))
            self.send_events(dict(type="thread", id=thread, request_id=key), scheduler.stream(key))
        except (StorageError, sqlite3.Error) as exc:
            self.unavailable(exc)
        except Conflict as exc:
            self.error(409, str(exc))
        except (ValueError, ModelError) as exc:
            self.error(400, str(exc))
        except (Disconnected, ConnectionError):
            pass


class LocalServer(ThreadingHTTPServer):
    request_queue_size = 64
    def server_close(self):
        super().server_close()
        if hasattr(self, "scheduler"):
            self.scheduler.close()

    allow_reuse_address = False  # Windows otherwise permits a second bind.


def make_server(port=8765, path=WEB.parent / ".data" / "orbit.sqlite3", *, global_limit=None,
                root=demo.ROOT, profile_path=None, members=None, capacities=None, registry=None):
    try:
        server = LocalServer((HOST, port), Handler)
    except OSError as exc:
        if exc.errno not in (errno.EADDRINUSE, errno.EACCES, 10048, 10013):
            raise
        server = LocalServer((HOST, 0), Handler)
    server.submit_lock = threading.Lock()
    server.root = root
    try:
        server.store = Store(path, profile_path=profile_path)
        if registry is None and members is None:
            registry = demo.REGISTRY
        server.scheduler = Scheduler(server.store, capacities=capacities, members=members,
                                     registry=registry, global_limit=global_limit)
        server.scheduler.start()
    except Exception:
        server.server_close()
        raise
    return server


def research_options(directory):
    """A separate demo can coexist with the original single-worker server."""
    directory.mkdir(parents=True, exist_ok=True)
    root = directory / "workspace" / "TomatoPotato"
    if not (root / demo.FILE).exists():
        create_file(demo.FILE, (demo.ROOT / demo.FILE).read_text(encoding="utf8"), root)
    return dict(root=root, path=directory / "orbit.sqlite3")


def main():
    parser = argparse.ArgumentParser(description="Orbit P2 本地演示")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--agents", type=Path, help="指定成员配置文件，默认读取 P2 的 agents.json")
    parser.add_argument("--global-limit", type=int, help="所有会话、成员共享的最大并发任务数")
    parser.add_argument("--research", action="store_true", help="使用独立数据库、配置和桌宠源码副本")
    parser.add_argument("--use-main-profile", action="store_true", help="研究版启动时只读加载原库的模型配置")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("端口范围为 0 至 65535")
    if args.global_limit is not None and args.global_limit < 1:
        parser.error("全局并发上限需为正整数")
    options = research_options(WEB.parent / ".data" / "research") if args.research else {}
    flash = WEB.parent / ".data" / "profiles" / "deepseek.sqlite3"
    if args.research and flash.is_file():
        options["profile_path"] = flash
    if args.use_main_profile:
        if not args.research:
            parser.error("--use-main-profile 只用于独立研究版")
        options["profile_path"] = WEB.parent / ".data" / "orbit.sqlite3"
    try:
        if args.agents is not None:
            options["registry"] = load_registry(args.agents)
        instance = make_server(args.port, global_limit=args.global_limit, **options)
    except ValueError as exc:
        parser.error(str(exc))
    except (StorageError, sqlite3.Error) as exc:
        parser.error(str(storage_error(exc)))
    with instance as server:
        url = f"http://{HOST}:{server.server_port}/"
        print(url, flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
