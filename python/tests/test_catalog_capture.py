"""Set GTNH_CATALOG_SNAPSHOT to a GTNH 2.9.3 export directory to check the live catalogs offline."""

import gzip
import json
import os
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from gtnh_data import Dataset
from gtnh_data.balance import net_ledger

from .artifacts import process, resource, snapshot


NATIVE_FIELDS = {
    'avaritia:compressor': ('cost',),
    'botania:brewery': ('brew_key', 'mana'),
    'botania:elven_trade': (),
    'botania:pure_daisy': ('output_block', 'output_meta'),
    'enderio:enchanter': ('enchantment', 'items_per_level', 'cost_per_level'),
    'enderio:slice_and_splice': ('total_rf', 'native_products'),
    'enderio:soul_binder': ('total_rf', 'souls', 'experience_levels', 'experience'),
    'enderio:vat': ('total_rf', 'native_products'),
    'forestry:fabricator': ('width', 'height', 'preserves_nbt'),
    'forestry:fabricator_smelting': ('melting_point',),
    'forestry:fermenter': ('fermentation_value', 'modifier', 'output_fluid'),
    'forestry:moistener': ('time_per_item',),
}
FUEL = 'nei:codechicken.nei.recipe.FuelRecipeHandler'
BREWING = 'nei:codechicken.nei.recipe.BrewingRecipeHandler'
BOTTLER = 'nei:forestry.factory.recipes.nei.NEIHandlerBottler'
SAMPLER = 'nei:net.bdew.gendustry.nei.SamplerHandler'
EXTRACTOR = 'nei:net.bdew.gendustry.nei.ExtractorHandler'


