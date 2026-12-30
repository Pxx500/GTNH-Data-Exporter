"""Discover bounded producer variants with the same predicate and scope rules as Dataset."""

import json
from collections import Counter, deque
from itertools import product

from .artifacts import DatasetError, _json
from .balance import native_projection_issue
from .matching import accounting_key, choice_resources, match_key


def _producers(connection, resource_id, preferred, priorities):
    # Rank only producers of this resource. A global list of every process
    # consuming a common feed or coproduct can dwarf the candidate set.
    order, parameters = [], [resource_id]
    if preferred:
        order.append("id IN (SELECT value FROM json_each(?)) DESC")
        parameters.append(_json(preferred))
    # Unary + keeps SQLite from probing input_resource for every ID in
    # a large set. Read the few inputs of the current process instead.
    # Both sides of the membership test are text resource IDs.
    for ids in priorities:
        if ids:
            order.append("""EXISTS (SELECT 1 FROM inputs WHERE process_id=records.id
                            AND +resource_id IN (SELECT value FROM json_each(?))) DESC""")
            parameters.append(_json(sorted(ids)))
    order.extend(("json_array_length(payload,'$.inputs')", "id"))
    return connection.execute("""SELECT id,payload FROM records WHERE collection='processes'
        AND id IN (SELECT process_id FROM outputs WHERE resource_id=?) ORDER BY """ + ','.join(order), parameters)


def _input_options(connection, process, selections, choice_cache, excluded_ids, exclude):
    """Preserve native choice indices and charge each concrete predicate expansion once."""
    options, work = [], 0
    if set(selections) - {str(si) for si in range(len(process['inputs']))}:
        raise DatasetError('Unknown network input slot')
    for si, slot in enumerate(process['inputs']):
        available, effects = [], set()
        requested = selections.get(str(si))
        if requested is not None and (not isinstance(requested, dict)
                or set(requested) != {'choice_index', 'resource_id'} or type(requested['choice_index']) is not int
                or not isinstance(requested['resource_id'], str)):
            raise DatasetError('Invalid network input selection')
        for ci, c in enumerate(slot['choices']):
            if requested is not None and ci != requested['choice_index']:
                continue
            key = match_key(c)
            if key not in choice_cache:
                choice_cache[key] = choice_resources(connection, c)
                work += len(choice_cache[key])
            for concrete in choice_cache[key]:
                if requested is not None and concrete != requested['resource_id']:
                    continue
                if concrete in excluded_ids:
                    exclude('resource_scope', concrete)
                    continue
                effect = accounting_key(slot, c, concrete)
                if effect not in effects:
                    effects.add(effect)
                    available.append({'choice_index': ci, 'resource_id': concrete})
        if requested is not None and not available:
            raise DatasetError('Selected network input does not match its declared predicate or scope')
        if not available:
            exclude('unresolved_input', process['id'])
            return None, work
        available.sort(key=lambda c: (c['resource_id'] != slot['choices'][c['choice_index']].get('resource_id'),
                                      c['choice_index'], c['resource_id']))
        options.append(available)
    return options, work


def _variant(process, selected, counts):
    pid = process['id']
    index = counts[pid]
    counts[pid] += 1
    accounting = json.loads(_json(process))
    for si, choice in enumerate(selected):
        accounting['inputs'][si]['choices'][choice['choice_index']].update(
            resource_id=choice['resource_id'], match={'mode': 'exact', 'nbt_sensitive': True})
    return {'variant_id': f'{pid}:v{index}', 'process_id': pid, 'process': accounting,
            'selections': {str(si): c for si, c in enumerate(selected)}}


