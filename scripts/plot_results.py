#!/usr/bin/env python3
"""Read formal native aisbench tables, write Average/common metrics and plots."""
import argparse
import csv
from collections import defaultdict
import math
import json
from pathlib import Path
import re

PERFORMANCE = {'E2EL': 'e2el_avg_ms', 'TTFT': 'ttft_avg_ms',
               'TPOT': 'tpot_avg_ms', 'ITL': 'itl_avg_ms'}
COMMON = {'Total Requests': 'total_requests', 'Concurrency': 'system_concurrency',
          'Request Throughput': 'qps', 'Output Token Throughput': 'output_token_throughput',
          'Total Token Throughput': 'total_token_throughput',
          'Benchmark Duration': 'benchmark_duration_ms', 'Success Requests': 'success_requests',
          'Failed Requests': 'failed_requests', 'Max Concurrency': 'reported_max_concurrency',
          'Total Generated Tokens': 'total_output_tokens', 'Total Output Tokens': 'total_output_tokens',
          'Total Input Tokens': 'total_input_tokens', 'Actual Request Sending Rate': 'actual_send_rps'}
METADATA = ['mode', 'input_len', 'output_len', 'repeat_rate', 'set_concurrency',
            'set_data_num', 'request_count_policy', 'request_rate', 'round', 'execution_status', 'log_path']
STATS = {'Average': 'avg', 'P90': 'p90', 'P99': 'p99'}
CACHE_FIELDS = [
    'prefill_hbm_hits', 'prefill_hbm_queries', 'prefill_hbm_hit_rate',
    'prefill_external_hits', 'prefill_external_queries', 'prefill_external_hit_rate',
]
MTP_FIELDS = ['mtp_accepted_tokens', 'mtp_draft_tokens', 'mtp_draft_acceptance_rate']
FIELDS = (METADATA + list(PERFORMANCE.values()) + list(dict.fromkeys(COMMON.values()))
          + [f'{name}_{stat}_ms' for name in ('ttft', 'tpot') for stat in ('p90', 'p99')]
          + ['ttft_samples', 'tpot_samples', 'latency_samples', 'input_tokens_avg', 'input_tokens_min', 'input_tokens_max',
             'output_tokens_avg', 'output_tokens_min', 'output_tokens_max',
             'search_id', 'stage', 'latency_stat', 'target_ms', 'observed_latency_ms',
             'latency_pass', 'measurement_status', 'decision', 'rr_qps_gap',
             'formal_data_sha256', 'prefix_data_sha256'])
HIDDEN_CSV_FIELDS = {
    'request_count_policy', 'round', 'actual_send_rps', 'stage', 'latency_stat',
    'decision', 'rr_qps_gap', 'formal_data_sha256', 'prefix_data_sha256',
    'ttft_samples', 'tpot_samples', 'latency_samples',
    'input_tokens_avg', 'input_tokens_min', 'input_tokens_max',
    'output_tokens_avg', 'output_tokens_min', 'output_tokens_max',
}
LABELS = {'e2el_avg_ms': 'E2EL Average (ms)', 'ttft_avg_ms': 'TTFT Average (ms)',
          'tpot_avg_ms': 'TPOT Average (ms)', 'itl_avg_ms': 'ITL Average (ms)',
          'qps': 'Request Throughput (req/s)',
          'output_token_throughput': 'Output Token Throughput (token/s)',
          'total_token_throughput': 'Total Token Throughput (token/s)'}
