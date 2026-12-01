import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from attempts import attempt_path, observe, revoke
from project_inputs import IGNORED, directory_snapshot, save_scope_manifests, scope_changes
from state import (STATE, Conflict, HandoffError, atomic_write, digest, fingerprint, json_text,
                   project_lock, read_utf8, safe_path)


RECORD = STATE + '/recovery.json'
RUNTIME_SETTINGS = STATE + '/runtimes.json'
MAX_RECORD = 128_000
MAX_FILE_BYTES = 64 * 1024 * 1024
VERIFY_TIMEOUT = 60
MAX_DIAGNOSTICS = 12_000
DEFAULT_SETTLE_WAIT = 15
MAX_SETTLE_WAIT = 60
RUNNERS = {'script': ('.py',), 'unittest': ('.py',), 'pytest': ('.py',), 'node-test': ('.js', '.cjs', '.mjs')}


def stamp():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def evidence(root, paths, scopes=None):
    values = {}
    for name in paths:
        try:
            if name.startswith('dir:'):
                value, snapshot = directory_snapshot(root, name[4:])
                values[name] = value
                if scopes is not None and snapshot is not None:
                    scopes[name] = (value, snapshot)
                continue
            path = safe_path(root, name)
            info = path.stat()
            values[name] = fingerprint(path) if path.is_file() and info.st_size <= MAX_FILE_BYTES else 'unavailable'
        except FileNotFoundError:
            values[name] = 'missing'
        except (OSError, HandoffError):
            values[name] = 'unavailable'
    return values


def evidence_paths(step):
    return [step['check'], *step['files'], *('dir:' + folder for folder in step.get('watchDirs', []))]


def installed_runtime(*names):
    for folder in os.get_exec_path():
        if not Path(folder).is_absolute():
            continue
        for name in names:
            path = Path(folder) / (name + '.exe' if os.name == 'nt' else name)
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
    return None


def runtime_paths(root):
    path = safe_path(root, RUNTIME_SETTINGS)
    if not path.exists():
        return {}
    _, body = read_utf8(path, 8_000)
    try:
        values = json.loads(body)
        if not isinstance(values, dict) or not set(values).issubset({'node', 'python'}):
            raise ValueError
        for key, location in values.items():
            executable = Path(location)
            names = ('python', 'python3') if key == 'python' else ('node',)
            names = tuple(name + '.exe' for name in names) if os.name == 'nt' else names
            if not executable.is_absolute() or executable.name.casefold() not in names:
                raise ValueError
        return values
    except (TypeError, ValueError):
        raise HandoffError('无法读取已登记的运行时。请核对项目内的 runtimes.json。') from None


def available_bindings(root):
    paths = runtime_paths(root)
    for kind, executable in (('node', installed_runtime('node')), ('python', installed_runtime('python', 'python3'))):
        if executable:
            paths[kind] = executable
    return paths


def check_command(root, runner, file, completion, claim_file):
    if runner == 'node-test':
        configured = runtime_paths(root).get('node')
        node = configured if configured and Path(configured).is_file() else installed_runtime('node')
        if node:
            return [node, str(Path(__file__).with_name('node_check.mjs').resolve()), str(file), str(completion), str(claim_file)]
        raise HandoffError('找不到 Node.js。请在能运行 node 的终端重新执行 connect。')
    python = sys.executable
    if runner == 'pytest':
        environment = root / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        configured = runtime_paths(root).get('python')
        if environment.is_file():
            python = str(environment)
        else:
            python = configured if configured and Path(configured).is_file() else installed_runtime('python', 'python3')
    if not python:
        raise HandoffError('找不到项目 Python，请启用含 pytest 的 Python 环境。')
    wrapper = Path(__file__).with_name('python_check.py').resolve()
    return [python, '-E', '-B', '-X', 'utf8', str(wrapper), runner, str(file), str(completion), str(claim_file)]


