import argparse
import json
import os
import runpy
import sys
from pathlib import Path

from project_inputs import detect_runner, scan
from recovery import (DEFAULT_SETTLE_WAIT, MAX_SETTLE_WAIT, RECORD, RUNNERS, RUNTIME_SETTINGS, abandon, available_bindings,
                      finish_native, recovery_status, settle, track, verify)
from state import (CURRENT, MAX_DOCUMENT, SETTINGS, STATE, VERSION, Conflict, HandoffError,
                   atomic_write, entry, json_text, project_lock, project_root, read_utf8, resume, safe_path, save)


BEGIN = '<!-- PROJECT-HANDOFF:BEGIN -->'
END = '<!-- PROJECT-HANDOFF:END -->'
SELF = Path(__file__).resolve()
SCHEMA = {'type': 'object', 'properties': {}, 'additionalProperties': False}
CODEX_MANAGED = '# Managed by Agent Handoff Relay\n'
CODEX_SERVER = '[mcp_servers.project_handoff]'
NATIVE_POWERSHELL = (
    '& { param($python,$cli,$project,$step,$check,$runner,$expect) '
    "$ErrorActionPreference = 'Stop'; "
    'if (Test-Path Variable:PSNativeCommandUseErrorActionPreference) { '
    '$PSNativeCommandUseErrorActionPreference = $false }; '
    '$response = & $python $cli --project $project verify $step --check $check --runner $runner --expect $expect --prepare; '
    'if ($LASTEXITCODE -ne 0) { $response; return }; '
    '$run = $response | ConvertFrom-Json; '
    "if ($run.status -ne 'prepared' -or $run.argv.Count -lt 2) { throw 'Could not prepare the registered check.' }; "
    'Push-Location -LiteralPath $run.cwd; '
    'try { $arguments = @($run.argv | Select-Object -Skip 1); & $run.argv[0] @arguments; '
    '& $python $cli --project $run.cwd finish $step --expect $run.revision } finally { Pop-Location } }'
)


def shell_quote(value):
    return "'" + ''.join(char * 2 if char in "'\u2018\u2019\u201a\u201b" else char for char in str(value)) + "'"


def launcher(python, args):
    return '& ' + ' '.join(shell_quote(part) for part in [python, *args])


def engine(root):
    arguments = [str(SELF), '--project', str(root)]
    return launcher(sys.executable, arguments), arguments


def routing(root, legacy):
    command, _ = engine(root)
    fallback = f'未迁移前读 `{legacy}`。' if legacy else '没有当前文件时检查项目已有交接入口。'
    return [BEGIN, '## 项目交接', '',
            '用户说继续、接手或恢复本项目时，先用 `project_handoff` 的 `read_checkpoint`。'
            f'MCP 不可用或返回的 `recovery` 缺少 `activeAttempt` 字段时，运行 `{command} resume --json`。'
            f'也可直接读 `{CURRENT}`。{fallback}', '',
            '先核对本轮目标。有 `recovery.activeAttempt` 时，先处理该次验收；处理后再回到 `recovery.next`。'
            '`recovery.next` 是已登记这批工作的首个待验步骤。仅在本轮授权范围内继续；'
            '跳过已验收且证据仍匹配的步骤，遇到变化先查证。验收无结果时先确认已有任务状态。', '',
            'DSH NEXT 在 Windows 上优先执行 `recovery.next.nativePowerShell`，在当前终端运行并登记验收。'
            'Codex 可把 `recovery.next.verifyArgs` 传给 `verify_step`（若已启用）。'
            f'缺少上述入口时，运行 `{command} verify 步骤ID --check 测试文件 --runner 运行方式 --expect recovery.revision`，'
            '使用当前 `verifyArgs`。验收响应中的 `next` 已包含下一步，有结果后可直接接手。', '',
            '先看 `recovery.next.scopeChanges[].paths` 定位改动文件。'
            f'如果恢复状态含 `finishArgs`，用 `{command} finish 步骤ID --expect 版本` 登记已结束的验收。',
            f'如果恢复状态含 `settleArgs`，用 `{command} settle 步骤ID --expect 版本` 等待并登记原验收结果。',
            f'验收未登记时先看 `execution`。需重试且有 `abandonArgs` 时，用 `{command} abandon 步骤ID --expect 版本` 撤回。', '',
            '预计跨会话且已有明确验收条件的任务，在开工时登记这批恢复计划。'
            f'可先运行 `{command} scan` 找候选测试。单步用 `track --goal 目标 --check 测试文件 --watch-dir 源码目录 --expect none`。'
            f'多步用 `{command} track --file 计划.json --expect none`，格式见工具目录 README。'
            f'当前恢复记录位于 `{RECORD}`，状态通过 `resume` 现场核对。', '',
            '`.agent-handoff/write.lock` 是常驻的协调文件，是否发生写入冲突以 `save` 返回结果为准。'
            '若要留下新停点，用模板记录已做的动作、验收证据和未验证项，保存时带上刚读到的 `revision`。', '',
            f'获取模板用 `{command} template`，保存用 `{command} save --file 文档.md --expect REVISION --ref 关键文件`。', END]


