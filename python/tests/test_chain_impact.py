import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gtnh_data import Dataset, DatasetError
from gtnh_data.registry import SnapshotRegistry
from .artifacts import choice, process, resource, slot, snapshot


class ChainImpactTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.registry = SnapshotRegistry(self.root / 'registry')

    def add(self, name, recipes, *, resources=None, groups=()):
        source = snapshot(self.root / name, id=name, processes=recipes, groups=groups,
                          resources=resources or [resource(i) for i in ('a', 'b', 'c', 'd')])
        db = Dataset.import_snapshot(source, self.root / (name + '.sqlite'))
        self.registry.register_snapshot(database_path=str(db.path), name=name)

    def impact(self, **args):
        defaults = dict(snapshot_id='old', other_snapshot_id='new', start_id='a', target_id='b')
        return self.registry.analyze_chain_impact(**(defaults | args))

    def test_reverse_detects_new_route_even_when_original_has_no_path(self):
        self.add('old', [])
        self.add('new', [process('q', [slot(choice('z'))], ['y'])],
                 resources=[resource('z', registry_name='test:a'), resource('y', registry_name='test:b')])
        for mode in ('shortest', 'diverse', 'material'):
            with self.subTest(mode=mode):
                result = self.impact(path_selection=mode)
                self.assertEqual(result['forward']['route_status'], 'not_found')
                self.assertIn('diagnostics', result['forward'])
                reverse = result['reverse']
                self.assertEqual((reverse['start_id'], reverse['target_id']), ('z', 'y'))
                self.assertEqual(reverse['path_counts'], {'missing_transition': 1})
                self.assertEqual(reverse['findings'][0]['status'], 'no_matching_transition')

    def test_absent_endpoint_is_not_a_failed_reverse_search(self):
        self.add('old', [process('p', [slot(choice('a'))], ['b'])])
        self.add('new', [], resources=[resource('a'), resource('b', nbt={'type': 'int', 'value': 1})])
        result = self.impact()
        self.assertEqual(result['forward']['findings'][0]['status'], 'resource_identity_absent')
        self.assertEqual(result['reverse']['route_status'], 'endpoint_identity_absent')
        self.assertIsNone(result['reverse']['target_id'])

    def test_quantity_change_and_original_indices_across_renumbering(self):
        old = process('p', [slot(choice('a')), slot(choice('c'))], ['b'])
        new = process('q', [slot(choice('x')), slot(choice('c', amount=3))], ['b'])
        new['duration_ticks'] = 35
        new['outputs'][0]['amount'] = 2
        self.add('old', [old])
        self.add('new', [new], resources=[resource('x', registry_name='test:a'), resource('c'), resource('b')])
        result = self.impact()
        step, = result['forward']['findings']
        self.assertEqual(step['candidate']['id'], 'q')
        self.assertEqual(step['duration_ticks'], [20, 35])
        self.assertEqual(step['output_changes']['samples'][0]['there']['amount'], 2)
        self.assertEqual(step['path_indices'], [0])
        self.assertEqual(step['source']['registration'], 'not_captured')
        changed, = step['input_slots']['samples']
        self.assertEqual(changed['slot_index'], 1)
        self.assertEqual(changed['status'], 'different_captured_options')
        self.assertEqual(changed['only_here']['samples'][0]['amount'], 1)
        self.assertEqual(changed['only_here']['samples'][0]['other_resource_id'], 'c')
        self.assertEqual(changed['only_there']['samples'][0]['amount'], 3)
        self.assertEqual(result['reverse']['findings'][0]['duration_ticks'], [35, 20])

    def test_group_and_explicit_choices_can_resolve_to_the_same_concrete_inputs(self):
        group = {'id': 'ores', 'name': 'ores', 'kind': 'ore_dict', 'members': ['a', 'c'], 'provenance': {}}
        self.add('old', [process('p', [slot(choice('a', 'ore_dict', group='ores'))], ['b'])], groups=[group])
        self.add('new', [process('q', [slot(choice('c'), choice('a'))], ['b'])])
        sample = self.impact()['forward']['findings'][0]['input_slots']['samples'][0]
        self.assertEqual(sample['status'], 'same_captured_options')
        self.assertEqual(sample['choice_counts'], [1, 2])
        with patch('gtnh_data.chain_impact.OPTION_LIMIT', 1):
            sample = self.impact()['forward']['findings'][0]['input_slots']['samples'][0]
            self.assertEqual(sample['status'], 'unresolved_or_option_limit')

    def test_group_change_even_when_raw_process_and_group_id_stay_identical(self):
        for name, members in [('old', ['a']), ('new', ['a', 'd'])]:
            group = {'id': 'ores', 'name': 'ores', 'kind': 'ore_dict', 'members': members, 'provenance': {}}
            self.add(name, [process('p', [slot(choice('a', 'ore_dict', group='ores'))], ['b'])], groups=[group])
        row = self.impact()['forward']['findings'][0]['input_slots']['samples'][0]
        self.assertEqual(row['only_there']['samples'][0]['resource_id'], 'd')
        self.assertEqual(row['only_there']['samples'][0]['other_resource_id'], 'd')

    def test_added_ingredient_identity_distinguished_from_a_changed_predicate(self):
        self.add('old', [process('p', [slot(choice('a'))], ['b'])])
        self.add('new', [process('q', [slot(choice('a'), choice('extra'))], ['b'])],
                 resources=[resource(i) for i in ('a', 'b', 'extra')])
        step, = self.impact()['forward']['findings']
        added, = step['input_slots']['samples'][0]['only_there']['samples']
        self.assertEqual(added['registry_name'], 'test:extra')
        self.assertIsNone(added['other_resource_id'])

    def test_group_and_wildcard_count_a_new_catalog_variant_once(self):
        group = {'id': 'logs', 'name': 'logs', 'kind': 'ore_dict', 'members': ['any'], 'provenance': {}}
        resources = [resource('a'), resource('b'), resource('any', registry_name='test:a', metadata=32767)]
        grouped = choice('any', 'ore_dict', group='logs')
        wildcard = choice('any', 'wildcard')
        self.add('old', [process('p', [slot(grouped, wildcard)], ['b'])], groups=[group], resources=resources)
        self.add('new', [process('q', [slot(wildcard, grouped)], ['b'])], groups=[group],
                 resources=resources + [resource('variant', registry_name='test:a', metadata=4)])
        sample, = self.impact()['forward']['findings'][0]['input_slots']['samples']
        self.assertEqual(sample['only_here']['count'], 0)
        self.assertEqual(sample['only_there']['count'], 1)
        added, = sample['only_there']['samples']
        self.assertEqual(added['metadata'], 4)
        self.assertIsNone(added['other_resource_id'])

    def test_ambiguous_alternatives_do_not_imply_a_specific_edit(self):
        self.add('old', [process('p', [slot(choice('a'))], ['b'])])
        self.add('new', [process(str(i), [slot(choice('a', amount=i))], ['b']) for i in range(2, 8)])
        step, = self.impact()['forward']['findings']
        self.assertEqual(step['comparison'], 'ambiguous_candidates')
        self.assertEqual(step['candidate_count'], 6)
        self.assertTrue(step['samples_truncated'])
        self.assertNotIn('candidate', step)
        with patch('gtnh_data.chain_impact.INSPECTION_LIMIT', 2):
            forward = self.impact()['forward']
            self.assertEqual(forward['path_counts'], {'incomplete': 1})
            self.assertEqual(forward['findings'][0]['status'], 'inspection_limit')

    def test_opaque_text_remains_a_visible_difference(self):
        for name in ('old', 'new'):
            facts = {'native_metadata': {'entry': {'status': 'uninterpreted', 'type': 'Tool', 'native_text': name}}}
            self.add(name, [process('p', [slot(choice('a'))], ['b'], conditions=facts)])
        step, = self.impact()['forward']['findings']
        self.assertEqual(step['condition_evidence'], 'uninterpreted_native_text_only')
        self.assertEqual(step['condition_keys'], ['native_metadata'])

    def test_missing_steps_are_counted_beyond_sample_limit(self):
        self.add('old', [process('p', [slot(choice('a'))], ['c']), process('q', [slot(choice('c'))], ['b'])])
        self.add('new', [])
        result = self.impact(limit=1)['forward']
        self.assertEqual(result['omitted_findings'], 1)
        self.assertEqual(result['step_counts'], {'no_matching_transition': 2})
        self.assertEqual(result['path_counts'], {'missing_transition': 1})

    def test_invalid_queries(self):
        for name in ('old', 'new'):
            self.add(name, [])
        for args in (dict(limit=True), dict(max_paths=21), dict(other_snapshot_id='old'),
                     dict(target_id='invalid'), dict(path_selection='wrong')):
            with self.subTest(args=args), self.assertRaises(DatasetError):
                self.impact(**args)
