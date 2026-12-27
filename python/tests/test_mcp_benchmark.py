import asyncio
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from mcp.types import CallToolResult

from gtnh_data import Dataset
from .artifacts import choice, process, resource, slot, snapshot


with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'scripts'), *sys.path]):
    import benchmark_mcp_traces as benchmark


def trace(view):
    return {'presentation': {'view': view}, 'snapshot_id': 'fixture',
            'route': {'status': 'found'}, 'truncated': True, 'limit_reasons': ['path_limit'],
            'search': {'examined_states': 3, 'expansion_work': 9},
            'paths': [{'resource_ids': ['a', 'b'], 'process_ids': [pid]} for pid in ('p', 'q')],
            'resources': [{'id': 'a'}, {'id': 'b'}], 'processes': [{'id': 'p'}, {'id': 'q'}]}


class McpBenchmarkTests(unittest.TestCase):
    def test_stdio_subset_resolves_snapshot_ids_and_rejects_missing_identity(self):
        self.assertEqual(len(set(benchmark.CASES)), 30)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            dataset = Dataset.import_snapshot(snapshot(root / 'snapshot', resources=[
                resource('ore', registry_name=benchmark.META_ITEM, metadata=2910),
                resource('dust', registry_name=benchmark.META_ITEM, metadata=2081),
                resource('tagged', registry_name=benchmark.META_ITEM, metadata=2081, nbt={'type': 'int', 'value': 1}),
            ], processes=[process('extract', [slot(choice('ore'))], ['dust'])]), root / 'index.sqlite')
            self.assertEqual(benchmark.resolve_cases(dataset, [2]), [(2, 'ore', 'dust')])
            with self.assertRaisesRegex(ValueError, 'liquid_naphtha'):
                benchmark.resolve_cases(dataset, [1])
            dataset.rebuild_flow_index()
            report = asyncio.run(benchmark.run(dataset.path, [2]))
            self.assertEqual(report['snapshot_id'], 'fixture')
            row, = report['cases']
            self.assertEqual((row['case'], row['route_status'], row['paths']), (2, 'found', 1))
            for view in benchmark.VIEWS:
                self.assertEqual(report['totals'][view], row[view])
                self.assertGreater(row[view]['bytes'], 0)

    def test_compares_ordered_paths_status_and_limits(self):
        compact = trace('compact')
        overview = trace('overview')
        for field, change in [('paths', {'paths': overview['paths'][::-1]}),
                              ('route', {'route': {'status': 'bounded'}}),
                              ('truncated', {'truncated': False}),
                              ('limit_reasons', {'limit_reasons': []}),
                              ('examined_states', {'search': dict(overview['search'], examined_states=4)}),
                              ('expansion_work', {'search': dict(overview['search'], expansion_work=10)})]:
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                benchmark.compare(compact, {**overview, **change})

    def test_missing_path_records_fail_in_either_view(self):
        for view in ('compact', 'overview'):
            for table, missing in [('resources', 'b'), ('processes', 'q')]:
                replies = {name: trace(name) for name in ('compact', 'overview')}
                replies[view][table].pop()
                with self.subTest(view=view, table=table), self.assertRaisesRegex(ValueError, f'{view}.*{table}.*{missing}'):
                    benchmark.compare(**replies)

    def test_budget_exhaustion_even_when_views_agree(self):
        compact = trace('compact')
        for reason in ('search_state_limit', 'search_work_limit'):
            compact['limit_reasons'] = [reason]
            overview = dict(deepcopy(compact), presentation={'view': 'overview'})
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                benchmark.compare(compact, overview)

    def test_measures_default_structured_content_only_and_surfaces_errors(self):
        session = AsyncMock()
        session.call_tool.side_effect = [
            CallToolResult(content=[], structured_content={'name': 'ż'}),
            CallToolResult(content=[], is_error=True)]
        reply, metrics = asyncio.run(benchmark.measure(session, 'a', 'b', 'compact'))
        session.call_tool.assert_awaited_once_with('trace_processes', {
            'start_id': 'a', 'target_id': 'b', 'view': 'compact', 'path_selection': 'material'})
        self.assertEqual(reply, {'name': 'ż'})
        self.assertEqual(metrics['bytes'], len('{"name":"ż"}'.encode('utf-8')))
        self.assertGreaterEqual(metrics['seconds'], 0)
        with self.assertRaisesRegex(RuntimeError, 'overview'):
            asyncio.run(benchmark.measure(session, 'a', 'b', 'overview'))
