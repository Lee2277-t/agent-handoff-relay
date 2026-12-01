import argparse
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
RUNTIME_SHA256 = '90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159'
FILES = ('.gitignore', 'README.md', 'README.zh-CN.md', 'LICENSE', 'THIRD-PARTY.md', 'Handoff.bat',
         'handoff.py', 'recovery.py', 'state.py', 'attempts.py', 'project_inputs.py', 'template.md', 'node_check.mjs',
         'python_check.py', 'tests/smoke.py',
         'examples/recovery_demo.py', 'tools/build_windows.py', 'tools/README.md')
FOLDER = 'Agent Handoff Relay'


def archive(output, runtime):
    if hashlib.sha256(runtime.read_bytes()).hexdigest() != RUNTIME_SHA256:
        raise ValueError('The Python embeddable ZIP does not match the recorded SHA-256.')
    with ZipFile(output, 'w') as installed, ZipFile(runtime) as upstream:
        def add(name, contents):
            entry = ZipInfo(f'{FOLDER}/{name}', date_time=(2026, 1, 1, 0, 0, 0))
            entry.compress_type = ZIP_DEFLATED
            installed.writestr(entry, contents)

        for name in FILES:
            contents = (ROOT / name).read_bytes()
            if name == 'Handoff.bat':
                contents = contents.replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
            add(name, contents)
        for name in sorted(upstream.namelist()):
            if Path(name).name != name:
                raise ValueError('Unexpected upstream runtime layout.')
            contents = upstream.read(name)
            if name == 'python314._pth':
                updated = contents.replace(b'\r\n.\r\n', b'\r\n.\r\n..\r\n', 1)
                if contents == updated:
                    raise ValueError('Unexpected upstream Python search path.')
                contents = updated
            add(f'runtime/{name}', contents)


def validate(output, scratch):
    with ZipFile(output) as payload:
        if payload.testzip() is not None:
            raise ValueError('ZIP member failed its CRC check.')
        payload.extractall(scratch)
    app = scratch / FOLDER
    python = str(app / 'runtime' / 'python.exe')
    subprocess.run([python, '-X', 'utf8', 'tests/smoke.py'], cwd=app, check=True, timeout=105)
    system = Path(os.environ['WINDIR']) / 'System32'
    env = dict(os.environ, PATH=str(system))
    found = subprocess.run([str(system / 'where.exe'), 'python.exe'], cwd=app, env=env, capture_output=True, timeout=10)
    if found.returncode != 1:
        raise RuntimeError('The no-Python launcher test did not get an isolated PATH.')
    cmd = [os.environ['COMSPEC'], '/d', '/c', 'Handoff.bat']
    subprocess.run([*cmd, '--version'], cwd=app, env=env, check=True, timeout=10)
    subprocess.run([*cmd, 'demo'], cwd=app, env=env, check=True, timeout=30)


def main():
    parser = argparse.ArgumentParser(description='Build and verify the Windows x64 portable ZIP.')
    parser.add_argument('--runtime', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.runtime = args.runtime.resolve()
    if sys.platform != 'win32' or args.output.exists() or not args.output.parent.is_dir():
        parser.error('Use Windows with an existing output directory and a new output file.')
    with tempfile.TemporaryDirectory(prefix='handoff-build-', dir=args.output.parent) as temp:
        scratch = Path(temp)
        payload = scratch / 'payload.zip'
        archive(payload, args.runtime)
        validate(payload, scratch)
        os.rename(payload, args.output)
    print('SHA-256', hashlib.sha256(args.output.read_bytes()).hexdigest())


if __name__ == '__main__':
    main()