def update_instructions(old, lines):
    try:
        text = old.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise HandoffError('已有项目规则不是 UTF-8，原文件已保留。') from None
    bom = b'\xef\xbb\xbf' if old.startswith(b'\xef\xbb\xbf') else b''
    breakline = '\r\n' if '\r\n' in text else '\n'
    tabs = text.splitlines(keepends=True)
    begins = [i for i, line in enumerate(tabs) if line.rstrip('\r\n') == BEGIN]
    ends = [i for i, line in enumerate(tabs) if line.rstrip('\r\n') == END]
    if begins or ends:
        if len(begins) != 1 or len(ends) != 1 or begins[0] >= ends[0]:
            raise HandoffError('项目交接标记不完整，原规则已保留。')
        suffix = breakline if tabs[ends[0]].endswith(('\r', '\n')) else ''
        text = ''.join(tabs[:begins[0]]) + breakline.join(lines) + suffix + ''.join(tabs[ends[0] + 1:])
    else:
        if text:
            text += breakline if text.endswith('\n') else breakline * 2
        text += breakline.join(lines) + breakline
    return bom + text.encode('utf8')


def codex_snippet(python, arguments):
    return (f'{CODEX_SERVER}\ncommand = {json.dumps(python, ensure_ascii=False)}\n'
            f'args = {json.dumps(arguments, ensure_ascii=False)}\n')


def managed_codex_args(root, config, old_rules):
    try:
        text = config.decode('utf8')
        snippet = text.removeprefix(CODEX_MANAGED)
        header, command, args = snippet.splitlines()
        if header != CODEX_SERVER:
            return None
        python = json.loads(command.removeprefix('command = '))
        arguments = json.loads(args.removeprefix('args = '))
    except ValueError:
        return None
    if (not isinstance(python, str) or not Path(python).is_absolute() or not isinstance(arguments, list)
            or not all(isinstance(part, str) for part in arguments) or len(arguments) not in (4, 5)
            or not Path(arguments[0]).is_absolute() or Path(arguments[0]).name != SELF.name
            or arguments[1] != '--project' or Path(arguments[2]) != root or arguments[3] != 'mcp'
            or arguments[4:] not in ([], ['--allow-verify']) or snippet != codex_snippet(python, arguments)):
        return None
    if not text.startswith(CODEX_MANAGED):
        # Older releases left ownership evidence in the generated routing block.
        routing_block = old_rules.decode('utf-8-sig').partition(BEGIN)[2].partition(END)[0]
        if f'运行 `{launcher(python, arguments[:3])} resume --json`' not in routing_block:
            return None
    return arguments