class CatalogCaptureTests(unittest.TestCase):
    def test_bottler_zero_display_amount_does_not_make_free_product(self):
        fluid = dict(resource('liquid'), kind='fluid', metadata=None)
        view = process('bottler', [], ['filled'], family=BOTTLER, executable=None, conditions={
            'scope': 'nei_display_only', 'dynamic_inputs': 'unresolved', 'dynamic_output': 'unresolved',
            'native_inputs': [
                {'native_slot': 0, 'native_origin': 'display_ingredient',
                 'choices': [{'type': 'item_stack', 'resource_id': 'empty', 'amount': 1}]},
                {'native_slot': 1, 'native_origin': 'fluid_tank',
                 'choices': [{'type': 'fluid_stack', 'resource_id': 'liquid', 'amount': 0}]},
            ]})
        view['outputs'][0]['chance'] = None
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = snapshot(root / 'snapshot', resources=[resource('empty'), resource('filled'), fluid],
                              processes=[view])
            dataset = Dataset.import_snapshot(source, root / 'index.sqlite')
            self.assertEqual(dataset.find_processes(input_id='liquid', input_mode='declared')['items'], [view])
            self.assertEqual(dataset.find_processes(input_id='liquid')['items'], [])
            self.check_declaration(dataset.get_process('bottler')['item'])

    @unittest.skipUnless(os.environ.get('GTNH_CATALOG_SNAPSHOT'), 'requires an exported GTNH 2.9.3 snapshot')
    def test_native_declarations_and_nei_views_are_not_production(self):
        root = Path(os.environ['GTNH_CATALOG_SNAPSHOT'])
        with gzip.open(root / 'coverage.jsonl.gz', 'rt', encoding='utf-8') as stream:
            coverage = {row['domain']: row for row in map(json.loads, stream)}
        counts = Counter()
        with gzip.open(root / 'processes.jsonl.gz', 'rt', encoding='utf-8') as stream:
            for record in map(json.loads, stream):
                family = record['family']
                if family not in NATIVE_FIELDS and not family.startswith('nei:'):
                    continue
                counts[family] += 1
                self.check_declaration(record)
                if family.startswith('nei:'):
                    self.check_display(record)
                else:
                    self.check_native(record)

        for family in set(NATIVE_FIELDS) | {FUEL, BREWING, BOTTLER, SAMPLER, EXTRACTOR}:
            self.assertIn(family, coverage)
            if family != 'avaritia:compressor':
                self.assertGreater(counts[family], 0, family)
        for family in counts.keys() | {key for key in coverage if key.startswith('nei:')} | set(NATIVE_FIELDS):
            with self.subTest(family=family):
                row = coverage[family]
                self.assertEqual(row['status'], 'partial', row)
                self.assertEqual(row['records'], counts[family])
                if family.startswith('nei:'):
                    self.assertEqual(row['details']['failures'], [])
                    self.assertEqual(row['details']['display_count'], counts[family])

    def check_declaration(self, record):
        pid = record['id']
        self.assertIsNone(record['executable'], pid)
        self.assertEqual(record['inputs'], [], pid)
        for key in ('dynamic_inputs', 'dynamic_output'):
            self.assertEqual(record['conditions'][key], 'unresolved', pid)
        for index, slot in enumerate(record['conditions']['native_inputs']):
            self.assertEqual(slot['native_slot'], index, pid)
            self.assertIsInstance(slot['choices'], list, pid)
        for output in record['outputs']:
            self.assertGreater(output['amount'], 0, pid)
            self.assertIsNone(output['chance'], pid)
        for mode in ('expected', 'guaranteed'):
            result = net_ledger({pid: record}, {pid: 1}, yield_mode=mode)
            self.assertEqual(result['status'], 'unsupported', pid)
            self.assertEqual(result['produced'], {}, pid)
            self.assertEqual(result['consumed'], {}, pid)

    def check_native(self, record):
        family, conditions = record['family'], record['conditions']
        for field in NATIVE_FIELDS[family]:
            self.assertIsNotNone(conditions[field], record['id'])
        slots = conditions['native_inputs']
        if family in ('botania:brewery', 'botania:pure_daisy', 'enderio:enchanter', 'forestry:fermenter'):
            self.assertEqual(record['outputs'], [], record['id'])
        elif family == 'forestry:fabricator':
            self.assertEqual(len(slots), conditions['width'] * conditions['height'] + 2)
            self.assertEqual([slot['native_origin'] for slot in slots[-2:]], ['liquid', 'plan'])
        elif family in ('enderio:vat', 'enderio:slice_and_splice'):
            self.assertTrue(conditions['native_products'], record['id'])
        else:
            self.assertTrue(record['outputs'], record['id'])

    def check_display(self, record):
        family, conditions = record['family'], record['conditions']
        self.assertEqual(conditions['scope'], 'nei_display_only', record['id'])
        self.assertEqual(record['provenance']['owner'], family.removeprefix('nei:'))
        alternatives = conditions.get('display_result', {}).get('alternatives', [])
        if len(alternatives) == 1 and not conditions.get('unresolved_products'):
            self.assertEqual(record['outputs'], [dict(alternatives[0], chance=None)], record['id'])
        else:
            # Auxiliary stacks and rotating alternatives are not simultaneous products
            self.assertEqual(record['outputs'], [], record['id'])
        slots = conditions['native_inputs']
        if family == FUEL:
            self.assertGreater(conditions['burn_ticks'], 0)
            self.assertEqual([slot['native_origin'] for slot in slots], ['fuel'])
            self.assertEqual(record['outputs'], [])
        elif family == BOTTLER:
            self.assertEqual(slots[-1]['native_origin'], 'fluid_tank')
            self.assertTrue(slots[-1]['choices'])
            for fluid in slots[-1]['choices']:
                self.assertEqual(fluid['type'], 'fluid_stack')
                self.assertGreaterEqual(fluid['amount'], 0)
        elif family == BREWING:
            self.assertEqual(len(slots), 2)
            self.assertTrue(conditions['display_result']['alternatives'])
        elif family == EXTRACTOR:
            self.assertIsInstance(conditions['extractor_out'], int)
        elif family == SAMPLER:
            self.assertTrue(slots)
            self.assertTrue(conditions['display_result']['alternatives'])
