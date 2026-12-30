import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import closing

from gtnh_data import Dataset, DatasetError, flow_index
from gtnh_data.material_scoring import MaterialScoring, Predecessors
from .artifacts import choice, process, resource, slot, snapshot


def material(id, name, components=()):
    row = resource(id)
    row['material_facts'] = {'association': {'primary': {'material': {
        'name': name, 'components': [{'material': {'name': component, 'components': []}}
                                   for component in components]}}}}
    return row


def associated_material(id, name, prefix, components=(), *, explicit=False):
    row = material(id, name, components)
    row['material_facts'].update(status='associated', source_api='GTOreDictUnificator.getItemData')
    row['material_facts']['association'].update(prefix=prefix, has_explicit_composition=explicit)
    return row


def recovery_fixture(root, *, explicit=True):
    rows = [associated_material('start', 'Iron', 'dust'),
            associated_material('anvil', 'Iron', None),
            associated_material('machine', 'Alloy', None, ['Iron'], explicit=explicit),
            associated_material('steel-ingot', 'Steel', 'ingot', ['Iron']),
            associated_material('steel-dust', 'Steel', 'dust', ['Iron']),
            associated_material('alloy-dust', 'Alloy', 'dust', ['Iron']),
            associated_material('alloy-ingot', 'Alloy', 'ingot', ['Iron']),
            associated_material('target', 'Alloy', None, ['Iron']),
            *[resource(id) for id in ('alloy-feed', 'alternate-feed', 'carbon', 'tungsten', 'tool')]]
    recipes = [process('anvil-maker', [slot(choice('start'))], ['anvil']),
               process('machine-maker', [slot(choice('anvil')),
                   slot(choice('alloy-feed', amount=8), choice('alternate-feed', amount=8)),
                   slot(choice('tool'), role='presence')], ['machine'], family='gregtech:gt.recipe.assembler'),
               process('machine-recovery', [slot(choice('machine'))], ['alloy-ingot'], family='gregtech:gt.recipe.arcfurnace'),
               process('steel-maker', [slot(choice('start')), slot(choice('carbon'))], ['steel-ingot']),
               process('steel-grinding', [slot(choice('steel-ingot'))], ['steel-dust'], family='gregtech:gt.recipe.macerator'),
               process('alloy-mixing', [slot(choice('steel-dust')), slot(choice('tungsten'))], ['alloy-dust']),
               process('alloy-forming', [slot(choice('alloy-dust'))], ['alloy-ingot']),
               process('finish', [slot(choice('alloy-ingot'))], ['target'])]
    dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, processes=recipes), root / 'index.sqlite')
    return dataset, {row['id']: row for row in recipes}


class PredecessorTests(unittest.TestCase):
    def test_scoring_reads_each_kind_of_evidence_once_per_batch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            inputs = [f'feed{i}' for i in range(120)]
            rows = [resource(rid) for rid in [*inputs, 'target']]
            recipes = [process('make-' + rid, [slot(choice(rid))], ['target'],
                               family='gregtech:gt.recipe.macerator') for rid in inputs]
            data = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, processes=recipes),
                                           root / 'index.sqlite')
            with data._connect() as canonical, closing(sqlite3.connect(flow_index.index_path(data))) as prepared:
                search = {}
                MaterialScoring.initialize_metrics(search)
                scoring = MaterialScoring(canonical, prepared, search, inputs[0], 0)
                queries = []
                canonical.set_trace_callback(queries.append)
                prepared.set_trace_callback(queries.append)
                entries = [('make-' + rid, 0, rid, 0, 0) for rid in inputs]
                for _ in range(2):
                    scoring.prepare(entries, 'target')
                    for pid, _, rid, position, _ in entries:
                        scoring.penalty(rid, 'target', position, pid)
                self.assertEqual(len(queries), 3)
                self.assertEqual(search['recovery_preference']['recipe_family_lookups'], len(inputs))
                self.assertEqual(search['recovery_preference']['resource_fact_lookups'], len(rows))
                self.assertEqual(search['material_evidence']['prepared_resource_lookups'], len(rows))

    def test_orders_share_only_eligible_continuations(self):
        rows = [(f'p{i}', 0, f'r{i}', 0, i % 3) for i in range(60)]
        # Repeated input slots should still produce one concrete continuation
        lookup = Predecessors(5, rows + [('p0', 1, 'r0', 0, 0)])
        partial = {'candidate_validations': 0, 'sorted_candidates': 0}
        search = {'distance_pruned_states': 0, 'partial_expansion': partial}

        class Scores:
            ordered_candidates = MaterialScoring.ordered_candidates

            def prepare(self, entries, dest):
                pass

            def machine_order(self, pid):
                return 1

            def candidate(self, source, dest, position, pid, distance, reference):
                return 3 - distance, distance, pid, source

        scoring = Scores()

        def choices(resource='a', process='b', remaining=5, reference=False):
            return lookup.choices(scoring, (resource, 'target'), (process,), remaining, reference, search)

        initial = choices()
        self.assertEqual(len(initial), 60)
        self.assertIs(choices('other', 'unused'), initial)
        self.assertEqual(partial, {'candidate_validations': 61, 'sorted_candidates': 60})
        self.assertEqual(initial[0][1], 2)
        self.assertEqual(choices(reference=True)[0][1], 0)
        self.assertEqual(len(choices('r0')), 59)
        self.assertNotIn('r0', [row[3] for row in choices('r0')])
        self.assertEqual(len(choices(process='p1')), 59)
        self.assertEqual(len(choices('r0', 'p1')), 58)
        shallow = choices(remaining=2)
        self.assertEqual(len(shallow), 40)
        self.assertIs(choices(remaining=2), shallow)
        self.assertEqual(search['distance_pruned_states'], 40)
        for i in range(60):
            self.assertEqual(len(choices(f'r{i}')), 59)
        self.assertLessEqual(len(lookup._orders), lookup._MAX_ORDERS)
        self.assertEqual(choices(), initial)


