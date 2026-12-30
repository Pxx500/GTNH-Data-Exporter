"""Build dependency graphs from matched IDs and hydrate only the requested resource records."""

import json
from collections import Counter
from itertools import groupby

from .acquisition import cyclic_components
from .artifacts import DatasetError, _json
from .matching import choice_resources, has_unresolved_input, match_key, unresolved_producers


class _Dependencies:
    """Resolve each predicate once. Slots and cycles always see the complete candidate set."""

    def __init__(self, connection, processes, endpoints):
        self.ids = set(endpoints)
        self.matches = {}
        self.slots = {}
        self.inputs = []
        self.outputs = {}
        for pid, process in processes.items():
            slots = []
            for si, slot in enumerate(process['inputs']):
                candidates = set()
                for ci, choice in enumerate(slot['choices']):
                    key = match_key(choice)
                    if key not in self.matches:
                        self.matches[key] = tuple(choice_resources(connection, choice))
                    members = self.matches[key]
                    self.inputs.append((pid, si, ci, slot['role'], choice['match'], members))
                    candidates.update(members)
                slots.append(candidates)
                self.ids.update(candidates)
            self.slots[pid] = slots
            outputs = {output['resource_id'] for output in process['outputs']}
            self.outputs[pid] = outputs
            self.ids.update(outputs)

    def cycles(self):
        # A resource without a producing edge cannot belong to a cycle
        produced = {rid for outputs in self.outputs.values() for rid in outputs}
        adjacency = {'resource:' + rid: set() for rid in produced}
        for pid, outputs in self.outputs.items():
            node = 'process:' + pid
            adjacency[node] = {'resource:' + rid for rid in outputs}
            for slot in self.slots[pid]:
                for rid in slot & produced:
                    adjacency['resource:' + rid].add(node)
        return sorted(sorted(component) for component in cyclic_components(adjacency))

    def edges(self, retained):
        # Outputs are always embedded. Input identity includes both slot and choice.
        edges = [{'source': 'process:' + pid, 'target': 'resource:' + rid, 'role': 'output'}
                 for pid, outputs in self.outputs.items() for rid in outputs]
        grouped = []
        for pid, si, ci, role, match, members in self.inputs:
            target = 'process:' + pid
            before = len(edges)
            edges.extend({'source': 'resource:' + rid, 'target': target, 'role': role,
                          'slot_index': si, 'choice_index': ci} for rid in members if rid in retained)
            embedded = len(edges) - before
            if embedded < len(members):
                grouped.append({'process_id': pid, 'slot_index': si, 'choice_index': ci,
                                'mode': match['mode'], 'group_id': match.get('group_id'),
                                'candidate_count': len(members), 'embedded_candidate_count': embedded,
                                'omitted_candidate_count': len(members) - embedded,
                                'basis': 'expanded_matching_candidates',
                                'count_scope': 'resolved_members_in_full_trace_input_edges'})
        edges.sort(key=lambda e: (e['source'], e['target'], e['role'], e.get('slot_index', -1), e.get('choice_index', -1)))
        return edges, grouped


def _coverage(dataset, connection, paths, prepared_counts):
    coverage = [json.loads(row[0]) for row in connection.execute("SELECT payload FROM records WHERE collection='coverage' ORDER BY id")]
    if paths and not prepared_counts:
        prepared_counts = dataset._cache.ingredients.counts(connection)
    if not prepared_counts:
        coverage.append({'id': 'dataset:unavailable-counts', 'domain': 'trace.coverage', 'status': 'partial',
                         'records': 0, 'reason': 'Prepared unresolved input and output counts are unavailable',
                         'provenance': {'owner': 'Dataset'}})
    unsupported_count = prepared_counts.get('unresolved_inputs')
    if unsupported_count:
        coverage.append({"id": "dataset:unresolved-matching", "domain": "trace.matching", "status": "partial",
                         "records": unsupported_count, "reason": "Unsupported ingredient predicates can leave undiscovered routes in this snapshot",
                         "provenance": {"owner": "Dataset"}})
    unresolved_output_count = prepared_counts.get('unresolved_outputs')
    if unresolved_output_count:
        coverage.append({"id": "dataset:unresolved-outputs", "domain": "trace.outputs", "status": "partial",
                         "records": unresolved_output_count, "reason": "Unresolved dynamic outputs cannot establish material paths",
                         "provenance": {"owner": "Dataset"}})
    return coverage