def setup(root, legacy=None, configure_codex=False, preview=False, allow_verify=False):
    def plan():
        discovered = entry(root, explicit=legacy)
        if discovered['status'] == 'ambiguous':
            raise HandoffError('发现多个旧交接入口，请用 --legacy 选择：' + '、'.join(discovered['candidates']))
        if legacy and discovered['status'] == 'current':
            raise HandoffError('本项目已有当前交接，不需要重新选择旧入口。')
        legacy_path = discovered.get('path', '') if discovered['status'] == 'legacy' else ''
        changes = {}
        override = safe_path(root, 'AGENTS.override.md')
        files = ['AGENTS.md']
        if override.exists() and override.stat().st_size:
            files.append('AGENTS.override.md')
        old_rules = b''
        for name in files:
            path = safe_path(root, name)
            old = path.read_bytes() if path.exists() else None
            if old and len(old) > 256_000:
                raise HandoffError(f'{name} 超出读取上限。')
            new = update_instructions(old or b'', routing(root, legacy_path))
            if name == 'AGENTS.md':
                old_rules = old or b''
            if old != new:
                changes[name] = (old, new)
        if legacy:
            settings = safe_path(root, SETTINGS)
            old = settings.read_bytes() if settings.exists() else None
            new = (json_text({'legacy': legacy_path}) + '\n').encode('utf8')
            if old != new:
                changes[SETTINGS] = (old, new)
        runtimes = available_bindings(root)
        if runtimes:
            path = safe_path(root, RUNTIME_SETTINGS)
            old = path.read_bytes() if path.exists() else None
            new = (json_text(runtimes) + '\n').encode('ascii')
            if old != new:
                changes[RUNTIME_SETTINGS] = (old, new)
        _, arguments = engine(root)
        config_state = 'snippet'
        old_config = prior_args = None
        if configure_codex:
            path = safe_path(root, '.codex/config.toml')
            if path.exists():
                with path.open('rb') as file:
                    old_config = file.read(8_193)
                if len(old_config) <= 8_192:
                    prior_args = managed_codex_args(root, old_config, old_rules)
        enable_verify = allow_verify or (prior_args is not None and '--allow-verify' in prior_args)
        server_args = [*arguments, 'mcp', *(['--allow-verify'] if enable_verify else [])]
        snippet = codex_snippet(sys.executable, server_args)
        if configure_codex:
            new_config = (CODEX_MANAGED + snippet).encode('utf8')
            if old_config is not None and prior_args is None:
                config_state = 'preserved'
            elif old_config == new_config:
                config_state = 'managed'
            else:
                config_state = 'created' if old_config is None else 'updated'
                changes['.codex/config.toml'] = (old_config, new_config)
        return changes, {'status': 'preview' if preview else 'connected', 'updated': list(changes), 'runtimes': sorted(runtimes),
                         'entry': discovered.get('path'), 'codexConfig': config_state, 'codexToml': snippet}

    if preview:
        return plan()[1]
    plan()
    with project_lock(root):
        changes, result = plan()
        written = []
        try:
            for name, (old, new) in changes.items():
                path = safe_path(root, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                if (path.read_bytes() if path.exists() else None) != old:
                    raise Conflict(f'{name} 在接入期间发生变化，请重新检查。')
                atomic_write(path, new, create_only=old is None)
                written.append(name)
        except (OSError, HandoffError):
            for name in reversed(written):
                path = safe_path(root, name)
                old, new = changes[name]
                if path.exists() and path.read_bytes() == new:
                    if old is None:
                        path.unlink()
                    else:
                        atomic_write(path, old)
            raise
        return result


def current_status(root):
    result = resume(root)
    recovery = recovery_status(root)
    if recovery:
        result['recovery'] = add_native_action(root, recovery)
        pending = recovery['next']
        result['needsReview'] = result['needsReview'] or bool(pending and pending['status'] != 'ready')
    return result


def add_native_action(root, view):
    pending = view.get('next')
    arguments = pending.get('verifyArgs') if pending else None
    if os.name == 'nt' and arguments and pending['status'] != 'no-result':
        values = (sys.executable, SELF, root, arguments['id'], arguments['check'], arguments['runner'], arguments['revision'])
        pending['nativePowerShell'] = ' '.join((NATIVE_POWERSHELL, *map(shell_quote, values)))
    return view


def manual_text(result):
    if result['status'] == 'empty':
        return '当前项目没有交接记录。保存第一份时使用 --expect none。'
    if result['status'] == 'ambiguous':
        return '找到多份旧交接。请选择当前入口\n' + '\n'.join(result['candidates'])
    lines = [f"交接文件 {result['path']}", f"版本 {result['revision']}"]
    if any(check['status'] != 'same' for check in result['checks']):
        lines.append('接手前核对下列变化或未验证项')
        lines += [f"- {check.get('path', check['kind'])} · {check['status']}" +
                  (f" · {check['message']}" if 'message' in check else '') for check in result['checks'] if check['status'] != 'same']
    lines.append(result.get('body', '请按交接路径查看正文。'))
    return '\n'.join(lines)


def resume_text(result):
    recovery = result.get('recovery')
    if recovery:
        lines = [f"恢复目标 {recovery['goal']}", f"恢复版本 {recovery['revision']}"]
        lines += [f"- {row['id']} {row['title']} · {row['status']}" for row in recovery['steps']]
        pending = recovery['next']
        active = recovery['activeAttempt']
        if pending:
            if active:
                lines.append(f"待收尾验收 {active['id']} · {active['action']}")
            if not active or active['id'] != pending['id']:
                lines.append(f"待验收 {pending['id']} · {pending['action']}")
            focus = active or pending
            lines.append(f"验收文件 {focus['check']} · {focus.get('runner', 'script')}")
            if 'execution' in focus:
                execution = focus['execution']
                pid = f" · PID {execution['pid']}" if execution.get('pid') else ''
                lines.append(f"进程观察 {execution['state']}{pid}")
                if execution.get('launchedAt'):
                    lines.append(f"验收启动 {execution['launchedAt']}")
            for action in ('finish', 'settle', 'abandon'):
                arguments = focus.get(action + 'Args')
                if arguments:
                    lines.append(f"{action} {arguments['id']} --expect {arguments['revision']}")
            if pending['changed']:
                lines.append('变化文件 ' + '、'.join(pending['changed']))
            for scope in pending.get('scopeChanges', []):
                for item in scope.get('paths', []):
                    lines.append(f"- {item['change']} {item['path']}")
            if 'nativePowerShell' in pending:
                lines.append(pending['nativePowerShell'])
        else:
            lines.append('本批所有登记的步骤均有匹配当前文件的验收记录。')
        if result['status'] != 'empty':
            lines.extend(('', '人工交接附注', manual_text(result)))
        return '\n'.join(lines)
    return manual_text(result)


def mcp(root, allow_verify=False):
    protocols = ('2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25')
    tool = {'name': 'read_checkpoint', 'description': 'Read the local project handoff, current file evidence, and running verification. Use first when the user asks to continue. Resolve recovery.activeAttempt before starting a new check for recovery.next. Current user authorization controls execution.',
            'inputSchema': SCHEMA, 'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False}}
    fields = ('id', 'check', 'revision')
    verify_tool = {'name': 'verify_step',
                   'description': 'With current user permission, execute the previously registered check and store its receipt. Use the supplied verifyArgs from the next step. The check runs with local process permissions. The result includes the next step.',
                   'inputSchema': {'type': 'object', 'properties': {**{key: {'type': 'string'} for key in fields},
                                                                   'runner': {'type': 'string', 'enum': list(RUNNERS)}},
                                   'required': list(fields), 'additionalProperties': False},
                   'annotations': {'readOnlyHint': False}}

    def send(value):
        sys.stdout.buffer.write(json_text(value).encode('ascii') + b'\n')
        sys.stdout.buffer.flush()

    for line in sys.stdin.buffer:
        try:
            request = json.loads(line.decode('utf-8-sig'))
        except (ValueError, UnicodeError):
            send({'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error'}})
            continue
        if not isinstance(request, dict) or request.get('jsonrpc') != '2.0' or not isinstance(request.get('method'), str):
            send({'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'Invalid request'}})
            continue
        if 'id' not in request:
            continue
        response = {'jsonrpc': '2.0', 'id': request['id']}
        method = request['method']
        params = request.get('params', {})
        if not isinstance(params, dict):
            response['error'] = {'code': -32602, 'message': 'Invalid params'}
        elif method == 'initialize':
            version = params.get('protocolVersion')
            response['result'] = {'protocolVersion': version if version in protocols else protocols[-1],
                                  'serverInfo': {'name': 'project-handoff', 'version': VERSION}, 'capabilities': {'tools': {}},
                                  'instructions': 'For a fresh project continuation, read and verify the checkpoint first.'}
        elif method == 'ping':
            response['result'] = {}
        elif method == 'tools/list':
            response['result'] = {'tools': [tool, verify_tool] if allow_verify else [tool]}
        elif method == 'tools/call' and params.get('name') == 'read_checkpoint' and params.get('arguments', {}) == {}:
            try:
                result = current_status(root)
                response['result'] = {'content': [{'type': 'text', 'text': resume_text(result)}], 'structuredContent': result}
            except (OSError, HandoffError) as error:
                response['result'] = {'isError': True, 'content': [{'type': 'text', 'text': str(error)}]}
        elif method == 'tools/call' and allow_verify and params.get('name') == 'verify_step':
            supplied = params.get('arguments')
            if (not isinstance(supplied, dict) or not set(fields) <= supplied.keys() <= {*fields, 'runner'}
                    or not all(isinstance(value, str) for value in supplied.values())):
                response['error'] = {'code': -32602, 'message': 'Invalid verification arguments'}
            else:
                try:
                    result = add_native_action(root, verify(root, *(supplied[key] for key in fields), runner=supplied.get('runner', 'script')))
                    response['result'] = {'content': [{'type': 'text', 'text': json_text(result)}], 'structuredContent': result}
                except (OSError, HandoffError) as error:
                    response['result'] = {'isError': True, 'content': [{'type': 'text', 'text': str(error)}]}
        else:
            response['error'] = {'code': -32601, 'message': 'Method or tool not found'}
        send(response)


def command_line():
    parser = argparse.ArgumentParser(description='Agent 项目交接工具')
    parser.add_argument('--project', help='项目目录。省略时使用当前 Git 根目录或当前目录。')
    parser.add_argument('--version', action='version', version=VERSION)
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('demo', help='在一次性示例项目里演示意外中断后续做')
    connect = actions.add_parser('connect', help='添加项目级交接入口')
    connect.add_argument('--legacy', help='指定一份现有交接文档，使用项目内相对路径。')
    connect.add_argument('--codex', action='store_true', help='创建或更新工具生成的项目级 Codex MCP 配置。')
    connect.add_argument('--allow-verify', action='store_true', help='与 --codex 一起使用，额外启用执行本地验收的 MCP 工具。')
    connect.add_argument('--dry-run', action='store_true')
    template = actions.add_parser('template', help='获取可填写的交接模板')
    template.add_argument('--out', type=Path, help='将模板写到新文件。')
    read = actions.add_parser('resume', help='读取交接并检查漂移')
    read.add_argument('--json', action='store_true')
    write = actions.add_parser('save', help='使用已读版本保存或更新交接')
    write.add_argument('--file', type=Path, required=True, help='填好的 UTF-8 Markdown 模板')
    write.add_argument('--expect', required=True, help='resume 返回的 revision，或 none')
    write.add_argument('--ref', action='append', default=[], help='记录关键文件指纹，可以多次传入相对路径。')
    write.add_argument('--writer', default='')
    plan = actions.add_parser('track', help='在动手前登记一批有明确验收条件的工作')
    source = plan.add_mutually_exclusive_group(required=True)
    source.add_argument('--file', type=Path, help='UTF-8 JSON 多步骤恢复计划')
    source.add_argument('--goal', help='直接登记一个待验收目标')
    plan.add_argument('--check', help='项目内已有的测试文件')
    plan.add_argument('--runner', choices=RUNNERS, help='明确选择测试运行方式')
    plan.add_argument('--ref', action='append', default=[], help='关键文件，可重复传入')
    plan.add_argument('--watch-dir', action='append', default=[], help='递归观察项目内目录，可重复传入')
    plan.add_argument('--expect', required=True, help='当前 recovery.revision，首次为 none')
    inspect = actions.add_parser('scan', help='只读查找可复用的测试文件')
    inspect.add_argument('--in', dest='directory', help='在项目内指定的子目录扫描')
    check = actions.add_parser('verify', help='运行当前会话确认的项目检查，并即时记录结果')
    check.add_argument('step', help='当前首个未确认的步骤 ID')
    check.add_argument('--check', required=True, help='当前授权运行的项目内测试文件路径')
    check.add_argument('--runner', choices=RUNNERS, default='script', help='与当前计划一致的测试运行方式')
    check.add_argument('--expect', required=True, help='刚读取的 recovery.revision')
    check.add_argument('--prepare', action='store_true', help='让当前终端直接运行指定的验收')
    finish = actions.add_parser('finish', help='读取已完成的验收并登记项目回执')
    finish.add_argument('step')
    finish.add_argument('--expect', required=True)
    wait = actions.add_parser('settle', help='限时等待原验收进程，退出后登记已有结果')
    wait.add_argument('step')
    wait.add_argument('--expect', required=True)
    wait.add_argument('--wait-seconds', type=int, default=DEFAULT_SETTLE_WAIT,
                      help=f'等待秒数，范围 0 到 {MAX_SETTLE_WAIT}，默认 {DEFAULT_SETTLE_WAIT}')
    reset = actions.add_parser('abandon', help='撤回尚未启动或已停止且没有通过回执的验收尝试')
    reset.add_argument('step')
    reset.add_argument('--expect', required=True)
    actions.add_parser('history', help='列出先前版本的存档路径')
    server = actions.add_parser('mcp', help='以 MCP stdio 方式启动，默认只读')
    server.add_argument('--allow-verify', action='store_true')
    args = parser.parse_args()
    if args.action == 'settle' and not 0 <= args.wait_seconds <= MAX_SETTLE_WAIT:
        wait.error(f'--wait-seconds 必须介于 0 和 {MAX_SETTLE_WAIT}')
    if args.action == 'connect' and args.allow_verify and not args.codex:
        parser.error('connect --allow-verify 需要同时指定 --codex')
    try:
        if args.action == 'demo':
            runpy.run_path(str(SELF.parent / 'examples' / 'recovery_demo.py'), run_name='__main__')
            return 0
        root = project_root(args.project)
        if args.action == 'mcp':
            mcp(root, args.allow_verify)
            return 0
        if args.action == 'resume':
            result = current_status(root)
            print(json_text(result) if args.json else resume_text(result))
            return 0
        if args.action == 'template':
            data = (SELF.parent / 'template.md').read_bytes()
            if args.out:
                with args.out.open('xb') as file:
                    file.write(data)
                print(json_text({'path': str(args.out.resolve())}))
            else:
                sys.stdout.buffer.write(data)
            return 0
        if args.action == 'connect':
            result = setup(root, args.legacy, args.codex, args.dry_run, args.allow_verify)
        elif args.action == 'track':
            if args.file:
                if args.check or args.runner or args.ref or args.watch_dir:
                    raise HandoffError('--file 与单步选项不能同时使用。')
                _, body = read_utf8(args.file, 24_000)
                try:
                    plan = json.loads(body)
                except ValueError:
                    raise HandoffError('恢复计划需要有效的 UTF-8 JSON。') from None
            else:
                if not args.check or not (args.ref or args.watch_dir):
                    raise HandoffError('单步登记需要 --check，以及至少一个 --ref 或 --watch-dir。')
                check_file = safe_path(root, args.check)
                detected = detect_runner(check_file, check_file.lstat()) if not args.runner else None
                plan = {'goal': args.goal, 'steps': [{'id': 'check', 'title': args.goal, 'check': args.check,
                                                       'runner': args.runner or detected or 'script', 'files': args.ref,
                                                       'watchDirs': args.watch_dir}]}
            result = track(root, plan, args.expect)
        elif args.action == 'scan':
            result = scan(root, args.directory)
        elif args.action == 'verify':
            result = add_native_action(root, verify(root, args.step, args.check, args.expect, runner=args.runner, prepare=args.prepare))
            print(json_text(result))
            return 0 if result['status'] in ('passed', 'prepared') else 4
        elif args.action == 'finish':
            result = add_native_action(root, finish_native(root, args.step, args.expect))
            print(json_text(result))
            return 0 if result['status'] == 'passed' else 4
        elif args.action == 'settle':
            result = add_native_action(root, settle(root, args.step, args.expect, args.wait_seconds))
            print(json_text(result))
            return {'passed': 0, 'pending': 5, 'stopped-without-result': 6}.get(result['status'], 4)
        elif args.action == 'abandon':
            result = add_native_action(root, abandon(root, args.step, args.expect))
        elif args.action == 'history':
            folder = safe_path(root, STATE + '/history')
            paths = [file.relative_to(root).as_posix() for file in folder.glob('*.md') if file.is_file()]
            result = {'files': sorted(paths)}
        else:
            _, body = read_utf8(args.file, MAX_DOCUMENT)
            result = save(root, body, args.expect, args.ref, args.writer)
        print(json_text(result))
        return 0
    except (OSError, HandoffError) as error:
        output = sys.stderr if args.action == 'mcp' else sys.stdout
        print(json_text({'error': str(error), 'conflict': isinstance(error, Conflict)}), file=output)
        return 3 if isinstance(error, Conflict) else 2


if __name__ == '__main__':
    raise SystemExit(command_line())
