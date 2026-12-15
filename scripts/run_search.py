#!/usr/bin/env python3
"""Adaptive pure P/D benchmarks against an already-ready service group."""
import argparse
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path

from plot_results import STATS, case_metrics
from prepare_run import MODES, build_search_case, fmt, materialize_case
from run_matrix import execute_case, exclusive, install_locks, save

PLATEAU_SPREAD = Decimal('0.05')
PREFILL_QPS_RATIO = Decimal('0.95')
RATE_RESOLUTION = Decimal('0.05')
RATE_QUANTUM = Decimal('0.000000000001')


class RunStopped(Exception):
    def __init__(self, code, case_id):
        self.code = code
        self.case_id = case_id


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def read_datasets(case):
    manifest = Path(case['cwd']) / 'dataset_manifest.json'
    if not manifest.is_file():
        return {}
    data = json.loads(manifest.read_text(encoding='utf-8'))
    datasets = {}
    for kind in ('formal', 'prefix') if case['prefix_test'] else ('formal',):
        value = data.get(kind)
        if not value:
            continue
        path = Path(value).resolve()
        allowed = Path(case['config']['DATASET_PATH']).resolve()
        if path.is_relative_to(allowed) and path.is_file():
            datasets[kind] = {'path': str(path), 'sha256': sha256(path)}
    return datasets


def same_datasets(source):
    datasets = source.get('datasets', {})
    for kind in ('formal', 'prefix') if source['prefix_test'] else ('formal',):
        item = datasets.get(kind)
        if item is None or not Path(item['path']).is_file() or sha256(Path(item['path'])) != item['sha256']:
            raise ValueError(f'Missing or changed {kind} data from {source["id"]}')
    return datasets


def evaluate(case):
    metrics = case_metrics(case) if Path(case['log']).is_file() else {}
    case['metrics'] = metrics
    samples = metrics.get(f'{case["latency_kind"]}_samples')
    if samples is not None:
        metrics['latency_samples'] = samples
    stat = STATS[case['latency_stat']]
    latency = metrics.get(f'{case["latency_kind"]}_{stat}_ms')
    throughput_key = 'output_token_throughput' if case['mode'] == 'pure_d' else 'qps'
    throughput = metrics.get(throughput_key)
    if latency is not None:
        case['observed_latency_ms'] = latency
    requests = case['data_num']
    total = metrics.get('total_requests')
    stable = case.get('config', {}).get('DEFAULT_PERFORMANCE_TEST') == 'stable_stage'
    # The stable table counts only requests inside the measured steady-state window.
    valid_total = 0 < total <= requests if stable and total is not None else total == requests
    output = case['output_len']
    if case['status'] != 'completed':
        reason = 'process_failed'
    elif latency is None or latency < 0 or throughput is None or throughput <= 0:
        reason = 'missing_or_invalid_formal_metric'
    elif not valid_total or (metrics.get('success_requests'), metrics.get('failed_requests')) != (total, 0):
        reason = 'request_counts_incomplete_or_failed'
    elif any(metrics.get(key, output) != output for key in ('output_tokens_min', 'output_tokens_max')) or (
            metrics.get('output_tokens_avg') != output):
        reason = 'output_length_unverified_or_mismatched'
    else:
        target = case['target_ms']
        case.update(measurement_status='valid', latency_pass=None if target is None else latency <= target)
        if case['request_rate'] > 0 and 'qps' in metrics:
            case['rr_qps_gap'] = (case['request_rate'] - metrics['qps']) / case['request_rate']
        return
    case.update(measurement_status=reason, latency_pass=None)


def valid(point):
    return point['measurement_status'] == 'valid'


def best(points, metric):
    return max(points, key=lambda point: (point['metrics'][metric],
                                          -point['observed_latency_ms'], -point['concurrency']), default=None)


def plateau(points, metric):
    window = points[-3:]
    if len(window) < 3 or not all(map(valid, window)):
        return []
    values = [Decimal(str(point['metrics'][metric])) for point in window]
    if (max(values) - min(values)) / min(values) <= PLATEAU_SPREAD:
        return [point['concurrency'] for point in window]
    return []


