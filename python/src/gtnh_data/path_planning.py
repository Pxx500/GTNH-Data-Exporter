"""Resolve selected recipe paths and account for their shared material and startup stock."""

import json
from fractions import Fraction
from math import lcm

from .artifacts import DatasetError, _json
from .balance import ledger_json, net_ledger, quantity, witness_ledger
from .matching import accounting_key, choice_resources, consumes, match_key


def _selection_map(value):
    if value is None:
        return {}
    if not isinstance(value, dict) or any(not isinstance(pid, str) or not isinstance(slots, dict)
                                         for pid, slots in value.items()):
        raise DatasetError('selections must map process IDs to input-slot selections')
    return value


def _validate_slots(dataset, connection, selections):
    for pid, slots in selections.items():
        record = dataset._record(connection, 'processes', pid)
        valid = {str(i) for i in range(len(record['inputs']))}
        if any(isinstance(i, bool) or not isinstance(i, (str, int)) or str(i) not in valid for i in slots):
            raise DatasetError(f'Invalid input slot selection for {pid}')


def _feed_scale(steps, units, feed, supply):
    """Largest positive path scale funded at every prefix, including fixed presence."""
    lower, upper = Fraction(), None
    balance = Fraction()
    for step in steps:
        unit, runs = units[step['process_id']], step['runs']
        fixed = unit['presence'].get(feed, 0)
        # fixed + scale * (gross requirement - earlier net supply) <= supply
        debit = (unit['requirements'].get(feed, 0) - fixed) * runs - balance
        if debit > 0:
            limit = (supply - fixed) / debit
            upper = limit if upper is None else min(upper, limit)
        elif debit < 0:
            lower = max(lower, (supply - fixed) / debit)
        elif fixed > supply:
            return None
        balance += unit['net'].get(feed, 0) * runs
    # The first step must consume the selected feed
    return upper if upper is not None and upper > 0 and upper >= lower else None


def _selected_path(dataset, connection, path, selections, preferred_input=None, *, captured=None):
    if not isinstance(path, dict) or set(path) != {'resource_ids', 'process_ids'}:
        raise DatasetError('main_path must contain resource_ids and process_ids')
    resource_ids, process_ids = path['resource_ids'], path['process_ids']
    if (not isinstance(resource_ids, list) or not isinstance(process_ids, list)
            or not 1 <= len(process_ids) <= 64 or len(resource_ids) != len(process_ids) + 1
            or any(not isinstance(id, str) or not id for id in resource_ids + process_ids)
            or len(set(resource_ids)) != len(resource_ids) or len(set(process_ids)) != len(process_ids)):
        raise DatasetError('A selected path must be a complete simple path of 1 to 64 processes')
    for id in resource_ids:
        if captured is None:
            dataset._record(connection, 'resources', id)
        elif id not in captured['resources']:
            raise DatasetError(f'No captured resource {id}')
    records, selected, unsupported = {}, {}, []
    for index, id in enumerate(process_ids):
        raw = dataset._record(connection, 'processes', id) if captured is None else captured['processes'][id]
        previous, following = resource_ids[index:index + 2]
        if (raw['executable'] is False or raw['conditions'].get('dynamic_output') == 'unresolved'
                or not any(o['resource_id'] == following and dataset._positive_output(o) for o in raw['outputs'])):
            raise DatasetError(f'{id} does not establish the selected material output')
        if any(raw['conditions'].get(k) == 'unresolved' for k in ('dynamic_inputs', 'dynamic_output')):
            unsupported.append({'process_id': id, 'reason': 'Native dynamic recipe semantics are unresolved'})
        narrowed = json.loads(_json(raw))
        selected[id] = {}
        flow_slots = 0
        unresolved_flow = False
        for slot_index, slot in enumerate(raw['inputs']):
            candidates = [set(choice_resources(connection, c) if captured is None else captured['matching_candidates'][
                            match_key(c)]) if c['match']['mode'] != 'native_unknown'
                          and (c['match']['mode'] not in ('unified', 'ore_dict') or c['match'].get('group_id')) else set()
                          for c in slot['choices']]
            requested = selections.get(id, {}).get(str(slot_index), selections.get(id, {}).get(slot_index))
            flow_matches = [i for i, c in enumerate(slot['choices']) if consumes(slot, c)
                            and previous in candidates[i]]
            if requested is None:
                if len({accounting_key(slot, slot['choices'][i], previous) for i in flow_matches}) == 1:
                    requested = {'choice_index': flow_matches[0], 'resource_id': previous}
                elif not flow_matches and preferred_input is not None and slot['role'] == 'consume':
                    matches = [i for i, c in enumerate(slot['choices']) if consumes(slot, c) and preferred_input in candidates[i]]
                    if len({accounting_key(slot, slot['choices'][i], preferred_input) for i in matches}) == 1:
                        requested = {'choice_index': matches[0], 'resource_id': preferred_input}
                if requested is None and len(slot['choices']) == 1 and slot['choices'][0]['match']['mode'] == 'exact':
                    requested = {'choice_index': 0, 'resource_id': slot['choices'][0].get('resource_id')}
            if requested is None:
                unresolved_flow = unresolved_flow or bool(flow_matches)
                unsupported.append({'process_id': id, 'reason': f'Input slot {slot_index} needs an explicit concrete OR/group selection'})
                continue
            if not isinstance(requested, dict) or set(requested) != {'choice_index', 'resource_id'}:
                raise DatasetError('Each input selection must contain choice_index and resource_id')
            ci, rid = requested['choice_index'], requested['resource_id']
            if type(ci) is not int or not 0 <= ci < len(slot['choices']) or not isinstance(rid, str):
                raise DatasetError('Invalid concrete input selection')
            if captured is None:
                dataset._record(connection, 'resources', rid)
            elif rid not in captured['resources']:
                raise DatasetError(f'No captured resource {rid}')
            if rid not in candidates[ci]:
                raise DatasetError(f'{rid} does not match {id} input slot {slot_index}')
            if consumes(slot, slot['choices'][ci]) and rid == previous:
                flow_slots += 1
            selected[id][str(slot_index)] = dict(requested)
            narrowed_choice = dict(slot['choices'][ci], resource_id=rid,
                                   match={'mode': 'exact', 'nbt_sensitive': True})
            narrowed['inputs'][slot_index]['choices'] = [narrowed_choice]
        if not flow_slots and not unresolved_flow:
            raise DatasetError(f'{id} does not consume the selected preceding resource')
        # Input matching belongs here. Accounting receives resolved concrete facts.
        records[id] = narrowed
    return records, selected, unsupported


