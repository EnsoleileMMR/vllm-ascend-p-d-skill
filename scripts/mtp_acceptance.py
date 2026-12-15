"""Measure formal-stage MTP draft acceptance from the configured D instances."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
import json
import logging
import re
from urllib.request import ProxyHandler, build_opener

COUNTERS = ('draft', 'accepted')
METRIC = re.compile(r'^vllm:spec_decode_num_(draft|accepted)_tokens_(total|created)'
                    r'\{([^}]*)\}\s+(\S+)')
LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')


def read_counters(endpoint, model_name):
    opener = build_opener(ProxyHandler({}))
    with opener.open(f'http://{endpoint}/metrics', timeout=5) as response:
        lines = response.read().decode('utf-8').splitlines()
    engines = {}
    for line in lines:
        match = METRIC.match(line)
        if not match:
            continue
        counter, kind, raw_labels, raw_value = match.groups()
        labels = {name: json.loads(f'"{value}"') for name, value in LABEL.findall(raw_labels)}
        if labels.get('model_name') != model_name:
            continue
        engine = engines.setdefault(labels.get('engine'), {})
        key = (counter, kind)
        value = Decimal(raw_value)
        if key in engine or not value.is_finite() or value < 0:
            raise ValueError('invalid or duplicate MTP counter')
        if kind == 'total' and value != value.to_integral_value():
            raise ValueError('MTP token count is not an integer')
        engine[key] = value
    if not engines or any((name, 'total') not in engine
                          for engine in engines.values() for name in COUNTERS):
        raise ValueError('missing MTP token counters for the served model')
    return engines


def snapshot(endpoints, model_name):
    def collect(endpoint):
        try:
            return read_counters(endpoint, model_name)
        except (OSError, UnicodeError, ValueError, InvalidOperation) as error:
            logging.warning('MTP metrics unavailable at %s: %s', endpoint, error)
            return None

    with ThreadPoolExecutor(max_workers=min(16, len(endpoints))) as pool:
        return dict(zip(endpoints, pool.map(collect, endpoints)))


def measure_delta(before, after):
    counts = dict.fromkeys(COUNTERS, 0)
    for endpoint, initial in before.items():
        final = after[endpoint]
        if initial is None or final is None or initial.keys() != final.keys():
            return None
        for key, engine in initial.items():
            last = final[key]
            draft, accepted = (int(last[name, 'total'] - engine[name, 'total'])
                               for name in COUNTERS)
            if not 0 <= accepted <= draft:
                return None
            if any(engine.get((name, 'created')) != last.get((name, 'created')) for name in COUNTERS):
                return None
            counts['draft'] += draft
            counts['accepted'] += accepted
    return (counts['accepted'], counts['draft']) if counts['draft'] else None


@contextmanager
def measure_draft_acceptance(endpoints, model_name):
    if not endpoints:
        yield
        return
    before = snapshot(endpoints, model_name)
    yield
    after = snapshot(endpoints, model_name)
    counts = measure_delta(before, after)
    if counts is None:
        logging.warning('MTP draft acceptance unavailable: missing, changed or zero draft counters.')
    else:
        logging.info('MTP draft acceptance: accepted=%d drafted=%d', *counts)