def normalize(root, plan):
    def field(text, limit):
        if not isinstance(text, str) or not text.strip() or len(text) > limit or any(ord(char) < 32 for char in text):
            raise ValueError
        return text.strip()

    def relative(text):
        path = safe_path(root, field(text, 180))
        relative_path = path.relative_to(root)
        if relative_path.parts[0].casefold() in (STATE, '.git'):
            raise ValueError
        return relative_path.as_posix()

    try:
        goal = field(plan['goal'], 500)
        raw_steps = plan['steps']
        if not isinstance(raw_steps, list) or not 1 <= len(raw_steps) <= 8:
            raise ValueError
        steps = []
        seen = set()
        for row in raw_steps:
            step_id = field(row['id'], 32)
            if not re.fullmatch(r'[a-z][a-z0-9-]*', step_id) or step_id in seen:
                raise ValueError
            seen.add(step_id)
            check = relative(row['check'])
            files = row.get('files', [])
            watch = row.get('watchDirs', [])
            runner = row.get('runner', 'script')
            if (runner not in RUNNERS or not check.lower().endswith(RUNNERS[runner])
                    or not isinstance(files, list) or len(files) > 8 or not isinstance(watch, list)
                    or len(watch) > 4 or not (files or watch)):
                raise ValueError
            files = list(dict.fromkeys(relative(name) for name in files))
            watch = list(dict.fromkeys(relative(name) for name in watch))
            if check in files:
                raise ValueError
            if any(any(part.casefold() in IGNORED for part in Path(folder).parts) for folder in watch):
                raise ValueError
            step = {'id': step_id, 'title': field(row['title'], 300), 'check': check, 'files': files}
            if watch:
                step['watchDirs'] = watch
            if runner != 'script':
                step['runner'] = runner
            steps.append(step)
        return {'goal': goal, 'steps': steps}
    except (KeyError, TypeError, ValueError):
        raise HandoffError('计划每步需要唯一的 id、title、check，以及关键文件 files 或观察目录 watchDirs。runner 需与测试文件匹配。') from None


def read_record(root):
    path = safe_path(root, RECORD)
    if not path.exists():
        return 'none', None
    raw, text = read_utf8(path, MAX_RECORD)
    try:
        record = json.loads(text)
        plan = record['plan']
        if (record['schema'] not in (1, 2, 3) or not isinstance(plan['goal'], str) or not isinstance(plan['steps'], list)
                or not 1 <= len(plan['steps']) <= 8 or not isinstance(record['steps'], dict)):
            raise ValueError
        # Managed records retain canonical names even if a named file has become unavailable.
        for step in plan['steps']:
            watch = step.get('watchDirs', [])
            if (not all(isinstance(step[key], str) for key in ('id', 'title', 'check'))
                    or step.get('runner', 'script') not in RUNNERS or not isinstance(step['files'], list)
                    or not isinstance(watch, list) or not all(isinstance(name, str) for name in (*step['files'], *watch))):
                raise ValueError
            stored = record['steps'][step['id']]
            receipt = stored['receipt']
            if (not isinstance(stored['baseline'], dict) or step['check'] not in stored['baseline']
                    or receipt is not None and (not isinstance(receipt['files'], dict) or not isinstance(receipt['status'], str))):
                raise ValueError
        return digest(raw), record
    except (KeyError, TypeError, ValueError):
        raise HandoffError('恢复记录无法读取。请保留原文件并核对项目计划。') from None


def write_record(root, record):
    raw = (json_text(record) + '\n').encode('ascii')
    if len(raw) > MAX_RECORD:
        raise HandoffError('恢复记录超出上限。请缩小本批工作范围。')
    atomic_write(safe_path(root, RECORD), raw)
    return digest(raw)


def native_marker(root, receipt):
    attempt = receipt.get('nativeAttempt', '') if receipt else ''
    if isinstance(attempt, str) and re.fullmatch(r'[a-f0-9]{32}', attempt):
        prefix = 'node' if receipt.get('nativeRunner', 'node-test') == 'node-test' else 'test'
        return safe_path(root, f'{STATE}/{prefix}-{attempt}.result')
    return None


def require_idle(record):
    if record:
        for step_id, item in record['steps'].items():
            receipt = item.get('receipt') or {}
            if receipt.get('attemptId') and receipt['status'] == 'started':
                raise Conflict(f'步骤 {step_id} 还有待登记或清理的验收。先用 resume 查询状态。')


