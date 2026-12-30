import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from gtnh_data import Dataset
from .artifacts import choice, process, resource, slot, snapshot


class TraceDiagnosticsTests(unittest.TestCase):
    def dataset(self, recipes):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        resources = [resource(i) for i in ('a', 'b', 'c', 'd')]
        resources += [resource('tool', registry_name='ggfab:gt.ggfab.d1', metadata=4)]
        group = {'id': 'ores', 'name': 'ores', 'kind': 'ore_dict', 'members': ['a', 'd'], 'provenance': {}}
        return Dataset.import_snapshot(snapshot(root / 'snapshot', resources=resources, processes=recipes,
                                                groups=[group]), root / 'index.sqlite')

    def test_bounds_and_empty_endpoints_agree_across_views_and_searches(self):
        db = self.dataset([process('first', [slot(choice(None, 'ore_dict', group='ores'))], ['b']),
                           process('last', [slot(choice('b'))], ['c'])])
        for selection in ('material', 'shortest', 'diverse'):
            for view in ('overview', 'full', 'compact', 'concise'):
                with self.subTest(selection=selection, view=view):
                    options = dict(view=view, path_selection=selection)
                    result = db.trace_processes(start_id='d', target_id='c', max_depth=1, **options)
                    self.assertIn('depth', result['limit_reasons'])
                    info = result['diagnostics']
                    self.assertEqual(info['status'], 'bounded')
                    self.assertEqual(info['blockers'], [])
                    self.assertEqual(info['start_inputs']['samples'], [{'process_id': 'first', 'blockers': []}])
                    self.assertEqual(info['target_outputs']['samples'], [{'process_id': 'last', 'blockers': []}])
                    result = db.trace_processes(start_id='c', target_id='d', **options)
                    self.assertEqual(result['diagnostics']['status'], 'not_found')
                    self.assertEqual(result['diagnostics']['blockers'],
                                     ['no_matched_start_input', 'no_indexed_target_output'])
                    self.assertNotIn('diagnostics', db.trace_processes(start_id='d', target_id='c', **options))
                    self.assertNotIn('diagnostics', db.trace_processes(start_id='a', target_id='a', **options))

    def test_unresolved_references_are_not_matches_or_claims_about_the_entire_catalogue(self):
        db = self.dataset([
            process('opaque', [slot(choice('a', 'native_unknown'), choice('a', 'unified'))], ['b']),
            process('template', [], ['b'], executable=None,
                    conditions={'dynamic_output': 'unresolved', 'dynamic_inputs': 'unresolved'})])
        info = db.trace_processes(start_id='a', target_id='b', view='overview')['diagnostics']
        self.assertEqual(info['blockers'], ['no_matched_start_input'])
        self.assertEqual(info['unresolved_start_reference_samples'], ['opaque'])
        self.assertFalse(info['start_inputs']['samples'])
        opaque, template = info['target_outputs']['samples']
        self.assertEqual(opaque['unresolved_inputs'], ['native_unknown', 'unified_without_group'])
        self.assertIn('no_supported_consumed_predicate', opaque['blockers'])
        self.assertEqual(template['unresolved_inputs'], ['dynamic_inputs'])
        self.assertIn('unresolved_output', template['blockers'])
        self.assertNotIn('not_executable', template['blockers'])

    def test_non_consuming_matches_disabled_recipes_and_zero_chance_are_local_blockers(self):
        zero = process('zero', [slot(choice('a'))], ['b', 'c'])
        zero['outputs'][0]['chance']['numerator'] = 0
        db = self.dataset([process('presence', [slot(choice('a'), role='presence')], ['b']),
                           process('disabled', [slot(choice('a'))], ['b'], executable=False), zero])
        info = db.trace_processes(start_id='a', target_id='b')['diagnostics']
        disabled, presence, other_output = info['start_inputs']['samples']
        self.assertEqual(disabled['blockers'], ['not_executable'])
        self.assertEqual(presence['blockers'], ['no_consumed_match'])
        self.assertEqual(other_output['blockers'], [])
        self.assertEqual(info['target_outputs']['samples'][-1]['blockers'], ['no_positive_output'])

    def test_unresolved_cofeed_does_not_block_a_known_consumed_match(self):
        db = self.dataset([process('mix', [slot(choice('a')), slot(choice(None, 'native_unknown'))], ['b'])])
        info = db.trace_processes(start_id='a', target_id='c', view='overview')['diagnostics']
        self.assertEqual(info['start_inputs']['samples'], [
            {'process_id': 'mix', 'blockers': [], 'unresolved_inputs': ['native_unknown']}])
        self.assertNotIn('unresolved_start_reference_samples', info)
        self.assertEqual(info['blockers'], ['no_indexed_target_output'])

    def test_filters_and_sample_limits_do_not_imply_a_global_blocker(self):
        db = self.dataset([process(str(i), [slot(choice('b'))], ['c']) for i in reversed(range(6))])
        info = db.trace_processes(start_id='b', target_id='c', required_resource_ids=['a'],
            excluded_resource_ids=['d'], max_tier=1, terminal_artifact_policy='direct_targets_only')['diagnostics']
        self.assertEqual(info['blockers'], [])
        self.assertEqual(info['active_filters'], ['required_resource_ids', 'excluded_resource_ids',
                                                  'tier_filter', 'terminal_artifact_policy'])
        for key in ('start_inputs', 'target_outputs'):
            self.assertTrue(info[key]['has_more'])
            self.assertEqual(info[key]['samples'], [
                {'process_id': str(i), 'blockers': ['tier_excluded'], 'recipe_tier': 'unknown'} for i in range(3)])

    def test_conflicts_skip_recipe_probes(self):
        db = self.dataset([])
        cases = [
            (dict(start_id='a', target_id='b', excluded_group_ids=['ores']), 'start_excluded'),
            (dict(start_id='b', target_id='a', excluded_group_ids=['ores']), 'target_excluded'),
            (dict(start_id='b', target_id='c', excluded_group_ids=['ores'], required_resource_ids=['d']),
             'required_resource_excluded'),
            (dict(start_id='a', target_id='a', required_resource_ids=['c']), 'same_endpoint_requires_intermediate'),
            (dict(start_id='tool', target_id='b', terminal_artifact_policy='direct_targets_only'),
             'terminal_endpoints_incompatible')]
        with patch.object(db._cache.ingredients, 'using_clause', side_effect=AssertionError('unexpected input probe')):
            for options, blocker in cases:
                with self.subTest(options=options):
                    info = db.trace_processes(**options, view='overview')['diagnostics']
                    self.assertEqual(info['blockers'], [blocker])
                    self.assertNotIn('target_outputs', info)

    def test_no_catalogue_counts_on_failed_unprepared_search(self):
        db = self.dataset([process('template', [], ['b'], conditions={'dynamic_output': 'unresolved'})])
        with db._connect() as connection, patch.object(db, '_connect', return_value=nullcontext(connection)):
            statements = []
            connection.set_trace_callback(statements.append)
            for status in (db.flow_index_status(), {'status': 'missing'}):
                with patch.object(db, 'flow_index_status', return_value=status):
                    result = db.trace_processes(start_id='a', target_id='b', path_selection='shortest')
                    expected = 'trace.outputs' if status['status'] == 'ready' else 'trace.coverage'
                    self.assertIn(expected, [row['domain'] for row in result['coverage']])
            self.assertFalse(any("COUNT(*) FROM records WHERE collection='processes'" in sql for sql in statements))
