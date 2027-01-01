"""List the research batches or run complete batches with python -m tests.batches R01 ..."""
import argparse
from collections import Counter
from importlib import import_module
import json
import os
from pathlib import Path
import re
import sys
import unittest

HERE = Path(__file__).parent
FLASH = {f'R{i:02}' for i in range(1, 9)}
EXTRA = {'R05': 'flash_r05_stress', 'R06': 'flash_r06_host'}
LOCAL = {'R09', 'R10', 'R11'}
LIVE = FLASH | LOCAL


def catalogue():
    batches = json.loads((HERE / 'batches.json').read_text(encoding='utf8'))
    cases = [c for path in sorted((HERE / 'scheduler_cases').glob('*.json'))
             for c in json.loads(path.read_text(encoding='utf8'))]
    source = Counter(c['id'] for c in cases)
    assigned = Counter(key for batch in batches.values() for key in batch['cases'])
    errors = {k: (source[k], assigned[k]) for k in source.keys() | assigned.keys()
              if source[k] != 1 or assigned[k] != 1}
    if errors:
        raise ValueError(f'用例编号与批次不一致（源文件次数，分批次数）{errors}')
    return batches, {c['id']: c for c in cases}


def modules(name, live=False):
    prefix = 'flash_' if live and name in FLASH else 'test_'
    if not live and name in LOCAL:
        prefix = 'local_'
    stem = prefix + name.lower()
    for item in (stem, EXTRA.get(name) if live else None):
        if item and (HERE / (item + '.py')).is_file():
            yield 'tests.' + item


def call_limit(name, cases):
    from tests.flash_audit import CAPS
    limits = CAPS.copy()
    children = {}
    for module in modules(name, live=True):
        source = import_module(module)
        limits.update(getattr(source, 'CAPS', {}))
        children.update(getattr(source, 'CHILD_CAPS', {}))
    return sum(limits[key] + children.get(key, 0) for key in cases)


def load_batch(name, *, live=False):
    suite = unittest.defaultTestLoader.loadTestsFromNames(list(modules(name, live)))
    def walk(tests):
        for item in tests:
            if isinstance(item, unittest.TestSuite):
                yield from walk(item)
            else:
                yield item.id()
    ids = set()
    for test in walk(suite):
        match = re.search(r'\.test_([a-z0-9]+)_(\d{3})(?:_|$)', test)
        if match:
            ids.add(match[1].upper() + '-' + match[2])
    return suite, ids


def block_model_bridge(event, args):
    if event == 'subprocess.Popen' and 'bridge.mjs' in str(args[1]):
        raise RuntimeError('本地调度测试禁止启动模型桥接进程')


def main():
    batches, cases = catalogue()
    parser = argparse.ArgumentParser(description="无参数列出分类。R01–R11 默认运行本地测试，真实模型须显式传入 --live。")
    parser.add_argument('batches', nargs='*', type=str.upper)
    parser.add_argument('--list', action='store_true', help='仅展开列出用例')
    parser.add_argument('--live', action='store_true', help='R01–R11 使用真实模型，会产生费用。R10 双供应商验证也读取原库')
    args = parser.parse_args()
    if args.live and set(args.batches) - LIVE:
        parser.error('真实模型批次必须为 R01–R11。')
    listing = args.list or not args.batches
    if args.live:
        os.environ['ORBIT_LIVE'] = '1'
    else:
        os.environ.pop('ORBIT_LIVE', None)
    if not args.live or listing:
        sys.addaudithook(block_model_bridge)
    suite = unittest.TestSuite()
    missing = []
    for name in dict.fromkeys(args.batches or batches):
        if name not in batches:
            parser.error(f'未知批次 {name}')
        batch = batches[name]
        tests, mapped = load_batch(name, live=args.live)
        expected = set(batch['cases'])
        if mapped - expected:
            parser.error(f'{name} 含其他批次的编号 {sorted(mapped - expected)}')
        missing.extend(sorted(expected - mapped))
        suite.addTests(tests)
        mode = "真实模型" if args.live else "本地调度"
        print(f"{name}  {batch['title']}  {mode}  已映射 {len(mapped)}/{len(expected)}", flush=True)
        if args.live and name in FLASH:
            if tests.countTestCases() != len(mapped):
                parser.error(f"{name} 的真实模型用例重复或缺少编号")
            if mapped == expected:
                print(f"  DeepSeek Flash 调用上限 {call_limit(name, expected)} 次",flush=True)
        if name in LOCAL and tests.countTestCases() != len(mapped):
            parser.error(f"{name} 的用例重复或缺少编号")
        if args.list:
            for key in batch['cases']:
                print(' ', key, cases[key]['priority'], cases[key]['title'])
    if listing:
        return 0
    if missing:
        parser.error('缺少可执行测试 ' + ', '.join(missing))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return int(not result.wasSuccessful() or bool(result.skipped))


if __name__ == '__main__':
    raise SystemExit(main())
