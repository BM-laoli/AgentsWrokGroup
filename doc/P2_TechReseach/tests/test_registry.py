import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from orbit.capabilities import TimerMCP
from orbit.registry import load_registry


class RegistryTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory(dir=Path(__file__).resolve().parents[1]))
        self.path = Path(folder) / "agents.json"

    def load(self, *agents):
        self.path.write_text(json.dumps({"agents": agents}), encoding="utf-8")
        return load_registry(self.path)

    def test_default_roster(self):
        registry = load_registry()
        self.assertEqual([registry.capacities[k] for k in ("Atlas", "Byte", "Pico")], [1, 3, 2])
        atlas, byte, pico = (registry.members[k] for k in ("Atlas", "Byte", "Pico"))
        self.assertEqual(atlas.dispatch_members, ("Byte", "Pico"))
        self.assertEqual(atlas.tool_grants, ())
        self.assertEqual(atlas.tools([]), [])
        atlas.permissions.set_mode("Plan")
        self.assertEqual(atlas.tools([]), ["read_file"])
        self.assertIn("原样传给 Pico", atlas.prompt)
        self.assertEqual(byte.tool_grants, ("read_file", "edit_file", "write_file"))
        self.assertEqual(byte.skill_paths, ("engineering",))
        self.assertEqual(pico.tool_grants, ("run_tests",))
        self.assertEqual(pico.skill_paths, ("timer-check",))
        self.assertIsInstance(pico.mcp_tools["measure"], TimerMCP)

    def test_configured_bindings_and_minimal_member(self):
        registry = self.load(
            dict(id="组长", role="协调", mode="Plan", prompt="先核对", tools=["read_file"],
                 dispatch_members=["乙", "Byte"], profile="profiles/local.sqlite3"),
            dict(id="Byte", role="记录"), dict(id="乙", role="复核"))
        lead, byte = registry.members["组长"], registry.members["Byte"]
        self.assertEqual((lead.prompt, lead.permissions.mode, lead.tool_grants), ("先核对", "Plan", ("read_file",)))
        self.assertEqual(lead.dispatch_members, ("乙", "Byte"))
        self.assertEqual(registry.profiles, {"组长": self.path.parent / "profiles/local.sqlite3"})
        self.assertEqual((byte.tool_grants, byte.dispatch_members, byte.skill_paths), ((), (), ()))
        self.assertEqual(byte.tools([]), [])
        self.assertEqual((byte.identity, byte.peers, byte.prompt), (None, (), ""))
        self.assertEqual((byte.permissions.mode, registry.capacities["Byte"]), ("Edit", 1))

    def test_reject_invalid_bindings(self):
        self.path.write_text('{"agents":[{"id":"A","role":"x","role":"y"}]}', encoding="utf-8")
        with self.assertRaises(ValueError):
            load_registry(self.path)
        for change in (
            dict(id="乙"), dict(id="林一"), dict(id="../A"), dict(role=" "), dict(prompt=1),
            dict(mode="Admin"), dict(plan_read="false"), dict(read_group_memory="false"),
            dict(read_project_memory=1), dict(capacity=True), dict(capacity=33), dict(api_key="invalid"),
            dict(tools=["measure"]), dict(tools=["read_file"] * 2), dict(tools="read_file"),
            dict(skill="../engineering"), dict(mcp=["append_timer"]), dict(mcp=[{"command": "x"}]),
            dict(profile={}), dict(profile="https://example.invalid/x.db"), dict(profile="raw-key"),
            dict(dispatch_members=["乙"]), dict(dispatch_members=["乙", "乙"]),
            dict(dispatch_members=["甲", "乙"]), dict(dispatch_members=["乙", "丙"]),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.load({"id": "甲", "role": "协调", **change}, dict(id="乙", role="复核"))
