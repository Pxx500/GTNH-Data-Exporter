import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from gtnh_data import Dataset, DatasetError
from .artifacts import choice, process, resource, slot, snapshot


class ProcessBatchTests(unittest.TestCase):
    def dataset(self, processes, **collections):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        capture = snapshot(root / 'snapshot', processes=processes, **collections)
        return Dataset.import_snapshot(capture, root / 'index.sqlite')

    def test_ordered_inspections_with_only_literal_resource_identities(self):
        resources = [resource(id) for id in ('ore', 'alias', 'water', 'tool', 'dust', 'byproduct', 'plate')]
        resources[0].update(display_name='Raw Ore', metadata=7, material_facts={'status': 'unassociated'},
                            nbt={'type': 'compound', 'value': {'grade': {'type': 'byte', 'value': 1}}})
        resources[2].update(kind='fluid', metadata=None)
        group = {'id': 'ores', 'kind': 'ore_dict', 'name': 'oreTest', 'members': ['ore', 'group-only'],
                 'provenance': {}}
        crush = process('z-crush', [
            slot(choice('ore', 'ore_dict', group='ores'), choice('alias')),
            slot(choice(None, 'ore_dict', group='ores')), slot(choice('water', amount=10)),
            slot(choice('tool'), role='presence')], ['dust', 'byproduct'], family='gregtech:crusher')
        crush['outputs'][1]['chance'] = {'numerator': 1, 'denominator': 4}
        crush['provenance']['owner'] = 'GTRecipe'
        finish = process('a-finish', [slot(choice('dust')), slot(choice('tool'), role='tool')], ['plate'],
                         family='gregtech:gt.recipe.eyeofharmony',
                         conditions={'special_items': {'type': 'tectech.recipe.EyeOfHarmonyRecipe'}})
        finish['provenance']['owner'] = 'GTRecipe'
        dataset = self.dataset([crush, finish], resources=resources + [resource('group-only')], groups=[group])

        result = dataset.get_processes(['z-crush', 'a-finish'])
        self.assertEqual(result['snapshot_id'], dataset.snapshot_id)
        self.assertEqual([row['item'] for row in result['items']], [crush, finish])
        first, second = result['items']
        self.assertNotIn('projection_issue', first)
        self.assertEqual(first['recipe_tier']['name'], 'ULV')
        self.assertEqual(second['recipe_tier']['status'], 'unknown')
        self.assertEqual(second['projection_issue'], dataset.get_process('a-finish')['projection_issue'])
        fields = ('display_name', 'id', 'kind', 'registry_name', 'metadata', 'nbt')
        self.assertEqual(result['resources'], [{field: row[field] for field in fields}
                                               for row in sorted(resources, key=lambda row: row['id'])])

    def test_transition_uses_captured_predicates_including_group_nbt_and_zero_chances(self):
        tagged = resource('tagged', registry_name='test:ore', nbt={'type': 'int', 'value': 1})
        plain = resource('plain', registry_name='test:ore')
        anchor = resource('wildcard', registry_name='test:ore', metadata=32767)
        group = {'id': 'ores', 'kind': 'ore_dict', 'name': 'ores', 'members': ['wildcard'], 'provenance': {}}
        grouped = choice('tagged', 'ore_dict', group='ores')
        grouped['match']['nbt_sensitive'] = True
        insensitive = choice('plain')
        insensitive['match']['nbt_sensitive'] = False
        wildcard = choice('wildcard', 'wildcard')
        zero = dict(choice('plain'), consumption_chance={'numerator': 0, 'denominator': 1})
        first = process('first', [slot(grouped, insensitive, wildcard), slot(zero),
            slot(choice('plain'), role='presence')], ['plain', 'dust'])
        first['outputs'][0]['chance']['numerator'] = 0
        last = process('last', [slot(choice('dust'))], ['plate'])
        dataset = self.dataset([first, last], resources=[plain, tagged, anchor, resource('dust'), resource('plate')],
                               groups=[group])
        result = dataset.get_processes(['first', 'last'], path_resource_ids=['tagged', 'dust', 'plate'])
        start, finish = [item['transition'] for item in result['items']]
        self.assertEqual(start['matching_inputs'], [
            {'slot_index': 0, 'choice_index': 0, 'consumes': True},
            {'slot_index': 0, 'choice_index': 1, 'consumes': True}])
        self.assertEqual(start['output_indices'], [1])
        self.assertTrue(start['potential_flow'] and finish['potential_flow'])
        probe = dataset.get_processes(['first'], path_resource_ids=['plain', 'plain'])['items'][0]['transition']
        self.assertFalse(probe['potential_flow'])
        self.assertEqual([(i['choice_index'], i['consumes']) for i in probe['matching_inputs']],
                         [(1, True), (2, True), (0, False), (0, False)])
        self.assertFalse(dataset.get_processes(['last'], path_resource_ids=['plain', 'plate'])
                         ['items'][0]['transition']['potential_flow'])
        for invalid in ([], ['plain'], ['plain', 'absent'], 'ab', ['plain', None]):
            with self.subTest(path=invalid), self.assertRaises(DatasetError):
                dataset.get_processes(['first'], path_resource_ids=invalid)

    def test_invalid_or_missing_process_ids_reject_the_whole_batch(self):
        dataset = self.dataset([process('known', [], [])])
        for ids in (None, 'known', {'known'}, [], [''], ['  '], ['known', None], [False], [[]],
                    ['known', 'known'], [str(i) for i in range(51)]):
            with self.subTest(ids=ids), self.assertRaisesRegex(DatasetError, '1 to 50 unique process IDs'):
                dataset.get_processes(ids)
        with self.assertRaisesRegex(DatasetError, 'Unknown processes ID: missing'):
            dataset.get_processes(['known', 'missing'])
        self.assertEqual(dataset.get_processes(['known'])['resources'], [])

    def test_maximum_batch_uses_one_transaction_and_two_bulk_reads(self):
        ids = [str(i) for i in range(50)]
        dataset = self.dataset([process(id, [], [id]) for id in ids], resources=[resource(id) for id in ids])
        connect = dataset._connect
        statements = []

        @contextmanager
        def traced_connection():
            with connect() as connection:
                self.assertTrue(connection.in_transaction)
                connection.set_trace_callback(statements.append)
                yield connection

        with patch.object(dataset, '_connect', side_effect=traced_connection) as opened:
            result = dataset.get_processes(ids)
        opened.assert_called_once_with()
        self.assertEqual([sql.split()[0].upper() for sql in statements], ['SELECT', 'SELECT', 'COMMIT'])
        self.assertEqual([row['item']['id'] for row in result['items']], ids)
        self.assertEqual(len(result['resources']), 50)
