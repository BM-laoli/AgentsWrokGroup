"""All 26 offline Agent Runtime cases. Run with python -m unittest -v tests.local_r10."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
import json
import sqlite3
from threading import Barrier, Event
from unittest.mock import patch

import demo
from orbit.agent import ModelError, PythonAgent, check_failure, decode_response, model_environment
from orbit.engineering import revision
from orbit.run_limits import Limits, TransientError
from tests.local_r10_case import LocalCase, READ, TEST, V1, V2, edit
from tests.local_r10_mcp import MCPTests
from tests.local_r10_protocol import ProtocolTests
from tests.local_r10_tools import ToolTests
from tests.queue_harness import reply


class LimitTests(LocalCase):
    def test_run_001_tool_receipts_stay_in_one_run_until_handoff(self):
        self.start()
        checkpoints = []

        def decide(request, _):
            checkpoints.append((self.runs("T1"), self.events("T1", "engineering"), self.path.read_bytes()))
            return [READ, edit(), reply("请验收", "Pico"), reply("收到")][len(checkpoints)-1]

        self.model.side_effect = decide
        self.submit("T1", budget=4)
        first = self.step("Byte", "T1")
        self.assertEqual(self.runs("T1"), [("Byte", "handed_off"), ("Pico", "queued")])
        self.assertEqual(self.remaining("T1"), 1)
        receipts = self.events("T1", "engineering")
        self.assertEqual([e["revision"] for e in receipts], list(map(revision, (V1, V2))))
        ids = [e["call_id"] for e in receipts]
        self.assertEqual(len(set(ids)), 2)
        decisions = self.events("T1", "decision")
        self.assertEqual([d["action"] for d in decisions], ["read_file", "edit_file", "message"])
        self.assertEqual({e["run_id"] for e in decisions+receipts}, {first["id"]})
        for i in range(3):
            self.assertEqual(checkpoints[i], ([("Byte", "running")], receipts[:i], V1 if i < 2 else V2))
            request = self.requests[i]
            self.assertEqual([o["call_id"] for o in request["observations"]], ids[:i])
            self.assertEqual(len(request["history"]), 1)
        next_run = self.step("Pico", "T1")
        self.assertNotEqual(first["id"], next_run["id"])
        self.assertEqual(self.requests[-1]["observations"], [])
        self.assertEqual(self.rows("SELECT id,remaining FROM tasks"), [("T1", 0)])

    def test_run_002_eighteen_calls_across_handoffs(self):
        q = self.start(limits=Limits(detect_loops=False))
        ring = {"Byte": "Pico", "Pico": "Atlas", "Atlas": "Byte"}
        self.model.side_effect = lambda req, _: reply(f"进度{self.model.call_count}", ring[req["agent"]])
        self.submit("chain", budget=18)
        for i, name in enumerate(list(ring) * 6):
            self.step(name, "chain")
            self.assertEqual(self.remaining("chain"), 17-i)
        # A scheduler can settle the last handoff immediately or at its next claim.
        last = q.claim("Byte")
        if last:
            q.execute(last)
        self.failed("chain", "预算")
        self.assertIsNone(q.active())
        self.assertEqual([r["agent"] for r in self.requests], list(ring) * 6)
        self.assertEqual(self.model.call_count, 18)
        self.assertFalse(any(state == "done" for _, state in self.runs("chain")))
        self.assertFalse(any(e["to"] == demo.USER for e in self.events("chain", "decision")))

    def test_run_003_concurrent_debit_before_request(self):
        self.members["Nova"] = PythonAgent("Byte", "开发")
        q = self.start()
        gate, entered, release = Barrier(2, timeout=5), Event(), Event()
        calls = []

        def hold(req, _):
            calls.append(req["identity"])
            entered.set()
            if not release.wait(8):
                raise TimeoutError
            return reply("收到")

        def race(job):
            gate.wait()
            q.execute(job)

        self.model.side_effect = hold
        q.collaboration.dispatch("shared", "G", "报到", ["Byte", "Nova"], root=self.root, shared_budget=1)
        jobs = [q.claim(name) for name in ("Byte", "Nova")]
        with ThreadPoolExecutor(2) as pool:
            pending = [pool.submit(race, job) for job in jobs]
            try:
                self.assertTrue(entered.wait(5))
                done, running = wait(pending, return_when=FIRST_COMPLETED, timeout=5)
                self.assertEqual((len(done), len(running)), (1, 1))
                self.assertEqual(self.rows("SELECT remaining FROM plan_budget"), [(0,)])
                self.assertCountEqual(self.rows("SELECT state FROM runs"), [("failed",), ("running",)])
                self.assertEqual(len(calls), 1)
            finally:
                release.set()
            for future in pending:
                future.result()
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual(self.rows("SELECT agent FROM runs WHERE state='done'"), [(calls[0],)])
        self.assertIn("共享", self.events(kind="error")[0]["message"])

    def test_run_004_repeated_direction_stops_only_this_task(self):
        self.start()
        outbound = reply("你再检查一下", "Pico")
        inbound = reply("你再检查一下", "Byte")
        self.model.side_effect = [outbound, inbound, outbound, inbound, outbound, outbound, reply("完成")]
        self.submit("loop", budget=18)
        for name in ["Byte", "Pico"]*2 + ["Byte"]:
            self.step(name, "loop")
        self.failed("loop", "Byte → Pico.*没有新版本")
        self.assertEqual(self.remaining("loop"), 13)
        self.assertEqual(sum(e["agent"] == "Byte" for e in self.events("loop", "message")), 2)
        self.assertEqual(self.runs("loop").count(("Pico", "handed_off")), 2)
        self.submit("fresh")
        self.step("Byte", "fresh")
        self.step("Pico", "fresh")
        self.assertEqual(self.runs("fresh")[-1], ("Pico", "done"))

    def test_run_005_retest_each_distinct_revision(self):
        self.path.write_text("""class Potato:
    def extend(self):
        if self.state == '空闲': return
        self.remaining += 60
        if self.deadline is not None: self.deadline += 120
    def contextMenuEvent(self): self.extend()
