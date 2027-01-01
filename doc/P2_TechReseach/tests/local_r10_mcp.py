"""Deterministic local stdio peer exercising the real MCP client and its request IDs."""
import asyncio
import json
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from orbit.capabilities import TimerMCP
from tests.local_r10_case import LocalCase
from tests.queue_harness import reply


# A local JSON-RPC peer controls the wire order including a repeated response.
# It reads no configuration and never opens a socket.
PEER = r"""
import json
from pathlib import Path
import sys

root = Path(__file__).parent
mode = sys.argv[1]
(root / "started").touch()
if mode == "exit":
    sys.exit(7)

def record(file, row):
    with (root / file).open("a", encoding="utf8") as out:
        print(json.dumps(row), file=out)

def respond(rid, result):
    print(json.dumps(dict(jsonrpc="2.0", id=rid, result=result)), flush=True)

def measure(rid, args):
    drift = abs(args["slept"] - args["elapsed"])
    record("wire", [rid, drift])
    respond(rid, dict(content=[], structuredContent=dict(args, driftSeconds=drift)))

waiting = {}
for line in sys.stdin:
    frame = json.loads(line)
    if "id" not in frame:
        continue
    rid, method = frame["id"], frame["method"]
    params = frame.get("params", {})
    if method == "initialize":
        respond(rid, dict(protocolVersion=params["protocolVersion"], capabilities=dict(tools={}),
                          serverInfo=dict(name="fixture", version="1")))
    elif method == "tools/list":
        respond(rid, dict(tools=[dict(name=n, inputSchema=dict(type="object"))
                                 for n in ("measure", "append_timer")]))
    elif method == "tools/call":
        args = params["arguments"]
        record("entries", [params["_meta"]["orbitCall"], args["slept"], args["elapsed"]])
        if mode == "disconnect":
            sys.exit(11)
        if mode == "race":
            waiting[args["slept"]] = rid, args
            if len(waiting) == 2:
                for slept in (30, 60, 30):
                    measure(*waiting[slept])
        elif mode == "forged":
            respond(rid, dict(content=[], structuredContent=dict(args, driftSeconds=0)))
        else:
            measure(rid, args)
"""


def measure(slept=60, elapsed=18):
    return dict(type="tool", name="measure", slept=slept, elapsed=elapsed)


