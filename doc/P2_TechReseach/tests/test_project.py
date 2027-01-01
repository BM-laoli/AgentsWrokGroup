from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import demo
from orbit.project import create_file


class ProjectTests(TestCase):
    def test_round_trip(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace" / "pet"
            events = []
            actions = [
                dict(type="tool", name="write_file", path="timer.py", content="print('番茄')"),
                dict(type="message", to="林一", text="文件已保存"),
            ]
            with patch("orbit.agent.pi", side_effect=actions) as pi:
                demo.run("Byte", "写文件", thread="pet", credentials={}, previous=[], emit=events.append, root=root)
            result = pi.call_args.args[0]["observations"][0]
            data = (root / "timer.py").read_bytes()
            self.assertEqual(result["bytes"], len(data))
            self.assertEqual(data.decode(), "print('番茄')\n")
            self.assertTrue(any(e["type"] == "file" for e in events))
            with self.assertRaises(ValueError):
                create_file("timer.py", "pass", root)
            self.assertEqual((root / "timer.py").read_bytes(), data)

    def test_reject_invalid_targets(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace" / "pet"
            for path in ("../escape.py", "C:/escape.py", "CON.txt", ".env", "bad.exe", "broken.py"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    create_file(path, "bad !!!" if path == "broken.py" else "pass", root)
            self.assertFalse(root.exists())
