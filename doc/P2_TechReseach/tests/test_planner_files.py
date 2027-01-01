import unittest

from orbit.planning.decompose import decompose, decompose_files


class PlannerFilesTests(unittest.TestCase):
    files = ["src/a.py", "lib/b.py"]

    def test_parallel_and_batch(self):
        for goal in ("修改 src/a.py，同时修改 lib/b.py，然后运行测试",
                     "修改 src/a.py 和 lib/b.py，然后运行测试", "修复计时误差并运行测试"):
            with self.subTest(goal=goal):
                steps = decompose_files(goal, self.files)
                self.assertEqual([s.filename for s in steps], self.files * 2)
                self.assertEqual([s.kind for s in steps], ["edit", "edit", "test", "test"])
                self.assertEqual([s.after for s in steps], [(), (), ("s1", "s2"), ("s1", "s2")])

    def test_barrier_and_specific_target(self):
        steps = decompose_files("修改 src/a.py，然后修改 lib/b.py，然后运行测试", self.files)
        self.assertEqual([s.after for s in steps], [(), ("s1",), ("s2",), ("s2",)])
        steps = decompose_files("运行 src/a.py 的测试", self.files)
        self.assertEqual([s.filename for s in steps], ["src/a.py"])
        self.assertIsNone(decompose("修复计时误差")[0].filename)

    def test_scope_and_limits(self):
        for goal in ("修改 a.py", "修改 src/a.py 和 other.py", "不要修改 src/a.py",
                     "修改 src/a.py，同时修改 src/a.py"):
            steps = decompose_files(goal, self.files)
            self.assertEqual([(s.kind, s.filename) for s in steps], [("analyze", None)])
        steps = decompose_files("运行测试", self.files + ["doc.md"])
        self.assertEqual([s.filename for s in steps], self.files)
        with self.assertRaises(ValueError):
            decompose_files("运行测试", ["doc.md"])
        with self.assertRaises(ValueError):
            decompose_files("修复计时误差并运行测试", [f"{i}.py" for i in range(5)])
