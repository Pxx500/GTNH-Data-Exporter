import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from gtnh_data import Dataset, DatasetError
from gtnh_data.acquisition import acquisition_rank, analyze_grounding, summarize_acquisition, unification_preferences, unification_ranks
from .artifacts import choice, process, resource, slot, snapshot


def variant(record):
    return {'process': record, 'selections': {str(i): {'choice_index': 0, 'resource_id': s['choices'][0]['resource_id']}
                                            for i, s in enumerate(record['inputs'])}}


def native_resource(id, prefix, material='Copper', **kwargs):
    record = resource(id, **kwargs)
    record['material_facts'] = {'status': 'associated', 'source_api': 'GTOreDictUnificator.getItemData',
        'association': {'prefix': prefix, 'primary': {'material': {'name': material, 'native_class': 'gregtech.api.enums.Materials'}}}}
    return record


def native_process(id, input, output, family='macerator'):
    record = process(id, [slot(choice(input))], [output], family='gregtech:gt.recipe.' + family)
    record['provenance'] = {'owner': 'GTRecipe', 'map': 'gt.recipe.' + family}
    return record


def native_mining(rid='raw'):
    return {'id': 'mining', 'kind': 'ore_mining', 'display_name': 'Mining', 'status': 'conditional',
        'outputs': [{'resource_id': rid, 'amount': 1, 'chance': {'numerator': 1, 'denominator': 1},
                     'resource_semantics': 'mined_item_baseline'}], 'environment_ids': [],
        'conditions': {'mining': {'material': 'Copper'}}, 'parameters': {},
        'provenance': {'owner': 'GTOreAdapter.getOreDrops'}}