def _sources(dataset, connection, ids):
    # Keep one resource's source evidence in memory, even for broad alternative slots
    rows = connection.execute('''SELECT DISTINCT links.resource_id,records.payload
        FROM source_outputs links JOIN records ON records.id=links.source_id
        WHERE records.collection='sources' AND links.resource_id IN (SELECT value FROM json_each(?))
        ORDER BY links.resource_id,records.id''', (_json(sorted(ids)),))
    for rid, group in groupby(rows, key=lambda row: row[0]):
        source_ids = []
        available = conditional = unknown = inventory = generation = rule = False
        for _, payload in group:
            source = json.loads(payload)
            source_ids.append(source['id'])
            for output in source['outputs']:
                if output['resource_id'] != rid:
                    continue
                if dataset._inventory_source_output(output):
                    inventory = True
                    available |= source['status'] == 'active' and not source['conditions']
                    conditional |= source['status'] in ('active', 'conditional')
                    unknown |= source['status'] == 'unknown'
                else:
                    generation |= output.get('resource_semantics') == 'generated_ore_block_not_mining_drop'
                    rule |= output.get('resource_semantics') == 'mined_item_rule_candidate'
        state = 'available' if available else 'conditional' if conditional else 'unresolved' if unknown else None
        yield rid, source_ids, state, generation and not inventory, rule and not inventory


def _leaves(dataset, connection, start_id, target_id, graph, processes, paths, coverage, cycles):
    unresolved = {pid for pid in processes if has_unresolved_input(connection, pid)}
    input_slots = graph.slots
    cyclic_resources = {node.removeprefix("resource:") for component in cycles for node in component if node.startswith("resource:")}
    unresolved_outputs = {output["resource_id"] for id in unresolved for output in processes[id]["outputs"]}
    for component in cycles:
        members = {node.removeprefix("resource:") for node in component if node.startswith("resource:")}
        if members & unresolved_outputs:
            unresolved_outputs.update(members)
    source_coverage = [record for record in coverage if any(term in record["domain"].lower() for term in ("acquisition", "source", "worldgen", "drop", "trade"))]
    incomplete_sources = not source_coverage or any(record["status"] != "complete" for record in source_coverage)

    unresolved_boundaries = unresolved_producers(connection, graph.ids)
    source_ids, source_states = {}, {}
    generation_only, rule_only = set(), set()
    for rid, ids, state, generation, rule in _sources(dataset, connection, graph.ids):
        source_ids[rid] = ids
        if state:
            source_states[rid] = state
        if generation:
            generation_only.add(rid)
        if rule:
            rule_only.add(rid)
    for rid in graph.ids:
        if rid not in source_states:
            uncertain = (incomplete_sources or rid in generation_only or rid in rule_only
                         or rid in unresolved_outputs or rid in unresolved_boundaries)
            source_states[rid] = 'unresolved' if uncertain else 'no_known_source'
    source_states[start_id] = 'assumed'

    grounded = {id for id, status in source_states.items() if status in ("assumed", "available", "conditional")}
    changed = True
    while changed:
        changed = False
        for process_id, record in processes.items():
            if process_id in unresolved or not all(not choices.isdisjoint(grounded) for choices in input_slots[process_id]):
                continue
            for output in record["outputs"]:
                if dataset._positive_output(output) and output["resource_id"] not in grounded:
                    grounded.add(output["resource_id"])
                    changed = True
    produced = {output["resource_id"] for process_id, record in processes.items() if process_id not in unresolved
                for output in record["outputs"] if dataset._positive_output(output)}
    needed = {id for slots in input_slots.values() for choices in slots for id in choices} | {start_id, target_id}
    path_resources = {id for path in paths for id in path["resource_ids"]}
    for resource_id in sorted(needed):
        if resource_id != start_id and resource_id in path_resources and resource_id in produced and (resource_id not in cyclic_resources or resource_id in grounded):
            continue
        leaf = {"resource_id": resource_id, "status": source_states[resource_id], "sources": source_ids.get(resource_id, [])}
        if resource_id in rule_only and leaf['status'] == 'unresolved':
            leaf['reason'] = 'A stochastic per-harvest rule describes potential products, not a jointly available inventory or a cycle seed'
        elif resource_id in cyclic_resources and resource_id not in grounded:
            leaf["reason"] = "A cycle needs an external acquisition source or an explicit supplied seed"
        elif resource_id in generation_only and leaf['status'] == 'unresolved':
            leaf['reason'] = 'Configured generation describes a world block, not a captured inventory acquisition or mining drop'
        elif (resource_id in unresolved_outputs or resource_id in unresolved_boundaries) and leaf["status"] == "unresolved":
            leaf["reason"] = "Producer inputs, matching or outputs are unresolved"
        yield leaf


