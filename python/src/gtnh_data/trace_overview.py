"""Path-first recipe inspection without constructing a graph of alternative inputs."""

from .balance import native_projection_issue


def _recipe(dataset, process):
    row = {key: process[key] for key in ('id', 'family', 'executable', 'eu_per_tick', 'duration_ticks')}
    tier = dataset._recipe_tier(process)
    row.update(recipe_tier=tier['name'] or tier['status'], input_slots=len(process['inputs']),
               output_count=len(process['outputs']))
    issue = native_projection_issue(process)
    if issue:
        row['projection_issue'] = issue
    for key in ('dynamic_inputs', 'dynamic_output', 'fake', 'enabled'):
        flag = process['conditions'].get(key)
        if flag == 'unresolved' or (key == 'fake' and flag is True) or (key == 'enabled' and flag is False):
            row[key] = flag
    return row


def _path_summary(detail):
    summary = {k: detail[k] for k in ('path_index', 'material_continuity', 'target_slot_index')}
    if detail['byproduct_steps']:
        summary['secondary_output_process_ids'] = [step['process_id'] for step in detail['byproduct_steps']]
    if detail['input_category_hints']:
        summary['crafting_tool_category_steps'] = [hint['step_index'] for hint in detail['input_category_hints']]
    return summary


def overview(dataset, connection, request, snapshot, records, group_exclusions, tier_filter, counts):
    """Keep ordered witnesses and bounds. An omitted cofeed is never an inferred free input."""
    route, paths, search, limits, duplicates, branches = snapshot
    processes = {p['id']: p for p in records}
    ids = {request['start_id'], request['target_id']}
    ids.update(rid for path in paths for rid in path['resource_ids'])
    resources = {r['id']: r for r in dataset._ordered_records(connection, 'resources', sorted(ids))}
    selection = request['path_selection']
    ordering, details = dataset._path_evidence(connection, selection, paths, resources, processes, route, branches)
    progress = {key: search[key] for key in ('examined_processes', 'limit', 'examined_states', 'state_limit',
                'expansion_work', 'work_limit', 'enumeration_work', 'enumeration_limit', 'truncated') if key in search}
    if 'terminal_artifacts' in search:
        progress['terminal_artifacts'] = {key: value for key, value in search['terminal_artifacts'].items()
            if key in ('policy', 'recognition_status', 'endpoint_compatibility', 'blocked_edges', 'unknown_resources')}
    if 'requirement_classes' in search:
        progress['requirement_classes'] = {key: search['requirement_classes'][key]
            for key in ('known_classes', 'represented_classes', 'unresolved_jobs', 'represented_unresolved_jobs')}
    coverage = dict(connection.execute("""
        SELECT json_extract(payload,'$.status'), COUNT(*) FROM records WHERE collection='coverage' GROUP BY 1
    """))
    result = {
        'snapshot_id': dataset.snapshot_id, 'start_id': request['start_id'], 'target_id': request['target_id'],
        'route': route, 'paths': paths, 'path_selection': selection, 'search': progress,
        'limit_reasons': sorted(limits), 'truncated': bool(limits), 'tier_filter': tier_filter,
        'group_exclusions': group_exclusions,
        'resources': [{key: r[key] for key in ('id', 'display_name', 'kind')} for r in resources.values()],
        'processes': [_recipe(dataset, p) for p in processes.values()],
        'path_details': [_path_summary(detail) for detail in details],
        'coverage': {'capture_status_counts': coverage,
                     'unresolved_inputs': counts.get('unresolved_inputs'),
                     'unresolved_outputs': counts.get('unresolved_outputs')},
        'presentation': {'view': 'overview', 'scope': 'dependency_paths_only',
            'duplicate_recipe_count': sum(len(row['duplicate_ids']) for row in duplicates),
            'limitations': 'Paths omit cofeeds, predicates, conditions, cycles and sources. '
                           'Unresolved declarations can hide routes. No execution or balance is proven.',
            'inspect': ('Use get_processes(ids=process_ids, path_resource_ids=resource_ids) or view=compact.'
                        if paths else 'Check diagnostics and limit_reasons. Inspect sampled IDs with get_processes.')}}
    if ordering is not None:
        result['path_ordering'] = {'policy': ordering['policy'], 'changed': ordering['changed']}
    return result
