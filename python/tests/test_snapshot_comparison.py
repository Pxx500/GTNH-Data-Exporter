import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gtnh_data import Dataset, DatasetError
from gtnh_data.registry import SnapshotRegistry
from .artifacts import choice, process, resource, slot, snapshot


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.registry = SnapshotRegistry(self.root / 'registry')
        self.pair = dict(snapshot_id='a', other_snapshot_id='b')
        self.path = dict(process_ids=['p'], path_resource_ids=['a-ore', 'a-dust'])

    def capture(self, label, *, copies=1, tag='int', amount=1, member=True, disabled=False, speed=20, catalyst=None):
        ore, dust, alias = (label + '-' + key for key in ('ore', 'dust', 'alias'))
        resources = [resource(ore, registry_name='test:ore'), resource(alias, registry_name='test:alias'),
                     resource(dust, registry_name='test:dust', nbt={'type': tag, 'value': 1})]
        group = {'id': 'unified:' + ore, 'kind': 'unified', 'name': ore, 'members': [ore, alias] if member else [ore],
                 'provenance': {}}
        records = []
        for i in range(copies):
            recipe = process(('p' if label == 'a' else 'q') + (str(i) if i else ''),
                             [slot(choice(ore, 'unified', group=group['id'], amount=amount))], [dust],
                             executable=not disabled)
            recipe.update(display_name=label, duration_ticks=speed)
            if catalyst:
                ref = {'type': 'item_stack', 'amount': 0, 'resource_id': label + '-' + catalyst}
                recipe.update(family='gregtech:assembly_line', conditions={
                    'native_metadata': {'catalyst': [ref]}, 'special_items': ref,
                    'research': {'resource_id': dust}, 'opaque': {'resource_id': 'a-ore'}})
            recipe['provenance']['index'] = i + ord(label)
            records.append(recipe)
        db = Dataset.import_snapshot(snapshot(self.root / label, id=label, resources=resources,
                                     groups=[group], processes=records), self.root / (label + '.sqlite'))
        self.registry.register_snapshot(database_path=str(db.path), name=label)

    def compare(self, **args):
        return self.registry.compare_snapshots(**self.pair, **args)

    def test_renumbering_and_duplicate_multiset(self):
        self.capture('a', copies=3)
        self.capture('b')
        result = self.compare(output_id='a-dust', limit=1)
        self.assertEqual(result['common_count'], 1)
        self.assertEqual(result['only_here_count'], 2)
        self.assertEqual(result['only_here'], ['p1'])
        self.assertTrue(result['samples_truncated'])
        path = self.compare(**self.path)
        self.assertEqual(path['other_path_resource_ids'], ['b-ore', 'b-dust'])
        self.assertEqual(path['steps'][0]['other_process_ids'], ['q'])

    def test_changed_amount_speed_and_eligibility_are_not_identical(self):
        self.capture('a')
        self.capture('b', amount=2, speed=16, disabled=True)
        result = self.compare(output_id='a-dust')
        self.assertEqual((result['only_here'], result['only_there']), (['p'], ['q']))
        step, = self.compare(**self.path)['steps']
        self.assertEqual(step['status'], 'other_transitions')
        self.assertFalse(step['candidates'][0]['executable'])
        self.assertEqual(step['candidates'][0]['different_fields'], ['duration_ticks', 'executable', 'inputs'])

    def test_typed_native_references_follow_identities_and_opaque_values_are_literal(self):
        self.capture('a', catalyst='ore')
        self.capture('b', catalyst='ore')
        self.assertEqual(self.compare(output_id='a-dust')['status'], 'equal')
        self.capture('c', catalyst='alias')
        self.pair['other_snapshot_id'] = 'c'
        self.assertEqual(self.compare(**self.path)['steps'][0]['candidates'][0]['different_fields'], ['conditions'])

    def test_removed_group_member_breaks_only_that_transition(self):
        self.capture('a')
        self.capture('b', member=False)
        self.assertEqual(self.compare(output_id='a-dust')['status'], 'different')
        step, = self.compare(**self.path)['steps']
        self.assertEqual(step['candidates'][0]['different_fields'], ['inputs'])
        alias = dict(self.path, path_resource_ids=['a-alias', 'a-dust'])
        self.assertEqual(self.compare(**alias)['steps'][0]['status'], 'no_matching_transition')

    def test_typed_nbt_distinguishes_same_numeric_value(self):
        self.capture('a')
        self.capture('b', tag='byte')
        self.assertEqual(self.compare(output_id='a-dust')['status'], 'output_identity_absent')
        result = self.compare(**self.path)
        self.assertEqual(result['steps'][0]['status'], 'resource_identity_absent')
        self.assertIsNone(result['other_path_resource_ids'][1])

    def test_bounds_cannot_report_absence(self):
        self.capture('a')
        self.capture('b', copies=2)
        with patch('gtnh_data.snapshot_comparison.PRODUCER_LIMIT', 1):
            self.assertEqual(self.compare(output_id='a-dust')['status'], 'producer_limit')
            self.assertEqual(self.compare(**self.path)['steps'][0]['status'], 'producer_limit')

    def test_invalid_queries(self):
        self.capture('a')
        self.capture('b')
        for args in ({}, dict(output_id='missing'), dict(self.path, output_id='a-dust'),
                     dict(self.path, process_ids=[]), dict(self.path, path_resource_ids=['a-ore']),
                     dict(self.path, path_resource_ids=['a-dust', 'a-ore']),
                     dict(self.path, limit=True), dict(self.path, limit=51)):
            with self.subTest(args=args), self.assertRaises(DatasetError):
                self.compare(**args)
        with self.assertRaises(DatasetError):
            self.registry.compare_snapshots(snapshot_id='a', other_snapshot_id='a', **self.path)