def brief(point):
    if point is None:
        return None
    return {key: point[key] for key in (
        'id', 'stage', 'input_len', 'output_len', 'repeat_rate', 'concurrency', 'data_num',
        'request_rate', 'observed_latency_ms', 'latency_pass', 'metrics'
    )} | {'log_path': point['log'], 'rr_qps_gap': point.get('rr_qps_gap')}


def fixed_rate_search(measure, mark, peak, base, settings):
    start = Decimal(str(peak['metrics']['qps']))
    floor = Decimal(settings['min_effective_rr'])
    initial = {'request_rate': float(start), 'concurrency': base['concurrency'],
               'data_num': base['data_num'], 'dataset_source': base['id']}
    if start < floor:
        return initial, [], 'initial_rate_below_effective_floor', None
    points = []

    def sample(rate):
        point = measure('rate', base['concurrency'], rate, source=base)
        points.append(point)
        return point

    high = start
    point = sample(high)
    if not valid(point):
        mark(point, 'invalid_rate_point')
        return initial, points, 'invalid_rate_point', None
    if point['latency_pass']:
        mark(point, 'initial_rate_passed')
        return initial, points, 'initial_rate_passed', None

    for _ in range(settings['max_halvings']):
        trial = max((high / 2).quantize(RATE_QUANTUM), floor)
        if trial >= high:
            break
        mark(point, 'halve_rate')
        point = sample(trial)
        if not valid(point):
            mark(point, 'invalid_rate_point')
            return initial, points, 'invalid_rate_point', None
        if point['latency_pass']:
            low = trial
            break
        high = trial
    if not point['latency_pass']:
        reason = 'effective_rate_floor' if high <= floor else 'halving_budget'
        mark(point, reason)
        return initial, points, reason, None

    reason = 'midpoint_budget'
    for _ in range(settings['max_p_midpoints']):
        if (high - low) / low <= RATE_RESOLUTION:
            reason = 'rate_interval_within_5_percent'
            break
        middle = ((low + high) / 2).quantize(RATE_QUANTUM)
        if not low < middle < high:
            reason = 'rate_precision_limit'
            break
        mark(point, 'sample_rate_midpoint')
        point = sample(middle)
        if not valid(point):
            reason = 'invalid_rate_point'
            break
        if point['latency_pass']:
            low = middle
        else:
            high = middle
    if reason == 'midpoint_budget' and (high - low) / low <= RATE_RESOLUTION:
        reason = 'rate_interval_within_5_percent'
    mark(point, reason)
    return initial, points, reason, {'passing_rr': float(low), 'over_target_rr': float(high)}


def decode_midpoint(points, target, goal):
    measured = {point['concurrency'] for point in points}
    ordered = sorted((point for point in points if valid(point)), key=lambda point: point['concurrency'])
    throughput = 'output_token_throughput'
    selected = best((point for point in ordered if point['latency_pass']), throughput)
    if goal == 'ceiling' and selected is None:
        return None

    candidates = []
    for left, right in zip(ordered, ordered[1:]):
        middle = (left['concurrency'] + right['concurrency']) // 2
        if middle in measured or right['concurrency'] - left['concurrency'] < 2:
            continue
        if goal == 'closest':
            low, high = sorted((left['observed_latency_ms'], right['observed_latency_ms']))
            priority = (0 if low <= target <= high else 1, min(abs(low - target), abs(high - target)))
        else:
            if left['latency_pass'] == right['latency_pass']:
                continue
            over = right if left['latency_pass'] else left
            output = over['metrics'][throughput]
            if output <= selected['metrics'][throughput]:
                continue
            priority = (-output,)
        candidates.append((priority, middle))
    return min(candidates)[1] if candidates else None


def prefill_qps_target(peak):
    return Decimal(str(peak['metrics']['qps'])) * PREFILL_QPS_RATIO


def recommend_prefill(points, target_qps):
    candidates = [point for point in points if Decimal(str(point['metrics']['qps'])) >= target_qps]
    lowest = min(Decimal(str(point['observed_latency_ms'])) for point in candidates)
    eligible = [point for point in candidates
                if (latency := Decimal(str(point['observed_latency_ms']))) == lowest
                or latency < lowest * Decimal('1.05')]
    return best(eligible, 'qps')


