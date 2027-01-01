"""Exercise Web → Pi → MCP → SQLite, substituting only a loopback model endpoint."""
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest

import webapp


@contextmanager
def serving(server):
    with server:
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        try:
            yield server
        finally:
            server.shutdown()


class LocalModel(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != "Bearer local-test-key":
            return self.send_error(401)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        ctx = json.loads(body["messages"][-1]["content"])
        self.server.calls.append(ctx)
        if ctx["history"][-1]["text"] == "连接测试":
            action = dict(type="message", to="林一", text="你好")
        elif ctx["agent"] == "Atlas":
            action = dict(type="message", to="Byte", text="请解释计时原理。")
        elif ctx["agent"] == "Byte":
            action = dict(type="message", to="林一", text="用截止时间计算剩余秒数。")
        elif not ctx["observations"]:
            action = dict(type="tool", name="measure", slept=60, elapsed=18)
        else:
            drift = ctx["observations"][0]["driftSeconds"]
            action = dict(type="message", to="林一", text=f"实测误差 {drift} 秒。")
        delta = dict(role="assistant", content=json.dumps(action))
        chunk = dict(choices=[dict(index=0, delta=delta, finish_reason="stop")])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode())


class WebAppTests(unittest.TestCase):
    def request(self, server, path, body=None, status=200):
        with closing(HTTPConnection(*server.server_address, timeout=60)) as conn:
            if body is None:
                conn.request("GET", path)
            else:
                conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
            response = conn.getresponse()
            raw = response.read()
            self.assertNotIn(b"local-test-key", raw)
            self.assertEqual(response.status, status, raw)
            if path == "/api/run":
                events = [json.loads(line) for line in raw.splitlines()]
                self.assertEqual(events[-1]["type"], "done", events)
                return events
            return json.loads(raw)

    def test_config_handoff_tool_and_reopened_history(self):
        with tempfile.TemporaryDirectory() as folder, serving(HTTPServer(("127.0.0.1", 0), LocalModel)) as model:
            model.calls = []
            path = Path(folder) / "test.sqlite3"
            base = f"http://127.0.0.1:{model.server_port}/v1"
            config = dict(base_url=base, model="mock", api_key="")
            with serving(webapp.make_server(0, path)) as app:
                saved = self.request(app, "/api/config", dict(config, api_key="local-test-key"))
                self.assertTrue(saved["has_key"])
                self.assertNotIn("api_key", saved)
                self.request(app, "/api/config", dict(config, base_url=base + "/other"), 400)
                self.assertTrue(self.request(app, "/api/test", config)["ok"])

                first = self.request(app, "/api/run", dict(at="Atlas", text="倒计时怎么实现？"))
                thread = first[0]["id"]
                second = self.request(app, "/api/run", dict(at="Pico", thread=thread, text="休眠 60 秒扣 18 秒，误差多少？"))
                self.assertEqual([c["agent"] for c in model.calls], ["Atlas", "Atlas", "Byte", "Pico", "Pico"])
                messages = [e for e in first if e["type"] == "message"]
                self.assertEqual([e["agent"] for e in messages], ["林一", "Atlas", "Byte"])
                self.assertEqual(messages[-1]["text"], "@林一 用截止时间计算剩余秒数。")
                self.assertEqual(model.calls[3]["history"][:-1],
                                 [dict(sender=e["agent"], text=e["text"]) for e in messages])
                sample = dict(name="measure", slept=60, elapsed=18, driftSeconds=42)
                self.assertIn(dict(type="mcp", agent="Pico", **sample), second)
                self.assertEqual(model.calls[4]["observations"], [sample])
                self.assertIn(dict(type="message", agent="Pico", text="@林一 实测误差 42 秒。"), second)

            with serving(webapp.make_server(0, path)) as reopened:
                status = self.request(reopened, "/api/status")
                self.assertEqual(status["config"]["base_url"], base)
                self.assertEqual([s["id"] for s in status["sessions"]], [thread])
                saved = self.request(reopened, "/api/history/" + thread)
                self.assertEqual(saved, [e for e in first + second if e["type"] not in {"busy", "done", "thread"}])
