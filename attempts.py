import json
import os
import re
from datetime import datetime, timezone
from socket import gethostname

from state import STATE, HandoffError, read_utf8, safe_path


def attempt_path(root, receipt):
    attempt = receipt.get('attemptId') if receipt else None
    if isinstance(attempt, str) and re.fullmatch(r'[a-f0-9]{32}', attempt):
        return safe_path(root, f'{STATE}/run-{attempt}.json')
    return None


def claim(path):
    if path:
        with open(path, 'x', encoding='utf8') as destination:
            json.dump({'host': gethostname(), 'pid': os.getpid(),
                       'launchedAt': datetime.now(timezone.utc).isoformat(timespec='milliseconds')}, destination)


def process_state(pid):
    if not isinstance(pid, int) or isinstance(pid, bool) or not 0 < pid <= 0x7fffffff:
        return 'unknown'
    if os.name != 'nt':
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return 'stopped'
        except OSError:
            return 'unknown'
        return 'process-present'

    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE, with no write or termination access
    if not handle:
        return 'stopped' if ctypes.get_last_error() == 87 else 'unknown'
    try:
        result = kernel.WaitForSingleObject(handle, 0)
        return {0: 'stopped', 258: 'process-present'}.get(result, 'unknown')
    finally:
        kernel.CloseHandle(handle)


def observe(root, receipt):
    path = attempt_path(root, receipt)
    if not path:
        return {'state': 'unknown'}
    try:
        _, body = read_utf8(path, 1_024)
        token = json.loads(body)
        if token == {'revoked': True}:
            return {'state': 'stopped'}
        if not isinstance(token, dict) or token.get('host', '').casefold() != gethostname().casefold():
            return {'state': 'unknown'}
        pid = token.get('pid')
        execution = {'state': process_state(pid), 'pid': pid}
        if isinstance(token.get('launchedAt'), str):
            execution['launchedAt'] = token['launchedAt']
        return execution
    except FileNotFoundError:
        return {'state': 'prepared'}
    except (OSError, HandoffError, ValueError, AttributeError):
        return {'state': 'unknown'}


def revoke(path):
    # The runner and the reset compete for the same exclusive creation.
    with path.open('x', encoding='ascii') as destination:
        destination.write('{"revoked":true}')