class FlowIndexTests(unittest.TestCase):
    def trace_fixture(self, resources, recipes, selection='material', **options):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dataset = Dataset.import_snapshot(snapshot(root / 'snapshot', resources=resources,
                processes=recipes), root / 'index.sqlite')
            try:
                return dataset.trace_processes(start_id='start', target_id='target',
                    path_selection=selection, **options)
            finally:
                dataset.shutdown_trace_searches()

    def test_slow_target_requirement_keeps_a_result_slot_across_rounds(self):
        rows = [material('start', 'Iron', ['Fe'])] + [
            material(i, 'Copper', ['Cu']) for i in ('mid', 'feed', 'target')]
        recipes = [process(f'direct{i}', [slot(choice('start'))], ['target']) for i in range(3)]
        recipes += [process('begin', [slot(choice('start'))], ['mid']),
                    process('finish', [slot(choice('feed'))], ['target'])]
        recipes += [process(f'make{i}', [slot(choice('mid'))], ['feed']) for i in range(128)]
        result = self.trace_fixture(rows, recipes, max_paths=3)
        self.assertEqual(len(result['paths']), 3)
        self.assertEqual(result['search']['requirement_classes']['represented_classes'], 2)
        self.assertIn('finish', {p['process_ids'][-1] for p in result['paths']})

    def test_returning_an_intermediate_cannot_hide_a_consuming_path(self):
        ids = ['start', 'a', 'b', 'c', 'd']
        rows = [resource(i) for i in ids + ['target']]
        prefix = [process(a + b, [slot(choice(a))], [b]) for a, b in zip(ids, ids[1:])]
        for name in ('a-split', 'z-split'):
            with self.subTest(splitter=name):
                result = self.trace_fixture(rows, prefix + [
                    process(name, [slot(choice('d'))], ['target', 'a']),
                    process('finish', [slot(choice('d'))], ['target'])])
                self.assertEqual(result['route']['status'], 'found')
                self.assertEqual(result['route']['process_ids'][-1], 'finish')

    def test_repeated_resource_cannot_hide_a_distinct_consuming_history(self):
        chain = ['start', 'x', 'a', 'b', 'c', 'd', 'target']
        direct = [process(a + b, [slot(choice(a))], [b]) for a, b in zip(chain, chain[1:])]
        result = self.trace_fixture([resource(r) for r in chain + ['y']], direct + [
            process('split', [slot(choice('a'))], ['target', 'x']),
            process('by', [slot(choice('b'))], ['y']),
            process('ya', [slot(choice('y'))], ['a'])])
        self.assertEqual(result['route']['resource_ids'], chain)

    def test_zero_consumption_cannot_supply_a_spine(self):
        rows = [resource('start'), resource('target')]
        for selection in ('material', 'shortest', 'diverse'):
            for where in ('slot', 'choice', 'override'):
                with self.subTest(selection=selection, where=where):
                    ingredient = slot(choice('start'))
                    owner = ingredient['choices'][0] if where == 'choice' else ingredient
                    owner['consumption_chance'] = {'numerator': 0, 'denominator': 1}
                    if where == 'override':
                        ingredient['choices'][0]['consumption_chance'] = {'numerator': 1, 'denominator': 2}
                    result = self.trace_fixture(rows, [process('make', [ingredient], ['target'])], selection)
                    self.assertEqual(bool(result['paths']), where == 'override')

    def test_equal_hop_reference_prefers_material_continuity_before_resource_id(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [material(rid, 'Carbon') for rid in ('start', 'z-feed', 'target')]
            rows.append(material('a-container', 'Empty'))
            recipes = [process('make-' + mid, [slot(choice('start'))], [mid]) for mid in ('a-container', 'z-feed')]
            recipes += [process('use-' + mid, [slot(choice(mid))], ['target']) for mid in ('a-container', 'z-feed')]
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, processes=recipes),
                                              root / 'index.sqlite')
            result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', max_paths=1)
            self.assertEqual(result['search']['hop_reference']['hops'], 2)
            self.assertEqual(result['search']['reference_candidate']['resource_ids'], ['start', 'z-feed', 'target'])

    def test_material_paths_prefer_electric_blast_furnace_without_bypassing_tiers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [material(id, 'Iron') for id in ('iron', 'steel', 'target')]
            rows.extend(resource(id) for id in ('coal', 'carbon', 'oxygen'))
            brick = process('a-brick', [slot(choice('iron')), slot(choice('coal', amount=4))],
                            ['steel'], family='gregtech:gt.recipe.primitiveblastfurnace')
            electric = process('z-electric', [slot(choice('iron')), slot(choice('carbon')),
                                slot(choice('oxygen', amount=1000))], ['steel'],
                               family='gregtech:gt.recipe.blastfurnace', conditions={'coil_heat': 1000})
            electric['eu_per_tick'] = 120
            alloy = process('b-alloy', [slot(choice('iron')), slot(choice('carbon', amount=3))],
                            ['steel'], family='gregtech:gt.recipe.alloyblastsmelter')
            alloy['eu_per_tick'] = 512
            finish = process('finish', [slot(choice('steel'))], ['target'], family='gregtech:gt.recipe.assembler')
            for record in (brick, electric, alloy, finish):
                record['provenance']['owner'] = 'GTRecipe'
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows,
                processes=[brick, electric, alloy, finish]), root / 'index.sqlite')
            self.addCleanup(dataset.shutdown_trace_searches)
            for target in ('steel', 'target'):
                with self.subTest(target=target):
                    result = dataset.trace_processes(start_id='iron', target_id=target,
                        path_selection='material', max_paths=1, max_depth=8, max_extra_steps=6)
                    self.assertEqual(result['paths'][0]['process_ids'][0], 'z-electric')
                    self.assertEqual(dataset.get_process('z-electric')['item'], electric)
                    low_tier = dataset.trace_processes(start_id='iron', target_id=target,
                        path_selection='material', max_paths=1, max_depth=8, max_extra_steps=6, max_tier=1)
                    self.assertEqual(low_tier['paths'][0]['process_ids'][0], 'a-brick')

    def test_material_continues_known_routes_after_distinct_process_limit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [material(id, 'Base') for id in
                    ('start', 'bait', 'poison', 'middle', 'feed', 'target')]
            rows.append(material('short', 'Other'))
            recipes = [process('a-poison', [slot(choice('poison'))], ['target']),
                       process('poison-maker', [slot(choice('bait'))], ['poison']),
                       process('middle-maker', [slot(choice('start'))], ['middle']),
                       process('feed-maker', [slot(choice('middle'))], ['feed']),
                       process('short-maker', [slot(choice('start'))], ['short']),
                       process('z-finish', [slot(choice('short'), choice('feed'))], ['target'])]
            recipes += [process(f'bait-{i:05}', [slot(choice('start'))], ['bait'],
                                conditions={'native_variant': i}) for i in range(10001)]
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, processes=recipes),
                                              root / 'index.sqlite')
            result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material',
                                             max_paths=3, max_depth=8)
            self.assertIn('search_process_limit', result['limit_reasons'])
            self.assertLessEqual(result['search']['examined_processes'], 10000)
            self.assertIn(['start', 'bait', 'poison', 'target'],
                          [path['resource_ids'] for path in result['paths']])
            self.assertIn(['start', 'short', 'target'],
                          [path['resource_ids'] for path in result['paths']])
            self.assertNotIn('feed-maker', {pid for path in result['paths'] for pid in path['process_ids']})
            resumed = Dataset(dataset.path)
            with resumed._connect() as canonical:
                handle = flow_index.begin_search(resumed, canonical, 'start', 'target', 8, 300, 3,
                    set(), set(), 6, resumed._tier_filter(None, None, 'exclude'))
                try:
                    previous_work, paused_after_limit = 0, False
                    for _ in range(1000):
                        progress = handle.advance(1e-12)
                        raw = handle.snapshot()
                        self.assertGreaterEqual(raw[2]['expansion_work'], previous_work)
                        self.assertLessEqual(raw[2]['examined_processes'], 10000)
                        self.assertLessEqual(raw[2]['queued_states'], 20000)
                        previous_work = raw[2]['expansion_work']
                        paused_after_limit |= (progress['status'] == 'paused'
                                               and 'search_process_limit' in raw[3])
                        if progress['status'] == 'finished':
                            break
                    else:
                        self.fail('known-route continuation did not finish')
                    self.assertTrue(paused_after_limit)
                    self.assertEqual(raw[1], result['paths'])
                finally:
                    handle.close()

    def test_material_improves_reference_using_known_recipes_after_process_limit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [material(id, 'Base') for id in ('start', 'bait', 'feed', 'target')]
            rows += [material('short', 'Other'), resource('external'), resource('circuit')]
            rows[0]['nbt'] = {'type': 'compound', 'value': {'grade': {'type': 'byte', 'value': 1}}}
            recipes = [process('short-maker', [slot(choice('start')), slot(choice('external', amount=7)),
                        slot(choice('circuit'), role='presence')], ['short']),
                process('feed-maker', [slot(choice('bait'))], ['feed']),
                process('finish', [slot(choice('short'), choice('feed'))], ['target'])]
            recipes += [process(f'bait-{i:05}', [slot(choice('start'))], ['bait'],
                                conditions={'native_variant': i}) for i in range(10001)]
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, processes=recipes), root / 'index.sqlite')
            result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material',
                                             max_paths=1, view='compact')
            self.assertEqual(result['search']['hop_reference']['hops'], 2)
            self.assertIn('search_process_limit', result['limit_reasons'])
            self.assertEqual(result['paths'], [{'resource_ids': ['start', 'bait', 'feed', 'target'],
                                                'process_ids': ['bait-00000', 'feed-maker', 'finish']}])
            self.assertEqual(result['route']['status'], 'found')
            self.assertEqual({p['id']: p for p in result['processes']},
                             {p['id']: p for p in (recipes[1], recipes[2], recipes[3])})
            self.assertEqual(next(r for r in result['resources'] if r['id'] == 'start'), rows[0])
            self.assertEqual(result['search']['requirement_classes']['represented_classes'], 1)

    def test_material_endpoints_do_not_revisit_the_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            rows = [material(rid, 'Metal') for rid in ('start', 'target')]
            recipes = [process('make', [slot(choice('start'))], ['target']),
                       process('recycle', [slot(choice('target'))], ['target'])]
            root = Path(temporary)
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, processes=recipes),
                                              root / 'index.sqlite')
            result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material')
            self.assertEqual(result['paths'], [{'process_ids': ['make'], 'resource_ids': ['start', 'target']}])

    def test_material_improves_short_reference_in_same_class_with_one_result_slot(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [material(id, 'Base') for id in ('start', 'middle', 'feed', 'target')]
            rows += [material('short', 'Other'), resource('external'), resource('circuit')]
            recipes = [process('short-maker', [slot(choice('start'))], ['short']),
                process('middle-maker', [slot(choice('start'))], ['middle']),
                process('feed-maker', [slot(choice('middle')), slot(choice('external', amount=3)),
                        slot(choice('circuit'), role='presence')], ['feed']),
                process('finish', [slot(choice('short'), choice('feed'))], ['target'])]
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, processes=recipes), root / 'index.sqlite')
            result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material',
                                             max_paths=1, max_processes=3)
            self.assertEqual(result['search']['hop_reference']['hops'], 2)
            self.assertEqual(result['paths'], [{'resource_ids': ['start', 'middle', 'feed', 'target'],
                'process_ids': ['middle-maker', 'feed-maker', 'finish']}])
            with_cycle = self.trace_fixture(rows, recipes + [process('recycle', [slot(choice('target'))],
                ['target'])], max_paths=1, max_processes=3)
            self.assertEqual(with_cycle['paths'], result['paths'])
            self.assertEqual(with_cycle['search']['requirement_classes']['target_jobs'], 1)
            self.assertEqual({p['id']: p for p in result['processes']}, {p['id']: p for p in recipes[1:]})
            self.assertEqual(result['search']['requirement_classes']['represented_classes'], 1)
            self.assertEqual(result['branch_coverage'][0]['path_indices'], [0])

    def test_material_requirement_effects_keep_amount_chance_nbt_and_unknown_slots_distinct(self):
        cases = ('amount', 'chance', 'nbt', 'or_effect', 'unknown', 'empty_group', 'unknown_chance', 'normalized', 'duplicate_or')
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                rows = [material(id, 'Metal') for id in ('start', 'feed', 'other', 'target')]
                rows[1].update(registry_name='test:shared', nbt={'type': 'int', 'value': 1})
                rows.append(resource('variant', registry_name='test:shared', nbt={'type': 'int', 'value': 2}))
                exact, alternate = choice('feed'), choice('feed')
                exact['match']['nbt_sensitive'] = False
                alternate['match']['nbt_sensitive'] = False
                alternate_slot = slot(alternate)
                if case == 'amount':
                    alternate['amount'] = 2
                elif case == 'chance':
                    alternate_slot['consumption_chance'] = {'numerator': 1, 'denominator': 2}
                elif case == 'nbt':
                    alternate['match']['nbt_sensitive'] = True
                elif case == 'or_effect':
                    extra = choice('feed', amount=2)
                    extra['match']['nbt_sensitive'] = False
                    alternate_slot['choices'].append(extra)
                elif case == 'unknown':
                    alternate_slot['choices'].append(choice(None, 'native_unknown'))
                elif case == 'empty_group':
                    alternate_slot['choices'].append(choice(None, 'ore_dict', group='ore:empty'))
                elif case == 'unknown_chance':
                    alternate['consumption_chance'] = None
                elif case == 'normalized':
                    alternate_slot['consumption_chance'] = {'numerator': 1, 'denominator': 2}
                    alternate['consumption_chance'] = {'numerator': 2, 'denominator': 2}
                elif case == 'duplicate_or':
                    alternate_slot['choices'].append(dict(alternate))
                recipes = [process('feed-maker', [slot(choice('start'))], ['feed']),
                    process('other-maker', [slot(choice('start'))], ['other']),
                    process('a', [slot(exact)], ['target'], conditions={'variant': 'a'}),
                    process('b', [alternate_slot], ['target'], conditions={'variant': 'b'}),
                    process('c', [slot(choice('other'))], ['target'])]
                group = {'id': 'ore:empty', 'kind': 'ore_dict', 'name': 'empty', 'members': [],
                    'provenance': {'owner': 'fixture'}}
                dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, processes=recipes,
                    groups=[group]), root / 'index.sqlite')
                result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', max_paths=2)
                equal = case in ('normalized', 'duplicate_or')
                self.assertEqual({path['process_ids'][-1] for path in result['paths']}, {'a', 'c' if equal else 'b'})
                metric = result['search']['requirement_classes']
                unresolved = case in ('unknown', 'empty_group', 'unknown_chance')
                self.assertEqual(metric['unresolved_jobs'], int(unresolved))
                self.assertEqual(metric['known_classes'], 2 if equal or unresolved else 3)
                self.assertEqual(metric['represented_classes'], 1 if unresolved else 2)
                self.assertEqual(metric['represented_unresolved_jobs'], int(unresolved))
                if not equal:
                    self.assertEqual(next(row for row in result['processes'] if row['id'] == 'b'), recipes[3])

    def test_material_classes_prioritize_distinct_requirements_without_merging_endpoint_contexts(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [material(id, 'Metal') for id in ('start', 'feed', 'other', 'target')]
            rows += [resource('external'), resource('presence')]
            exact = choice('feed')
            exact['match']['nbt_sensitive'] = False
            grouped = choice('feed', 'unified', group='unified:feed')
            recipes = [process('feed-maker', [slot(choice('start'))], ['feed']),
                process('other-maker', [slot(choice('start'))], ['other']),
                process('a', [slot(exact), slot(choice('external', amount=4)),
                    slot(choice('presence'), role='presence')], ['target'], conditions={'variant': 'a'}),
                process('b', [slot(grouped), slot(choice('external', amount=4)),
                    slot(choice('presence'), role='presence')], ['target'], conditions={'variant': 'b'}),
                process('c', [slot(choice('other'))], ['target'])]
            group = {'id': 'unified:feed', 'kind': 'unified', 'name': 'feed', 'members': ['feed'],
                'provenance': {'owner': 'fixture'}}
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, processes=recipes,
                groups=[group]), root / 'index.sqlite')
            result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', max_paths=2)
            self.assertEqual([path['process_ids'] for path in result['paths']], [['feed-maker', 'a'], ['other-maker', 'c']])
            branches = {(row['target_process_id'], row['slot_index']): row for row in result['branch_coverage']}
            self.assertEqual(branches['b', 0]['status'], 'not_discovered')
            all_contexts = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', max_paths=3)
            self.assertEqual({path['process_ids'][-1] for path in all_contexts['paths']}, {'a', 'b', 'c'})
            returned = {row['id']: row for row in all_contexts['processes']}
            for recipe in recipes:
                self.assertEqual(returned[recipe['id']], recipe)
            self.assertEqual(result['search']['requirement_classes']['known_classes'], 2)

    def test_cached_classes_share_identical_slots_but_preserve_unknown_alternatives(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [material(id, 'Metal') for id in ('feed', 'target')]
            unknown = choice(None, 'native_unknown')
            slots = [slot(choice('feed')), slot(choice('feed')), slot(choice('feed', amount=2)),
                     slot(unknown, choice('feed')), slot(choice('feed'), unknown)]
            recipe = process('p', slots, ['target'])
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, processes=[recipe]), root / 'index.sqlite')
            counts = dataset.flow_index_status()['counts']
            self.assertEqual(counts['requirement_membership_visits'], 2)
            self.assertEqual(counts['requirement_classes'], 2)
            self.assertEqual(counts['unresolved_requirement_slots'], 2)
            self.assertEqual(counts['inputs'], 5)
            with closing(sqlite3.connect(flow_index.index_path(dataset))) as conn:
                graph = dict(conn.execute('SELECT name,payload FROM graph'))
            self.assertEqual(sorted(graph['costs']), [0, 0, 1])

    def test_requirement_classes_reuse_matcher_memberships_across_preparation_batches(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [material(id, 'Metal') for id in ('start', 'feed', 'other', 'target')]
            recipes = [process('a-endpoint', [slot(choice('feed'))], ['target']),
                process('z-equivalent', [slot(choice('feed'))], ['target'], conditions={'variant': 'z'}),
                process('zz-distinct', [slot(choice('other'))], ['target']),
                process('make-feed', [slot(choice('start'))], ['feed']),
                process('make-other', [slot(choice('start'))], ['other'])]
            recipes += [process(f'batch-{i:04}', [slot(choice('start'))], ['feed'], executable=False,
                conditions={'variant': i}) for i in range(2000)]
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, processes=recipes), root / 'index.sqlite')
            result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', max_paths=2)
            self.assertEqual({path['process_ids'][-1] for path in result['paths']}, {'a-endpoint', 'zz-distinct'})
            self.assertEqual(result['search']['requirement_classes']['known_classes'], 2)

    def test_material_uncertainty_prefers_direct_processing_and_explains_partial_evidence(self):
        declarations = [
            {'name': 'Grade', 'status': 'unresolved', 'element': None, 'components': []},
            {'name': 'Grade', 'status': 'complete', 'components': [
                {'coefficient': 'unknown', 'material': {'name': 'Other', 'status': 'complete', 'element': {'id': 'O'}}}]},
            {'name': 'Grade', 'status': 'complete', 'components': [
                {'coefficient': '1', 'material': {'name': 'Other', 'status': 'unresolved', 'components': []}}]},
        ]
        for declaration in declarations:
            with self.subTest(declaration=declaration), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                start = material('start', 'Silicon')
                start['material_facts']['association']['primary']['material'].update(
                    status='complete', element={'id': 'Si'})
                grade = material('grade', 'Grade')
                grade['material_facts']['association']['primary']['material'] = declaration
                rows = [start, grade, material('target', 'Grade'), resource('unknown'), resource('feed'), resource('circuit')]
                recipes = [process('direct', [slot(choice('start')), slot(choice('feed', amount=3)),
                    slot(choice('circuit'), role='presence')], ['grade']),
                    process('detour-one', [slot(choice('start'))], ['unknown']),
                    process('detour-two', [slot(choice('unknown'))], ['grade']),
                    process('finish', [slot(choice('grade'))], ['target'])]
                dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, processes=recipes), root / 'index.sqlite')
                result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material',
                    max_paths=1, view='compact')
                self.assertEqual(result['paths'][0]['process_ids'], ['direct', 'finish'])
                self.assertEqual(result['path_details'][0]['material_continuity'], 'partial')
                returned = {row['id']: row for row in result['processes']}
                self.assertEqual(returned['direct'], recipes[0])
                self.assertEqual(returned['finish'], recipes[-1])

    def test_native_tool_matching_hint_covers_nbt_variant_without_literal_group_membership(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            member = resource('member', registry_name='test:hammer', metadata=12,
                              nbt={'type': 'compound', 'value': {'material': {'type': 'string', 'value': 'Steel'}}})
            variant = resource('variant', registry_name='test:hammer', metadata=12,
                               nbt={'type': 'compound', 'value': {'material': {'type': 'string', 'value': 'Iron'}}})
            variant['ore_dictionary_membership'] = {
                'status': 'captured', 'source_api': 'OreDictionary.getOreIDs',
                'matching_semantics': 'item_and_metadata_with_wildcard_nbt_ignored',
                'group_ids': ['ore:craftingToolHardHammer']}
            group = {'id': 'ore:craftingToolHardHammer', 'kind': 'ore_dict', 'name': 'craftingToolHardHammer',
                     'members': ['member'], 'provenance': {'owner': 'Forge OreDictionary'}}
            matching = choice('member')
            matching['match']['nbt_sensitive'] = False
            recipe = process('craft', [slot(matching), slot(choice('feed')),
                                      slot(choice('member'), role='presence')], ['target'], family='minecraft:crafting')
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=[member, variant, resource('feed'), resource('target')],
                groups=[group], processes=[recipe]), root / 'index.sqlite')
            trace = dataset.trace_processes(start_id='variant', target_id='target', path_selection='material',
                                             excluded_group_ids=['ore:craftingToolHardHammer'])
            self.assertEqual(trace['paths'][0]['resource_ids'], ['variant', 'target'])
            self.assertEqual(trace['group_exclusions'][0]['member_count'], 1)
            hints = trace['path_details'][0]['input_category_hints']
            self.assertEqual(len(hints), 1)
            self.assertEqual(hints[0]['resource_id'], 'variant')
            self.assertEqual(hints[0]['basis'], 'native_ore_dictionary_matching_membership')
            self.assertEqual(hints[0]['group_ids'], ['ore:craftingToolHardHammer'])
            self.assertEqual(hints[0]['input_role'], 'consume')
            self.assertEqual(hints[0]['scope'], 'selected_resource_category_only')
            self.assertEqual(trace['processes'], [recipe])
            self.assertEqual(next(r for r in trace['resources'] if r['id'] == 'variant'), variant)
            compact = dataset.trace_processes(start_id='variant', target_id='target', path_selection='material', view='compact',
                                               excluded_group_ids=['ore:craftingToolHardHammer'])
            self.assertEqual(compact['path_details'], trace['path_details'])
            self.assertEqual(compact['processes'], [recipe])

    def test_selected_tool_category_hint_preserves_mixed_unknown_and_presence_inputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            groups = [{'id': 'ore:' + name, 'kind': 'ore_dict', 'name': name, 'members': ['tool'],
                       'provenance': {'owner': 'Forge OreDictionary'}}
                      for name in ('craftingToolHardHammer', 'craftingToolFile')]
            accounting = {'tool_accounting': 'container_damage_and_breakage_unresolved',
                          'container_returns': 'native_unknown',
                          'input_accounting': 'declared_consumption_without_container_return_credit'}
            maker = process('craft', [slot(choice('tool'), choice('feed'), choice('unknown', mode='native_unknown')),
                            slot(choice('tool'), role='presence')], ['target'],
                            family='minecraft:crafting', conditions=accounting)
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=[
                resource(id) for id in ('tool', 'feed', 'unknown', 'target')], groups=groups, processes=[maker]), root / 'index.sqlite')
            full = dataset.trace_processes(start_id='tool', target_id='target', path_selection='material', max_paths=1)
            compact = dataset.trace_processes(start_id='tool', target_id='target', path_selection='material', max_paths=1, view='compact')
            expected = [{'step_index': 0, 'process_id': 'craft', 'resource_id': 'tool',
                         'category': 'crafting_tool', 'basis': 'exact_captured_ore_dictionary_membership',
                         'group_ids': ['ore:craftingToolFile', 'ore:craftingToolHardHammer'],
                         'input_role': 'consume', 'native_accounting': accounting,
                         'scope': 'selected_resource_category_only'}]
            self.assertEqual(full['paths'][0]['resource_ids'], ['tool', 'target'])
            self.assertEqual(full['path_details'][0].get('input_category_hints'), expected)
            self.assertEqual(compact['path_details'], full['path_details'])
            self.assertEqual(full['processes'], [maker])
            self.assertEqual(compact['processes'], [maker])

    def test_native_empty_failed_and_malformed_membership_never_substitute_literal_tool_hints(self):
        native = {'status': 'captured', 'source_api': 'OreDictionary.getOreIDs',
                  'matching_semantics': 'item_and_metadata_with_wildcard_nbt_ignored', 'group_ids': []}
        evidence = [native,
                    {'status': 'failed', 'source_api': 'OreDictionary.getOreIDs',
                     'diagnostic': 'native lookup failed'},
                    None,
                    dict(native, group_ids='ore:craftingToolHardHammer'),
                    dict(native, group_ids=['ore:craftingToolHardHammer', 'missing']),
                    dict(native, source_api='guessed', group_ids=['ore:craftingToolHardHammer']),
                    dict(native, group_ids=['ore:craftingToolAlias'])]
        for membership in evidence:
            with self.subTest(membership=membership), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                tool = resource('tool')
                tool['ore_dictionary_membership'] = membership
                groups = [{'id': 'ore:craftingToolHardHammer', 'kind': 'ore_dict', 'name': 'craftingToolHardHammer',
                           'members': ['tool'], 'provenance': {}},
                          {'id': 'ore:craftingToolAlias', 'kind': 'unified', 'name': 'craftingToolAlias',
                           'members': ['tool'], 'provenance': {}}]
                recipe = process('craft', [slot(choice('tool'))], ['target'], family='minecraft:crafting')
                dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=[tool, resource('target')],
                    groups=groups, processes=[recipe]), root / 'index.sqlite')
                result = dataset.trace_processes(start_id='tool', target_id='target', path_selection='material')
                self.assertEqual(result['paths'][0]['resource_ids'], ['tool', 'target'])
                self.assertEqual(result['path_details'][0]['input_category_hints'], [])
                self.assertEqual(next(r for r in result['resources'] if r['id'] == 'tool')['ore_dictionary_membership'], membership)
                self.assertEqual(result['processes'], [recipe])

    def test_tool_category_hint_requires_exact_member_not_nbt_alias_or_unified_group(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [resource('tool', registry_name='test:shared-tool', nbt={'type': 'int', 'value': 1}),
                    resource('alias', registry_name='test:shared-tool', nbt={'type': 'int', 'value': 2}), resource('target')]
            groups = [{'id': 'ore:craftingToolHardHammer', 'kind': 'ore_dict', 'name': 'craftingToolHardHammer',
                       'members': ['tool'], 'provenance': {'owner': 'Forge OreDictionary'}},
                      {'id': 'ore:craftingToolAlias', 'kind': 'unified', 'name': 'craftingToolAlias',
                       'members': ['alias'], 'provenance': {'owner': 'fixture'}}]
            match = choice('tool')
            match['match']['nbt_sensitive'] = False
            maker = process('craft', [slot(match)], ['target'], family='minecraft:crafting')
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, groups=groups, processes=[maker]), root / 'index.sqlite')
            member = dataset.trace_processes(start_id='tool', target_id='target', path_selection='material', max_paths=1)
            alias = dataset.trace_processes(start_id='alias', target_id='target', path_selection='material', max_paths=1)
            self.assertEqual(member['path_details'][0].get('input_category_hints', []), [
                {'step_index': 0, 'process_id': 'craft', 'resource_id': 'tool', 'category': 'crafting_tool',
                 'basis': 'exact_captured_ore_dictionary_membership', 'group_ids': ['ore:craftingToolHardHammer'],
                 'input_role': 'consume', 'native_accounting': {'tool_accounting': None, 'container_returns': None,
                                                              'input_accounting': None},
                 'scope': 'selected_resource_category_only'}])
            self.assertEqual(alias['paths'][0]['resource_ids'], ['alias', 'target'])
            self.assertEqual(alias['path_details'][0].get('input_category_hints'), [])
            self.assertEqual(alias['processes'], [maker])

    def test_presence_tool_category_is_not_a_selected_consumed_input_hint(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            groups = [{'id': 'ore:craftingToolHardHammer', 'kind': 'ore_dict', 'name': 'craftingToolHardHammer',
                       'members': ['tool'], 'provenance': {'owner': 'Forge OreDictionary'}}]
            maker = process('craft', [slot(choice('feed')), slot(choice('tool'), role='presence')], ['target'],
                            family='minecraft:crafting')
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=[resource(id) for id in ('feed', 'tool', 'target')],
                groups=groups, processes=[maker]), root / 'index.sqlite')
            result = dataset.trace_processes(start_id='feed', target_id='target', path_selection='material', max_paths=1)
            self.assertEqual(result['path_details'][0].get('input_category_hints'), [])
            self.assertEqual(result['processes'], [maker])
            presence = dataset.trace_processes(start_id='tool', target_id='target', path_selection='material', max_paths=1)
            self.assertEqual(presence['paths'], [])
            self.assertEqual(presence['path_details'], [])

    def test_repeated_native_slots_do_not_exhaust_spine_budget(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            recipe = process('make', [slot(choice('recycled')) for _ in range(21000)] +
                             [slot(choice('start'))], ['intermediate', 'recycled'])
            finish = process('finish', [slot(choice('intermediate'))], ['target'])
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=[
                material('start', 'Other'), material('recycled', 'Metal'),
                material('intermediate', 'Metal'), material('target', 'Metal')],
                processes=[recipe, finish]), root / 'index.sqlite')
            result = dataset.trace_processes(start_id='start', target_id='target',
                                             path_selection='material', max_paths=1)
            self.assertEqual(result['route']['status'], 'found')
            self.assertEqual(result['paths'][0]['process_ids'], ['make', 'finish'])
            records = {row['id']: row for row in result['processes']}
            self.assertEqual(records['make'], recipe)
            self.assertEqual(records['finish'], finish)

    def test_material_route_prefers_processing_over_composite_recovery(self):
        with tempfile.TemporaryDirectory() as temporary:
            dataset, recipes = recovery_fixture(Path(temporary))
            shortest = dataset.trace_processes(start_id='start', target_id='target', path_selection='shortest', max_paths=1)
            self.assertEqual(shortest['paths'][0]['resource_ids'], ['start', 'anvil', 'machine', 'alloy-ingot', 'target'])
            result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', max_paths=1)
            self.assertEqual(result['paths'][0]['resource_ids'],
                             ['start', 'steel-ingot', 'steel-dust', 'alloy-dust', 'alloy-ingot', 'target'])
            records = {row['id']: row for row in result['processes']}
            self.assertEqual(records['steel-maker'], recipes['steel-maker'])
            self.assertEqual(records['alloy-mixing'], recipes['alloy-mixing'])
            self.assertTrue({'carbon', 'tungsten'} <= {row['resource_id'] for row in result['leaves']})
            self.assertEqual(result['search']['hop_reference']['hops'], 4)
            recovery = result['search']['recovery_preference']
            self.assertEqual(recovery['recipe_family_source'], 'prepared_process_metadata')
            self.assertGreater(recovery['penalized_evaluations'], 0)

    def test_material_recovery_remains_available_when_required_or_only_route(self):
        with tempfile.TemporaryDirectory() as temporary:
            dataset, recipes = recovery_fixture(Path(temporary))
            only_route = dataset.trace_processes(start_id='machine', target_id='alloy-ingot',
                path_selection='material', max_paths=1, max_extra_steps=0)
            self.assertEqual(only_route['paths'][0]['resource_ids'], ['machine', 'alloy-ingot'])
            for required in ([], ['machine']):
                with self.subTest(required=required):
                    result = dataset.trace_processes(start_id='start', target_id='target',
                        path_selection='material', max_paths=1, max_extra_steps=0, required_resource_ids=required)
                    self.assertEqual(result['paths'][0]['resource_ids'],
                                     ['start', 'anvil', 'machine', 'alloy-ingot', 'target'])
                    records = {row['id']: row for row in result['processes']}
                    self.assertEqual(records['machine-maker'], recipes['machine-maker'])
                    self.assertEqual(records['machine-recovery'], recipes['machine-recovery'])
                    self.assertTrue({'alloy-feed', 'alternate-feed', 'tool'} <=
                                    {row['resource_id'] for row in result['leaves']})
                    self.assertEqual(result['search']['hop_reference']['hops'], 4)

    def test_material_plate_to_dust_recovery_remains_legal(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            recipe = process('grind', [slot(choice('plate'))], ['dust'], family='gregtech:gt.recipe.macerator')
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=[
                associated_material('plate', 'Steel', 'plate'), associated_material('dust', 'Steel', 'dust')],
                processes=[recipe]), root / 'index.sqlite')
            result = dataset.trace_processes(start_id='plate', target_id='dust', path_selection='material', max_extra_steps=0)
            self.assertEqual(result['paths'][0]['resource_ids'], ['plate', 'dust'])
            self.assertEqual(result['processes'], [recipe])

    def test_material_unknown_recycling_composition_keeps_existing_preference(self):
        with tempfile.TemporaryDirectory() as temporary:
            dataset, _ = recovery_fixture(Path(temporary), explicit=None)
            result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', max_paths=1)
            self.assertEqual(result['paths'][0]['resource_ids'], ['start', 'anvil', 'machine', 'alloy-ingot', 'target'])

    def test_large_ingredient_group_keeps_both_target_branch_spines(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            members = [f'variant-{i:04d}' for i in range(2000)]
            groups = [{'id': 'wide', 'kind': 'ore_dict', 'name': 'reachableVariants',
                       'members': members, 'provenance': {}}]
            wide = process('wide-a', [slot(choice(members[0], mode='ore_dict', group='wide')) for _ in range(12)], ['a'])
            final = process('final', [slot(choice('a')), slot(choice('b'))], ['target'])
            recipes = [process(f'producer-{i:04d}', [slot(choice('start'))], [id]) for i, id in enumerate(members)]
            recipes.extend([wide, process('simple-b', [slot(choice('start'))], ['b']), final])
            rows = [material(id, 'Base') for id in ['start', 'a', 'b', 'target', *members]]
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, groups=groups,
                                                      processes=recipes), root / 'index.sqlite')

            result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', view='compact')

            self.assertEqual(result['route']['status'], 'found')
            self.assertEqual({path['resource_ids'][-2] for path in result['paths']}, {'a', 'b'})
            self.assertTrue(all(branch['status'] == 'represented' for branch in result['branch_coverage']))
            records = {record['id']: record for record in result['processes']}
            self.assertEqual(records['wide-a'], wide)
            self.assertEqual(records['final'], final)

    def test_compact_retains_declared_group_anchor_outside_resolved_members(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            groups = [{'id': 'group', 'kind': 'ore_dict', 'name': 'fixtureGroup', 'members': ['matched'], 'provenance': {}}]
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=[resource(id) for id in ('anchor', 'matched', 'target')],
                groups=groups, processes=[process('make', [slot(choice('anchor', mode='ore_dict', group='group'))], ['target'])]), root / 'index.sqlite')
            full = dataset.trace_processes(start_id='matched', target_id='target')
            self.assertNotIn('anchor', {row['id'] for row in full['resources']})
            compact = dataset.trace_processes(start_id='matched', target_id='target', view='compact')
            self.assertEqual({row['id'] for row in compact['resources']}, {'anchor', 'matched', 'target'})
            self.assertEqual(compact['processes'], full['processes'])
            self.assertEqual(compact['leaves'], full['leaves'])
            self.assertEqual(compact['presentation']['added_declared_anchor_resource_count'], 1)
            self.assertEqual(compact['presentation']['omitted_counts']['resources'], 0)

    def test_compact_trace_preserves_native_recipes_and_matched_variant(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            members = [f'member-{i}' for i in range(2000)]
            groups = [{'id': 'alternatives', 'kind': 'ore_dict', 'name': 'fixtureAlternatives',
                       'members': members, 'provenance': {}}]
            maker = process('make', [slot(choice(members[0], mode='ore_dict', group='alternatives')),
                                     slot(choice(members[0], mode='ore_dict', group='alternatives'), role='presence')], ['target'])
            unknown = process('unknown-member-maker', [slot(choice(members[1], mode='native_unknown'))], [members[23]])
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=[resource(id) for id in [*members, 'target']],
                                                      groups=groups, processes=[maker, unknown]), root / 'index.sqlite')
            for selection in ('shortest', 'diverse', 'material'):
                arguments = {'start_id': members[1789], 'target_id': 'target', 'path_selection': selection, 'max_paths': 1}
                full = dataset.trace_processes(**arguments)
                compact = dataset.trace_processes(**arguments, view='compact')
                self.assertEqual(compact['processes'], full['processes'])
                for key in ('paths', 'path_details', 'route', 'branch_coverage', 'coverage', 'cycles', 'limit_reasons', 'tier_filter'):
                    self.assertEqual(compact[key], full[key])
                runtime = {'distance_seconds', 'distance_cache_hit', 'distance_work'}
                self.assertEqual({key: value for key, value in compact['search'].items() if key not in runtime},
                                 {key: value for key, value in full['search'].items() if key not in runtime})
                self.assertEqual({row['id'] for row in compact['resources']}, {members[0], members[1789], 'target'})
                self.assertEqual({row['resource_id']: row for row in compact['leaves']},
                                 {row['resource_id']: row for row in full['leaves'] if row['resource_id'] in (members[0], members[1789])})
                metadata = compact['presentation']
                self.assertEqual(metadata['omitted_counts'], {'resources': 1998, 'edges': 3996, 'leaves': 1998})
                self.assertEqual(metadata['omitted_leaf_status_counts'], {'unresolved': 1998})
                self.assertEqual(len(metadata['grouped_match_refs']), 2)
                self.assertTrue(all(row['candidate_count'] == 2000 and row['group_id'] == 'alternatives'
                                    for row in metadata['grouped_match_refs']))
                self.assertEqual(metadata['omitted_leaf_reason_counts']['Producer inputs, matching or outputs are unresolved'], 1)
                self.assertNotIn('presentation', full)
            with self.assertRaisesRegex(DatasetError, 'view'):
                dataset.trace_processes(start_id=members[1789], target_id='target', view='unknown')

    def test_expanded_tool_alternatives_preserve_unresolved_producer_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tools = ['native', 'dynamic-input', 'dynamic-output', 'ordinary']
            recipes = [process('make', [slot(choice('start')), slot(*(choice(id) for id in tools), role='presence')], ['target']),
                       process('native-maker', [slot(choice('start', mode='native_unknown'))], ['native']),
                       process('dynamic-input-maker', [slot(choice('start'))], ['dynamic-input'], conditions={'dynamic_inputs': 'unresolved'}),
                       process('dynamic-output-maker', [slot(choice('start'))], ['dynamic-output'], conditions={'dynamic_output': 'unresolved'}),
                       process('ordinary-maker', [slot(choice('start'))], ['ordinary'])]
            coverage = [{'id': 'sources', 'domain': 'acquisition', 'status': 'complete', 'records': 0,
                         'reason': 'Fixture acquisition boundary is fully captured', 'provenance': {}}]
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=[resource(id) for id in ['start', 'target', *tools]],
                                                      processes=recipes, coverage=coverage), root / 'index.sqlite')
            for selection in ('shortest', 'diverse', 'material'):
                result = dataset.trace_processes(start_id='start', target_id='target', path_selection=selection, max_paths=1)
                leaves = {row['resource_id']: row for row in result['leaves']}
                self.assertEqual(set(tools) - leaves.keys(), set())
                for id in tools[:3]:
                    self.assertEqual(leaves[id]['status'], 'unresolved')
                    self.assertEqual(leaves[id]['reason'], 'Producer inputs, matching or outputs are unresolved')
                self.assertEqual(leaves['ordinary']['status'], 'no_known_source')

    def test_depth_cutoff_and_required_waypoint_cutoff_are_incomplete(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            recipes = [process('direct', [slot(choice('a'))], ['b']),
                       process('detour', [slot(choice('a'))], ['waypoint']),
                       process('rejoin', [slot(choice('waypoint'))], ['b']),
                       process('finish', [slot(choice('b'))], ['c'])]
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=[resource(id) for id in ('a', 'b', 'c', 'waypoint', 'isolated')],
                                                      processes=recipes), root / 'index.sqlite')
            for arguments in ({'max_depth': 1}, {'max_depth': 2, 'required_resource_ids': ['waypoint']}):
                result = dataset.trace_processes(start_id='a', target_id='c', path_selection='material', **arguments)
                self.assertEqual(result['route']['status'], 'incomplete')
                self.assertIn('depth', result['limit_reasons'])
                self.assertTrue(result['truncated'])
            found = dataset.trace_processes(start_id='a', target_id='c', path_selection='material', max_depth=3,
                                            required_resource_ids=['waypoint'])
            self.assertEqual(found['route']['status'], 'found')
            self.assertNotIn('depth', found['limit_reasons'])
            disconnected = dataset.trace_processes(start_id='a', target_id='isolated', path_selection='material', max_depth=1)
            self.assertEqual(disconnected['route']['status'], 'not_found')
            self.assertEqual(disconnected['limit_reasons'], [])

    def test_cached_resource_depths_distinguish_disconnected_and_too_deep_inputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [resource(rid) for rid in ('start', 'middle', 'other', 'target')]
            recipes = [process('begin', [slot(choice('start'))], ['middle']),
                       process('finish', [slot(choice('middle'))], ['target']),
                       process('unreachable', [slot(choice('other'))], ['target'])]
            data = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, processes=recipes),
                                           root / 'index.sqlite')
            args = dict(start_id='start', target_id='target', path_selection='material')
            self.assertEqual(data.trace_processes(**args, max_depth=1)['limit_reasons'], ['depth'])
            result = data.trace_processes(**args, max_depth=2)
            self.assertTrue(result['search']['distance_cache_hit'])
            self.assertEqual(result['route']['process_ids'], ['begin', 'finish'])
            self.assertEqual(len(data._cache.distances[1]), len(rows))
            blocked = data.trace_processes(**args, excluded_resource_ids=['middle'],
                                           required_resource_ids=['other'], max_depth=2)
            self.assertFalse(blocked['search']['distance_cache_hit'])
            self.assertEqual(blocked['limit_reasons'], [])
            self.assertEqual(blocked['route']['status'], 'not_found')

    def test_same_resource_has_no_recipe_branch_explanation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=[resource('a')]), root / 'index.sqlite')
            result = dataset.trace_processes(start_id='a', target_id='a', path_selection='material')
            self.assertEqual(result['route']['status'], 'same_resource')
            self.assertEqual(result['path_details'], [])
            self.assertEqual(result['branch_coverage'], [])

    def test_verified_crafting_grid_voltage_is_not_applicable(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            crafting = process('craft', [slot(choice('a'))], ['b'], family='minecraft:crafting', conditions={
                'recipe_voltage_applicability': 'not_applicable_crafting_grid',
                'native_class': 'gregtech.api.util.GTShapedRecipe', 'dynamic_output': 'resolved_static'})
            crafting['provenance']['owner'] = 'CraftingManager'
            crafting.update(eu_per_tick=None, duration_ticks=None, amperage=None)
            machine = process('machine', [slot(choice('b'))], ['c'], family='gregtech:assembler')
            machine['provenance']['owner'] = 'GTRecipe'
            machine['eu_per_tick'] = 120
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=[resource(id) for id in ('a', 'b', 'c')],
                                                      processes=[crafting, machine]), root / 'index.sqlite')
            for selection in ('shortest', 'diverse', 'material'):
                result = dataset.trace_processes(start_id='a', target_id='c', path_selection=selection, min_tier=2, max_tier=2)
                self.assertEqual(result['route']['status'], 'found')
                self.assertEqual(next(row for row in result['recipe_tiers'] if row['process_id'] == 'craft')['status'], 'not_applicable')
                self.assertIsNone(next(row for row in result['processes'] if row['id'] == 'craft')['eu_per_tick'])
                for filters in ({'max_tier': 1}, {'min_tier': 15}):
                    self.assertEqual(dataset.trace_processes(start_id='a', target_id='b', path_selection=selection, **filters)['route']['status'], 'found')
            for field, value in (('family', 'gregtech:assembler'), ('eu_per_tick', 0)):
                spoof = dict(crafting, **{field: value})
                with self.subTest(field=field):
                    invalid = Dataset.import_snapshot(snapshot(root / f'spoof-{field}', resources=[resource('a'), resource('b')], processes=[spoof]), root / f'spoof-{field}.sqlite')
                    result = invalid.trace_processes(start_id='a', target_id='b', path_selection='material', max_tier=1)
                    self.assertEqual(result['paths'], [])
                    self.assertEqual(invalid._recipe_tier(spoof)['status'], 'unknown')
    def test_material_selection_prefers_continuity_and_keeps_byproduct_branch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [material('start', 'Base'), material('alloy', 'Alloy', ['Base', 'Carbon']),
                    material('plate', 'Alloy', ['Base', 'Carbon']), material('gas', 'Gas'),
                    material('target', 'Alloy', ['Base', 'Carbon']), resource('side')]
            recipes = [process('a-byproduct', [slot(choice('start'))], ['side', 'gas']),
                       process('b-gas-finish', [slot(choice('gas'))], ['target']),
                       process('c-alloy', [slot(choice('start')), slot(choice('side'))], ['alloy']),
                       process('d-plate', [slot(choice('alloy'))], ['plate']),
                       process('e-assemble', [slot(choice('plate'))], ['target'])]
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, processes=recipes), root / 'index.sqlite')
            shortest = dataset.trace_processes(start_id='start', target_id='target', path_selection='shortest', max_paths=1)
            self.assertEqual(shortest['paths'][0]['resource_ids'], ['start', 'gas', 'target'])
            result = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', max_paths=2)
            self.assertEqual(result['paths'][0]['resource_ids'], ['start', 'alloy', 'plate', 'target'])
            self.assertEqual({tuple(path['resource_ids']) for path in result['paths']},
                             {('start', 'alloy', 'plate', 'target'), ('start', 'gas', 'target')})
            self.assertEqual(result['path_details'][0]['material_continuity'], 'supported')
            self.assertTrue(result['path_details'][1]['byproduct_steps'])
            self.assertIn('side', {row['resource_id'] for row in result['leaves']})
            bounded = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', max_extra_steps=0, max_paths=1)
            self.assertEqual(bounded['paths'][0]['resource_ids'], ['start', 'gas', 'target'])
            self.assertEqual(bounded['search']['hop_reference']['hops'], 2)
            required = dataset.trace_processes(start_id='start', target_id='target', path_selection='material',
                                              required_resource_ids=['plate'], max_extra_steps=0, max_paths=1)
            self.assertEqual(required['paths'][0]['resource_ids'], ['start', 'alloy', 'plate', 'target'])
            excluded = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', excluded_resource_ids=['alloy'])
            self.assertEqual(excluded['paths'][0]['resource_ids'], ['start', 'gas', 'target'])

    def test_preparation_is_rebuildable_and_bound_to_manifest_and_version(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=[resource('start'), resource('target')],
                processes=[process('make', [slot(choice('start'))], ['target'])]), root / 'index.sqlite')
            before = dataset.path.read_bytes()
            prepared = dataset.rebuild_flow_index()
            self.assertEqual(before, dataset.path.read_bytes())
            self.assertEqual(prepared['snapshot_id'], dataset.snapshot_id)
            self.assertEqual(dataset.flow_index_status()['status'], 'ready')
            self.assertEqual(prepared['analysis_version'], 8)
            path = Path(prepared['database'])
            with closing(sqlite3.connect(path)) as connection, connection:
                connection.execute("UPDATE metadata SET value='6' WHERE key='analysis_version'")
            self.assertEqual(dataset.flow_index_status()['status'], 'incompatible')
            with self.assertRaisesRegex(DatasetError, 'rebuild'):
                dataset.trace_processes(start_id='start', target_id='target', path_selection='material')
            dataset.rebuild_flow_index()
            self.assertEqual(dataset.trace_processes(start_id='start', target_id='target', path_selection='material')['paths'],
                [{'resource_ids': ['start', 'target'], 'process_ids': ['make']}])
            with closing(sqlite3.connect(path)) as connection, connection:
                connection.execute("UPDATE metadata SET value=? WHERE key='manifest'", (json.dumps({'snapshot_id': 'other'}),))
            with self.assertRaisesRegex(DatasetError, 'rebuild'):
                dataset.trace_processes(start_id='start', target_id='target', path_selection='material')

    def test_prepared_matching_preserves_nbt_or_presence_and_tiers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [resource('start', registry_name='test:shared', nbt={'type': 'int', 'value': 1}),
                    resource('other', registry_name='test:shared', nbt={'type': 'int', 'value': 2}),
                    resource('tool'), resource('mid'), resource('target')]
            match = choice('other')
            match['match']['nbt_sensitive'] = True
            wrong = process('wrong-nbt', [slot(match)], ['target'])
            good = process('good-or', [slot(choice('other'), choice('start')), slot(choice('tool'), role='presence')], ['mid'])
            finish = process('finish', [slot(choice('mid'))], ['target'])
            finish['eu_per_tick'] = 120
            recipes = [wrong, good, finish, process('presence-only', [slot(choice('start'), role='presence')], ['target']),
                       process('cycle', [slot(choice('mid'))], ['start'])]
            for recipe in recipes:
                recipe['family'] = 'gregtech:assembler'
                recipe['provenance']['owner'] = 'GTRecipe'
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, processes=recipes), root / 'index.sqlite')
            lv = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', max_tier=1)
            self.assertEqual(lv['paths'], [])
            mv = dataset.trace_processes(start_id='start', target_id='target', path_selection='material', max_tier=2)
            self.assertEqual(mv['paths'], [{'resource_ids': ['start', 'mid', 'target'], 'process_ids': ['good-or', 'finish']}])
            self.assertIn('tool', {row['resource_id'] for row in mv['leaves']})
            self.assertTrue(mv['processes'][1]['inputs'][1]['role'] == 'presence')

    def test_group_variants_and_zero_yield_retain_exact_matching_contract(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [resource('canonical'), resource('variant'), resource('target'), resource('zero')]
            groups = [{'id': 'metal', 'kind': 'ore_dict', 'name': 'ingotBase',
                       'members': ['canonical', 'variant'], 'provenance': {}}]
            make = process('make', [slot(choice('canonical', mode='unified', group='metal'))], ['target', 'zero'])
            make['outputs'][1]['chance']['numerator'] = 0
            dataset = Dataset.import_snapshot(snapshot(root / 'capture', resources=rows, groups=groups, processes=[make]), root / 'index.sqlite')
            for source in ('canonical', 'variant'):
                result = dataset.trace_processes(start_id=source, target_id='target', path_selection='material')
                self.assertEqual(result['paths'][0]['resource_ids'], [source, 'target'])
                zero = dataset.trace_processes(start_id=source, target_id='zero', path_selection='material')
                self.assertEqual(zero['paths'], [])


if __name__ == '__main__':
    unittest.main()