CSV_HEADERS = {
    **{key: name for name, key in COMMON.items()},
    **LABELS,
    'input_len': 'input_tokens', 'output_len': 'output_tokens',
    'repeat_rate': 'repeat rate', 'set_concurrency': 'set concurrency',
    'set_data_num': 'set requests', 'request_rate': 'request rate',
    'benchmark_duration_ms': 'Benchmark Duration (ms)',
    **{f'{name.lower()}_{stat.lower()}_ms': f'{name} {stat} (ms)'
       for name in ('TTFT', 'TPOT') for stat in ('P90', 'P99')},
    'ttft_samples': 'TTFT N', 'tpot_samples': 'TPOT N', 'latency_samples': 'Latency Samples',
    **{f'{key}_tokens_{stat}': f'{key.title()}Tokens {label}'
       for key in ('input', 'output') for stat, label in
       (('avg', 'Average'), ('min', 'Min'), ('max', 'Max'))},
    'prefill_hbm_hits': 'Prefill HBM Hits', 'prefill_hbm_queries': 'Prefill HBM Queries',
    'prefill_hbm_hit_rate': 'Prefill HBM Hit Rate',
    'prefill_external_hits': 'Prefill External Hits', 'prefill_external_queries': 'Prefill External Queries',
    'prefill_external_hit_rate': 'Prefill External Hit Rate',
    'mtp_accepted_tokens': 'MTP Accepted Tokens', 'mtp_draft_tokens': 'MTP Draft Tokens',
    'mtp_draft_acceptance_rate': 'MTP Draft Acceptance Rate',
    'search_id': 'scenario_id', 'target_ms': 'latency_target_ms', 'log_path': 'aisbench_log_path',
}


def percentage(value, decimals=None):
    if value is None:
        return ''
    if decimals is not None:
        return f'{value:.{decimals}%}'
    return f'{value:.10%}'.rstrip('%').rstrip('0').rstrip('.') + '%'


def csv_value(field, value):
    if field == 'repeat_rate':
        return percentage(value)
    if field in {'prefill_hbm_hit_rate', 'mtp_draft_acceptance_rate'}:
        return percentage(value, decimals=2)
    return value


def numeric(text, latency=False):
    match = re.fullmatch(r'\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*(.*?)\s*', text)
    if not match:
        return None
    value, unit = float(match[1]), match[2].lower()
    if latency:
        multiplier = {'ms': 1, 's': 1000, 'us': .001, 'µs': .001, 'μs': .001}.get(unit)
        if multiplier is None:
            return None
        value *= multiplier
    return value if math.isfinite(value) else None


def parse_log(text, prefix_test=False, pure_d=False, *, stage='total'):
    text = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', text)
    starts = list(re.finditer(r'\[开始\]\s*全量数据集测试', text))
    if starts:
        text = text[starts[-1].end():]
    elif prefix_test or '前缀数据集测试' in text:
        # A warmup-only interrupted log must not become a formal result.
        return {}
    metrics, header, kind = {}, None, None
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.replace('│', '|').split('|')]
        if len(cells) < 3:
            continue
        if not cells[0]:
            cells.pop(0)
        if cells and not cells[-1]:
            cells.pop()
        if not cells:
            continue
        if cells[0] == 'Performance Parameters':
            header, kind = cells, 'performance'
            continue
        if cells[0] == 'Common Metric':
            header, kind = cells, 'common'
            continue
        if not header:
            continue
        row_stage = field(header, cells, 'Stage') if 'Stage' in header else 'total'
        if row_stage != stage:
            continue
        name = cells[0]
        if kind == 'common' and name in COMMON:
            value = numeric(field(header, cells, 'Value'), latency=name == 'Benchmark Duration')
            if value is not None:
                metrics[COMMON[name]] = value
        elif kind == 'performance':
            if name in PERFORMANCE:
                value = numeric(field(header, cells, 'Average'), latency=True)
                if value is not None:
                    metrics[PERFORMANCE[name]] = value
            if name in {'TTFT', 'TPOT'}:
                for stat in ('P90', 'P99'):
                    value = numeric(field(header, cells, stat), latency=True)
                    if value is not None:
                        metrics[f'{name.lower()}_{stat.lower()}_ms'] = value
                samples = numeric(field(header, cells, 'N'))
                if samples is not None:
                    metrics[f'{name.lower()}_samples'] = samples
            if name in {'InputTokens', 'OutputTokens'}:
                stem = 'input_tokens' if name == 'InputTokens' else 'output_tokens'
                for column, label in [('Average', 'avg'), ('Min', 'min'), ('Max', 'max')]:
                    value = numeric(field(header, cells, column))
                    if value is not None:
                        metrics[f'{stem}_{label}'] = value
    if prefix_test and 'Skipped PODs:' not in text:
        counts = re.findall(r'^\s*ALL_PODS\s+\S+%\s+(\S+)/(\S+)\s+\S+%\s+(\S+)/(\S+)\s*$',
                            text, re.MULTILINE)
        if counts:
            for name, pair in zip(('hbm', 'external'), (counts[-1][:2], counts[-1][2:])):
                hit, query = map(numeric, pair)
                if hit is not None and query is not None and 0 <= hit <= query and query > 0:
                    metrics.update({f'prefill_{name}_hits': hit, f'prefill_{name}_queries': query,
                                    f'prefill_{name}_hit_rate': hit / query})
    if pure_d and starts and metrics.get('failed_requests') == 0:
        snapshots = re.findall(r'MTP draft acceptance: accepted=(\d+) drafted=(\d+)\s*$', text, re.MULTILINE)
        if len(snapshots) == 1:
            accepted, draft = map(int, snapshots[0])
            if draft > 0 and 0 <= accepted <= draft:
                metrics.update(mtp_accepted_tokens=accepted, mtp_draft_tokens=draft,
                               mtp_draft_acceptance_rate=accepted / draft)
    return metrics


