import tempfile
import unittest
from pathlib import Path

from gtnh_data import Dataset, DatasetError
from .artifacts import choice, process, resource, slot, snapshot


class NetworkPlanningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def dataset(self, records, ids, **collections):
        return Dataset.import_snapshot(snapshot(self.root / 'snapshot',
            resources=[resource(id) for id in ids], processes=records, **collections), self.root / 'index.sqlite')

    def test_producer_ranking_prefers_explicit_recipes_then_feeds_then_closes_coproducts(self):
        dataset = self.dataset([
            process('a', [slot(choice('other'))], ['target']),
            process('b', [slot(choice('feed'))], ['target']),
            process('z', [slot(choice('part'))], ['target', 'byproduct']),
            process('from-feed', [slot(choice('feed'))], ['part']),
            process('from-loop', [slot(choice('byproduct'))], ['part']),
        ], ['target', 'part', 'feed', 'other', 'byproduct'])
        result = dataset.discover_network('target', allowed_feed_ids=['feed'],
                                          preferred_process_ids=['z'], max_variants=3)
        self.assertEqual([v['process_id'] for v in result['variants']], ['z', 'b', 'from-loop'])
        self.assertIn('candidate_variant_limit', result['limit_reasons'])

    def test_net_gain_closes_a_deficit_but_still_requires_start_stock(self):
        grow = process('grow', [slot(choice('seed'))], ['seed'])
        grow['outputs'][0]['amount'] = 2
        dataset = self.dataset([
            process('finish', [slot(choice('seed'))], ['target']),
            process('a', [slot(choice('rock'))], ['seed']),
            process('b', [slot(choice('dust'))], ['seed']),
            process('blocked', [slot(choice('seed'))], ['seed', 'waste']),
            grow,
        ], ['target', 'seed', 'rock', 'dust', 'waste'])
        options = dict(allowed_feed_ids=[], max_variants=3)
        raw = dataset.discover_network('target', **options)
        self.assertEqual([v['process_id'] for v in raw['variants']], ['finish', 'a', 'blocked'])
        result = dataset.plan_network('target', **options, scope={'excluded_resource_ids': ['waste']},
                                      start_stock={}, timeout_seconds=30)
        discovery = result['discovery']
        self.assertEqual([v['process_id'] for v in discovery['variants']], ['finish', 'a', 'grow'])
        self.assertEqual(discovery['exclusions']['counts'], {'output_resource_scope': 1})
        self.assertIn('candidate_variant_limit', discovery['limit_reasons'])
        solution = result['solutions'][0]
        self.assertTrue(solution['witness_verified'])
        self.assertEqual(solution['net_imports'], {})
        self.assertFalse(solution['startup']['feasible'])
        self.assertEqual(solution['startup']['required_start_stock'], {'seed': {'numerator': 1, 'denominator': 1}})
        seeded = dataset.plan_network('target', **options, scope={'excluded_resource_ids': ['waste']},
                                      start_stock={'seed': 1}, timeout_seconds=30)['solutions'][0]['startup']
        self.assertTrue(seeded['feasible'])
        self.assertEqual([step['process_id'] for step in seeded['steps']], ['grow', 'finish'])
        with self.assertRaisesRegex(DatasetError, 'yield_mode'):
            dataset.plan_network('target', **options, yield_mode='invalid')

    def test_feed_neighborhood_connects_a_chain_before_unrelated_producers(self):
        records = [process('a', [slot(choice('waste'))], ['target']),
                   process('b', [slot(choice('target'))], ['part']),
                   process('z', [slot(choice('part'))], ['target']),
                   process('step', [slot(choice('precursor'))], ['part']),
                   process('source', [slot(choice('feed'))], ['precursor'])]
        dataset = self.dataset(records, ['target', 'part', 'precursor', 'feed', 'waste'])
        result = dataset.discover_network('target', allowed_feed_ids=['feed'], max_variants=3)
        self.assertEqual([v['process_id'] for v in result['variants']], ['z', 'step', 'source'])
        self.assertIn('candidate_variant_limit', result['limit_reasons'])
        scoped = dataset.plan_network('target', allowed_feed_ids=['feed'], objective='recipe_runs',
                                      scope={'excluded_resource_ids': ['precursor']})
        self.assertEqual(scoped['solutions'], [])
        self.assertEqual(scoped['status'], 'incomplete')

    def test_rejected_view_does_not_send_a_feed_conversion_into_disassembly(self):
        records = [process('finish', [slot(choice('ingot'))], ['plate']),
                   process('view', [], ['ingot'], executable=False),
                   process('disassemble', [slot(choice('machine'))], ['ingot', 'waste']),
                   process('smelt', [slot(choice('dust'))], ['ingot']),
                   process('crush', [slot(choice('ore'))], ['dust'])]
        dataset = self.dataset(records, ['ore', 'dust', 'ingot', 'plate', 'machine', 'waste'])
        plan = dataset.plan_network('plate', allowed_feed_ids=['ore'], max_variants=3, timeout_seconds=30)
        self.assertEqual([v['process_id'] for v in plan['discovery']['variants']], ['finish', 'smelt', 'crush'])
        self.assertEqual(plan['solutions'][0]['net_imports'], {'ore': {'numerator': 1, 'denominator': 1}})
        self.assertFalse(plan['coverage_complete'])
        self.assertIn('candidate_variant_limit', plan['discovery']['limit_reasons'])

    def test_direct_conversion_can_reuse_a_previously_selected_producer(self):
        records = [process('finish', [slot(choice('a')), slot(choice('b'))], ['target']),
                   process('make-a', [slot(choice('x'))], ['a']),
                   process('view', [], ['b'], executable=False),
                   process('broad', [slot(choice('machine'))], ['b', 'waste']),
                   process('convert', [slot(choice('a'))], ['b']),
                   process('make-x', [slot(choice('feed'))], ['x'])]
        dataset = self.dataset(records, ['a', 'b', 'target', 'machine', 'waste', 'feed', 'x'])
        result = dataset.discover_network('target', allowed_feed_ids=['feed'], max_variants=4)
        self.assertEqual([v['process_id'] for v in result['variants']], ['finish', 'make-a', 'convert', 'make-x'])

    def test_consumable_first_choice_keeps_a_broad_coproduct_alternative(self):
        records = [process('finish', [slot(choice('part'))], ['target']),
                   process('first', [slot(choice('feed'))], ['part', 'side']),
                   process('broad', [slot(choice('machine'))], ['part', 'waste', 'side']),
                   process('convert', [slot(choice('dust'))], ['part']),
                   process('crush', [slot(choice('feed'))], ['dust'])]
        dataset = self.dataset(records, ['target', 'part', 'feed', 'side', 'machine', 'waste', 'dust'])
        result = dataset.discover_network('target', allowed_feed_ids=['feed'], max_variants=3)
        self.assertEqual([v['process_id'] for v in result['variants']], ['finish', 'first', 'broad'])

    def test_shorter_alternative_reopens_a_depth_limited_dependency(self):
        records = [process('a', [slot(choice('detour'))], ['target']),
                   process('b', [slot(choice('part'))], ['target']),
                   process('detour', [slot(choice('part'))], ['detour']),
                   process('parts', [slot(choice('feed'))], ['part'])]
        dataset = self.dataset(records, ['target', 'detour', 'part', 'feed'])
        result = dataset.discover_network('target', allowed_feed_ids=[], max_depth=2)
        self.assertIn('candidate_depth', result['limit_reasons'])
        self.assertEqual([v['process_id'] for v in result['variants']], ['a', 'detour', 'b', 'parts'])
        result = dataset.discover_network('target', allowed_feed_ids=[], max_depth=3)
        self.assertTrue(result['coverage_complete'])
        self.assertEqual(len(result['variants']), 4)

    def test_later_consumption_promotes_a_pending_presence_requirement(self):
        records = [process('main', [slot(choice('tool'), role='presence'), slot(choice('part'))], ['target']),
                   process('parts', [slot(choice('tool'))], ['part']),
                   process('supply', [slot(choice('feed'))], ['tool']),
                   process('unrelated', [slot(choice('detour'))], ['target'])]
        dataset = self.dataset(records, ['target', 'part', 'feed', 'tool', 'detour'])
        result = dataset.discover_network('target', allowed_feed_ids=['feed'], max_variants=3)
        self.assertEqual([v['process_id'] for v in result['variants']], ['main', 'parts', 'supply'])

    def test_consumed_inputs_precede_tools_but_tool_production_remains_discoverable(self):
        records = [process('main', [slot(choice('tool'), role='presence'), slot(choice('part'))], ['target']),
                   process('toolmaker', [slot(choice('feed'))], ['tool']),
                   process('parts', [slot(choice('feed'))], ['part'])]
        dataset = self.dataset(records, ['target', 'tool', 'part', 'feed'])
        for limit in (2, 3):
            result = dataset.discover_network('target', allowed_feed_ids=['feed'], max_variants=limit)
            self.assertEqual([v['process_id'] for v in result['variants']], ['main', 'parts', 'toolmaker'][:limit])
            self.assertEqual(result['variants'][0]['selections']['0']['resource_id'], 'tool')
            self.assertEqual(result['coverage_complete'], limit == 3)

    def test_feed_member_gets_first_variant_unless_explicitly_selected(self):
        records = [process('main', [slot(choice('anchor', 'unified', group='g', amount=3))], ['target'])]
        dataset = self.dataset(records, ['anchor', 'feed', 'target'], groups=[
            {'id': 'g', 'kind': 'unified', 'name': 'g', 'members': ['anchor', 'feed'], 'provenance': {}}])
        for requested in (None, 'anchor'):
            selections = {'main': {'0': {'choice_index': 0, 'resource_id': requested}}} if requested else None
            result = dataset.discover_network('target', allowed_feed_ids=['feed'], selections=selections,
                                              max_variants=1)
            self.assertEqual(result['variants'][0]['selections']['0']['resource_id'], requested or 'feed')
            self.assertEqual(result['processes']['main'], records[0])
            self.assertEqual(result['coverage_complete'], requested is not None)

    def test_crop_breeder_display_is_not_a_fixed_seed_or_fertilizer_transaction(self):
        model = 'com.gtnewhorizon.cropsnh.farming.mutation.CropMutation'
        record = process('breed', [slot(choice('carrot')), slot(choice('cane')),
            slot(choice('fertilizer', amount=6984))], ['pumpkin'], family='gregtech:cropsnh.recipes.cropBreeder',
            conditions={'enabled': True, 'fake': False, 'native_metadata': {'mutation': {'type': model}}})
        record['provenance'].update(owner='GTRecipe', map='cropsnh.recipes.cropBreeder')
        other = process('other', [slot(choice('carrot'))], ['ordinary'], conditions=record['conditions'])
        other['provenance'].update(owner='GTRecipe', map='other')
        feeds = ['carrot', 'cane', 'fertilizer']
        dataset = self.dataset([record, other], [*feeds, 'pumpkin', 'ordinary'])
        for mode in ('guaranteed', 'expected'):
            with self.subTest(mode=mode):
                result = dataset.plan_network('pumpkin', allowed_feed_ids=feeds, yield_mode=mode)
                self.assertEqual(len(result['solutions']), 0)
                self.assertFalse(result['coverage_complete'])
                self.assertIn('Crop Breeder', result['discovery']['exclusions']['examples'][0]['detail'])
        inspected = dataset.get_process('breed')
        self.assertEqual(inspected['item'], record)
        self.assertEqual(inspected['projection_issue']['native_model'], model)
        self.assertIn('machine tier', inspected['projection_issue']['reason'])
        self.assertFalse(inspected['projection_issue']['voltage_unresolved'])
        self.assertNotIn('projection_issue', dataset.get_process('other'))
        evidence = dataset.inspect_acquisition('pumpkin')['item']['acquisition']
        self.assertEqual(evidence['unresolved_process_ids'], ['breed'])
        self.assertEqual(evidence['eligible_producer_count'], 0)
        self.assertEqual([x['family'] for x in dataset.analyze_statistics()['distributions']], ['assembler'])

    def test_eye_of_harmony_proxies_are_inspectable_but_never_solvable_producers(self):
        records = []
        for id, executable in [('old', True), ('new', None)]:
            conditions = {'enabled': True, 'fake': False, 'special_items': {
                'type': 'tectech.recipe.EyeOfHarmonyRecipe',
                'status': 'uninterpreted' if executable else 'captured_native_declaration'}}
            if executable is None:
                conditions.update(dynamic_inputs='unresolved', dynamic_output='unresolved',
                                  recipe_voltage_tier_status='unresolved')
            p = process(id, [slot(choice('dimension'), role='presence')], [id + '_dust'],
                        family='gregtech:gt.recipe.eyeofharmony', executable=executable, conditions=conditions)
            p['provenance']['owner'] = 'GTRecipe'
            p['eu_per_tick'] = 0
            records.append(p)
        dataset = self.dataset(records, ['dimension', 'old_dust', 'new_dust'])
        for p in records:
            with self.subTest(process=p['id']):
                target = p['outputs'][0]['resource_id']
                discovery = dataset.discover_network(target, allowed_feed_ids=['dimension'],
                    max_tier=1, unknown_tier_policy='include')
                self.assertEqual(discovery['variants'], [])
                self.assertEqual(discovery['exclusions']['counts'], {'unsupported_process': 1})
                self.assertIn('Eye of Harmony', discovery['exclusions']['examples'][0]['detail'])
                plan = dataset.plan_network(target, allowed_feed_ids=['dimension'], objective='recipe_runs',
                    start_stock={'dimension': 1}, max_tier=1, unknown_tier_policy='include')
                self.assertEqual(plan['solutions'], [])
                self.assertNotEqual(plan['status'], 'complete')
                inspection = dataset.get_process(p['id'])
                self.assertEqual(inspection['item'], p)
                self.assertTrue(inspection['projection_issue']['voltage_unresolved'])
                self.assertIn('Eye of Harmony', inspection['projection_issue']['reason'])
                self.assertEqual(dataset.find_processes(output_id=target)['items'], [p])
                for policy in ('shortest', 'diverse'):
                    self.assertEqual(dataset.trace_processes(start_id='dimension', target_id=target,
                        path_selection=policy)['paths'], [])


    def test_space_mining_is_inspectable_and_traversable_but_not_operation_accounting(self):
        mining = process('mining', [slot(choice('drill', amount=4)), slot(choice('rod', amount=4)),
            slot(choice('drone'), role='presence')], ['ore', 'other_ore'],
            family='gregtech:gt.recipe.spaceMining', conditions={'enabled': True, 'fake': False,
                'native_metadata': {'opaque native key': {'type': 'gtnhintergalactic.recipe.SpaceMiningData',
                    'status': 'uninterpreted', 'native_text': 'not parsed'}}})
        mining['provenance'].update(owner='GTRecipe', map='gt.recipe.spaceMining')
        mining['eu_per_tick'] = 480
        for output, numerator in zip(mining['outputs'], (3000, 7000)):
            output.update(amount=64, chance={'numerator': numerator, 'denominator': 10000})
        ordinary = process('ordinary', [slot(choice('drill'))], ['ordinary_ore'])
        dataset = self.dataset([mining, ordinary], ['drill', 'rod', 'drone', 'ore', 'other_ore', 'ordinary_ore'])
        inspected = dataset.get_process('mining')
        self.assertEqual(inspected['item'], mining)
        issue = inspected['projection_issue']
        self.assertEqual(issue, {'status': 'unsupported_accounting',
            'native_model': 'gtnhintergalactic.recipe.SpaceMiningData',
            'reason': 'Space Mining operation quantities are unmodeled. Captured output amounts and weights are not a supported per-operation yield model.',
            'voltage_unresolved': False})
        self.assertNotIn('projection_issue', dataset.get_process('ordinary'))
        self.assertEqual(dataset.find_processes(input_id='drill', output_id='ore')['items'], [mining])
        for policy in ('shortest', 'material'):
            with self.subTest(path_selection=policy):
                trace = dataset.trace_processes(start_id='drill', target_id='ore', path_selection=policy,
                                                 max_tier=3, unknown_tier_policy='exclude')
                self.assertEqual(trace['paths'][0]['process_ids'], ['mining'])
                self.assertEqual(trace['processes'], [mining])
                self.assertEqual(trace['recipe_tiers'][0]['status'], 'known')
                self.assertEqual(trace['recipe_tiers'][0]['tier'], 3)
        discovery = dataset.discover_network('ore', allowed_feed_ids=['drill', 'rod', 'drone'])
        self.assertEqual(discovery['variants'], [])
        self.assertEqual(discovery['exclusions']['counts'], {'unsupported_process': 1})
        self.assertEqual(discovery['exclusions']['examples'][0]['detail'], issue['reason'])
        plan = dataset.plan_network('ore', allowed_feed_ids=['drill', 'rod', 'drone'],
                                    yield_mode='expected', objective='recipe_runs')
        self.assertEqual(plan['solutions'], [])
        self.assertNotEqual(plan['status'], 'complete')
        self.assertEqual(plan['discovery']['exclusions']['examples'][0]['detail'], issue['reason'])
        with self.assertRaisesRegex(DatasetError, 'Space Mining operation quantities are unmodeled'):
            dataset.audit_energy('drill', 'ore', benchmark_process_id='mining',
                                 allowed_feed_ids=['drill', 'rod', 'drone'], yield_mode='expected')
        self.assertEqual(dataset.get_process('mining')['item'], mining)

    def test_candidate_discovery_keeps_all_and_inputs_presence_and_regeneration(self):
        main = process('main', [slot(choice('feed')), slot(choice('reagent')),
            slot(choice('tool'), role='presence')], ['target', 'spent'])
        regenerate = process('regenerate', [slot(choice('spent'))], ['reagent'])
        dataset = self.dataset([main, regenerate], ['feed', 'target', 'reagent', 'spent', 'tool'])
        result = dataset.discover_network('target', allowed_feed_ids=['feed', 'tool'])
        self.assertEqual({v['process_id'] for v in result['variants']}, {'main', 'regenerate'})
        variant = next(v for v in result['variants'] if v['process_id'] == 'main')
        self.assertEqual(set(variant['selections']), {'0', '1', '2'})
        self.assertEqual(result['processes']['main'], main)
        self.assertTrue(result['coverage_complete'])

    def test_profile_is_persistent_snapshot_bound_and_scope_is_explicit(self):
        dataset = self.dataset([], ['feed', 'target'])
        saved = dataset.save_boundary_profile('basic', name='Basic feeds', base_resource_ids=['feed'],
            scope={'excluded_resource_ids': ['target']})
        reopened = Dataset(dataset.path)
        self.assertEqual(reopened.get_boundary_profile('basic')['item'], saved['item'])
        self.assertEqual(reopened.find_resources(profile_id='basic')['total'], 1)
        self.assertEqual(reopened.find_resources(q='target', profile_id='basic')['total'], 0)
        self.assertEqual(reopened.get_resource('target')['item']['id'], 'target')
        with self.assertRaises(DatasetError):
            reopened.save_boundary_profile('basic', name='Stale', base_resource_ids=['feed'], expected_revision=0)

    def test_or_variants_are_concrete_and_scope_never_implies_unreachable(self):
        dataset = self.dataset([process('main', [slot(choice('a'), choice('b'))], ['target'])], ['a', 'b', 'target'])
        result = dataset.discover_network('target', allowed_feed_ids=['a', 'b'])
        self.assertEqual({v['selections']['0']['resource_id'] for v in result['variants']}, {'a', 'b'})
        filtered = dataset.discover_network('target', allowed_feed_ids=['a'], scope={'excluded_resource_ids': ['b']})
        self.assertEqual([v['selections']['0']['resource_id'] for v in filtered['variants']], ['a'])
        self.assertEqual(filtered['exclusions']['counts']['resource_scope'], 1)
        limited = dataset.discover_network('target', allowed_feed_ids=['a', 'b'], max_variants=1)
        self.assertFalse(limited['coverage_complete'])
        self.assertIn('candidate_variant_limit', limited['limit_reasons'])

    def test_plan_keeps_discovery_independent_from_scope_variants_and_solution(self):
        record = process('main', [slot(choice('a')), slot(choice('b'), choice('c'))], ['target'])
        dataset = self.dataset([record], ['a', 'b', 'c', 'target'])
        scope = {'excluded_namespaces': ['other']}
        result = dataset.plan_network('target', allowed_feed_ids=['a', 'b', 'c'], scope=scope,
                                      objective='recipe_runs', timeout_seconds=30)
        discovery = result['discovery']
        first, second = discovery['variants']
        first['selections']['0']['resource_id'] = 'edited'
        first['process']['inputs'].clear()
        discovery['allowed_feed_ids'].clear()
        scope['excluded_namespaces'].clear()
        self.assertEqual(discovery['scope'], {'excluded_namespaces': ['other']})
        self.assertEqual(result['allowed_feed_ids'], ['a', 'b', 'c'])
        self.assertEqual(discovery['processes']['main'], record)
        self.assertEqual(second['selections']['0']['resource_id'], 'a')
        self.assertEqual(len(result['solutions']), 2)
        for solution in result['solutions']:
            self.assertEqual(solution['executions'][0]['selections']['0']['resource_id'], 'a')

    def test_selected_group_variant_preserves_quantity_and_raw_declaration(self):
        records = [process('main', [slot(choice('anchor', 'unified', group='g', amount=3))], ['target'])]
        records[0]['inputs'][0]['consumption_chance'] = {'numerator': 1, 'denominator': 2}
        dataset = self.dataset(records, ['anchor', 'other', 'target'], groups=[
            {'id': 'g', 'kind': 'unified', 'name': 'g', 'members': ['anchor', 'other'], 'provenance': {}}])
        result = dataset.discover_network('target', allowed_feed_ids=['other'],
            selections={'main': {'0': {'choice_index': 0, 'resource_id': 'other'}}})
        variant = result['variants'][0]
        self.assertEqual(variant['process']['inputs'][0]['choices'][0]['resource_id'], 'other')
        self.assertEqual(variant['process']['inputs'][0]['choices'][0]['amount'], 3)
        self.assertEqual(variant['process']['inputs'][0]['consumption_chance'], {'numerator': 1, 'denominator': 2})
        self.assertEqual(result['processes']['main'], records[0])
        self.assertEqual(dataset.get_process('main')['item'], records[0])
        with self.assertRaises(DatasetError):
            dataset.discover_network('target', allowed_feed_ids=['other'],
                selections={'main': {'8': {'choice_index': 0, 'resource_id': 'other'}}})

    def test_scope_filters_groups_namespaces_and_families_without_mutating_records(self):
        records = [process('main', [slot(choice('a'))], ['target'], family='test:machine')]
        dataset = self.dataset(records, ['a', 'b', 'target'], groups=[
            {'id': 'g', 'kind': 'ore_dict', 'name': 'ingotTest', 'members': ['a', 'b'], 'provenance': {}}])
        self.assertEqual(dataset.find_resource_groups(q='ingot', limit=1)['items'][0]['member_count'], 2)
        self.assertEqual(dataset.find_resources(scope={'excluded_group_ids': ['g']})['total'], 1)
        self.assertEqual(dataset.find_resources(q='target', scope={'excluded_namespaces': ['test']})['total'], 0)
        result = dataset.discover_network('target', allowed_feed_ids=['a'], scope={'excluded_family_ids': ['test:machine']})
        self.assertEqual(result['variants'], [])
        self.assertEqual(result['exclusions']['counts']['family_scope'], 1)
        self.assertFalse(result['coverage_complete'])
        self.assertEqual(dataset.get_scope_catalog()['families'], [{'id': 'test:machine', 'processes': 1}])

    def test_excluded_coproduct_removes_the_whole_producer_without_hiding_output(self):
        main = process('main', [slot(choice('feed'))], ['iron', 'nickel'])
        dataset = self.dataset([main], ['feed', 'iron', 'nickel'])
        report = dataset.discover_network('iron', allowed_feed_ids=['feed'],
            scope={'excluded_resource_ids': ['nickel']})
        self.assertEqual(report['variants'], [])
        self.assertEqual(report['processes'], {})
        self.assertEqual(report['exclusions']['counts']['output_resource_scope'], 1)
        self.assertFalse(report['coverage_complete'])
        self.assertEqual(dataset.get_process('main')['item'], main)

    def test_energy_audit_preserves_benchmark_cofeeds_and_equal_target_quantity(self):
        direct = process('direct', [slot(choice('water')), slot(choice('cell'))], ['hydrogen', 'filled'])
        direct['outputs'][0]['amount'] = 2
        cheap = process('cheap', [slot(choice('water'))], ['hydrogen'])
        cheap['eu_per_tick'] = 1
        dataset = self.dataset([direct, cheap], ['water', 'cell', 'hydrogen', 'filled'])
        result = dataset.audit_energy('water', 'hydrogen', benchmark_process_id='direct', target_amount=4,
            max_solutions=1, timeout_seconds=30)
        self.assertEqual(result['status'], 'complete', result)
        self.assertEqual(result['benchmark']['runs'], {'numerator': 2, 'denominator': 1})
        self.assertEqual(result['benchmark']['cofeeds'], {'cell': {'numerator': 2, 'denominator': 1}})
        self.assertEqual(result['benchmark']['energy']['total_eu'], {'numerator': 320, 'denominator': 1})
        self.assertEqual(result['allowed_feed_ids'], ['water'])
        self.assertEqual(result['solutions'][0]['nominal_energy']['total_eu'], {'numerator': 80, 'denominator': 1})
        self.assertEqual(result['solutions'][0]['savings']['percent'], {'numerator': 75, 'denominator': 1})

    def test_unseeded_regeneration_is_not_a_fully_grounded_base_plan(self):
        first = process('first', [slot(choice('water')), slot(choice('seed'))], ['target', 'spent'])
        regenerate = process('regenerate', [slot(choice('spent'))], ['seed'])
        dataset = self.dataset([first, regenerate], ['water', 'seed', 'spent', 'target'])
        dataset.save_boundary_profile('base', name='Water', base_resource_ids=['water'])
        result = dataset.plan_to_bases('target', profile_id='base', max_solutions=1, timeout_seconds=30)
        self.assertEqual(result['status'], 'complete', result)
        solution = result['solutions'][0]
        self.assertEqual(solution['net_imports'], {'water': {'numerator': 1, 'denominator': 1}})
        self.assertEqual(solution['base_boundary']['status'], 'requires_startup')
        self.assertEqual(solution['base_boundary']['unresolved_startup'], {'seed': {'numerator': 1, 'denominator': 1}})

    def test_native_canonical_ranking_precedes_pagination_without_merging_aliases(self):
        alias = resource('a_alias', registry_name='IC2:iron')
        canonical = resource('z_canonical', registry_name='gregtech:iron')
        for item in (alias, canonical):
            item['display_name'] = 'Iron Dust'
        dataset = Dataset.import_snapshot(snapshot(self.root / 'snapshot', resources=[alias, canonical], groups=[
            {'id': 'unified:z_canonical', 'kind': 'unified', 'name': 'z_canonical',
             'members': ['a_alias', 'z_canonical'],
             'provenance': {'owner': 'GTOreDictUnificator.getNonUnifiedStacks'}}]), self.root / 'index.sqlite')
        first = dataset.find_resources(q='iron dust', limit=1)
        second = dataset.find_resources(q='dust iron', limit=1, offset=1)
        self.assertEqual(first['items'][0]['id'], 'z_canonical')
        self.assertEqual(second['items'][0]['id'], 'a_alias')
        self.assertEqual(first['total'], 2)
        self.assertEqual(second['items'][0]['acquisition_analysis']['unification']['status'], 'noncanonical_unification_variant')
        self.assertEqual(dataset.get_resource('a_alias')['item'], alias)

    def test_acquisition_grounding_does_not_seed_generated_blocks(self):
        p = process('smelt', [slot(choice('ore'))], ['target'])
        generation = {'id': 'generation', 'kind': 'ore_generation', 'display_name': 'Ore block',
            'outputs': [{'resource_id': 'ore', 'amount': 1, 'chance': {'numerator': 1, 'denominator': 1},
                         'resource_semantics': 'generated_ore_block_not_mining_drop'}],
            'environment_ids': [], 'status': 'conditional', 'conditions': {'worldgen': True},
            'parameters': {}, 'provenance': {}}
        dataset = self.dataset([p], ['ore', 'target'], sources=[generation])
        result = dataset.inspect_acquisition('target')
        self.assertNotIn('target', result['grounding']['reachable_resource_ids'])
        mined = dict(generation, id='mined', kind='ore_mining', outputs=[
            {'resource_id': 'ore', 'amount': 1, 'chance': {'numerator': 1, 'denominator': 1},
             'resource_semantics': 'mined_item_baseline'}])
        dataset = Dataset.import_snapshot(snapshot(self.root / 'with-drop', resources=[resource('ore'), resource('target')],
            processes=[p], sources=[generation, mined]), self.root / 'with-drop.sqlite')
        result = dataset.inspect_acquisition('target')
        self.assertIn('target', result['grounding']['reachable_resource_ids'])
        self.assertEqual(len(dataset.find_sources(resource_id='ore')['items']), 2)

    def test_target_tagged_as_base_stops_without_an_invented_process(self):
        dataset = self.dataset([process('make', [slot(choice('feed'))], ['target'])], ['feed', 'target'])
        dataset.save_boundary_profile('base', name='Ready casings', base_resource_ids=['target'])
        result = dataset.plan_to_bases('target', profile_id='base', target_amount=3)
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['solutions'], [])
        self.assertEqual(result['base_requirements'], {'target': {'numerator': 3, 'denominator': 1}})
        self.assertEqual(result['execution_scope'], 'assumed_external_feed_boundary')

    def test_statistics_share_scope_and_attach_only_reported_original_processes(self):
        low = process('low', [slot(choice('a'))], ['target'], family='test:machine')
        high = process('high', [slot(choice('a'))], ['target'], family='test:machine')
        high['duration_ticks'] = 40
        noise = process('noise', [slot(choice('a'))], ['excluded'], family='test:machine')
        other = process('other', [slot(choice('a'))], ['target'], family='other:machine')
        dataset = self.dataset([low, high, noise, other], ['a', 'target', 'excluded'])
        report = dataset.analyze_statistics(scope={'excluded_resource_ids': ['excluded'],
            'excluded_family_ids': ['other:machine']})
        self.assertEqual(report['overview']['resources']['count'], 2)
        self.assertEqual(report['overview']['processes']['count'], 2)
        self.assertEqual(set(report['processes']), {'low', 'high'})
        self.assertEqual(report['processes']['high'], high)
        self.assertIn('Raw input predicates remain unchanged', report['search']['scope_semantics'])