def path_plan(dataset, connection, path, first_runs, selections, yield_mode, preferred_input=None, *,
              captured=None, integer_batches=False, feed_available=None):
    records, selected, unsupported = _selected_path(dataset, connection, path, selections, preferred_input, captured=captured)
    result = {'status': 'unsupported', 'executions': [], 'selected_inputs': selected,
              'ledger': None, 'startup': None, 'unsupported': unsupported,
              'native_executability': {id: record['executable'] for id, record in records.items()},
              'machine_conditions': {id: record['conditions'] for id, record in records.items()},
              'execution_scope': 'selected_material_accounting_not_machine_execution'}
    if unsupported:
        return result, records, []
    units = {id: net_ledger(records, {id: 1}, yield_mode=yield_mode) for id in path['process_ids']}
    for unit in units.values():
        unsupported.extend(unit['unsupported'])
    if unsupported:
        return result, records, []
    steps, count = [], first_runs
    for index, id in enumerate(path['process_ids']):
        incoming, outgoing = path['resource_ids'][index:index + 2]
        required = units[id]['consumed'].get(incoming, Fraction())
        produced = units[id]['produced'].get(outgoing, Fraction())
        if required <= 0 or produced <= 0:
            unsupported.append({'process_id': id, 'reason': 'Selected flow has no positive consumption or modeled output in this yield mode'})
            return result, records, []
        if index:
            count = available / required
        steps.append({'process_id': id, 'runs': count})
        available = produced * count
    if feed_available is not None:
        scale = _feed_scale(steps, units, path['resource_ids'][0], feed_available)
        if scale is None:
            unsupported.append({'process_id': None, 'reason': 'Main surplus cannot cover fixed presence and consumption'})
            return result, records, []
        steps = [dict(step, runs=step['runs'] * scale) for step in steps]
    if integer_batches:
        scale = lcm(*(Fraction(step['runs']).denominator for step in steps))
        steps = [{**step, 'runs': Fraction(step['runs']) * scale} for step in steps]
    result['executions'] = steps
    result['ledger'] = net_ledger(records, {step['process_id']: step['runs'] for step in steps}, yield_mode=yield_mode)
    result['startup'] = witness_ledger(records, steps, yield_mode=yield_mode)
    result['status'] = result['ledger']['status']
    result['unsupported'] = result['ledger']['unsupported']
    return result, records, steps