def field(header, cells, name):
    if name in header and header.index(name) < len(cells):
        return cells[header.index(name)]
    return ''


def case_metrics(case):
    path = Path(case['log'])
    stable_search = (case.get('search_id') and
                     case.get('config', {}).get('DEFAULT_PERFORMANCE_TEST') == 'stable_stage')
    metrics = parse_log(path.read_text(encoding='utf-8', errors='replace'),
                        case.get('prefix_test', False), case['mode'] == 'pure_d',
                        stage='stable' if stable_search else 'total')
    if not case.get('config', {}).get('POD_INFO'):
        metrics = {key: value for key, value in metrics.items() if not key.startswith('prefill_')}
    return metrics


def from_directory(log, result_dir):
    parts = log.relative_to(result_dir).parts
    if len(parts) != 5:
        return None
    folder, sequence, prefix, case, _ = parts
    seq = re.fullmatch(r'in(\d+)_out(\d+)', sequence)
    pref = re.fullmatch(r'prefix(\d+(?:\.\d+)?)', prefix)
    entry = re.fullmatch(r'c(\d+)_n(\d+)_rr(\d+(?:\.\d+)?)(?:_r(\d+))?', case)
    if not seq or not pref or not entry:
        return None
    mode = {'E2E': 'e2e', '纯D': 'pure_d', '纯p': 'pure_p_no_prefix' if float(pref[1]) == 0 else 'pure_p_prefix'}.get(folder)
    if not mode:
        return None
    return dict(mode=mode, input_len=int(seq[1]), output_len=int(seq[2]),
                repeat_rate=float(pref[1]) / 100, concurrency=int(entry[1]),
                data_num=int(entry[2]), request_rate=float(entry[3]),
                round=int(entry[4] or 1), log=str(log), status='',
                prefix_test=mode == 'pure_d' or float(pref[1]) > 0)


def case_row(case, *, read_log=True):
    row = dict(mode=case['mode'], input_len=case['input_len'], output_len=case['output_len'],
               repeat_rate=case['repeat_rate'], set_concurrency=case['concurrency'],
               set_data_num=case['data_num'], request_rate=case['request_rate'],
               request_count_policy=case.get('request_count_policy', f'fixed_{case["data_num"]}'),
               round=case.get('round', 1), execution_status=case.get('status', ''), log_path=case['log'])
    metrics = case.get('metrics')
    if read_log and not metrics and Path(case['log']).is_file():
        metrics = case_metrics(case)
    row.update(metrics or {})
    if case['mode'].startswith('pure_p'):
        for name in ['tpot_avg_ms', 'tpot_p90_ms', 'tpot_p99_ms', 'itl_avg_ms', 'total_token_throughput']:
            row.pop(name, None)
    if case.get('search_id'):
        for key in ('search_id', 'stage', 'latency_stat', 'target_ms', 'observed_latency_ms',
                    'latency_pass', 'measurement_status', 'decision', 'rr_qps_gap'):
            row[key] = case.get(key)
    return row


def collect(result_dir):
    task_path = result_dir.parent / 'task.json'
    if task_path.exists():
        cases = json.loads(task_path.read_text(encoding='utf-8-sig'))['cases']
    else:
        cases = [item for path in sorted(result_dir.rglob('aisbench.log'))
                 if (item := from_directory(path, result_dir)) is not None]
    return [case_row(case) for case in cases]


