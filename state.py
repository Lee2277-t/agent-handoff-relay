import hashlib
import json
import os
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


VERSION = '0.9.0'
STATE = '.agent-handoff'
CURRENT = STATE + '/current.md'
SETTINGS = STATE + '/settings.json'
MAX_DOCUMENT = 24_000
MAX_REFS = 24
HEADINGS = ('目标', '进展与证据', '停点与未验证', '下一步')
PREFIX = '<!-- agent-handoff:'


class HandoffError(Exception):
    pass


class Conflict(HandoffError):
    pass


def json_text(value):
    return json.dumps(value, ensure_ascii=True, separators=(',', ':'))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
    )


def safe_path(root, relative):
    path = Path(relative)
    if path.anchor or not path.parts or '..' in path.parts or any(':' in part for part in path.parts):
        raise HandoffError(f'请填写项目内的相对路径：{relative}')
    current = root
    for piece in path.parts:
        current /= piece
        try:
            info = current.lstat()
        except FileNotFoundError:
            break
        if is_link(info):
            raise HandoffError(f'项目路径含联接或符号链接：{relative}')
    return root / path


def read_utf8(path, maximum):
    with path.open('rb') as file:
        data = file.read(maximum + 1)
    if len(data) > maximum:
        raise HandoffError(f'{path.name} 超出读取上限。')
    try:
        return data, data.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise HandoffError(f'{path.name} 需要用 UTF-8 保存。') from None


def atomic_write(path, data, create_only=False):
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode='wb', dir=path.parent, prefix='.handoff-', delete=False) as file:
            temp = Path(file.name)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        if path.exists():
            temp.chmod(stat.S_IMODE(path.stat().st_mode))
        if create_only:
            if os.name == 'nt':
                os.rename(temp, path)
            else:
                os.link(temp, path)
        else:
            os.replace(temp, path)
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def state_folder(root):
    folder = safe_path(root, STATE)
    folder.mkdir(exist_ok=True)
    ignore = safe_path(root, STATE + '/.gitignore')
    if not ignore.exists():
        with ignore.open('xb') as file:
            file.write(b'*\n')
    return folder


@contextmanager
def project_lock(root):
    folder = safe_path(root, STATE)
    folder.mkdir(exist_ok=True)
    path = safe_path(root, STATE + '/write.lock')
    with path.open('a+b') as file:
        file.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Conflict('另一个进程正在写交接，请先重新读取。') from None
        yield state_folder(root)


def git(root, *arguments):
    command = ['git', '--no-optional-locks', '-c', 'core.fsmonitor=false', '-C', str(root), *arguments]
    settings = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=8, **settings)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def project_root(requested):
    root = Path(requested or Path.cwd()).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise HandoffError('项目路径必须是目录。')
    if requested is None:
        top = git(root, 'rev-parse', '--show-toplevel')
        if top:
            root = Path(top.decode('utf8', errors='replace').strip()).resolve(strict=True)
    return root


def git_snapshot(root):
    top = git(root, 'rev-parse', '--show-toplevel')
    if not top:
        return None
    branch = git(root, 'symbolic-ref', '--quiet', '--short', 'HEAD')
    head = git(root, 'rev-parse', '--verify', 'HEAD')
    flags = git(root, 'status', '--porcelain=v1', '-z', '--untracked-files=normal', '--', '.',
                f':(exclude,top){STATE}')
    return {'head': head.decode('ascii').strip() if head else None,
            'branch': branch.decode('utf8', errors='replace').strip() if branch else None,
            'statusFlags': digest(flags) if flags is not None else None,
            'dirty': bool(flags) if flags is not None else None}


def fingerprint(path):
    value = hashlib.sha256()
    with path.open('rb') as file:
        original = os.fstat(file.fileno())
        for chunk in iter(lambda: file.read(1024 * 1024), b''):
            value.update(chunk)
        final = os.fstat(file.fileno())
    if (original.st_size, original.st_mtime_ns) != (final.st_size, final.st_mtime_ns):
        raise HandoffError(f'读取期间文件发生了变化：{path.name}')
    return value.hexdigest()


def discover(root):
    paths = ['HANDOFF.md', 'CODEX_HANDOFF.md', 'AGENT_HANDOFF.md']
    directory = root / 'handoffs'
    if directory.exists() and not is_link(directory.lstat()) and directory.is_dir():
        paths.extend(child.relative_to(root).as_posix() + '/current.md' for child in sorted(directory.iterdir())
                     if child.is_dir() and not is_link(child.lstat()))
    return [name for name in paths if (root / name).is_file() and not is_link((root / name).lstat())]


def existing_choice(root):
    path = safe_path(root, SETTINGS)
    if not path.exists():
        return ''
    _, body = read_utf8(path, 5000)
    try:
        choice = json.loads(body)['legacy']
        if not isinstance(choice, str) or not choice:
            raise ValueError
        return choice
    except (ValueError, KeyError, TypeError):
        raise HandoffError('本项目的交接入口设置无法读取。') from None


def parse_managed(text):
    first, separator, body = text.partition('\n')
    first = first.rstrip('\r')
    if not separator or not first.startswith(PREFIX) or not first.endswith('-->'):
        raise HandoffError('当前交接缺少管理头，请保留原文件并核对。')
    try:
        meta = json.loads(first[len(PREFIX):-3])
        if (meta['schema'] != 1 or not isinstance(meta['savedAt'], str) or not isinstance(meta['refs'], dict) or
                len(meta['refs']) > MAX_REFS or not all(isinstance(value, str) for value in meta['refs'].values()) or
                (meta['git'] is not None and not isinstance(meta['git'], dict))):
            raise ValueError
    except (TypeError, ValueError, KeyError):
        raise HandoffError('当前交接的管理头无法读取。') from None
    return meta, body.lstrip('\r\n')