def _path_witness(phases, yield_mode, *, start_stock=None, scale=1):
    records, steps, occurrences = {}, [], {}
    for phase, phase_records, phase_steps in phases:
        for step in phase_steps:
            key = str(len(steps))
            occurrences[key] = (step['process_id'], phase)
            records[key] = dict(phase_records[step['process_id']], id=key)
            steps.append(dict(step, process_id=key, runs=step['runs'] * scale))
    combined = witness_ledger(records, steps, start_stock=start_stock, yield_mode=yield_mode)

    def restore(value):
        if isinstance(value, dict):
            if value.get('process_id') in occurrences:
                value['process_id'], value['phase'] = occurrences[value['process_id']]
            for nested in value.values():
                restore(nested)
        elif isinstance(value, list):
            for nested in value:
                restore(nested)

    restore(combined)
    return combined


def plan_material_roles(dataset, *, main_path, secondary_roles, main_runs, selections, yield_mode,
                        start_stock, min_tier, max_tier, unknown_tier_policy, max_processes):
    """Account fixed selected roles against shared main surplus and ordered startup."""

    def runs(value):
        try:
            amount = quantity(value)
            if amount <= 0:
                raise ValueError('Role and main runs must be positive')
            return amount
        except (ValueError, TypeError) as exc:
            raise DatasetError(str(exc)) from exc

    if not isinstance(secondary_roles, list) or not 1 <= len(secondary_roles) <= 8:
        raise DatasetError('secondary_roles must contain 1 to 8 selected roles')
    if type(max_processes) is not int or not 1 <= max_processes <= 576:
        raise DatasetError('max_processes must be between 1 and 576')
    if yield_mode not in ('guaranteed', 'expected'):
        raise DatasetError('yield_mode must be guaranteed or expected')
    filters = dataset._tier_filter(min_tier, max_tier, unknown_tier_policy)
    definitions = [('main', main_path, runs(main_runs), _selection_map(selections))]
    labels = {'main'}
    for role in secondary_roles:
        if (not isinstance(role, dict) or set(role) - {'role_id', 'path', 'runs', 'selections'}
                or not {'role_id', 'path', 'runs'} <= set(role)):
            raise DatasetError('Each role needs role_id, path and runs, with optional selections')
        label = role['role_id']
        if not isinstance(label, str) or not label.strip() or label in labels:
            raise DatasetError('role_id must be nonempty, distinct and different from main')
        labels.add(label)
        definitions.append((label, role['path'], runs(role['runs']), _selection_map(role.get('selections'))))
    count = 0
    for _, path, _, _ in definitions:
        if not isinstance(path, dict) or not isinstance(path.get('process_ids'), list):
            raise DatasetError('Selected paths must contain process_ids and resource_ids')
        count += len(path['process_ids'])
    if count > max_processes:
        raise DatasetError('Selected recipe occurrences exceed max_processes')
    if start_stock is not None:
        if not isinstance(start_stock, dict):
            raise DatasetError('start_stock must map resource IDs to quantities')
        try:
            if any(quantity(v) < 0 for v in start_stock.values()):
                raise ValueError('start_stock must contain nonnegative quantities')
        except (ValueError, TypeError) as exc:
            raise DatasetError(str(exc)) from exc
    result = {'snapshot_id': dataset.snapshot_id, 'status': 'unsupported', 'yield_mode': yield_mode,
              'main_path': main_path, 'main_plan': None, 'roles': [], 'processes': {},
              'ledger': None, 'startup': None, 'feed_shortfalls': [], 'returns': {},
              'external_inputs': {}, 'unsupported': [], 'integer_batch_scale': None,
              'bounds': {'roles': len(secondary_roles), 'process_occurrences': count,
                         'max_roles': 8, 'max_processes': max_processes},
              'ordering': 'main_then_declared_roles', 'global_optimum_proven': False,
              'execution_scope': 'selected_material_accounting_not_machine_execution'}
    phases = []
    with dataset._connect() as connection:
        if start_stock is not None:
            dataset._resource_ids(connection, list(start_stock), 'start_stock')
        for label, path, amount, selected in definitions:
            pids = path['process_ids']
            for pid in selected:
                if pid not in pids:
                    raise DatasetError(f'Selection process {pid} is outside phase {label}')
            _validate_slots(dataset, connection, selected)
            plan, records, steps = path_plan(dataset, connection, path, amount, selected, yield_mode)
            if any(not dataset._tier_allowed(record, filters) for record in records.values()):
                raise DatasetError('A selected path violates the recipe tier filter')
            result['processes'].update({pid: dataset._record(connection, 'processes', pid) for pid in records})
            if label == 'main':
                result['main_plan'] = plan
            else:
                result['roles'].append({'role_id': label, 'path': path, 'runs': amount, **plan})
            result['unsupported'].extend({'phase': label, **issue} for issue in plan['unsupported'])
            phases.append((label, records, steps))
        if result['unsupported']:
            return ledger_json(result)
        main = result['main_plan']
        feeds, returns = set(), set()
        for role in result['roles']:
            feed, returned = role['path']['resource_ids'][0], role['path']['resource_ids'][-1]
            if (feed == returned or main['ledger']['net'].get(feed, Fraction()) <= 0
                    or main['ledger']['consumed'].get(returned, Fraction()) <= 0):
                raise DatasetError('Each role must return a consumed main input from a distinct net surplus main output')
            feeds.add(feed)
            returns.add(returned)
            role['byproduct_id'], role['return_id'] = feed, returned
            role['net_returned'] = role['ledger']['net'].get(returned, Fraction())
        normalized = _path_witness(phases, yield_mode)
        scale = lcm(*(step['runs'].denominator for _, _, steps in phases for step in steps))
        startup = _path_witness(phases, yield_mode, start_stock=start_stock, scale=scale)
        main_startup = _path_witness(phases[:1], yield_mode, scale=scale)
        startup.update(batch_scale=scale, ordering='main_then_declared_roles')
        ledger = {key: normalized[key] for key in ('status', 'yield_mode', 'consumed', 'produced',
            'net', 'presence', 'requirements', 'unsupported', 'uncertainty', 'assumptions')}
        for feed in sorted(feeds):
            supply = main['ledger']['net'][feed]
            side_demand = -sum((role['ledger']['net'].get(feed, Fraction()) for role in result['roles']), Fraction())
            # Presence is fixed per batch, so compare both prefixes at the common integer scale.
            extra_start = (startup['required_start_stock'].get(feed, Fraction())
                - main_startup['required_start_stock'].get(feed, Fraction())) / scale
            shortage = max(side_demand - supply, extra_start, Fraction())
            if shortage > 0:
                result['feed_shortfalls'].append({'resource_id': feed, 'amount': shortage,
                    'main_surplus': supply, 'secondary_net_demand': side_demand,
                    'additional_ordered_start_stock': max(extra_start, Fraction())})
        for returned in sorted(returns):
            demand = main['ledger']['consumed'][returned]
            recovered = max(ledger['net'].get(returned, Fraction()) - main['ledger']['net'].get(returned, Fraction()), Fraction())
            result['returns'][returned] = {'main_consumed': demand, 'net_returned': recovered,
                'usable_returned': min(recovered, demand), 'surplus_returned': max(recovered - demand, Fraction()),
                'main_input_returned_percent': recovered * 100 / demand}
        result.update(ledger=ledger, startup=startup, integer_batch_scale=scale,
            external_inputs={rid: -amount for rid, amount in ledger['net'].items() if amount < 0 and rid not in feeds},
            status='unsupported' if result['feed_shortfalls'] else 'complete')
        return ledger_json(result)


