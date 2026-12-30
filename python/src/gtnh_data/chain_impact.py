"""Compare bounded dependency witnesses against the opposite capture's declarations."""

from collections import Counter

from .dataset import DatasetError, _json
from .matching import accounting_key, choice_resources
from .snapshot_comparison import PRODUCER_LIMIT, _Capture, _step


INSPECTION_LIMIT = 50000
OPTION_LIMIT = 4096
SLOT_LIMIT = 5


def _options(capture, slot):
    """Expand a changed slot once per distinct predicate, preserving the ledger effect."""
    options, predicates, visited = {}, {}, set()
    remaining = OPTION_LIMIT
    for choice in slot['choices']:
        match = choice['match']
        grouped = match['mode'] in ('ore_dict', 'unified')
        anchor = choice.get('resource_id')
        if match['mode'] == 'native_unknown' or (grouped and not match.get('group_id')) or (not grouped and anchor is None):
            return None
        # NBT-insensitive group aliases can repeat one large predicate hundreds of times
        predicate = (_json(match), None if grouped and not match.get('nbt_sensitive') else anchor)
        effect = accounting_key(slot, choice, predicate)
        if effect in visited:
            continue
        visited.add(effect)
        if predicate not in predicates:
            ids = choice_resources(capture.connection, choice, limit=remaining + 1)
            if len(ids) > remaining:
                return None
            predicates[predicate] = ids
        remaining -= len(predicates[predicate])
        if remaining < 0:
            return None
        for rid in predicates[predicate]:
            key = accounting_key(slot, choice, capture.symbol(rid))
            options[key] = rid
    return options


def _resource(capture, opposite, rid):
    row = capture.dataset._record(capture.connection, 'resources', rid)
    return {'resource_id': rid, 'display_name': row['display_name'], 'registry_name': row['registry_name'],
            'metadata': row.get('metadata'), 'other_resource_id': opposite.resolve(capture.identity(rid))}


def _only(left, right, options, opposite):
    keys = [k for k in options if k not in opposite]
    samples = []
    for key in keys[:5]:
        _, amount, chance = key
        samples.append(dict(_resource(left, right, options[key]), amount=amount,
                            consumption_chance=str(chance) if chance is not None else None))
    return {'count': len(keys), 'samples': samples}


def _slots(left, right, before, after):
    old, new = before['inputs'], after['inputs']
    changed = []
    for i in range(max(len(old), len(new))):
        if i >= min(len(old), len(new)):
            changed.append({'slot_index': i, 'status': 'only_here' if i >= len(new) else 'only_there'})
            continue
        if _json(left.input_slot(old[i])) == _json(right.input_slot(new[i])):
            continue
        row = {'slot_index': i, 'roles': [old[i]['role'], new[i]['role']],
               'choice_counts': [len(old[i]['choices']), len(new[i]['choices'])]}
        changed.append(row)
    for row in changed[:SLOT_LIMIT]:
        if 'status' in row:
            continue
        i = row['slot_index']
        a, b = _options(left, old[i]), _options(right, new[i])
        if a is None or b is None:
            row['status'] = 'unresolved_or_option_limit'
        elif a.keys() == b.keys() and old[i]['role'] == new[i]['role']:
            row['status'] = 'same_captured_options'
        else:
            row.update(status='different_captured_options', only_here=_only(left, right, a, b),
                       only_there=_only(right, left, b, a))
    return {'samples': changed[:SLOT_LIMIT], 'omitted': max(0, len(changed) - SLOT_LIMIT)}


def _outputs(left, right, before, after):
    def summary(capture, other, rows, index):
        if index >= len(rows):
            return None
        row = rows[index]
        return dict(_resource(capture, other, row['resource_id']), amount=row['amount'], chance=row['chance'])

    changed = []
    for i in range(max(len(before), len(after))):
        if i < min(len(before), len(after)):
            if _json(left.output(before[i])) == _json(right.output(after[i])):
                continue
        changed.append(i)
    return {'samples': [{'output_index': i, 'here': summary(left, right, before, i),
                         'there': summary(right, left, after, i)} for i in changed[:SLOT_LIMIT]],
            'omitted': max(0, len(changed) - SLOT_LIMIT)}


def _source(capture, pid):
    evidence = capture.dataset.inspect_process_source(pid)
    return {'class': evidence['implementation_class'], 'search_terms': evidence['search_terms'][:4],
            'registration': evidence['registration']['status'],
            'artifact': {k: v for k, v in evidence['artifact'].items() if k in ('role', 'mod_id', 'version', 'status')}}


def _without_native_text(metadata):
    return {key: {k: v for k, v in value.items() if k != 'native_text'}
            if isinstance(value, dict) and value.get('status') == 'uninterpreted' else value
            for key, value in metadata.items()}