def pick_prefill(points):
    peak = best(points, 'qps')
    if peak is None:
        return None, None, None
    target_qps_90 = Decimal(str(peak['metrics']['qps'])) * Decimal('0.90')
    return (peak, recommend_prefill(points, target_qps_90),
            recommend_prefill(points, prefill_qps_target(peak)))


def refine_prefill_qps(measured, tested, budget, measure, mark):
    count = 0
    while True:
        target_qps = prefill_qps_target(best(measured, 'qps'))
        high = min(point['concurrency'] for point in measured
                   if Decimal(str(point['metrics']['qps'])) >= target_qps)
        low = max((point['concurrency'] for point in measured if point['concurrency'] < high),
                  default=None)
        if high == 1:
            return count, 'minimum_concurrency_meets_qps_target'
        if low is None:
            return count, 'no_valid_lower_qps_bound'
        if high - low == 1:
            return count, 'adjacent_qps_concurrency_bounds'
        choices = [value for value in range(low + 1, high) if value not in tested]
        if not choices:
            return count, 'no_unmeasured_midpoint'
        if count == budget:
            return count, 'midpoint_budget'
        middle = (low + high) // 2
        concurrency = min(choices, key=lambda value: (abs(value - middle), value))
        point = measure('refine', concurrency, 0)
        mark(point, 'prefill_qps_midpoint')
        tested.add(concurrency)
        count += 1
        if valid(point):
            measured.append(point)


def search_prefill(coarse, measured, first_over, result, settings, measure, mark):
    capped = result['target_ms'] is not None
    passing = [point for point in measured if point['latency_pass']] if capped else measured
    peak = best(passing, 'qps')
    low = max((point['concurrency'] for point in passing), default=None)
    high = first_over['concurrency'] if first_over else None
    tested = {point['concurrency'] for point in coarse}
    budget = settings['max_p_concurrency_midpoints']
    count = 0
    reason = result['coarse_stop']
    if not capped and peak and budget:
        count, reason = refine_prefill_qps(measured, tested, budget, measure, mark)
    elif first_over and not peak:
        reason = 'no_passing_point'
    elif first_over:
        upper_qps = Decimal(str(first_over['metrics']['qps']))
        best_qps = Decimal(str(peak['metrics']['qps']))
        if upper_qps <= best_qps * (1 + PLATEAU_SPREAD):
            reason = 'insufficient_qps_gain'
        else:
            reason = 'midpoint_budget'
            for _ in range(budget):
                middle = (low + high) // 2
                choices = [value for value in range(low + 1, high) if value not in tested]
                if not choices:
                    break
                concurrency = min(choices, key=lambda value: (abs(value - middle), value))
                point = measure('refine', concurrency, 0)
                mark(point, 'prefill_concurrency_midpoint')
                tested.add(concurrency)
                count += 1
                if valid(point):
                    measured.append(point)
                    if point['latency_pass']:
                        passing.append(point)
                        low = concurrency
                    else:
                        high = concurrency
            if high - low <= 1:
                reason = 'adjacent_concurrency_bounds'
            elif all(value in tested for value in range(low + 1, high)):
                reason = 'no_unmeasured_midpoint'

    peak, recommended_90, recommended_95 = pick_prefill(passing)
    neighbor = None
    if recommended_90 and settings.get('max_p_recommendation_neighbors', 0):
        tested.update(point['concurrency'] for point in measured)
        # Keep invalid bisection points in the tested set as well.
        lower, upper = recommended_90['concurrency'], recommended_95['concurrency']
        concurrency = next((value for value in range(lower + 1, upper) if value not in tested), None)
        if concurrency is not None:
            neighbor = measure('refine', concurrency, 0)
            mark(neighbor, 'prefill_recommendation_neighbor')
            if valid(neighbor):
                measured.append(neighbor)
                if capped and neighbor['latency_pass']:
                    passing.append(neighbor)
                peak, recommended_90, recommended_95 = pick_prefill(passing)
    return result | {
        'p_concurrency_search': True,
        'peak': brief(peak), 'selected': brief(recommended_90),
        'recommended_90': brief(recommended_90), 'recommended_95': brief(recommended_95),
        'min_latency': brief(min(measured, key=lambda p: p['observed_latency_ms'], default=None)),
        'passing_concurrency_bound': low if capped else None,
        'over_target_concurrency_bound': high,
        'qps_target': float(prefill_qps_target(peak)) if not capped and peak else None,
        'refine_count': count, 'recommendation_neighbor': brief(neighbor), 'selection_stop': reason,
        'outcome': 'selected' if peak else 'no_passing_point' if measured else 'no_valid_points',
    }