def plan_recycling(dataset, *, main_path, byproduct_id, return_id, main_runs, selections, yield_mode,
                   max_depth, max_processes, max_paths, max_extra_steps, min_tier, max_tier, unknown_tier_policy):
    """Account bounded selected paths, with external supplies and startup stock explicit."""
    try:
        runs = quantity(main_runs)
    except ValueError as exc:
        raise DatasetError(str(exc)) from exc
    if runs <= 0:
        raise DatasetError('main_runs must be positive')
    if yield_mode not in ('guaranteed', 'expected'):
        raise DatasetError('yield_mode must be guaranteed or expected')
    selections = _selection_map(selections)
    filters = dataset._tier_filter(min_tier, max_tier, unknown_tier_policy)
    # The same query owner supplies every secondary path and its full raw recipe records.
    secondary = dataset.trace_processes(start_id=byproduct_id, target_id=return_id,
        max_depth=max_depth, max_processes=max_processes, max_paths=max_paths,
        max_extra_steps=max_extra_steps, min_tier=min_tier, max_tier=max_tier,
        unknown_tier_policy=unknown_tier_policy, path_selection='shortest', terminal_artifact_policy='allow')
    with dataset._connect() as connection:
        _validate_slots(dataset, connection, selections)
        main, main_records, main_steps = path_plan(dataset, connection, main_path, runs, selections, yield_mode, return_id)
        main.update(byproduct_available=None, return_consumed=None)
        if any(not dataset._tier_allowed(record, filters) for record in main_records.values()):
            raise DatasetError('The selected main path violates the recipe tier filter')
        result = {'snapshot_id': dataset.snapshot_id, 'status': 'unsupported', 'main_path': main_path,
                  'byproduct_id': byproduct_id, 'return_id': return_id, 'yield_mode': yield_mode,
                  'main_plan': main, 'alternatives': [], 'secondary_trace': secondary,
                  'byproduct_feed_policy': 'no_additional_byproduct_imports',
                  'ranking': {'criterion': 'net_returned_per_main_consumed',
                              'scope': 'bounded_discovered_paths', 'global_optimum_proven': False},
                  'limitations': ['Selected dependency paths require every AND input and machine condition',
                                  'Fractional executions are per-unit accounting, not an integer batch execution proof',
                                  'Recovered material does not eliminate startup stock needed before it exists',
                                  'Expected quantities are scenarios and cannot prove available stock',
                                  'Recovery ranking covers bounded discovered paths, not a proven global maximum']}
        if main['status'] != 'complete':
            return ledger_json(result)
        surplus = max(main['ledger']['net'].get(byproduct_id, Fraction()), Fraction())
        demand = main['ledger']['consumed'].get(return_id, Fraction())
        main.update(byproduct_available=surplus, return_consumed=demand)
        if surplus <= 0 or demand <= 0 or byproduct_id == return_id:
            main['unsupported'].append({'process_id': None, 'reason': 'Choose a net surplus main output and a distinct consumed main input'})
            main['status'] = 'unsupported'
            return ledger_json(result)
        for path in secondary['paths']:
            side, side_records, side_steps = path_plan(dataset, connection, path, Fraction(1), selections,
                                                      yield_mode, feed_available=surplus)
            alternative = {'path': path, **side, 'combined_ledger': None, 'combined_startup': None,
                           'recovery': None, 'external_inputs': []}
            result['alternatives'].append(alternative)
            if side['status'] != 'complete':
                continue
            # Distinct occurrences may resolve the same raw recipe to different OR inputs.
            combined = _path_witness((('main', main_records, main_steps),
                ('side', side_records, side_steps)), yield_mode)
            alternative['combined_startup'] = combined
            alternative['combined_ledger'] = {k: v for k, v in combined.items()
                                              if k not in ('steps', 'required_start_stock', 'final_stock', 'feasible', 'feasibility_scope')}
            produced = side['ledger']['produced'].get(return_id, Fraction())
            consumed_return = side['ledger']['consumed'].get(return_id, Fraction())
            recovered = max(produced - consumed_return, Fraction())
            alternative['recovery'] = {'resource_id': return_id, 'main_consumed': demand,
                'side_produced': produced, 'side_consumed': consumed_return, 'net_returned': recovered,
                'main_input_returned_percent': recovered * 100 / demand,
                'usable_returned': min(recovered, demand), 'surplus_returned': max(recovered - demand, Fraction())}
            alternative['external_inputs'] = [{'resource_id': id, 'amount': -amount - (surplus if id == byproduct_id else 0)}
                for id, amount in sorted(side['ledger']['net'].items())
                if -amount > (surplus if id == byproduct_id else 0)]
        result['alternatives'].sort(key=lambda a: (a['status'] != 'complete',
            -a['recovery']['main_input_returned_percent'] if a['recovery'] is not None else Fraction()))
        if any(a['status'] == 'complete' for a in result['alternatives']):
            result['status'] = 'complete'
        elif result['alternatives']:
            result['status'] = 'unsupported'
        else:
            result['status'] = 'incomplete' if secondary['truncated'] else 'not_found'
        return ledger_json(result)
