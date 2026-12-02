#!/usr/bin/env python3
"""Export a clean adaptive benchmark report from one or more execution directories."""
import argparse
from collections import defaultdict
from decimal import Decimal
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from plot_results import case_row, comparison_key, plot_search, write_summary_csv
from prepare_run import length
from run_search import brief, pick_prefill
from summarize_cases import scenarios


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def decimal_label(value):
    return format(Decimal(str(value)).normalize(), 'f')


def length_label(tokens):
    return f'{tokens // 1024}k' if tokens % 1024 == 0 else str(tokens)


def group_path(unit):
    if unit['target_ms'] is None:
        target = '不限时延'
    else:
        metric = unit['kind'].upper()
        statistic = '' if unit['stat'] == 'Average' else f"_{unit['stat']}"
        value = Decimal(str(unit['target_ms']))
        seconds = metric == 'TTFT' and value % 1000 == 0
        amount = decimal_label(value / 1000 if seconds else value)
        goal = '_closest' if unit['goal'] == 'closest' else ''
        target = f"{metric}{statistic}_{amount}{'s' if seconds else 'ms'}{goal}"
    return Path(target) / ('纯D' if unit['mode'] == 'pure_d' else '纯P')


def case_label(unit):
    workload = unit['scenario']
    inp = length_label(unit['input_len'])
    out = length_label(length(workload['output_len']))
    return f"{inp}-{out}-prefix{decimal_label(Decimal(str(unit['repeat_rate'])) * 100)}"


def export_services(staging, deployments):
    references = defaultdict(list)
    for item in deployments:
        group = Path(item['group'])
        folder = Path(item.get('label', ''))
        if group.is_absolute() or len(group.parts) != 2 or folder.is_absolute() or len(folder.parts) > 1:
            raise ValueError(f'Invalid service destination: {group / folder}')
        if '..' in (group / folder).parts:
            raise ValueError(f'Invalid service destination: {group / folder}')
        service_dir = group / 'vllm' / folder
        copied = False
        for path in map(Path, [*item['files'], *item.get('companion_files', [])]):
            if not path.is_file():
                raise FileNotFoundError(path)
            destination = staging / service_dir / path.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                raise ValueError(f'Duplicate service evidence path: {service_dir / path.name}')
            shutil.copy2(path, destination)
            copied = True
        if copied:
            for run in item['run_dirs']:
                references[Path(run).resolve()].append(service_dir.as_posix())
    return references


def chart_decision(unit, result, points):
    decision = dict(unit, **(result or {}))
    if unit['mode'].startswith('pure_p') and result:
        candidates = [p for p in points if p.get('measurement_status') == 'valid' and p['request_rate'] == 0
                      and (unit['goal'] != 'ceiling' or p['latency_pass'])]
        peak, recommended_90, recommended_95 = pick_prefill(candidates)
        decision.update(peak=brief(peak), recommended_90=brief(recommended_90),
                        recommended_95=brief(recommended_95))
    return decision


def archive_aisbench_logs(points, folder, output):
    archived = {}
    for point in points:
        source = Path(point['log'])
        if not source.is_file():
            continue
        stage = point['stage']
        if stage not in {'coarse', 'refine', 'rate'}:
            raise ValueError(f'Unexpected benchmark stage: {stage}')
        target = folder / 'aisbench_logs' / stage / source.parent.name / 'aisbench.log'
        if target.exists():
            raise ValueError(f'Duplicate AISBench log: {target.relative_to(output)}')
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        archived[point['log']] = target.relative_to(output).as_posix()
    return archived


