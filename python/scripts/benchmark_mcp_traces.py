"""Compare default-detail compact and overview material traces over one external MCP stdio session."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import time

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from benchmark_flow_search import META_ITEM, resolve
from gtnh_data import Dataset
from gtnh_data.dataset import _json


CASES = (
    (('liquid_naphtha', None), (META_ITEM, 2874)),
    ((META_ITEM, 2910), (META_ITEM, 2081)),
    ((META_ITEM, 2375), (META_ITEM, 17028)),
    ((META_ITEM, 2032), (META_ITEM, 11305)),
    ((META_ITEM, 2032), ('gregtech:gt.blockcasings', 1)),
    ((META_ITEM, 2032), ('gregtech:gt.blockmachines', 11)),
    ((META_ITEM, 2032), ('gregtech:gt.blockmachines', 963)),
    ((META_ITEM, 5032), (META_ITEM, 18032)),
    (('liquid_naphtha', None), ('ethylene', None)),
    (('ethylene', None), ('molten.plastic', None)),
    (('liquid_naphtha', None), ('molten.plastic', None)),
    (('methane', None), ('hydrogen', None)),
    (('ammonia', None), ('nitricoxide', None)),
    (('nitricoxide', None), ('nitrogendioxide', None)),
    (('nitrogendioxide', None), ('nitricacid', None)),
    (('sulfurdioxide', None), ('sulfurtrioxide', None)),
    (('sulfurtrioxide', None), ('sulfuricacid', None)),
    (('air', None), ('liquidair', None)),
    (('liquidair', None), ('nitrogen', None)),
    (('water', None), ('ic2distilledwater', None)),
    (('benzene', None), ('phenol', None)),
    ((META_ITEM, 5032), (META_ITEM, 6032)),
    ((META_ITEM, 6032), (META_ITEM, 7032)),
    ((META_ITEM, 7032), (META_ITEM, 2032)),
    ((META_ITEM, 2032), (META_ITEM, 17032)),
    ((META_ITEM, 17032), (META_ITEM, 22032)),
    ((META_ITEM, 23032), (META_ITEM, 28032)),
    ((META_ITEM, 26032), (META_ITEM, 27032)),
    ((META_ITEM, 11305), (META_ITEM, 17305)),
    ((META_ITEM, 2910), ('molten.tungsten', None)),
)
VIEWS = ('compact', 'overview')


def resolve_cases(dataset, numbers):
    with dataset._connect() as connection:
        return [(number, resolve(connection, start), resolve(connection, target))
                for number, (start, target) in enumerate(CASES, 1) if not numbers or number in numbers]


async def measure(session, start, target, view):
    arguments = dict(start_id=start, target_id=target, path_selection='material', view=view)
    before = time.perf_counter()
    result = await session.call_tool('trace_processes', arguments)
    seconds = time.perf_counter() - before
    if result.is_error or result.structured_content is None:
        raise RuntimeError(f'{view} trace {start} -> {target} failed: {result.content}')
    reply = result.structured_content
    return reply, {'bytes': len(_json(reply).encode('utf-8')), 'seconds': seconds}


def compare(compact, overview):
    for key in ('paths', 'limit_reasons', 'route', 'truncated'):
        if compact[key] != overview[key]:
            raise ValueError(f'{key} differ between compact and overview')
    exhausted = {'search_state_limit', 'search_work_limit'}.intersection(compact['limit_reasons'])
    if exhausted:
        raise ValueError(f'Search budget exhausted: {sorted(exhausted)}')
    for counter in ('examined_states', 'expansion_work'):
        if compact['search'][counter] != overview['search'][counter]:
            raise ValueError(f'{counter} differs between compact and overview')
    if not compact['paths']:
        raise ValueError('Expected at least one path for this benchmark')
    for view, reply in (('compact', compact), ('overview', overview)):
        if reply['presentation']['view'] != view:
            raise ValueError(f'Expected {view} presentation')
        for table, field in (('resources', 'resource_ids'), ('processes', 'process_ids')):
            required = {key for path in reply['paths'] for key in path[field]}
            missing = required - {row['id'] for row in reply[table]}
            if missing:
                raise ValueError(f'{view} missing {table}: {sorted(missing)}')


async def run(database, numbers):
    dataset = Dataset(database)
    cases = resolve_cases(dataset, numbers)
    parameters = StdioServerParameters(command=sys.executable,
        args=['-m', 'gtnh_data', 'mcp', '--database', str(dataset.path)], env=dict(os.environ))
    rows = []
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write, read_timeout_seconds=420) as session:
            await session.initialize()
            for index, (number, start, target) in enumerate(cases):
                order = VIEWS if index % 2 == 0 else VIEWS[::-1]
                row = dict(case=number, identities=CASES[number - 1], start_id=start, target_id=target, order=order)
                replies = {}
                for view in order:
                    replies[view], row[view] = await measure(session, start, target, view)
                    if replies[view]['snapshot_id'] != dataset.snapshot_id:
                        raise ValueError(f'Case {number}: unexpected snapshot for {view}')
                try:
                    compare(**replies)
                except ValueError as error:
                    raise ValueError(f'Case {number} {start} -> {target}: {error}') from error
                compact = replies['compact']
                row.update(paths=len(compact['paths']), route_status=compact['route']['status'],
                           limit_reasons=compact['limit_reasons'], examined_states=compact['search']['examined_states'],
                           expansion_work=compact['search']['expansion_work'])
                rows.append(row)
    totals = {view: {key: sum(row[view][key] for row in rows) for key in ('bytes', 'seconds')} for view in VIEWS}
    return {'snapshot_id': dataset.snapshot_id, 'cases': rows, 'totals': totals}


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        'Bytes measure minified UTF-8 structuredContent. Seconds time call_tool only. '
        'View order alternates by case. Requires a prepared flow index.'))
    parser.add_argument('database', type=Path)
    parser.add_argument('output', type=Path, help='JSON report')
    parser.add_argument('--case', type=int, action='append', metavar='N', choices=range(1, len(CASES) + 1),
                        help='one-based case number, repeatable (default all)')
    args = parser.parse_args()
    if args.output.exists() and args.output.samefile(args.database):
        parser.error('Report output must differ from the input database')
    report = asyncio.run(run(args.database, args.case))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report['totals']))


if __name__ == '__main__':
    main()
