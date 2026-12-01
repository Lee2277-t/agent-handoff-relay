import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


APP = Path(__file__).resolve().parents[1]
CLI = APP / 'handoff.py'
FLAGS = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0


def invoke(root, *args, code=0):
    run = subprocess.run([sys.executable, str(CLI), '--project', str(root), *map(str, args)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20, creationflags=FLAGS)
    assert run.returncode == code, run.stdout.decode(errors='replace') + run.stderr.decode(errors='replace')
    return json.loads(run.stdout)


def document(path, next_step='预览发布检查：QH-481'):
    path.write_text(f'''# 片头素材交接

## 目标

完成发布前的素材检查。

## 进展与证据

检查列表已经写出；产物校验尚未运行。

## 停点与未验证

还没核对发布清单的预览输出。

## 下一步

{next_step}。先读关键文件再安排验证。
''', encoding='utf8')


def installation(root):
    root.mkdir()
    main = root / 'AGENTS.md'
    override = root / 'AGENTS.override.md'
    config = root / '.codex' / 'config.toml'
    config.parent.mkdir()
    original = '\ufeff# 项目规则\r\n\r\n保留这行。\r\n'.encode('utf8')
    replacement = '独立覆盖规则\r\n'.encode('utf8')
    main.write_bytes(original)
    override.write_bytes(replacement)
    config.write_bytes(b'[features]\nexisting = true\n')
    assert invoke(root, 'resume', '--json')['status'] == 'empty'
    preview = invoke(root, 'connect', '--codex', '--dry-run')
    assert preview['updated'][:2] == ['AGENTS.md', 'AGENTS.override.md']
    assert preview['updated'][2:] == (['.agent-handoff/runtimes.json'] if preview['runtimes'] else [])
    assert main.read_bytes() == original and not (root / '.agent-handoff').exists()
    connected = invoke(root, 'connect', '--codex')
    assert connected['codexConfig'] == 'preserved' and '[mcp_servers.project_handoff]' in connected['codexToml']
    assert main.read_bytes().startswith(original) and override.read_bytes().startswith(replacement)
    assert config.read_bytes() == b'[features]\nexisting = true\n'
    assert invoke(root, 'connect', '--codex')['updated'] == []
    damaged = b'\n<!-- PROJECT-HANDOFF:BEGIN -->\n'
    override.write_bytes(damaged)
    previous = main.read_bytes()
    assert invoke(root, 'connect', code=2)['error']
    assert main.read_bytes() == previous and override.read_bytes() == damaged
    print('PASS project routing: dry run, preserve BOM and CRLF, Codex override, idempotence and refused corrupt marker')


def relocate_codex(root):
    old_install = root.parent / "旧版 Relay '目录"
    old_install.mkdir()
    for source in APP.glob('*.py'):
        shutil.copyfile(source, old_install / source.name)
    for name, permission in [('Read only', ()), ('Verification enabled', ('--allow-verify',))]:
        project = root / name
        project.mkdir(parents=True)
        rules = project / 'AGENTS.md'
        project_rules = '# Local rules\n'
        rules.write_text(project_rules, encoding='utf8')
        run = subprocess.run([sys.executable, str(old_install / CLI.name), '--project', str(project),
                              'connect', '--codex', *permission], capture_output=True, check=True,
                             timeout=20, creationflags=FLAGS)
        old = json.loads(run.stdout)
        config = project / '.codex' / 'config.toml'
        config.write_bytes(old['codexToml'].encode('utf8'))  # Older releases wrote the snippet without a marker.
        original = config.read_bytes()
        original_rules = rules.read_bytes()
        preview = invoke(project, 'connect', '--codex', '--dry-run')
        assert preview['codexConfig'] == 'updated' and '.codex/config.toml' in preview['updated']
        assert config.read_bytes() == original and rules.read_bytes() == original_rules
        rebound = invoke(project, 'connect', '--codex')
        assert rebound['codexConfig'] == 'updated' and rules.read_text(encoding='utf8').startswith(project_rules)
        server_args = json.loads(config.read_text(encoding='utf8').split('args = ', 1)[1])
        assert server_args == [str(CLI), '--project', str(project), 'mcp', *permission]
        assert json.loads(subprocess.run([sys.executable, *server_args], input=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n',
                                         capture_output=True, check=True, timeout=20, creationflags=FLAGS).stdout
                          )['result']['tools'][-1]['name'] == ('verify_step' if permission else 'read_checkpoint')
        assert invoke(project, 'connect', '--codex')['updated'] == []

        # A new-format config is recognized even if the project no longer has its generated rules.
        rules.write_text(project_rules, encoding='utf8')
        assert invoke(project, 'connect', '--codex')['codexConfig'] == 'managed'

        customized = config.read_bytes() + b'\n[features]\ncustom = true\n'
        config.write_bytes(customized)
        assert invoke(project, 'connect', '--codex', '--allow-verify')['codexConfig'] == 'preserved'
        assert config.read_bytes() == customized
    print('PASS Codex relocation: old config rebound, preview read-only, permission and custom TOML preserved')


def legacy(root):
    root.mkdir()
    handoff = root / 'HANDOFF.md'
    other = root / 'CODEX_HANDOFF.md'
    body = '# 原有交接\n\n保留这个入口。\n'.encode('utf8')
    handoff.write_bytes(body)
    other.write_text('另一个工作流', encoding='utf8')
    assert invoke(root, 'resume', '--json')['status'] == 'ambiguous'
    assert invoke(root, 'connect', code=2)['error']
    assert not (root / '.agent-handoff').exists()
    assert invoke(root, 'connect', '--legacy', 'HANDOFF.md')['entry'] == 'HANDOFF.md'
    noted = invoke(root, 'resume', '--json')
    assert noted['status'] == 'legacy' and noted['needsReview'] and noted['revision'].startswith('legacy-')
    draft = root / '.agent-handoff' / 'draft.md'
    assert Path(invoke(root, 'template', '--out', draft)['path']) == draft
    document(draft)
    invoke(root, 'save', '--file', draft, '--expect', noted['revision'])
    assert handoff.read_bytes() == body and other.read_text(encoding='utf8') == '另一个工作流'
    files = invoke(root, 'history')['files']
    assert len(files) == 1 and (root / files[0]).read_bytes() == body
    assert invoke(root, 'resume', '--json')['status'] == 'current'
    print('PASS legacy adoption: explicit selection, byte-preserving old files and a single current checkpoint')


def current(root):
    root.mkdir()
    key = root / '校验资料.txt'
    key.write_text('版本一', encoding='utf8')
    first_docs = root / '草稿.md'
    second_docs = root / '另一个草稿.md'
    document(first_docs)
    document(second_docs, '检查另一份发布资料：QH-482')
    has_git = shutil.which('git') is not None
    if has_git:
        subprocess.run(['git', '-C', str(root), 'init', '--initial-branch=main', '--quiet'], check=True, capture_output=True)
    invoke(root, 'connect', '--codex')
    saved = invoke(root, 'save', '--file', first_docs, '--expect', 'none', '--writer', 'Agent A', '--ref', key.name)
    assert saved['revision'] and saved['refCount'] == 1
    active = invoke(root, 'resume', '--json')
    assert 'QH-481' in active['body'] and not active['needsReview'] and active['checks'][0]['status'] == 'same'
    assert invoke(root, 'save', '--file', second_docs, '--expect', 'none', code=3)['conflict']
    assert invoke(root, 'resume', '--json')['revision'] == saved['revision']
    key.write_text('版本二', encoding='utf8')
    assert any(x['path'] == key.name and x['status'] == 'changed' for x in invoke(root, 'resume', '--json')['checks'] if 'path' in x)
    key.unlink()
    drift = invoke(root, 'resume', '--json')
    assert drift['needsReview'] and any(x['status'] == 'missing' for x in drift['checks'])
    command = [sys.executable, str(CLI), '--project', str(root), 'save', '--expect', saved['revision'], '--file']
    a = subprocess.Popen(command + [str(first_docs)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=FLAGS)
    b = subprocess.Popen(command + [str(second_docs)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=FLAGS)
    for process in (a, b):
        process.communicate(timeout=20)
    assert sorted([a.returncode, b.returncode]) == [0, 3]
    assert len(invoke(root, 'history')['files']) == 1
    print('PASS checkpoint: file changed and missing, revision conflict, concurrent writer and archived previous snapshot')

    calls = [
        {'id': 0, 'method': 'initialize', 'params': {'protocolVersion': '2025-11-25'}},
        {'id': 1, 'method': 'tools/list'},
        {'id': 2, 'method': 'tools/call', 'params': {'name': 'read_checkpoint'}},
        {'id': 3, 'method': 'tools/call', 'params': {'name': 'write_checkpoint'}},
    ]
    requests = b'\xef\xbb\xbf' + b''.join(json.dumps({'jsonrpc': '2.0', **call}).encode() + b'\n' for call in calls)
    run = subprocess.run([sys.executable, str(CLI), '--project', str(root), 'mcp'], input=requests,
                         capture_output=True, check=True, timeout=20, creationflags=FLAGS)
    first, second, third, fourth = map(json.loads, run.stdout.splitlines())
    assert first['result']['protocolVersion'] == '2025-11-25'
    assert [tool['name'] for tool in second['result']['tools']] == ['read_checkpoint']
    assert third['result']['structuredContent']['revision'] == invoke(root, 'resume', '--json')['revision']
    assert fourth['error']['code'] == -32601 and not run.stderr
    print('PASS MCP: UTF-8 BOM, only read tool, same project data and refused unsupported write')


def interrupted_work(root):
    root.mkdir()
    gate = root / 'check.py'
    gate.write_text('''from pathlib import Path
import sys
target = Path(__file__).with_suffix('.txt')
assert target.read_text(encoding='utf8') == 'correct'
''', encoding='utf8')
    shutil.copyfile(gate, root / 'check-next.py')
    for name in ('check.txt', 'check-next.txt'):
        (root / name).write_text('started', encoding='utf8')
    plan = root / 'plan.json'
    plan.write_text(json.dumps({'goal': 'Finish two steps', 'steps': [
        {'id': name, 'title': name, 'check': name + '.py', 'files': [name + '.txt']}
        for name in ('check', 'check-next')]}), encoding='utf8')
    invoke(root, 'connect')
    registered = invoke(root, 'track', '--file', plan, '--expect', 'none')['revision']
    assert invoke(root, 'track', '--file', plan, '--expect', registered)['status'] == 'unchanged'
    assert invoke(root, 'verify', 'check-next', '--check', 'check-next.py', '--expect', registered, code=2)['error']
    (root / 'check.txt').write_text('correct', encoding='utf8')
    finished = invoke(root, 'verify', 'check', '--check', 'check.py', '--expect', registered)
    assert finished['status'] == 'passed'
    assert invoke(root, 'verify', 'check-next', '--check', 'check-next.py', '--expect', registered, code=3)['conflict']
    # Simulate an editor being terminated after writing. No Markdown handoff or save follows.
    edit = subprocess.run([sys.executable, '-c', 'from pathlib import Path; import os; '
                           'Path("check-next.txt").write_text("nearly done"); os._exit(17)'], cwd=root, creationflags=FLAGS)
    assert edit.returncode == 17
    state = invoke(root, 'resume', '--json')
    recovery = state['recovery']
    assert state['status'] == 'empty' and recovery['steps'][0]['status'] == 'accepted'
    assert recovery['next']['status'] == 'changed' and recovery['next']['changed'] == ['check-next.txt']
    failed = invoke(root, 'verify', 'check-next', '--check', 'check-next.py', '--expect', recovery['revision'], code=4)
    assert failed['status'] == 'failed' and failed['exitCode'] != 0
    assert invoke(root, 'resume', '--json')['recovery']['next']['status'] == 'failed'
    (root / 'check-next.txt').write_text('correct', encoding='utf8')
    packet = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'verify_step', 'arguments': {
        'id': 'check-next', 'check': 'check-next.py', 'revision': failed['revision']}}}
    request = (json.dumps(packet) + '\n').encode('ascii')
    command = [sys.executable, str(CLI), '--project', str(root), 'mcp']
    denied = subprocess.run(command, input=request, capture_output=True, check=True, timeout=20, creationflags=FLAGS)
    assert json.loads(denied.stdout)['error']['code'] == -32601
    verified = subprocess.run(command + ['--allow-verify'], input=request, capture_output=True, check=True,
                              timeout=20, creationflags=FLAGS)
    assert json.loads(verified.stdout)['result']['structuredContent']['status'] == 'passed'
    assert invoke(root, 'resume', '--json')['recovery']['next'] is None
    (root / 'check.txt').write_text('drift', encoding='utf8')
    resumed = invoke(root, 'resume', '--json')['recovery']
    assert resumed['next']['id'] == 'check' and resumed['next']['status'] == 'changed'
    gate.write_text('raise SystemExit(0)\n', encoding='utf8')
    resumed = invoke(root, 'resume', '--json')['recovery']
    assert resumed['next']['status'] == 'checker-changed'
    assert invoke(root, 'verify', 'check', '--check', 'check.py', '--expect', resumed['revision'], code=2)['error']
    print('PASS interrupted edit: resume without a Markdown handoff, skip verified step, reject false pass and stale revision')


def interrupted_check(root):
    root.mkdir()
    (root / 'input.txt').write_text('content', encoding='utf8')
    (root / 'check.py').write_text('import os, signal\nos.kill(os.getppid(), signal.SIGTERM)\n', encoding='utf8')
    source = root / 'plan.json'
    source.write_text(json.dumps({'goal': 'Crash during the check', 'steps': [
        {'id': 'check', 'title': 'Check', 'check': 'check.py', 'files': ['input.txt']}]}), encoding='utf8')
    revision = invoke(root, 'track', '--file', source, '--expect', 'none')['revision']
    command = [sys.executable, str(CLI), '--project', str(root), 'verify', 'check', '--check', 'check.py', '--expect', revision]
    stopped = subprocess.run(command, capture_output=True, timeout=20, creationflags=FLAGS)
    assert stopped.returncode != 0 and not stopped.stdout
    pending = invoke(root, 'resume', '--json')['recovery']['next']
    assert pending['status'] == 'no-result' and 'finishedAt' not in pending['receipt']
    print('PASS interrupted verification: abrupt process exit leaves a started receipt and no assumed success')


def existing_runners(root):
    root.mkdir()
    target = root / 'result.txt'
    target.write_text('pending', encoding='utf8')
    testers = {'unittest': ('test_unit.py', '''from pathlib import Path
import unittest

class Verification(unittest.TestCase):
    @unittest.skipIf(Path('result.txt').read_text() == 'pending', 'not ready')
    def test_fixture(self):
        self.assertEqual(Path('result.txt').read_text(), 'complete')
''')}
    if shutil.which('node'):
        testers['node-test'] = ('test_node.mjs', '''import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const input = readFileSync('result.txt', 'utf8');
if (input === 'interrupt') process.exit(0);
test('works', { skip: input === 'pending' }, () => assert.equal(input, 'complete'));
''')
    python = shutil.which('python') or shutil.which('python3')
    if python and subprocess.run([python, '-E', '-m', 'pytest', '--version'],
                                 capture_output=True, timeout=15).returncode == 0:
        testers['pytest'] = ('test_pytest.py', '''from pathlib import Path
import pytest

@pytest.mark.skipif(Path('result.txt').read_text() == 'pending', reason='not ready')
def test_fixture():
    assert Path('result.txt').read_text() == 'complete'
''')
    for runner, (name, content) in testers.items():
        project = root / runner
        project.mkdir()
        product = project / target.name
        shutil.copyfile(target, product)
        (project / name).write_text(content, encoding='utf8')
        plan = project / 'plan.json'
        plan.write_text(json.dumps({'goal': 'Use existing test', 'steps': [
            {'id': 'verify', 'title': 'Run original tests', 'check': name, 'runner': runner, 'files': [target.name]}]}), encoding='utf8')
        revision = invoke(project, 'track', '--file', plan, '--expect', 'none')['revision']
        if runner == 'node-test':
            assert 'node' in invoke(project, 'connect')['runtimes']
        assert invoke(project, 'verify', 'verify', '--check', name, '--expect', revision, code=2)['error']
        command = ('verify', 'verify', '--check', name, '--runner', runner, '--expect')
        skipped = invoke(project, *command, revision, code=4)
        assert skipped['next']['verifyArgs'] == {'id': 'verify', 'check': name, 'revision': skipped['revision'], 'runner': runner}
        previous = skipped['revision']
        if runner == 'node-test':
            product.write_text('interrupt', encoding='utf8')
            interrupted = invoke(project, *command, previous, code=4)
            assert interrupted['status'] == 'incomplete' and interrupted['exitCode'] == 0
            previous = interrupted['revision']
        product.write_text('complete', encoding='utf8')
        if runner == 'node-test':
            clean = subprocess.run([sys.executable, str(CLI), '--project', str(project), *command, previous],
                                   env=dict(os.environ, PATH=''), capture_output=True, timeout=20, creationflags=FLAGS)
            assert clean.returncode == 0, clean.stderr.decode(errors='replace')
            finished = json.loads(clean.stdout)
        else:
            finished = invoke(project, *command, previous)
        assert finished['next'] is None and finished['status'] == 'passed'
        print(f'PASS existing runner {runner}: all-skipped rejected; passing test writes a receipt and returns the next action')
        if runner == 'node-test':
            product.write_text('pending', encoding='utf8')
            pending = invoke(project, *command, finished['revision'], '--prepare')
            assert invoke(project, 'finish', 'verify', '--expect', pending['revision'], code=2)['error']
            subprocess.run(pending['argv'], cwd=project, capture_output=True, timeout=15, check=False)
            recover = invoke(project, 'resume', '--json')['recovery']['next']
            assert recover['finishArgs']['revision'] == pending['revision']
            failed = invoke(project, 'finish', 'verify', '--expect', pending['revision'], code=4)
            assert failed['status'] == 'failed'
            product.write_text('complete', encoding='utf8')
            pending = invoke(project, *command, failed['revision'], '--prepare')
            subprocess.run(pending['argv'], cwd=project, capture_output=True, timeout=15, check=True)
            completed = invoke(project, 'finish', 'verify', '--expect', pending['revision'])
            assert completed['status'] == 'passed' and completed['next'] is None
            print('PASS native Node verification: resume between processes and finalize a real completion marker')


def discover_and_watch(root):
    root.mkdir()
    tests = root / 'tests'
    tests.mkdir()
    source = root / 'src'
    source.mkdir()
    dependency = source / 'rules.txt'
    dependency.write_text('correct', encoding='utf8')
    (tests / 'test_rules.py').write_text('''from pathlib import Path
import unittest

class Rules(unittest.TestCase):
    def test_rules(self):
        self.assertEqual(Path('src/rules.txt').read_text(encoding='utf8'), 'correct')
''', encoding='utf8')
    listing = invoke(root, 'scan', '--in', 'tests')
    assert listing['candidates'] == [{'check': 'tests/test_rules.py', 'runner': 'unittest'}]
    assert not (root / '.agent-handoff').exists()
    query = ('track', '--goal', 'Verify existing rules', '--check', 'tests/test_rules.py', '--watch-dir', 'src', '--expect')
    assert invoke(root, *query[:-1], '--watch-dir', '.git', '--expect', 'none', code=2)['error']
    tracked = invoke(root, *query, 'none')
    command = ('verify', 'check', '--check', 'tests/test_rules.py', '--runner', 'unittest', '--expect')
    initial = invoke(root, *command, tracked['revision'])
    assert initial['status'] == 'passed'
    (source / '__pycache__').mkdir()
    (source / '__pycache__' / 'ignored.txt').write_text('generated', encoding='utf8')
    assert invoke(root, 'resume', '--json')['recovery']['next'] is None
    added = source / 'new_dependency.txt'
    added.write_text('new file with identical contents', encoding='utf8')
    changed = invoke(root, 'resume', '--json')['recovery']['next']
    assert changed['status'] == 'changed' and changed['changedDirs'] == ['src']
    assert changed['scopeChanges'] == [{'directory': 'src', 'detailsAvailable': True,
                                        'counts': {'added': 1, 'modified': 0, 'removed': 0},
                                        'paths': [{'path': 'src/new_dependency.txt', 'change': 'added'}]}]
    added.unlink()
    assert invoke(root, 'resume', '--json')['recovery']['next'] is None
    dependency.write_text('incorrect', encoding='utf8')
    changed = invoke(root, 'resume', '--json')['recovery']['next']
    assert changed['scopeChanges'][0]['paths'] == [{'path': 'src/rules.txt', 'change': 'modified'}]
    stored = json.loads((root / '.agent-handoff/recovery.json').read_text(encoding='utf8'))
    fingerprint_value = stored['steps']['check']['receipt']['files']['dir:src']
    manifest = root / '.agent-handoff' / 'scopes' / f'{fingerprint_value}.jsonl'
    body = manifest.read_bytes()
    manifest.unlink()
    incomplete = invoke(root, 'resume', '--json')['recovery']['next']
    assert incomplete['status'] == 'changed' and not incomplete['scopeChanges'][0]['detailsAvailable']
    assert not manifest.exists()
    manifest.write_bytes(body)
    planned = invoke(root, *command, initial['revision'], '--prepare')
    failed = subprocess.run(planned['argv'], cwd=root, capture_output=True, timeout=15)
    assert failed.returncode == 1
    assert invoke(root, 'resume', '--json')['recovery']['next']['status'] == 'awaiting-receipt'
    updated = invoke(root, 'finish', 'check', '--expect', planned['revision'], code=4)
    assert updated['status'] == 'failed'
    dependency.write_text('correct', encoding='utf8')
    current = invoke(root, *command, updated['revision'])
    assert current['status'] == 'passed'
    dependency.unlink()
    removed = invoke(root, 'resume', '--json')['recovery']['next']
    assert removed['scopeChanges'][0]['paths'] == [{'path': 'src/rules.txt', 'change': 'removed'}]
    print('PASS discover and watch: read-only test discovery, one-command plan, ignored cache, additions, edits, and deletions')


def foreground_powershell(root):
    if os.name != 'nt' or not shutil.which('powershell'):
        return
    root.mkdir()
    for executable in filter(None, (shutil.which('powershell'), shutil.which('pwsh'))):
        project = root / (Path(executable).stem + "-中’文-'路径")
        project.mkdir()
        tests = project / 'tests'
        tests.mkdir()
        (project / 'case.txt').write_text('wrong', encoding='utf8')
        (tests / 'test_case.py').write_text('''from pathlib import Path
import unittest

class Case(unittest.TestCase):
    def test_input(self):
        self.assertEqual(Path('case.txt').read_text(), 'correct')
''', encoding='utf8')
        invoke(project, 'track', '--goal', 'Test the foreground runner', '--check', 'tests/test_case.py',
               '--ref', 'case.txt', '--expect', 'none')
        for expected in (4, 0):
            report = invoke(project, 'resume', '--json')['recovery']['next']
            foreground = report['nativePowerShell']
            executed = subprocess.run([executable, '-NoProfile', '-ExecutionPolicy', 'Restricted', '-Command',
                                       foreground + '; exit $LASTEXITCODE'],
                                      cwd=project, capture_output=True, timeout=35, creationflags=FLAGS)
            assert executed.returncode == expected, (executed.stdout, executed.stderr)
            result = json.loads(executed.stdout.splitlines()[-1])
            assert result['status'] == ('passed' if expected == 0 else 'failed')
            if expected:
                (project / 'case.txt').write_text('correct', encoding='utf8')
        print(f'PASS {Path(executable).stem} foreground verification: failure recorded, then passing result')


def retry_after_disconnect(root):
    root.mkdir()
    (root / 'input.txt').write_text('input', encoding='utf8')
    (root / 'test_run.py').write_text('''import os
import time
import unittest
from pathlib import Path

class Check(unittest.TestCase):
    def test_wait(self):
        Path('runner-entered').touch()
        if Path('abort-runner').exists():
            os._exit(7)
        for _ in range(250):
            if Path('let-runner-exit').exists():
                return
            time.sleep(0.05)
        self.fail('test harness did not release the check')
''', encoding='utf8')
    registration = ('track', '--goal', 'Verify tracked process', '--check', 'test_run.py', '--ref', 'input.txt', '--expect')
    initial = invoke(root, *registration, 'none')
    prepare = ('verify', 'check', '--check', 'test_run.py', '--runner', 'unittest', '--prepare', '--expect')
    first = invoke(root, *prepare, initial['revision'])
    next_step = invoke(root, 'resume', '--json')['recovery']['next']
    assert next_step['execution']['state'] == 'prepared' and next_step['abandonArgs']['revision'] == first['revision']
    wait_for = ('settle', 'check', '--expect')
    queued = invoke(root, *wait_for, first['revision'], '--wait-seconds', 0, code=5)
    assert queued['status'] == 'pending' and queued['execution'] == {'state': 'prepared', 'resultReady': False}
    invoke(root, *registration, first['revision'], code=3)
    cancelled = invoke(root, 'abandon', 'check', '--expect', first['revision'])
    delayed = subprocess.run(first['argv'], cwd=root, capture_output=True, timeout=12, creationflags=FLAGS)
    assert delayed.returncode != 0 and not (root / 'runner-entered').exists()

    second = invoke(root, *prepare, cancelled['revision'])
    worker = subprocess.Popen(second['argv'], cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=FLAGS)
    launched_at = None
    waiter = None
    try:
        deadline = time.monotonic() + 10
        while not (root / 'runner-entered').exists() and worker.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert (root / 'runner-entered').exists(), 'worker did not enter the registered check'
        next_step = invoke(root, 'resume', '--json')['recovery']['next']
        assert next_step['execution']['state'] == 'process-present' and next_step['execution']['pid'] == worker.pid
        launched_at = next_step['execution']['launchedAt']
        assert next_step['settleArgs']['revision'] == second['revision']
        assert 'abandonArgs' not in next_step and 'verifyArgs' not in next_step
        pending = invoke(root, *wait_for, second['revision'], '--wait-seconds', 1, code=5)
        assert pending['status'] == 'pending' and pending['execution'] == next_step['execution']
        invoke(root, 'abandon', 'check', '--expect', second['revision'], code=3)
        invoke(root, *prepare, second['revision'], code=3)
        waiter = subprocess.Popen([sys.executable, str(CLI), '--project', str(root), *wait_for,
                                   second['revision'], '--wait-seconds', '10'], stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, creationflags=FLAGS)
        try:
            waiter.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass
        else:
            raise AssertionError(waiter.communicate())
    finally:
        (root / 'let-runner-exit').touch()
        worker.communicate(timeout=16)
    assert worker.returncode == 0
    stdout, stderr = waiter.communicate(timeout=12)
    assert waiter.returncode == 0, (stdout, stderr)
    passed = json.loads(stdout)
    assert passed['status'] == 'passed' and passed['next'] is None and passed['launchedAt'] == launched_at
    invoke(root, *wait_for, second['revision'], '--wait-seconds', 0, code=3)

    (root / 'input.txt').write_text('updated', encoding='utf8')
    (root / 'abort-runner').touch()
    third = invoke(root, *prepare, passed['revision'])
    failed = subprocess.run(third['argv'], cwd=root, capture_output=True, timeout=12, creationflags=FLAGS)
    assert failed.returncode == 7
    next_step = invoke(root, 'resume', '--json')['recovery']['next']
    assert next_step['execution']['state'] == 'stopped' and not next_step['execution']['resultReady']
    assert 'settleArgs' not in next_step
    stopped = invoke(root, *wait_for, third['revision'], '--wait-seconds', 0, code=6)
    assert stopped['status'] == 'stopped-without-result' and stopped['revision'] == third['revision']
    assert invoke(root, 'abandon', 'check', '--expect', third['revision'])['status'] == 'abandoned'
    print('PASS timeout recovery: queued, bounded wait, original receipt, stale revision, and withdrawn launch')


def overlapping_recovery(root):
    root.mkdir()
    first_input = root / 'first.txt'
    first_input.write_text('ready', encoding='utf8')
    (root / 'first.py').write_text('from pathlib import Path\nassert Path("first.txt").read_text() in ("ready", "changed")\n', encoding='utf8')
    (root / 'second.txt').write_text('ready', encoding='utf8')
    second_check = root / 'test_second.py'
    second_check.write_text('''import unittest
from pathlib import Path

class Check(unittest.TestCase):
    def test_second(self):
        self.assertEqual(Path('second.txt').read_text(), 'ready')
''', encoding='utf8')
    plan_file = root / 'plan.json'
    plan = {'goal': 'Check both inputs', 'steps': [
        {'id': 'first', 'title': 'First input', 'check': 'first.py', 'files': ['first.txt']},
        {'id': 'second', 'title': 'Second input', 'check': 'test_second.py', 'files': ['second.txt'], 'runner': 'unittest'}]}
    plan_file.write_text(json.dumps(plan), encoding='utf8')
    track = ('track', '--file', plan_file, '--expect')
    verify_first = ('verify', 'first', '--check', 'first.py', '--expect')
    initial = invoke(root, *track, 'none')
    first_done = invoke(root, *verify_first, initial['revision'])
    prepared = invoke(root, 'verify', 'second', '--check', 'test_second.py', '--runner', 'unittest',
                      '--prepare', '--expect', first_done['revision'])
    first_input.write_text('changed', encoding='utf8')
    waiting = invoke(root, 'resume', '--json')['recovery']
    assert waiting['next']['id'] == 'first' and 'verifyArgs' not in waiting['next']
    active = waiting['activeAttempt']
    assert active['id'] == 'second' and active['execution']['state'] == 'prepared'
    assert active['settleArgs']['revision'] == prepared['revision']
    assert invoke(root, *verify_first, prepared['revision'], code=3)['conflict']

    subprocess.run(prepared['argv'], cwd=root, capture_output=True, timeout=15, check=True, creationflags=FLAGS)
    request = b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"read_checkpoint"}}\n'
    run = subprocess.run([sys.executable, str(CLI), '--project', str(root), 'mcp'], input=request,
                         capture_output=True, timeout=15, check=True, creationflags=FLAGS)
    read = json.loads(run.stdout)['result']
    status = read['structuredContent']['recovery']
    assert status['activeAttempt']['finishArgs'] == {'id': 'second', 'revision': prepared['revision']}
    assert 'finish second --expect' in read['content'][0]['text']
    second_done = invoke(root, 'settle', 'second', '--expect', prepared['revision'], '--wait-seconds', 0)
    assert second_done['status'] == 'passed' and second_done['next']['verifyArgs']['id'] == 'first'

    first_again = invoke(root, *verify_first, second_done['revision'])
    first_input.write_text('ready', encoding='utf8')
    second_check.write_text(second_check.read_text(encoding='utf8') + '\n# Reviewed check\n', encoding='utf8')
    updated = invoke(root, *track, first_again['revision'])
    changed = invoke(root, 'resume', '--json')['recovery']
    assert changed['steps'][0]['status'] != 'accepted' and changed['steps'][1]['status'] == 'ready'
    assert all('receipt' not in step for step in changed['steps'])

    first_refreshed = invoke(root, *verify_first, updated['revision'])
    second_check.write_text(second_check.read_text(encoding='utf8') + '\n# Accept revised check\n', encoding='utf8')
    updated = invoke(root, *track, first_refreshed['revision'])
    changed = invoke(root, 'resume', '--json')['recovery']
    assert changed['next']['id'] == 'second' and changed['steps'][0]['status'] == 'accepted'
    assert changed['steps'][0]['receipt']['attemptId'] == first_refreshed['attemptId']
    (root / 'extra.txt').write_text('new input', encoding='utf8')
    plan['steps'][0]['files'].append('extra.txt')
    plan_file.write_text(json.dumps(plan), encoding='utf8')
    invoke(root, *track, updated['revision'])
    changed = invoke(root, 'resume', '--json')['recovery']
    assert changed['next']['id'] == 'first' and 'receipt' not in changed['steps'][0]
    print('PASS overlapping recovery: active attempt surfaced, independent receipt preserved, changed evidence reopened')