def build_report(run_dirs, output, deployments):
    service_refs = export_services(output, deployments)
    summary = defaultdict(list)
    jobs = []
    references = {}
    for run in run_dirs:
        task = read_json(run / 'task.json')
        if 'search_plan' not in task:
            raise ValueError(f'Expected an adaptive run: {run}')
        points_by_case = defaultdict(list)
        for point in task['cases']:
            points_by_case[point['search_id'], point['mode']].append(point)
        selected_by_case = defaultdict(list)
        for row in scenarios(run, task):
            selected_by_case[row['search_id'], row['mode']].append(row)
        for unit in task['search_plan']:
            key = (unit['case_id'], unit['mode'])
            group = group_path(unit)
            label = case_label(unit)
            folder = output / group / 'cases' / label
            if folder.exists():
                raise ValueError(f'Duplicate report use case: {group / "cases" / label}')
            folder.mkdir(parents=True)
            (output / group / 'plots').mkdir(exist_ok=True)
            services = ' | '.join(service_refs[run])
            points = points_by_case[key]
            archived_logs = archive_aisbench_logs(points, folder, output)
            selected_rows = selected_by_case[key]
            for row in selected_rows:
                if unit['mode'] == 'pure_d' and unit['goal'] != 'closest' and row.get('point_type') == 'recommended':
                    continue
                summary[group].append(dict(row, case=label, vllm_service=services,
                                           log_path=archived_logs.get(row.get('log_path'))))

            rows = []
            commands = []
            for point in points:
                entry = case_row(point, read_log=False)
                rows.append(dict(entry, started_at=point.get('started_at'), finished_at=point.get('finished_at'),
                                 vllm_service=services))
                if point.get('started_at'):
                    commands.append(f"# {point['stage']} concurrency={point['concurrency']} "
                                    f"started={point['started_at']}\n"
                                    f"{point['command']}\n")
            reported_points = [dict(row, log_path=archived_logs.get(row['log_path'])) for row in rows]
            write_summary_csv(folder / 'points.csv', reported_points,
                              leading_fields=('stage', 'started_at', 'finished_at'),
                              trailing_fields=('vllm_service',))
            (folder / 'commands.txt').write_text('\n'.join(commands), encoding='utf-8')
            decision = chart_decision(unit, task.get('search_results', {}).get('/'.join(key)), points)
            if any(row.get('measurement_status') == 'valid' for row in rows):
                first = rows[0]
                match = comparison_key(first, points[0])
                jobs.append((group, label, key, rows, decision, match))
                if unit['mode'].startswith('pure_p') and unit['target_ms'] is None:
                    if match in references:
                        raise ValueError(f'Ambiguous unconstrained reference for {label}')
                    references[match] = (sorted(rows, key=lambda row: row['set_concurrency']),
                                         decision.get('plateau', []))

    for group, rows in summary.items():
        write_summary_csv(output / group / 'summary.csv', rows,
                          leading_fields=('case', 'point_type'), trailing_fields=('status', 'stop_reason', 'vllm_service'))
    for group, label, key, rows, decision, match in jobs:
        stage = 'decode' if key[1] == 'pure_d' else 'coarse'
        charts = {(*key, stage): f'{label}.png'}
        reference = {key: references[match]} if match in references else {}
        plot_search({key: rows}, {'/'.join(key): decision}, output / group / 'plots', reference, charts)
    return len(jobs)


def publish(run_dirs, output, deployments, replace=False):
    run_dirs = list(dict.fromkeys(path.resolve() for path in run_dirs))
    output = output.resolve()
    for run in run_dirs:
        if output == run or output in run.parents or run in output.parents:
            raise ValueError('Output must be separate from execution directories')
    if output.exists() and not replace:
        raise FileExistsError(f'Report output already exists: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix='.report-') as temporary:
        temporary = Path(temporary)
        staging = temporary / 'report'
        staging.mkdir()
        count = build_report(run_dirs, staging, deployments)
        previous = temporary / 'previous'
        if output.exists():
            if not replace or not output.is_dir():
                raise FileExistsError(output)
            output.rename(previous)
        try:
            staging.rename(output)
        except OSError:
            if previous.exists() and not output.exists():
                previous.rename(output)
            raise
    return count


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', type=Path, action='append', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--services', type=Path, help='JSON array of service archive records')
    parser.add_argument('--replace', action='store_true', help='Replace a previously exported report')
    args = parser.parse_args()
    try:
        count = publish(args.run_dir, args.output, read_json(args.services) if args.services else [], args.replace)
    except (ValueError, KeyError, OSError, ArithmeticError) as error:
        parser.exit(2, f'{error}\n')
    print(f'Published {count} charts to {args.output}')
