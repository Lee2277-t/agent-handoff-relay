import json
import os
import stat
import re
from pathlib import Path

from state import STATE, HandoffError, atomic_write, digest, fingerprint, is_link, json_text, read_utf8, safe_path


IGNORED = {STATE, '.git', '.venv', 'venv', 'node_modules', '__pycache__', '.pytest_cache',
           '.mypy_cache', '.ruff_cache', '.tox', '.nox'}
MAX_SCOPE_ENTRIES = 850
MAX_SCOPE_BYTES = 96 * 1024 * 1024
MAX_SCAN_ENTRIES = 4_000
MAX_MANIFEST = 2_000_000


def entries(start):
    def unreadable(error):
        raise error

    for folder, directories, names in os.walk(start, onerror=unreadable, followlinks=False):
        parent = Path(folder)
        eligible = []
        for name in sorted(directories):
            if name.casefold() in IGNORED:
                continue
            directory = parent / name
            info = directory.lstat()
            yield directory, info
            if not is_link(info):
                eligible.append(name)
        directories[:] = eligible
        for name in sorted(names):
            if name.lower().endswith(('.pyc', '.pyo')):
                continue
            path = parent / name
            yield path, path.lstat()


def directory_snapshot(root, name):
    start = safe_path(root, name)
    try:
        info = start.lstat()
    except FileNotFoundError:
        return 'missing', None
    if not stat.S_ISDIR(info.st_mode) or is_link(info):
        return 'unavailable', None
    summary = bytearray()
    size = 0
    for count, (path, info) in enumerate(entries(start), start=1):
        if count > MAX_SCOPE_ENTRIES or is_link(info):
            return 'unavailable', None
        relative = path.relative_to(start).as_posix()
        if stat.S_ISDIR(info.st_mode):
            value = 'directory'
        elif stat.S_ISREG(info.st_mode):
            size += info.st_size
            if size > MAX_SCOPE_BYTES:
                return 'unavailable', None
            value = fingerprint(path)
        else:
            return 'unavailable', None
        summary.extend(json_text([relative, value]).encode('ascii') + b'\n')
        if len(summary) > MAX_MANIFEST:
            return 'unavailable', None
    contents = bytes(summary)
    return digest(contents), contents


def save_scope_manifests(root, snapshots):
    if not snapshots:
        return
    directory = safe_path(root, STATE + '/scopes')
    directory.mkdir(exist_ok=True)
    for fingerprint_value, body in snapshots.values():
        target = safe_path(root, f'{STATE}/scopes/{fingerprint_value}.jsonl')
        if target.is_file():
            try:
                raw, _ = read_utf8(target, MAX_MANIFEST)
                if digest(raw) == fingerprint_value:
                    continue
            except HandoffError:
                pass
        atomic_write(target, body)


def scope_changes(root, name, previous, current):
    result = {'directory': name, 'detailsAvailable': False}
    if not current or not isinstance(previous, str) or not re.fullmatch(r'[a-f0-9]{64}', previous):
        return result
    try:
        target = safe_path(root, f'{STATE}/scopes/{previous}.jsonl')
        raw, text = read_utf8(target, MAX_MANIFEST)
        if digest(raw) != previous:
            return result
        old = dict(json.loads(line) for line in text.splitlines())
        new = dict(json.loads(line) for line in current[1].splitlines())
    except (OSError, HandoffError, ValueError, TypeError):
        return result
    changes = []
    counts = {'added': 0, 'modified': 0, 'removed': 0}
    for path in sorted(old.keys() | new.keys()):
        if old.get(path) == new.get(path):
            continue
        action = 'added' if path not in old else 'removed' if path not in new else 'modified'
        counts[action] += 1
        if len(changes) < 12:
            changes.append({'path': f'{name}/{path}', 'change': action})
    return {**result, 'detailsAvailable': True, 'counts': counts, 'paths': changes}


def detect_runner(path, info):
    if not stat.S_ISREG(info.st_mode) or is_link(info):
        return None
    name = path.name.lower()
    if name.endswith('.py') and (name.startswith('test_') or name.endswith('_test.py')):
        with path.open('rb') as source:
            sample = source.read(48_000)
        if re.search(rb'^\s*(?:import\s+unittest\b|from\s+unittest\b)', sample, re.M):
            return 'unittest'
        return 'pytest'
    if name.endswith('.py') and name.startswith(('check_', 'smoke_')) and any(
            part.lower() in ('test', 'tests') for part in path.parts[:-1]):
        with path.open('rb') as source:
            if re.search(rb"""__name__\s*==\s*['\"]__main__['\"]""", source.read(48_000)):
                return 'script'
    if name.endswith(('.js', '.mjs', '.cjs')) and (re.search(r'(?:^test[.-]|[.-](?:test|spec)\.)', name)
                                                or any(part.lower() in ('test', 'tests') for part in path.parts[:-1])):
        with path.open('rb') as source:
            if re.search(rb"""['\"]node:test['\"]""", source.read(48_000)):
                return 'node-test'
    return None


def scan(root, directory=None):
    start = safe_path(root, directory) if directory else root
    if not start.is_dir() or any(part.casefold() in IGNORED for part in start.relative_to(root).parts):
        raise HandoffError('请选择项目内可读取的测试目录。')
    candidates = []
    truncated = False
    try:
        for count, (path, info) in enumerate(entries(start), start=1):
            if count > MAX_SCAN_ENTRIES or len(candidates) >= 40:
                truncated = True
                break
            runner = detect_runner(path, info)
            if runner:
                candidates.append({'check': path.relative_to(root).as_posix(), 'runner': runner})
    except OSError as error:
        raise HandoffError(f'扫描被中断，请改用 scan --in 选择更小的目录：{error.filename or start}') from None
    return {'candidates': sorted(candidates, key=lambda item: item['check']), 'truncated': truncated}