class AcquisitionTests(unittest.TestCase):
    def dataset(self, **collections):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        return Dataset.import_snapshot(snapshot(root / 'snapshot', **collections), root / 'index.sqlite')

    def test_native_anchor_preference_is_not_replacement_and_preserves_nbt(self):
        group = lambda id, anchor, members: {'id': id, 'kind': 'unified', 'name': anchor, 'members': members,
            'provenance': {'owner': 'GTOreDictUnificator.getNonUnifiedStacks'}}
        empty = {'type': 'compound', 'value': {}}
        dataset = self.dataset(resources=[resource('legacy'), resource('canonical'), resource('tagged', nbt=empty)],
            groups=[group('unified:canonical', 'canonical', ['legacy', 'canonical']),
                    group('unified:tagged', 'tagged', ['legacy', 'tagged'])],
            coverage=[{'id': 'other-acquisition', 'domain': 'other-acquisition', 'status': 'unsupported',
                       'records': 0, 'reason': 'Fixture other sources are not captured', 'provenance': {}}])
        with dataset._connect() as conn:
            facts = unification_preferences(conn)
            summary = summarize_acquisition(conn, ['legacy', 'canonical', 'tagged'], snapshot_id=dataset.snapshot_id)
        self.assertEqual(facts['legacy']['preferred_resource_ids'], ['canonical'])
        self.assertEqual(facts['legacy']['status'], 'noncanonical_unification_variant')
        self.assertFalse(facts['legacy']['replacement_confirmed'])
        self.assertLess(acquisition_rank(facts['canonical']), acquisition_rank(facts['legacy']))
        self.assertEqual(summary['resources']['legacy']['acquisition']['status'], 'no_known_acquisition')
        self.assertFalse(summary['resources']['legacy']['acquisition']['obtainable_proven'])
        self.assertEqual(summary['coverage']['status_counts'], {'unsupported': 1})
        self.assertEqual(summary['coverage']['unsupported'][0]['id'], 'other-acquisition')

    def test_compact_ranks_agree_with_page_evidence_for_repeated_and_conflicting_anchors(self):
        groups = [{'id': f'group:{i}', 'kind': 'unified', 'name': anchor, 'members': members,
                   'provenance': {'owner': 'GTOreDictUnificator.getNonUnifiedStacks'}}
                  for i, (anchor, members) in enumerate([
                      ('a', ['a', 'other', 'alias', 'wild', 'tagged']), ('b', ['other']), ('a', ['other', 'alias'])])]
        rows = [resource(rid) for rid in ('a', 'b', 'alias', 'other')]
        rows.extend([resource('wild', metadata=32767), resource('tagged', nbt={'type': 'int', 'value': 1})])
        dataset = self.dataset(resources=rows, groups=groups)
        with dataset._connect() as conn:
            ranks = unification_ranks(conn)
            self.assertEqual(unification_ranks(conn, ['other', 'alias', 'wild', 'alias']), {'other': 2, 'alias': 3})
            self.assertEqual(unification_ranks(conn, []), {})
            facts = unification_preferences(conn, [row['id'] for row in rows])
            self.assertEqual(facts, unification_preferences(conn))
        self.assertEqual(ranks, {rid: acquisition_rank(fact) for rid, fact in facts.items()})
        self.assertEqual(ranks, {'a': 0, 'other': 2, 'alias': 3})

    def test_multiple_native_anchors_are_ambiguous(self):
        groups = [{'id': f'unified:{anchor}', 'kind': 'unified', 'name': anchor, 'members': ['variant', anchor],
                   'provenance': {'owner': 'GTOreDictUnificator.getNonUnifiedStacks'}} for anchor in ('a', 'b')]
        dataset = self.dataset(resources=[resource(id) for id in ('variant', 'a', 'b')], groups=groups)
        with dataset._connect() as conn:
            facts = unification_preferences(conn, ['variant'])
        self.assertEqual(facts['variant']['status'], 'ambiguous')
        self.assertEqual(facts['variant']['preferred_resource_ids'], ['a', 'b'])

    def test_dynamic_outputs_unknown_matchers_and_zero_chance_do_not_confirm_producers(self):
        dynamic = process('dynamic', [slot(choice('seed'))], ['template'], conditions={'dynamic_output': 'unresolved'})
        opaque = process('opaque', [slot(choice('seed', 'native_unknown'))], ['template'], executable=None)
        zero = process('zero', [slot(choice('seed'))], ['zero'])
        zero['outputs'][0]['chance']['numerator'] = 0
        unknown = process('chance_unknown', [slot(choice('seed'))], ['unknown'])
        unknown['outputs'][0]['chance'] = None
        good = process('good', [slot(choice('seed'))], ['product'])
        source = {'id': 'native', 'kind': 'ore_mining', 'display_name': 'conditional native rule',
                  'outputs': [{'resource_id': 'ore', 'amount': 1}], 'environment_ids': [],
                  'status': 'conditional', 'conditions': {}, 'parameters': {}, 'provenance': {}}
        dataset = self.dataset(resources=[resource(id) for id in ('seed', 'template', 'zero', 'unknown', 'product', 'ore')],
            processes=[dynamic, opaque, zero, unknown, good], sources=[source])
        with dataset._connect() as conn:
            facts = summarize_acquisition(conn, ['template', 'zero', 'unknown', 'product', 'ore'], snapshot_id=dataset.snapshot_id)['resources']
        self.assertEqual(facts['template']['acquisition']['unresolved_producer_count'], 2)
        self.assertEqual(facts['template']['acquisition']['eligible_producer_count'], 0)
        self.assertEqual(facts['zero']['acquisition']['status'], 'no_known_acquisition')
        self.assertEqual(facts['unknown']['acquisition']['status'], 'unresolved_producer_only')
        self.assertEqual(facts['product']['acquisition']['status'], 'eligible_producer')
        self.assertEqual(facts['ore']['acquisition']['status'], 'known_source')
        self.assertFalse(facts['ore']['acquisition']['obtainable_proven'])

    def test_closed_cycle_requires_a_seed_and_every_and_input(self):
        variants = [variant(process('ab', [slot(choice('a')), slot(choice('tool'), role='presence')], ['b'])),
                    variant(process('ba', [slot(choice('b'))], ['a']))]
        cold = analyze_grounding(variants, [], ['tool'], True)
        self.assertEqual(cold['resources'].get('a', {}).get('status'), 'no_known_grounded_path')
        self.assertEqual(cold['unseeded_cycles'][0]['resource_ids'], ['a', 'b'])
        self.assertNotIn('b', analyze_grounding(variants, [], ['a'], True)['reachable_resource_ids'])
        warm = analyze_grounding(variants, [], ['a', 'tool'], True)
        self.assertIn('b', warm['reachable_resource_ids'])

    def test_world_origin_distinguishes_generation_baseline_and_rule_candidates(self):
        def source(id, rid, semantics, status='conditional'):
            record = {'id': id, 'kind': 'ore_mining' if semantics != 'generated_ore_block_not_mining_drop' else 'ore_vein',
                'display_name': id, 'status': status, 'outputs': [{'resource_id': rid, 'amount': 1,
                    'chance': {'numerator': 1, 'denominator': 1}, 'resource_semantics': semantics}],
                'environment_ids': ['dim'], 'conditions': {'mining': {'material': 'Copper'}},
                'parameters': {'generated_source_id': 'generation', 'generated_resource_id': 'block'}, 'provenance': {}}
            if semantics == 'mined_item_rule_candidate':
                record['outputs'] = [{'resource_id': rid, 'resource_semantics': semantics}]
                record['parameters']['output_rule'] = {'kind': 'gt_small_ore_fortune0', 'version': 1,
                    'scope': 'per_qualifying_native_base_harvest', 'evaluation_order': ['primary', 'host'],
                    'primary': {'kind': 'weighted_draws_with_replacement', 'draw_count': 1, 'amount_per_draw': 1,
                        'total_weight': 1, 'candidates': [{'resource_id': rid, 'weight': 1}], 'empty_pool_behavior': 'emit_nothing'},
                    'host': {'kind': 'exclusive_choice', 'outcomes': [
                        {'probability': {'numerator': 2, 'denominator': 3}, 'outputs': [],
                            'native_cases': [{'case': 'none', 'probability': {'numerator': 2, 'denominator': 3}}]},
                        {'probability': {'numerator': 1, 'denominator': 3}, 'outputs': [{'resource_id': rid, 'amount': 1}],
                            'native_cases': [{'case': 'pure', 'probability': {'numerator': 1, 'denominator': 9}},
                                             {'case': 'impure', 'probability': {'numerator': 2, 'denominator': 9}}]}]}}
            return record
        dataset = self.dataset(resources=[resource(id) for id in ('block', 'raw', 'crushed', 'disabled')],
            processes=[process('recycle', [slot(choice('raw'))], ['raw'])],
            sources=[source('generation', 'block', 'generated_ore_block_not_mining_drop'),
                     source('baseline', 'raw', 'mined_item_baseline'),
                     source('rule', 'crushed', 'mined_item_rule_candidate'),
                     source('off', 'disabled', 'mined_item_baseline', 'disabled')],
            environments=[{'id': 'dim', 'name': 'Test world', 'dimension_id': 42, 'provider': None, 'properties': {}, 'provenance': {}}])
        with dataset._connect() as conn:
            facts = summarize_acquisition(conn, ['block', 'raw', 'crushed', 'disabled'],
                snapshot_id=dataset.snapshot_id, include_source_details=True)['resources']
        self.assertEqual(facts['block']['provenance']['world_source']['status'], 'generated_block_only')
        self.assertEqual(facts['raw']['provenance']['world_source']['status'], 'captured_inventory_source')
        self.assertEqual(facts['crushed']['provenance']['world_source']['status'], 'mining_rule_candidate_only')
        self.assertEqual(facts['disabled']['provenance']['world_source']['status'], 'no_active_source_evidence')
        evidence = facts['raw']['provenance']['world_source']['evidence'][0]
        self.assertEqual(evidence['environments'][0]['dimension_id'], 42)
        self.assertEqual(evidence['generated_resource_id'], 'block')
        self.assertEqual(facts['raw']['provenance']['renewable']['status'], 'unknown')
        self.assertTrue(facts['raw']['provenance']['basic_suggestion']['suggested'])
        self.assertFalse(facts['block']['provenance']['basic_suggestion']['suggested'])

    def test_selected_or_variant_does_not_require_unselected_choices(self):
        p = process('or', [slot(choice('seed'), choice('missing'))], ['result'])
        grounded = analyze_grounding([variant(p)], [], ['seed'], True)
        self.assertEqual(grounded['resources']['result']['status'], 'structural_reachable')
        incomplete = analyze_grounding([variant(p)], [], [], False, limit_reasons=['candidate_depth'])
        self.assertEqual(incomplete['resources']['result']['status'], 'incomplete')
        self.assertFalse(incomplete['execution_proven'])

    def test_initial_processing_follows_native_material_and_bounded_ore_steps(self):
        resources = [native_resource(id, prefix) for id, prefix in (
            ('raw', 'rawOre'), ('crushed', 'crushed'), ('impure', 'dustImpure'), ('dust', 'dust'),
            ('legacy_dust', 'dust'), ('ingot', 'ingot'), ('plate', 'plate'))]
        recipes = [native_process('crush', 'raw', 'crushed', 'hammer'),
                   native_process('grind', 'crushed', 'impure'), native_process('clean', 'impure', 'dust', 'centrifuge'),
                   native_process('smelt', 'dust', 'ingot'), native_process('form', 'ingot', 'plate'),
                   native_process('recycle', 'plate', 'legacy_dust')]
        dataset = self.dataset(resources=resources, processes=recipes, sources=[native_mining()],
            groups=[{'id': 'unified:dust', 'kind': 'unified', 'name': 'dust', 'members': ['dust', 'legacy_dust'],
                'provenance': {'owner': 'GTOreDictUnificator.getNonUnifiedStacks'}}])
        with dataset._connect() as conn:
            facts = summarize_acquisition(conn, [r['id'] for r in resources], snapshot_id=dataset.snapshot_id)['resources']
        for rid in ('crushed', 'impure', 'dust'):
            self.assertEqual(facts[rid]['provenance']['initial_processing']['status'], 'inferred')
            self.assertTrue(facts[rid]['provenance']['basic_suggestion']['suggested'])
        evidence = facts['dust']['provenance']['initial_processing']['evidence'][0]
        self.assertEqual(evidence['process_ids'], ['crush', 'grind', 'clean'])
        self.assertEqual(evidence['source_resource_id'], 'raw')
        self.assertEqual(evidence['source_semantics'], 'mined_item_baseline')
        for rid in ('raw', 'legacy_dust', 'ingot', 'plate'):
            self.assertEqual(facts[rid]['provenance']['initial_processing']['status'], 'no_bounded_evidence')

    def test_resource_search_without_acquisition_preserves_rank_scope_and_records(self):
        resources = [native_resource(id, 'dust', metadata=metadata, registry_name='test:dust', nbt=nbt)
                     for id, metadata, nbt in [('alias', 1, None), ('preferred', 2, None),
                                               ('tagged', 2, {'type': 'compound', 'value': {}}), ('excluded', 3, None)]]
        for record in resources:
            record['display_name'] = 'Copper Dust'
        dataset = self.dataset(resources=resources, groups=[{
            'id': 'unified:preferred', 'kind': 'unified', 'name': 'preferred', 'members': ['alias', 'preferred'],
            'provenance': {'owner': 'GTOreDictUnificator.getNonUnifiedStacks'}}])
        scope = {'excluded_resource_ids': ['excluded']}
        dataset.save_boundary_profile('dust', name='Dust', base_resource_ids=[], scope=scope)
        searches = [({'q': 'copper dust', 'kind': 'item', 'scope': scope}, ['preferred', 'tagged', 'alias']),
                    ({'q': '', 'profile_id': 'dust', 'offset': 1, 'limit': 1}, ['preferred'])]
        with patch('gtnh_data.acquisition.summarize_acquisition', side_effect=AssertionError('unexpected inference')):
            pages = [dataset.find_resources(**query, include_acquisition=False) for query, _ in searches]
        for (query, expected), page in zip(searches, pages):
            with self.subTest(query=query):
                self.assertEqual(page['total'], 3)
                self.assertEqual([item['id'] for item in page['items']], expected)
                self.assertEqual(page['items'], [dataset.get_resource(id)['item'] for id in expected])
                enriched = dataset.find_resources(**query)
                for item in enriched['items']:
                    self.assertIn('acquisition', item.pop('acquisition_analysis'))
                self.assertEqual(page, enriched)
                self.assertEqual(dataset.find_resources(**query, include_acquisition=False), page)

    def test_resource_search_requires_boolean_include_acquisition(self):
        dataset = self.dataset(resources=[resource('dust')])
        for value in (None, 0, 'false'):
            with self.subTest(value=value), self.assertRaisesRegex(DatasetError, 'include_acquisition'):
                dataset.find_resources(include_acquisition=value)

    def test_scoped_acquisition_and_cache_follow_profile_changes(self):
        recipe = native_process('crush', 'raw', 'crushed')
        dataset = self.dataset(resources=[native_resource('raw', 'rawOre'), native_resource('crushed', 'crushed')],
            processes=[recipe], sources=[native_mining()])
        saved = dataset.save_boundary_profile('ore', name='Ore', base_resource_ids=[])

        def find(q=''):
            page = dataset.find_resources(q=q, profile_id='ore')
            return next(item['acquisition_analysis'] for item in page['items'] if item['id'] == 'crushed')

        self.assertEqual(find()['acquisition']['process_ids'], ['crush'])
        revision = saved['item']['revision']
        saved = dataset.save_boundary_profile('ore', name='Ore', base_resource_ids=[],
            scope={'excluded_family_ids': [recipe['family']]}, expected_revision=revision)
        for fact in (find(), find('crushed'), dataset.inspect_acquisition('crushed', profile_id='ore')['item']):
            self.assertEqual(fact['acquisition']['process_ids'], [])
            self.assertEqual(fact['provenance']['initial_processing']['status'], 'no_bounded_evidence')
            self.assertFalse(fact['provenance']['basic_suggestion']['suggested'])
        dataset.save_boundary_profile('ore', name='Ore', base_resource_ids=[], expected_revision=saved['item']['revision'])
        self.assertEqual(find()['acquisition']['process_ids'], ['crush'])
        self.assertTrue(find()['provenance']['basic_suggestion']['suggested'])

    def test_resource_scope_excludes_coproducts_and_inputs_from_acquisition(self):
        recipe = native_process('crush', 'raw', 'crushed')
        recipe['outputs'].append({'resource_id': 'byproduct', 'amount': 1, 'chance': {'numerator': 1, 'denominator': 1}})
        dataset = self.dataset(resources=[native_resource('raw', 'rawOre'), native_resource('crushed', 'crushed'),
            resource('byproduct', registry_name='other:byproduct')], processes=[recipe], sources=[native_mining()],
            groups=[{'id': 'excluded', 'kind': 'ore_dict', 'name': 'excluded', 'members': ['raw'], 'provenance': {}}])
        scopes = [{'excluded_resource_ids': ['raw']}, {'excluded_group_ids': ['excluded']},
                  {'excluded_namespaces': ['other']}]
        for scope in scopes:
            with self.subTest(scope=scope):
                result = dataset.inspect_acquisition('crushed', scope=scope)
                fact = result['item']
                self.assertEqual(fact['acquisition']['process_ids'], [])
                self.assertEqual(fact['provenance']['initial_processing']['status'], 'no_bounded_evidence')
                self.assertFalse(fact['provenance']['basic_suggestion']['suggested'])
                page = dataset.find_resources(q='crushed', scope=scope)
                self.assertEqual(page['items'][0]['acquisition_analysis']['acquisition']['process_ids'], [])

    def test_scope_accepts_one_thousand_exclusions_without_sql_expression_overflow(self):
        dataset = self.dataset(resources=[resource('keep'), resource('remove')],
            groups=[{'id': 'group', 'kind': 'ore_dict', 'name': 'group', 'members': ['remove'], 'provenance': {}}])
        scope = {'excluded_namespaces': [f'namespace{i}' for i in range(1000)],
                 'excluded_resource_ids': ['remove'], 'excluded_group_ids': ['group']}
        for query in ('', 'keep'):
            self.assertEqual([item['id'] for item in dataset.find_resources(q=query, scope=scope)['items']], ['keep'])

    def test_initial_processing_requires_a_consumed_matching_input(self):
        for case in ('zero', 'tagged'):
            with self.subTest(case=case):
                recipe = native_process('crush', 'raw', 'crushed')
                anchor = native_resource('anchor', 'rawOre')
                anchor['nbt'] = {'type': 'int', 'value': 1}
                if case == 'zero':
                    recipe['inputs'][0]['consumption_chance'] = {'numerator': 0, 'denominator': 1}
                else:
                    ingredient = choice('anchor', 'unified', group='ores')
                    ingredient['match']['nbt_sensitive'] = True
                    recipe['inputs'] = [slot(ingredient)]
                dataset = self.dataset(resources=[native_resource('raw', 'rawOre'), anchor,
                    native_resource('crushed', 'crushed')], processes=[recipe], sources=[native_mining()],
                    groups=[{'id': 'ores', 'kind': 'unified', 'name': 'raw', 'members': ['raw', 'anchor'], 'provenance': {}}])
                fact = dataset.inspect_acquisition('crushed')['item']
                self.assertEqual(fact['provenance']['initial_processing']['status'], 'no_bounded_evidence')

    def test_scoped_group_input_uses_only_remaining_members_for_processing(self):
        recipe = native_process('crush', 'raw', 'crushed')
        recipe['inputs'] = [slot(choice('raw', 'unified', group='ores'))]
        alternate_source = native_mining('alternate')
        alternate_source['id'] = 'alternate_mining'
        dataset = self.dataset(resources=[native_resource('raw', 'rawOre'), native_resource('alternate', 'rawOre'),
            native_resource('crushed', 'crushed')], processes=[recipe], sources=[native_mining(), alternate_source],
            groups=[{'id': 'ores', 'kind': 'unified', 'name': 'raw', 'members': ['raw', 'alternate'], 'provenance': {}}])
        fact = dataset.inspect_acquisition('crushed', scope={'excluded_resource_ids': ['raw']})['item']
        self.assertEqual(fact['acquisition']['process_ids'], ['crush'])
        evidence = fact['provenance']['initial_processing']['evidence']
        self.assertEqual([item['source_resource_id'] for item in evidence], ['alternate'])

    def test_native_underground_fluid_definition_is_source_evidence_without_fixed_inventory_quantity(self):
        gas = resource('gas')
        gas.update(kind='fluid', metadata=None)
        source = {'id': 'gas_world', 'kind': 'underground_fluid', 'display_name': 'Gas world definition',
            'status': 'conditional', 'outputs': [{'resource_id': 'gas', 'chance': None}], 'environment_ids': [],
            'conditions': {'dimension_rule': '0'}, 'parameters': {'min_amount': 10, 'max_amount': 350},
            'provenance': {'owner': 'GTMod.proxy.mUndergroundOil'}}
        dataset = self.dataset(resources=[gas], sources=[source])
        with dataset._connect() as conn:
            fact = summarize_acquisition(conn, ['gas'], snapshot_id=dataset.snapshot_id)['resources']['gas']
        self.assertEqual(fact['provenance']['world_source']['evidence_counts']['direct_world_source'], 1)
        self.assertFalse(fact['provenance']['world_source']['inventory_obtainable_proven'])
        self.assertEqual(fact['provenance']['renewable']['status'], 'unknown')

    def test_underground_blacklist_metadata_is_preserved_without_changing_acquisition(self):
        gas = resource('gas')
        gas.update(kind='fluid', metadata=None)
        source = {'id': 'gas_world', 'kind': 'underground_fluid', 'display_name': 'Gas world definition',
            'status': 'conditional', 'outputs': [{'resource_id': 'gas', 'chance': None}],
            'environment_ids': ['rule'], 'conditions': {'dimension_rule': '0'},
            'parameters': {'min_amount': 10, 'max_amount': 350},
            'provenance': {'owner': 'GTMod.proxy.mUndergroundOil'}}
        captured = {'status': 'captured', 'source_api': 'gregtech.GTMod.proxy.mUndergroundOil.blackList',
            'scope': 'native_numeric_filter_not_resolved_availability'}
        cases = (None, dict(captured, dimension_ids=[-1, 0, 0, 7]), dict(captured, dimension_ids=[]),
            {'status': 'unresolved', 'source_api': captured['source_api'], 'dimension_ids': None,
             'reason': 'native_array_is_null', 'scope': captured['scope']})
        baseline = None
        for blacklist in cases:
            with self.subTest(blacklist=blacklist):
                properties = {'native_rule': '0', 'uninterpreted_optional': None}
                if blacklist is not None:
                    properties['dimension_blacklist'] = blacklist
                environment = {'id': 'rule', 'name': 'Native rule', 'dimension_id': None,
                    'provider': None, 'properties': properties, 'provenance': {}}
                dataset = self.dataset(resources=[gas], sources=[source], environments=[environment])
                result = dataset.inspect_acquisition('gas', max_depth=1, max_processes=1,
                    max_variants=1, max_resources=1)
                self.assertEqual(dataset.get_source('gas_world')['item'], source)
                fact = result['item']
                world = fact['provenance']['world_source']
                evidence = world['evidence'][0]
                self.assertEqual(evidence['environments'], [environment])
                self.assertEqual(evidence['status'], source['status'])
                self.assertEqual(evidence['classification'], 'direct_world_source')
                self.assertEqual(world['status'], 'captured_inventory_source')
                self.assertFalse(world['inventory_obtainable_proven'])
                if baseline is None:
                    baseline = fact['acquisition']
                self.assertEqual(fact['acquisition'], baseline)
                self.assertFalse(fact['acquisition']['obtainable_proven'])

    def test_initial_processing_rejects_material_changes_and_unproven_world_blocks(self):
        generation = native_mining('block')
        generation.update(id='generation', kind='ore_vein')
        generation['outputs'][0]['resource_semantics'] = 'generated_ore_block_not_mining_drop'
        recipes = [native_process('unmined', 'block', 'crushed'),
                   native_process('different_material', 'raw', 'other'),
                   native_process('unresolved', 'raw', 'dynamic')]
        recipes[-1]['conditions']['dynamic_output'] = 'unresolved'
        dataset = self.dataset(resources=[native_resource('block', 'ore'), native_resource('raw', 'rawOre'),
            native_resource('crushed', 'crushed'), native_resource('other', 'crushed', 'Tin'),
            native_resource('dynamic', 'crushed')], processes=recipes, sources=[native_mining(), generation])
        with dataset._connect() as conn:
            facts = summarize_acquisition(conn, ['crushed', 'other', 'dynamic'], snapshot_id=dataset.snapshot_id)['resources']
        for fact in facts.values():
            self.assertEqual(fact['provenance']['initial_processing']['status'], 'no_bounded_evidence')

    def test_initial_processing_stops_before_four_steps_and_rejects_byproducts_nbt_and_extra_solids(self):
        recipes = [native_process('crush', 'raw', 'crushed'),
                   native_process('wash', 'crushed', 'purified', 'orewasher'),
                   native_process('grind', 'purified', 'pure'),
                   native_process('clean', 'pure', 'dust', 'centrifuge'),
                   native_process('tagged', 'tagged_raw', 'tagged_crushed'),
                   native_process('compound', 'raw', 'compound_crushed'),
                   native_process('byproduct', 'raw', 'crushed')]
        recipes[-2]['inputs'].append(slot(choice('extra')))
        recipes[-1]['outputs'].append({'resource_id': 'byproduct', 'amount': 1, 'chance': {'numerator': 1, 'denominator': 1}})
        tagged_source = native_mining('tagged_raw')
        tagged_source['id'] = 'tagged_mining'
        dataset = self.dataset(resources=[native_resource(id, prefix) for id, prefix in (
            ('raw', 'rawOre'), ('crushed', 'crushed'), ('purified', 'crushedPurified'), ('pure', 'dustPure'),
            ('dust', 'dust'), ('tagged_crushed', 'crushed'), ('compound_crushed', 'crushed'), ('byproduct', 'crushed'))]
            + [resource('extra'), native_resource('tagged_raw', 'rawOre', nbt={'type': 'compound', 'value': {}})],
            processes=recipes, sources=[native_mining(), tagged_source])
        with dataset._connect() as conn:
            facts = summarize_acquisition(conn, ['dust', 'tagged_crushed', 'compound_crushed', 'byproduct'],
                snapshot_id=dataset.snapshot_id)['resources']
        for fact in facts.values():
            self.assertEqual(fact['provenance']['initial_processing']['status'], 'no_bounded_evidence')

    def test_initial_processing_uses_source_backed_native_group_choice_without_relabeling_output_variants(self):
        recipe = native_process('crush', 'representative', 'crushed')
        recipe['inputs'] = [slot(choice('representative', 'unified', group='native:ore'))]
        dataset = self.dataset(resources=[native_resource(id, prefix) for id, prefix in (
            ('raw', 'rawOre'), ('representative', 'rawOre'), ('crushed', 'crushed'), ('legacy_crushed', 'crushed'))],
            processes=[recipe], sources=[native_mining()], groups=[
                {'id': 'native:ore', 'kind': 'unified', 'name': 'representative', 'members': ['representative', 'raw'], 'provenance': {}},
                {'id': 'native:crushed', 'kind': 'unified', 'name': 'crushed', 'members': ['crushed', 'legacy_crushed'], 'provenance': {}}])
        with dataset._connect() as conn:
            facts = summarize_acquisition(conn, ['crushed', 'legacy_crushed'], snapshot_id=dataset.snapshot_id)['resources']
        self.assertEqual(facts['crushed']['provenance']['initial_processing']['status'], 'inferred')
        self.assertEqual(facts['crushed']['provenance']['initial_processing']['evidence'][0]['source_resource_id'], 'raw')
        self.assertEqual(facts['legacy_crushed']['provenance']['initial_processing']['status'], 'no_bounded_evidence')

    def test_unresolved_output_template_cannot_ground_a_resource(self):
        p = process('dynamic', [slot(choice('seed'))], ['template'], conditions={'dynamic_output': 'unresolved'})
        result = analyze_grounding([variant(p)], [], ['seed'], True)
        self.assertNotIn('template', result['reachable_resource_ids'])
        self.assertEqual(result['resources']['template']['status'], 'incomplete')


if __name__ == '__main__':
    unittest.main()
