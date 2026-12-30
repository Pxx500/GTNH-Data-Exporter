"""Local evidence for empty traces. Never infer a missing route from a sample."""

from .matching import choice_resources, consumes


_SAMPLE_SIZE = 3


def _sample(dataset, connection, process, tier_filter, *, source=None, target=None):
    blockers = []
    row = {'process_id': process['id'], 'blockers': blockers}
    if process['executable'] is False:
        blockers.append('not_executable')
    if process['conditions'].get('dynamic_output') == 'unresolved':
        blockers.append('unresolved_output')
    if not dataset._tier_allowed(process, tier_filter):
        blockers.append('tier_excluded')
        tier = dataset._recipe_tier(process)
        row['recipe_tier'] = tier['name'] or tier['status']

    unresolved = set()
    if process['conditions'].get('dynamic_inputs') == 'unresolved':
        unresolved.add('dynamic_inputs')
    consumed = False
    for slot in process['inputs']:
        for choice in slot['choices']:
            match = choice['match']
            if match['mode'] == 'native_unknown':
                unresolved.add('native_unknown')
            elif match['mode'] == 'unified' and not match.get('group_id'):
                unresolved.add('unified_without_group')
            elif not consumed and consumes(slot, choice):
                # A supported predicate on a producer need not have any captured members
                consumed = source is None or bool(choice_resources(connection, choice, candidate_id=source))
    if unresolved:
        row['unresolved_inputs'] = sorted(unresolved)
    if not consumed:
        blockers.append('no_consumed_match' if source is not None else 'no_supported_consumed_predicate')
    if not any(dataset._positive_output(output) for output in process['outputs']
               if target is None or output['resource_id'] == target):
        blockers.append('no_positive_output')
    return row


def _endpoint(dataset, connection, ids, tier_filter, **endpoint):
    records = dataset._ordered_records(connection, 'processes', ids[:_SAMPLE_SIZE])
    return {'samples': [_sample(dataset, connection, p, tier_filter, **endpoint) for p in records],
            'has_more': len(ids) > _SAMPLE_SIZE}


def diagnose(dataset, connection, request, required, excluded, tier_filter, search, limits):
    start, target = request['start_id'], request['target_id']
    blockers = []
    result = {'status': 'bounded' if limits else 'not_found', 'blockers': blockers}
    if start in excluded:
        blockers.append('start_excluded')
    if target in excluded:
        blockers.append('target_excluded')
    if required & excluded:
        blockers.append('required_resource_excluded')
        result['conflicting_resource_id'] = min(required & excluded)
    if start == target and required - {start}:
        blockers.append('same_endpoint_requires_intermediate')
        result['required_intermediate_id'] = min(required - {start})
    if search['terminal_artifacts']['endpoint_compatibility'] == 'incompatible':
        blockers.append('terminal_endpoints_incompatible')
    if blockers:
        return result

    result['scope'] = ('Samples check only indexed endpoint declarations and tier. Path filters can narrow results. '
                       'Unresolved declarations can hide routes.')
    filters = [key for key in ('required_resource_ids', 'excluded_resource_ids', 'excluded_group_ids') if request[key]]
    if tier_filter['active']:
        filters.append('tier_filter')
    if request['terminal_artifact_policy'] != 'allow':
        filters.append('terminal_artifact_policy')
    if filters:
        result['active_filters'] = filters

    clause, values = dataset._cache.ingredients.using_clause(connection, start)
    consumers = [row[0] for row in connection.execute(
        "SELECT id FROM records WHERE collection='processes' AND " + clause + ' ORDER BY id LIMIT ?',
        (*values, _SAMPLE_SIZE + 1))]
    producers = [row[0] for row in connection.execute(
        'SELECT DISTINCT process_id FROM outputs WHERE resource_id=? ORDER BY process_id LIMIT ?',
        (target, _SAMPLE_SIZE + 1))]
    result['start_inputs'] = _endpoint(dataset, connection, consumers, tier_filter, source=start)
    result['target_outputs'] = _endpoint(dataset, connection, producers, tier_filter, target=target)
    if not consumers:
        blockers.append('no_matched_start_input')
    if not producers:
        blockers.append('no_indexed_target_output')

    # Literal anchors in unresolved predicates are leads, never matches
    references = connection.execute("""
        SELECT DISTINCT process_id FROM inputs WHERE resource_id=?
            AND (mode='native_unknown' OR (mode='unified' AND group_id IS NULL))
        ORDER BY process_id LIMIT ?
    """, (start, _SAMPLE_SIZE))
    ids = [row[0] for row in references]
    if ids:
        result['unresolved_start_reference_samples'] = ids
    return result
