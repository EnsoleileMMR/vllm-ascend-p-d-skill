#!/usr/bin/env python3
"""Export peak and recommended measurement rows from one or more existing run directories."""
import argparse
from collections import defaultdict
import json
from pathlib import Path

from plot_results import case_row, write_summary_csv
from run_search import best, pick_prefill

LEADING_FIELDS = ('run_directory', 'point_type')
TRAILING_FIELDS = ('status', 'stop_reason')


def scenarios(run_dir, task=None):
    task_path = run_dir / 'task.json'
    if task is None:
        task = json.loads(task_path.read_text(encoding='utf-8-sig'))
    if 'search_plan' not in task:
        raise ValueError(f'{task_path}: expected an adaptive search task')

    cases = defaultdict(list)
    for point in task['cases']:
        cases[(point.get('search_id'), point['mode'])].append(point)

    for unit in task['search_plan']:
        case_id, mode = unit['case_id'], unit['mode']
        is_decode = mode == 'pure_d'
        points = cases[(case_id, mode)]
        decision = task.get('search_results', {}).get(f'{case_id}/{mode}')
        status = ('incomplete' if points else 'not_started') if decision is None else decision['outcome']
        decision = decision or {}
        row = dict(
            run_directory=str(run_dir), search_id=case_id, mode=mode,
            input_len=unit['input_len'], output_len=unit['output_len'], repeat_rate=unit['repeat_rate'],
            target_ms=unit['target_ms'], status=status, stop_reason=decision.get('selection_stop'),
        )
        if not decision:
            yield row
            continue

        measured = [p for p in points if p.get('measurement_status') == 'valid' and p['request_rate'] == 0]
        if unit['goal'] == 'ceiling':
            measured = [p for p in measured if p['latency_pass']]

        if is_decode:
            peak = best(measured, 'output_token_throughput')
            recommended = peak
            if unit['goal'] == 'closest':
                selected = decision.get('selected') or {}
                recommended = next((p for p in measured if p['id'] == selected.get('id')), None)
            selections = [('peak', peak), ('recommended', recommended)]
        else:
            peak, recommended_90, recommended_95 = pick_prefill(measured)
            selections = [('peak', peak), ('recommended_90', recommended_90), ('recommended_95', recommended_95)]
            # A historical rate-search outcome does not describe the RR=0 candidate set.
            row['status'] = 'selected' if peak else 'no_passing_point' if any(
                p.get('measurement_status') == 'valid' and p['request_rate'] == 0 for p in points
            ) else 'no_valid_points'
            if not decision.get('p_concurrency_search'):
                row['stop_reason'] = decision.get('coarse_stop')

        selected_points = [(label, point) for label, point in selections if point is not None]
        if not selected_points:
            yield row
        else:
            for label, point in selected_points:
                yield case_row(point) | row | {'point_type': label}


def write_report(run_dirs, output):
    rows = [row for run_dir in dict.fromkeys(run_dirs) for row in scenarios(run_dir)]
    write_summary_csv(output, rows, leading_fields=LEADING_FIELDS, trailing_fields=TRAILING_FIELDS)
    return len(rows)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', action='append', required=True, type=Path, help='Repeat for each run')
    parser.add_argument('--output', required=True, type=Path, help='Destination CSV, e.g. case_summary.csv')
    args = parser.parse_args()
    try:
        count = write_report([path.resolve() for path in args.run_dir], args.output.resolve())
    except (ValueError, KeyError, OSError, ArithmeticError) as error:
        parser.exit(2, f'{error}\n')
    print(f'Wrote {count} rows to {args.output}')
