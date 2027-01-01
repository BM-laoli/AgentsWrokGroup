import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from orbit.agent import Permissions, PythonAgent
from orbit.registry import load_registry


class AccessPolicyTests(unittest.TestCase):
    def test_default_and_legacy_tool_limits(self):
        byte = PythonAgent("Byte", "开发", can_append_log=True)
        pico = PythonAgent("Pico", "测试", mcp_tools={"measure": object(), "append_timer": object()})
        self.assertEqual((byte.permissions.mode, byte.permissions.access, byte.permissions.can_request),
                         ("Edit", "workspace", True))
        self.assertEqual(byte.tools([]), ["read_file", "edit_file", "write_file", "append_log"])
        self.assertNotIn("write_file", byte.tools([{"name": "read_file"}]))
        self.assertEqual(pico.tools([]), ["measure", "append_timer", "run_tests"])
        self.assertEqual(pico.tools([{"name": "append_timer"}]), ["measure", "run_tests"])
        self.assertEqual(pico.tools([{}] * 2), ["run_tests"])
        self.assertEqual(pico.tools([{}] * 5), [])

    def test_modes_override_access_and_approvals(self):
        policy = Permissions("Chat", access="full")
        member = PythonAgent("A", "协调", permissions=policy, can_dispatch=True,
                             dispatch_members=("B", "C"), plan_read=True, tool_grants=("edit_file",),
                             mcp_tools={"measure": object()}, approved_tools=("read_file", "edit_file"))
        self.assertFalse(member.dispatch_enabled)
        self.assertEqual(policy.decision("read_file"), "deny")
        self.assertEqual(member.tools([]), [])
        policy.set_mode("Plan")
        self.assertTrue(member.dispatch_enabled)
        self.assertEqual(policy.decision("edit_file"), "deny")
        self.assertEqual(member.tools([]), ["read_file"])
        self.assertEqual(replace(member, plan_read=False).tools([]), [])
        policy.set_mode("Agent")
        self.assertEqual(policy.mode, "Edit")
        self.assertEqual(member.tools([]), ["measure", "edit_file"])
        self.assertEqual(policy.decision("unknown"), "deny")

    def test_approval_is_scoped_to_a_declared_tool_and_rechecked(self):
        policy = Permissions(access={"write": "ask"})
        member = PythonAgent("A", "开发", permissions=policy,
                             tool_grants=("read_file", "edit_file", "write_file", "run_tests"))
        approved = replace(member, approved_tools=("edit_file", "append_log", "run_tests"))
        self.assertEqual(policy.decision("edit_file"), "ask")
        self.assertEqual(policy.decision("run_tests"), "deny")
        self.assertEqual(approved.tools([]), ["read_file", "edit_file"])
        self.assertEqual(member.tools([]), ["read_file"])
        policy.set_access({"write": "ask", "terminal": "allow"}, can_request=False)
        self.assertEqual(policy.decision("edit_file"), "deny")
        self.assertEqual(approved.tools([]), ["read_file", "run_tests"])
        policy.set_access("readonly")
        self.assertEqual(approved.tools([]), ["read_file"])
        policy.set_access({"terminal": "ask"})
        self.assertEqual(policy.decision("run_tests"), "ask")
        self.assertEqual(approved.tools([]), ["read_file", "run_tests"])

    def test_mcp_mutation_requires_both_capabilities(self):
        policy = Permissions(access={"mcp": "ask"})
        member = PythonAgent("Pico", "测试", permissions=policy, approved_tools=("append_timer",),
                             mcp_tools={"measure": object(), "append_timer": object()})
        self.assertEqual(policy.decision("append_timer"), "deny")
        self.assertEqual(member.tools([]), [])
        policy.set_access({"mcp": "allow", "write": "ask"})
        self.assertEqual(policy.decision("append_timer"), "ask")
        self.assertEqual(member.tools([]), ["measure", "append_timer"])
        self.assertEqual(replace(member, mcp_tools={}).tools([]), [])

    def test_invalid_update_preserves_policy_and_inputs_are_copied(self):
        rules = {"write": "ask"}
        policy = Permissions(access=rules)
        rules["write"] = "allow"
        policy.access["write"] = "allow"
        with self.assertRaises(ValueError):
            policy.set_access({"write": "invalid"}, can_request=False)
        self.assertEqual(policy.decision("write_file"), "ask")

    def test_registry_loads_policy_and_rejects_invalid_settings(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "agents.json"

            def load(**settings):
                spec = dict(id="A", role="开发", tools=["read_file", "write_file"], **settings)
                path.write_text(json.dumps({"agents": [spec]}), encoding="utf-8")
                return load_registry(path).members["A"]

            member = load(mode="Agent", access={"write": "ask"}, can_request=False)
            self.assertFalse(member.permissions.can_request)
            self.assertEqual(member.tools([]), ["read_file"])
            self.assertEqual(load(access={"write": "ask"}).permissions.decision("write_file"), "ask")
            self.assertEqual(load(mode="Chat", access="full").tools([]), [])
            self.assertEqual(load().tools([]), ["read_file", "write_file"])
            for invalid in (dict(access="other"), dict(access=[]), dict(access={"typo": "allow"}),
                            dict(access={"write": True}), dict(can_request=1), dict(can_request="false"),
                            dict(approved_tools=["write_file"])):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    load(**invalid)