def track(root, raw_plan, expected):
    plan = normalize(root, raw_plan)
    with project_lock(root):
        revision, current = read_record(root)
        if revision != expected:
            raise Conflict('恢复计划已变化。请读取当前 recovery.revision 后再决定是否替换。')
        require_idle(current)
        all_paths = dict.fromkeys(path for item in plan['steps'] for path in evidence_paths(item))
        scopes = {}
        observed = evidence(root, all_paths, scopes)
        previous = {}
        if current and current['plan']['goal'] == plan['goal']:
            previous = {item['id']: item for item in current['plan']['steps']}
        steps = {}
        for item in plan['steps']:
            baseline = {path: observed[path] for path in evidence_paths(item)}
            if baseline[item['check']] in ('missing', 'unavailable'):
                raise HandoffError('无法固定验收脚本：' + item['check'])
            blocked = [folder for folder in item.get('watchDirs', []) if baseline['dir:' + folder] in ('missing', 'unavailable')]
            if blocked:
                raise HandoffError('观察目录无法读取或超出上限：' + '、'.join(blocked))
            old = previous.get(item['id'])
            receipt = None
            if (old and old['check'] == item['check'] and old.get('runner', 'script') == item.get('runner', 'script')
                    and set(evidence_paths(old)) == baseline.keys()):
                stored = current['steps'][item['id']]
                candidate = stored['receipt']
                if (candidate and candidate['status'] == 'passed' and candidate['files'] == baseline
                        and stored['baseline'][item['check']] == baseline[item['check']]):
                    receipt = candidate
            steps[item['id']] = {'baseline': baseline, 'receipt': receipt}
        if current and current['plan'] == plan and all(
                steps[item['id']]['baseline'][item['check']] == current['steps'][item['id']]['baseline'][item['check']]
                for item in plan['steps']):
            return {'revision': revision, 'status': 'unchanged', 'path': RECORD}
        if current:
            folder = safe_path(root, STATE + '/history')
            folder.mkdir(exist_ok=True)
            archive = safe_path(root, f'{STATE}/history/recovery-{revision}.json')
            if not archive.exists():
                atomic_write(archive, safe_path(root, RECORD).read_bytes(), create_only=True)
        schema = 2 if any(item.get('watchDirs') for item in plan['steps']) else 1
        if any((data['receipt'] or {}).get('attemptId') for data in steps.values()):
            schema = 3
        record = {'schema': schema, 'startedAt': stamp(), 'plan': plan, 'steps': steps}
        save_scope_manifests(root, scopes)
        return {'revision': write_record(root, record), 'status': 'tracking', 'path': RECORD}


def describe(root, revision, record):
    rows = []
    next_step = None
    active_attempt = None
    plan = record['plan']
    paths = dict.fromkeys(path for item in plan['steps'] for path in evidence_paths(item))
    scopes = {}
    observed = evidence(root, paths, scopes)
    for item in plan['steps']:
        data = record['steps'][item['id']]
        current = {name: observed[name] for name in evidence_paths(item)}
        baseline = data['baseline']
        receipt = data['receipt']
        pending_run = bool(receipt and receipt['status'] == 'started')
        managed = pending_run and bool(receipt.get('attemptId'))
        execution = observe(root, receipt) if pending_run else None
        marker = native_marker(root, receipt) if pending_run else None
        result_ready = bool(marker and marker.is_file())
        if execution:
            execution['resultReady'] = result_ready
        source = receipt['files'] if receipt else baseline
        changed = [name for name in current if current[name] != source.get(name)]
        if current[item['check']] != baseline[item['check']]:
            status, action = 'checker-changed', '核对验收脚本的变化，恢复原验收条件或明确更新计划。'
        elif 'unavailable' in current.values() or any(name.startswith('dir:') and current[name] == 'missing' for name in current):
            status, action = 'unavailable', '先核对无法读取的输入文件。'
        elif pending_run:
            if result_ready and (not managed or execution['state'] == 'stopped'):
                status, action = 'awaiting-receipt', '已有原生验收完成标记。请使用 finish 登记结果。'
            elif managed:
                status = 'no-result'
                action = {'prepared': '验收已准备，尚未观察到运行进程。可先等待，或撤回这次准备再重试。',
                          'process-present': ('登记的验收仍在运行。可使用 settle 等待并登记结果。' if marker else
                                              '登记的验收仍在运行。请先等待或查看原终端。'),
                          'stopped': '验收进程已停止，尚无结果。可撤回旧尝试再重试。',
                          'unknown': '暂时无法判断验收进程状态。请查看原终端或回到启动验收的机器。'}[execution['state']]
            else:
                status, action = 'no-result', '上次验收没有结束回执。先确认当前没有同一验收在运行，再重新核对。'
        elif receipt and receipt['status'] == 'passed' and not changed:
            status, action = 'accepted', ''
        elif changed:
            status, action = 'changed', '输入已经变化。优先核对现有改动并运行本步验收，再决定是否需要编辑。'
        elif receipt and receipt['status'] == 'abandoned':
            status, action = 'abandoned', '上次验收已撤回，可以重新验收。'
        elif receipt:
            status, action = receipt['status'], '上次验收未通过。检查相关文件及失败原因，修复后重新验收。'
        else:
            status, action = 'ready', '从这一步继续，完成后运行本步验收。'
        row = {**item, 'status': status, 'changed': [name.removeprefix('dir:') for name in changed],
               'changedDirs': [name[4:] for name in changed if name.startswith('dir:')],
               'unavailable': [name.removeprefix('dir:') for name, value in current.items()
                               if value == 'unavailable' or name.startswith('dir:') and value == 'missing']}
        if row['changedDirs']:
            row['scopeChanges'] = [scope_changes(root, name[4:], source.get(name), scopes.get(name))
                                   for name in changed if name.startswith('dir:')]
        if receipt:
            row['receipt'] = {key: value for key, value in receipt.items() if key != 'files'}
        if execution:
            row['execution'] = execution
        if managed and marker and (result_ready or execution['state'] != 'stopped'):
            row['settleArgs'] = {'id': item['id'], 'revision': revision}
        if managed and not result_ready and execution['state'] in ('prepared', 'stopped'):
            row['abandonArgs'] = {'id': item['id'], 'revision': revision}
        if result_ready and (not managed or execution['state'] == 'stopped'):
            row['finishArgs'] = {'id': item['id'], 'revision': revision}
        if managed:
            active_attempt = {**row, 'action': '先登记已有验收结果，系统会重新核对输入。' if 'finishArgs' in row else action}
        if not next_step and status != 'accepted':
            next_step = {**row, 'action': action}
        rows.append(row)
    if next_step:
        if active_attempt and active_attempt['id'] != next_step['id']:
            next_step['blockedByAttempt'] = active_attempt['id']
            next_step['action'] = f"先处理步骤 {active_attempt['id']} 的验收，再回到这一步。"
        elif not active_attempt and 'finishArgs' not in next_step and next_step['status'] not in ('checker-changed', 'unavailable'):
            next_step['verifyArgs'] = {'id': next_step['id'], 'check': next_step['check'], 'revision': revision,
                                       'runner': next_step.get('runner', 'script')}
    return {'revision': revision, 'path': RECORD, 'goal': plan['goal'], 'steps': rows, 'next': next_step,
            'activeAttempt': active_attempt}


