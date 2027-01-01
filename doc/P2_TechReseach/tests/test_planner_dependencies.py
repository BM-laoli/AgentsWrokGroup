import unittest

from orbit.planning.decompose import Step
from orbit.planning.dependencies import link_files


class FileDependencyTests(unittest.TestCase):
    def test_link_within_original_stages(self):
        steps = [
            Step("s1", "edit", "修改", filename="src/a.py"),
            Step("s2", "edit", "修改", filename="lib/b.py"),
            Step("s3", "test", "测试", ("s1", "s2"), "src/a.py"),
            Step("s4", "test", "测试", ("s1", "s2"), "lib/b.py"),
        ]
        self.assertEqual(link_files(steps, {}), steps)
        linked = link_files(steps, {"lib/b.py": ["src/a.py"]})
        self.assertEqual([s.after for s in linked], [(), ("s1",), ("s1", "s2"), ("s1", "s2", "s3")])

    def test_conflicts(self):
        first = Step("s1", "edit", "修改", filename="a.py")
        second = Step("s2", "edit", "修改", filename="a.py")
        self.assertEqual(link_files([first, second], {})[1].after, ("s1",))
        later = Step("s2", "edit", "修改", ("s1",), "b.py")
        for deps in ({"a.py": ["b.py"]}, {"a.py": ["b.py"], "b.py": ["a.py"]}):
            with self.subTest(deps=deps), self.assertRaises(ValueError):
                link_files([first, later], deps)
