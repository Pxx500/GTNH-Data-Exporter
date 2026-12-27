import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gtnh_data import Dataset
from .artifacts import choice, process, resource, slot, snapshot


class TraceOverviewTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        group = {'id': 'ores', 'name': 'ores', 'kind': 'ore_dict', 'members': ['a', 'alias'], 'provenance': {}}
        recipes = [process('crush', [slot(choice('a', 'ore_dict', group='ores')), slot(choice('water'))],
                           ['waste', 'dust']), process('smelt', [slot(choice('dust'))], ['b'])]
        source = snapshot(root / 'snapshot', resources=[resource(i) for i in ('a', 'alias', 'water', 'dust', 'waste', 'b')],
                          processes=recipes, groups=[group])
        self.db = Dataset.import_snapshot(source, root / 'index.sqlite')
        self.addCleanup(self.db.shutdown_trace_searches)

    def test_all_searches_preserve_witnesses_without_graph_assembly(self):
        for mode in ('diverse', 'shortest', 'material'):
            for overrides in ({}, {'max_depth': 1}, {'excluded_group_ids': ['ores']}, {'target_id': 'alias'}):
                args = dict(start_id='alias', target_id='b', path_selection=mode) | overrides
                with self.subTest(args=args):
                    full = self.db.trace_processes(**args)
                    with patch.object(self.db, '_cycles', side_effect=AssertionError('constructed full graph')):
                        overview = self.db.trace_processes(**args, view='overview')
                    for field in ('route', 'paths', 'truncated', 'limit_reasons', 'tier_filter', 'group_exclusions'):
                        self.assertEqual(overview[field], full[field], field)
                    self.assertNotIn('edges', overview)
                    self.assertNotIn('leaves', overview)
                    if not overrides:
                        self.assertEqual({r['id'] for r in overview['resources']}, {'alias', 'dust', 'b'})
                        self.assertEqual({p['id'] for p in overview['processes']}, {'crush', 'smelt'})
                        if mode == 'material':
                            self.assertEqual(overview['path_details'][0]['secondary_output_process_ids'], ['crush'])
                        path = overview['paths'][0]
                        batch = self.db.get_processes(path['process_ids'], path_resource_ids=path['resource_ids'])
                        self.assertIn('alias', {r['id'] for r in batch['resources']})
                        self.assertIn('water', {r['id'] for r in batch['resources']})
                        self.assertTrue(all(i['transition']['potential_flow'] for i in batch['items']))
