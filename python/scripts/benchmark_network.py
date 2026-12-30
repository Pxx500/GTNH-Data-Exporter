"""Measure bounded recipe networks on a selected snapshot and compare repeatable results."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import math
from pathlib import Path
from statistics import median
import time
import tracemalloc

from benchmark_mcp_traces import CASES, resolve_cases
from gtnh_data import Dataset
from gtnh_data.artifacts import _json


PARAMETERS = dict(objective='recipe_runs', max_variants=48, max_solves=3, max_solutions=2, timeout_seconds=30)


class MeasuredDataset(Dataset):
    """Count work on the canonical read connection without changing the query implementation."""

    sql_ticks = 0

    @contextmanager
    def _connect(self):
        with super()._connect() as connection:
            connection.set_progress_handler(self._tick, 1000)
            yield connection

    def _tick(self):
        self.sql_ticks += 1

    def measure(self, start, target):
        self.sql_ticks = 0
        tracemalloc.start()
        try:
            before = time.perf_counter()
            result = self.plan_network(target, allowed_feed_ids=[start], **PARAMETERS)
            seconds = time.perf_counter() - before
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        search = result['search']
        search.pop('elapsed_seconds', None)
        if any(reason.startswith('solver_') for reason in search['limit_reasons']):
            raise ValueError(f"Unreliable solver result for {start} -> {target}: {search['limit_reasons']}")
        return dict(seconds=seconds, parent_peak_bytes=peak, sql_ticks=self.sql_ticks,
                    result_sha256=hashlib.sha256(_json(result).encode()).hexdigest(),
                    status=result['status'], solutions=len(result['solutions']))


def run(database, numbers, repeat):
    dataset = MeasuredDataset(database)
    rows = []
    for number, start, target in resolve_cases(dataset, numbers):
        samples = [dataset.measure(start, target) for _ in range(repeat)]
        if len({s['result_sha256'] for s in samples}) != 1:
            raise ValueError(f'Case {number} gave inconsistent results')
        metrics = {key: median(s[key] for s in samples) for key in ('seconds', 'parent_peak_bytes', 'sql_ticks')}
        rows.append(dict(samples[0], **metrics, case=number, start_id=start, target_id=target))
    return dict(snapshot_id=dataset.snapshot_id, generation=dataset._generation, parameters=PARAMETERS,
                repeat=repeat, cases=rows)


def compare(reference, measured, max_increase=None):
    """Always guard semantics. Report optional relative budgets per case and metric."""
    for key in ('snapshot_id', 'generation', 'parameters', 'repeat'):
        if measured[key] != reference[key]:
            raise ValueError(f'Different {key}')
    regressions = []
    for old, new in zip(reference['cases'], measured['cases'], strict=True):
        number = new['case']
        for key in ('case', 'start_id', 'target_id', 'result_sha256'):
            if old[key] != new[key]:
                raise ValueError(f'Case {number} changed {key}')
        if max_increase is not None:
            for key in ('seconds', 'parent_peak_bytes', 'sql_ticks'):
                if new[key] > old[key] * (1 + max_increase / 100):
                    regressions.append(f"Case {number} {key} increased from {old[key]} to {new[key]}")
    return regressions


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        'Median wall time includes the solver subprocess and tracing overhead. Peak bytes count '
        'only parent Python allocations. Each SQL tick represents about 1000 SQLite VM instructions.'))
    parser.add_argument('database', type=Path)
    parser.add_argument('output', type=Path, help='New JSON report file')
    parser.add_argument('--case', type=int, action='append', choices=range(1, len(CASES) + 1))
    parser.add_argument('--repeat', type=int, default=3)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--max-increase', type=float, help='Fail if any median increases by more than this percent')
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error('Expected a positive repeat count')
    if args.max_increase is not None and (not args.baseline or not math.isfinite(args.max_increase)
                                          or args.max_increase < 0):
        parser.error('--max-increase requires a baseline and a finite nonnegative percentage')
    if args.output.exists():
        parser.error('Choose a new report file')
    baseline = json.loads(args.baseline.read_text(encoding='utf-8')) if args.baseline else None
    report = run(args.database, args.case, args.repeat)
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, indent=2)
    if baseline is not None:
        failures = compare(baseline, report, args.max_increase)
        if failures:
            raise SystemExit('\n'.join(failures))


if __name__ == '__main__':
    main()
