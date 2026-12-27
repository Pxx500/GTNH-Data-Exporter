import gzip
import hashlib
import importlib.util
import json
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path

from .artifacts import choice, process, resource, slot, snapshot


module_path = Path(__file__).resolve().parents[2] / 'scripts' / 'compare_nei.py'
spec = importlib.util.spec_from_file_location('compare_nei', module_path)
comparison = importlib.util.module_from_spec(spec)
spec.loader.exec_module(comparison)


class ComparisonTests(unittest.TestCase):
    def inventory_fixture(self):
        covered = process('p', [], ['out'], family='gregtech:gt.recipe.alloysmelter')
        covered['provenance'] = {'owner': 'GTRecipe', 'map': 'gt.recipe.alloysmelter'}
        directory = snapshot(self.root / 'inventory-snapshot', resources=[resource('out')], processes=[covered],
            coverage=[{'id': 'c', 'domain': 'gregtech.map:gt.recipe.alloysmelter', 'status': 'partial',
                       'records': 1, 'reason': 'All registered entries captured, machine semantics partial', 'provenance': {}}])
        manifest_path = directory / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        manifest['pack'] = {'mods': [dict(id=id, version=version, source=id + '.jar', sha256=digest)
            for id, version, digest in [('NotEnoughItems', '2.8.170-GTNH', '1086201a90bbfae020a42c6bce86d67d82fd0febbcccb72acc430694e978860a'),
                ('gregtech', '5.09.54.256', 'b4f8d38ef734e08564e3ddb793c411a23a7d7df6b86de4994fa3d8f9afe947c3')]],
            'config_script_digests': []}
        manifest_path.write_text(json.dumps(manifest))
        mod = manifest['pack']['mods'][1]
        row = {'registration_key': 'h0', 'registration': 'craftinghandlers', 'registration_index': 0,
            'global_index': 0, 'object_key': 'o0', 'same_instance_as': None, 'native_class': comparison.GT_HANDLER,
            'hierarchy': [{'class': comparison.GT_HANDLER, 'source': {'status': 'jar', 'basis': 'unique_class_resource', 'file': mod['source'],
                'sha256': mod['sha256'], 'owner_candidates': [mod]}}], 'interfaces': [], 'failures': [],
            'native_source': {'status': 'mapped', 'profile': 'gt_nei_recipe_map_field_v1',
                'api': 'gregtech.nei.GTNEIDefaultHandler.recipeMap', 'source_ids': ['gregtech:gt.recipe.alloysmelter'],
                'map_name': 'gt.recipe.alloysmelter', 'map_registry_keys': ['gt.recipe.alloysmelter'],
                'map_class': 'gregtech.api.recipe.RecipeMap'}}
        unknown = json.loads(json.dumps(row))
        unknown.update(registration_key='h2', registration='usagehandlers', registration_index=0,
            global_index=2, object_key='o1', native_class='other.CustomHandler', hierarchy=[],
            native_source={'status': 'unresolved', 'profile': None, 'api': None, 'source_ids': [],
                'map_name': None, 'map_registry_keys': [], 'map_class': None})
        rows = [row, dict(row, registration_key='h1', registration='serialCraftingHandlers', registration_index=0,
            global_index=1, same_instance_as='h0'), unknown]
        reference = directory / 'nei-inventory'
        reference.mkdir()
        summary = {'schema_version': 1, 'profile': 'handler_inventory', 'canonical_snapshot_id': manifest['snapshot_id'],
            'canonical_pack': manifest['pack'], 'canonical_pack_sha256': hashlib.sha256(json.dumps(manifest['pack'], ensure_ascii=False,
                separators=(',', ':')).encode()).hexdigest(), 'canonical_files': manifest['files'],
            'counts': {'handlers': 3, 'signatures': 0, 'handler_views': 0},
            'rosters': {'craftinghandlers': 1, 'serialCraftingHandlers': 1, 'usagehandlers': 1,
                'serialUsageHandlers': 0, 'stable': True, 'references_unchanged': True},
            'authority': {'status': 'verified', 'nei': manifest['pack']['mods'][0], 'gt': mod,
                'nei_artifact_verified': True, 'gt_artifact_verified': True, 'failures': []},
            'source_census': {'mapped': 2, 'unresolved': 1, 'unsupported_profile': 0, 'failed': 0},
            'complete': True, 'scope': 'current retained crafting and usage registration entries only',
            'signature_projection': 'not_applicable', 'view_projection': 'not_applicable',
            'item_presentation_context': {'status': 'not_applicable', 'reason': 'inventory_only'},
            'failed_handlers': 0, 'files': {}}
        summary['class_counts'] = {comparison.GT_HANDLER: 2, 'other.CustomHandler': 1}
        summary['native_files'] = [{'status': 'jar', 'basis': 'unique_class_resource', 'file': owner['source'], 'sha256': owner['sha256'],
            'owner_candidates': [owner]} for owner in manifest['pack']['mods']]
        (reference / 'summary.json').write_text(json.dumps(summary))
        for name, values in [('handlers.jsonl.gz', rows), ('signatures.jsonl.gz', []), ('handler-views.jsonl.gz', [])]:
            self.replace_records(reference, name, values, 'summary.json')
        return directory, reference

    def test_inventory_uses_current_manifest_artifacts_not_release_allowlists(self):
        directory, reference = self.inventory_fixture()
        manifest_path = directory / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        summary_path = reference / 'summary.json'
        summary = json.loads(summary_path.read_text())
        rows = self.read_records(reference, 'handlers.jsonl.gz')
        for index, mod in enumerate(manifest['pack']['mods']):
            mod.update(version='latest-daily-dev', sha256=str(index + 1) * 64, source='daily-' + mod['id'] + '.jar')
        summary.update(canonical_pack=manifest['pack'], canonical_pack_sha256=comparison._pack_digest(manifest['pack']))
        summary['authority'].update(nei=manifest['pack']['mods'][0], gt=manifest['pack']['mods'][1])
        for index, mod in enumerate(manifest['pack']['mods']):
            summary['native_files'][index].update(file=mod['source'], sha256=mod['sha256'], owner_candidates=[mod])
        for row in rows:
            for entry in row['hierarchy']:
                mod = manifest['pack']['mods'][1]
                entry['source'].update(file=mod['source'], sha256=mod['sha256'], owner_candidates=[mod])
        manifest_path.write_text(json.dumps(manifest))
        summary_path.write_text(json.dumps(summary))
        self.replace_records(reference, 'handlers.jsonl.gz', rows, 'summary.json')
        report = comparison.inventory_coverage(directory, reference)
        self.assertEqual(report['handlers'][0]['capture']['status'], 'covered_declarations')
        self.assertEqual(report['handlers'][0]['capture']['profile']['version'], 'latest-daily-dev')
        rows[0]['hierarchy'][0]['source']['sha256'] = '0' * 64
        self.replace_records(reference, 'handlers.jsonl.gz', rows, 'summary.json')
        with self.assertRaises(comparison.ComparisonError):
            comparison.inventory_coverage(directory, reference)

    def test_inventory_report_preserves_duplicate_registrations_and_unknown_sources(self):
        directory, reference = self.inventory_fixture()
        report = comparison.inventory_coverage(directory, reference)
        self.assertEqual(len(report['handlers']), 3)
        self.assertEqual([row['registration_key'] for row in report['handlers']], ['h0', 'h1', 'h2'])
        self.assertEqual(report['handlers'][1]['same_instance_as'], 'h0')
        self.assertEqual(report['handlers'][0]['capture']['status'], 'covered_declarations')
        self.assertEqual(report['handlers'][0]['capture']['sources'][0]['canonical_records'], 1)
        self.assertEqual(report['handlers'][2]['capture']['status'], 'unresolved')
        self.assertEqual(report['handlers'][2]['registration'], 'usagehandlers')
        self.assertTrue(all(row['comparison_verification']['status'] == 'not_performed' for row in report['handlers']))
        self.assertEqual(report['canonical_sources']['families'][0]['handler_registration_keys'], ['h0', 'h1'])
        self.assertEqual(report['canonical_sources']['families'][0]['recipe_groups'][0]['records'], 1)

    def recipe_inventory(self, recipes):
        directory, reference = self.inventory_fixture()
        self.replace_records(directory, 'processes.jsonl.gz', recipes, 'manifest.json')
        summary_path = reference / 'summary.json'
        summary = json.loads(summary_path.read_text())
        summary['canonical_files'] = json.loads((directory / 'manifest.json').read_text())['files']
        summary_path.write_text(json.dumps(summary))
        return comparison.inventory_coverage(directory, reference)

    def test_inventory_recipe_groups_separate_crafting_decisions_and_bound_samples(self):
        def craft(id, name, reason, **conditions):
            return process(id, [], ['out'], family='minecraft:crafting', executable=None, conditions={
                'native_class': name, 'dynamic_output': 'unresolved', 'native_output_evidence': {'reason': reason},
                **conditions})

        shaped = 'gregtech.api.util.GTShapedRecipe'
        universal = 'com.dreammaster.recipes.ShapedUniversalRecipe'
        recipes = [craft(f'tag{i}', shaped, 'tagged_output') for i in range(6)]
        recipes += [craft('update', shaped, 'native_item_update'),
            craft('validator', 'gregtech.api.util.GTShapelessRecipe', 'verified_no_output_transformations',
                  dynamic_inputs='unresolved', dynamic_output='resolved_static', custom_inventory_validator='native_unknown'),
            craft('universal', universal, 'unsupported_native_class', dynamic_inputs='unresolved'),
            craft('mod', 'mod.ShapedRecipe', 'unsupported_native_class', dynamic_inputs='unresolved')]
        report = self.recipe_inventory(recipes)
        family = next(row for row in report['canonical_sources']['families'] if row['family'] == 'minecraft:crafting')
        self.assertEqual((family['unresolved_inputs'], family['unresolved_outputs']), (3, 9))
        groups = family['recipe_groups']
        self.assertEqual([group['records'] for group in groups], [6, 1, 1, 1, 1])
        self.assertEqual(groups[0]['sample_process_ids'], ['tag0', 'tag1', 'tag2'])
        self.assertEqual([g['output_cause'] for g in groups[:3]], ['tagged_output', 'native_item_update', None])
        self.assertEqual(groups[2]['input_cause'], 'custom_inventory_validator')
        self.assertEqual(groups[2]['eligibility_cause'], 'unresolved_inputs')
        self.assertEqual(groups[3]['native_class'], universal)
        self.assertEqual(groups[3]['input_cause'], 'unsupported_native_class')
        self.assertEqual(groups[4]['output_cause'], 'unsupported_native_class')
        markdown = comparison.inventory_markdown(report)
        self.assertIn('tagged_output | unresolved_output | tag0, tag1, tag2', markdown)
        self.assertIn('custom_inventory_validator | resolved_static | unresolved_inputs | validator', markdown)
        self.assertNotIn('tag3', markdown)

    def test_inventory_recipe_evidence_separates_displays_projections_and_unknowns(self):
        gt = process('gt', [], ['out'], family='gregtech:gt.recipe.spaceMining',
            conditions={'native_metadata': {'data': {'type': 'gtnhintergalactic.recipe.SpaceMiningData'}}})
        gt['provenance'] = {'owner': 'GTRecipe', 'map': 'gt.recipe.spaceMining', 'recipe_class': 'GTRecipe'}
        recipes = [gt, process('unknown', [], [], executable=None),
            process('fake', [], [], executable=False, conditions={'fake': True}),
            process('off', [], [], executable=False, conditions={'enabled': False}),
            process('hidden', [], [], conditions={'hidden': True}),
            process('match', [slot(choice('out', 'native_unknown'))], ['out']),
            process('mod', [], ['out'], executable=None, conditions={'dynamic_inputs': 'uninterpreted_native_subclass'}),
            process('declaration', [], ['out'], family='tconstruct:casting_table', executable=None, conditions={
                'native_class': 'tconstruct.library.crafting.CastingRecipe', 'native_inputs': [],
                'dynamic_inputs': 'unresolved', 'dynamic_output': 'unresolved'}),
            process('view', [], ['out'], family='nei:mod.Handler', executable=None, conditions={
                'native_class': 'mod.Handler', 'scope': 'nei_display_only', 'dynamic_inputs': 'unresolved',
                'dynamic_output': 'unresolved', 'native_inputs': []})]
        report = self.recipe_inventory(recipes)
        groups = {g['sample_process_ids'][0]: g for f in report['canonical_sources']['families'] for g in f['recipe_groups']}
        self.assertEqual(groups['gt']['native_class'], 'GTRecipe')
        self.assertEqual(groups['gt']['eligibility_cause'], 'gtnhintergalactic.recipe.SpaceMiningData')
        self.assertIsNone(groups['unknown']['native_class'])
        self.assertEqual(groups['unknown']['eligibility_cause'], 'unknown_executability')
        self.assertEqual(groups['fake']['eligibility_cause'], 'fake')
        self.assertEqual(groups['off']['eligibility_cause'], 'disabled')
        self.assertIsNone(groups['hidden']['eligibility_cause'])
        self.assertEqual(groups['match']['input_cause'], 'native_unknown_match')
        self.assertEqual(groups['mod']['input_cause'], 'uninterpreted_native_subclass')
        self.assertEqual(groups['mod']['source_kind'], 'native_declaration')
        self.assertEqual(groups['declaration']['input_cause'], 'native_declaration_only')
        self.assertEqual(groups['declaration']['output_cause'], 'native_declaration_only')
        self.assertEqual(groups['declaration']['eligibility_cause'], 'unresolved_inputs_and_output')
        self.assertEqual(groups['view']['source_kind'], 'nei_display')
        self.assertEqual(groups['view']['eligibility_cause'], 'nei_display_only')
        self.assertNotIn('adapter_missing', report['counts']['capture_status'])

    def test_inventory_recipe_group_limit_keeps_counting_known_groups_and_family_totals(self):
        limit = comparison.RECIPE_GROUP_LIMIT
        recipes = [process(f'p{i}', [], [], conditions={'native_class': f'class{i}'}) for i in range(limit + 2)]
        recipes.append(process('repeat', [], [], conditions={'native_class': 'class0'}))
        report = self.recipe_inventory(recipes)
        family = report['canonical_sources']['families'][0]
        self.assertEqual(family['canonical_records'], limit + 3)
        self.assertEqual(len(family['recipe_groups']), limit)
        self.assertEqual(family['recipe_groups'][0]['sample_process_ids'], ['p0', 'repeat'])
        self.assertEqual(family['ungrouped_records'], 2)
        self.assertIn('group limit reached | | 2', comparison.inventory_markdown(report))

    def test_inventory_gt_subclass_associates_declared_map_only_with_verified_base_artifact(self):
        directory, reference = self.inventory_fixture()
        summary_path = reference / 'summary.json'
        summary = json.loads(summary_path.read_text())
        rows = list(comparison._records(reference, 'handlers.jsonl.gz', summary['files']))
        subclass = 'bartworks.neiHandler.BioVatNEIHandler'
        base = rows[0]['hierarchy'][0]
        rows[0].update(native_class=subclass, hierarchy=[{'class': subclass, 'source': {
            'status': 'unavailable', 'file': None, 'sha256': None, 'owner_candidates': []}}, base])
        rows[1].update(native_class=subclass, hierarchy=rows[0]['hierarchy'])
        self.replace_records(reference, 'handlers.jsonl.gz', rows, 'summary.json')
        report = comparison.inventory_coverage(directory, reference)
        self.assertEqual(report['handlers'][0]['capture']['status'], 'associated_declared_map')
        self.assertEqual(report['handlers'][0]['capture']['handler_behavior'], 'unresolved_subclass')
        self.assertEqual(report['handlers'][0]['capture']['sources'][0]['family'], 'gregtech:gt.recipe.alloysmelter')
        self.assertEqual(report['canonical_sources']['families'][0]['handler_registration_keys'], ['h0', 'h1'])
        self.assertEqual(report['handlers'][0]['comparison_verification']['status'], 'not_performed')
        self.assertEqual(report['handlers'][0]['accounting']['status'], 'not_performed')
        for row in rows[:2]:
            row['hierarchy'][1]['source'].pop('basis', None)
        self.replace_records(reference, 'handlers.jsonl.gz', rows, 'summary.json')
        ambiguous = comparison.inventory_coverage(directory, reference)
        self.assertEqual(ambiguous['handlers'][0]['capture']['status'], 'unresolved')
        for row in rows[:2]:
            row['hierarchy'][1] = {'class': comparison.GT_HANDLER, 'source': {
                'status': 'unavailable', 'file': None, 'sha256': None, 'owner_candidates': []}}
        self.replace_records(reference, 'handlers.jsonl.gz', rows, 'summary.json')
        rejected = comparison.inventory_coverage(directory, reference)
        self.assertEqual(rejected['handlers'][0]['capture']['status'], 'unresolved')
        self.assertEqual(rejected['canonical_sources']['families'][0]['handler_registration_keys'], [])

    def test_inventory_rejects_cohort_binding_counts_and_tampered_streams(self):
        directory, reference = self.inventory_fixture()
        summary_path = reference / 'summary.json'
        original = json.loads(summary_path.read_text())
        for field, value in [('canonical_snapshot_id', 'another'), ('canonical_pack_sha256', '0' * 64),
                             ('canonical_files', {}), ('counts', {'handlers': 2, 'signatures': 0, 'handler_views': 0}),
                             ('source_census', {}), ('failed_handlers', 1)]:
            with self.subTest(field=field):
                summary_path.write_text(json.dumps(dict(original, **{field: value})))
                with self.assertRaises(comparison.ComparisonError):
                    comparison.inventory_coverage(directory, reference)
        summary_path.write_text(json.dumps(original))
        for path in (directory / 'resources.jsonl.gz', reference / 'handlers.jsonl.gz'):
            before = path.read_bytes()
            path.write_bytes(before + b'corruption')
            with self.assertRaisesRegex(comparison.ComparisonError, 'checksum'):
                comparison.inventory_coverage(directory, reference)
            path.write_bytes(before)
        summary_path.write_text(json.dumps({**original, 'files': {**original['files'],
            'handlers.jsonl.gz': {**original['files']['handlers.jsonl.gz'], 'records': 4}}}))
        with self.assertRaisesRegex(comparison.ComparisonError, 'count'):
            comparison.inventory_coverage(directory, reference)

    def test_inventory_partial_roster_preserves_null_failure_and_cannot_claim_complete(self):
        directory, reference = self.inventory_fixture()
        rows = list(comparison._records(reference, 'handlers.jsonl.gz', json.loads((reference / 'summary.json').read_text())['files']))
        rows[2].update(object_key=None, native_class=None, failures=[{'phase': 'registration', 'message': 'Null retained handler'}])
        rows[2]['native_source']['status'] = 'failed'
        self.replace_records(reference, 'handlers.jsonl.gz', rows, 'summary.json')
        path = reference / 'summary.json'
        summary = json.loads(path.read_text())
        summary.update(complete=False, failed_handlers=1, source_census={'mapped': 2, 'unresolved': 0, 'unsupported_profile': 0, 'failed': 1})
        summary['rosters']['stable'] = False
        path.write_text(json.dumps(summary))
        report = comparison.inventory_coverage(directory, reference)
        self.assertFalse(report['inventory_complete'])
        self.assertEqual(len(report['handlers']), 3)
        self.assertEqual(report['handlers'][2]['capture']['status'], 'unresolved')
        self.assertEqual(report['counts']['distinct_instances'], 1)
        summary['complete'] = True
        path.write_text(json.dumps(summary))
        with self.assertRaisesRegex(comparison.ComparisonError, 'complete'):
            comparison.inventory_coverage(directory, reference)

    def test_catalog_views_require_artifact_and_matching_counts_without_read_failures(self):
        directory, _ = self.inventory_fixture()
        manifest = json.loads((directory / 'manifest.json').read_text())
        mod = manifest['pack']['mods'][0]
        name = 'codechicken.nei.recipe.FuelRecipeHandler'
        family = 'nei:' + name
        row = {'native_class': name, 'registration_key': 'fuel', 'hierarchy': [{'class': name,
            'source': {'status': 'jar', 'basis': 'unique_class_resource', 'file': mod['source'],
                       'sha256': mod['sha256'], 'owner_candidates': [mod]}}]}
        profiles = comparison._catalog_profiles()

        def status(count=1, display_count=1, failures=None):
            families = {family: {'canonical_records': count, 'handler_registration_keys': []}}
            domains = {family: [{'records': count, 'status': 'partial', 'details': {
                'handler': name, 'display_count': display_count, 'failures': failures or []}}]}
            return comparison._catalog_capture(row, profiles[name], manifest, families, domains)['status']

        self.assertEqual(status(), 'display_only')
        self.assertEqual(status(0, 0), 'empty_display')
        self.assertEqual(status(display_count=2), 'capture_error')
        self.assertEqual(status(failures=[{'index': 0}]), 'capture_error')
        row['hierarchy'][0]['source']['sha256'] = '0' * 64
        self.assertEqual(status(), 'unresolved')

    def test_native_registry_and_nei_examples_have_separate_denominators(self):
        directory, _ = self.inventory_fixture()
        manifest = json.loads((directory / 'manifest.json').read_text())
        mod = manifest['pack']['mods'][0]
        name = 'net.bdew.gendustry.nei.ExtractorHandler'
        profile = (mod['id'], 'views', '')
        row = {'native_class': name, 'registration_key': 'extractor', 'hierarchy': [{'class': name,
            'source': {'status': 'jar', 'basis': 'unique_class_resource', 'file': mod['source'],
                       'sha256': mod['sha256'], 'owner_candidates': [mod]}}]}
        views, native = 'nei:' + name, 'gendustry:extractor'
        families = {key: {'canonical_records': count, 'handler_registration_keys': []}
                    for key, count in ((views, 25), (native, 3))}
        domains = {views: [{'records': 25, 'status': 'partial', 'details': {
            'handler': name, 'display_count': 25, 'failures': []}}],
            native: [{'records': 3, 'status': 'partial'}]}
        report = comparison._catalog_capture(row, profile, manifest, families, domains)
        self.assertEqual(report['status'], 'partially_covered_declarations')
        self.assertEqual([source['canonical_records'] for source in report['sources']], [25, 3])
        domains[native][0]['records'] = 4
        report = comparison._catalog_capture(row, profile, manifest, families, domains)
        self.assertEqual(report['status'], 'capture_error')
        families.pop(native)
        domains[native][0].update(records=0, status='partial')
        for details, expected in (({}, 'empty_native'), ({'source_status': 'unavailable'}, 'source_unavailable')):
            domains[native][0]['details'] = details
            report = comparison._catalog_capture(row, profile, manifest, families, domains)
            self.assertEqual(report['status'], expected)
            self.assertEqual(report['sources'][-1]['capture_status'], expected)

    def test_inventory_lists_unbound_families_and_empty_gt_maps_and_fuel_is_not_furnace(self):
        directory, reference = self.inventory_fixture()
        manifest_path = directory / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        processes = list(comparison._records(directory, 'processes.jsonl.gz', manifest['files']))
        processes.append(process('hidden', [], ['out'], family='other:hidden'))
        self.replace_records(directory, 'processes.jsonl.gz', processes, 'manifest.json')
        coverage = list(comparison._records(directory, 'coverage.jsonl.gz', manifest['files']))
        coverage.append({'id': 'empty', 'domain': 'gregtech.map:gt.recipe.empty', 'status': 'partial',
            'records': 0, 'reason': 'All registered entries captured', 'provenance': {}})
        self.replace_records(directory, 'coverage.jsonl.gz', coverage, 'manifest.json')
        path = reference / 'summary.json'
        summary = json.loads(path.read_text())
        summary['canonical_files'] = json.loads(manifest_path.read_text())['files']
        path.write_text(json.dumps(summary))
        rows = list(comparison._records(reference, 'handlers.jsonl.gz', summary['files']))
        owner = manifest['pack']['mods'][0]
        rows[2].update(native_class='codechicken.nei.recipe.FuelRecipeHandler', hierarchy=[{
            'class': 'codechicken.nei.recipe.FuelRecipeHandler', 'source': {'status': 'jar', 'basis': 'unique_class_resource',
                'file': owner['source'], 'sha256': owner['sha256'], 'owner_candidates': [owner]}}])
        self.replace_records(reference, 'handlers.jsonl.gz', rows, 'summary.json')
        report = comparison.inventory_coverage(directory, reference)
        families = {row['family']: row for row in report['canonical_sources']['families']}
        self.assertEqual(families['gregtech:gt.recipe.empty']['canonical_records'], 0)
        self.assertEqual(families['gregtech:gt.recipe.empty']['recipe_groups'], [])
        self.assertEqual(families['other:hidden']['handler_registration_keys'], [])
        self.assertEqual(report['handlers'][2]['capture']['status'], 'adapter_missing')
        self.assertEqual(report['handlers'][2]['capture']['sources'], [])
        self.assertIn('fuel', report['handlers'][2]['capture']['reason'].lower())
        rows[2]['hierarchy'][0]['source'].pop('basis')
        self.replace_records(reference, 'handlers.jsonl.gz', rows, 'summary.json')
        unproved = comparison.inventory_coverage(directory, reference)
        self.assertEqual(unproved['handlers'][2]['capture']['status'], 'unresolved')
        self.assertNotIn('profile', unproved['handlers'][2]['capture'])

    def test_inventory_cli_preserves_all_rows_in_json_and_markdown_and_rejects_recipe_mode(self):
        directory, reference = self.inventory_fixture()
        before = {path: path.read_bytes() for path in [directory / 'manifest.json', reference / 'summary.json']}
        expected = comparison.inventory_coverage(directory, reference)
        report, markdown = self.root / 'report.json', self.root / 'report.md'
        with redirect_stdout(StringIO()):
            code = comparison.main([str(directory), '--reference', str(reference), '--mode', 'coverage',
                '--report', str(report), '--markdown', str(markdown)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(report.read_text()), expected)
        self.assertTrue(all(row['registration_key'] in markdown.read_text() for row in expected['handlers']))
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        with self.assertRaisesRegex(comparison.ComparisonError, 'no recipe comparison views'):
            comparison.compare(directory, reference)
        with redirect_stderr(StringIO()):
            self.assertEqual(comparison.main([str(directory), '--reference', str(reference), '--mode', 'coverage',
                '--report', str(report), '--max-missing', '0']), 2)

    def test_inventory_gson_digest_preserves_order_nulls_unicode_and_disabled_html_escaping(self):
        directory, reference = self.inventory_fixture()
        manifest_path, summary_path = directory / 'manifest.json', reference / 'summary.json'
        manifest, summary = json.loads(manifest_path.read_text()), json.loads(summary_path.read_text())
        # This is the literal compact Gson representation, independent of Python's serializer.
        mods = ','.join('{"id":"' + mod['id'] + '","version":"' + mod['version'] + '","source":"'
            + mod['source'] + '","sha256":"' + mod['sha256'] + '"}' for mod in manifest['pack']['mods'])
        gson = '{"mods":[' + mods + '],"config_script_digests":[{"path":"config/caf\u00e9<a>=b&c\\u2028x\\u2029y","sha256":null}]}'
        pack = json.loads(gson)
        manifest['pack'] = pack
        summary.update(canonical_pack=pack, canonical_pack_sha256=hashlib.sha256(gson.encode('utf-8')).hexdigest())
        manifest_path.write_text(json.dumps(manifest))
        summary_path.write_text(json.dumps(summary))
        self.assertEqual(comparison.inventory_coverage(directory, reference)['binding']['canonical_pack_sha256'],
            summary['canonical_pack_sha256'])

    def test_inventory_alloy_union_is_partial_and_usage_aliases_retain_both_occurrences(self):
        directory, reference = self.inventory_fixture()
        manifest_path, summary_path = directory / 'manifest.json', reference / 'summary.json'
        manifest, summary = json.loads(manifest_path.read_text()), json.loads(summary_path.read_text())
        owner = dict(id='EnderIO', version='2.10.51', source='EnderIO.jar',
            sha256='527fafdf9add94ff74f47b9181ccd0cb77a6aa4ff09040b844a7fb91ca367c9b')
        manifest['pack']['mods'].append(owner)
        manifest_path.write_text(json.dumps(manifest))
        recipes = list(comparison._records(directory, 'processes.jsonl.gz', manifest['files']))
        recipes.append(process('alloy', [], ['out'], family='enderio:alloy_smelter', conditions={'fake': False, 'hidden': True}))
        self.replace_records(directory, 'processes.jsonl.gz', recipes, 'manifest.json')
        coverage = list(comparison._records(directory, 'coverage.jsonl.gz', manifest['files']))
        coverage += [{'id': domain, 'domain': domain, 'status': status, 'records': count, 'reason': 'Native bounded source', 'provenance': {}}
            for domain, status, count in [('enderio:alloy_smelter', 'partial', 1), ('enderio.alloy_vanilla_smelting', 'unsupported', 0)]]
        self.replace_records(directory, 'coverage.jsonl.gz', coverage, 'manifest.json')
        manifest = json.loads(manifest_path.read_text())
        summary.update(canonical_files=manifest['files'], canonical_pack=manifest['pack'],
            canonical_pack_sha256=comparison._pack_digest(manifest['pack']))
        summary_path.write_text(json.dumps(summary))
        rows = list(comparison._records(reference, 'handlers.jsonl.gz', summary['files']))
        name = 'crazypants.enderio.nei.AlloySmelterRecipeHandler'
        rows[2].update(native_class=name, hierarchy=[{'class': name, 'source': {'status': 'jar', 'basis': 'unique_class_resource', 'file': owner['source'],
            'sha256': owner['sha256'], 'owner_candidates': [owner]}}])
        rows.append(dict(rows[0], registration_key='h3', global_index=3, registration='serialUsageHandlers',
            registration_index=0, same_instance_as='h0'))
        self.replace_records(reference, 'handlers.jsonl.gz', rows, 'summary.json')
        summary = json.loads(summary_path.read_text())
        summary['counts']['handlers'] = 4
        summary['source_census']['mapped'] = 3
        summary['rosters']['serialUsageHandlers'] = 1
        summary_path.write_text(json.dumps(summary))
        report = comparison.inventory_coverage(directory, reference)
        self.assertEqual(report['handlers'][2]['capture']['status'], 'partially_covered_declarations')
        self.assertEqual(report['handlers'][3]['same_instance_as'], 'h0')
        self.assertEqual(report['handlers'][3]['registration'], 'serialUsageHandlers')
        self.assertEqual(report['handlers'][2]['accounting']['status'], 'not_performed')
        self.assertEqual(report['handlers'][2]['accounting']['captured_sources'][0]['native_flags']['hidden']['true'], 1)
        self.assertEqual(report['counts']['registrations'], 4)
        self.assertEqual(report['counts']['distinct_instances'], 2)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def replace_records(self, directory, name, records, manifest_name):
        path = directory / name
        with gzip.open(path, 'wt', encoding='utf-8') as stream:
            for record in records:
                stream.write(json.dumps(record) + '\n')
        manifest_path = directory / manifest_name
        manifest = json.loads(manifest_path.read_text())
        manifest['files'][name] = {'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'records': len(records)}
        if manifest.get('profile') == 'handler_inventory' and name == 'handlers.jsonl.gz':
            counts = {}
            for record in records:
                if record['native_class'] is not None:
                    counts[record['native_class']] = counts.get(record['native_class'], 0) + 1
                for entry in record['hierarchy']:
                    if entry['source'] not in manifest['native_files']:
                        manifest['native_files'].append(entry['source'])
            manifest['class_counts'] = counts
        manifest_path.write_text(json.dumps(manifest))
        if manifest_name == 'manifest.json' and (directory / 'nei-reference/presentation-context.json').exists():
            reference = directory / 'nei-reference'
            context_path = reference / 'presentation-context.json'
            context = json.loads(context_path.read_text())
            context['canonical_files'] = {name: manifest['files'][name] for name in ('resources.jsonl.gz', 'processes.jsonl.gz')}
            context_path.write_text(json.dumps(context))
            self.bind_context_pointer(reference)

    def bind_context_pointer(self, reference):
        summary_path = reference / 'summary.json'
        summary = json.loads(summary_path.read_text())
        summary['files']['presentation-context.json'] = {'sha256': hashlib.sha256((reference / 'presentation-context.json').read_bytes()).hexdigest()}
        summary_path.write_text(json.dumps(summary))

    def context(self, directory, reference, *, aliases=None, pools=None, complete=True, failures=None, projections=None, projection_version=2):
        manifest = json.loads((directory / 'manifest.json').read_text())
        metadata = {'schema_version': projection_version if projections is not None else 1, 'canonical_snapshot_id': manifest['snapshot_id'],
                    'canonical_pack': manifest['pack'],
                    'canonical_files': {name: manifest['files'][name] for name in ('resources.jsonl.gz', 'processes.jsonl.gz')},
                    'scope': {'gt_families': sorted(comparison.GT_FAMILIES), 'furnace_family': 'minecraft:smelting',
                              'alias_template_amount': 1},
                    'readiness': {'start': {}, 'end': {}}, 'complete': complete, 'failures': failures or [], 'files': {}}
        (reference / 'presentation-context.json').write_text(json.dumps(metadata))
        for name, records in [('gt-display-aliases.jsonl.gz', aliases or []), ('item-pools.jsonl.gz', pools or [])]:
            self.replace_records(reference, name, records, 'presentation-context.json')
        if projections is not None:
            metadata = json.loads((reference / 'presentation-context.json').read_text())
            metadata['item_projection'] = {'api': 'StackInfo.itemStackToNBT(stack,true)->NBTJson.toJsonObject',
                'template_item_amount': 1, 'classification': 'pinned_builtin_default_item_count',
                'serializer_classes': ['codechicken.nei.recipe.stackinfo.DefaultStackStringifyHandler',
                    'codechicken.nei.recipe.stackinfo.FluidDisplayStackStringifyHandler', 'codechicken.nei.recipe.stackinfo.GTFluidStackStringifyHandler']}
            if projection_version == 3:
                metadata['scope']['supplementary_families'] = ['botania:mana_infusion']
                metadata['item_projection']['api'] = 'StackInfo.stackStringifyHandlers.reverse.convertItemStackToNBT(stack,true)->NBTJson.toJsonObject'
                metadata['item_projection']['classification'] = 'selected_pinned_default_item_count'
            (reference / 'presentation-context.json').write_text(json.dumps(metadata))
            self.replace_records(reference, 'item-projections.jsonl.gz', projections, 'presentation-context.json')
        summary_path = reference / 'summary.json'
        summary = json.loads(summary_path.read_text())
        summary['files']['presentation-context.json'] = {'sha256': hashlib.sha256((reference / 'presentation-context.json').read_bytes()).hexdigest()}
        summary_path.write_text(json.dumps(summary))

    def typed(self, name, *, metadata=0, nbt=None, amount=1):
        return {'registry_name': name, 'metadata': metadata, 'nbt': nbt, 'amount': amount}

    def item_projection(self, name, *, nbt=None, native_tag=None, metadata=0):
        stack = {'strId': name, 'Damage': metadata, 'Count': 1}
        if native_tag is not None:
            stack['tag'] = native_tag
        return {'registry_name': name, 'metadata': metadata, 'nbt': nbt, 'status': 'ok', 'native_stack': stack,
                'serializer_class': 'codechicken.nei.recipe.stackinfo.DefaultStackStringifyHandler', 'count_semantics': 'item_stack_size', 'failure': None}

    def native_item_capture(self):
        charge = {'type': 'compound', 'value': {'charge': {'type': 'double', 'value': 10000000}}}
        directory, reference = self.capture(resources=[resource('in', registry_name='test:input', nbt=charge), resource('alt'), resource('out', registry_name='test:output')])
        canonical = self.read_records(directory, 'processes.jsonl.gz')[0]
        canonical['outputs'][0]['amount'] = 30
        self.replace_records(directory, 'processes.jsonl.gz', [canonical], 'manifest.json')
        view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        view['ingredients'][0]['alternatives'][0]['native_stack']['tag'] = {'charge': '1.0E7D'}
        view['other_stacks'][0]['real_stack_size'] = 30
        view['other_stacks'][0]['alternatives'][0]['native_stack']['Count'] = 30
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        aliases = self.read_records(reference, 'gt-display-aliases.jsonl.gz')
        projections = [self.item_projection('test:input', nbt=charge, native_tag={'charge': '1.0E7D'}), self.item_projection('test:output')]
        self.context(directory, reference, aliases=aliases, projections=projections)
        return directory, reference, aliases, projections

    def lossless_views(self, directory, reference, facts):
        views = self.read_records(reference, 'handler-views.jsonl.gz')
        for view in views:
            positioned = view['ingredients'] + view['other_stacks'] + ([view['result']] if view['result'] else [])
            for stack, item in zip((alternative for value in positioned for alternative in value['alternatives']), facts):
                stack.update(item_facts=item, item_facts_failure=None, serializer_class='codechicken.nei.recipe.stackinfo.DefaultStackStringifyHandler',
                             count_semantics='item_stack_size')
        self.replace_records(reference, 'handler-views.jsonl.gz', views, 'summary.json')
        path = reference / 'summary.json'
        summary = json.loads(path.read_text())
        summary.update(schema_version=2, failed_item_facts=0, handler_item_facts={
            'version': 1, 'stage': 'before_native_serialization', 'identity': 'registry_metadata_typed_nbt',
            'quantity': 'positioned_item_stack_size', 'native_input': 'detached_positioned_copy',
            'native_api': 'StackInfo.stackStringifyHandlers.reverse.convertItemStackToNBT(stack,true)->NBTJson.toJsonObject',
            'count_classification': 'selected_default_at_observed_quantity'})
        path.write_text(json.dumps(summary))

    def test_lossless_view_facts_distinguish_null_and_empty_tags_and_compare_native_payload(self):
        directory, reference = self.capture()
        empty = {'type': 'compound', 'value': {}}
        resources = self.read_records(directory, 'resources.jsonl.gz')
        resources.append(resource('empty', registry_name='test:input', nbt=empty))
        self.replace_records(directory, 'resources.jsonl.gz', resources, 'manifest.json')
        aliases = self.read_records(reference, 'gt-display-aliases.jsonl.gz')
        aliases.append({'resource_id': 'empty', 'status': 'ok', 'alternatives': [self.typed('test:input', nbt=empty)], 'failure': None})
        self.context(directory, reference, aliases=aliases, projection_version=3, projections=[
            self.item_projection('test:input'), self.item_projection('test:input', nbt=empty), self.item_projection('test:output')])
        self.lossless_views(directory, reference, [self.typed('test:input', amount=2), self.typed('test:output')])
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 1)
        view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        view['ingredients'][0]['alternatives'][0]['item_facts']['nbt'] = empty
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 0)
        self.assertEqual(report['counts']['differences'], 1)
        canonical = self.read_records(directory, 'processes.jsonl.gz')[0]
        canonical['inputs'][0]['choices'][0]['resource_id'] = 'empty'
        self.replace_records(directory, 'processes.jsonl.gz', [canonical], 'manifest.json')
        self.assertEqual(comparison.compare(directory, reference)['counts']['matched'], 1)
        view['ingredients'][0]['alternatives'][0]['native_stack']['tag'] = {'unexpected': 1}
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        self.assertEqual(comparison.compare(directory, reference)['counts']['differences'], 1)

    def test_lossless_double_and_display_quantity_keep_native_amounts_and_real_size(self):
        directory, reference, aliases, projections = self.native_item_capture()
        self.context(directory, reference, aliases=aliases, projections=projections, projection_version=3)
        charge = projections[0]['nbt']
        self.lossless_views(directory, reference, [self.typed('test:input', nbt=charge, amount=2), self.typed('test:output', amount=30)])
        self.assertEqual(comparison.compare(directory, reference)['counts']['matched'], 1)
        canonical = self.read_records(directory, 'processes.jsonl.gz')[0]
        canonical['inputs'][0]['choices'][0].update(amount=7, native_amount=7)
        self.replace_records(directory, 'processes.jsonl.gz', [canonical], 'manifest.json')
        view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        view['displayed_fields']['render_real_stack_sizes'] = False
        view['ingredients'][0]['real_stack_size'] = 7
        for positioned in view['ingredients'] + view['other_stacks']:
            positioned['alternatives'][0]['native_stack']['Count'] = 1
            positioned['alternatives'][0]['item_facts']['amount'] = 1
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        self.assertEqual(comparison.compare(directory, reference)['counts']['matched'], 1)
        view['ingredients'][0]['real_stack_size'] = 1
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        self.assertEqual(comparison.compare(directory, reference)['counts']['differences'], 1)

    def test_lossless_fact_failures_and_custom_quantity_changes_are_not_promoted(self):
        directory, reference, aliases, projections = self.native_item_capture()
        self.context(directory, reference, aliases=aliases, projections=projections, projection_version=3)
        self.lossless_views(directory, reference, [self.typed('test:input', nbt=projections[0]['nbt'], amount=2), self.typed('test:output', amount=30)])
        original = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        for case in ('failed_facts', 'custom', 'quantity_change'):
            with self.subTest(case=case):
                view = json.loads(json.dumps(original))
                alternative = view['ingredients'][0]['alternatives'][0]
                if case == 'failed_facts':
                    alternative.update(item_facts=None, item_facts_failure={'message': 'facts failed'})
                elif case == 'custom':
                    alternative.update(serializer_class='custom.Writer', count_semantics='unknown')
                else:
                    alternative['native_stack']['Count'] = 99
                self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
                report = comparison.compare(directory, reference)
                self.assertEqual(report['counts']['matched'], 0)
                self.assertGreater(report['counts']['unsupported'], 0)
                self.assertEqual(report['counts']['missing_canonical'], 0)
                self.assertEqual(report['counts']['missing_nei'], 0)
                if case == 'failed_facts':
                    self.assertEqual(report['capture_failures'], 1)

    def test_lossless_reference_capability_is_required_and_old_references_remain_ambiguous(self):
        directory, reference = self.capture()
        empty = {'type': 'compound', 'value': {}}
        projections = [self.item_projection('test:input'), self.item_projection('test:input', nbt=empty), self.item_projection('test:output')]
        aliases = self.read_records(reference, 'gt-display-aliases.jsonl.gz')
        self.context(directory, reference, aliases=aliases, projections=projections, projection_version=3)
        self.assertEqual(comparison.compare(directory, reference)['counts']['matched'], 0)
        self.lossless_views(directory, reference, [self.typed('test:input', amount=2), self.typed('test:output')])
        self.assertEqual(comparison.compare(directory, reference)['counts']['matched'], 1)
        path = reference / 'summary.json'
        summary = json.loads(path.read_text())
        summary['handler_item_facts'].pop('native_input')
        path.write_text(json.dumps(summary))
        with self.assertRaisesRegex(comparison.ComparisonError, 'capability'):
            comparison.compare(directory, reference)

    def test_lossless_fluid_wrapper_uses_native_volume_and_rejects_custom_writer(self):
        directory, reference = self.capture()
        resources = self.read_records(directory, 'resources.jsonl.gz')
        resources[0].update(kind='fluid', registry_name='water', metadata=None)
        self.replace_records(directory, 'resources.jsonl.gz', resources, 'manifest.json')
        canonical = self.read_records(directory, 'processes.jsonl.gz')[0]
        canonical['inputs'][0]['choices'] = [dict(choice('in', amount=1000), native_amount=1000)]
        self.replace_records(directory, 'processes.jsonl.gz', [canonical], 'manifest.json')
        self.context(directory, reference, projections=[self.item_projection('test:output')], projection_version=3)
        view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        view['ingredients'][0]['alternatives'][0]['native_stack'] = {'neiFluidName': 'water', 'Count': '1000L'}
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        self.lossless_views(directory, reference, [self.typed('nei:fluid_display', amount=1), self.typed('test:output')])
        view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        alternative = view['ingredients'][0]['alternatives'][0]
        alternative.update(serializer_class='codechicken.nei.recipe.stackinfo.FluidDisplayStackStringifyHandler', count_semantics='native_conversion')
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        self.assertEqual(comparison.compare(directory, reference)['counts']['matched'], 1)
        alternative['serializer_class'] = 'custom.FluidWriter'
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 0)
        self.assertGreater(report['counts']['unsupported'], 0)

    def test_native_item_projection_compares_lapotron_double_and_preserves_thirty_outputs(self):
        directory, reference, _, _ = self.native_item_capture()
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 1)
        self.assertEqual(report['counts']['differences'], 0)
        self.assertEqual(report['counts']['unsupported'], 0)

    def test_native_projection_double_string_collision_remains_ambiguous(self):
        directory, reference, aliases, projections = self.native_item_capture()
        string_tag = {'type': 'compound', 'value': {'charge': {'type': 'string', 'value': '1.0E7D'}}}
        projections.append(self.item_projection('test:input', nbt=string_tag, native_tag={'charge': '1.0E7D'}))
        self.context(directory, reference, aliases=aliases, projections=projections)
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 0)
        self.assertGreater(report['ambiguous_resource_projections'], 0)
        self.assertTrue(any('Ambiguous identity' in reason for reason in report['unsupported_reasons']))

    def test_missing_failed_and_converted_native_projections_stay_unsupported(self):
        directory, reference, aliases, originals = self.native_item_capture()
        cases = []
        cases.append(('missing', originals[1:], True))
        failed = dict(originals[0], status='failed', native_stack=None, serializer_class=None, count_semantics='unknown', failure={'message': 'native serializer failed'})
        cases.append(('failed', [failed, originals[1]], False))
        unknown = dict(originals[0], serializer_class=None, count_semantics='unknown')
        cases.append(('unknown_count', [unknown, originals[1]], True))
        converted = dict(originals[0], serializer_class=None, count_semantics='native_conversion', native_stack={'neiFluidName': 'water', 'Count': '1000L'})
        cases.append(('fluid_conversion', [converted, originals[1]], True))
        original_view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        for name, projections, complete in cases:
            with self.subTest(name=name):
                view = json.loads(json.dumps(original_view))
                if name == 'fluid_conversion':
                    view['ingredients'][0]['alternatives'][0]['native_stack'] = converted['native_stack']
                self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
                self.context(directory, reference, aliases=aliases, projections=projections, complete=complete)
                report = comparison.compare(directory, reference)
                self.assertEqual(report['counts']['matched'], 0)
                self.assertGreater(report['counts']['unsupported'], 0)
                self.assertEqual(report['counts']['missing_canonical'], 0)

    def test_native_projection_registry_classification_and_stream_integrity_are_required(self):
        directory, reference, aliases, projections = self.native_item_capture()
        context_path = reference / 'presentation-context.json'
        original = json.loads(context_path.read_text())
        for field, value in (('canonical_snapshot_id', 'other'), ('canonical_pack', {}), ('canonical_files', {})):
            with self.subTest(field=field):
                context_path.write_text(json.dumps(dict(original, **{field: value})))
                self.bind_context_pointer(reference)
                with self.assertRaises(comparison.ComparisonError):
                    comparison.compare(directory, reference)
        context_path.write_text(json.dumps(original))
        self.bind_context_pointer(reference)
        stream = reference / 'item-projections.jsonl.gz'
        captured = stream.read_bytes()
        stream.write_bytes(b'changed')
        with self.assertRaisesRegex(comparison.ComparisonError, 'checksum'):
            comparison.compare(directory, reference)
        stream.write_bytes(captured)
        metadata = json.loads(json.dumps(original))
        metadata['files']['item-projections.jsonl.gz']['records'] += 1
        context_path.write_text(json.dumps(metadata))
        self.bind_context_pointer(reference)
        with self.assertRaisesRegex(comparison.ComparisonError, 'record count'):
            comparison.compare(directory, reference)
        self.context(directory, reference, aliases=aliases, projections=projections + [projections[0]])
        with self.assertRaisesRegex(comparison.ComparisonError, 'duplicate typed identity'):
            comparison.compare(directory, reference)
        self.context(directory, reference, aliases=aliases, projections=projections)
        metadata = json.loads(context_path.read_text())
        metadata['item_projection']['serializer_classes'].append('unknown.CustomSerializer')
        context_path.write_text(json.dumps(metadata))
        self.bind_context_pointer(reference)
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 0)
        self.assertGreater(report['counts']['unsupported'], 0)

    def test_historical_version_one_does_not_guess_java_float_projection(self):
        directory, reference, aliases, _ = self.native_item_capture()
        self.context(directory, reference, aliases=aliases)
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 0)
        self.assertTrue(any('floating-point Java formatting' in reason for reason in report['unsupported_reasons']))

    def test_historical_four_map_scope_remains_bounded_when_solidifier_views_exist(self):
        directory, reference = self.capture()
        context_path = reference / 'presentation-context.json'
        metadata = json.loads(context_path.read_text())
        metadata['scope']['gt_families'] = ['gregtech:gt.recipe.alloysmelter', 'gregtech:gt.recipe.metalbender',
                                          'gregtech:gt.recipe.macerator', 'gregtech:gt.recipe.orewasher']
        context_path.write_text(json.dumps(metadata))
        self.bind_context_pointer(reference)
        handler = self.read_records(reference, 'handlers.jsonl.gz')[0]
        extra = dict(handler, handler_key='solidifier', gt_recipe_map_id='gregtech:gt.recipe.fluidsolidifier')
        self.replace_records(reference, 'handlers.jsonl.gz', [handler, extra], 'summary.json')
        view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        self.replace_records(reference, 'handler-views.jsonl.gz', [view, dict(view, handler_key='solidifier')], 'summary.json')
        signature = self.read_records(reference, 'signatures.jsonl.gz')[0]
        self.replace_records(reference, 'signatures.jsonl.gz', [signature, dict(signature, handler_key='solidifier')], 'summary.json')
        summary_path = reference / 'summary.json'
        summary = json.loads(summary_path.read_text())
        summary['counts'] = {'handlers': 2, 'signatures': 2, 'handler_views': 2}
        summary_path.write_text(json.dumps(summary))
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 1)
        self.assertEqual(report['counts']['missing_canonical'], 0)
        self.assertEqual(report['counts']['differences'], 0)
        self.assertFalse(any(profile[0] == 'gregtech:gt.recipe.fluidsolidifier' for profile in report['mapped_profiles']))
        self.assertTrue(any('captured' in reason and 'scope' in reason for reason in report['unsupported_reasons']))
        metadata['scope']['gt_families'].append('gregtech:gt.recipe.unknown')
        context_path.write_text(json.dumps(metadata))
        self.bind_context_pointer(reference)
        with self.assertRaisesRegex(comparison.ComparisonError, 'scope'):
            comparison.compare(directory, reference)

    def test_selected_default_serializer_is_supported_in_schema_three_with_actual_five_class_registry(self):
        directory, reference, aliases, projections = self.native_item_capture()
        self.context(directory, reference, aliases=aliases, projections=projections, projection_version=3)
        context_path = reference / 'presentation-context.json'
        metadata = json.loads(context_path.read_text())
        metadata['item_projection']['serializer_classes'].extend([
            'com.gtnewhorizons.aspectrecipeindex.nei.TCAspectStringifyHandler', 'codechicken.enderstorage.internal.StorageStackStringifyHandler'])
        context_path.write_text(json.dumps(metadata))
        self.bind_context_pointer(reference)
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 1)
        self.assertEqual(report['counts']['unsupported'], 0)
        metadata['schema_version'] = 2
        metadata['item_projection']['api'] = 'StackInfo.itemStackToNBT(stack,true)->NBTJson.toJsonObject'
        metadata['item_projection']['classification'] = 'pinned_builtin_default_item_count'
        context_path.write_text(json.dumps(metadata))
        self.bind_context_pointer(reference)
        self.assertEqual(comparison.compare(directory, reference)['counts']['matched'], 0)

    def test_schema_three_custom_and_fluid_winners_are_not_promoted_to_ordinary_items(self):
        directory, reference, aliases, original = self.native_item_capture()
        custom_class = 'com.gtnewhorizons.aspectrecipeindex.nei.TCAspectStringifyHandler'
        for conversion in (False, True):
            with self.subTest(conversion=conversion):
                record = dict(original[0], serializer_class=custom_class,
                              count_semantics='native_conversion' if conversion else 'unknown')
                view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
                if conversion:
                    record['native_stack'] = {'neiFluidName': 'water', 'Count': '1000L'}
                    view['ingredients'][0]['alternatives'][0]['native_stack'] = record['native_stack']
                else:
                    view['ingredients'][0]['alternatives'][0]['native_stack'] = dict(record['native_stack'], Count=2)
                self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
                self.context(directory, reference, aliases=aliases, projections=[record, original[1]], projection_version=3)
                path = reference / 'presentation-context.json'
                metadata = json.loads(path.read_text())
                metadata['item_projection']['serializer_classes'].append(custom_class)
                path.write_text(json.dumps(metadata))
                self.bind_context_pointer(reference)
                report = comparison.compare(directory, reference)
                self.assertEqual(report['counts']['matched'], 0)
                self.assertGreater(report['counts']['unsupported'], 0)
                self.assertEqual(report['counts']['missing_canonical'], 0)

    def test_schema_three_supplementary_scope_does_not_map_generic_botania_handlers(self):
        directory, reference, aliases, projections = self.native_item_capture()
        self.context(directory, reference, aliases=aliases, projections=projections, projection_version=3)
        handlers = self.read_records(reference, 'handlers.jsonl.gz')
        handlers.append(dict(handlers[0], handler_key='botania', native_class='test.BotaniaHandler', gt_recipe_map_id=None))
        self.replace_records(reference, 'handlers.jsonl.gz', handlers, 'summary.json')
        views = self.read_records(reference, 'handler-views.jsonl.gz')
        views.append(dict(views[0], handler_key='botania'))
        self.replace_records(reference, 'handler-views.jsonl.gz', views, 'summary.json')
        signatures = self.read_records(reference, 'signatures.jsonl.gz')
        signatures.append(dict(signatures[0], handler_key='botania'))
        self.replace_records(reference, 'signatures.jsonl.gz', signatures, 'summary.json')
        path = reference / 'summary.json'
        metadata = json.loads(path.read_text())
        metadata['counts'] = {'handlers': 2, 'handler_views': 2, 'signatures': 2}
        path.write_text(json.dumps(metadata))
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 1)
        self.assertEqual(report['counts']['missing_canonical'], 0)
        self.assertFalse(any(profile[0].startswith('botania:') for profile in report['mapped_profiles']))
        context_path = reference / 'presentation-context.json'
        metadata = json.loads(context_path.read_text())
        metadata['scope']['supplementary_families'] = ['botania:unknown']
        context_path.write_text(json.dumps(metadata))
        self.bind_context_pointer(reference)
        with self.assertRaisesRegex(comparison.ComparisonError, 'supplementary'):
            comparison.compare(directory, reference)

    def read_records(self, directory, name):
        with gzip.open(directory / name, 'rt', encoding='utf-8') as stream:
            return [json.loads(line) for line in stream]

    def still_capture(self):
        fluids = [dict(resource(id, registry_name=name), kind='fluid', metadata=None)
                  for id, name in [('in', 'biomass'), ('out', 'bioethanol')]]
        templates = [dict(registry_name=value['registry_name'], amount=amount, nbt=None,
                          native_fluid_class='net.minecraftforge.fluids.Fluid', status='registered', resource_id=value['id'])
                     for value, amount in zip(fluids, (10, 3))]
        canonical = process('still', [], ['out'], family='forestry:still', executable=None, conditions={
            'native_class': 'forestry.factory.recipes.StillRecipe', 'native_version': '4.11.39',
            'declaration_status': 'captured_exact_native_class', 'native_input_template': templates[0],
            'native_output_template': templates[1], 'native_cycles_per_unit': 100,
            'dynamic_inputs': 'unresolved', 'dynamic_output': 'unresolved'})
        canonical['outputs'][0].update(amount=3, chance=None)
        directory = snapshot(self.root / 'snapshot', resources=fluids, processes=[canonical])
        manifest_path = directory / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        manifest['pack'] = {'mods': [
            {'id': 'Forestry', 'version': '4.11.39', 'sha256': 'f3cacea1f523a5b94bf3f7bcc811c49dd5224d5024ac3d98fb6ac3b26a51547f'},
            {'id': 'NotEnoughItems', 'version': '2.8.160-GTNH', 'sha256': '723984da9883980f1b13a71e3e500ed52ea3c059141ef931078a8ea511a1ae17'},
            {'id': 'gregtech', 'version': '5.09.54.225', 'sha256': '5bd8e63070cf1f70785111e5329c58dcc3afaef38c413755958c633bae0b2337'}]}
        manifest_path.write_text(json.dumps(manifest))
        handler_class = 'forestry.factory.recipes.nei.NEIHandlerStill'
        cached = handler_class + '$CachedStillRecipe'
        handler = {'handler_key': 'h0', 'native_class': handler_class, 'queried_native_class': handler_class,
                   'handler_id': handler_class, 'native_recipe_id': 'forestry.still', 'handler_name': 'Still',
                   'gt_recipe_map_id': None, 'enumeration_status': 'ok', 'recipe_count': 1, 'failure': None}
        tanks = [{'ordinal': index, 'native_class': 'forestry.core.recipes.nei.PositionedFluidTank',
                  'position': {'x': x, 'y': 4, 'width': 16, 'height': 58}, 'show_amount': True, 'per_tick': False,
                  'alternatives': [{'ordinal': 0, 'native_class': 'net.minecraftforge.fluids.FluidTank', 'capacity': 10000,
                                    'fluid': {key: value[key] for key in ('registry_name', 'amount', 'nbt')}}]}
                 for index, (x, value) in enumerate(zip((30, 120), templates))]
        view = {'handler_key': 'h0', 'recipe_index': 0, 'ingredients': [], 'other_stacks': [], 'result': None,
                'failure': None, 'forestry_still_tanks': {'status': 'captured', 'quantity_scope': 'unscaled_per_unit_templates',
                    'cached_recipe_class': cached, 'getter_declaring_class': cached, 'source_api': cached + '.getFluidTanks',
                    'reason': None, 'failure': None, 'tanks': tanks}}
        reference = directory / 'nei-reference'
        reference.mkdir()
        summary = {'schema_version': 3, 'profile': 'forestry_still', 'view_projection': 'forestry_still_fluid_tanks_v1',
                   'signature_projection': 'not_applicable_fluid_tank_profile', 'canonical_snapshot_id': manifest['snapshot_id'],
                   'canonical_pack': manifest['pack'], 'canonical_files': manifest['files'], 'files': {},
                   'counts': {'handlers': 1, 'signatures': 0, 'handler_views': 1}, 'complete': True,
                   'selection': {'selected_handlers': 1, 'excluded_handlers': 17, 'failure': None},
                   'tank_observations': {'captured': 1, 'unsupported': 0, 'failed': 0},
                   'item_presentation_context': {'status': 'not_applicable', 'reason': 'fluid_only_profile'},
                   'failed_handlers': 0, 'failed_signatures': 0, 'failed_views': 0, 'failed_stacks': 0}
        (reference / 'summary.json').write_text(json.dumps(summary))
        for name, records in [('handlers.jsonl.gz', [handler]), ('handler-views.jsonl.gz', [view]), ('signatures.jsonl.gz', [])]:
            self.replace_records(reference, name, records, 'summary.json')
        return directory, reference

    def test_still_profile_compares_unscaled_typed_tanks_without_item_context(self):
        directory, reference = self.still_capture()
        report = comparison.compare(directory, reference, profile='forestry_still')
        self.assertEqual(report['counts']['matched'], 1)
        self.assertEqual(report['counts']['unsupported'], 0)
        self.assertTrue(report['reference_complete'])
        self.assertEqual(report['profile'], 'forestry_still')
        self.assertEqual(report['presentation_context'], {'available': False, 'complete': None, 'failure_count': 0,
                                                          'status': 'not_applicable', 'reason': 'fluid_only_profile'})
        self.assertEqual(report['native_signatures']['records'], 0)
        self.assertEqual(comparison.main([str(directory), '--profile', 'forestry_still', '--report', str(self.root / 'report.json')]), 0)
        with self.assertRaises(comparison.ComparisonError):
            comparison.compare(directory, reference)

    def test_still_template_amount_and_typed_identity_disagreements_are_not_equal(self):
        base = self.root
        for case in ('input_amount', 'output_amount', 'typed_nbt', 'reversed_fluids'):
            with self.subTest(case=case):
                self.root = base / case
                directory, reference = self.still_capture()
                view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
                fluids = [tank['alternatives'][0]['fluid'] for tank in view['forestry_still_tanks']['tanks']]
                if case == 'input_amount':
                    fluids[0]['amount'] = 1000
                elif case == 'output_amount':
                    fluids[1]['amount'] = 300
                elif case == 'typed_nbt':
                    fluids[0]['nbt'] = {'type': 'compound', 'value': {'v': {'type': 'byte', 'value': 1}}}
                else:
                    fluids[0].update(registry_name='bioethanol', amount=3)
                    fluids[1].update(registry_name='biomass', amount=10)
                self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
                report = comparison.compare(directory, reference, profile='forestry_still')
                self.assertEqual(report['counts']['matched'], 0)
                self.assertGreater(report['counts']['differences'] + report['counts']['missing_canonical'], 0)
                if case != 'reversed_fluids':
                    self.assertEqual(report['counts']['differences'], 1)

    def test_still_typed_nbt_preserves_long_empty_list_and_numeric_tag_types(self):
        directory, reference = self.still_capture()
        tag = {'type': 'compound', 'value': {'long': {'type': 'long', 'value': '9223372036854775807'},
                                           'list': {'type': 'list', 'element_type_id': 1, 'value': []},
                                           'number': {'type': 'byte', 'value': 1}}}
        resources = self.read_records(directory, 'resources.jsonl.gz')
        resources[0]['nbt'] = tag
        canonical = self.read_records(directory, 'processes.jsonl.gz')[0]
        canonical['conditions']['native_input_template']['nbt'] = tag
        view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        view['forestry_still_tanks']['tanks'][0]['alternatives'][0]['fluid']['nbt'] = tag
        self.replace_records(directory, 'resources.jsonl.gz', resources, 'manifest.json')
        self.replace_records(directory, 'processes.jsonl.gz', [canonical], 'manifest.json')
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        summary_path = reference / 'summary.json'
        summary = json.loads(summary_path.read_text())
        summary['canonical_files'] = json.loads((directory / 'manifest.json').read_text())['files']
        summary_path.write_text(json.dumps(summary))
        self.assertEqual(comparison.compare(directory, reference, profile='forestry_still')['counts']['matched'], 1)
        view['forestry_still_tanks']['tanks'][0]['alternatives'][0]['fluid']['nbt']['value']['number']['type'] = 'int'
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        self.assertEqual(comparison.compare(directory, reference, profile='forestry_still')['counts']['differences'], 1)

    def test_still_unverified_tank_shapes_and_capabilities_cannot_pass(self):
        base = self.root
        for case in ('tankless', 'coordinates', 'tank_order', 'tank_class', 'capacity', 'alternatives', 'show_amount',
                     'per_tick', 'cached_class', 'getter', 'ordinary_items', 'null_amount', 'malformed_nbt'):
            with self.subTest(case=case):
                self.root = base / case
                directory, reference = self.still_capture()
                view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
                facts = view['forestry_still_tanks']
                tank = facts['tanks'][0]
                if case == 'tankless':
                    facts['tanks'] = []
                elif case == 'coordinates':
                    tank['position']['x'] = 120
                elif case == 'tank_order':
                    facts['tanks'].reverse()
                elif case == 'tank_class':
                    tank['native_class'] = 'custom.PositionedFluidTank'
                elif case == 'capacity':
                    tank['alternatives'][0]['capacity'] = 1000
                elif case == 'alternatives':
                    tank['alternatives'].append(dict(tank['alternatives'][0], ordinal=1))
                elif case == 'show_amount':
                    tank['show_amount'] = False
                elif case == 'per_tick':
                    tank['per_tick'] = True
                elif case == 'cached_class':
                    facts['cached_recipe_class'] += '$Custom'
                elif case == 'getter':
                    facts['getter_declaring_class'] = 'custom.Parent'
                elif case == 'ordinary_items':
                    view['ingredients'] = [{'alternatives': []}]
                elif case == 'null_amount':
                    tank['alternatives'][0]['fluid']['amount'] = None
                else:
                    tank['alternatives'][0]['fluid']['nbt'] = {'type': 'byte', 'value': '1'}
                self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
                report = comparison.compare(directory, reference, profile='forestry_still')
                self.assertEqual(report['counts']['matched'], 0)
                self.assertGreater(report['counts']['unsupported'], 0)
                self.assertFalse(report['reference_complete'])

    def test_still_canonical_templates_require_exact_registered_resource_links(self):
        base = self.root
        for case in ('wrong_resource', 'unregistered', 'wrong_class', 'unknown_amount'):
            with self.subTest(case=case):
                self.root = base / case
                directory, reference = self.still_capture()
                canonical = self.read_records(directory, 'processes.jsonl.gz')[0]
                template = canonical['conditions']['native_input_template']
                if case == 'wrong_resource':
                    template['resource_id'] = 'out'
                elif case == 'unregistered':
                    template['status'] = 'unregistered'
                elif case == 'wrong_class':
                    canonical['conditions']['native_class'] += '$Custom'
                else:
                    template['amount'] = None
                self.replace_records(directory, 'processes.jsonl.gz', [canonical], 'manifest.json')
                summary_path = reference / 'summary.json'
                summary = json.loads(summary_path.read_text())
                summary['canonical_files'] = json.loads((directory / 'manifest.json').read_text())['files']
                summary_path.write_text(json.dumps(summary))
                report = comparison.compare(directory, reference, profile='forestry_still')
                self.assertEqual(report['counts']['matched'], 0)
                self.assertGreater(report['counts']['unsupported'], 0)
                self.assertFalse(report['reference_complete'])

    def test_still_reference_binding_and_profile_are_explicit(self):
        base = self.root
        for case in ('forestry_hash', 'nei_version', 'snapshot', 'files', 'schema', 'capability', 'item_context', 'signatures'):
            with self.subTest(case=case):
                self.root = base / case
                directory, reference = self.still_capture()
                summary_path = reference / 'summary.json'
                summary = json.loads(summary_path.read_text())
                if case in ('forestry_hash', 'nei_version'):
                    manifest_path = directory / 'manifest.json'
                    manifest = json.loads(manifest_path.read_text())
                    if case == 'forestry_hash':
                        manifest['pack']['mods'][0]['sha256'] = '0' * 64
                    else:
                        manifest['pack']['mods'][1]['version'] = '2.8.159-GTNH'
                    manifest_path.write_text(json.dumps(manifest))
                elif case == 'snapshot':
                    summary['canonical_snapshot_id'] = 'other'
                elif case == 'files':
                    summary['canonical_files'].pop('coverage.jsonl.gz')
                elif case == 'schema':
                    summary['schema_version'] = 2
                elif case == 'capability':
                    summary['view_projection'] = 'tankless'
                elif case == 'item_context':
                    summary['handler_item_facts'] = comparison.HANDLER_ITEM_FACTS
                else:
                    self.replace_records(reference, 'signatures.jsonl.gz', [{'handler_key': 'h0', 'recipe_index': 0,
                        'projection': 'native_recipe_id_api', 'signature': {}, 'failure': None}], 'summary.json')
                    summary = json.loads(summary_path.read_text())
                summary_path.write_text(json.dumps(summary))
                with self.assertRaises(comparison.ComparisonError):
                    comparison.compare(directory, reference, profile='forestry_still')
        self.root = base / 'default_pin'
        directory, reference = self.capture()
        manifest_path = directory / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        manifest['pack']['mods'][1]['version'] = '5.09.54.225'
        manifest_path.write_text(json.dumps(manifest))
        summary_path = reference / 'summary.json'
        summary = json.loads(summary_path.read_text())
        summary['canonical_pack'] = manifest['pack']
        summary_path.write_text(json.dumps(summary))
        context_path = reference / 'presentation-context.json'
        context = json.loads(context_path.read_text())
        context['canonical_pack'] = manifest['pack']
        context_path.write_text(json.dumps(context))
        summary['files']['presentation-context.json']['sha256'] = hashlib.sha256(context_path.read_bytes()).hexdigest()
        summary_path.write_text(json.dumps(summary))
        self.assertEqual(comparison.compare(directory, reference)['counts']['matched'], 1)

    def test_still_current_versions_keep_exact_class_and_templates(self):
        directory, reference = self.still_capture()
        manifest_path = directory / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        for index, mod in enumerate(manifest['pack']['mods']):
            mod.update(version='next-daily-dev', sha256=str(index + 1) * 64)
        manifest_path.write_text(json.dumps(manifest))
        processes = self.read_records(directory, 'processes.jsonl.gz')
        for record in processes:
            record['conditions']['native_version'] = 'next-daily-dev'
        self.replace_records(directory, 'processes.jsonl.gz', processes, 'manifest.json')
        manifest = json.loads(manifest_path.read_text())
        summary_path = reference / 'summary.json'
        summary = json.loads(summary_path.read_text())
        summary.update(canonical_pack=manifest['pack'], canonical_files=manifest['files'])
        summary_path.write_text(json.dumps(summary))
        result = comparison.compare(directory, reference, profile='forestry_still')
        self.assertGreater(result['counts']['matched'], 0)
        self.assertEqual(result['counts']['unsupported'], 0)
        processes[0]['conditions']['native_class'] += 'Custom'
        self.replace_records(directory, 'processes.jsonl.gz', processes, 'manifest.json')
        summary['canonical_files'] = json.loads(manifest_path.read_text())['files']
        summary_path.write_text(json.dumps(summary))
        self.assertGreater(comparison.compare(directory, reference, profile='forestry_still')['counts']['unsupported'], 0)

    def test_still_incomplete_catalogs_remain_incomplete_even_with_complete_claim(self):
        base = self.root
        for case in ('missing', 'empty', 'duplicate', 'unsupported', 'failed', 'recipe_count', 'selection_failure'):
            with self.subTest(case=case):
                self.root = base / case
                directory, reference = self.still_capture()
                handlers = self.read_records(reference, 'handlers.jsonl.gz')
                views = self.read_records(reference, 'handler-views.jsonl.gz')
                summary_path = reference / 'summary.json'
                summary = json.loads(summary_path.read_text())
                if case == 'missing':
                    handlers, views = [], []
                    summary['selection']['selected_handlers'] = 0
                elif case == 'empty':
                    handlers[0].update(recipe_count=0, enumeration_status='empty')
                    views = []
                elif case == 'duplicate':
                    handlers.append(dict(handlers[0], handler_key='h1'))
                    views.append(dict(views[0], handler_key='h1'))
                    summary['selection']['selected_handlers'] = 2
                elif case in ('unsupported', 'failed'):
                    views[0]['forestry_still_tanks'].update(status=case, reason='native_shape_not_supported')
                    if case == 'failed':
                        views[0]['forestry_still_tanks']['failure'] = {'phase': 'forestry_still_tanks', 'class': 'Exception', 'message': 'getter failed'}
                        summary['failed_views'] = 1
                elif case == 'recipe_count':
                    handlers[0]['recipe_count'] = 2
                else:
                    summary['selection']['failure'] = {'reason': 'unsupported_still_manager'}
                summary['counts'].update(handlers=len(handlers), handler_views=len(views))
                summary['tank_observations'] = {status: sum(view['forestry_still_tanks']['status'] == status for view in views)
                                                for status in ('captured', 'unsupported', 'failed')}
                summary_path.write_text(json.dumps(summary))
                self.replace_records(reference, 'handlers.jsonl.gz', handlers, 'summary.json')
                self.replace_records(reference, 'handler-views.jsonl.gz', views, 'summary.json')
                report = comparison.compare(directory, reference, profile='forestry_still')
                self.assertFalse(report['reference_complete'])
                if case in ('failed', 'selection_failure'):
                    self.assertGreater(report['capture_failures'], 0)

    def test_still_duplicate_occurrences_keep_pids_and_cached_indexes(self):
        directory, reference = self.still_capture()
        canonical = self.read_records(directory, 'processes.jsonl.gz')[0]
        self.replace_records(directory, 'processes.jsonl.gz', [canonical, dict(canonical, id='second')], 'manifest.json')
        summary_path = reference / 'summary.json'
        summary = json.loads(summary_path.read_text())
        summary['canonical_files'] = json.loads((directory / 'manifest.json').read_text())['files']
        summary_path.write_text(json.dumps(summary))
        report = comparison.compare(directory, reference, profile='forestry_still')
        self.assertEqual(report['counts']['matched'], 1)
        self.assertEqual(report['duplicate_occurrences'], {'canonical': 1, 'nei': 0})
        self.assertFalse(report['catalog_occurrence_counts_equal'])
        occurrence = report['projection_occurrences'][0]
        self.assertEqual(occurrence['canonical_process_ids'], ['still', 'second'])
        self.assertEqual(occurrence['nei_views'], [{'handler_key': 'h0', 'recipe_index': 0}])
        views = self.read_records(reference, 'handler-views.jsonl.gz')
        self.replace_records(reference, 'handler-views.jsonl.gz', [views[0], dict(views[0], recipe_index=1)], 'summary.json')
        handlers = self.read_records(reference, 'handlers.jsonl.gz')
        handlers[0]['recipe_count'] = 2
        self.replace_records(reference, 'handlers.jsonl.gz', handlers, 'summary.json')
        summary = json.loads(summary_path.read_text())
        summary['counts']['handler_views'] = 2
        summary['tank_observations']['captured'] = 2
        summary_path.write_text(json.dumps(summary))
        report = comparison.compare(directory, reference, profile='forestry_still')
        self.assertTrue(report['catalog_occurrence_counts_equal'])
        self.assertEqual(report['duplicate_occurrences'], {'canonical': 1, 'nei': 1})
        self.assertEqual(report['projection_occurrences'][0]['nei_views'],
                         [{'handler_key': 'h0', 'recipe_index': 0}, {'handler_key': 'h0', 'recipe_index': 1}])

    def capture(self, *, amount=2, chance=5000, alternatives=None, resources=None):
        resources = resources or [resource('in', registry_name='test:input'), resource('alt', registry_name='test:alternative'), resource('out', registry_name='test:output')]
        canonical = process('p', [slot(choice('in', 'unified', group='g', amount=2))], ['out'], family='gregtech:gt.recipe.alloysmelter')
        canonical['outputs'][0]['chance'] = {'numerator': 1, 'denominator': 2}
        canonical['inputs'][0]['consumption_chance'] = {'numerator': 1, 'denominator': 1}
        canonical['inputs'][0]['choices'][0]['native_amount'] = 2
        canonical['conditions']['hidden'] = False
        members = ['in', 'alt'] if alternatives is not None else ['in']
        directory = snapshot(self.root / 'snapshot', resources=resources, groups=[{'id': 'g', 'kind': 'unified', 'name': 'g', 'members': members, 'provenance': {}}], processes=[canonical])
        manifest_path = directory / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        manifest['pack'] = {'mods': [
            {'id': 'NotEnoughItems', 'version': '2.8.159-GTNH', 'sha256': '050b2440952adc930e871586f496607959344aa2d7c3be781fd922a5b253a3af'},
            {'id': 'gregtech', 'version': '5.09.54.221', 'sha256': '60ceb229cd894dd28393efb6d0013de2835289eeef6fcf84ad3e17a6475baf5b'}], 'config_script_digests': {}}
        manifest_path.write_text(json.dumps(manifest))
        stack = {'strId': 'test:input', 'Count': amount, 'Damage': 0}
        if resources[0]['nbt']:
            stack['tag'] = {'v': '1B'}
        positioned = lambda stacks, probability: {'x': 1, 'y': 1, 'chance': probability, 'native_class': 'gregtech.nei.GTNEIDefaultHandler$FixedPositionedStack', 'real_stack_size': stacks[0]['Count'], 'alternatives': [{'native_stack': value, 'failure': None} for value in stacks]}
        view = {'handler_key': 'h0', 'recipe_index': 0, 'ingredients': [positioned(alternatives or [stack], 10000)], 'result': None,
                'other_stacks': [positioned([{'strId': 'test:output', 'Count': 1, 'Damage': 0}], chance)], 'failure': None,
                'displayed_fields': {'render_real_stack_sizes': True, 'unificate_output': False, 'frontend_class': 'gregtech.api.recipe.RecipeMapFrontend'}}
        handler = {'handler_key': 'h0', 'native_class': 'gregtech.nei.GTNEIDefaultHandler', 'handler_id': 'test', 'handler_name': 'test',
                   'gt_recipe_map_id': canonical['family'], 'enumeration_status': 'ok', 'recipe_count': 1, 'failure': None}
        reference = directory / 'nei-reference'
        reference.mkdir()
        files = {}
        for name, records in [('handlers', [handler]), ('handler-views', [view]), ('signatures', [{'handler_key': 'h0', 'recipe_index': 0, 'projection': 'native_recipe_id_api', 'signature': {}, 'failure': None}])]:
            path = reference / f'{name}.jsonl.gz'
            with gzip.open(path, 'wt', encoding='utf-8') as stream:
                for record in records:
                    stream.write(json.dumps(record) + '\n')
            files[path.name] = {'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'records': len(records)}
        summary = {'schema_version': 1, 'canonical_snapshot_id': manifest['snapshot_id'], 'canonical_pack': manifest['pack'], 'files': files,
                   'counts': {'handlers': 1, 'signatures': 1, 'handler_views': 1}, 'complete': True,
                   'failed_handlers': 0, 'failed_signatures': 0, 'failed_views': 0, 'failed_stacks': 0}
        (reference / 'summary.json').write_text(json.dumps(summary))
        aliases = []
        for value in resources:
            stacks = [self.typed(value['registry_name'], metadata=value['metadata'], nbt=value['nbt'])]
            if value['id'] == 'in' and alternatives is not None:
                stacks.append(self.typed(resources[1]['registry_name'], metadata=resources[1]['metadata'], nbt=resources[1]['nbt']))
            aliases.append({'resource_id': value['id'], 'status': 'ok', 'alternatives': stacks, 'failure': None})
        self.context(directory, reference, aliases=aliases)
        return directory, reference

    def test_context_expands_aliases_before_wildcards_and_uses_pool_nbt_and_first_choice_amount(self):
        original_nbt = {'type': 'compound', 'value': {'source': {'type': 'int', 'value': 1}}}
        pool_nbt = {'type': 'compound', 'value': {'pool': {'type': 'int', 'value': 2}}}
        resources = [resource('in', registry_name='test:input', metadata=32767, nbt=original_nbt),
                     resource('alt', registry_name='test:declared'), resource('out', registry_name='test:output')]
        directory, reference = self.capture(resources=resources)
        canonical = self.read_records(directory, 'processes.jsonl.gz')[0]
        canonical['inputs'][0]['choices'] = [dict(choice('in', 'ore_dict', group='g', amount=2), native_amount=2),
                                            dict(choice('alt', amount=7), native_amount=7)]
        self.replace_records(directory, 'processes.jsonl.gz', [canonical], 'manifest.json')
        self.context(directory, reference, aliases=[
            {'resource_id': 'in', 'status': 'ok', 'alternatives': [self.typed('test:input', metadata=32767, nbt=original_nbt),
                                                                 self.typed('test:alias')], 'failure': None},
            {'resource_id': 'alt', 'status': 'ok', 'alternatives': [self.typed('test:declared')], 'failure': None}],
            pools=[{'registry_name': 'test:input', 'status': 'ok',
                    'entries': [self.typed('test:input', metadata=4, nbt=pool_nbt, amount=99)], 'failure': None}])
        view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        view['ingredients'][0]['real_stack_size'] = 2
        view['ingredients'][0]['alternatives'] = [{'native_stack': stack, 'failure': None} for stack in [
            {'strId': 'test:input', 'Damage': 4, 'Count': 2, 'tag': {'pool': 2}},
            {'strId': 'test:alias', 'Damage': 0, 'Count': 2},
            {'strId': 'test:declared', 'Damage': 0, 'Count': 7}]]
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 1)
        self.assertEqual(report['counts']['differences'], 0)
        self.assertEqual(report['counts']['unsupported'], 0)
        self.assertTrue(report['presentation_context']['complete'])

    def test_partial_context_uses_successful_entries_and_marks_failed_dependencies_unsupported(self):
        directory, reference = self.capture()
        failure = {'phase': 'alias', 'message': 'native lookup failed'}
        self.context(directory, reference, aliases=[
            {'resource_id': 'in', 'status': 'ok', 'alternatives': [self.typed('test:input')], 'failure': None},
            {'resource_id': 'alt', 'status': 'failed', 'alternatives': [], 'failure': failure}], complete=False,
            failures=[{'process_id': 'unrelated', 'native_slot': 0, 'native_item': {'status': 'unregistered'}}])
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 1)
        self.assertFalse(report['presentation_context']['complete'])
        self.assertEqual(report['presentation_context']['failure_count'], 2)
        self.assertEqual(comparison.main([str(directory), '--report', str(self.root / 'partial.json')]), 1)
        self.context(directory, reference, aliases=[
            {'resource_id': 'in', 'status': 'failed', 'alternatives': [], 'failure': failure}], complete=False)
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 0)
        self.assertEqual(report['counts']['missing_canonical'], 0)
        self.assertTrue(any('alias context is failed for in' in reason for reason in report['unsupported_reasons']))
        cases = [case for case in report['examples']['unsupported'] if case.get('side') == 'nei']
        self.assertEqual([(case['handler_key'], case['recipe_index']) for case in cases], [('h0', 0)])

    def test_empty_pool_keeps_original_nbt_and_uses_metadata_zero(self):
        nbt = {'type': 'compound', 'value': {'v': {'type': 'int', 'value': 6}}}
        directory, reference = self.capture(resources=[resource('in', registry_name='test:input', metadata=32767, nbt=nbt),
                                                       resource('alt'), resource('out', registry_name='test:output')])
        self.context(directory, reference, aliases=[{'resource_id': 'in', 'status': 'ok',
                     'alternatives': [self.typed('test:input', metadata=32767, nbt=nbt)], 'failure': None}],
                     pools=[{'registry_name': 'test:input', 'status': 'empty', 'entries': [], 'failure': None}])
        view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        view['ingredients'][0]['alternatives'][0]['native_stack'] = {'strId': 'test:input', 'Damage': 0, 'Count': 2, 'tag': {'v': 6}}
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        self.assertEqual(comparison.compare(directory, reference)['counts']['matched'], 1)

    def test_normalized_gt_quantities_keep_the_first_declared_representative(self):
        directory, reference = self.capture()
        canonical = self.read_records(directory, 'processes.jsonl.gz')[0]
        canonical['inputs'][0]['choices'].append(dict(choice('alt', amount=7), native_amount=7))
        self.replace_records(directory, 'processes.jsonl.gz', [canonical], 'manifest.json')
        view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        view['displayed_fields']['render_real_stack_sizes'] = False
        view['ingredients'][0]['real_stack_size'] = 2
        view['ingredients'][0]['alternatives'] = [{'native_stack': {'strId': name, 'Damage': 0, 'Count': 1}, 'failure': None}
                                                   for name in ('test:input', 'test:alternative')]
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 1)
        canonical['inputs'][0]['choices'].reverse()
        self.replace_records(directory, 'processes.jsonl.gz', [canonical], 'manifest.json')
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['differences'], 1)
        self.assertEqual(report['examples']['differences'][0]['fields'], ['amounts'])

    def test_unified_output_alias_templates_keep_recipe_quantities_after_wildcard_expansion(self):
        directory, reference = self.capture()
        canonical = self.read_records(directory, 'processes.jsonl.gz')[0]
        canonical['outputs'][0]['amount'] = 5
        self.replace_records(directory, 'processes.jsonl.gz', [canonical], 'manifest.json')
        self.context(directory, reference, aliases=[
            {'resource_id': 'in', 'status': 'ok', 'alternatives': [self.typed('test:input')], 'failure': None},
            {'resource_id': 'out', 'status': 'ok', 'alternatives': [self.typed('test:output'),
                    self.typed('test:output_alias', metadata=32767)], 'failure': None}],
            pools=[{'registry_name': 'test:output_alias', 'status': 'ok',
                    'entries': [self.typed('test:output_alias', metadata=8, amount=64)], 'failure': None}])
        view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        view['displayed_fields']['unificate_output'] = True
        view['other_stacks'][0]['real_stack_size'] = 5
        view['other_stacks'][0]['alternatives'] = [{'native_stack': stack, 'failure': None} for stack in [
            {'strId': 'test:output', 'Damage': 0, 'Count': 5}, {'strId': 'test:output_alias', 'Damage': 8, 'Count': 5}]]
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        self.assertEqual(comparison.compare(directory, reference)['counts']['matched'], 1)

    def test_furnace_wildcard_pool_keeps_output_amount_and_normalizes_every_input_alternative(self):
        directory, reference = self.capture(resources=[resource('in', registry_name='test:input', metadata=32767),
                                                       resource('alt'), resource('out', registry_name='test:output')])
        canonical = self.read_records(directory, 'processes.jsonl.gz')[0]
        canonical['family'] = 'minecraft:smelting'
        canonical['inputs'][0]['choices'][0]['match'] = {'mode': 'wildcard'}
        canonical['outputs'][0]['amount'] = 9
        self.replace_records(directory, 'processes.jsonl.gz', [canonical], 'manifest.json')
        self.context(directory, reference, pools=[{'registry_name': 'test:input', 'status': 'ok',
                     'entries': [self.typed('test:input', metadata=3, amount=32), self.typed('test:input', metadata=4, amount=64)],
                     'failure': None}])
        handler = self.read_records(reference, 'handlers.jsonl.gz')[0]
        handler['native_class'] = comparison.FURNACE_HANDLER
        handler['gt_recipe_map_id'] = None
        self.replace_records(reference, 'handlers.jsonl.gz', [handler], 'summary.json')
        view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        view['ingredients'][0]['alternatives'] = [{'native_stack': {'strId': 'test:input', 'Damage': meta, 'Count': 1}, 'failure': None}
                                                   for meta in (3, 4)]
        view['result'] = view['other_stacks'][0]
        view['result']['alternatives'][0]['native_stack']['Count'] = 9
        view['other_stacks'] = []
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        self.assertEqual(comparison.compare(directory, reference)['counts']['matched'], 1)

    def test_context_binding_and_each_checksum_and_count_are_required(self):
        directory, reference = self.capture()
        context_path = reference / 'presentation-context.json'
        original = json.loads(context_path.read_text())
        for field, value in [('schema_version', 2), ('canonical_snapshot_id', 'other'), ('canonical_pack', {}),
                             ('canonical_files', {})]:
            with self.subTest(field=field):
                context = dict(original, **{field: value})
                context_path.write_text(json.dumps(context))
                self.bind_context_pointer(reference)
                with self.assertRaises(comparison.ComparisonError):
                    comparison.compare(directory, reference)
        context_path.write_text(json.dumps(original))
        self.bind_context_pointer(reference)
        context_path.write_text(context_path.read_text() + ' ')
        with self.assertRaisesRegex(comparison.ComparisonError, 'presentation-context.json: checksum'):
            comparison.compare(directory, reference)
        context_path.write_text(json.dumps(original))
        self.bind_context_pointer(reference)
        for name in ('gt-display-aliases.jsonl.gz', 'item-pools.jsonl.gz'):
            with self.subTest(stream=name):
                path = reference / name
                captured = path.read_bytes()
                path.write_bytes(b'changed')
                with self.assertRaisesRegex(comparison.ComparisonError, name + ': checksum'):
                    comparison.compare(directory, reference)
                path.write_bytes(captured)
                context = json.loads(json.dumps(original))
                context['files'][name]['records'] += 1
                context_path.write_text(json.dumps(context))
                self.bind_context_pointer(reference)
                with self.assertRaisesRegex(comparison.ComparisonError, name + ': record count'):
                    comparison.compare(directory, reference)
                context_path.write_text(json.dumps(original))
                self.bind_context_pointer(reference)

    def test_context_anchor_ids_are_nonnull_and_unique_and_pools_are_unique(self):
        directory, reference = self.capture()
        alias = {'resource_id': 'in', 'status': 'ok', 'alternatives': [self.typed('test:input')], 'failure': None}
        pool = {'registry_name': 'test:input', 'status': 'empty', 'entries': [], 'failure': None}
        for aliases, pools in [([dict(alias, resource_id=None)], []), ([alias, alias], []), ([alias], [pool, pool])]:
            with self.subTest(aliases=aliases, pools=pools):
                self.context(directory, reference, aliases=aliases, pools=pools)
                with self.assertRaisesRegex(comparison.ComparisonError, 'null, invalid or duplicate'):
                    comparison.compare(directory, reference)

    def test_missing_context_never_uses_matching_groups_as_display_aliases(self):
        directory, reference = self.capture()
        summary_path = reference / 'summary.json'
        summary = json.loads(summary_path.read_text())
        del summary['files']['presentation-context.json']
        summary_path.write_text(json.dumps(summary))
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 0)
        self.assertEqual(report['counts']['missing_canonical'], 0)
        self.assertTrue(any('alias context was not captured' in reason for reason in report['unsupported_reasons']))
        self.assertFalse(report['presentation_context']['available'])
        # Historical static furnace projection remains independently established.
        canonical = self.read_records(directory, 'processes.jsonl.gz')[0]
        canonical['family'] = 'minecraft:smelting'
        canonical['outputs'][0]['chance'] = {'numerator': 1, 'denominator': 1}
        self.replace_records(directory, 'processes.jsonl.gz', [canonical], 'manifest.json')
        handler = self.read_records(reference, 'handlers.jsonl.gz')[0]
        handler['native_class'] = comparison.FURNACE_HANDLER
        handler['gt_recipe_map_id'] = None
        self.replace_records(reference, 'handlers.jsonl.gz', [handler], 'summary.json')
        summary = json.loads(summary_path.read_text())
        summary['files'].pop('presentation-context.json', None)
        summary_path.write_text(json.dumps(summary))
        view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        view['ingredients'][0]['alternatives'][0]['native_stack']['Count'] = 1
        view['result'] = view['other_stacks'][0]
        view['other_stacks'] = []
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        self.assertEqual(comparison.compare(directory, reference)['counts']['matched'], 1)

    def test_failed_output_alias_dependency_is_unsupported_rather_than_a_missing_recipe(self):
        directory, reference = self.capture()
        self.context(directory, reference, aliases=[
            {'resource_id': 'in', 'status': 'ok', 'alternatives': [self.typed('test:input')], 'failure': None},
            {'resource_id': 'out', 'status': 'failed', 'alternatives': [], 'failure': {'message': 'native output alias failure'}}],
            complete=False)
        view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        view['displayed_fields']['unificate_output'] = True
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['missing_canonical'], 0)
        self.assertEqual(report['counts']['matched'], 0)
        self.assertTrue(any('alias context is failed for out' in reason for reason in report['unsupported_reasons']))
        cases = [case for case in report['examples']['unsupported'] if case.get('side') == 'nei']
        self.assertEqual(cases[0]['canonical_process_ids'], ['p'])

    def test_pool_failure_and_missing_pool_do_not_become_empty_pool_behavior(self):
        directory, reference = self.capture(resources=[resource('in', registry_name='test:input', metadata=32767),
                                                       resource('alt'), resource('out', registry_name='test:output')])
        aliases = [{'resource_id': 'in', 'status': 'ok', 'alternatives': [self.typed('test:input', metadata=32767)], 'failure': None}]
        for pools, complete, reason in [([], True, 'item pool is missing'),
                ([{'registry_name': 'test:input', 'status': 'failed', 'entries': [], 'failure': {'message': 'native failure'}}], False, 'item pool failed')]:
            with self.subTest(reason=reason):
                self.context(directory, reference, aliases=aliases, pools=pools, complete=complete)
                report = comparison.compare(directory, reference)
                self.assertEqual(report['counts']['matched'], 0)
                self.assertTrue(any(reason in item for item in report['unsupported_reasons']))

    def test_context_typed_nbt_collisions_are_ambiguous_even_without_a_canonical_variant(self):
        byte = {'type': 'compound', 'value': {'v': {'type': 'byte', 'value': 1}}}
        string = {'type': 'compound', 'value': {'v': {'type': 'string', 'value': '1B'}}}
        directory, reference = self.capture(resources=[resource('in', registry_name='test:input', nbt=byte),
                                                       resource('alt'), resource('out', registry_name='test:output')])
        self.context(directory, reference, aliases=[{'resource_id': 'in', 'status': 'ok',
                     'alternatives': [self.typed('test:input', nbt=byte), self.typed('test:input', nbt=string)], 'failure': None}])
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 0)
        self.assertEqual(report['ambiguous_resource_projections'], 1)
        self.assertTrue(any('Ambiguous identity' in reason for reason in report['unsupported_reasons']))

    def test_quantity_discrepancy_is_reported_independently_from_canonical_data(self):
        directory, reference = self.capture(amount=3)
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['differences'], 1)
        self.assertIn('amounts', report['examples']['differences'][0]['fields'])

    def test_furnace_normalizes_only_input_count_and_keeps_result_quantity(self):
        directory, reference = self.capture()
        process = self.read_records(directory, 'processes.jsonl.gz')[0]
        process['family'] = 'minecraft:smelting'
        process['inputs'][0]['choices'][0]['match'] = {'mode': 'exact'}
        process['outputs'][0]['amount'] = 9
        process['outputs'][0]['chance'] = {'numerator': 1, 'denominator': 1}
        self.replace_records(directory, 'processes.jsonl.gz', [process], 'manifest.json')
        handler = self.read_records(reference, 'handlers.jsonl.gz')[0]
        handler['native_class'] = 'codechicken.nei.recipe.FurnaceRecipeHandler'
        handler['gt_recipe_map_id'] = None
        self.replace_records(reference, 'handlers.jsonl.gz', [handler], 'summary.json')
        view = self.read_records(reference, 'handler-views.jsonl.gz')[0]
        view['ingredients'][0]['alternatives'][0]['native_stack']['Count'] = 1
        view['result'] = view['other_stacks'][0]
        view['result']['alternatives'][0]['native_stack']['Count'] = 9
        view['other_stacks'] = [{'alternatives': [{'native_stack': {'strId': 'minecraft:coal', 'Count': 1, 'Damage': 0}, 'failure': None}]}]
        self.replace_records(reference, 'handler-views.jsonl.gz', [view], 'summary.json')
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 1)
        self.assertEqual(report['counts']['differences'], 0)
        self.assertEqual(report['counts']['missing_canonical'], 0)

    def test_chance_and_alternative_discrepancies_keep_their_specific_fields(self):
        directory, reference = self.capture(chance=10000)
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['differences'], 1)
        self.assertEqual(report['examples']['differences'][0]['fields'], ['chances'])
        with tempfile.TemporaryDirectory() as second:
            self.root = Path(second)
            directory, reference = self.capture(alternatives=[{'strId': 'test:input', 'Count': 2, 'Damage': 0}])
            report = comparison.compare(directory, reference)
            self.assertEqual(report['counts']['differences'], 1)
            self.assertEqual(report['examples']['differences'][0]['fields'], ['alternatives'])

    def test_typed_nbt_projection_collision_is_unverified_not_an_identity_match(self):
        byte = {'type': 'compound', 'value': {'v': {'type': 'byte', 'value': 1}}}
        string = {'type': 'compound', 'value': {'v': {'type': 'string', 'value': '1B'}}}
        resources = [resource('in', registry_name='test:input', nbt=byte), resource('alt', registry_name='test:input', nbt=string), resource('out', registry_name='test:output')]
        directory, reference = self.capture(resources=resources)
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 0)
        self.assertGreater(report['counts']['unsupported'], 0)
        self.assertEqual(report['ambiguous_resource_projections'], 1)
        self.assertTrue(any('Ambiguous identity' in reason for reason in report['unsupported_reasons']))

    def test_streamed_unmapped_records_still_count_all_capture_failure_events(self):
        directory, reference = self.capture()
        handlers = self.read_records(reference, 'handlers.jsonl.gz')
        handlers.append(dict(handlers[0], handler_key='h1', native_class='unmapped.Handler', gt_recipe_map_id=None))
        views = self.read_records(reference, 'handler-views.jsonl.gz')
        failure = {'phase': 'stack', 'class': 'IllegalArgumentException', 'message': 'unsupported stack'}
        views.append(dict(views[0], handler_key='h1', ingredients=[{'alternatives': [{'native_stack': None, 'failure': failure}]}]))
        signatures = self.read_records(reference, 'signatures.jsonl.gz')
        signatures.append(dict(signatures[0], handler_key='h1', signature=None, failure=failure))
        for name, records in (('handlers.jsonl.gz', handlers), ('handler-views.jsonl.gz', views), ('signatures.jsonl.gz', signatures)):
            self.replace_records(reference, name, records, 'summary.json')
        summary_path = reference / 'summary.json'
        summary = json.loads(summary_path.read_text())
        summary['counts'] = {'handlers': 2, 'handler_views': 2, 'signatures': 2}
        summary_path.write_text(json.dumps(summary))
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 1)
        self.assertEqual(report['counts']['reference_views'], 2)
        self.assertEqual(report['counts']['unsupported'], 1)
        self.assertEqual(report['capture_failures'], 2)
        self.assertEqual(report['capture_failure_unit'], 'events, not distinct affected recipes')

    def test_binding_hashes_and_threshold_exit_are_public_contracts(self):
        directory, reference = self.capture()
        report = comparison.compare(directory, reference)
        self.assertEqual(report['counts']['matched'], 1)
        output = self.root / 'report.json'
        self.assertEqual(comparison.main([str(directory), '--report', str(output)]), 0)
        self.assertTrue(json.loads(output.read_text())['thresholds']['passed'])
        (reference / 'handler-views.jsonl.gz').write_bytes(b'changed')
        with self.assertRaisesRegex(comparison.ComparisonError, 'checksum'):
            comparison.compare(directory, reference)
        self.assertEqual(comparison.main([str(directory), '--report', str(output)]), 2)
        self.assertEqual(json.loads(output.read_text())['status'], 'invalid_reference_or_canonical_artifact')


if __name__ == '__main__':
    unittest.main()
