#!/usr/bin/env python3
"""Prepare independent native auto-tool working directories; never run load."""
import argparse
import ast
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import shlex
import shutil
from urllib.parse import urlsplit
from tempfile import TemporaryDirectory

MODES = {'pure_p_no_prefix': '纯p', 'pure_p_prefix': '纯p',
         'pure_d': '纯D', 'e2e': 'E2E'}
BUNDLED_TOOL = Path(__file__).resolve().parents[1] / 'assets' / 'aisbench_auto_tools_prefix'
REQUIRED_FILES = ['aisbench_test.py', 'generate_dataset.py', 'data_picker.py',
                  'save_file.py', 'cal_prefix_hit_rate.py', 'default_api.py',
                  'config.py', 'GSM8K.jsonl']


def integer(value, name):
    if isinstance(value, bool) or not str(value).isdigit() or int(value) < 1:
        raise ValueError(f'{name} must be a positive integer')
    return int(value)


def length(value):
    match = re.fullmatch(r'(\d+)([kK]?)', str(value).strip())
    if not match:
        raise ValueError(f'Invalid token length: {value}')
    return integer(int(match[1]) * (1024 if match[2] else 1), 'length')


def number(value):
    try:
        value = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError('Invalid number') from error
    if not value.is_finite():
        raise ValueError('Number must be finite')
    return value


def ratio(value):
    text = str(value).strip()
    result = number(text[:-1]) / 100 if text.endswith('%') else number(text)
    if not 0 <= result <= 1:
        raise ValueError('repeat_rate must be between 0 and 1')
    return result


def fmt(value):
    return format(number(value), 'f').rstrip('0').rstrip('.') if '.' in format(number(value), 'f') else format(number(value), 'f')