def entry(root, explicit=None):
    current = safe_path(root, CURRENT)
    if current.exists():
        raw, text = read_utf8(current, MAX_DOCUMENT + 20_000)
        meta, body = parse_managed(text)
        return {'status': 'current', 'path': CURRENT, 'revision': digest(raw), 'metadata': meta,
                'body': body, 'raw': raw}
    choice = explicit or existing_choice(root)
    options = [choice] if choice else discover(root)
    if not options:
        return {'status': 'empty', 'revision': 'none'}
    if len(options) > 1:
        return {'status': 'ambiguous', 'candidates': options}
    path = safe_path(root, options[0])
    if not path.is_file():
        raise HandoffError(f'旧交接入口不可用：{options[0]}')
    raw, text = read_utf8(path, 512_000)
    return {'status': 'legacy', 'path': path.relative_to(root).as_posix(),
            'revision': 'legacy-' + digest(raw), 'body': text, 'raw': raw}


def resume(root):
    result = entry(root)
    result.pop('raw', None)
    checks = []
    if result['status'] == 'legacy':
        checks.append({'kind': 'legacy', 'status': 'unverified', 'message': '旧交接没有记录供本工具复验的基线。'})
        if len(result['body'].encode('utf8')) > MAX_DOCUMENT:
            result.pop('body')
            checks.append({'kind': 'document', 'status': 'read-file', 'message': '旧交接较长，请按路径读取需要的章节。'})
    if result['status'] == 'current':
        meta = result['metadata']
        current_git = git_snapshot(root)
        saved_git = meta['git']
        if saved_git is not None and current_git is None:
            checks.append({'kind': 'git', 'status': 'unverified'})
        elif current_git is not None and saved_git != current_git:
            fields = [key for key in current_git if not saved_git or current_git[key] != saved_git.get(key)]
            checks.append({'kind': 'git', 'status': 'changed', 'fields': fields, 'current': current_git})
        if saved_git is None and not meta['refs']:
            checks.append({'kind': 'baseline', 'status': 'unverified', 'message': '本记录未保存 Git 或关键文件基线。'})
        for name, expected in meta['refs'].items():
            try:
                path = safe_path(root, name)
                status = 'same' if fingerprint(path) == expected else 'changed'
            except FileNotFoundError:
                status = 'missing'
            except (OSError, HandoffError):
                status = 'unavailable'
            checks.append({'kind': 'file', 'path': name, 'status': status})
    result['checks'] = checks
    result['needsReview'] = result['status'] in ('ambiguous', 'legacy') or any(check['status'] != 'same' for check in checks)
    return result


def validate_body(body):
    body = body.strip()
    if not body.startswith('# ') or len(body.encode('utf8')) > MAX_DOCUMENT:
        raise HandoffError('交接正文需要标题，并保持在 24 KB 以内。')
    sections = {}
    current = None
    for line in body.splitlines():
        if line.startswith('## '):
            current = line[3:].strip()
        elif current and line.strip():
            sections[current] = True
    missing = [name for name in HEADINGS if name not in sections]
    if missing:
        raise HandoffError('请填写交接栏目：' + '、'.join(missing))
    return body + '\n'


def archive_previous(root, previous):
    if previous['status'] not in ('current', 'legacy'):
        return
    history = safe_path(root, STATE + '/history')
    history.mkdir(exist_ok=True)
    path = safe_path(root, f"{STATE}/history/{previous['revision']}.md")
    if not path.exists():
        atomic_write(path, previous['raw'], create_only=True)
    elif path.read_bytes() != previous['raw']:
        raise HandoffError('同名交接存档的内容不一致，请先核对历史文件。')


def save(root, document, expected, references, writer):
    body = validate_body(document)
    if len(references) > MAX_REFS:
        raise HandoffError(f'最多记录 {MAX_REFS} 个关键文件。')
    with project_lock(root):
        previous = entry(root)
        if previous.get('revision') != expected:
            if previous['status'] == 'ambiguous':
                raise Conflict('找到多份旧交接，先用 connect --legacy 选择当前入口。')
            raise Conflict('交接版本已变化，请运行 resume 读取最新记录，再合并本轮更新。')
        refs = {}
        for name in references:
            path = safe_path(root, name)
            if not path.is_file() or path.relative_to(root).parts[0] == STATE:
                raise HandoffError(f'关键文件应当是项目内普通文件：{name}')
            refs[path.relative_to(root).as_posix()] = fingerprint(path)
        meta = {'schema': 1, 'savedAt': datetime.now().astimezone().isoformat(timespec='seconds'),
                'writer': writer.strip()[:120], 'git': git_snapshot(root), 'refs': refs}
        raw = (PREFIX + json_text(meta).replace('-->', r'--\u003e') + '-->\n\n' + body).encode('utf8')
        if entry(root).get('revision') != expected:
            raise Conflict('核对文件期间交接版本已变化，请重新读取。')
        archive_previous(root, previous)
        atomic_write(safe_path(root, CURRENT), raw, create_only=previous['status'] != 'current')
        return {'status': 'saved', 'path': CURRENT, 'revision': digest(raw), 'refCount': len(refs)}
