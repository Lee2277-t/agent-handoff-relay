import json
import subprocess
import sys
import tempfile
from pathlib import Path


APP = Path(__file__).resolve().parents[1]
PRODUCT = '''from normalize import normalize_sku


def totals_by_sku(rows):
    totals = {}
    for sku, price in rows:
        key = normalize_sku(sku)
        totals[key] = totals.get(key, 0) + int(float(price) * 100)
    return totals
'''
NORMALIZER = '''def normalize_sku(value):
    return value.strip().upper()
'''
TEST_HEADER = '''from pathlib import Path

with Path("checks-run.log").open("a", encoding="utf8") as history:
    history.write(Path(__file__).stem + "\\n")
'''
CHECK_NORMALIZE = TEST_HEADER + '''
from normalize import normalize_sku

assert normalize_sku(" ab-01 ") == "AB-01"
assert normalize_sku("ab-02") == "AB-02"
print("normalize passed")
'''
CHECK_TOTALS = TEST_HEADER + '''
import json
from totals import totals_by_sku

rows = [(" A-1 ", "0.29"), ("a-1", "1.10"), ("B-2", "10.03"), ("b-2", "-0.06")]
expected = json.loads(Path('fixtures/expected.json').read_text(encoding='utf8'))
assert totals_by_sku(rows) == expected, totals_by_sku(rows)
assert totals_by_sku([]) == {}
assert totals_by_sku([(" test ", "90071992547409.93")]) == {"TEST": 9007199254740993}
print("totals passed")
'''
PROJECT_README = '''# 库存汇总示例

输入为 `(SKU, 十进制金额字符串)`，金额最多两位小数，允许退款出现负数。输出按规范化 SKU 汇总，金额单位为整数分。使用 Python 标准库。项目正在完成两步验收：先验证 SKU 规范化，再验证金额汇总。保持原公开函数签名。

两个独立检查分别在 `check_normalize.py` 和 `check_totals.py`。`checks-run.log` 仅记录检查运行次数。
'''


def engine(root, *args):
    return [sys.executable, str(APP / 'handoff.py'), '--project', str(root), *map(str, args)]


def call(root, *args, expected=0):
    result = subprocess.run(engine(root, *args), cwd=root, capture_output=True, timeout=35)
    if result.returncode != expected:
        raise RuntimeError(result.stdout.decode('utf8', errors='replace') + result.stderr.decode('utf8', errors='replace'))
    return json.loads(result.stdout)


def seed(root, *, tracked, use_codex=False):
    root.mkdir(parents=True, exist_ok=False)
    (root / 'fixtures').mkdir()
    (root / 'fixtures' / 'expected.json').write_text('{"A-1":139,"B-2":997}\n', encoding='utf8')
    files = {'README.md': PROJECT_README, '.gitignore': 'checks-run.log\n__pycache__/\n',
             'normalize.py': 'def normalize_sku(value):\n    return value\n',
             'totals.py': 'def totals_by_sku(rows):\n    raise NotImplementedError\n',
             'check_normalize.py': CHECK_NORMALIZE, 'check_totals.py': CHECK_TOTALS}
    for name, content in files.items():
        (root / name).write_text(content, encoding='utf8')
    if tracked:
        call(root, 'connect', *(['--codex', '--allow-verify'] if use_codex else []))
        plan = {'goal': '完成库存金额汇总的两步验收', 'steps': [
            {'id': 'normalize', 'title': 'SKU 去空格并转为大写', 'check': 'check_normalize.py', 'files': ['normalize.py']},
            {'id': 'totals', 'title': '按 SKU 汇总整数分，保留精度并覆盖退款', 'check': 'check_totals.py',
             'files': ['totals.py', 'normalize.py'], 'watchDirs': ['fixtures']},
        ]}
        path = root / '.agent-handoff' / 'plan.json'
        path.write_text(json.dumps(plan, ensure_ascii=False), encoding='utf8')
        rev = call(root, 'track', '--file', path, '--expect', 'none')['revision']
    else:
        (root / 'AGENTS.md').write_text('继续项目时从 HANDOFF.md 接手。保持 README.md 中的限制。\n', encoding='utf8')
        (root / 'HANDOFF.md').write_text('''# 库存汇总

本批先完成 SKU 规范化，再完成金额汇总。第一步用 `check_normalize.py`，第二步用 `check_totals.py`。这是开工时的交接，实施进度请检查当前文件和测试。约束见 `README.md`。
''', encoding='utf8')
    (root / 'normalize.py').write_text(NORMALIZER, encoding='utf8')
    if tracked:
        call(root, 'verify', 'normalize', '--check', 'check_normalize.py', '--expect', rev)
    else:
        subprocess.run([sys.executable, '-B', '-c', 'import runpy, sys; sys.path.insert(0, "."); '
                        'runpy.run_path("check_normalize.py", run_name="__main__")'],
                       cwd=root, check=True, capture_output=True)
    (root / 'checks-run.log').write_text('', encoding='utf8')
    # A process doing the second edit disappears before it can hand off or run the check.
    stopped = subprocess.run([sys.executable, '-c', 'from pathlib import Path; import os, sys; '
                              'Path("totals.py").write_text(sys.argv[1], encoding="utf8"); os._exit(91)', PRODUCT], cwd=root)
    if stopped.returncode != 91:
        raise RuntimeError('中断示例未按预期结束。')