def search(unit, settings, measure, mark):
    is_decode = unit['mode'] == 'pure_d'
    metric = 'output_token_throughput' if is_decode else 'qps'
    coarse = []
    first_over = None
    span = []
    reason = 'coarse_point_budget'
    max_coarse_points = unit.get('max_coarse_points', settings['max_coarse_points'])
    for index in range(max_coarse_points):
        point = measure('coarse', 2 ** index, 0)
        coarse.append(point)
        if not is_decode and valid(point) and point['latency_pass'] is False:
            first_over = point
            reason = 'first_ttft_over_target'
            break
        span = plateau(coarse, metric)
        if span:
            reason = 'throughput_plateau'
            break
        if index + 1 < max_coarse_points:
            mark(point, 'double_concurrency')
    mark(coarse[-1], reason)
    result = {key: unit[key] for key in ('case_id', 'mode', 'target_ms', 'stat', 'goal')}
    result.update({key: coarse[0][key] for key in ('input_len', 'output_len', 'repeat_rate')})
    if len(coarse) >= 2 and valid(coarse[-1]) and valid(coarse[-2]):
        last, previous = (point['metrics'][metric] for point in (coarse[-1], coarse[-2]))
        result['last_coarse_throughput_change'] = (last - previous) / previous
    result.update(coarse_stop=reason, plateau=span, coarse_count=len(coarse),
                  highest_tested_concurrency=coarse[-1]['concurrency'], first_over=brief(first_over))
    measured = [point for point in coarse if valid(point)]
    if unit.get('p_concurrency_search'):
        return search_prefill(coarse, measured, first_over, result, settings, measure, mark)

    passing = best((point for point in measured if point['latency_pass']), metric)
    if not measured:
        return result | {'selected': None, 'selection_stop': 'no_valid_points', 'outcome': 'no_valid_points'}

    if unit['goal'] == 'unconstrained':
        peak = best(measured, metric)
        return result | {'selected': brief(peak), 'peak': brief(peak),
                         'selection_stop': reason, 'outcome': 'selected'}

    if is_decode:
        added = []
        for _ in range(settings['max_d_midpoints']):
            midpoint = decode_midpoint(coarse + added, unit['target_ms'], unit['goal'])
            if midpoint is None:
                break
            point = measure('refine', midpoint, 0)
            mark(point, 'decode_midpoint')
            added.append(point)
        measured += [point for point in added if valid(point)]
        low_latency = min(measured, key=lambda point: point['observed_latency_ms'])
        if unit['goal'] == 'closest':
            selected = min(measured, key=lambda point: (abs(point['observed_latency_ms'] - unit['target_ms']),
                                                        -point['metrics'][metric], point['concurrency']))
            result['target_difference_ms'] = selected['observed_latency_ms'] - unit['target_ms']
        else:
            selected = best((point for point in measured if point['latency_pass']), metric)
        reason = 'midpoint_budget' if len(added) == settings['max_d_midpoints'] else 'no_useful_midpoint'
        return result | {'selected': brief(selected), 'min_latency': brief(low_latency),
                         'refine_count': len(added), 'selection_stop': reason,
                         'outcome': 'selected' if selected else 'no_passing_point'}

    peak = best(measured, metric)
    low_latency = min(measured, key=lambda point: point['observed_latency_ms'])
    if first_over is not None and first_over['concurrency'] == 1:
        return result | {
            'coarse_selected': None, 'peak': brief(peak), 'min_latency': brief(low_latency),
            'rate_min_latency': None, 'selected': None,
            'rate_initial': None, 'rate_bracket': None, 'rate_count': 0,
            'selection_stop': 'rate_skipped_concurrency_one',
            'outcome': 'rate_skipped_concurrency_one',
        }

    initial, rate_points, stop, bracket = fixed_rate_search(measure, mark, peak, first_over or peak, settings)
    rate_valid = [point for point in rate_points if valid(point)]
    selected = best((point for point in rate_valid if point['latency_pass']), metric)
    rate_low_latency = min(rate_valid, key=lambda point: point['observed_latency_ms'], default=None)
    return result | {'coarse_selected': brief(passing), 'peak': brief(peak), 'min_latency': brief(low_latency),
                     'rate_min_latency': brief(rate_low_latency), 'selected': brief(selected),
                     'rate_initial': initial, 'rate_bracket': bracket, 'rate_count': len(rate_points),
                     'selection_stop': stop, 'outcome': 'selected' if selected else
                     ('rate_not_supported' if stop == 'initial_rate_below_effective_floor'
                      else 'no_passing_rate_point')}


