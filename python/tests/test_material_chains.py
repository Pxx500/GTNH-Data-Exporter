"""Material trace acceptance checks for the GTNH 2.9.3 control capture."""

import os
import sqlite3
import unittest
from pathlib import Path

from gtnh_data import Dataset


@unittest.skipUnless(os.environ.get('GTNH_CATALOG_SNAPSHOT'), 'requires an imported GTNH 2.9.3 capture')
class MaterialChainTests(unittest.TestCase):
    def test_control_chains(self):
        path = Path(os.environ['GTNH_CATALOG_SNAPSHOT']) / 'index.sqlite'
        dataset = Dataset(path)
        self.addCleanup(dataset.shutdown_trace_searches)
        connection = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
        self.addCleanup(connection.close)

        def resolve(registry, metadata=None):
            rows = connection.execute("""SELECT id FROM resources
                WHERE registry_name=? AND metadata IS ? AND nbt='null'""", (registry, metadata)).fetchall()
            self.assertEqual(len(rows), 1, (registry, metadata))
            return rows[0][0]

        def item(metadata):
            return resolve('gregtech:gt.metaitem.01', metadata)

        def trace(start, target):
            result = dataset.trace_processes(start_id=start, target_id=target, path_selection='material')
            self.assertTrue(result['paths'], (start, target))
            self.assertNotIn('search_work_limit', result['limit_reasons'], (start, target))
            self.assertNotIn('search_state_limit', result['limit_reasons'], (start, target))
            names = {r['id']: r['display_name'] for r in result['resources']}
            return [[names[rid] for rid in path['resource_ids']] for path in result['paths']]

        polymer = trace(resolve('liquid_naphtha'), item(2874))[0]
        self.assertIn('Cracked Naphtha', polymer[1])
        self.assertEqual(polymer[2:4], ['Ethylene', 'Molten Polyethylene'])
        self.assertNotIn('Empty Cell', polymer)
        tungsten = trace(item(2910), item(2081))
        self.assertEqual(tungsten[0][1:-1], ['Tungstic Acid Dust', 'Tungsten Trioxide Dust'])
        self.assertTrue(any('Tungstensteel Dust' in path for path in tungsten))
        self.assertIn('Titaniumtetrachloride', trace(item(2375), item(17028))[0])
        iron = item(2032)
        self.assertEqual(trace(iron, item(11305))[0], ['Iron Dust', 'Steel Ingot'])
        casing = trace(iron, resolve('gregtech:gt.blockcasings', 1))
        self.assertEqual(casing[0][1:-1], ['Steel Ingot', 'Steel Plate'])
        hull = trace(iron, resolve('gregtech:gt.blockmachines', 11))
        self.assertTrue(any('Steel Plate' in path for path in hull))
        volcanus = trace(iron, resolve('gregtech:gt.blockmachines', 963))
        self.assertTrue({'Robot Arm (IV)', 'Volcanus Casing', 'Double Hastelloy-N Plate'}
                        <= {path[-2] for path in volcanus})
        self.assertIn('Iron Ingot', trace(item(5032), item(18032))[0])

        naphtha = resolve('liquid_naphtha')
        self.assertIn('Cracked Naphtha', trace(naphtha, resolve('ethylene'))[0][1])
        self.assertIn('Ethylene', trace(naphtha, resolve('molten.plastic'))[0])
        self.assertIn('Iron Ingot', trace(iron, item(17032))[0])
        self.assertIn('Tungsten Trioxide Dust', trace(item(2910), resolve('molten.tungsten'))[0])

        for source, product in [
            ('ethylene', 'molten.plastic'), ('methane', 'hydrogen'), ('ammonia', 'nitricoxide'),
            ('nitricoxide', 'nitrogendioxide'), ('nitrogendioxide', 'nitricacid'),
            ('sulfurdioxide', 'sulfurtrioxide'), ('sulfurtrioxide', 'sulfuricacid'),
            ('air', 'liquidair'), ('liquidair', 'nitrogen'), ('water', 'ic2distilledwater'), ('benzene', 'phenol'),
        ]:
            with self.subTest(source=source, product=product):
                self.assertEqual(len(trace(resolve(source), resolve(product))[0]), 2)

        for source, product in [
            (5032, 6032), (6032, 7032), (7032, 2032), (17032, 22032), (23032, 28032),
            (26032, 27032), (11305, 17305),
        ]:
            with self.subTest(source=source, product=product):
                self.assertEqual(len(trace(item(source), item(product))[0]), 2)