def _embedded_ids(processes, paths, endpoints):
    retained = set(endpoints)
    retained.update(rid for path in paths for rid in path['resource_ids'])
    for process in processes.values():
        retained.update(choice['resource_id'] for slot in process['inputs'] for choice in slot['choices']
                        if choice.get('resource_id') is not None)
        retained.update(output['resource_id'] for output in process['outputs'])
    return retained


def _witness_ids(details):
    for detail in details:
        for window in detail.get('material_detours', []):
            witness = window['witness']
            yield from witness['required_start_stock']
            yield from witness['presence']
            for slots in witness['selections'].values():
                for selection in slots.values():
                    yield selection['resource_id']


def _resources(connection, ids, retained):
    # Missing canonical records are errors even when the caller omits their payloads
    if omitted := ids - retained:
        missing = connection.execute('''SELECT MIN(value) FROM json_each(?) AS requested
            WHERE NOT EXISTS (SELECT 1 FROM records WHERE collection='resources' AND id=requested.value)''',
            (_json(sorted(omitted)),)).fetchone()[0]
        if missing is not None:
            raise DatasetError(f"Unknown resources ID: {missing}")
    rows = connection.execute('''SELECT id,payload FROM records WHERE collection='resources'
        AND id IN (SELECT value FROM json_each(?))''', (_json(sorted(retained)),))
    resources = {rid: json.loads(payload) for rid, payload in rows}
    if len(resources) != len(retained):
        raise DatasetError(f"Unknown resources ID: {min(retained - resources.keys())}")
    return resources