class MCPTests(LocalCase):
    def endpoint(self, mode):
        script = self.root / "peer.py"
        script.write_text(PEER, encoding="utf8")
        return StdioServerParameters(command=sys.executable, args=["-I", "-B", "-X", "utf8", str(script), mode])

    def log(self, file="entries"):
        path = self.root / file
        return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()] if path.exists() else []

    def test_run_018_skill_load_and_mcp_execution_are_independent(self):
        service = TimerMCP(self.endpoint("normal"))
        directory = self.root / "timer-check"
        directory.mkdir()
        (directory / "SKILL.md").write_text("SAMPLE-347", encoding="utf8")
        self.member("Pico", skill="timer-check", skill_paths=(directory,), mcp_tools={"measure": service})
        self.model.side_effect = [reply("计算绝对差"), measure(), reply("42 秒")]
        self.start()
        self.submit("method", "Pico", budget=1)
        self.step("Pico")
        self.assertIn("SAMPLE-347", self.requests[0]["system"])
        self.assertEqual([e["name"] for e in self.events("method", "skill")], ["timer-check"])
        self.assertEqual(self.events("method", "mcp"), [])
        self.assertFalse((self.root / "started").exists())
        self.submit("sample", "Pico", budget=2)
        job = self.step("Pico")
        receipt, = self.events("sample", "mcp")
        self.assertEqual(receipt["driftSeconds"], 42)
        self.assertEqual(receipt["run_id"], job["id"])
        self.assertEqual(self.log(), [[receipt["call_id"], 60, 18]])
        decisions = self.events("sample", "decision")
        self.assertEqual(decisions[0]["call_id"], receipt["call_id"])
        self.assertEqual([d["action"] for d in decisions], ["measure", "message"])
        self.assertEqual([len(r["observations"]) for r in self.requests], [0, 0, 1])
        obs, = self.requests[-1]["observations"]
        self.assertEqual((obs["call_id"], obs["driftSeconds"]), (receipt["call_id"], 42))
        self.assertEqual(self.runs("sample"), [("Pico", "done")])

    def test_run_019_shared_session_out_of_order_and_replayed_frame(self):
        samples = {"A": (60, 18, 42), "B": (30, 28, 2)}
        duplicates = []

        def decide(req, _):
            key = req["history"][-1]["text"].split()[-1]
            if not req["observations"]:
                return measure(*samples[key][:2])
            return reply(str(req["observations"][0]["driftSeconds"]))

        async def incoming(message):
            if isinstance(message, RuntimeError) and "unknown request ID" in str(message):
                duplicates.append(str(message))

        async def exercise():
            async with stdio_client(self.endpoint("race")) as (read, write):
                async with ClientSession(read, write, message_handler=incoming) as session:
                    await session.initialize()
                    await session.list_tools()
                    self.member("Pico", mcp_tools={"measure": TimerMCP(session=session)})
                    q = self.start(slots=2)
                    for key in samples:
                        self.submit(key, "Pico", budget=3)
                    jobs = [q.claim("Pico") for _ in samples]
                    await asyncio.gather(*(asyncio.to_thread(q.execute, job) for job in jobs))

        self.model.side_effect = decide
        asyncio.run(exercise())
        wire = self.log("wire")
        self.assertEqual([drift for _, drift in wire], [2, 42, 2])
        self.assertEqual(wire[0], wire[2])
        self.assertNotEqual(wire[0][0], wire[1][0])
        self.assertEqual(len(duplicates), 1)
        self.assertEqual(len(self.log()), 2)
        self.assertEqual(self.model.call_count, 4)
        for key, (slept, elapsed, drift) in samples.items():
            receipt, = self.events(key, "mcp")
            self.assertEqual(receipt["driftSeconds"], drift)
            self.assertIn([receipt["call_id"], slept, elapsed], self.log())
            first, last = self.events(key, "decision")
            self.assertEqual((first["run_id"], first["call_id"]), (receipt["run_id"], receipt["call_id"]))
            self.assertEqual(last["to"], "林一")
            requests = [r for r in self.requests if r["history"][-1]["text"] == f"@Pico {key}"]
            self.assertEqual([len(r["observations"]) for r in requests], [0, 1])
            obs, = requests[-1]["observations"]
            self.assertEqual((obs["call_id"], obs["driftSeconds"]), (receipt["call_id"], drift))
            self.assertEqual(self.runs(key), [("Pico", "done")])
            self.assertEqual(self.remaining(key), 1)

    def test_run_020_disconnected_append_has_unknown_effect_and_no_retry(self):
        service = TimerMCP(self.endpoint("disconnect"))
        self.member("Pico", mcp_tools={"append_timer": service})
        self.model.return_value = dict(measure(), name="append_timer")
        q = self.start()
        self.submit("append", "Pico")
        self.step("Pico")
        receipt, = self.events("append", "mcp")
        intent, = self.events("append", "write_intent")
        self.assertEqual(intent["call_id"], receipt["call_id"])
        self.assertEqual(receipt["state"], "review")
        self.assertIn("待核对", self.events("append", "error")[0]["message"])
        self.assertEqual(self.runs("append"), [("Pico", "review")])
        self.assertEqual(self.rows("SELECT wrote,retry_at FROM runs JOIN run_policy ON runs.id=run_id"),
                         [(1, None)])
        self.now = 60
        self.assertIsNone(q.claim("Pico"))
        self.assertEqual(self.log(), [[receipt["call_id"], 60, 18]])
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual(len(self.events("append", "message")), 1)
        self.assertNotIn("append_timer", self.members["Pico"].tools([dict(name="append_timer", recorded=True)]))

    def test_run_021_invalid_arguments_exit_and_mismatched_receipts(self):
        service = TimerMCP(self.endpoint("exit"))
        self.member("Pico", mcp_tools={"measure": service, "append_timer": service})
        self.start()
        for i, value in enumerate((-1, "18", True, float("inf"), float("nan"), 2**53)):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "参数错误"):
                    service.call("measure", 60, value, "invalid")
                key = f"invalid-{i}"
                self.model.return_value = dict(measure(60, value), name="append_timer" if i % 2 else "measure")
                self.submit(key, "Pico")
                self.step("Pico", key)
                self.failed(key, "参数错误")
                self.assertEqual(self.events(key, "mcp")[0]["state"], "invalid")
                self.assertEqual(self.events(key, "write_intent"), [])
        self.assertFalse((self.root / "started").exists())
        self.model.return_value = measure()
        self.submit("exit", "Pico")
        self.step("Pico")
        self.assertTrue((self.root / "started").exists())
        self.assertEqual(self.log(), [])
        self.failed("exit", "工具不可用")
        receipt, = self.events("exit", "mcp")
        self.assertEqual(receipt["state"], "unavailable")
        self.assertNotIn("driftSeconds", receipt)
        with self.assertRaisesRegex(RuntimeError, "不可用"):
            TimerMCP(self.endpoint("forged")).call("measure", 60, 18, "mismatch")
        self.assertEqual(self.log(), [["mismatch", 60, 18]])
