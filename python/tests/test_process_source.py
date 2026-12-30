import json
import tempfile
import unittest
from pathlib import Path

from gtnh_data import Dataset, DatasetError
from gtnh_data.process_source import inspect_process_source
from .artifacts import process, resource, snapshot


GT = {'id': 'gregtech', 'version': '5.09.54.279', 'source': 'gregtech-5.09.54.279.jar', 'sha256': 'a' * 64}


class ProcessSourceTests(unittest.TestCase):
    def dataset(self, recipe, *, resources=(), mods=(GT,)):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        capture = snapshot(root / 'snapshot', resources=resources, processes=[recipe])
        path = capture / 'manifest.json'
        manifest = json.loads(path.read_text(encoding='utf-8'))
        manifest['pack']['mods'] = mods
        path.write_text(json.dumps(manifest), encoding='utf-8')
        return Dataset.import_snapshot(capture, root / 'index.sqlite')

    def test_implementation_and_dynamic_output_are_separate_from_registration(self):
        native = 'gregtech.api.util.GTShapelessRecipe'
        conditions = {'native_class': native, 'dynamic_output': 'unresolved', 'keeping_nbt': False,
                      'overwrite_nbt': True, 'native_output_evidence': {'reason': 'overwrite_nbt',
                      'native_flags': {'overwrite_nbt': True, 'validator_present': True}},
                      'output_transformations': {'status': 'uninterpreted'}}
        recipe = process('p', [], ['eye'], family='minecraft:crafting', conditions=conditions, executable=None)
        recipe['provenance'] = {'owner': 'CraftingManager', 'index': 49470}
        eye = resource('eye', nbt={'type': 'compound', 'value': {'planetBlock': {'type': 'string', 'value': 'Ow'}}})
        result = inspect_process_source(self.dataset(recipe, resources=[eye]), 'p')
        self.assertEqual(result['snapshot_id'], 'fixture')
        self.assertEqual(result['host'], recipe['provenance'])
        self.assertEqual(result['implementation_class'], native)
        self.assertEqual(result['registration'], {'status': 'not_captured'})
        self.assertEqual(result['artifact'], {'status': 'verified_manifest', 'role': 'implementation',
                                              'mod_id': GT['id'], **{k: GT[k] for k in ('version', 'source', 'sha256')}})
        self.assertIn('overwriteNBT', result['search_terms'])
        self.assertEqual(result['output_decision'], {k: v for k, v in conditions.items() if k != 'native_class'})
        self.assertIsNone(result['executable'])
        self.assertEqual(result['declared_outputs'][0]['nbt_keys'], ['planetBlock'])
        self.assertNotIn('"Ow"', json.dumps(result))

    def test_nei_handler_is_only_a_display_host(self):
        handler = 'gregtech.example.Handler'
        recipe = process('view', [], [], family='nei:' + handler, executable=None,
                         conditions={'native_class': handler, 'handler_id': 'view', 'scope': 'nei_display_only'})
        recipe['provenance'] = {'owner': handler, 'index': 0}
        result = inspect_process_source(self.dataset(recipe), 'view')
        self.assertEqual(result['host']['handler_class'], handler)
        self.assertIsNone(result['implementation_class'])
        self.assertEqual(result['artifact'], {'status': 'unknown'})
        self.assertEqual(result['search_terms'], [handler])

    def test_map_host_and_raw_registration_or_copy_frames(self):
        recipe = process('p', [], [], family='gregtech:map')
        frames = ['addon.Copy.make(Copy.java:23)', None] + ['frame'] * 8
        calls = {'status': 'truncated', 'scope': 'native_registration_or_copy_calls_not_execution',
                 'source_api': 'gregtech.api.util.GTRecipe.stackTraces', 'observed_trace_count': 1,
                 'traces': [{'native_trace_index': 0, 'observed_frame_count': 70, 'frames': frames}],
                 'issues': [{'reason': 'frame_limit'}]}
        recipe['provenance'] = {'owner': 'GTRecipe', 'index': 0, 'recipe_class': 'addon.Recipe',
                                'map': 'map', 'map_class': 'gregtech.api.recipe.RecipeMap',
                                'native_registration_callsites': calls}
        result = inspect_process_source(self.dataset(recipe), 'p')
        self.assertEqual(result['host']['map'], 'map')
        self.assertEqual(result['implementation_class'], 'addon.Recipe')
        self.assertEqual(result['artifact']['role'], 'registry_host')
        self.assertIn('map', result['search_terms'])
        registration = result['registration']
        self.assertEqual(registration['scope'], calls['scope'])
        self.assertEqual(registration['status'], 'truncated')
        self.assertEqual(registration['issue_reasons'], ['frame_limit'])
        self.assertEqual(registration['traces'][0], {'native_trace_index': 0, 'observed_frame_count': 70,
                                                     'frames': frames[:6], 'omitted_retained_frames': 4})

    def test_missing_or_ambiguous_evidence_is_unknown(self):
        recipe = process('p', [], [], family='gregtech:map', conditions={'native_class': 'gregtech.addon.Recipe'})
        result = inspect_process_source(self.dataset(recipe), 'p')
        self.assertEqual(result['artifact'], {'status': 'unknown'})
        recipe['provenance'] = {'owner': 'GTRecipe', 'native_version': GT['version'],
                                'native_registration_callsites': {'status': 'captured', 'traces': []}}
        for mods in ([], [GT, GT], [dict(GT, sha256=None)], [dict(GT, version='other')], [dict(GT, source=None)]):
            with self.subTest(mods=mods):
                result = inspect_process_source(self.dataset(recipe, mods=mods), 'p')
                self.assertEqual(result['artifact']['status'], 'unknown')
                self.assertNotIn('source', result['artifact'])
                self.assertEqual(result['registration']['status'], 'captured')
                self.assertEqual(result['registration']['traces'], [])

    def test_bounded_keys_and_output_positions(self):
        value = {'type': 'string', 'value': 'hidden'}
        keys = {str(i): value for i in range(20)}
        keys['x' * 200] = value
        resources = [resource('a', nbt={'type': 'compound', 'value': keys}), resource('b'),
                     resource('c', nbt={'type': 'int', 'value': 5})]
        recipe = process('p', [], ['a', 'b', 'c'] * 4)
        result = inspect_process_source(self.dataset(recipe, resources=resources), 'p')
        outputs = result['declared_outputs']
        self.assertEqual([o['resource_id'] for o in outputs], (['a', 'b', 'c'] * 4)[:8])
        self.assertEqual(result['omitted_outputs'], 4)
        self.assertEqual(len(outputs[0]['nbt_keys']), 12)
        self.assertEqual(outputs[0]['omitted_keys'], 9)
        self.assertIsNone(outputs[1]['nbt_type'])
        self.assertEqual(outputs[2]['nbt_type'], 'int')
        self.assertNotIn('hidden', json.dumps(result))

    def test_custom_machine_model_is_a_search_term_separate_from_the_recipe_class(self):
        model = 'tectech.recipe.EyeOfHarmonyRecipe'
        recipe = process('p', [], [], family='gregtech:gt.recipe.eyeofharmony',
                         conditions={'special_items': {'type': model}})
        recipe['provenance'] = {'owner': 'GTRecipe', 'recipe_class': 'gregtech.api.util.GTRecipe'}
        result = self.dataset(recipe).inspect_process_source('p')
        self.assertEqual(result['native_model'], model)
        self.assertIn(model, result['search_terms'])
        self.assertEqual(result['implementation_class'], 'gregtech.api.util.GTRecipe')

    def test_invalid_process(self):
        dataset = self.dataset(process('p', [], []))
        for id in (None, '', '  ', [], 'missing'):
            with self.subTest(id=id), self.assertRaises(DatasetError):
                inspect_process_source(dataset, id)
