"""Report network coverage, boundary requirements and equal-output energy comparisons.

Discovery supplies detached catalog records. Only the exact accounting data
needs rational-number conversion for the public query result.
"""

from .artifacts import DatasetError
from .balance import ledger_json, net_ledger, quantity
from .network import NetSupply, nominal_energy, positive_target, solve_network
from .network_discovery import discover


def plan(dataset, target_id, discovery_options, *, objective, yield_mode, **options):
    """Guide the bounded search with the same assumptions used to verify it."""
    try:
        discovery = discover(dataset, target_id, supply=NetSupply(objective, yield_mode), **discovery_options)
        result = solve_network(discovery['variants'], target_id=target_id, objective=objective, yield_mode=yield_mode,
                               allowed_feed_ids=discovery['allowed_feed_ids'], **options)
    except (ValueError, TypeError) as exc:
        raise DatasetError(str(exc)) from exc

    complete = discovery['coverage_complete'] and result['search']['complete'] and not result['exclusions']
    if not complete and result['status'] == 'infeasible':
        result['status'] = 'incomplete'
    report = ledger_json(result)
    report.update(snapshot_id=discovery['snapshot_id'], discovery=discovery, coverage_complete=complete,
                  execution_scope='stoichiometric_witness_not_machine_or_condition_certification')
    return report


def _target_amount(target_amount):
    try:
        return positive_target(target_amount)
    except ValueError as exc:
        raise DatasetError(str(exc)) from exc


def base_requirement(snapshot_id, profile, target_id, target_amount):
    amount = _target_amount(target_amount)
    return ledger_json({'snapshot_id': snapshot_id, 'target_id': target_id, 'target_amount': amount,
        'status': 'complete', 'boundary': {'resource_id': target_id, 'amount': amount},
        'base_requirements': {target_id: amount}, 'solutions': [], 'profile': profile,
        'execution_scope': 'assumed_external_feed_boundary', 'coverage_complete': True})


def apply_boundary(result, profile, start_stock):
    result['profile'] = profile
    bases = set(profile['base_resource_ids'])
    for solution in result['solutions']:
        stock = solution['startup']['required_start_stock']
        unresolved = {rid: amount for rid, amount in stock.items() if rid not in bases
                      and quantity((start_stock or {}).get(rid, 0)) < quantity(amount)}
        solution['base_boundary'] = {'status': 'requires_startup' if unresolved else 'net_expanded',
            'unresolved_startup': unresolved,
            'semantics': 'Declared base feeds are assumptions. Ordered startup and presence remain separate'}
    return result


def energy_benchmark(discovery, process_id, primary_feed_id, target_amount, yield_mode):
    target_id = discovery['target_id']
    variant = next((v for v in discovery['variants'] if v['process_id'] == process_id), None)
    if variant is None:
        detail = next((item.get('detail') for item in discovery['exclusions']['examples']
                       if item['id'] == process_id and item['reason'] == 'unsupported_process'), None)
        raise DatasetError(detail or 'Benchmark is not an executable target producer inside this scope')

    records = {process_id: variant['process']}
    selections = {process_id: variant['selections']}
    base = net_ledger(records, {process_id: 1}, selections=selections, yield_mode=yield_mode)
    energy, _ = nominal_energy(variant['process'])
    produced = base['net'].get(target_id, 0)
    if (base['status'] != 'complete' or produced <= 0 or energy is None
            or base['net'].get(primary_feed_id, 0) >= 0):
        raise DatasetError('Benchmark has no known positive net target, primary-feed consumption or nominal EU')
    amount = _target_amount(target_amount)
    runs = amount / produced
    scaled = net_ledger(records, {process_id: runs}, selections=selections, yield_mode=yield_mode)
    return {'process': discovery['processes'][process_id], 'selections': variant['selections'],
            'runs': runs, 'ledger': scaled, 'energy': {'total_eu': energy * runs, 'eu_per_target': energy / produced},
            'cofeeds': {rid: -v for rid, v in scaled['net'].items() if v < 0 and rid != primary_feed_id},
            'coproducts': {rid: v for rid, v in scaled['net'].items() if v > 0 and rid != target_id},
            'comparison_scope': 'nominal_recipe_energy_without_container_or_coproduct_credit'}


def compare_energy(result, benchmark):
    baseline = benchmark['energy']['total_eu']
    result['benchmark'] = ledger_json(benchmark)
    for solution in result['solutions']:
        total = solution['nominal_energy']['total_eu']
        if total is None:
            solution['savings'] = {'status': 'unknown'}
        else:
            delta = baseline - quantity(total)
            solution['savings'] = ledger_json({'status': 'known', 'eu': delta,
                'fraction': delta / baseline, 'percent': 100 * delta / baseline})
    return result