def annotate_values(axis, x, y):
    offsets = (9, -10, 23, -24)
    for index, (position, value) in enumerate(zip(x, y)):
        if not math.isfinite(value):
            continue
        offset = offsets[index % len(offsets)]
        axis.annotate(f'{value:.2f}', (position, value), xytext=(0, offset),
                      textcoords='offset points', ha='center',
                      va='bottom' if offset > 0 else 'top', fontsize=8, zorder=6)


def plot(rows, output):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    groups = defaultdict(list)
    keys = ['mode', 'input_len', 'output_len', 'repeat_rate', 'request_count_policy', 'request_rate', 'round']
    for row in rows:
        groups[tuple(row[key] for key in keys)].append(row)
    count = 0
    for group, entries in groups.items():
        mode, inp, out, prefix, policy, rr, iteration = group
        label = f'{mode}_in{inp}_out{out}_prefix{prefix * 100:g}_{policy}_rr{rr:g}_r{iteration:02d}'
        for metric, ylabel in LABELS.items():
            if mode.startswith('pure_p') and metric in {'tpot_avg_ms', 'itl_avg_ms', 'total_token_throughput'}:
                continue
            entries_sorted = sorted(entries, key=lambda row: row['set_concurrency'])
            # NaN leaves gaps at unrecorded points instead of fabricating values.
            if not any(metric in row for row in entries_sorted):
                continue
            fig, axis = plt.subplots(figsize=(7.5, 4.5), constrained_layout=True)
            x = [row['set_concurrency'] for row in entries_sorted]
            y = [row.get(metric, float('nan')) for row in entries_sorted]
            axis.plot(x, y, marker='o')
            if mode in {'pure_p_no_prefix', 'pure_p_prefix', 'pure_d'} and metric in {
                'qps', 'output_token_throughput', 'ttft_avg_ms', 'tpot_avg_ms',
            }:
                values = [value if row.get('execution_status') in {'', 'completed', None} else float('nan')
                          for row, value in zip(entries_sorted, y)]
                axis.margins(y=.20)
                annotate_values(axis, x, values)
            axis.set(xlabel='Configured concurrency', ylabel=ylabel, title=label)
            axis.grid(True, alpha=.3)
            fig.savefig(output / f'{label}_{metric}.png', dpi=160)
            plt.close(fig)
            count += 1
    return count