def discover(dataset, target_id, *, allowed_feed_ids, selections, scope, max_depth, max_processes,
             max_variants, max_resources, min_tier, max_tier, unknown_tier_policy, preferred_process_ids):
    for key, value, maximum in (('max_depth', max_depth, 20), ('max_processes', max_processes, 1000),
                                ('max_variants', max_variants, 512), ('max_resources', max_resources, 2000)):
        if type(value) is not int or not 1 <= value <= maximum:
            raise DatasetError(f'{key} must be between 1 and {maximum}')
    if selections is not None and (not isinstance(selections, dict) or any(not isinstance(v, dict) for v in selections.values())):
        raise DatasetError('selections must map process IDs to slot selections')
    selections = selections or {}
    tiers = dataset._tier_filter(min_tier, max_tier, unknown_tier_policy)
    variants, records, variant_counts = [], {}, Counter()
    counts, examples, reasons = {}, [], set()
    work, work_limit, examined = 0, 50000, 0

    def exclude(reason, id, detail=None):
        counts[reason] = counts.get(reason, 0) + 1
        if len(examples) < 50:
            examples.append({'reason': reason, 'id': id})
            if detail:
                examples[-1]['detail'] = detail

    with dataset._connect() as connection:
        dataset._record(connection, 'resources', target_id)
        feeds = dataset._resource_ids(connection, allowed_feed_ids, 'allowed_feed_ids')
        if len(feeds | {target_id}) > max_resources:
            raise DatasetError('max_resources must accommodate the target and all allowed feeds')
        clause, values = dataset._scope_clause(connection, scope)
        excluded_ids = dataset._excluded_resources(connection, clause, values)
        if target_id in excluded_ids or not feeds.isdisjoint(excluded_ids):
            raise DatasetError('Target and allowed feeds must be inside the analysis scope')
        for pid in selections:
            dataset._record(connection, 'processes', pid)
        preferred = list(preferred_process_ids or [])
        for pid in preferred:
            dataset._record(connection, 'processes', pid)
        queue, seen, choice_cache = deque([(target_id, 0, None)]), {target_id}, {}
        included = {target_id} | feeds
        deferred = deque()
        coproducts = set()
        checked = set()
        while queue and not reasons & {'candidate_process_limit', 'candidate_variant_limit', 'candidate_work_limit', 'candidate_resource_limit'}:
            rid, depth, rows = queue.popleft()
            if rid in feeds:
                continue
            if depth >= max_depth:
                reasons.add('candidate_depth')
                continue
            if rows is None:
                priorities = (feeds, coproducts) if rid == target_id else (coproducts, feeds)
                rows = _producers(connection, rid, preferred, priorities)
            row = next(rows, None)
            if row is None:
                continue
            queue.append((rid, depth, rows))
            pid = row['id']
            if pid in checked:
                continue
            examined += 1
            work += 1
            if work > work_limit:
                reasons.add('candidate_work_limit')
                break
            p = json.loads(row['payload'])
            if not any(o['resource_id'] == rid and dataset._positive_output(o) for o in p['outputs']):
                continue
            checked.add(pid)
            if any(o['resource_id'] in excluded_ids for o in p['outputs']):
                exclude('output_resource_scope', pid)
                continue
            issue = native_projection_issue(p)
            if issue:
                exclude('unsupported_process', pid, issue['reason'])
                continue
            conditions = p['conditions']
            if (p['executable'] is not True or conditions.get('dynamic_inputs') == 'unresolved'
                    or conditions.get('dynamic_output') == 'unresolved'
                    or conditions.get('enabled') is False or conditions.get('fake') is True):
                exclude('unsupported_process', pid)
                continue
            if p['family'] in (scope or {}).get('excluded_family_ids', []):
                exclude('family_scope', pid)
                continue
            if not dataset._tier_allowed(p, tiers):
                exclude('tier', pid)
                continue
            options, matching_work = _input_options(connection, p, selections.get(pid, {}), choice_cache,
                                                     excluded_ids, exclude)
            work += matching_work
            if work > work_limit:
                reasons.add('candidate_work_limit')
                break
            if options is None:
                continue
            if len(records) >= max_processes:
                reasons.add('candidate_process_limit')
                break
            # First admit one complete producer variant. Defer its remaining OR
            # variants so one ore group cannot consume the whole closure budget.
            combinations = iter(product(*options))
            selected = next(combinations)
            deferred.append((p, combinations))
            if len(variants) >= max_variants:
                reasons.add('candidate_variant_limit')
                break
            candidate_resources = {c['resource_id'] for c in selected} | {o['resource_id'] for o in p['outputs']}
            if len(included | candidate_resources) > max_resources:
                reasons.add('candidate_resource_limit')
                break
            included.update(candidate_resources)
            variants.append(_variant(p, selected, variant_counts))
            records[pid] = p
            coproducts.update(o['resource_id'] for o in p['outputs'] if dataset._positive_output(o))
            for c in selected:
                child = c['resource_id']
                if child not in seen:
                    seen.add(child)
                    queue.append((child, depth + 1, None))
        while deferred and len(variants) < max_variants and not reasons & {'candidate_process_limit', 'candidate_work_limit', 'candidate_resource_limit'}:
            p, combinations = deferred.popleft()
            selected = next(combinations, None)
            if selected is None:
                continue
            candidate_resources = {c['resource_id'] for c in selected}
            if len(included | candidate_resources) > max_resources:
                reasons.add('candidate_resource_limit')
                break
            included.update(candidate_resources)
            for c in selected:
                if c['resource_id'] not in seen and c['resource_id'] not in feeds:
                    reasons.add('candidate_alternative_closure')
            variants.append(_variant(p, selected, variant_counts))
            deferred.append((p, combinations))
        if deferred and len(variants) >= max_variants:
            # Only a remaining concrete combination proves this bound truncated.
            if any(next(combinations, None) is not None for _, combinations in deferred):
                reasons.add('candidate_variant_limit')
        resources = list(dataset._ordered_records(connection, 'resources', sorted(included)))
        gids = {c['match']['group_id'] for p in records.values() for s in p['inputs'] for c in s['choices'] if c['match'].get('group_id')}
        groups = list(dataset._ordered_records(connection, 'groups', sorted(gids)))
    return {'snapshot_id': dataset.snapshot_id, 'target_id': target_id, 'allowed_feed_ids': sorted(feeds),
            'variants': variants, 'resources': resources, 'groups': groups,
            'processes': records,
            'scope': scope or {}, 'tier_filter': tiers, 'exclusions': {'counts': counts, 'examples': examples,
                'count_semantics': 'Producer exclusions count records. Resource exclusions count candidate input-reference events'},
            'search': {'examined_processes': examined, 'processes': len(records), 'variants': len(variants),
                'resources': len(resources), 'expansion_work': work, 'work_limit': work_limit,
                'max_depth': max_depth, 'max_processes': max_processes, 'max_variants': max_variants, 'max_resources': max_resources},
            'limit_reasons': sorted(reasons), 'coverage_complete': not reasons and not counts,
            'scope_semantics': 'bounded_required_input_neighborhood_not_global_reachability'}