def no_credentials(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower() in {'password', 'api_key', 'token', 'secret', 'private_key'} and item:
                raise ValueError(f'Do not save credential field {key}; use an external credential source')
            no_credentials(item)
    elif isinstance(value, list):
        for item in value:
            no_credentials(item)


def source_files(source):
    for name in REQUIRED_FILES:
        if not (source / name).is_file():
            raise ValueError(f'Missing auto tool resource: {name}')
    # Complete source resources, excluding previous generated artifacts.
    ignored = {'.git', '__pycache__', 'outputs', 'output', 'tmp', 'dataset', 'datasets'}
    for path in source.rglob('*'):
        rel = path.relative_to(source)
        if any(part in ignored for part in rel.parts) or not path.is_file():
            continue
        if path.suffix.lower() in {'.log', '.pyc', '.csv'} or path.name in {'picked_ids.txt', 'temp_api.py'}:
            continue
        if rel == Path('config.py'):
            continue  # Generate case configs from explicit inputs, never archive source credentials.
        yield path, rel


def disable_log_copy(text):
    tree = ast.parse(text)
    calls = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == 'save_result':
            calls = [x for x in ast.walk(node) if isinstance(x, ast.Expr)
                     and isinstance(x.value, ast.Call)
                     and isinstance(x.value.func, ast.Name)
                     and x.value.func.id == 'save_log']
    if len(calls) != 1:
        raise ValueError('Unsupported auto tool save_result/save_log structure: inspect and adapt the working copy first')
    node = calls[0]
    lines = text.splitlines(keepends=True)
    lines[node.lineno - 1:node.end_lineno] = [
        ' ' * node.col_offset + 'pass  # Native log stays in this case; no log-copy archive.\n']
    result = ''.join(lines)
    ast.parse(result)
    return result


def instrument_draft_acceptance(text):
    tree = ast.parse(text)
    calls = []
    for branch in ast.walk(tree):
        if not isinstance(branch, ast.If) or not isinstance(branch.test, ast.Name) or branch.test.id != 'prefix_test':
            continue
        for assignment, call in zip(branch.body, branch.body[1:]):
            if (isinstance(assignment, ast.Assign)
                    and ast.unparse(assignment.value) == 'generate_test_dataset(src_file_data, dst_dir)'
                    and isinstance(call, ast.Expr) and isinstance(call.value, ast.Call)
                    and ast.unparse(call.value.func) == 'subprocess.run'):
                calls.append(call)
    if len(calls) != 1:
        raise ValueError('Cannot locate the formal pure D invocation for MTP metrics in the working copy')
    call = calls[0]
    lines = text.splitlines(keepends=True)
    indent = ' ' * call.col_offset
    start = call.lineno - 1
    lines[start:call.end_lineno] = [
        indent + 'from mtp_acceptance import measure_draft_acceptance\n',
        indent + 'with measure_draft_acceptance(globals().get("D_POD_INFO", []), MODEL_NAME):\n',
        *('    ' + line for line in lines[start:call.end_lineno]),
    ]
    return ''.join(lines)


def adapt_native(text, adaptive, collect_draft_acceptance=False):
    text = disable_log_copy(text)
    if collect_draft_acceptance:
        text = instrument_draft_acceptance(text)
    key_line = '        tt = re.sub("api_key_for_replace", API_KEY, tt)'
    if key_line in text:
        text = text.replace(key_line, '''        key_expression = '__import__("os").environ.get("VLLM_BENCH_API_KEY", "")'
        tt = tt.replace('"api_key_for_replace"', key_expression)
        tt = tt.replace("'api_key_for_replace'", key_expression)''')
    elif adaptive:
        raise ValueError('Inspect the native API key template before using this tool with adaptive runs')
    if adaptive:
        run_call = 'subprocess.run(ais_bench_cmd, shell=True, check=True)'
        if run_call not in text:
            raise ValueError('Unsupported native AISBench execution; adapt exit propagation in the working copy')
        text = text.replace(run_call, '''subprocess.run('set -o pipefail; ' + ais_bench_cmd,
                           shell=True, executable='/bin/bash', check=True)''')
        start = '    if dataset_path_input == "none":'
        end = '    dst_dir = os.path.join(WORK_PATH, "ais_bench/datasets/gsm8k")'
        if text.count(start) != 1 or text.count(end) != 1:
            raise ValueError('Unsupported native dataset loading; adapt paired dataset reuse in the working copy')
        text = text.replace(start, '''    import json as dataset_json
    import os as dataset_os
    formal_data = dataset_os.environ.get("VLLM_BENCH_FORMAL_DATA")
    prefix_data = dataset_os.environ.get("VLLM_BENCH_PREFIX_DATA", "")
    if formal_data:
        if not dataset_os.path.isfile(formal_data) or (prefix_test and not dataset_os.path.isfile(prefix_data)):
            raise ValueError("Missing formal data or paired prefix data")
        src_file_data, src_file_prefix = formal_data, prefix_data
    elif dataset_path_input == "none":''')
        text = text.replace(end, '''    dataset_manifest = dataset_os.environ.get("VLLM_BENCH_DATASET_MANIFEST")
    if dataset_manifest:
        with open(dataset_manifest, "w", encoding="utf-8") as manifest:
            dataset_json.dump({"formal": src_file_data, "prefix": src_file_prefix}, manifest)

''' + end)
    compile(text, 'aisbench_test.py', 'exec')
    return text


def search_plan(task, root):
    settings = task['search']
    if not isinstance(settings, dict):
        raise ValueError('search must be an object')
    bounds = {'max_coarse_points': (13, 3, 13), 'max_halvings': (4, 0, 12),
              'max_p_midpoints': (5, 0, 12), 'max_d_midpoints': (3, 0, 12),
              'max_p_concurrency_midpoints': (3, 0, 12),
              'max_p_recommendation_neighbors': (1, 0, 1)}
    unknown = settings.keys() - (bounds.keys() | {'min_effective_rr'})
    if unknown:
        raise ValueError(f'Unknown search keys: {sorted(unknown)}')
    for key, (default, low, high) in bounds.items():
        value = number(settings.get(key, default))
        if value != int(value) or not low <= value <= high:
            raise ValueError(f'{key} must be an integer in [{low}, {high}]')
        settings[key] = int(value)
    if 'min_effective_rr' in settings:
        floor = number(settings['min_effective_rr'])
        if floor <= 0:
            raise ValueError('min_effective_rr must be positive when verified')
        settings['min_effective_rr'] = fmt(floor)
    if any(key in task for key in ('concurrency', 'data_num', 'data_num_rule', 'request_rate', 'rounds')):
        raise ValueError('Adaptive tasks derive concurrency and request counts, and use one search per scenario')
    if not task['modes'] or 'e2e' in task['modes'] or not task['scenarios']:
        raise ValueError('Adaptive tasks require at least one pure P/D mode and scenario')
    plan = []
    for mode in dict.fromkeys(task['modes']):
        for index, scenario in enumerate(task['scenarios'], 1):
            if 'data_num' in scenario:
                raise ValueError('Adaptive scenarios derive request counts from concurrency and the performance test mode')
            case_id = f's{index:03d}'
            kind = 'tpot' if mode == 'pure_d' else 'ttft'
            target = scenario.get(f'{kind}_ms')
            if target is not None:
                target = float(number(target))
                if not 0 < target < float('inf'):
                    raise ValueError(f'{case_id}/{mode}: invalid latency target')
            stat = scenario.get(f'{kind}_stat', 'Average')
            goal = scenario.get('tpot_goal', 'ceiling') if mode == 'pure_d' else 'ceiling'
            if stat not in {'Average', 'P90', 'P99'} or goal not in {'ceiling', 'closest'}:
                raise ValueError(f'{case_id}/{mode}: invalid latency statistic or goal')
            if target is None:
                if goal == 'closest':
                    raise ValueError(f'{case_id}/{mode}: closest requires a TPOT target')
                goal = 'unconstrained'
            unit = dict(case_id=case_id, mode=mode, scenario=scenario, kind=kind,
                        target_ms=target, stat=stat, goal=goal)
            if kind == 'ttft':
                unit['p_concurrency_search'] = True
            sample = build_search_case(task, root, unit, 'coarse', 1, 0)
            if kind == 'tpot' and sample['output_len'] < 2:
                raise ValueError(f'{case_id}/{mode}: TPOT requires at least two output tokens')
            unit.update({key: sample[key] for key in ('input_len', 'output_len', 'repeat_rate')})
            plan.append(unit)
    return plan


def build_search_case(task, root, unit, stage, concurrency, rate):
    point_task = {**task, 'modes': [unit['mode']], 'scenarios': [unit['scenario']],
                  'concurrency': [concurrency], 'request_rate': rate,
                  'data_num_rule': {'concurrency_multiplier': 4}, 'rounds': 1}
    prefix = Path('adaptive') / unit['case_id'] / unit['mode'] / stage
    case, = build_cases(point_task, root, prefix, adaptive=True)
    case['argv'].extend(['--test_type', 'stream'])
    case['command'] = shlex.join(case['argv'])
    case.update(search_id=unit['case_id'], stage=stage, target_ms=unit['target_ms'],
                latency_stat=unit['stat'], latency_kind=unit['kind'])
    return case


def decode_metrics_endpoints(endpoints):
    if not isinstance(endpoints, list):
        raise ValueError('D_POD_INFO must be a list of D worker host:port endpoints')
    checked = set()
    for endpoint in endpoints:
        if not isinstance(endpoint, str) or re.search(r'\s', endpoint):
            raise ValueError('D_POD_INFO entries must be D worker host:port endpoints')
        parsed = urlsplit('http://' + endpoint)
        if (not parsed.hostname or not parsed.port or parsed.username is not None
                or parsed.path or parsed.query or parsed.fragment):
            raise ValueError('D_POD_INFO entries must be D worker host:port endpoints')
        address = (parsed.hostname, parsed.port)
        if address in checked:
            raise ValueError('D_POD_INFO contains a duplicate endpoint')
        checked.add(address)
    return endpoints


def build_cases(task, root, relative_prefix=None, *, adaptive=False):
    modes = task['modes']
    if not modes or any(mode not in MODES for mode in modes):
        raise ValueError(f'modes must select from {list(MODES)}')
    if not task['scenarios'] or not task['concurrency']:
        raise ValueError('scenarios and concurrency must not be empty')
    cases, seen = [], set()
    rounds = integer(task.get('rounds', 1), 'rounds')
    for mode in modes:
        group = task.get('groups', {}).get(mode, {})
        config = {**task.get('config', {}), **group.get('config', {})}
        stable = config.get('DEFAULT_PERFORMANCE_TEST') == 'stable_stage'
        if adaptive and not stable:
            config['DEFAULT_PERFORMANCE_TEST'] = 'default_perf'
        decode_endpoints = config.pop('D_POD_INFO', [])
        if mode == 'pure_d':
            config['D_POD_INFO'] = decode_metrics_endpoints(decode_endpoints)
        for key in ['WORK_PATH', 'MODEL_NAME', 'MODEL_PATH', 'HOST_IP', 'HOST_PORT']:
            if not config.get(key):
                raise ValueError(f'{mode}: config.{key} is required')
        health = group.get('health_url', task.get('health_url'))
        if not health or not re.match(r'^https?://', health):
            raise ValueError(f'{mode}: actual health_url is required')
        dp = integer(group.get('dp', task.get('dp')), 'P dp')
        for scenario in task['scenarios']:
            inp = length(scenario['input_len'])
            out = 1 if mode.startswith('pure_p') else length(scenario['output_len'])
            rate = Decimal(0) if mode == 'pure_p_no_prefix' else Decimal(1) if mode == 'pure_d' else ratio(scenario['repeat_rate'])
            if mode == 'pure_p_prefix' and rate == 0:
                raise ValueError('pure_p_prefix requires repeat_rate > 0; use pure_p_no_prefix for zero reuse')
            rr = number(task.get('request_rate', 0))
            if rr < 0:
                raise ValueError('request_rate must be >= 0')
            prefix_num = integer(task.get('prefix_num', 1), 'prefix_num')
            seed = int(task.get('seed', 1024))
            for cc_input in task['concurrency']:
                cc = integer(cc_input, 'concurrency')
                if stable:
                    total = cc * 10
                    count_policy = 'concurrency_x10'
                elif 'data_num' in scenario:
                    total = integer(scenario['data_num'], 'data_num')
                    count_policy = f'fixed_{total}'
                else:
                    if ('data_num' in task) == ('data_num_rule' in task):
                        raise ValueError('Provide exactly one of data_num or data_num_rule')
                    total = integer(task['data_num'], 'data_num') if 'data_num' in task else cc * integer(task['data_num_rule']['concurrency_multiplier'], 'multiplier')
                    count_policy = f'fixed_{total}' if 'data_num' in task else f'concurrency_x{integer(task["data_num_rule"]["concurrency_multiplier"], "multiplier")}'
                for iteration in range(1, rounds + 1):
                    ident = (mode, inp, out, fmt(rate), cc, total, fmt(rr), iteration)
                    if ident in seen:
                        continue
                    seen.add(ident)
                    label = f'c{cc:03d}_n{total}_rr{fmt(rr)}' + (f'_r{iteration:02d}' if rounds > 1 else '')
                    relative = Path(MODES[mode]) / f'in{inp}_out{out}' / f'prefix{fmt(rate * 100)}' / label
                    if relative_prefix is not None:
                        relative = relative_prefix / relative
                    cwd = root / 'result' / relative
                    dataset = root / 'dataset' / relative
                    case_config = {**config, 'DATASET_PATH': str(dataset), 'OUTPUT_DIR': str(cwd / 'outputs' / 'default')}
                    case_config.setdefault('URL', '')
                    case_config.setdefault('POD_INFO', [])
                    case_config.setdefault('DEFAULT_PERFORMANCE_TEST', 'default_perf')
                    dataset_type = 'normal' if mode == 'pure_p_no_prefix' or (mode == 'e2e' and rate == 0) else 'prefix_cache'
                    argv = ['python3', 'aisbench_test.py', '--input_len', str(inp), '--output_len', str(out),
                            '--data_num', str(total), '--request_rate', fmt(rr), '--concurrency', str(cc),
                            '--seed', str(seed), '--dataset_type', dataset_type, '--repeat_rate', '1.0' if mode == 'pure_d' else fmt(rate),
                            '--prefix_num', str(prefix_num), '--dp', str(dp)]
                    npu_num = group.get('npu_num', task.get('npu_num'))
                    if npu_num is not None:
                        argv.extend(['--npu_num', str(integer(npu_num, 'npu_num'))])
                    warmup = mode in {'pure_d', 'pure_p_prefix'} or (mode == 'e2e' and rate > 0)
                    if warmup:
                        argv.append('--prefix_test')
                    cases.append(dict(id=relative.as_posix(), mode=mode, input_len=inp, output_len=out,
                                      repeat_rate=float(rate), concurrency=cc, data_num=total, request_rate=float(rr),
                                      request_count_policy=count_policy,
                                      round=iteration, dp=dp, prefix_test=warmup, cwd=str(cwd),
                                      log=str(cwd / 'aisbench.log'), config=case_config, argv=argv,
                                      command=shlex.join(argv), health_url=health, status='pending'))
    return cases


def materialize_case(root, case):
    cwd = Path(case['cwd'])
    if cwd.is_dir():
        return
    config = ['import os\n', 'API_KEY = os.environ.get("VLLM_BENCH_API_KEY", "")\n']
    for key, value in case['config'].items():
        if not key.isidentifier() or key.startswith('__'):
            raise ValueError(f'Invalid config key: {key}')
        if key != 'API_KEY':
            config.append(f'{key} = {value!r}\n')
    cwd.parent.mkdir(parents=True, exist_ok=True)
    Path(case['config']['DATASET_PATH']).mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=cwd.parent, prefix='.prepare-') as temporary:
        staged = Path(temporary) / 'case'
        shutil.copytree(root / 'auto_tool', staged)
        (staged / 'config.py').write_text(''.join(config), encoding='utf-8')
        staged.rename(cwd)


