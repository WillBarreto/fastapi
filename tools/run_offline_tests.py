"""Run storage-owning unittest modules in separate processes.

main initializes its engine at import time. Reusing it after a module removes
its temporary database is not a supported test lifecycle.
"""
from pathlib import Path
import subprocess
import sys


if __name__ == '__main__':
    root = Path(__file__).resolve().parents[1]
    failures = []
    for test in sorted((root / 'tests').glob('test_*.py')):
        result = subprocess.run(
            [sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-p', test.name],
            cwd=root,
        )
        if result.returncode:
            failures.append(test.name)
    if failures:
        raise SystemExit('Failed modules: ' + ', '.join(failures))
