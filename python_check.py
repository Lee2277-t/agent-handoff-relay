import runpy
import sys
import unittest
from pathlib import Path

from attempts import claim


def run_unittest(file):
    suite = unittest.defaultTestLoader.discover(str(file.parent), pattern=file.name)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.testsRun == len(result.skipped):
        print('No unittest case ran.', file=sys.stderr)
        return 5
    return 0 if result.wasSuccessful() else 1


def run_pytest(file):
    import pytest

    class Receipt:
        passed = False

        def pytest_runtest_logreport(self, report):
            if report.when == 'call' and report.passed:
                self.passed = True

    receipt = Receipt()
    code = pytest.main([str(file)], plugins=[receipt])
    if code == 0 and not receipt.passed:
        print('No pytest case passed.', file=sys.stderr)
        return 5
    return code


def main():
    runner, location, completion, *lease = sys.argv[1:]
    claim(lease[0] if lease else None)
    file = Path(location)
    sys.path.insert(0, str(Path.cwd()))
    if runner == 'script':
        sys.argv = [location]
        sys.path.insert(0, str(file.parent))
        try:
            runpy.run_path(location, run_name='__main__')
            code = 0
        except SystemExit as exit_request:
            code = exit_request.code
        except Exception:
            Path(completion).write_text('failed', encoding='ascii')
            raise
    else:
        code = run_unittest(file) if runner == 'unittest' else run_pytest(file)
    passed = code is None or isinstance(code, int) and code == 0
    Path(completion).write_text('passed' if passed else 'failed', encoding='ascii')
    return code


if __name__ == '__main__':
    raise SystemExit(main())