def run(root, mode):
    task_path = root / 'task.json'
    with exclusive([root / '.task.lock']):
        task = json.loads(task_path.read_text(encoding='utf-8'))
        units = [unit for unit in task.get('search_plan', []) if unit['mode'] == mode]
        if not units:
            raise ValueError(f'No adaptive scenarios for mode {mode}')
        cases = {case['id']: case for case in task['cases']}
        locks = install_locks([build_search_case(task, root, unit, 'coarse', 1, 0) for unit in units])
        decisions = task.setdefault('search_results', {})

        def persist():
            save(task_path, task)

        def mark(case, decision):
            if case.get('decision') != decision:
                case['decision'] = decision
                persist()

        def measure(unit, stage, concurrency, rate, source=None):
            proposed = build_search_case(task, root, unit, stage, concurrency, fmt(rate))
            case = cases.get(proposed['id'])
            if case is None:
                case = proposed
                task['cases'].append(case)
                cases[case['id']] = case
                persist()
            if 'measurement_status' in case:
                return case
            if case['status'] not in {'completed', 'process_failed'}:
                materialize_case(root, case)
                environment = {key: value for key, value in os.environ.items()
                               if key not in {'VLLM_BENCH_FORMAL_DATA', 'VLLM_BENCH_PREFIX_DATA',
                                              'VLLM_BENCH_DATASET_MANIFEST'}}
                if source:
                    case['datasets'] = same_datasets(source)
                    environment['VLLM_BENCH_FORMAL_DATA'] = case['datasets']['formal']['path']
                    if case['prefix_test']:
                        environment['VLLM_BENCH_PREFIX_DATA'] = case['datasets']['prefix']['path']
                environment['VLLM_BENCH_DATASET_MANIFEST'] = str(Path(case['cwd']) / 'dataset_manifest.json')
                code = execute_case(case, persist, environment)
                if code:
                    raise RunStopped(code, case['id'])
            evaluate(case)
            if not source and valid(case):
                case['datasets'] = read_datasets(case)
            persist()
            return case

        with exclusive(locks):
            for unit in units:
                key = f'{unit["case_id"]}/{mode}'
                if key in decisions:
                    continue
                try:
                    decisions[key] = search(unit, task['search'],
                                            lambda stage, c, rr, source=None: measure(unit, stage, c, rr, source),
                                            mark)
                except RunStopped as stopped:
                    stop = {'mode': mode, 'case': stopped.case_id, 'exit_code': stopped.code}
                    task['stop_reason'] = stop
                    task.setdefault('stop_history', []).append(stop)
                    persist()
                    return stopped.code
                persist()
                outcome = decisions[key]
                print(f'{key}: {outcome["coarse_stop"]}, {outcome["selection_stop"]}', flush=True)
            stop = task.get('stop_reason')
            if isinstance(stop, dict) and stop.get('mode') == mode:
                task.pop('stop_reason')
                persist()
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', required=True, type=Path)
    parser.add_argument('--mode', required=True, choices=[mode for mode in MODES if mode != 'e2e'])
    args = parser.parse_args()
    try:
        code = run(args.run_dir.resolve(), args.mode)
    except (ValueError, KeyError, OSError, ArithmeticError) as error:
        parser.exit(2, f'{error}\n')
    raise SystemExit(code)