def recovery_status(root):
    revision, record = read_record(root)
    return describe(root, revision, record) if record else None


def save_receipt(root, record, step_id, receipt, status):
    receipt.update(status=status, finishedAt=stamp())
    saved = write_record(root, record)
    pending = describe(root, saved, record)['next']
    return {'revision': saved, 'step': step_id, 'next': pending,
            **{key: value for key, value in receipt.items() if key != 'files'}}


def finish_native(root, step_id, expected):
    with project_lock(root):
        revision, record = read_record(root)
        if not record or expected != revision:
            raise Conflict('恢复记录已变化。先运行 resume --json 获取当前状态。')
        receipt = record['steps'].get(step_id, {}).get('receipt')
        marker = native_marker(root, receipt)
        if not marker or receipt['status'] != 'started':
            raise HandoffError('当前步骤没有等待登记的原生验收。')
        if not marker.is_file():
            raise HandoffError('验收进程尚未留下完成标记。请先查看该进程是否已经结束。')
        execution = observe(root, receipt) if receipt.get('attemptId') else None
        if execution and execution['state'] != 'stopped':
            raise Conflict('已找到完成标记。仍需确认验收进程退出，再登记。')
        _, status = read_utf8(marker, 24)
        if status not in ('passed', 'failed'):
            raise HandoffError('验收完成标记无效。')
        if evidence(root, receipt['files']) != receipt['files']:
            status = 'changed-during-check'
        if execution and 'launchedAt' in execution:
            receipt['launchedAt'] = execution['launchedAt']
        result = save_receipt(root, record, step_id, receipt, status)
        marker.unlink()
        return result


def settle(root, step_id, expected, wait_seconds):
    deadline = time.monotonic() + wait_seconds
    while True:
        revision, record = read_record(root)
        if not record or revision != expected:
            raise Conflict('恢复记录已变化。先运行 resume --json 获取当前状态。')
        receipt = record['steps'].get(step_id, {}).get('receipt')
        marker = native_marker(root, receipt)
        if not marker or not receipt.get('attemptId') or receipt['status'] != 'started':
            raise HandoffError('当前步骤没有可以等待的原生验收。')
        execution = observe(root, receipt)
        execution['resultReady'] = marker.is_file()
        if execution['state'] == 'stopped':
            if execution['resultReady']:
                return finish_native(root, step_id, expected)
            status = 'stopped-without-result'
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            status = 'pending'
            break
        time.sleep(min(0.25, remaining))
    return {'status': status, 'revision': revision, 'step': step_id, 'execution': execution}


