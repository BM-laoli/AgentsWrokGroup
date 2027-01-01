import unittest

from tests.batches import block_model_bridge, catalogue, modules


class BatchTests(unittest.TestCase):
    def test_all_cases_are_assigned_exactly_once(self):
        batches, cases = catalogue()
        self.assertTrue(all(b['cases'] for b in batches.values()))
        self.assertGreaterEqual(len(cases), 185)
        self.assertTrue(all(c['priority'] in ('P0', 'P1', 'P2') for c in cases.values()))

    def test_default_batch_modules_are_local(self):
        for i in range(1, 9):
            self.assertEqual(list(modules(f'R{i:02}')), [f'tests.test_r{i:02}'])
        for i in (9, 10, 11):
            self.assertEqual(list(modules(f'R{i:02}')), [f'tests.local_r{i:02}'])
            self.assertEqual(list(modules(f'R{i:02}', live=True)), [f'tests.test_r{i:02}'])
        self.assertEqual(list(modules('R05', live=True)), ['tests.flash_r05', 'tests.flash_r05_stress'])
        self.assertEqual(list(modules('R06', live=True)), ['tests.flash_r06', 'tests.flash_r06_host'])
        for i in (7, 8):
            self.assertEqual(list(modules(f'R{i:02}', live=True)), [f'tests.flash_r{i:02}'])

    def test_local_guard_blocks_both_command_line_formats(self):
        for argv in (['node', '/runtime/bridge.mjs'], r'node "F:\runtime\bridge.mjs"'):
            with self.assertRaises(RuntimeError):
                block_model_bridge('subprocess.Popen', ('node', argv, None, {}))
        block_model_bridge('subprocess.Popen', ('python', ['python', 'pet_suite.py'], None, {}))