def plot_search(rows, decisions, output, references=None, filenames=None):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    count = 0
    for (search_id, mode), entries in rows.items():
        decision = decisions.get(f'{search_id}/{mode}', {})
        is_decode = mode == 'pure_d'
        new_prefill = decision.get('p_concurrency_search')
        series = [('decode', entries, decision.get('selected'), 'set_concurrency')] if is_decode else [
            ('coarse', [row for row in entries if row['stage'] == 'coarse'
                        or (new_prefill and row['stage'] == 'refine')],
             decision.get('selected') if new_prefill or decision.get('goal') == 'unconstrained'
             else decision.get('coarse_selected'), 'set_concurrency'),
            ('rate', [row for row in entries if row['stage'] == 'rate'],
             decision.get('selected'), 'request_rate'),
        ]
        metric = 'output_token_throughput' if is_decode else 'qps'
        latency_key = 'tpot_avg_ms' if is_decode else 'ttft_avg_ms'
        for stage, points, selected, x_key in series:
            if not points:
                continue
            dual_prefill = new_prefill and stage == 'coarse' and 'recommended_90' in decision
            highlighted = {}
            if dual_prefill:
                for key, label, marker, color in (
                    ('peak', 'Highest measured throughput', '^', 'tab:purple'),
                    ('recommended_90', '90% QPS recommendation', '*', 'tab:green'),
                    ('recommended_95', '95% QPS recommendation', 'P', 'tab:orange'),
                ):
                    point = decision.get(key)
                    if point:
                        log = point['log_path']
                        if log in highlighted:
                            highlighted[log][0].append(label)
                        else:
                            highlighted[log] = ([label], marker, color)
            points = sorted(points, key=lambda row: row[x_key])
            reference, reference_plateau = (references or {}).get((search_id, mode), ([], []))
            compare = stage == 'coarse' and points[0]['target_ms'] is not None
            if not compare:
                reference, reference_plateau = [], []
            first = points[0]
            target = first['target_ms']
            selection_stat = first.get('latency_stat') or 'Average'
            fig, (upper, lower) = plt.subplots(2, 1, sharex=True, figsize=(9, 6), constrained_layout=True)
            for axis, key in ((upper, metric), (lower, latency_key)):
                x = [row[x_key] for row in points]
                y = [row.get(key, float('nan')) if row['measurement_status'] == 'valid'
                     else float('nan') for row in points]
                if reference:
                    axis.plot([row[x_key] for row in reference],
                              [row.get(key, float('nan')) if row['measurement_status'] == 'valid'
                               else float('nan') for row in reference],
                              color='#596775', linestyle='--', marker='D', markersize=4,
                              label='Unconstrained reference')
                label = (LABELS[key] if axis is lower else
                         'TTFT-constrained sweep' if compare else 'Measured')
                axis.plot(x, y, color='tab:blue', marker='o', label=label)
                axis.margins(y=.20)
                annotate_values(axis, x, y)
                own_plateau = decision.get('plateau') if stage in {'coarse', 'decode'} else None
                if own_plateau:
                    axis.axvspan(own_plateau[0], own_plateau[-1], color='#ebaa2a', alpha=.18,
                                 label='Observed throughput plateau')
                elif reference_plateau:
                    axis.axvspan(reference_plateau[0], reference_plateau[-1], color='#ebaa2a', alpha=.18,
                                 label='Reference throughput plateau')
                if stage == 'coarse' and decision.get('first_over'):
                    axis.axvline(decision['first_over']['concurrency'], color='tab:red', linestyle=':',
                                 label=f'First {selection_stat} TTFT over target')
                for row, value in zip(points, y):
                    if not math.isfinite(value):
                        continue
                    if row['stage'] == 'refine':
                        axis.scatter(row[x_key], value, marker='s', facecolors='none', edgecolors='tab:blue')
                    if dual_prefill:
                        mark = highlighted.get(row['log_path'])
                        if mark:
                            labels, marker, color = mark
                            axis.scatter(row[x_key], value, marker=marker, color=color, s=105, zorder=5,
                                         label=' / '.join(labels))
                        continue
                    peak = decision.get('peak') if new_prefill and stage == 'coarse' else None
                    if peak and row['log_path'] == peak['log_path'] and row['log_path'] != (
                            selected or {}).get('log_path'):
                        axis.scatter(row[x_key], value, marker='^', color='tab:purple', zorder=5,
                                     label='Highest measured throughput')
                    if selected and row['log_path'] == selected['log_path']:
                        axis.scatter(row[x_key], value, marker='*', color='tab:green', s=150, zorder=5,
                                     label='Recommended point' if new_prefill else 'Selected point')
                axis.set_ylabel(LABELS[key])
                axis.grid(alpha=.28)
            if target is not None and selection_stat == 'Average':
                lower.axhline(target, linestyle='--', color='tab:red', label=f'Target {target:.2f} ms')
            lower.set_xlabel('Configured concurrency' if x_key == 'set_concurrency' else 'Configured request rate (req/s)')
            upper.legend(loc='best')
            lower.legend(loc='best')
            title = (f'{search_id} / {mode} / {stage} | '
                     f'{first["input_len"]}/{first["output_len"]} tokens | prefix {first["repeat_rate"]:.0%}')
            if compare:
                if decision.get('plateau'):
                    note = 'Throughput plateau observed in constrained sweep'
                elif reference_plateau:
                    note = 'Throughput plateau observed in unconstrained reference'
                elif reference:
                    note = 'Throughput plateau not confirmed in either sweep'
                else:
                    note = 'Plateau not confirmed in constrained sweep | No matching reference supplied'
                title += '\n' + note
            if target is not None and selection_stat != 'Average':
                target_metric = 'TPOT' if is_decode else 'TTFT'
                title += f'\nSelection target: {target_metric} {selection_stat} {target:.2f} ms'
            fig.suptitle(title)
            default_name = f'{search_id}_{mode}_{stage}.png'
            fig.savefig(output / (filenames or {}).get((search_id, mode, stage), default_name), dpi=160)
            plt.close(fig)
            count += 1
    return count


