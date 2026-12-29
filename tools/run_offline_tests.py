"""Run storage-owning unittest modules in separate processes.

main initializes its engine at import time. Reusing it after a module removes
its temporary database is not a supported test lifecycle.
"""
from pathlib import Path
import subprocess
import sys
import re
import json


if __name__ == '__main__':
    root = Path(__file__).resolve().parents[1]
    tests = sorted((root / 'tests').glob('test_*.py'))
    required = {'test_admissions.py', 'test_crm_lifecycle.py', 'test_manual_control.py',
                'test_manual_integration.py', 'test_p1_conversation.py',
                'test_p1_log_regressions.py', 'test_p1_persistence.py'}
    if not required.issubset({test.name for test in tests}):
        raise SystemExit('Validation incomplete: required test modules are missing')
    failures = []
    counts = {}
    for test in tests:
        result = subprocess.run(
            [sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-p', test.name],
            cwd=root, capture_output=True, text=True,
        )
        print(result.stdout, end='', flush=True)
        print(result.stderr, end='', file=sys.stderr, flush=True)
        match = re.search(r'Ran (\d+) tests? in ', result.stderr)
        counts[test.name] = int(match.group(1)) if match else 0
        if result.returncode or counts[test.name] == 0:
            failures.append(test.name)
    if failures:
        raise SystemExit('Failed modules: ' + ', '.join(failures))
    print('WHAPSBOT_OFFLINE_VALIDATION_PASSED ' + json.dumps({
        'tests': sum(counts.values()), 'modules': counts}), flush=True)