""", encoding="utf8")
        self.start()
        changes = iter([("空闲", "待机"), ("remaining += 60", "remaining += 300"),
                        ("deadline += 120", "deadline += 300")])

        def decide(req, _):
            obs = req["observations"]
            if req["agent"] == "Pico":
                if not obs:
                    return TEST
                return reply("请修复", "Byte") if obs[0]["exit_code"] else reply("通过")
            if not obs:
                return READ
            return edit(*next(changes)) if len(obs) == 1 else reply("请复测", "Pico")

        self.model.side_effect = decide
        self.submit("versions", "Pico", budget=18)
        for name in ["Pico", "Byte"] * 3 + ["Pico"]:
            self.step(name, "versions")
        reports = self.events("versions", "engineering")
        suites = [e for e in reports if e["name"] == "run_tests"]
        self.assertEqual([e["exit_code"] for e in suites], [1, 1, 1, 0])
        self.assertEqual(len({e["revision"] for e in suites}), 4)
        self.assertEqual([e["revision"] for e in reports if e["name"] == "edit_file"],
                         [e["revision"] for e in suites[1:]])
        self.assertEqual([e["text"] for e in self.events("versions", "message") if e["agent"] == "Byte"],
                         ["@Pico 请复测"]*3)
        self.assertEqual(self.runs("versions")[-1], ("Pico", "done"))
        self.assertEqual(self.remaining("versions"), 1)

    def test_run_009_timeout_retry_cannot_revive_expired_generation(self):
        self.members["Nova"] = PythonAgent("Atlas", "接收")
        self.member("Byte", model_timeout=10)
        q = self.start(limits=Limits(retries=1))
        q.collaboration.configure("G", self.root, {name: name for name in self.members})
        entered, timeout = Event(), Event()
        attempts = []
        late = reply("迟到", "Nova")

        def decide(req, _, **kw):
            if req["agent"] != "Byte":
                return reply("收到")
            attempts.append((self.now, kw["timeout"]))
            if len(attempts) == 1:
                entered.set()
                if not timeout.wait(6):
                    raise TimeoutError
                check_failure({"status": 408})
            return reply("检查", "Pico")

        self.model.side_effect = decide
        self.submit("slow", thread="G")
        self.submit("fast", "Pico")
        old = q.claim("Byte")
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(q.execute, old)
            try:
                self.assertTrue(entered.wait(5))
                self.step("Pico", "fast")
                self.assertEqual(self.runs("fast"), [("Pico", "done")])
                self.assertFalse(pending.done())
                self.now = 10
            finally:
                timeout.set()
            pending.result()
        self.assertEqual(self.runs("slow"), [("Byte", "backoff")])
        self.assertIsNone(q.claim("Byte"))
        self.now = 11
        new = q.claim("Byte")
        self.assertGreater(new["generation"], old["generation"])
        # Even while the replacement is running the old generation is stale.
        with q.tx() as db:
            q._deliver(db, old, late["to"], late["text"])
        q.execute(new)
        self.step("Pico", "slow")
        with q.tx() as db:
            q._deliver(db, old, late["to"], late["text"])
        self.assertEqual(attempts, [(0, 10), (11, 10)])
        self.assertEqual(self.runs("slow"), [("Byte", "handed_off"), ("Pico", "done")])
        self.assertEqual(self.remaining("slow"), 3)
        self.assertEqual([d["to"] for d in self.events("slow", "decision")], ["Pico", demo.USER])
        self.assertIsNone(q.claim("Nova"))

    def profiles(self, **bindings):
        """Exercise real read-only profile selection on synthetic, temporary rows only."""
        self.enterContext(patch("orbit.run_limits._unprotect", lambda blob, _: blob.decode()))
        self.store.credentials = lambda: dict(base_url="https://a.invalid/", model="M1", api_key="fixture-A")
        paths = {}
        for name, provider in bindings.items():
            paths[name] = self.root / (name + ".sqlite")
            with closing(sqlite3.connect(paths[name])) as db, db:
                db.execute("CREATE TABLE config(id,base_url,model,protected_key)")
                db.execute("INSERT INTO config VALUES(1,?,?,?)",
                           (f"https://{provider.lower()}.invalid", "M2", f"fixture-{provider}".encode()))
        return Limits(profiles=paths, retries=1)

    def test_run_010_cooldown_shared_by_credential_not_file_or_model(self):
        self.members["Nova"] = PythonAgent("Atlas", "接收")
        q = self.start(limits=self.profiles(Pico="A", Nova="B"))
        q.collaboration.configure("G", self.root, {name: name for name in self.members})
        calls = []

        def decide(req, profile):
            calls.append((req["identity"], self.now, profile["api_key"]))
            if len(calls) == 1:
                check_failure(dict(status=429, retry_after=8))
            return reply("收到")

        self.model.side_effect = decide
        for name in ("Byte", "Pico", "Nova"):
            self.submit(name, name, thread="G")
        pending = q.claim("Pico")
        self.step("Byte")
        q.execute(pending)
        self.assertEqual(self.remaining("Pico"), 6)
        self.assertEqual(self.runs("Pico"), [("Pico", "backoff")])
        self.step("Nova")
        self.assertEqual(self.runs("Nova"), [("Nova", "done")])
        for self.now in (0, 7):
            for name in ("Byte", "Pico"):
                self.assertIsNone(q.claim(name))
        self.now = 8
        for name in ("Byte", "Pico"):
            self.step(name)
            self.assertEqual(self.runs(name), [(name, "done")])
        self.assertEqual(calls, [("Byte", 0, "fixture-A"), ("Nova", 0, "fixture-B"),
                                ("Byte", 8, "fixture-A"), ("Pico", 8, "fixture-A")])
        self.assertEqual(self.remaining("Byte"), 4)
        self.assertNotIn("fixture-", str(self.rows("SELECT * FROM model_cooldown")))

    def test_run_011_reject_auth_echo_and_unsafe_error_bodies(self):
        key = "TEST-KEY-942"
        q = self.start()
        self.model.side_effect = lambda *_: decode_response(
            json.dumps({"status": 401, "error": "Rejected bearer " + key}), 1, key)
        self.submit("auth", "Atlas")
        self.step("Atlas")
        self.failed("auth", "认证.*401")
        self.assertEqual(self.runs("auth"), [("Atlas", "failed")])
        self.assertEqual(self.model.call_count, 1)
        self.assertIsNone(q.claim("Atlas"))
        self.assertFalse(self.rows("SELECT * FROM model_failures"))
        self.assertNotIn(key, str(self.rows("SELECT payload FROM events")) + str(self.requests))
        self.assertEqual(len(self.events("auth", "message")), 1)
        for body in ('{"error":"private-body"}', '{"error":{"diagnostic":"private-body"}}',
                     r'{"type":"message","to":"Pico","text":"TEST-\u004bEY-942"}'):
            with self.subTest(body=body), self.assertRaises(ModelError) as caught:
                decode_response(body, int("error" in body), key)
            self.assertNotIn("private-body", str(caught.exception))
            self.assertNotIn(key, str(caught.exception))
        # Local diagnostics are actionable even though provider bodies are suppressed.
        with self.assertRaisesRegex(ModelError, "未授权工具：edit_file"):
            decode_response('{"error":"未授权工具：edit_file"}', 1, key)

    def test_run_012_retry_schedule_stops_and_releases_slot(self):
        q = self.start()
        calls = []

        def decide(*_):
            calls.append(self.now)
            if len(calls) <= 3:
                check_failure(dict(status=503))
            return reply("成功")

        self.model.side_effect = decide
        self.submit("down")
        for self.now in (0, 1, 3):
            self.step("Byte", "down")
            self.assertIsNone(q.claim("Byte"))
        self.now = 60
        self.assertIsNone(q.claim("Byte"))
        self.assertEqual(calls, [0, 1, 3])
        self.failed("down", "暂时不可用.*3 次")
        self.assertEqual(self.runs("down"), [("Byte", "failed")])
        self.assertEqual(self.remaining("down"), 3)
        self.submit("next")
        self.step("Byte", "next")
        self.assertEqual(self.runs("next"), [("Byte", "done")])
        for invalid in (10**1000, float("nan"), float("inf"), True, -1, "3"):
            self.assertEqual(TransientError(429, invalid).delay, 0)

    def test_run_026_concurrent_profiles_isolate_request_and_response(self):
        q = self.start(limits=self.profiles(Pico="B"))
        gate, release = Barrier(2, timeout=5), Event()
        requests = {}
        markers = {"Byte": "B7184", "Pico": "P3592"}

        def decide(req, profile):
            name = req["agent"]
            requests[name] = req, model_environment(profile)
            gate.wait()
            if name == "Byte" and not release.wait(8):
                raise TimeoutError
            return reply(markers[name])

        self.model.side_effect = decide
        for name, marker in markers.items():
            self.submit(name, name, text=marker)
        with ThreadPoolExecutor(2) as pool:
            first, second = [pool.submit(q.execute, q.claim(name)) for name in markers]
            try:
                second.result(timeout=7)
                self.assertEqual(self.runs("Pico"), [("Pico", "done")])
                self.assertEqual(self.runs("Byte"), [("Byte", "running")])
            finally:
                release.set()
            first.result(timeout=5)
        self.assertEqual(self.model.call_count, 2)
        for name, (url, model, auth) in {
            "Byte": ("https://a.invalid/", "M1", "fixture-A"),
            "Pico": ("https://b.invalid", "M2", "fixture-B"),
        }.items():
            req, env = requests[name]
            self.assertEqual({k: v for k, v in env.items() if k.startswith("ORBIT_")},
                             dict(ORBIT_API_BASE=url, ORBIT_MODEL=model, ORBIT_API_KEY=auth))
            self.assertEqual(req["history"], [dict(sender=demo.USER, text="@"+name+" "+markers[name])])
            sent, received = self.events(name, "message")
            self.assertEqual((received["run_id"], received["agent"], received["text"]),
                             (sent["run_id"], name, "@林一 "+markers[name]))
            self.assertEqual(self.remaining(name), 5)
        self.assertNotIn("fixture-", str(self.requests) + str(self.events()))
        self.assertIsNot(requests["Byte"][1], requests["Pico"][1])