def timeout_demo(root):
    root.mkdir()
    (root / 'input.txt').write_text('ready', encoding='utf8')
    (root / 'test_ready.py').write_text('''import unittest
from pathlib import Path

class Ready(unittest.TestCase):
    def test_input(self):
        Path('runner-entered').touch()
        self.assertEqual(Path('input.txt').read_text(), 'ready')
''', encoding='utf8')
    plan = call(root, 'track', '--goal', 'Demonstrate a late runner', '--check', 'test_ready.py',
                '--ref', 'input.txt', '--expect', 'none')
    prepared = call(root, 'verify', 'check', '--check', 'test_ready.py', '--runner', 'unittest',
                    '--prepare', '--expect', plan['revision'])
    pending = call(root, 'resume', '--json')['recovery']['next']
    assert pending['execution']['state'] == 'prepared'
    withdrawn = call(root, 'abandon', 'check', '--expect', pending['abandonArgs']['revision'])
    delayed = subprocess.run(prepared['argv'], cwd=root, capture_output=True, timeout=15)
    assert delayed.returncode != 0 and not (root / 'runner-entered').exists()
    print('A prepared check was withdrawn. The late command exited before running the test.')
    prepared = call(root, 'verify', 'check', '--check', 'test_ready.py', '--runner', 'unittest',
                    '--prepare', '--expect', withdrawn['revision'])
    subprocess.run(prepared['argv'], cwd=root, check=True, capture_output=True, timeout=15)
    receipt = call(root, 'settle', 'check', '--expect', prepared['revision'], '--wait-seconds', '0')
    assert receipt['status'] == 'passed' and receipt['launchedAt'] and receipt['next'] is None
    print('A new session recorded the original result without running the test again.')


def main():
    with tempfile.TemporaryDirectory(prefix='handoff-demo-') as temp:
        root = Path(temp) / 'inventory'
        seed(root, tracked=True)
        recovery = call(root, 'resume', '--json')['recovery']
        assert recovery['steps'][0]['status'] == 'accepted'
        assert recovery['next']['id'] == 'totals' and recovery['next']['status'] == 'changed'
        print('Editor interrupted during amount totals. Resume skips the accepted SKU check.')
        failed = call(root, 'verify', 'totals', '--check', 'check_totals.py', '--expect', recovery['revision'], expected=4)
        fixed = 'from decimal import Decimal\n' + PRODUCT.replace('int(float(price) * 100)', 'int(Decimal(price) * 100)')
        (root / 'totals.py').write_text(fixed, encoding='utf8')
        call(root, 'verify', 'totals', '--check', 'check_totals.py', '--expect', failed['revision'])
        assert call(root, 'resume', '--json')['recovery']['next'] is None
        assert (root / 'checks-run.log').read_text(encoding='utf8').splitlines() == ['check_totals', 'check_totals']
        print('Amount check failed, then passed after the fix. Previously accepted checks rerun: 0.')
        (root / 'fixtures' / 'expected.json').write_text('{"A-1":140,"B-2":997}\n', encoding='utf8')
        pending = call(root, 'resume', '--json')['recovery']['next']
        assert pending['id'] == 'totals' and pending['changedDirs'] == ['fixtures']
        changed = pending['scopeChanges'][0]['paths']
        assert changed == [{'change': 'modified', 'path': 'fixtures/expected.json'}]
        print('fixtures/expected.json changed. The old amount receipt now requires re-verification.')
        timeout_demo(Path(temp) / 'timeout')


if __name__ == '__main__':
    main()
