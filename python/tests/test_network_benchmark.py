from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from gtnh_data import Dataset
from .artifacts import choice, process, resource, slot, snapshot

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'scripts'), *sys.path]):
    import benchmark_network as benchmark


class NetworkBenchmarkTests(unittest.TestCase):
    def test_selected_network_matches_on_repeat_and_checks_each_metric(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            start, target = benchmark.CASES[1]
            records = [resource(name, registry_name=key[0], metadata=key[1])
                       for name, key in [('ore', start), ('dust', target)]]
            dataset = Dataset.import_snapshot(snapshot(root / 'snapshot', resources=records,
                processes=[process('extract', [slot(choice('ore'))], ['dust'])]), root / 'index.sqlite')
            report = benchmark.run(dataset.path, [2], repeat=2)
        case, = report['cases']
        self.assertEqual((case['case'], case['status'], case['solutions']), (2, 'complete', 1))
        self.assertGreater(case['parent_peak_bytes'], 0)
        self.assertEqual(benchmark.compare(report, report, 0), [])
        changed = deepcopy(report)
        for key in ('parent_peak_bytes', 'seconds', 'sql_ticks'):
            changed['cases'][0][key] = case[key] * 2 + 1
        self.assertEqual(len(benchmark.compare(report, changed, 20)), 3)
        changed['cases'][0]['result_sha256'] = 'different'
        with self.assertRaisesRegex(ValueError, 'result_sha256'):
            benchmark.compare(report, changed)
        changed['generation'] = 'other'
        with self.assertRaisesRegex(ValueError, 'generation'):
            benchmark.compare(report, changed)