def _compact(result, graph, grouped, omitted, view):
    resources = result['resources']
    retained = {r['id'] for r in resources}
    missing_anchors = retained - graph.ids
    returned_counts = {key: len(result[key]) for key in ('resources', 'edges', 'leaves')}
    full_counts = {'resources': len(graph.ids),
                   'edges': returned_counts['edges'] + sum(row['omitted_candidate_count'] for row in grouped),
                   'leaves': returned_counts['leaves'] + sum(omitted['statuses'].values())}
    cyclic_resources = {node[9:] for component in result['cycles'] for node in component if node.startswith('resource:')}
    presentation = {'view': 'compact', 'scope': 'dependency_spines_with_declared_choices_and_external_inputs',
                    'full_counts': full_counts, 'returned_counts': returned_counts,
                    'omitted_counts': {key: full_counts[key] - returned_counts[key] +
                                       (len(missing_anchors) if key == 'resources' else 0) for key in full_counts},
                    'added_declared_anchor_resource_count': len(missing_anchors),
                    'omitted_leaf_status_counts': dict(omitted['statuses']),
                    'omitted_leaf_reason_counts': dict(omitted['reasons']),
                    'omitted_leaf_source_ids': sorted(omitted['sources']),
                    'grouped_match_refs': grouped,
                    'cycle_reference_scope': 'full_node_ids_may_reference_unembedded_candidate_records',
                    'unembedded_cycle_resource_count': len(cyclic_resources - retained),
                    'notice': 'Expanded candidate members are omitted from presentation. No selected recipe records are omitted. '
                              'This remains a dependency spine with external input requirements.'}
    if view == 'concise':
        fields = ('material_facts', 'provenance')
        counts = {field: sum(field in row for row in resources) for field in fields}
        resources = [{key: value for key, value in row.items() if key not in fields} for row in resources]
        presentation.update(view='concise', resource_record_scope='resource_records_with_explicit_metadata_omissions',
                            omitted_resource_field_counts=counts,
                            resource_detail_notice='Resource material_facts and provenance are omitted. '
                                                   'Resolve exact resource IDs in the same snapshot for full records.')
    result.update(resources=resources, presentation=presentation)


def trace_graph(dataset, connection, request, snapshot, records, group_exclusions, tier_filter, prepared_counts):
    route, paths, search, limit_reasons, duplicates, branches = snapshot
    start_id, target_id = request['start_id'], request['target_id']
    path_selection, view = request['path_selection'], request['view']
    processes = {p['id']: p for p in records if p['executable'] is not False}
    endpoints = {start_id, target_id}
    graph = _Dependencies(connection, processes, endpoints)
    coverage = _coverage(dataset, connection, paths, prepared_counts)
    cycles = graph.cycles()
    retained = graph.ids if view == 'full' else _embedded_ids(processes, paths, endpoints)
    resources = _resources(connection, graph.ids, retained)
    ordering, details = dataset._path_evidence(connection, path_selection, paths, resources, processes, route, branches)
    detours = None
    if path_selection == 'material':
        detours = dataset._material_detours(paths, details, graph.ids, processes, graph.matches)
        extra = set(_witness_ids(details)) - retained
        if extra:
            resources.update((r['id'], r) for r in dataset._ordered_records(connection, 'resources', sorted(extra)))
    edges_list, grouped = graph.edges(resources)
    leaves = []
    omitted = {'statuses': Counter(), 'reasons': Counter(), 'sources': set()}
    for leaf in _leaves(dataset, connection, start_id, target_id, graph, processes, paths, coverage, cycles):
        if leaf['resource_id'] in resources:
            leaves.append(leaf)
        else:
            omitted['statuses'][leaf['status']] += 1
            if 'reason' in leaf:
                omitted['reasons'][leaf['reason']] += 1
            omitted['sources'].update(leaf['sources'])

    result = {
        'snapshot_id': dataset.snapshot_id, 'start_id': start_id, 'target_id': target_id,
        'resources': [resources[rid] for rid in sorted(resources)], 'processes': list(processes.values()),
        'edges': edges_list, 'leaves': leaves, 'cycles': cycles, 'truncated': bool(limit_reasons),
        'coverage': coverage, 'route': route, 'paths': paths, 'search': search,
        'limit_reasons': sorted(limit_reasons), 'duplicate_process_records': duplicates,
        'tier_filter': tier_filter, 'recipe_tiers': [dataset._recipe_tier(p) for p in processes.values()],
        'path_selection': path_selection, 'branch_coverage': branches, 'path_details': details,
        'group_exclusions': group_exclusions,
    }
    if ordering is not None:
        result['path_ordering'] = ordering
    if detours is not None:
        result['material_detour_analysis'] = detours
    result.update(dataset._trace_groups(connection, processes, paths, graph.matches))

    if view != 'full':
        _compact(result, graph, grouped, omitted, view)
    return result
