import tempfile
import unittest
import json
import os
from unittest.mock import patch
from copy import deepcopy
from pathlib import Path

from gtnh_data import Dataset, DatasetError
from gtnh_data.matching import choice_resources
from .artifacts import choice, process, resource, slot, snapshot


class DatasetTests(unittest.TestCase):
    def acquisition_trace_fixture(self, name, *, verified=True, change=None):
        rows = [resource(id) for id in ('start', 'mined', 'normal', 'other', 'external', 'tool', 'target')]
        rows[0]['nbt'] = {'type': 'compound', 'value': {'grade': {'type': 'byte', 'value': 1}}}
        mining = process('a-mine', [slot(choice('start')), slot(choice('external', amount=4)),
            slot(choice('tool'), role='presence')], ['mined'], family='gregtech:gt.recipe.spaceMining',
            conditions={'native_metadata': {'unparsed key': {
                'type': 'gtnhintergalactic.recipe.SpaceMiningData', 'status': 'uninterpreted'}}})
        mining['provenance'].update(owner='GTRecipe', map='gt.recipe.spaceMining')
        recipes = [mining, process('b-make', [slot(choice('start'))], ['normal']),
            process('c-make', [slot(choice('start'))], ['other']),
            process('a-finish', [slot(choice('mined'))], ['target']),
            process('b-finish', [slot(choice('normal'))], ['target']),
            process('c-finish', [slot(choice('other'))], ['target'])]
        cohort = {'id': 'gtnhintergalactic', 'version': '5.09.54.221',
            'source': 'gregtech-5.09.54.221.jar',
            'sha256': '60ceb229cd894dd28393efb6d0013de2835289eeef6fcf84ad3e17a6475baf5b' if verified else 'unchecked'}
        if change:
            change(rows, recipes, cohort)
        capture = snapshot(self.root / name, resources=rows, processes=recipes)
        manifest = json.loads((capture / 'manifest.json').read_text())
        manifest['pack']['mods'] = [cohort]
        (capture / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        return Dataset.import_snapshot(capture, self.root / (name + '.sqlite')), rows, recipes

    def test_material_presentation_moves_verified_acquisition_after_retained_alternatives(self):
        unchecked, _, _ = self.acquisition_trace_fixture('acquisition-unchecked', verified=False)
        baseline = unchecked.trace_processes(start_id='start', target_id='target', path_selection='material')
        dataset, rows, recipes = self.acquisition_trace_fixture('acquisition-verified')
        result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material')
        self.assertEqual([p['process_ids'] for p in result['paths']],
            [['b-make', 'b-finish'], ['c-make', 'c-finish'], ['a-mine', 'a-finish']])
        self.assertEqual({json.dumps(p, sort_keys=True) for p in result['paths']},
                         {json.dumps(p, sort_keys=True) for p in baseline['paths']})
        self.assertEqual(result['route']['process_ids'], result['paths'][0]['process_ids'])
        self.assertEqual(result['route']['resource_ids'], result['paths'][0]['resource_ids'])
        for detail in result['path_details']:
            self.assertEqual(detail['target_process_id'], result['paths'][detail['path_index']]['process_ids'][-1])
        for branch in result['branch_coverage']:
            for index in branch['path_indices']:
                self.assertEqual(result['paths'][index]['process_ids'][-1], branch['target_process_id'])
        self.assertEqual({p['id']: p for p in result['processes']}, {p['id']: p for p in recipes})
        self.assertEqual(next(r for r in result['resources'] if r['id'] == 'start'), rows[0])
        for field in ('resources', 'processes', 'edges', 'leaves', 'cycles', 'limit_reasons', 'recipe_tiers'):
            self.assertEqual(result[field], baseline[field])
        self.assertEqual(result['search']['prepared_index']['counts'], baseline['search']['prepared_index']['counts'])
        for value in (result, baseline):
            value['search'].pop('distance_seconds', None)
            value['search'].pop('prepared_index')
        self.assertEqual(result['search'], baseline['search'])
        self.assertEqual(result['path_ordering']['original_path_indices'], [1, 2, 0])
        self.assertEqual(result['path_ordering']['acquisition_paths'], 1)
        self.assertTrue(result['path_ordering']['changed'])
        compact = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', view='compact')
        for field in ('route', 'paths', 'path_details', 'branch_coverage', 'processes', 'path_ordering'):
            self.assertEqual(compact[field], result[field])

    def test_acquisition_ordering_uses_current_owner_and_specific_native_model(self):
        cases = ('223', '225', 'unchecked_version', 'bad_hash', 'bad_source', 'other_model', 'eye_of_harmony')
        for case in cases:
            with self.subTest(case=case):
                def change(rows, recipes, cohort):
                    if case in ('223', '225'):
                        cohort['version'] = '5.09.54.' + case
                        cohort['source'] = 'gregtech-' + cohort['version'] + '.jar'
                        cohort['sha256'] = ('1d6147a3c41fe624d49b8748971be13d93ea34d1206de83704d03d06a49ffeb2'
                            if case == '223' else '5bd8e63070cf1f70785111e5329c58dcc3afaef38c413755958c633bae0b2337')
                    elif case == 'unchecked_version':
                        cohort['version'] = '5.09.54.227'
                    elif case == 'bad_hash':
                        cohort['sha256'] = 'unchecked'
                    elif case == 'bad_source':
                        cohort['source'] = ''
                    elif case == 'other_model':
                        recipes[0]['conditions']['native_metadata']['unparsed key']['type'] += 'Other'
                    else:
                        recipes[0]['family'] = 'gregtech:gt.recipe.eyeofharmony'
                        recipes[0]['provenance']['map'] = 'gt.recipe.eyeofharmony'
                        recipes[0]['conditions']['special_items'] = {'type': 'tectech.recipe.EyeOfHarmonyRecipe'}
                dataset, _, _ = self.acquisition_trace_fixture('acquisition-' + case, change=change)
                result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material')
                verified = case in ('223', '225', 'unchecked_version')
                self.assertEqual(result['paths'][0]['process_ids'][0], 'b-make' if verified else 'a-mine')
                if case in ('other_model', 'eye_of_harmony'):
                    self.assertIn('path_ordering', result)
                    ordering = result['path_ordering']
                    self.assertEqual(ordering['policy'], 'unchanged_material_order')
                    self.assertFalse(ordering['changed'])
                    self.assertEqual(ordering['original_path_indices'], [0, 1, 2])
                    self.assertEqual(ordering['classification_visits']['processes'], len(result['processes']))
                    self.assertEqual(ordering['classification_visits']['process_references'],
                                     sum(len(path['process_ids']) for path in result['paths']))
                else:
                    ordering = result['path_ordering']
                    self.assertEqual(ordering['source_evidence']['status'], 'verified' if verified else 'unknown')
                    self.assertEqual(ordering['unknown_role_paths'], 0 if verified else 1)
                    self.assertEqual(ordering['acquisition_paths'], int(verified))
                    self.assertEqual(ordering['acquisition_changed'], verified)

    def test_acquisition_presentation_preserves_only_direct_and_other_selector_paths(self):
        dataset, _, recipes = self.acquisition_trace_fixture('acquisition-direct')
        for arguments in ({'target_id': 'mined'}, {'target_id': 'target', 'required_resource_ids': ['mined']}):
            with self.subTest(arguments=arguments):
                result = dataset.trace_processes(start_id='start', path_selection='material', **arguments)
                self.assertEqual(len(result['paths']), 1)
                self.assertEqual(result['paths'][0]['process_ids'][0], 'a-mine')
                self.assertFalse(result['path_ordering']['changed'])
                self.assertEqual(result['path_ordering']['acquisition_paths'], 1)
        for policy in ('shortest', 'diverse'):
            result = dataset.trace_processes(start_id='start', target_id='target', path_selection=policy)
            self.assertEqual(result['paths'][0]['process_ids'], ['a-mine', 'a-finish'])
            self.assertNotIn('path_ordering', result)
        self.assertEqual(dataset.get_process('a-mine')['item'], recipes[0])
        self.assertIn(recipes[0], dataset.find_processes(input_id='start', output_id='mined')['items'])

    def test_concise_trace_omits_only_declared_resource_metadata_and_keeps_full_lookup(self):
        rows = [resource(id) for id in ('start', 'alias', 'unembedded', 'coolant', 'circuit', 'target', 'offcut')]
        rows[0].update(nbt={'type': 'compound', 'value': {'grade': {'type': 'byte', 'value': 1}}},
                       provenance={}, material_facts={'schema_version': 1, 'status': 'unassociated'})
        rows[1]['material_facts'] = None
        rows[2]['material_facts'] = {'status': 'unassociated'}
        rows[3].update(kind='fluid', metadata=None)
        rows[5].update(display_name='Target α', material_facts={},
                       nbt={'type': 'compound', 'value': {'serial': {'type': 'long', 'value': '9223372036854775807'}}})
        groups = [{'id': 'substrates', 'kind': 'ore_dict', 'name': 'fixtureSubstrates',
                   'members': ['start', 'alias', 'unembedded'], 'provenance': {'owner': 'fixture'}}]
        recipe = process('make', [slot(choice('start', mode='ore_dict', group='substrates'), choice('alias', amount=2)),
                                  slot(choice('coolant', amount=7)), slot(choice('circuit'), role='presence')],
                         ['target', 'offcut', 'start'], conditions={'cleanroom': True, 'native_setting': 2})
        recipe['outputs'][1]['chance'] = {'numerator': 1, 'denominator': 4}
        recipe['provenance']['native_declaration'] = {'amount_decimal': '747788239373172480'}
        coverage = [{'id': 'source-gap', 'domain': 'acquisition', 'status': 'partial', 'records': 1,
                     'reason': 'Fixture has no captured inventory source', 'provenance': {'owner': 'fixture'}}]
        dataset = Dataset.import_snapshot(snapshot(self.root / 'concise', resources=rows, groups=groups,
                                                    processes=[recipe], coverage=coverage), self.root / 'concise.sqlite')
        arguments = {'start_id': 'start', 'target_id': 'target', 'path_selection': 'material'}

        def trace(**options):
            result = Dataset(dataset.path).trace_processes(**arguments, **options)
            result['search'].pop('distance_seconds', None)
            return result

        full = trace()
        self.assertEqual(trace(view='full'), full)
        compact = trace(view='compact')
        self.assertNotIn('presentation', full)
        self.assertEqual(compact['presentation']['view'], 'compact')
        self.assertEqual(compact['presentation']['omitted_counts']['resources'], 1)
        self.assertEqual(compact['processes'], [recipe])
        self.assertEqual(compact['coverage'], coverage)
        self.assertTrue(compact['cycles'])
        self.assertTrue(compact['branch_coverage'])
        self.assertTrue(compact['path_details'])
        for row in compact['resources']:
            self.assertEqual(row, next(native for native in rows if native['id'] == row['id']))
        concise = trace(view='concise')
        expected = deepcopy(compact)
        expected['resources'] = [{key: value for key, value in row.items() if key not in ('material_facts', 'provenance')}
                                 for row in compact['resources']]
        expected['presentation'].update(
            view='concise', resource_record_scope='resource_records_with_explicit_metadata_omissions',
            omitted_resource_field_counts={'material_facts': 3, 'provenance': 6},
            resource_detail_notice='Resource material_facts and provenance are omitted. '
                                   'Resolve exact resource IDs in the same snapshot for full records.')
        self.assertEqual(concise, expected)
        self.assertEqual(trace(view='compact'), compact)
        self.assertEqual(trace(), full)
        for native in rows:
            self.assertEqual(dataset.get_resource(native['id'])['item'], native)
        with self.assertRaisesRegex(DatasetError, 'view must be full, compact, concise or overview'):
            dataset.trace_processes(**arguments, view='brief')

    def cutter_trace_fixture(self, name, *, change=None, cohort=None):
        rows = [resource(id) for id in ('start', 'middle', 'item-feed', 'fluid-feed', 'circuit', 'target', 'offcut')]
        next(row for row in rows if row['id'] == 'fluid-feed').update(kind='fluid', metadata=None)
        next(row for row in rows if row['id'] == 'item-feed')['nbt'] = {
            'type': 'compound', 'value': {'grade': {'type': 'byte', 'value': 1}}}
        cutter = process('cut', [slot(choice('item-feed')), slot(choice('fluid-feed', amount=7)),
                                 slot(choice('circuit'), role='presence')], ['target', 'offcut'],
                         family='gregtech:gt.recipe.cuttingsaw')
        cutter['provenance'].update(owner='GTRecipe', map='gt.recipe.cuttingsaw',
                                    map_class='gregtech.api.recipe.RecipeMap', recipe_class='gregtech.api.util.GTRecipe')
        cutter['outputs'][0]['amount'] = 16
        cutter['outputs'][1]['amount'] = 4
        recipes = [process('fluid-maker', [slot(choice('start'))], ['fluid-feed']),
                   process('item-stage', [slot(choice('start'))], ['middle']),
                   process('item-maker', [slot(choice('middle'))], ['item-feed']), cutter]
        if change:
            change(rows, recipes)
        capture = snapshot(self.root / name, resources=rows, processes=recipes)
        if cohort is not None:
            manifest = json.loads((capture / 'manifest.json').read_text())
            manifest['pack']['mods'] = [cohort]
            (capture / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        dataset = Dataset.import_snapshot(capture, self.root / f'{name}.sqlite')
        return dataset, recipes

    def test_acquisition_and_cutter_preferences_have_one_composed_permutation(self):
        def change(rows, recipes):
            recipes[1]['family'] = 'gregtech:gt.recipe.spaceMining'
            recipes[1]['provenance'].update(owner='GTRecipe', map='gt.recipe.spaceMining')
            recipes[1]['conditions']['native_metadata'] = {'unparsed key': {
                'type': 'gtnhintergalactic.recipe.SpaceMiningData'}}
        for verified in (True, False):
            with self.subTest(verified=verified):
                cohort = {'id': 'gtnhintergalactic', 'version': '5.09.54.221',
                    'source': 'gregtech-5.09.54.221.jar',
                    'sha256': '60ceb229cd894dd28393efb6d0013de2835289eeef6fcf84ad3e17a6475baf5b' if verified else 'unchecked'}
                dataset, recipes = self.cutter_trace_fixture('composed-' + str(verified), change=change, cohort=cohort)
                result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material')
                ordering = result['path_ordering']
                self.assertEqual(ordering['original_path_indices'], [0, 1] if verified else [1, 0])
                self.assertEqual(ordering['acquisition_changed'], verified)
                self.assertTrue(ordering['cutter_preference']['changed'])
                self.assertEqual(ordering['changed'], not verified)
                self.assertEqual(result['route']['resource_ids'], result['paths'][0]['resource_ids'])
                self.assertEqual(result['paths'][0]['resource_ids'][-2], 'fluid-feed' if verified else 'item-feed')
                self.assertEqual({p['id']: p for p in result['processes']}, {p['id']: p for p in recipes})
                for detail in result['path_details']:
                    path = result['paths'][detail['path_index']]
                    self.assertEqual(detail['target_slot_index'], {'item-feed': 0, 'fluid-feed': 1}[path['resource_ids'][-2]])
                for branch in result['branch_coverage']:
                    self.assertEqual([result['paths'][i]['resource_ids'][-2] for i in branch['path_indices']],
                                     ['item-feed' if branch['slot_index'] == 0 else 'fluid-feed'])

    def test_material_cutter_presentation_prefers_item_entry_and_preserves_native_alignment(self):
        dataset, recipes = self.cutter_trace_fixture('cutter-order')
        result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material')
        overview = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', view='overview')
        for key in ('paths', 'route'):
            self.assertEqual(overview[key], result[key])
        self.assertEqual(overview['path_ordering'], {'policy': 'cutter_consumed_item_first', 'changed': True})
        self.assertEqual({tuple(p['resource_ids']) for p in result['paths']},
                         {('start', 'fluid-feed', 'target'), ('start', 'middle', 'item-feed', 'target')})
        self.assertEqual(result['paths'][0]['resource_ids'], ['start', 'middle', 'item-feed', 'target'])
        self.assertEqual(result['route']['resource_ids'], result['paths'][0]['resource_ids'])
        self.assertEqual(result['route']['process_ids'], result['paths'][0]['process_ids'])
        self.assertEqual(next(p for p in result['processes'] if p['id'] == 'cut'), recipes[-1])
        self.assertEqual(result['path_ordering']['policy'], 'cutter_consumed_item_first')
        self.assertTrue(result['path_ordering']['changed'])
        self.assertEqual(result['path_ordering']['original_path_indices'], [1, 0])
        self.assertEqual(result['path_ordering']['eligible_paths'], 2)
        for detail in result['path_details']:
            path = result['paths'][detail['path_index']]
            self.assertEqual(detail['target_process_id'], path['process_ids'][-1])
            self.assertEqual(detail['target_slot_index'], {'item-feed': 0, 'fluid-feed': 1}[path['resource_ids'][-2]])
        branches = {b['slot_index']: b for b in result['branch_coverage']}
        self.assertEqual(branches[0]['path_indices'], [0])
        self.assertEqual(branches[1]['path_indices'], [1])
        compact = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', view='compact')
        for field in ('route', 'paths', 'path_details', 'branch_coverage', 'processes', 'path_ordering'):
            self.assertEqual(compact[field], result[field])

    def test_cutter_ordering_keeps_neutral_positions_and_stable_peer_entry_order(self):
        def variants(rows, recipes):
            alternate = deepcopy(recipes[-1])
            alternate.update(id='cut-fast', duration_ticks=5)
            alternate['inputs'][1]['choices'][0]['amount'] = 2
            recipes.extend([alternate, process('direct', [slot(choice('start'))], ['target'])])
        dataset, recipes = self.cutter_trace_fixture('cutter-peers', change=variants)
        result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material')
        self.assertEqual([(p['process_ids'][-1], p['resource_ids'][-2]) for p in result['paths']],
                         [('direct', 'start'), ('cut', 'item-feed'), ('cut-fast', 'item-feed'),
                          ('cut', 'fluid-feed'), ('cut-fast', 'fluid-feed')])
        self.assertEqual(result['path_ordering']['original_path_indices'], [0, 3, 4, 1, 2])
        self.assertEqual(result['route']['process_ids'], ['direct'])
        self.assertEqual(result['path_ordering']['classification_visits']['paths'], 5)
        self.assertEqual(result['path_ordering']['classification_visits']['recipes'], 2)
        native = {p['id']: p for p in recipes}
        for record in result['processes']:
            self.assertEqual(record, native[record['id']])
        for branch in result['branch_coverage']:
            for index in branch['path_indices']:
                self.assertEqual(result['paths'][index]['process_ids'][-1], branch['target_process_id'])

    def test_cutter_ordering_leaves_unknown_mixed_and_incompatible_templates_neutral(self):
        for case in ('mixed', 'unknown_match', 'unknown_chance', 'extra_item', 'unknown_owner', 'unknown_executable'):
            with self.subTest(case=case):
                def change(rows, recipes):
                    cutter = recipes[-1]
                    if case == 'mixed':
                        cutter['inputs'][0]['choices'].append(choice('fluid-feed'))
                    elif case == 'unknown_match':
                        cutter['inputs'][0]['choices'].append(choice('item-feed', 'native_unknown'))
                    elif case == 'unknown_chance':
                        cutter['inputs'][1]['consumption_chance'] = None
                    elif case == 'extra_item':
                        cutter['inputs'].append(slot(choice('circuit')))
                    elif case == 'unknown_owner':
                        cutter['provenance']['owner'] = 'uninterpreted'
                    else:
                        cutter['executable'] = None
                dataset, _ = self.cutter_trace_fixture('cutter-' + case, change=change)
                result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material')
                self.assertEqual(result['paths'][0]['resource_ids'], ['start', 'fluid-feed', 'target'])
                self.assertFalse(result['path_ordering']['changed'])
                self.assertEqual(result['path_ordering']['eligible_paths'], 0)
                self.assertEqual(result['path_ordering']['original_path_indices'], list(range(len(result['paths']))))

    def test_cutter_ordering_keeps_distinct_typed_item_transformations_in_their_positions(self):
        def variants(rows, recipes):
            original = next(row for row in rows if row['id'] == 'item-feed')
            original.update(registry_name='test:piece', metadata=7)
            alternate = dict(resource('other-feed', registry_name='test:piece', metadata=7),
                             nbt={'type': 'compound', 'value': {'grade': {'type': 'int', 'value': 1}}})
            rows.append(alternate)
            other = deepcopy(recipes[-1])
            other['id'] = 'cut-other'
            other['inputs'][0]['choices'][0]['resource_id'] = 'other-feed'
            recipes.append(other)
        dataset, recipes = self.cutter_trace_fixture('cutter-distinct', change=variants)
        result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material')
        self.assertEqual([(p['process_ids'][-1], p['resource_ids'][-2]) for p in result['paths']],
                         [('cut', 'item-feed'), ('cut-other', 'fluid-feed'), ('cut', 'fluid-feed')])
        self.assertEqual(result['path_ordering']['original_path_indices'], [2, 1, 0])
        self.assertEqual(next(p for p in result['processes'] if p['id'] == 'cut-other'), recipes[-1])

    def test_cutter_preference_preserves_other_selectors_and_required_fluid_spines(self):
        dataset, recipes = self.cutter_trace_fixture('cutter-fluid-controls')
        for selection in ('shortest', 'diverse'):
            with self.subTest(selection=selection):
                result = dataset.trace_processes(start_id='start', target_id='target', path_selection=selection)
                self.assertEqual(result['paths'][0]['resource_ids'], ['start', 'fluid-feed', 'target'])
                self.assertNotIn('path_ordering', result)
        for filters in ({'required_resource_ids': ['fluid-feed']}, {'excluded_resource_ids': ['middle']}):
            with self.subTest(filters=filters):
                result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', **filters)
                self.assertEqual([p['resource_ids'] for p in result['paths']], [['start', 'fluid-feed', 'target']])
                self.assertFalse(result['path_ordering']['changed'])
                self.assertEqual(next(p for p in result['processes'] if p['id'] == 'cut'), recipes[-1])
        fluid = dataset.trace_processes(start_id='fluid-feed', target_id='target', path_selection='material')
        self.assertEqual([p['resource_ids'] for p in fluid['paths']], [['fluid-feed', 'target']])
        self.assertFalse(fluid['path_ordering']['changed'])
        ordinary, _ = self.cutter_trace_fixture('ordinary-final', change=lambda rows, recipes: recipes[-1].update(family='assembler'))
        result = ordinary.trace_processes(start_id='start', target_id='target', path_selection='material')
        self.assertEqual(result['path_ordering']['policy'], 'unchanged_material_order')
        self.assertFalse(result['path_ordering']['changed'])
        self.assertEqual(result['path_ordering']['original_path_indices'], [0, 1])

    def test_trace_group_exclusions_block_alias_spines_and_keep_native_cofeeds(self):
        groups = [
            {'id': 'ore:nuggetIron', 'kind': 'ore_dict', 'name': 'nuggetIron',
             'members': ['gt', 'bee', 'berry'], 'provenance': {}},
            {'id': 'unified:gt', 'kind': 'unified', 'name': 'gt', 'members': ['gt', 'bee'], 'provenance': {}},
        ]
        recipes = [process('nuggets', [slot(choice('start'))], ['gt', 'bee', 'berry']),
                   process('smelt', [slot(choice('gt', 'unified', group='unified:gt')),
                                     slot(choice('mold'), role='presence')], ['target']),
                   process('clean', [slot(choice('start'))], ['outside']),
                   process('finish', [slot(choice('outside')), slot(choice('gt')),
                                      slot(choice('mold'), role='presence')], ['target'])]
        dataset = Dataset.import_snapshot(snapshot(self.root / 'group-exclusion', groups=groups, processes=recipes,
            resources=[resource(id) for id in ('start', 'gt', 'bee', 'berry', 'outside', 'mold', 'target')]),
            self.root / 'groups.sqlite')
        for policy in ('shortest', 'diverse', 'material'):
            with self.subTest(policy=policy):
                baseline = dataset.trace_processes(start_id='start', target_id='target', path_selection=policy)
                self.assertTrue(any(set(path['resource_ids']) & {'gt', 'bee'} for path in baseline['paths']))
                full = dataset.trace_processes(start_id='start', target_id='target', path_selection=policy,
                    excluded_group_ids=['ore:nuggetIron', 'ore:nuggetIron'])
                self.assertEqual([path['resource_ids'] for path in full['paths']], [['start', 'outside', 'target']])
                self.assertEqual(full['group_exclusions'], [{'group_id': 'ore:nuggetIron', 'name': 'nuggetIron',
                                                            'kind': 'ore_dict', 'member_count': 3}])
                self.assertEqual(next(p for p in full['processes'] if p['id'] == 'finish'), recipes[-1])
                compact = dataset.trace_processes(start_id='start', target_id='target', path_selection=policy,
                    excluded_group_ids=['ore:nuggetIron'], view='compact')
                for field in ('paths', 'processes', 'group_exclusions'):
                    self.assertEqual(compact[field], full[field])
                union = dataset.trace_processes(start_id='start', target_id='target', path_selection=policy,
                    excluded_group_ids=['ore:nuggetIron'], excluded_resource_ids=['outside'])
                self.assertEqual(union['paths'], [])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_trace_group_exclusions_use_literal_typed_members_without_predicate_expansion(self):
        byte_tag = {'type': 'compound', 'value': {'mode': {'type': 'byte', 'value': 1}}}
        int_tag = {'type': 'compound', 'value': {'mode': {'type': 'int', 'value': 1}}}
        resources = [resource('start'), resource('target'),
                     dict(resource('byte', nbt=byte_tag), registry_name='test:tagged', metadata=7),
                     dict(resource('int', nbt=int_tag), registry_name='test:tagged', metadata=7),
                     dict(resource('wild'), registry_name='test:variant', metadata=32767),
                     dict(resource('concrete'), registry_name='test:variant', metadata=2)]
        group = {'id': 'ore:literal', 'kind': 'ore_dict', 'name': 'literal', 'members': ['byte', 'wild'], 'provenance': {}}
        recipes = [process('variants', [slot(choice('start'))], ['byte', 'int', 'wild', 'concrete']),
                   process('finish', [slot(choice('byte'), choice('wild', 'wildcard'))], ['target'])]
        recipes[-1]['inputs'][0]['choices'][0]['match']['nbt_sensitive'] = False
        dataset = Dataset.import_snapshot(snapshot(self.root / 'literal-group', resources=resources,
            groups=[group], processes=recipes), self.root / 'literal.sqlite')
        for policy in ('shortest', 'diverse', 'material'):
            with self.subTest(policy=policy):
                for selected in ('int', 'concrete'):
                    result = dataset.trace_processes(start_id='start', target_id='target', path_selection=policy,
                        excluded_group_ids=['ore:literal'], required_resource_ids=[selected])
                    self.assertEqual([p['resource_ids'] for p in result['paths']], [['start', selected, 'target']])
                    self.assertEqual(next(p for p in result['processes'] if p['id'] == 'finish'), recipes[-1])
                    self.assertEqual(result['group_exclusions'][0]['member_count'], 2)
                exact_union = dataset.trace_processes(start_id='start', target_id='target', path_selection=policy,
                    excluded_group_ids=['ore:literal'], excluded_resource_ids=['int'])
                self.assertEqual([p['resource_ids'] for p in exact_union['paths']], [['start', 'concrete', 'target']])

    def test_trace_group_exclusions_validate_ids_and_keep_empty_calls_unchanged(self):
        dataset = Dataset.import_snapshot(snapshot(self.root / 'validation', resources=[resource('a'), resource('b')],
            processes=[process('make', [slot(choice('a'))], ['b'])]), self.root / 'validation.sqlite')
        for value in ('ore:missing', {}, ('ore:missing',), [''], [None], [True]):
            with self.subTest(value=value), self.assertRaisesRegex(DatasetError, 'excluded_group_ids'):
                dataset.trace_processes(start_id='a', target_id='b', excluded_group_ids=value)
        with self.assertRaisesRegex(DatasetError, 'Unknown groups ID'):
            dataset.trace_processes(start_id='a', target_id='b', excluded_group_ids=['ore:missing'])
        self.assertEqual(dataset.trace_processes(start_id='a', target_id='b')['group_exclusions'], [])

    def small_ore_sources(self):
        generation = {'id': 'generation', 'kind': 'small_ore', 'display_name': 'small ore generation',
                      'outputs': [{'resource_id': 'generated', 'resource_semantics': 'generated_ore_block_not_mining_drop'}],
                      'environment_ids': [], 'status': 'conditional', 'conditions': {'dimension': 7}, 'parameters': {}, 'provenance': {}}
        rule = {'kind': 'gt_small_ore_fortune0', 'version': 1, 'scope': 'per_qualifying_native_base_harvest',
                'primary': {'kind': 'weighted_draws_with_replacement', 'draw_count': 2, 'total_weight': 3, 'amount_per_draw': 1,
                            'candidates': [{'resource_id': 'locked', 'weight': 2}, {'resource_id': 'other', 'weight': 1}],
                            'empty_pool_behavior': 'emit_nothing'},
                'host': {'kind': 'exclusive_choice', 'outcomes': [
                    {'native_cases': [{'case': 'none', 'probability': {'numerator': 2, 'denominator': 3}}],
                     'probability': {'numerator': 2, 'denominator': 3}, 'outputs': []},
                    {'native_cases': [{'case': 'pure', 'probability': {'numerator': 1, 'denominator': 9}},
                                      {'case': 'impure', 'probability': {'numerator': 2, 'denominator': 9}}],
                     'probability': {'numerator': 1, 'denominator': 3}, 'outputs': [{'resource_id': 'dust', 'amount': 1}]}]},
                'evaluation_order': ['primary', 'host']}
        mining = {'id': 'mining', 'kind': 'ore_mining', 'display_name': 'stochastic base mining',
                  'outputs': [{'resource_id': id, 'resource_semantics': 'mined_item_rule_candidate'} for id in ('locked', 'other', 'dust')],
                  'environment_ids': [], 'status': 'conditional', 'conditions': {'generation': {'dimension': 7}, 'mining': {'fortune': 0}},
                  'parameters': {'generated_source_id': 'generation', 'generated_resource_id': 'generated', 'output_rule': rule}, 'provenance': {}}
        return [generation, mining]

    def test_stochastic_mining_candidates_are_searchable_but_do_not_seed_cycles(self):
        for real_source in (False, True):
            with self.subTest(real_source=real_source):
                sources = self.small_ore_sources()
                if real_source:
                    sources.append({'id': 'real', 'kind': 'drop', 'display_name': 'inventory item', 'outputs': [{'resource_id': 'locked', 'amount': 1}],
                                    'environment_ids': [], 'status': 'active', 'conditions': {}, 'parameters': {}, 'provenance': {}})
                records = [process('first', [slot(choice('start')), slot(choice('locked'))], ['middle']),
                           process('finish', [slot(choice('middle'))], ['product', 'middle'])]
                coverage = [{'id': 'sources', 'domain': 'acquisition', 'status': 'complete', 'records': len(sources), 'reason': 'fixture', 'provenance': {}}]
                dataset = Dataset.import_snapshot(snapshot(self.root / str(real_source),
                    resources=[resource(id) for id in ('start', 'locked', 'other', 'dust', 'generated', 'middle', 'product')],
                    sources=sources, processes=records, coverage=coverage), self.root / f'{real_source}.sqlite')
                self.assertIn(sources[1], dataset.find_sources(resource_id='locked')['items'])
                self.assertEqual(dataset.get_source('mining')['item'], sources[1])
                trace = dataset.trace_processes(start_id='start', target_id='product')
                leaves = {leaf['resource_id']: leaf for leaf in trace['leaves']}
                self.assertEqual(leaves['locked']['status'], 'available' if real_source else 'unresolved')
                if real_source:
                    self.assertNotIn('middle', leaves)
                else:
                    self.assertIn('stochastic', leaves['locked']['reason'].lower())
                    self.assertIn('middle', leaves)
                    self.assertIn('cycle needs', leaves['middle']['reason'])

    def test_small_ore_rule_rejects_inconsistent_weights_before_activation(self):
        sources = self.small_ore_sources()
        sources[1]['parameters']['output_rule']['primary']['total_weight'] = 4
        with self.assertRaisesRegex(DatasetError, 'weight'):
            Dataset.import_snapshot(snapshot(self.root / 'invalid-rule', sources=sources,
                resources=[resource(id) for id in ('generated', 'locked', 'other', 'dust')]), self.root / 'invalid.sqlite')

    def test_small_ore_rule_rejects_malformed_joint_probabilities_candidates_and_references(self):
        generation, original = self.small_ore_sources()
        invalid = []

        def changed(name, section, field, value):
            source = deepcopy(original)
            rule = source['parameters']['output_rule']
            (rule if section is None else rule[section])[field] = value
            invalid.append((name, source))

        for field, value in (('draw_count', 0), ('draw_count', True), ('total_weight', -1), ('amount_per_draw', 2),
                             ('empty_pool_behavior', 'sample'), ('candidates', [{'resource_id': 'locked', 'weight': 0}])):
            changed(field + str(value), 'primary', field, value)
        for field, value in (('version', True), ('version', 2), ('kind', 'unknown'), ('scope', 'inventory'), ('evaluation_order', ['host', 'primary'])):
            changed(field + str(value), None, field, value)
        source = deepcopy(original)
        source['parameters']['output_rule']['host']['outcomes'][1]['probability'] = {'numerator': 2, 'denominator': 3}
        invalid.append(('outer_probability', source))
        source = deepcopy(original)
        source['parameters']['output_rule']['host']['outcomes'][1]['native_cases'][0]['probability'] = {'numerator': 2, 'denominator': 9}
        invalid.append(('native_probability', source))
        source = deepcopy(original)
        source['parameters']['output_rule']['host']['outcomes'][1]['native_cases'].pop()
        invalid.append(('missing_case', source))
        source = deepcopy(original)
        source['parameters']['output_rule']['host']['outcomes'][0]['outputs'] = [{'resource_id': 'dust', 'amount': 1}]
        invalid.append(('no_dust_emits_item', source))
        source = deepcopy(original)
        source['parameters']['output_rule']['host']['outcomes'][1]['outputs'][0]['amount'] = 2
        invalid.append(('host_quantity', source))
        source = deepcopy(original)
        host = source['parameters']['output_rule']['host']['outcomes']
        dust = host.pop()
        for native_case in dust['native_cases']:
            host.append({'native_cases': [native_case], 'probability': native_case['probability'], 'outputs': dust['outputs']})
        invalid.append(('equal_host_ids_not_grouped', source))
        source = deepcopy(original)
        source['parameters']['output_rule']['host']['outcomes'][1]['native_cases'][0]['case'] = []
        invalid.append(('malformed_case_type', source))
        for field, value in (('amount', 1), ('chance', None), ('resource_semantics', 'mined_item_baseline')):
            source = deepcopy(original)
            source['outputs'][0][field] = value
            invalid.append(('independent_output_' + field, source))
        source = deepcopy(original)
        source['outputs'].pop()
        invalid.append(('missing_support_candidate', source))
        source = deepcopy(original)
        source['outputs'].append(deepcopy(source['outputs'][0]))
        invalid.append(('duplicate_support_candidate', source))
        source = deepcopy(original)
        source['parameters'].pop('output_rule')
        invalid.append(('marker_without_rule', source))
        for field in ('generated_source_id', 'generated_resource_id'):
            source = deepcopy(original)
            source['parameters'][field] = 'missing'
            invalid.append(('unresolved_' + field, source))
        for section in ('primary', 'host'):
            source = deepcopy(original)
            if section == 'primary':
                source['parameters']['output_rule']['primary']['candidates'][0]['resource_id'] = 'missing'
                source['outputs'][0]['resource_id'] = 'missing'
            else:
                source['parameters']['output_rule']['host']['outcomes'][1]['outputs'][0]['resource_id'] = 'missing'
                source['outputs'][2]['resource_id'] = 'missing'
            invalid.append(('unresolved_nested_' + section, source))
        for index, (name, source) in enumerate(invalid):
            with self.subTest(name=name), self.assertRaises(DatasetError):
                Dataset.import_snapshot(snapshot(self.root / f'invalid-{index}', sources=[generation, source],
                    resources=[resource(id) for id in ('generated', 'locked', 'other', 'dust')]), self.root / f'invalid-{index}.sqlite')

    def test_small_ore_empty_primary_keeps_exclusive_host_and_unknown_capture_is_explicit(self):
        sources = self.small_ore_sources()
        source = sources[1]
        source['parameters']['output_rule']['primary'].update(total_weight=0, candidates=[])
        source['outputs'] = [source['outputs'][2]]
        unknown = deepcopy(source)
        unknown.update(id='failed', status='unknown', outputs=[])
        unknown['parameters'].pop('output_rule')
        unknown['parameters']['failure'] = 'Native candidate resolution failed'
        sources.append(unknown)
        dataset = Dataset.import_snapshot(snapshot(self.root / 'empty', sources=sources,
            resources=[resource(id) for id in ('generated', 'dust')]), self.root / 'empty.sqlite')
        self.assertEqual(dataset.find_sources(resource_id='dust')['items'], [source])
        self.assertEqual(dataset.get_source('failed')['item'], unknown)
        host = dataset.get_source('mining')['item']['parameters']['output_rule']['host']
        self.assertEqual(host['outcomes'][1]['probability'], {'numerator': 1, 'denominator': 3})
        self.assertEqual(host['outcomes'][1]['outputs'], [{'resource_id': 'dust', 'amount': 1}])
        source = deepcopy(source)
        outcomes = source['parameters']['output_rule']['host']['outcomes']
        merged = outcomes.pop()
        for native_case, id in zip(merged['native_cases'], ('dust', 'other-dust')):
            outcomes.append({'native_cases': [native_case], 'probability': native_case['probability'], 'outputs': [{'resource_id': id, 'amount': 1}]})
        source['outputs'].append({'resource_id': 'other-dust', 'resource_semantics': 'mined_item_rule_candidate'})
        dataset = Dataset.import_snapshot(snapshot(self.root / 'distinct-host', sources=[sources[0], source],
            resources=[resource(id) for id in ('generated', 'dust', 'other-dust')]), self.root / 'distinct-host.sqlite')
        self.assertEqual(dataset.find_sources(resource_id='other-dust')['items'], [source])

    def test_presence_and_group_only_inputs_remain_discoverable(self):
        nbt = {"type": "compound", "value": {"mode": {"type": "int", "value": 7}}}
        artifact = snapshot(self.root / "capture", resources=[resource("mold", nbt=nbt), resource("copper"), resource("plate")],
                            groups=[{"id": "metals", "kind": "ore_dict", "name": "ingotCopper", "members": ["copper"], "provenance": {}}],
                            processes=[process("plate-making", [slot(choice("mold"), role="presence"), slot(choice(None, "ore_dict", group="metals"))], ["plate"])])
        dataset = Dataset.import_snapshot(artifact, self.root / "dataset.sqlite")
        self.assertEqual([r["id"] for r in dataset.find_processes(input_id="mold")["items"]], ["plate-making"])
        self.assertEqual([r["id"] for r in dataset.find_processes(input_id="copper")["items"]], ["plate-making"])
        self.assertEqual(dataset.get_resource("mold")["item"]["nbt"], nbt)
        self.assertEqual(dataset.get_process("plate-making")["item"]["inputs"][0]["role"], "presence")

    def test_invalid_import_preserves_previous_snapshot(self):
        database = self.root / "dataset.sqlite"
        original = snapshot(self.root / "original", id="original", resources=[resource("kept")])
        dataset = Dataset.import_snapshot(original, database)
        replacement = snapshot(self.root / "invalid", id="invalid", resources=[resource("wrong")])
        manifest_path = replacement / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["files"]["resources.jsonl.gz"]["sha256"] = "0" * 64
        manifest_path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(DatasetError, "checksum"):
            Dataset.import_snapshot(replacement, database)
        self.assertEqual(dataset.status()["snapshot_id"], "original")
        self.assertEqual(Dataset(database).get_resource("kept")["item"]["id"], "kept")

    def test_import_reads_the_stream_it_verified_even_if_the_source_changes(self):
        import gzip
        original = snapshot(self.root / 'verified', resources=[resource('verified')])
        other = snapshot(self.root / 'different', resources=[resource('different')])
        open_gzip = gzip.open
        path = original / 'resources.jsonl.gz'

        def replace_before_decode(stream, *args, **kwargs):
            if not replace_before_decode.changed:
                replace_before_decode.changed = True
                os.replace(other / path.name, path)
            return open_gzip(stream, *args, **kwargs)

        replace_before_decode.changed = False
        with patch('gzip.open', side_effect=replace_before_decode):
            db = Dataset.import_snapshot(original, self.root / 'verified.sqlite')
        self.assertTrue(replace_before_decode.changed)
        self.assertEqual(db.get_resource('verified')['item']['id'], 'verified')

    def test_snapshot_binding_checks_the_entire_manifest_even_for_the_same_id(self):
        capture = snapshot(self.root / 'capture', resources=[resource('a')])
        path = capture / 'manifest.json'
        manifest = json.loads(path.read_text())
        manifest['pack']['config'] = '?' * 70000 + 'A'
        path.write_text(json.dumps(manifest))
        first = Dataset.import_snapshot(capture, self.root / 'index.sqlite')
        self.assertEqual(first.status()['manifest'], manifest)
        self.assertEqual(first.flow_index_status()['status'], 'ready')
        manifest['pack']['config'] = '?' * 70000 + 'B'
        path.write_text(json.dumps(manifest))
        second = Dataset.import_snapshot(capture, first.path)
        self.assertEqual(first.snapshot_id, second.snapshot_id)
        with self.assertRaisesRegex(DatasetError, 'replaced'):
            first.get_resource('a')
        self.assertEqual(second.status()['manifest'], manifest)

    def test_import_publishes_only_after_preparing_a_matching_graph(self):
        database = self.root / 'index.sqlite'
        original = snapshot(self.root / 'first', id='A', resources=[resource('a'), resource('b')],
                            processes=[process('ab', [slot(choice('a'))], ['b'])])
        first = Dataset.import_snapshot(original, database)
        first.save_boundary_profile('one', name='A only', base_resource_ids=['a'])
        old_graph = Path(first.flow_index_status()['database'])
        old_bytes = old_graph.read_bytes()
        second = snapshot(self.root / 'second', id='B', resources=[resource('c')])
        replace = os.replace
        for stage in ('graph', 'canonical'):
            def fail_publication(src, dst):
                dst = Path(dst)
                if dst.parent == database.parent and (dst == database) == (stage == 'canonical'):
                    raise PermissionError('publication refused')
                return replace(src, dst)
            with self.subTest(stage=stage), patch('os.replace', side_effect=fail_publication):
                with self.assertRaisesRegex(DatasetError, 'publication refused'):
                    Dataset.import_snapshot(second, database)
            self.assertEqual(Dataset(database).snapshot_id, 'A')
            self.assertEqual(old_graph.read_bytes(), old_bytes)
            self.assertEqual(first.get_boundary_profile('one')['item']['name'], 'A only')
            self.assertEqual(first.trace_processes(start_id='a', target_id='b',
                path_selection='material')['route']['status'], 'found')
        first.shutdown_trace_searches()
        current = Dataset.import_snapshot(second, database)
        self.assertEqual(current.list_boundary_profiles()['items'], [])
        current.save_boundary_profile('one', name='B only', base_resource_ids=['c'])
        self.assertEqual(current.flow_index_status()['status'], 'ready')
        restored = Dataset.import_snapshot(original, database)
        self.assertEqual(restored.get_boundary_profile('one')['item']['name'], 'A only')

    def test_loop_witnesses_keep_original_selections_after_group_expansion(self):
        group = {'id': 'G', 'name': 'G', 'kind': 'ore_dict', 'members': ['V', 'W'], 'provenance': {}}
        records = [process('open', [slot(choice('V', 'ore_dict', group='G'), choice('S'))], ['X'])]
        records.extend(process(pid, [slot(choice('X'))], ['S']) for pid in ('one', 'two'))
        db = Dataset.import_snapshot(snapshot(self.root / 'cycle', resources=[resource(i) for i in 'VWSX'],
            groups=[group], processes=records), self.root / 'index.sqlite')
        requested = {'0': {'choice_index': 1, 'resource_id': 'S'}}
        result = db.find_loops(start_id='S', selections={'open': requested}, max_paths=2)
        self.assertEqual([w['steps'][0]['selections'] for w in result['witnesses']], [requested, requested])

    def test_equivalent_group_and_literal_account_once_and_keep_explicit_indices(self):
        recipe = process('open', [slot(choice('A', 'ore_dict', group='G'), choice('A'))], ['B'])
        db = Dataset.import_snapshot(snapshot(self.root / 'overlap', resources=[resource(i) for i in 'AB'],
            groups=[{'id': 'G', 'name': 'G', 'kind': 'ore_dict', 'members': ['A'], 'provenance': {}}],
            processes=[recipe, process('close', [slot(choice('B'))], ['A'])]), self.root / 'index.sqlite')
        self.assertEqual(len(db.find_loops(start_id='A')['witnesses']), 1)
        requested = {'0': {'choice_index': 1, 'resource_id': 'A'}}
        witness = db.find_loops(start_id='A', selections={'open': requested})['witnesses'][0]
        self.assertEqual(witness['steps'][0]['selections'], requested)
        self.assertEqual(len(db.get_process('open')['item']['inputs'][0]['choices']), 2)

    def test_solver_exclusion_prevents_unqualified_infeasibility(self):
        producer = process('fx', [slot(choice('F'))], ['X'])
        producer['eu_per_tick'] = None
        db = Dataset.import_snapshot(snapshot(self.root / 'energy', resources=[resource(i) for i in 'FGTX'],
            processes=[producer, process('benchmark', [slot(choice('F')), slot(choice('X'))], ['T']),
                       process('gt', [slot(choice('G'))], ['T'])]), self.root / 'index.sqlite')
        result = db.plan_network('T', allowed_feed_ids=['F', 'G'], primary_feed_id='F',
                                 objective='nominal_eu', timeout_seconds=30)
        self.assertEqual(result['status'], 'incomplete', result['exclusions'])
        self.assertFalse(result['coverage_complete'])

    def test_zero_chance_coproduct_does_not_hide_a_required_precursor(self):
        precursor = process('precursor', [slot(choice('F'))], ['X', 'T'])
        precursor['outputs'][1]['chance']['numerator'] = 0
        db = Dataset.import_snapshot(snapshot(self.root / 'chain', resources=[resource(i) for i in 'FXT'],
            processes=[precursor, process('final', [slot(choice('X'))], ['T'])]), self.root / 'index.sqlite')
        result = db.plan_network('T', allowed_feed_ids=['F'], timeout_seconds=30)
        self.assertEqual(result['status'], 'complete', result['search'])
        self.assertEqual(len(result['solutions'][0]['executions']), 2)

    def test_invalid_references_and_counts_do_not_activate(self):
        database = self.root / "dataset.sqlite"
        Dataset.import_snapshot(snapshot(self.root / "good", resources=[resource("kept")]), database)
        broken = snapshot(self.root / "broken", processes=[process("bad", [], ["missing"])])
        with self.assertRaisesRegex(DatasetError, "reference"):
            Dataset.import_snapshot(broken, database)
        self.assertEqual(Dataset(database).get_resource("kept")["item"]["id"], "kept")
        wrong_count = snapshot(self.root / "count", resources=[resource("wrong")])
        file = wrong_count / "manifest.json"
        manifest = json.loads(file.read_text())
        manifest["files"]["resources.jsonl.gz"]["records"] = 2
        file.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(DatasetError, "count"):
            Dataset.import_snapshot(wrong_count, database)
        self.assertEqual(Dataset(database).get_resource("kept")["item"]["id"], "kept")

    def test_replaced_snapshot_requires_a_new_handle(self):
        database = self.root / "dataset.sqlite"
        old = Dataset.import_snapshot(snapshot(self.root / "old", id="old", resources=[resource("before")]), database)
        new = Dataset.import_snapshot(snapshot(self.root / "new", id="new", resources=[resource("after")]), database)
        with self.assertRaisesRegex(DatasetError, "replaced"):
            old.find_resources()
        self.assertEqual(new.find_resources()["snapshot_id"], "new")
        self.assertEqual(new.find_resources()["items"][0]["id"], "after")

    def test_wildcards_exact_nbt_and_unresolved_matching_are_distinct(self):
        tag = {"type": "compound", "value": {"serial": {"type": "long", "value": "9223372036854775807"}}}
        rows = [resource("wild", registry_name="test:ore", metadata=32767),
                resource("concrete", registry_name="test:ore", metadata=3),
                resource("tagged", registry_name="test:ore", metadata=3, nbt=tag), resource("product")]
        rows[2]["custom_owner_data"] = {"not_lost": [1, 2]}
        insensitive = choice("tagged")
        insensitive["match"]["nbt_sensitive"] = False
        processes = [process("wildcard", [slot(choice("wild", "wildcard"))], ["product"]),
                     process("exact", [slot(choice("tagged"))], ["product"]),
                     process("nbt-ignored", [slot(insensitive)], ["product"]),
                     process("unknown", [slot(choice("concrete", "native_unknown"))], ["product"])]
        dataset = Dataset.import_snapshot(snapshot(self.root / "capture", resources=rows, processes=processes), self.root / "db.sqlite")
        found = dataset.find_processes(input_id="concrete")
        self.assertEqual({r["id"] for r in found["items"]}, {"wildcard", "nbt-ignored"})
        self.assertFalse(found["matching_complete"])
        self.assertEqual(found["unresolved_matches"], 1)
        self.assertEqual({r["id"] for r in dataset.find_processes(input_id="tagged")["items"]}, {"exact", "nbt-ignored"})
        self.assertEqual(dataset.get_resource("tagged")["item"]["nbt"], tag)
        self.assertEqual(dataset.get_resource("tagged")["item"]["custom_owner_data"], {"not_lost": [1, 2]})
        trace = dataset.trace_processes(start_id="concrete", target_id="product")
        self.assertTrue(any(entry["domain"] == "trace.matching" and entry["status"] == "partial" for entry in trace["coverage"]))

    def test_reverse_matches_and_coverage_keep_distinct_scopes_after_cache_reuse(self):
        rows = [resource('a', registry_name='test:ore', metadata=2),
                resource('b', registry_name='test:ore', metadata=3),
                resource('other'), resource('out')]
        recipes = [process('uses-a', [slot(choice('a', 'wildcard'))], ['out']),
                   process('uses-b', [slot(choice('b', 'wildcard'))], ['out']),
                   process('other', [slot(choice('other', 'wildcard'))], ['out']),
                   process('named', [], ['other'], conditions={'dynamic_inputs': 'named_reason'}),
                   process('unknown', [slot(choice('other', 'native_unknown'))], ['out'], family='lathe')]
        data = Dataset.import_snapshot(snapshot(self.root / 'capture', resources=rows, processes=recipes),
                                       self.root / 'index.sqlite')
        first = data.find_processes(input_id='a')
        self.assertEqual([r['id'] for r in first['items']], ['uses-a', 'uses-b'])
        self.assertEqual(first['unresolved_matches'], 2)
        self.assertEqual(data.find_processes(input_id='b', output_id='out')['unresolved_matches'], 1)
        self.assertEqual(data.find_processes(input_id='b', family='lathe', output_id='other')['unresolved_matches'], 0)
        self.assertEqual(data.find_processes(input_id='other')['items'], [recipes[2]])
        self.assertEqual(data.find_processes(input_id='a', input_mode='declared')['items'], [recipes[0]])
        data._discard_query_cache()
        self.assertEqual(first, data.find_processes(input_id='a'))

    def test_catalog_counts_each_dynamic_or_unsupported_process_once(self):
        missing = slot(choice('feed', 'native_unknown'), choice('feed', 'unified'))
        recipes = [
            process('both', [missing, missing], ['out'],
                    conditions={'dynamic_inputs': 'named', 'dynamic_output': 'unresolved'}),
            process('slots', [missing, missing], ['out']),
            process('dynamic', [], ['out'], conditions={'dynamic_inputs': 'named'}),
            process('output', [], ['out'], conditions={'dynamic_output': 'unresolved'}),
            process('blank', [], ['out'], conditions={'dynamic_inputs': '  '}),
        ]
        rows = [resource('feed'), resource('out')]
        for name, records, inputs, outputs in [('mixed', recipes, 3, 2), ('empty', [], 0, 0)]:
            with self.subTest(name=name):
                data = Dataset.import_snapshot(snapshot(self.root / name, resources=rows, processes=records),
                                               self.root / (name + '.sqlite'))
                with data._connect() as connection:
                    self.assertEqual(data._cache.ingredients.counts(connection),
                                     {'unresolved_inputs': inputs, 'unresolved_outputs': outputs})
                for scope in ({}, {'output_id': 'out'}, {'family': 'assembler'}):
                    self.assertEqual(data.find_processes(input_id='feed', **scope)['unresolved_matches'], inputs)

    def test_declared_input_lookup_finds_anchors_without_claiming_native_matches(self):
        declared = process('declared', [], ['product'], executable=None,
            conditions={'native_inputs': [slot(choice('feed', 'native_unknown'))],
                        'dynamic_inputs': 'uninterpreted_native_subclass'})
        anchored = process('anchored', [slot(choice('feed', 'native_unknown'))], ['product'], executable=None)
        dataset = Dataset.import_snapshot(snapshot(self.root / 'declared-capture',
            resources=[resource('feed'), resource('product')], processes=[declared, anchored]),
            self.root / 'declared.sqlite')
        found = dataset.find_processes(input_id='feed', input_mode='declared')
        self.assertEqual(found['items'], [anchored, declared])
        self.assertEqual(found['input_lookup'], {'mode': 'declared',
            'scope': 'literal_captured_resource_references', 'matching_evaluated': False})
        self.assertNotIn('matching_complete', found)
        self.assertNotIn('unresolved_matches', found)
        self.assertEqual(dataset.find_processes(input_id='feed')['items'], [])
        self.assertEqual(dataset.get_process('declared')['item'], declared)

    def test_named_unresolved_input_reasons_remain_visible_without_interpreted_slots(self):
        recipes = [process('head', [], ['product'], executable=None,
            conditions={'dynamic_inputs': 'uninterpreted_native_subclass'})]
        for index, marker in enumerate(('unresolved', '', ' ', False, 0, [], {})):
            recipes.append(process('marker-' + str(index), [], ['product'], executable=None,
                                   conditions={'dynamic_inputs': marker}))
        dataset = Dataset.import_snapshot(snapshot(self.root / 'named-unresolved',
            resources=[resource('feed'), resource('product')], processes=recipes),
            self.root / 'named-unresolved.sqlite')
        result = dataset.find_processes(input_id='feed', output_id='product')
        self.assertEqual(result['items'], [])
        self.assertFalse(result['matching_complete'])
        self.assertEqual(result['unresolved_matches'], 2)

    def test_declared_input_lookup_keeps_literal_id_scope_and_composes_filters_and_pages(self):
        tag = lambda value: {'type': 'compound', 'value': {'serial': {'type': 'long', 'value': value}}}
        rows = [resource('anchor', registry_name='test:component', nbt=tag('1')),
                resource('variant', registry_name='test:component', nbt=tag('2')),
                resource('member'), resource('product'), resource('other')]
        native_inputs = [slot(choice('anchor', 'native_unknown', amount=None), role='presence'),
                         slot(choice('anchor', amount=2)),
                         'not a slot', {'choices': 'not an array'},
                         {'choices': [None, 'not a choice', {'resource_id': {'nested': 'variant'}}]}]
        recipes = [process('a-native', [], ['product'], family='native', executable=None,
                           conditions={'native_inputs': native_inputs}),
                   process('b-both', [slot(choice('anchor', 'native_unknown', amount=0), role='presence')],
                           ['product'], family='native', executable=None, conditions={'native_inputs': native_inputs}),
                   process('c-group', [slot(choice('anchor', 'ore_dict', group='ore:parts'))],
                           ['product'], family='other'),
                   process('d-output', [], ['other'], family='native', executable=None,
                           conditions={'native_inputs': native_inputs}),
                   process('decoy', [], ['product'], family='native', executable=None,
                           conditions={'native_inputs': {'choices': [choice('anchor')]},
                                       'elsewhere': {'resource_id': 'anchor'}})]
        dataset = Dataset.import_snapshot(snapshot(self.root / 'declared-literal', resources=rows, processes=recipes,
            groups=[{'id': 'ore:parts', 'name': 'parts', 'kind': 'ore_dict', 'members': ['anchor', 'member'],
                     'provenance': {'owner': 'fixture'}}]),
            self.root / 'declared-literal.sqlite')
        query = dict(input_id='anchor', input_mode='declared', output_id='product', family='native', limit=1)
        first = dataset.find_processes(**query)
        second = dataset.find_processes(**query, offset=1)
        self.assertEqual(first['total'], 2)
        self.assertEqual(first['items'], [recipes[0]])
        self.assertEqual(second['items'], [recipes[1]])
        self.assertEqual(dataset.find_processes(input_id='anchor', input_mode='declared')['total'], 4)
        for id in ('variant', 'member'):
            self.assertEqual(dataset.find_processes(input_id=id, input_mode='declared')['items'], [])
            self.assertIn(recipes[2], dataset.find_processes(input_id=id)['items'])
        for index, malformed in enumerate((None, 'anchor', 1, ['anchor', 1, None],
                                          [{'choices': [1, True, None, 'anchor']}])):
            recipe = process('malformed', [], ['product'], executable=None,
                             conditions={'native_inputs': malformed})
            other = Dataset.import_snapshot(snapshot(self.root / ('malformed-' + str(index)), resources=rows,
                processes=[recipe]), self.root / ('malformed-' + str(index) + '.sqlite'))
            self.assertEqual(other.find_processes(input_id='anchor', input_mode='declared')['items'], [])
        with self.assertRaisesRegex(DatasetError, 'input_mode must be matched or declared'):
            dataset.find_processes(input_id='anchor', input_mode='unknown')
        with self.assertRaisesRegex(DatasetError, 'requires input_id'):
            dataset.find_processes(input_mode='declared')
        with self.assertRaisesRegex(DatasetError, 'Unknown resources ID'):
            dataset.find_processes(input_id='missing', input_mode='declared')
        self.assertEqual(dataset.find_processes(input_id='anchor'),
                         dataset.find_processes(input_id='anchor', input_mode='matched'))

    def test_dependency_cycle_cannot_ground_its_own_seed(self):
        rows = [resource(id) for id in ("start", "locked", "loop", "product")]
        processes = [process("finish", [slot(choice("start")), slot(choice("locked"))], ["product", "locked"]),
                     process("cycle-out", [slot(choice("locked"))], ["loop"]),
                     process("cycle-in", [slot(choice("loop"))], ["locked"])]
        dataset = Dataset.import_snapshot(snapshot(self.root / "capture", resources=rows, processes=processes), self.root / "db.sqlite")
        trace = dataset.trace_processes(start_id="start", target_id="product")
        leaves = {r["resource_id"]: r for r in trace["leaves"]}
        self.assertEqual(leaves["locked"]["status"], "unresolved")
        self.assertEqual({p['id'] for p in trace['processes']}, {'finish'})
        self.assertTrue(trace["cycles"])
        self.assertFalse(trace["truncated"])

    def test_generated_blocks_remain_inspectable_but_do_not_seed_inventory_grounding(self):
        marker = 'generated_ore_block_not_mining_drop'
        sources = [
            {'id': 'generation', 'kind': 'ore_vein', 'display_name': 'configured vein',
             'outputs': [{'resource_id': 'generated', 'resource_semantics': marker}],
             'environment_ids': [], 'status': 'conditional', 'conditions': {'dimension': 7}, 'parameters': {}, 'provenance': {}},
            {'id': 'drop', 'kind': 'drop', 'display_name': 'real item drop',
             'outputs': [{'resource_id': 'real_drop', 'amount': 1}, {'resource_id': 'generated', 'resource_semantics': marker}],
             'environment_ids': [], 'status': 'active', 'conditions': {}, 'parameters': {}, 'provenance': {}},
        ]
        records = [process('first', [slot(choice('start')), slot(choice('generated')), slot(choice('real_drop'))], ['middle']),
                   process('finish', [slot(choice('middle'))], ['product', 'middle'])]
        coverage = [{'id': 'sources', 'domain': 'acquisition', 'status': 'complete', 'records': 2,
                     'reason': 'Synthetic source declarations are complete', 'provenance': {}}]
        artifact = snapshot(self.root / 'capture', resources=[resource(id) for id in ('start', 'generated', 'real_drop', 'middle', 'product')],
                            processes=records, sources=sources, coverage=coverage)
        dataset = Dataset.import_snapshot(artifact, self.root / 'db.sqlite')
        self.assertEqual(dataset.find_sources(resource_id='generated')['items'], [sources[1], sources[0]])
        result = dataset.trace_processes(start_id='start', target_id='product')
        leaves = {leaf['resource_id']: leaf for leaf in result['leaves']}
        self.assertEqual(leaves['generated']['status'], 'unresolved')
        self.assertEqual(leaves['generated']['sources'], ['drop', 'generation'])
        self.assertIn('generation', leaves['generated']['reason'])
        self.assertEqual(leaves['real_drop']['status'], 'available')
        self.assertIn('middle', leaves)
        self.assertIn('cycle needs', leaves['middle']['reason'])
        self.assertEqual({row['id'] for row in result['processes']}, {'first', 'finish'})

    def test_opaque_dynamic_producer_keeps_an_unresolved_boundary(self):
        for with_cycle in (False, True):
            with self.subTest(with_cycle=with_cycle):
                resources = [resource(id) for id in ("start", "locked", "loop", "product")]
                processes = [process("finish", [slot(choice("start")), slot(choice("locked"))], ["product"]),
                             process("opaque", [], ["locked"], executable=None, conditions={"dynamic_inputs": "unresolved"})]
                if with_cycle:
                    processes += [process("cycle-out", [slot(choice("locked"))], ["loop"]),
                                  process("cycle-in", [slot(choice("loop"))], ["locked"])]
                coverage = [{"id": "sources", "domain": "acquisition", "status": "complete", "records": 0,
                             "reason": "No sources in this fixture", "provenance": {}}]
                artifact = snapshot(self.root / f"capture-{with_cycle}", resources=resources, processes=processes, coverage=coverage)
                dataset = Dataset.import_snapshot(artifact, self.root / f"db-{with_cycle}.sqlite")
                self.assertIn("opaque", {item["id"] for item in dataset.find_processes()["items"]})
                trace = dataset.trace_processes(start_id="start", target_id="product")
                leaves = {leaf["resource_id"]: leaf for leaf in trace["leaves"]}
                self.assertIn("locked", leaves)
                self.assertEqual(leaves["locked"]["status"], "unresolved")
                self.assertEqual({p['id'] for p in trace['processes']}, {'finish'})
                lookup = dataset.find_processes(input_id="start")
                self.assertFalse(lookup["matching_complete"])
                self.assertEqual(lookup["unresolved_matches"], 1)
                self.assertTrue(any(entry["domain"] == "trace.matching" and entry["status"] == "partial" for entry in trace["coverage"]))

    def test_dynamic_output_template_is_inspectable_but_cannot_establish_a_path(self):
        template = process("template", [slot(choice("start"))], ["product"], executable=None,
                           conditions={"dynamic_output": "unresolved"})
        coverage = [{"id": "sources", "domain": "acquisition", "status": "complete", "records": 0,
                     "reason": "No sources in this fixture", "provenance": {}}]
        dataset = Dataset.import_snapshot(snapshot(self.root / "capture", resources=[resource("start"), resource("product")],
                                                   processes=[template], coverage=coverage), self.root / "db.sqlite")
        self.assertEqual([item["id"] for item in dataset.find_processes(input_id="start")["items"]], ["template"])
        self.assertEqual(dataset.get_process("template")["item"]["outputs"], template["outputs"])
        trace = dataset.trace_processes(start_id="start", target_id="product")
        self.assertEqual(trace["paths"], [])
        self.assertEqual(trace["processes"], [])
        leaves = {leaf["resource_id"]: leaf for leaf in trace["leaves"]}
        self.assertEqual(leaves["product"]["status"], "unresolved")
        self.assertTrue(any(entry["domain"] == "trace.outputs" and entry["status"] == "partial" for entry in trace["coverage"]))

    def test_wildcard_group_members_connect_the_concrete_trace_resource(self):
        resources = [resource("group-wild", registry_name="test:log", metadata=32767),
                     resource("concrete-log", registry_name="test:log", metadata=4), resource("plank")]
        groups = [{"id": "logs", "kind": "ore_dict", "name": "logWood", "members": ["group-wild"], "provenance": {}}]
        processes = [process("cut", [slot(choice(None, "ore_dict", group="logs"))], ["plank"])]
        dataset = Dataset.import_snapshot(snapshot(self.root / "capture", resources=resources, groups=groups, processes=processes), self.root / "db.sqlite")
        self.assertEqual(dataset.find_processes(input_id="concrete-log")["total"], 1)
        trace = dataset.trace_processes(start_id="concrete-log", target_id="plank")
        self.assertTrue(any(edge["source"] == "resource:concrete-log" and edge["target"] == "process:cut" for edge in trace["edges"]))

    def test_ordered_ingredient_lookup_does_not_scan_the_item_catalog(self):
        rows = [resource(f'other-{i}') for i in range(2000)]
        rows.extend([resource('z1', registry_name='test:part'), resource('z2', registry_name='test:part', metadata=2)])
        dataset = Dataset.import_snapshot(snapshot(self.root / 'capture', resources=rows), self.root / 'db.sqlite')
        with dataset._connect() as con:
            for mode, expected in [('exact', ['z1']), ('wildcard', ['z1', 'z2'])]:
                predicate = choice('z1', mode)
                predicate['match']['nbt_sensitive'] = False
                # Count SQLite instructions instead of relying on wall time or plan text
                ticks = []
                con.set_progress_handler(lambda: ticks.append(1), 100)
                try:
                    self.assertEqual(choice_resources(con, predicate), expected)
                finally:
                    con.set_progress_handler(None, 0)
                self.assertLess(len(ticks), 10, mode)

    def test_overlapping_wildcard_and_exact_members_share_global_order_and_limit(self):
        resources = [resource(id, registry_name="test:part", metadata=meta)
                     for id, meta in (("z", 32767), ("b", 1), ("a", 9), ("c", 1))]
        groups = [{"id": "parts", "kind": "ore_dict", "name": "part", "members": ["z", "b"], "provenance": {}}]
        dataset = Dataset.import_snapshot(snapshot(self.root / "capture", resources=resources, groups=groups),
                                          self.root / "db.sqlite")
        predicate = choice(None, "ore_dict", group="parts")
        with dataset._connect() as con:
            self.assertEqual(choice_resources(con, predicate), ["a", "b", "c", "z"])
            self.assertEqual(choice_resources(con, predicate, limit=3), ["a", "b", "c"])
            self.assertEqual(choice_resources(con, predicate, candidate_id="b", limit=1), ["b"])

    def test_group_matching_honors_explicit_nbt_sensitivity(self):
        for mode in ("ore_dict", "unified"):
            with self.subTest(mode=mode):
                def tag(value):
                    return {"type": "compound", "value": {"mode": {"type": "int", "value": value}}}
                resources = [resource("one", registry_name="test:part", nbt=tag(1)),
                             resource("two", registry_name="test:part", nbt=tag(2)), resource("product"), resource("default-product")]
                groups = [{"id": "parts", "kind": "ore_dict", "name": "part", "members": ["one"], "provenance": {}}]
                strict = choice("one", mode, group="parts")
                strict["match"]["nbt_sensitive"] = True
                processes = [process("strict", [slot(strict)], ["product"], family="strict"),
                             process("default", [slot(choice("one", mode, group="parts"))], ["default-product"], family="default")]
                dataset = Dataset.import_snapshot(snapshot(self.root / mode, resources=resources, groups=groups, processes=processes), self.root / f"{mode}.sqlite")
                self.assertEqual(dataset.find_processes(input_id="two", family="strict")["total"], 0)
                self.assertEqual(dataset.find_processes(input_id="one", family="strict")["total"], 1)
                self.assertEqual(dataset.find_processes(input_id="two", family="default")["total"], 1)
                trace = dataset.trace_processes(start_id="one", target_id="product")
                strict_inputs = {edge["source"] for edge in trace["edges"] if edge["target"] == "process:strict"}
                self.assertEqual(strict_inputs, {"resource:one"})
                default_trace = dataset.trace_processes(start_id="one", target_id="default-product")
                default_inputs = {edge["source"] for edge in default_trace["edges"] if edge["target"] == "process:default"}
                self.assertEqual(default_inputs, {"resource:one", "resource:two"})

    def test_trace_preserves_branch_inputs_cycles_and_reports_limits(self):
        rows = [resource(id) for id in ("ore", "mold", "acid", "a", "b", "product", "byproduct")]
        processes = [process("smelt", [slot(choice("ore")), slot(choice("mold"), role="presence"), slot(choice("acid"))], ["a", "byproduct"]),
                     process("forward", [slot(choice("a"))], ["b", "a"]),
                     process("recycle", [slot(choice("b"))], ["a"]),
                     process("finish", [slot(choice("b"))], ["product"], conditions={"cleanroom": True})]
        sources = [{"id": "mold-source", "kind": "trade", "display_name": "mold", "outputs": [{"resource_id": "mold"}],
                    "environment_ids": [], "status": "conditional", "conditions": {"villager": True}, "parameters": {}, "provenance": {}}]
        coverage = [{"id": "partial-sources", "domain": "acquisition", "status": "partial", "records": 1,
                     "reason": "other mods not captured", "provenance": {}}]
        dataset = Dataset.import_snapshot(snapshot(self.root / "capture", resources=rows, processes=processes, sources=sources, coverage=coverage), self.root / "db.sqlite")
        result = dataset.trace_processes(start_id="ore", target_id="product")
        self.assertEqual({r["id"] for r in result["processes"]}, {"smelt", "forward", "finish"})
        self.assertIn("byproduct", {r["id"] for r in result["resources"]})
        leaves = {r["resource_id"]: r for r in result["leaves"]}
        self.assertEqual(leaves["ore"]["status"], "assumed")
        self.assertEqual(leaves["mold"]["status"], "conditional")
        self.assertEqual(leaves["acid"]["status"], "unresolved")
        self.assertTrue(any({"resource:a", "process:forward"} <= set(cycle) for cycle in result["cycles"]))
        self.assertFalse(result["truncated"])
        limited = dataset.trace_processes(start_id="ore", target_id="product", max_depth=1, max_processes=1)
        self.assertTrue(limited["truncated"])
        self.assertLessEqual(len(limited["processes"]), 1)


if __name__ == "__main__":
    unittest.main()