def abandon(root, step_id, expected):
    with project_lock(root):
        revision, record = read_record(root)
        if not record or revision != expected:
            raise Conflict('恢复记录已变化。先运行 resume --json 获取当前状态。')
        receipt = record['steps'].get(step_id, {}).get('receipt')
        token = attempt_path(root, receipt)
        if not token or receipt['status'] != 'started':
            raise HandoffError('当前步骤没有可以撤回的验收尝试。')
        execution = observe(root, receipt)['state']
        marker = native_marker(root, receipt)
        if marker and marker.is_file():
            raise Conflict('已找到完成标记，请用 finish 登记结果。')
        if execution == 'prepared':
            try:
                revoke(token)
            except FileExistsError:
                raise Conflict('验收状态刚刚变化，请重新运行 resume。') from None
        elif execution != 'stopped':
            raise Conflict('还不能确认验收已停止。请查看原终端。')
        return save_receipt(root, record, step_id, receipt, 'abandoned')


def verify(root, step_id, check, expected, runner='script', prepare=False):
    with project_lock(root) as folder:
        revision, record = read_record(root)
        if not record or expected != revision:
            raise Conflict('恢复记录已变化。先运行 resume --json 获取当前状态。')
        require_idle(record)
        item = describe(root, revision, record)['next']
        if not item or item['id'] != step_id:
            raise HandoffError('只能验收当前首个未确认的步骤。')
        check_path = safe_path(root, check)
        if check_path.relative_to(root).as_posix() != item['check']:
            raise HandoffError('当前会话选择的验收脚本和已登记的脚本不一致。')
        if runner != item.get('runner', 'script'):
            raise HandoffError('当前会话选择的验收运行方式和计划不一致。')
        if item['status'] in ('checker-changed', 'unavailable', 'awaiting-receipt'):
            raise HandoffError(item['action'])
        data = record['steps'][step_id]
        files = evidence_paths(item)
        scopes = {}
        before = evidence(root, files, scopes)
        if (before[item['check']] != data['baseline'][item['check']] or 'unavailable' in before.values()
                or any(name.startswith('dir:') and value == 'missing' for name, value in before.items())):
            raise Conflict('准备验收时，脚本或输入文件已变化。请重新核对。')
        attempt = uuid4().hex
        receipt = {'status': 'started', 'startedAt': stamp(), 'files': before, 'attemptId': attempt}
        claim_file = attempt_path(root, receipt)
        record['schema'] = 3
        if prepare:
            receipt['nativeAttempt'] = attempt
            receipt['nativeRunner'] = runner
            command = check_command(root, runner, check_path, native_marker(root, receipt), claim_file)
            data['receipt'] = receipt
            save_scope_manifests(root, scopes)
            revision = write_record(root, record)
            return {'status': 'prepared', 'step': step_id, 'revision': revision, 'cwd': str(root), 'argv': command}
        with tempfile.TemporaryDirectory(prefix='verify-', dir=folder) as scratch:
            completion = Path(scratch) / 'completed'
            command = check_command(root, runner, check_path, completion, claim_file)
            data['receipt'] = receipt
            save_scope_manifests(root, scopes)
            write_record(root, record)
            with tempfile.TemporaryFile(dir=scratch) as diagnostics:
                try:
                    result = subprocess.run(command, cwd=root, stdin=subprocess.DEVNULL, stdout=diagnostics,
                                            stderr=subprocess.STDOUT, timeout=VERIFY_TIMEOUT)
                    status = 'passed' if result.returncode == 0 else 'failed'
                    if status == 'passed' and not completion.is_file():
                        status = 'incomplete'
                    receipt['exitCode'] = result.returncode
                except subprocess.TimeoutExpired:
                    status = 'timeout'
                except OSError:
                    status = 'could-not-start'
                length = diagnostics.seek(0, os.SEEK_END)
                diagnostics.seek(max(0, length - MAX_DIAGNOSTICS))
                output = diagnostics.read().decode('utf8', errors='replace')
        if evidence(root, files) != before:
            status = 'changed-during-check'
        result = save_receipt(root, record, step_id, receipt, status)
        if output:
            sys.stderr.buffer.write(output.encode('utf8'))
        return result