def _detail(left, right, step):
    result = dict(step, source=_source(left, step['process_id']))
    candidates = result.pop('candidates', [])
    if not candidates:
        return result
    candidate = candidates[0]
    result['candidate_ids'] = [c['id'] for c in candidates]
    if 'different_fields' not in candidate:
        result['comparison'] = 'other_family_only'
        return result
    if len(candidates) > 1 and len(candidates[1].get('different_fields', ())) == len(candidate['different_fields']):
        result['comparison'] = 'ambiguous_candidates'
        return result
    result.update(comparison='fewest_different_fields_in_family', candidate=candidate,
                  other_source=_source(right, candidate['id']))
    before = left.dataset._record(left.connection, 'processes', step['process_id'])
    after = right.dataset._record(right.connection, 'processes', candidate['id'])
    changed = candidate['different_fields']
    if 'inputs' in changed:
        # Compare normalized references, then resolve original predicates in their own capture
        result['input_slots'] = _slots(left, right, before, after)
    if 'outputs' in changed:
        result['output_changes'] = _outputs(left, right, before['outputs'], after['outputs'])
    if 'conditions' in changed:
        a, b = left.conditions(before), right.conditions(after)
        keys = sorted(k for k in a.keys() | b.keys() if k not in a or k not in b or _json(a[k]) != _json(b[k]))
        result['condition_keys'] = keys[:8]
        result['omitted_condition_keys'] = max(0, len(keys) - 8)
        if (keys == ['native_metadata'] and isinstance(a.get('native_metadata'), dict)
                and isinstance(b.get('native_metadata'), dict)
                and _json(_without_native_text(a['native_metadata'])) == _json(_without_native_text(b['native_metadata']))):
            result['condition_evidence'] = 'uninterpreted_native_text_only'
    for key in ('duration_ticks', 'eu_per_tick', 'amperage', 'executable'):
        if key in changed:
            result[key] = [before[key], after[key]]
    return result


def _direction(left, right, start, target, settings, limit):
    trace = left.dataset.trace_processes(start_id=start, target_id=target, view='overview', **settings)
    result = {'snapshot_id': left.dataset.snapshot_id, 'start_id': start, 'target_id': target,
              'route_status': trace['route']['status'], 'limit_reasons': trace['limit_reasons'],
              'path_count': len(trace['paths'])}
    if not trace['paths']:
        return dict(result, diagnostics=trace['diagnostics'], path_counts={}, step_counts={}, distinct_steps=0,
                    inspected_producers=0, findings=[], omitted_findings=0)
    mapped, probes = {}, {}
    paths, occurrences = Counter(), Counter()
    inspected = 0

    def resolve(rid):
        if rid not in mapped:
            mapped[rid] = right.resolve(left.identity(rid))
        return mapped[rid]

    for index, path in enumerate(trace['paths']):
        resources = path['resource_ids']
        statuses = set()
        for position, pid in enumerate(path['process_ids']):
            a, b = resources[position:position + 2]
            key = (pid, a, b)
            if key not in probes:
                other = [resolve(a), resolve(b)]
                step = _step(left, right, pid, a, b, other, 3, inspection_budget=INSPECTION_LIMIT - inspected)
                inspected += step.pop('examined', 0)
                step.update(input_id=a, output_id=b, other_resource_ids=other, path_indices=[], first_step_index=position)
                probes[key] = step
            step = probes[key]
            if not step['path_indices'] or step['path_indices'][-1] != index:
                step['path_indices'].append(index)
            occurrences[step['status']] += 1
            statuses.add(step['status'])
        if statuses & {'producer_limit', 'inspection_limit'}:
            paths['incomplete'] += 1
        elif statuses & {'no_matching_transition', 'resource_identity_absent'}:
            paths['missing_transition'] += 1
        elif 'other_transitions' in statuses:
            paths['different_declaration'] += 1
        else:
            paths['matched'] += 1
    findings = [step for step in probes.values() if step['status'] != 'declaration_found']
    findings.sort(key=lambda s: (s['status'] == 'other_transitions', -len(s['path_indices'])))
    return dict(result, path_counts=dict(paths), step_counts=dict(occurrences), distinct_steps=len(probes),
                inspected_producers=inspected, findings=[_detail(left, right, row) for row in findings[:limit]],
                omitted_findings=max(0, len(findings) - limit))


def analyze(before, after, start, target, limit, **settings):
    for name, value in (('limit', limit), ('max_paths', settings['max_paths'])):
        if type(value) is not int or not 1 <= value <= 20:
            raise DatasetError(f'{name} must be an integer from 1 to 20')
    if not all(isinstance(rid, str) and rid.strip() for rid in (start, target)):
        raise DatasetError('start_id and target_id must be resource IDs')
    with before._connect() as a, after._connect() as b:
        symbols = {}
        left, right = _Capture(before, a, symbols), _Capture(after, b, symbols)
        mapped = [right.resolve(left.identity(rid)) for rid in (start, target)]
        result = {'snapshot_id': before.snapshot_id, 'other_snapshot_id': after.snapshot_id,
                  'settings': settings, 'producer_limit': PRODUCER_LIMIT, 'inspection_limit': INSPECTION_LIMIT,
                  'option_limit': OPTION_LIMIT,
                  'scope': 'Selected paths checked against opposite declarations. Candidate pairs are leads, '
                           'not proven edits or executable replacements. Capture coverage and native text may differ.'}
        result['forward'] = _direction(left, right, start, target, settings, limit)
        if None in mapped:
            result['reverse'] = {'snapshot_id': after.snapshot_id, 'start_id': mapped[0], 'target_id': mapped[1],
                                 'route_status': 'endpoint_identity_absent'}
        else:
            result['reverse'] = _direction(right, left, *mapped, settings, limit)
        return result