def native_script(root):
    root.mkdir()
    source = root / 'mode.txt'
    source.write_text('abrupt', encoding='utf8')
    (root / 'check.py').write_text('''import os
import sys
from pathlib import Path

mode = Path('mode.txt').read_text()
if mode == 'abrupt':
    os._exit(0)
if mode == 'exception':
    raise ValueError('failing check')
sys.exit(0 if mode == 'accepted' else 'input rejected')
''', encoding='utf8')
    planned = invoke(root, 'track', '--goal', 'Validate native script completion', '--check', 'check.py',
                     '--ref', 'mode.txt', '--expect', 'none')
    verify = ('verify', 'check', '--check', 'check.py', '--expect')
    incomplete = invoke(root, *verify, planned['revision'], code=4)
    assert incomplete['status'] == 'incomplete' and incomplete['exitCode'] == 0
    revision = incomplete['revision']
    for mode, expected in [('abrupt', 6), ('exception', 4), ('rejected', 4), ('accepted', 0)]:
        source.write_text(mode, encoding='utf8')
        if os.name == 'nt':
            assert invoke(root, 'resume', '--json')['recovery']['next']['nativePowerShell']
        prepared = invoke(root, *verify, revision, '--prepare')
        checked = subprocess.run(prepared['argv'], cwd=root, capture_output=True, timeout=15, creationflags=FLAGS)
        assert checked.returncode == (1 if expected == 4 else 0)
        receipt = invoke(root, 'settle', 'check', '--expect', prepared['revision'], '--wait-seconds', 0, code=expected)
        if mode == 'abrupt':
            assert receipt['status'] == 'stopped-without-result'
            receipt = invoke(root, 'abandon', 'check', '--expect', prepared['revision'])
        else:
            assert receipt['status'] == ('failed' if expected else 'passed')
        revision = receipt['revision']
    assert receipt['next'] is None
    print('PASS native script: failure receipt, normal exit, and no false pass after abrupt zero exit')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='handoff-smoke-', dir=APP) as folder:
        base = Path(folder)
        installation(base / '有说明的项目')
        relocate_codex(base / '升级 Codex')
        legacy(base / '旧交接项目')
        current(base / '并行项目')
        interrupted_work(base / '中断后继续')
        interrupted_check(base / '验收中断')
        existing_runners(base / '已有测试')
        discover_and_watch(base / '观察目录')
        foreground_powershell(base / '终端验收')
        retry_after_disconnect(base / '超时接手')
        overlapping_recovery(base / '多步交叉恢复')
        native_script(base / '原生脚本')
