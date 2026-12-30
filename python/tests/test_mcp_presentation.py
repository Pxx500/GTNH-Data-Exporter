import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from gtnh_data import Dataset
from gtnh_data.presentation import present
from .artifacts import choice, process, resource, slot, snapshot
from .mcp_response import expand_response


class McpPresentationTests(unittest.TestCase):
    def test_projection_detaches_nested_facts_and_preserves_opaque_keys(self):
        captured = {'id': 'inner', 'provenance': {'source': [1]}, 'coverage': [{'domain': 'x', 'status': 'ok'}]}
        item = resource('tagged')
        item['nbt'] = {'tag': [captured]}
        item['acquisition_analysis'] = {'provenance': {'initial_processing': {
            'evidence': [captured], 'limit_reasons': ['depth']}}}
        original = {'item': item, 'inputs': [captured], 'presentation': {'view': 'full'}}
        baseline = deepcopy(original)
        for detail in ('default', 'extended', 'diagnostic'):
            answer = present('get_resource', original, detail)
            nbt = answer['item']['nbt']['tag'][0]
            self.assertEqual(nbt, captured)
            nbt['provenance']['source'].append(2)
            answer['inputs'][0]['coverage'].clear()
            facts = answer['item']['acquisition_analysis']['provenance']['initial_processing']
            facts['limit_reasons'].clear()
            if detail == 'default':
                self.assertEqual(facts['evidence_count'], 1)
                self.assertNotIn('evidence', facts)
            else:
                facts['evidence'].clear()
            self.assertEqual(original, baseline)

    def test_captured_condition_defaults_are_scoped_without_inventing_unknown_flags(self):
        defaults = {'enabled': True, 'fake': False, 'hidden': False}
        recipes = [process('normal', [], ['target'], conditions={**defaults, 'cleanroom': True}),
                   process('exception', [], ['target'], conditions={'enabled': False, 'fake': True, 'hidden': True}),
                   process('partial', [], ['target'], conditions={'enabled': True, 'fake': None, 'hidden': 0}),
                   process('unknown', [], ['target'])]
        recipes[3]['conditions'] = {}
        original = {'snapshot_id': 'one', 'result': {'processes': recipes},
                    'source': {'id': 'world-rule', 'conditions': defaults}}
        baseline = deepcopy(original)
        for detail in ('default', 'extended', 'diagnostic'):
            shown = present('get_trace_search', original, detail)
            records = shown['result']['processes']
            self.assertEqual(records[0]['conditions'], {'cleanroom': True})
            self.assertEqual(records[1]['conditions'], recipes[1]['conditions'])
            self.assertEqual(records[2]['conditions'], {'fake': None, 'hidden': 0})
            self.assertEqual(records[3]['conditions'], {})
            self.assertEqual(shown['source']['conditions'], defaults)
            self.assertEqual(shown['presentation']['condition_defaults'], [
                {'values': defaults, 'process_ids': ['normal']},
                {'values': {'enabled': True}, 'process_ids': ['partial']}])
            if detail == 'diagnostic':
                self.assertEqual(expand_response(shown), original)
        self.assertEqual(original, baseline)

        aliased = {'processes': [recipes[0], recipes[0]]}
        shown = present('trace_processes', aliased, 'diagnostic')
        self.assertEqual(shown['presentation']['condition_defaults'][0]['process_ids'], ['normal'])
        self.assertEqual(expand_response(shown), aliased)

        incomplete = deepcopy(recipes[0])
        incomplete['conditions'] = {}
        inconsistent = {'processes': [recipes[0], incomplete]}
        shown = present('trace_processes', inconsistent, 'diagnostic')
        self.assertNotIn('condition_defaults', shown['presentation'])
        self.assertEqual(expand_response(shown), inconsistent)

    def test_diagnostic_qualifications_are_written_once_and_reconstruct_exactly(self):
        reason = 'Native machine constraints remain partially interpreted'
        coverage = [{'id': str(index), 'domain': f'family-{index}', 'status': 'partial',
                     'reason': reason, 'provenance': {'owner': 'capture-owner-for-test'}}
                    for index in range(3)]
        original = {'snapshot_id': 'one', 'coverage': coverage}
        shown = present('status', original, 'diagnostic')
        self.assertEqual(expand_response(shown), original)
        serialized = json.dumps(shown)
        self.assertEqual(serialized.count(reason), 1)
        self.assertEqual(serialized.count('capture-owner-for-test'), 1)

    def test_resource_summary_preserves_redirects_and_qualification_lists(self):
        row = resource('alternate')
        row['acquisition_analysis'] = {
            'unification': {'status': 'noncanonical', 'preferred_resource_ids': ['canonical'], 'group_ids': ['group']},
            'acquisition': {'status': 'unresolved', 'process_ids': ['producer'], 'obtainable_proven': False},
            'provenance': {'initial_processing': {'status': 'inferred', 'limit_reasons': ['depth'],
                'uncertainty': ['Unresolved source'], 'future_qualification': ['Partial inputs'],
                'evidence': [{'process_ids': ['producer']}]}}}
        shown = present('get_resource', {'snapshot_id': 'fixture', 'item': row})['item']['acquisition_analysis']
        self.assertEqual(shown['unification']['preferred_resource_ids'], ['canonical'])
        self.assertEqual(shown['acquisition']['obtainable_proven'], False)
        for field in ('limit_reasons', 'uncertainty', 'future_qualification'):
            self.assertEqual(shown['provenance']['initial_processing'][field], row['acquisition_analysis']['provenance']['initial_processing'][field])
        self.assertNotIn('evidence', shown['provenance']['initial_processing'])
        self.assertEqual(shown['provenance']['initial_processing']['evidence_count'], 1)

    def test_status_fingerprints_file_inventory_at_every_detail(self):
        inventory = [{'path': 'config/private.cfg', 'sha256': 'a' * 64},
                     {'path': 'scripts/recipes.zs', 'sha256': 'b' * 64}]
        status = {'snapshot_id': 'capture', 'counts': {'resources': 7}, 'coverage': [],
                  'manifest': {'snapshot_id': 'capture', 'created_at': '2026-11-13',
                               'pack': {'config_script_digests': inventory,
                                        'mods': [{'id': 'gregtech', 'version': '1', 'source': 'gt.jar'},
                                                 {'id': 'dreamcraft', 'version': '2.9.test', 'source': 'core.jar'},
                                                 {'id': 'fixture', 'version': '2', 'source': 'fixture.jar'}]}}}
        baseline = deepcopy(status)
        fingerprints = []
        for detail in ('default', 'extended', 'diagnostic'):
            shown = present('status', status, detail)
            pack = shown['manifest']['pack']
            fingerprint = pack['config_script_digests']
            self.assertEqual(fingerprint['count'], 2)
            self.assertEqual(len(fingerprint['sha256']), 64)
            self.assertNotIn('private.cfg', json.dumps(shown))
            fingerprints.append(fingerprint['sha256'])
            self.assertEqual(shown['counts'], status['counts'])
            if detail == 'diagnostic':
                self.assertEqual(pack['mods'], status['manifest']['pack']['mods'])
            else:
                self.assertEqual(pack['mods'], {'count': 3, 'core_versions': {'gregtech': '1', 'dreamcraft': '2.9.test'}})
        self.assertEqual(len(set(fingerprints)), 1)
        changed = deepcopy(status)
        changed['manifest']['pack']['config_script_digests'][0]['sha256'] = 'c' * 64
        self.assertNotEqual(present('status', changed)['manifest']['pack']['config_script_digests']['sha256'], fingerprints[0])
        self.assertEqual(status, baseline)

    def test_diagnostic_metadata_references_and_row_tables_round_trip_in_order(self):
        fact = {'status': 'unknown', 'source': {'captured_text': 'native declaration ' * 100}}
        rows = [resource('first'), resource('second')]
        for row in rows:
            row['material_facts'] = deepcopy(fact)
        original = {'snapshot_id': 'one', 'resources': rows,
                    'branch_coverage': [{'status': 'represented', 'slot_index': 0},
                                        {'status': 'unresolved', 'slot_index': 1, 'reason': None},
                                        {'status': 'represented', 'slot_index': 2},
                                        {'slot_index': 3}],
                    'coverage': [{'id': 'one', 'domain': 'one', 'status': 'partial', 'reason': None},
                                 {'id': 'two', 'domain': 'two', 'status': 'complete'},
                                 {'id': 'three', 'domain': 'three', 'status': 'partial'}]}
        baseline = deepcopy(original)
        shown = present('trace_processes', original, 'diagnostic')
        self.assertEqual(len(shown['metadata']), 1)
        self.assertEqual(shown['resources'][0]['material_facts'], shown['resources'][1]['material_facts'])
        self.assertLess(len(json.dumps(shown)), len(json.dumps(original)))
        self.assertEqual(expand_response(shown), original)
        self.assertEqual(original, baseline)
        other = deepcopy(original)
        other['snapshot_id'] = 'two'
        other['resources'][0]['material_facts']['status'] = 'captured'
        self.assertEqual(expand_response(present('trace_processes', other, 'diagnostic')), other)

    def test_trace_reduction_preserves_recipe_authority_bounds_and_job_revisions(self):
        recipe = process('make', [slot(choice('feed', amount={'numerator': 1, 'denominator': 3}),
                                      choice('alias', mode='ore_dict', group='group')),
                                  slot(choice('circuit'), role='presence')], ['target', 'byproduct'],
                         conditions={'native_inputs': [{'unresolved': True}], 'cleanroom': True,
                                     'provenance': {'native_rule': 'required'}})
        recipe['outputs'][1]['chance'] = {'numerator': 1, 'denominator': 7}
        recipe['provenance'] = {'native_declaration': {'amount': '9223372036854775807'}}
        coverage = [{'id': 'one', 'domain': 'matching', 'status': 'partial', 'records': 3,
                     'reason': 'Unsupported predicates', 'details': {'unknown': True}, 'provenance': {'owner': 'capture'}},
                    {'id': 'two', 'domain': 'sources', 'status': 'partial', 'records': 4,
                     'reason': 'Unsupported predicates', 'details': None}]
        branches = [{'status': 'represented', 'slot_index': 0, 'path_indices': [0]},
                    {'status': 'not_discovered', 'slot_index': 1, 'paths': 0},
                    {'status': 'unresolved', 'slot_index': 2, 'reason': 'Unknown predicate'},
                    {'status': 'not_discovered', 'slot_index': 3, 'reason': 'Unresolved matching'}]
        trace = {'snapshot_id': 'capture', 'resources': [resource('feed')], 'processes': [recipe],
                 'coverage': coverage, 'branch_coverage': branches,
                 'search': {'work_limit': 200, 'pending_states': 5}, 'truncated': True,
                 'limit_reasons': ['work_limit'], 'group_exclusions': {'literal_members_only': True},
                 'projection_issue': {'status': 'unsupported'}}
        baseline = deepcopy(trace)
        for detail in ('default', 'extended', 'diagnostic'):
            shown = present('trace_processes', trace, detail)
            for field in ('inputs', 'outputs', 'conditions'):
                self.assertEqual(shown['processes'][0][field], recipe[field])
            for field in ('snapshot_id', 'search', 'truncated', 'limit_reasons', 'group_exclusions', 'projection_issue'):
                self.assertEqual(shown[field], trace[field])
            if detail == 'default':
                self.assertEqual(shown['branch_coverage'], [branches[0], branches[2], branches[3]])
                self.assertEqual(shown['presentation']['omitted_rows']['branch_coverage'], 1)
                self.assertEqual(shown['coverage']['status_counts'], {'partial': 2})
            else:
                def expand(table):
                    return [{**group['common'], **dict(zip(group['columns'], row))}
                            for group in table['groups'] for row in group['rows']]
                self.assertCountEqual(expand(shown['branch_coverage']), branches)
                restored = expand(shown['coverage'])
                expected = deepcopy(coverage)
                if detail == 'extended':
                    expected[0].pop('provenance')
                self.assertCountEqual(restored, expected)
            job = {'job_id': 'job', 'snapshot_id': 'capture', 'revision': 7,
                   'result_revision': 5, 'status': 'paused', 'result': trace}
            projected = present('get_trace_search', job, detail)
            self.assertEqual(projected['revision'], 7)
            self.assertEqual(projected['result_revision'], 5)
            self.assertNotIn('detail', projected['result'].get('presentation', {}))
            job.pop('result')
            self.assertNotIn('result', present('get_trace_search', job, detail))
        self.assertEqual(trace, baseline)

    def test_default_lookup_is_an_identity_card_and_diagnostic_restores_capture(self):
        with tempfile.TemporaryDirectory() as root:
            row = resource('iron', nbt={'type': 'compound', 'value': {}})
            row['material_facts'] = {'status': 'unknown', 'reason': 'No association captured'}
            row['item_type'] = {'status': 'captured', 'class_name': 'native.Iron'}
            database = Path(root) / 'snapshot.sqlite'
            dataset = Dataset.import_snapshot(snapshot(Path(root) / 'capture', resources=[row]), database)
            baseline = deepcopy(dataset.get_resource('iron'))

            async def exercise():
                parameters = StdioServerParameters(command=sys.executable,
                    args=['-m', 'gtnh_data', 'mcp', '--database', str(database)], env=dict(os.environ))
                async with stdio_client(parameters) as (read, write):
                    async with ClientSession(read, write, read_timeout_seconds=15) as session:
                        await session.initialize()
                        tools = (await session.list_tools()).tools
                        for tool in tools:
                            self.assertEqual(tool.input_schema['properties']['detail']['enum'],
                                             ['default', 'extended', 'diagnostic'])
                            self.assertEqual(tool.input_schema['properties']['detail']['default'], 'default')
                        response = await session.call_tool('get_resource', {'id': 'iron'})
                        self.assertFalse(response.is_error, response.content)
                        summary = response.structured_content
                        self.assertNotIn('provenance', summary['item'])
                        self.assertNotIn('material_facts', summary['item'])
                        self.assertEqual(summary['item']['nbt'], row['nbt'])
                        self.assertEqual(summary['snapshot_id'], 'fixture')
                        self.assertEqual(summary['presentation']['detail'], 'default')
                        detailed = await session.call_tool('get_resource', {'id': 'iron', 'detail': 'diagnostic'})
                        self.assertFalse(detailed.is_error, detailed.content)
                        self.assertEqual(detailed.structured_content['item'], row)
                        invalid = await session.call_tool('get_resource', {'id': 'iron', 'detail': 'raw'})
                        self.assertTrue(invalid.is_error)
            asyncio.run(exercise())
            self.assertEqual(dataset.get_resource('iron'), baseline)