def comparison_key(row, case):
    config = case.get('config', {})
    return tuple(row[key] for key in ('mode', 'input_len', 'output_len', 'repeat_rate', 'latency_stat')) + (
        case.get('dp'), *(config.get(key) for key in ('MODEL_NAME', 'MODEL_PATH', 'HOST_IP', 'HOST_PORT', 'URL')))


def load_references(result_dirs):
    baselines = {}
    for result_dir in result_dirs:
        task = json.loads((result_dir.parent / 'task.json').read_text(encoding='utf-8-sig'))
        by_log = {case['log']: case for case in task['cases']}
        groups = defaultdict(list)
        for row in collect(result_dir):
            if row['mode'].startswith('pure_p') and row.get('stage') == 'coarse' and row.get('target_ms') is None:
                groups[(row['search_id'], row['mode'])].append(row)
        for (case_id, mode), points in groups.items():
            first = points[0]
            key = comparison_key(first, by_log[first['log_path']])
            if key in baselines:
                raise ValueError(f'Ambiguous unconstrained reference for {key[:5]}; supply one matching baseline')
            decision = task.get('search_results', {}).get(f'{case_id}/{mode}', {})
            baselines[key] = (sorted(points, key=lambda row: row['set_concurrency']), decision.get('plateau', []))
    return baselines


def write_summary_csv(output, rows, leading_fields=(), trailing_fields=(), drop_fields=()):
    fields = [field for field in FIELDS if field not in HIDDEN_CSV_FIELDS and field != 'log_path']
    index = fields.index('benchmark_duration_ms')
    fields[index:index] = CACHE_FIELDS + MTP_FIELDS
    fields = [*leading_fields, *fields, 'log_path', *trailing_fields]
    fields = [field for field in fields if field not in drop_fields]
    with output.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow([CSV_HEADERS.get(field, field) for field in fields])
        writer.writerows([csv_value(field, row.get(field)) for field in fields] for row in rows)


def summarize(result_dir, reference_dirs=()):
    rows = collect(result_dir)
    write_summary_csv(result_dir / 'summary.csv', rows)
    output = result_dir / 'plots'
    output.mkdir(exist_ok=True)
    adaptive = defaultdict(list)
    for row in rows:
        if row.get('search_id'):
            adaptive[(row['search_id'], row['mode'])].append(row)
    fixed_rows = [row for row in rows if not row.get('search_id')]
    for row in fixed_rows:
        log = Path(row['log_path'])
        if row['mode'] == 'pure_d' and log.is_file() and result_dir.resolve() in log.resolve().parents:
            write_summary_csv(log.with_name('points.csv'), [row])
    count = plot(fixed_rows, output)
    task_path = result_dir.parent / 'task.json'
    if task_path.is_file():
        task = json.loads(task_path.read_text(encoding='utf-8-sig'))
        if 'search_plan' in task:
            decisions = dict(task.get('search_results', {}))
            for unit in task['search_plan']:
                key = f'{unit["case_id"]}/{unit["mode"]}'
                points = adaptive.get((unit['case_id'], unit['mode']), [])
                decisions.setdefault(key, {
                    **unit, 'outcome': 'incomplete' if points else 'not_started',
                    'highest_tested_concurrency': max((row['set_concurrency'] for row in points), default=None),
                })
            baselines = load_references(reference_dirs)
            by_log = {case['log']: case for case in task['cases']}
            references = {}
            for group, points in adaptive.items():
                first = points[0]
                key = comparison_key(first, by_log[first['log_path']])
                if key in baselines:
                    references[group] = baselines[key]
            count += plot_search(adaptive, decisions, output, references)
    return len(rows), count


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--result-dir', type=Path, required=True)
    parser.add_argument('--reference-result-dir', action='append', type=Path, default=[],
                        help='Unconstrained baseline result directory from the same deployment (repeatable)')
    args = parser.parse_args()
    try:
        rows, charts = summarize(args.result_dir.resolve(), [path.resolve() for path in args.reference_result_dir])
    except (ValueError, KeyError, OSError, ImportError) as error:
        parser.exit(2, f'{error}\n')
    print(f'Recorded {rows} cases; generated {charts} plots. No benchmark was run or graded.')