def prepare(task_path, source, root):
    task = json.loads(task_path.read_text(encoding='utf-8-sig'))
    no_credentials(task)
    if root.exists():
        raise ValueError(f'Run directory already exists: {root}')
    source = source.resolve()
    root = root.resolve()
    if source == root or source in root.parents:
        raise ValueError('Run directory must not be inside tool-source')
    files = list(source_files(source))
    rate = number(task.get('request_rate', 0))
    if rate < 0:
        raise ValueError('request_rate must be >= 0')
    adaptive = 'search' in task or (
        'concurrency' not in task and 'e2e' not in task['modes'] and rate == 0
    )
    if adaptive:
        task.setdefault('search', {})
        if rate == 0:
            task.pop('request_rate', None)
        api_template = (source / 'default_api.py').read_text(encoding='utf-8-sig')
        if '"api_key_for_replace"' not in api_template and "'api_key_for_replace'" not in api_template:
            raise ValueError('Unsupported API key placeholder; inspect the working template before adaptive use')
    decode_config = {**task.get('config', {}), **task.get('groups', {}).get('pure_d', {}).get('config', {})}
    collect_draft_acceptance = 'pure_d' in task['modes'] and bool(decode_config.get('D_POD_INFO'))
    patched = adapt_native((source / 'aisbench_test.py').read_text(encoding='utf-8-sig'),
                           adaptive, collect_draft_acceptance)
    if adaptive:
        task['search_plan'] = search_plan(task, root)
        cases = []
    else:
        if 'concurrency' not in task:
            raise ValueError('Fixed matrix requires a concurrency list for E2E or a positive request_rate')
        cases = build_cases(task, root)
    for name in ['source_scripts', 'auto_tool', 'dataset', 'result']:
        (root / name).mkdir(parents=True, exist_ok=True)
    for folder in ['vllm', 'logs']:
        for name in MODES.values():
            (root / folder / name).mkdir(parents=True, exist_ok=True)
    for original, rel in files:
        destination = root / 'auto_tool' / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(original, destination)
    (root / 'auto_tool' / 'aisbench_test.py').write_text(patched, encoding='utf-8')
    if collect_draft_acceptance:
        shutil.copy2(Path(__file__).with_name('mtp_acceptance.py'), root / 'auto_tool' / 'mtp_acceptance.py')
    for case in cases:
        materialize_case(root, case)
    task['cases'] = cases
    task['compatibility_patches'] = ['Disable save_result -> save_log archive; preserve native log and details']
    if collect_draft_acceptance:
        task['compatibility_patches'].append('Sample MTP counters around the formal pure D invocation')
    if adaptive:
        task['compatibility_patches'] += [
            'Preserve AISBench pipeline exit status with Bash pipefail',
            'Read paired data via runtime paths and emit dataset manifest',
            'Resolve API key at runtime without writing its value to generated config or logs',
        ]
    (root / 'task.json').write_text(json.dumps(task, ensure_ascii=False, indent=2), encoding='utf-8')
    scripts = ['run_matrix.py', 'plot_results.py']
    if adaptive:
        scripts += ['prepare_run.py', 'run_search.py', 'summarize_cases.py']
    for name in scripts:
        shutil.copy2(Path(__file__).with_name(name), root / name)
    if adaptive:
        print(f'Prepared {len(task["search_plan"])} adaptive scenarios.')
    return root, len(cases)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task', required=True, type=Path)
    parser.add_argument('--tool-source', type=Path, default=BUNDLED_TOOL,
                        help='Optional override; defaults to the complete bundled offline auto tool')
    parser.add_argument('--run-dir', required=True, type=Path)
    args = parser.parse_args()
    try:
        root, count = prepare(args.task, args.tool_source, args.run_dir)
    except (ValueError, KeyError, OSError) as error:
        parser.exit(2, f'{error}\n')
    print(f'Prepared {count} cases: {root / "task.json"}. No service or benchmark started.')
