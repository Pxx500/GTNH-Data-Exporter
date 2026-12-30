import asyncio
import gc
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import weakref
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from gtnh_data import Dataset, DatasetError
from gtnh_data.registry import SnapshotRegistry
from .artifacts import choice, process, resource, slot, snapshot


class SnapshotRegistryTests(unittest.TestCase):
    @patch('gtnh_data.registry._HOT_SNAPSHOTS', 2)
    def test_eviction_releases_idle_handles_and_preserves_live_trace_jobs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = SnapshotRegistry(root / 'registry')
            for name in ('first', 'second', 'third'):
                source = Dataset.import_snapshot(snapshot(root / name, id=name,
                    resources=[resource('a'), resource('b')],
                    processes=[process('ab', [slot(choice('a'))], ['b'])]), root / f'{name}.sqlite')
                registry.register_snapshot(database_path=str(source.path), name=name)
            try:
                first = registry.get('first')
                cache = first._cache
                started = first.start_trace_search(start_id='a', target_id='b', time_budget_seconds=.05)
                idle = weakref.ref(registry.get('second'))
                registry.get('first')
                registry.get('third')
                gc.collect()
                self.assertIsNone(idle())
                self.assertIs(registry.get('first')._cache, cache)
                registry.get('third')
                self.assertEqual(registry.get('second').get_resource('a')['item']['id'], 'a')
                self.assertIsNot(first._cache, cache)
                del first
                gc.collect()
                resumed = registry.get('first')
                job_id = started['job_id']
                self.assertEqual(resumed.get_trace_search(job_id)['job_id'], job_id)
                worker = resumed._trace_jobs.worker
                resumed.close_trace_search(job_id)
                worker.join(timeout=5)
                released = weakref.ref(resumed)
                del resumed
                registry.get('second')
                registry.get('third')
                gc.collect()
                self.assertIsNone(released())
            finally:
                registry.shutdown_trace_searches()

    def test_partial_copy_does_not_claim_snapshot_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = snapshot(root / 'source', resources=[resource('a'), resource('b')],
                              processes=[process('ab', [slot(choice('a'))], ['b'])])
            registry = SnapshotRegistry(root / 'registry')
            for break_copy, reason in [
                ("DELETE FROM records WHERE collection='resources' AND id='b'", 'record count'),
                ("UPDATE outputs SET resource_id='missing'", 'Unresolved resources'),
                ("DELETE FROM outputs", 'outputs'),
            ]:
                db = Dataset.import_snapshot(source, root / 'copy.sqlite')
                connection = sqlite3.connect(db.path)
                try:
                    connection.execute(break_copy)
                    connection.commit()
                finally:
                    connection.close()
                with self.assertRaisesRegex(DatasetError, reason):
                    registry.register_snapshot(database_path=str(db.path), name='Broken')
                self.assertEqual(registry.list_snapshots()['total'], 0)
            valid = Dataset.import_snapshot(source, root / 'copy.sqlite')
            self.assertTrue(registry.register_snapshot(database_path=str(valid.path), name='Healthy')['created'])

    def test_registration_can_be_retried_after_process_exits_during_publication(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = Dataset.import_snapshot(snapshot(root / 'source', id='retry',
                resources=[resource('a')]), root / 'source.sqlite')
            script = '''
import os, sys
from gtnh_data.registry import SnapshotRegistry
rename = os.rename
def interrupted(source, destination):
    rename(source, destination)
    os._exit(23)
os.rename = interrupted
SnapshotRegistry(sys.argv[1]).register_snapshot(database_path=sys.argv[2], name='Interrupted')
'''
            stopped = subprocess.run([sys.executable, '-c', script, str(root / 'registry'), str(source.path)],
                                     capture_output=True, timeout=30)
            self.assertEqual(stopped.returncode, 23, stopped.stderr.decode(errors='replace'))
            registry = SnapshotRegistry(root / 'registry')
            self.assertEqual(registry.list_snapshots()['total'], 0)
            try:
                saved = registry.register_snapshot(database_path=str(source.path), name='Retry')
            except DatasetError as error:
                self.fail(f'An interrupted attempt must not prevent registration retry: {error}')
            self.assertTrue(saved['created'])
            self.assertEqual(registry.get('retry').get_resource('a')['item']['id'], 'a')

    def test_discovery_keeps_pack_versions_without_returning_config_file_inventories(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw = snapshot(root / 'raw', resources=[resource('a')])
            manifest_path = raw / 'manifest.json'
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
            manifest['pack'] = {'version': 'stable-test', 'mods': [{'id': 'gregtech', 'version': 'test'}],
                                'config_script_digests': [{'path': f'config/{i}', 'sha256': 'f' * 64} for i in range(1000)]}
            manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
            source = Dataset.import_snapshot(raw, root / 'source.sqlite')
            registry = SnapshotRegistry(root / 'registry')
            registry.register_snapshot(database_path=str(source.path), name='Stable')
            listed = registry.list_snapshots()
            self.assertLess(len(json.dumps(listed)), 3000)
            self.assertEqual(listed['snapshots'][0]['pack']['version'], 'stable-test')

    def test_registered_snapshots_are_owned_copies_with_independent_identities(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'source.sqlite'
            first = Dataset.import_snapshot(snapshot(root / 'stable', id='stable-id',
                resources=[dict(resource('same'), display_name='Stable iron')]), source)
            registry = SnapshotRegistry(root / 'registry')
            saved = registry.register_snapshot(database_path=str(source), name='Stable')
            self.assertTrue(saved['created'])
            first.path.unlink()
            Dataset.import_snapshot(snapshot(root / 'daily', id='daily-id',
                resources=[dict(resource('same'), display_name='Daily iron')]), source)
            registry.register_snapshot(database_path=str(source), name='Daily')
            reopened = SnapshotRegistry(root / 'registry')
            self.assertEqual(len(reopened.list_snapshots()['snapshots']), 2)
            self.assertEqual(reopened.get('stable-id').get_resource('same')['item']['display_name'], 'Stable iron')
            self.assertEqual(reopened.get('daily-id').get_resource('same')['item']['display_name'], 'Daily iron')
            self.assertEqual(reopened.get('stable-id').flow_index_status()['status'], 'ready')
            with self.assertRaises(DatasetError):
                reopened.get('missing')

    def test_parallel_processes_register_once_and_cannot_rebind_a_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = Dataset.import_snapshot(snapshot(root / 'source', id='one',
                resources=[resource('a')]), root / 'source.sqlite')
            command = [sys.executable, '-m', 'gtnh_data', 'register-snapshot', '--registry',
                       str(root / 'registry'), '--database', str(source.path), '--name', 'Stable']
            workers = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(3)]
            results = []
            for worker in workers:
                output, error = worker.communicate(timeout=30)
                self.assertEqual(worker.returncode, 0, error.decode(errors='replace'))
                results.append(json.loads(output))
            self.assertEqual(sum(result['created'] for result in results), 1)
            registry = SnapshotRegistry(root / 'registry')
            conflicting = Dataset.import_snapshot(snapshot(root / 'conflict', id='one',
                resources=[resource('different')]), root / 'conflict.sqlite')
            with self.assertRaisesRegex(DatasetError, 'different contents'):
                registry.register_snapshot(database_path=str(conflicting.path), name='Replacement')
            self.assertEqual(registry.get('one').get_resource('a')['item']['id'], 'a')
            self.assertEqual(registry.list_snapshots()['total'], 1)

    def test_running_mcp_discovers_external_registrations_and_isolates_jobs_and_profiles(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            databases = []
            for version in ('stable', 'daily'):
                databases.append(Dataset.import_snapshot(snapshot(root / version, id=version,
                    resources=[dict(resource('a'), display_name=version), resource('b')],
                    processes=[process('p', [slot(choice('a'))], ['b'])]), root / f'{version}.sqlite'))

            async def exercise():
                parameters = StdioServerParameters(command=sys.executable,
                    args=['-m', 'gtnh_data', 'mcp', '--registry', str(root / 'registry')], env=dict(os.environ))
                async with stdio_client(parameters) as (read, write):
                    async with ClientSession(read, write, read_timeout_seconds=15) as session:
                        await session.initialize()
                        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                        self.assertEqual(len(tools), 37)
                        self.assertTrue(tools['get_processes'].annotations.read_only_hint)
                        for name, tool in tools.items():
                            if name not in ('list_snapshots', 'register_snapshot'):
                                self.assertIn('snapshot_id', tool.input_schema['required'])
                        self.assertFalse(tools['register_snapshot'].annotations.read_only_hint)
                        self.assertEqual((await session.call_tool('list_snapshots', {})).structured_content['total'], 0)
                        added = await session.call_tool('register_snapshot',
                            {'database_path': str(databases[0].path), 'name': 'Stable'})
                        self.assertFalse(added.is_error, added.content)
                        external = SnapshotRegistry(root / 'registry')
                        external.register_snapshot(database_path=str(databases[1].path), name='Daily')
                        listed = (await session.call_tool('list_snapshots', {})).structured_content
                        self.assertEqual({item['snapshot_id'] for item in listed['snapshots']}, {'stable', 'daily'})
                        self.assertTrue((await session.call_tool('get_resource', {'id': 'a'})).is_error)
                        self.assertTrue((await session.call_tool('get_resource', {'id': 'a', 'snapshot_id': 'absent'})).is_error)
                        for version in ('stable', 'daily'):
                            answer = await session.call_tool('get_resource', {'id': 'a', 'snapshot_id': version})
                            self.assertFalse(answer.is_error, answer.content)
                            self.assertEqual(answer.structured_content['item']['display_name'], version)
                            self.assertEqual(answer.structured_content['snapshot_id'], version)
                            batch = await session.call_tool('get_processes', {'snapshot_id': version,
                                'ids': ['p'], 'path_resource_ids': ['a', 'b']})
                            self.assertFalse(batch.is_error, batch.content)
                            self.assertEqual(batch.structured_content['snapshot_id'], version)
                            self.assertEqual(batch.structured_content['resources'][0]['display_name'], version)
                            self.assertTrue(batch.structured_content['items'][0]['transition']['potential_flow'])
                        pair = {'snapshot_id': 'stable', 'other_snapshot_id': 'daily'}
                        self.assertTrue(tools['analyze_chain_impact'].annotations.read_only_hint)
                        impact = await session.call_tool('analyze_chain_impact', dict(pair, start_id='a', target_id='b'))
                        self.assertFalse(impact.is_error, impact.content)
                        for direction in ('forward', 'reverse'):
                            self.assertEqual(impact.structured_content[direction]['path_counts'], {'matched': 1})
                        self.assertTrue(tools['compare_snapshots'].annotations.read_only_hint)
                        comparison = await session.call_tool('compare_snapshots', dict(pair, output_id='b'))
                        self.assertFalse(comparison.is_error, comparison.content)
                        self.assertEqual(comparison.structured_content['status'], 'equal')
                        path = await session.call_tool('compare_snapshots', dict(pair,
                            process_ids=['p'], path_resource_ids=['a', 'b']))
                        self.assertEqual(path.structured_content['steps'][0]['other_process_ids'], ['p'])
                        source = await session.call_tool('inspect_process_source', {'snapshot_id': 'daily', 'id': 'p'})
                        self.assertEqual(source.structured_content['registration']['status'], 'not_captured')
                        saved = await session.call_tool('save_boundary_profile',
                            {'snapshot_id': 'stable', 'profile_id': 'test', 'name': 'Test', 'base_resource_ids': ['a']})
                        self.assertFalse(saved.is_error, saved.content)
                        profiles = await session.call_tool('list_boundary_profiles', {'snapshot_id': 'daily'})
                        self.assertEqual(profiles.structured_content['items'], [])
                        started = await session.call_tool('start_trace_search',
                            {'snapshot_id': 'stable', 'start_id': 'a', 'target_id': 'b', 'time_budget_seconds': .05})
                        self.assertFalse(started.is_error, started.content)
                        job_id = started.structured_content['job_id']
                        wrong = await session.call_tool('get_trace_search', {'snapshot_id': 'daily', 'job_id': job_id})
                        self.assertTrue(wrong.is_error)
                        right = await session.call_tool('get_trace_search', {'snapshot_id': 'stable', 'job_id': job_id})
                        self.assertFalse(right.is_error, right.content)
                        self.assertEqual(right.structured_content['snapshot_id'], 'stable')
                        closed = await session.call_tool('close_trace_search', {'snapshot_id': 'stable', 'job_id': job_id})
                        self.assertFalse(closed.is_error, closed.content)

            asyncio.run(exercise())


if __name__ == '__main__':
    unittest.main()
