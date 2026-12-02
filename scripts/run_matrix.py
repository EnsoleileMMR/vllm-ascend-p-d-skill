#!/usr/bin/env python3
"""Execute a prepared fixed matrix against an already-ready service."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import urllib.request


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def save(path, task):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(task, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def healthy(url):
    request = urllib.request.Request(url)
    if os.environ.get('VLLM_BENCH_API_KEY'):
        request.add_header('Authorization', 'Bearer ' + os.environ['VLLM_BENCH_API_KEY'])
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as response:
            return 200 <= response.status < 300
    except Exception:
        return False


@contextmanager
def exclusive(paths):
    owned = []
    try:
        for path in sorted({Path(path).resolve() for path in paths}):
            try:
                fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError as error:
                raise ValueError(f'Active or stale benchmark lock: {path}') from error
            owned.append(path)
            with os.fdopen(fd, 'w') as stream:
                stream.write(f'pid={os.getpid()}\n')
        yield
    finally:
        for path in reversed(owned):
            path.unlink(missing_ok=True)


def execute_case(case, persist, environment=None):
    """Run one case and persist process state. Return 3 on loss of service."""
    if Path(case['log']).exists():
        raise ValueError(f'Refusing to clear existing native log: {case["log"]}; create a new run/round')
    if not healthy(case['health_url']):
        case.update(status='blocked_service_unavailable', recorded_at=timestamp())
        persist()
        return 3
    case.update(status='running', started_at=timestamp())
    persist()
    print(f'Running {case["id"]}: {case["command"]}', flush=True)
    try:
        result = subprocess.run(case['argv'], cwd=case['cwd'], env=environment)
        case.update(status='completed' if result.returncode == 0 else 'process_failed',
                    exit_code=result.returncode, finished_at=timestamp())
    except KeyboardInterrupt:
        case.update(status='interrupted', finished_at=timestamp())
        persist()
        return 130
    except OSError as error:
        case.update(status='process_failed', error=str(error), finished_at=timestamp())
    persist()
    return 0 if healthy(case['health_url']) else 3


def install_locks(cases):
    return [Path(case['config']['WORK_PATH']) / '.vllm_pd_aisbench.lock' for case in cases]


def run(root, mode):
    task_path = root / 'task.json'
    with exclusive([root / '.task.lock']):
        task = json.loads(task_path.read_text(encoding='utf-8'))
        if 'search_plan' in task:
            raise ValueError('Adaptive task: use run_search.py')
        cases = [case for case in task['cases'] if case['mode'] == mode]
        if not cases:
            raise ValueError(f'No cases for mode {mode}')
        def persist():
            save(task_path, task)
        with exclusive(install_locks(cases)):
            for case in cases:
                if case['status'] == 'completed':
                    continue
                code = execute_case(case, persist)
                if code:
                    if code == 3:
                        task['stop_reason'] = f'Service unavailable at {case["id"]}'
                        persist()
                    return code
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', type=Path, required=True)
    parser.add_argument('--mode', required=True, choices=['pure_p_no_prefix', 'pure_p_prefix', 'pure_d', 'e2e'])
    args = parser.parse_args()
    try:
        code = run(args.run_dir.resolve(), args.mode)
    except (ValueError, KeyError, OSError) as error:
        parser.exit(2, f'{error}\n')
    raise SystemExit(code)
