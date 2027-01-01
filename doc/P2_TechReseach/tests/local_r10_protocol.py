"""Offline protocol checks. The Node process imports only the pure decoder."""
import json
import os
from pathlib import Path
import subprocess

from orbit.agent import decode_response, node
from tests.local_r10_case import LocalCase, READ, V1, V2, edit
from tests.queue_harness import reply

RUNTIME = Path(__file__).resolve().parents[1] / "01-pi-runtime"
DECODE = """
import { decode, DecisionError } from './index.mjs';
import { json } from 'node:stream/consumers';
const responses = (await json(process.stdin)).map(raw => {
    try {
        return decode(raw, ['Pico', 'Atlas', '林一'], ['edit_file', 'read_file', 'write_file'],
                      false, 'TEST-KEY-942');
    } catch (error) {
        if (!(error instanceof DecisionError)) throw error;
        return { error: error.message };
    }
});
process.stdout.write(JSON.stringify(responses));
"""


class ProtocolTests(LocalCase):
    def decode(self, cases):
        result = subprocess.run([node(), "--input-type=module", "-e", DECODE], cwd=RUNTIME,
                                input=json.dumps(cases), text=True, capture_output=True,
                                encoding="utf8", timeout=15, check=True,
                                env={k: os.environ[k] for k in ("SYSTEMROOT", "PATH") if k in os.environ})
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def rejected(self, cases):
        self.start()
        responses = self.decode(list(cases))
        for i, ((raw, reason), answer) in enumerate(zip(cases.items(), responses, strict=True)):
            with self.subTest(raw=raw):
                self.assertRegex(answer["error"], reason)
                # A malformed frame arriving at the Python boundary must also fail closed.
                key = f"invalid-{i}"
                self.model.side_effect = lambda *_: decode_response(raw, 0, "TEST-KEY-942")
                self.submit(key)
                self.step("Byte", key)
                self.failed(key, "协议错误|凭据")
                self.assertEqual(self.runs(key), [("Byte", "failed")])
                self.assertEqual(len(self.events(key, "message")), 1)
                self.assertEqual(self.events(key, "decision"), [])
                self.assertEqual(self.events(key, "engineering"), [])
                self.assertEqual(self.path.read_bytes(), V1)
                self.assertFalse((self.root / "new.py").exists())
        self.assertEqual(self.model.call_count, len(cases))
        self.assertIsNone(self.q.claim("Pico"))
        self.assertIsNone(self.q.claim("Atlas"))

    def test_run_006_conflicting_actions_have_no_partial_effects(self):
        actions = [dict(reply("验收", "Pico"), name="write_file", path="new.py", content="x=1"),
                   dict(edit(), to="Pico", text="验收"), dict(READ, to="Pico", text="验收"),
                   dict(type="tool", name="write_file", path="new.py", content="x=2", source="previous_python"),
                   dict(edit(), edits=[dict(old="18", new="60", to="Pico")])]
        self.rejected({json.dumps(action): "协议错误.*字段无效" for action in actions})
        # An in-process adapter does not pass through either JSON decoder.
        self.model.side_effect = [actions[0]]
        self.submit("direct")
        self.step("Byte")
        self.failed("direct", "协议错误")
        self.assertEqual(self.runs("direct"), [("Byte", "failed")])
        self.assertEqual(self.events("direct", "decision"), [])

    def test_run_007_disconnected_stream_then_only_complete_action_accepted(self):
        self.path = self.path.rename(self.root / "timer.py")
        full = json.dumps(edit())
        self.rejected({full[:full.index("60")+1]: "回复不完整",
                       full+" disconnected": "JSON", full+full: "JSON"})
        self.model.side_effect = self.decode([json.dumps(a) for a in (READ, edit(), reply("完成"))])
        self.submit("retry", filename="timer.py")
        self.step("Byte", "retry")
        self.assertEqual(self.runs("retry"), [("Byte", "done")])
        self.assertEqual(self.path.read_bytes(), V2)
        self.assertEqual([e["name"] for e in self.events(kind="engineering")], ["read_file", "edit_file"])
        self.assertEqual(len(self.events(kind="write_intent")), 1)

    def test_run_008_duplicate_decoded_keys_and_invalid_targets(self):
        self.rejected({
            '{"type":"message","to":"Pico","to":"Atlas","text":"@Byte"}': "字段重复",
            r'{"type":"message","to":"Pico","t\u006f":"Atlas","text":"@Byte"}': "字段重复",
            '{"type":"message","to":"","text":"@Byte"}': "字段无效",
            '{"type":"message","to":{"id":"Pico"},"text":"@Byte"}': "字段无效",
            '{"type":"message","to":"Pico"}': "字段无效",
            '{"type":"transfer","to":"Pico","text":"@Byte"}': "字段无效",
            '{"type":"tool","name":"edit_file","edits":[{"old":"18","new":"1","new":"0"}]}': "字段重复",
            r'{"type":"message","to":"Pico","text":"\ud800"}': "回复不完整",
            r'{"type":"message","to":"Pico","text":"TEST-\u004bEY-942"}': "凭据",
            '{"type":"tool","name":"write_file","path":"new.py"}': "字段无效",
        })
        safe = reply('日志中出现 "to": "Atlas" 和 @Byte', "Pico")
        self.assertEqual(self.decode([json.dumps(safe)]), [safe])
