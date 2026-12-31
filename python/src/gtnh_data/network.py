"""Bounded stoichiometric networks verified with the shared exact ledgers.

Dataset supplies concrete accounting views. This module doesn't resolve ingredient
predicates or discover catalog records. Solver optima apply to bounded candidate
variants, not the complete snapshot or every possible network.
"""

import json
import os
import subprocess
import sys
import time
from collections import Counter, defaultdict
from fractions import Fraction
from math import lcm

from .balance import account_steps, net_ledger, quantity, summarize_witness


def nominal_energy(process):
    """Return captured EU/t times duration, or an explicit unknown reason."""
    unit = process.get("conditions", {}).get("energy_unit", "eu")
    if not isinstance(unit, str) or unit.lower() != "eu":
        return None, "Native energy isn't declared in EU"
    try:
        duration = quantity(process.get("duration_ticks"))
        eut = quantity(process.get("eu_per_tick"))
    except ValueError:
        return None, "Native duration or EU/t is unknown"
    if duration <= 0 or eut <= 0:
        return None, "Zero or negative native energy isn't a free production operation"
    # Captured GT EU/t already includes recipe-map amperage.
    return duration * eut, None


def _count(value, name, upper):
    if type(value) is not int or not 1 <= value <= upper:
        raise ValueError(f"{name} must be between 1 and {upper}")
    return value


def _ids(values, name):
    if not isinstance(values, (list, set, tuple)) or any(not isinstance(v, str) or not v for v in values):
        raise ValueError(f"{name} must contain concrete resource IDs")
    return set(values)


def _ordered_steps(steps, ledger, feeds, scale, start_stock):
    """Schedule funded whole batches first, with explicit seeds on deadlock."""
    stock = {resource: -amount * scale for resource, amount in ledger["net"].items()
             if resource in feeds and amount < 0}
    for resource, amount in ledger["presence"].items():
        stock[resource] = stock.get(resource, 0) + amount
    for resource, amount in (start_stock or {}).items():
        stock[resource] = max(stock.get(resource, 0), quantity(amount))
    # A funded batch with no net debit cannot take stock away from any
    # later batch. Run it before a consumer spends its seed.
    pending = sorted(enumerate(steps), key=lambda item: any(
        amount < 0 for amount in item[1]["ledger"]["net"].values()))
    ordered = []
    while pending:
        funded = next((index for index, (_, step) in enumerate(pending)
                       if all(stock.get(resource, 0) >= amount
                              for resource, amount in step["ledger"]["requirements"].items())), None)
        if funded is None:
            # Seed the original first blocked batch, then check whether
            # that same stock can also start a regenerative producer.
            _, blocked = min(pending)
            for resource, amount in blocked["ledger"]["requirements"].items():
                stock[resource] = max(stock.get(resource, 0), amount)
            continue
        _, step = pending.pop(funded)
        accounting = step["ledger"]
        for resource, amount in accounting["consumed"].items():
            stock[resource] -= amount
        for resource, amount in accounting["produced"].items():
            stock[resource] = stock.get(resource, 0) + amount
        ordered.append(step)
    return ordered


def _canonical_ids(value, ids):
    if isinstance(value, dict):
        if value.get("process_id") in ids:
            value["variant_id"] = value["process_id"]
            value["process_id"] = ids[value["process_id"]]
        for child in value.values():
            _canonical_ids(child, ids)
    elif isinstance(value, list):
        for child in value:
            _canonical_ids(child, ids)


def _unit_ledger(variant, yield_mode):
    vid = variant["variant_id"]
    record = dict(variant["process"], id=vid)
    ledger = net_ledger({vid: record}, {vid: 1}, selections={vid: variant["selections"]}, yield_mode=yield_mode)
    return record, ledger


class NetSupply:
    """Incremental hints about net supply for the next discovery turn.

    Use the solver's concrete, single-run balances. A feed or a positive
    net source can cover a debit. Short regeneration loops can also close
    a debit. These hints never certify startup, feasibility or exclusions.
    """

    def __init__(self, objective, yield_mode):
        self.objective = objective
        self.yield_mode = yield_mode
        self.available = set()
        self.pending = []
        self.conversions = defaultdict(list)

    def observe(self, variant):
        if self.objective == "nominal_eu" and nominal_energy(variant["process"])[0] is None:
            return
        _, ledger = _unit_ledger(variant, self.yield_mode)
        if ledger["status"] != "complete":
            return
        net = ledger["net"]
        needs = {rid for rid, amount in net.items() if amount < 0}
        outputs = {rid for rid, amount in net.items() if amount > 0}
        if not outputs:
            return
        self.pending.append((needs, outputs))
        if len(needs) != 1:
            return
        source, = needs
        for product in outputs:
            # A -> B and B -> A. At equal exchange only coproducts are
            # available. A strict gain also supplies both cycle resources.
            for other in self.conversions.get((product, source), ()):
                gain = net[product] * other[source] - net[source] * other[product]
                if gain >= 0:
                    self.available.update(outputs - {product})
                    self.available.update(r for r in other if r != source and other[r] > 0)
                    if gain > 0:
                        self.available.update((source, product))
            self.conversions[source, product].append(net)

    def advance(self):
        # One pass per alternative turn keeps the work bounded. Earlier
        # rules can use newly available resources on the following turn.
        pending = []
        for needs, outputs in self.pending:
            if needs <= self.available:
                self.available.update(outputs)
            else:
                pending.append((needs, outputs))
        self.pending = pending


def _supported_columns(columns, feeds):
    """Eliminate only variants forced to zero by missing net supply.

    A non-feed with no positive coefficient cannot have a net consumer
    running. Removing those consumers can exhaust another resource's
    producers. Cycles with an internal supply survive, even without seeds.
    """
    producers, consumers = Counter(), defaultdict(list)
    for index, column in enumerate(columns):
        for resource, amount in column["ledger"]["net"].items():
            if amount > 0:
                producers[resource] += 1
            elif amount < 0 and resource not in feeds:
                consumers[resource].append(index)

    missing = [resource for resource in consumers if not producers[resource]]
    removed = set()
    while missing:
        for index in consumers[missing.pop()]:
            if index in removed:
                continue
            removed.add(index)
            for resource, amount in columns[index]["ledger"]["net"].items():
                if amount > 0:
                    producers[resource] -= 1
                    if not producers[resource] and resource in consumers:
                        missing.append(resource)
    return [column for index, column in enumerate(columns) if index not in removed]


def _solver_payload(columns, costs, target_id, target_amount, feeds, primary_feed_id, max_solutions, max_solves):
    """Send only nonzero coefficients, preserving the canonical resource and variant order."""
    # Presence-only and balanced resources still count toward max_rows. Their
    # zero inequalities need no storage or solver work.
    rows = {}
    for index, column in enumerate(columns):
        for resource, amount in column["ledger"]["net"].items():
            if resource != target_id and resource not in feeds:
                rows.setdefault(resource, []).append((index, str(-amount)))

    def net_row(resource):
        return [str(column["ledger"]["net"].get(resource, 0)) for column in columns]

    return {"constraints": [rows[key] for key in sorted(rows)],
            "target": net_row(target_id), "amount": str(target_amount),
            "costs": [str(v) for v in costs], "max_solutions": max_solutions, "max_solves": max_solves,
            "primary": net_row(primary_feed_id) if primary_feed_id else None}


def positive_target(value):
    amount = quantity(value)
    if amount <= 0:
        raise ValueError("target_amount must be positive")
    return amount


def solve_network(variants, *, target_id, target_amount=1, allowed_feed_ids,
                  primary_feed_id=None, objective="nominal_eu", yield_mode="guaranteed",
                  max_solutions=8, max_solves=24, max_columns=128, max_rows=512,
                  timeout_seconds=10, start_stock=None):
    """Optimize complete AND recipes and verify each exact steady-state witness.

    ``process`` is a detached accounting view with selected predicates resolved
    by Dataset. Original slot/choice indexes remain intact in ``selections``.
    Unknown nominal energy excludes a variant from EU optimization, but remains
    explicitly unknown when minimizing recipe runs. Startup is an ordered,
    conservative integer-batch stock witness, not a minimum-stock schedule.
    """
    started = time.monotonic()
    if not isinstance(variants, list):
        raise ValueError("variants must be an array")
    if not isinstance(target_id, str) or not target_id:
        raise ValueError("target_id must be a concrete resource ID")
    target_amount = positive_target(target_amount)
    feeds = _ids(allowed_feed_ids, "allowed_feed_ids")
    if target_id in feeds:
        raise ValueError("The target cannot also be an allowed feed")
    if primary_feed_id is not None and primary_feed_id not in feeds:
        raise ValueError("primary_feed_id must be an allowed feed")
    if objective not in ("nominal_eu", "recipe_runs"):
        raise ValueError("objective must be nominal_eu or recipe_runs")
    if yield_mode not in ("guaranteed", "expected"):
        raise ValueError("yield_mode must be guaranteed or expected")
    for value, name, upper in ((max_solutions, "max_solutions", 100), (max_solves, "max_solves", 100),
                              (max_columns, "max_columns", 512), (max_rows, "max_rows", 4096)):
        _count(value, name, upper)
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not 0 < timeout_seconds <= 30):
        raise ValueError("timeout_seconds must be positive and at most 30")
    if start_stock is not None:
        if not isinstance(start_stock, dict):
            raise ValueError("start_stock must map resource IDs to quantities")
        for resource, amount in start_stock.items():
            if not isinstance(resource, str) or not resource or quantity(amount) < 0:
                raise ValueError("start_stock must contain nonnegative concrete resource quantities")
    result = {"status": "unsupported", "solutions": [], "exclusions": [], "rejected_witnesses": [],
              "yield_mode": yield_mode, "target_id": target_id, "target_amount": target_amount,
              "allowed_feed_ids": sorted(feeds), "primary_feed_id": primary_feed_id,
              "optimization": {"objective": objective, "scope": "bounded_candidate_variants",
                               "global_optimum_proven": False,
                               "primary_feed_policy": "exact_negative_net_required" if primary_feed_id else None,
                               "alternative_policy": "bounded_support_exclusions"},
              "search": {"solves": 0, "max_solves": max_solves, "max_solutions": max_solutions,
                         "max_columns": max_columns, "max_rows": max_rows, "timeout_seconds": timeout_seconds,
                         "columns": 0, "rows": 0, "complete": False, "truncated": False, "limit_reasons": []},
              "limitations": ["All AND inputs, presence requirements and native machine conditions still apply",
                              "Steady-state regeneration doesn't provide initial inventory",
                              "Startup is a conservative ordered batch witness, not minimum seed stock",
                              "Expected yields cannot establish available stock",
                              "Nominal EU excludes overclocking, machine efficiency and infrastructure",
                              "Support exclusions don't enumerate every network or prove globally best feed-constrained yield"]}
    if len(variants) > max_columns:
        result["status"] = "incomplete"
        result["search"].update(truncated=True, limit_reasons=["candidate_column_limit"])
        return result
    columns, used_ids, resources = [], set(), {target_id}
    for variant in variants:
        vid, pid = variant.get("variant_id"), variant.get("process_id")
        if not isinstance(vid, str) or not vid or vid in used_ids or not isinstance(pid, str) or not pid:
            raise ValueError("Variants need distinct variant IDs and concrete process IDs")
        used_ids.add(vid)
        process = variant.get("process")
        if not isinstance(process, dict) or not isinstance(variant.get("selections"), dict):
            raise ValueError("Variants need a process accounting view and selections")
        record, ledger = _unit_ledger(variant, yield_mode)
        if ledger["status"] != "complete":
            result["exclusions"].append({"variant_id": vid, "process_id": pid, "kind": "unsupported_accounting",
                                         "reasons": ledger["unsupported"]})
            continue
        energy, reason = nominal_energy(record)
        if objective == "nominal_eu" and energy is None:
            result["exclusions"].append({"variant_id": vid, "process_id": pid,
                                         "kind": "unsupported_energy", "reason": reason})
            continue
        resources.update(ledger["consumed"])
        resources.update(ledger["produced"])
        resources.update(ledger["presence"])
        columns.append({**variant, "process": record, "ledger": ledger, "energy": energy, "energy_reason": reason})
    result["search"].update(columns=len(columns), rows=len(resources))
    if len(resources) > max_rows:
        result["status"] = "incomplete"
        result["search"].update(truncated=True, limit_reasons=["candidate_row_limit"])
        return result
    if not columns:
        return result
    columns = _supported_columns(columns, feeds)
    if not any(column["ledger"]["net"].get(target_id, 0) > 0 for column in columns):
        result["status"] = "infeasible"
        result["search"]["complete"] = True
        return result
    costs = [column["energy"] if objective == "nominal_eu" else Fraction(1) for column in columns]
    payload = _solver_payload(columns, costs, target_id, target_amount, feeds, primary_feed_id, max_solutions, max_solves)
    remaining = timeout_seconds - (time.monotonic() - started)
    if remaining <= 0:
        result["status"] = "incomplete"
        result["search"].update(truncated=True, limit_reasons=["solver_timeout"])
        return result
    candidates, rejected, solves, limits = _run_solver(payload, remaining)
    for runs, objective_value in candidates:
        solution = _verified_solution(columns, costs, runs, objective_value, target_id=target_id,
            target_amount=target_amount, feeds=feeds, primary_feed_id=primary_feed_id,
            yield_mode=yield_mode, start_stock=start_stock)
        if solution is None:
            rejected.append({"reason": "Exact independent witness verification failed"})
            limits.append("solver_invalid_response")
        else:
            result["solutions"].append(solution)
    result["rejected_witnesses"] = rejected
    result["search"].update(solves=solves, complete=not limits, truncated=bool(limits),
        limit_reasons=sorted(set(limits)), elapsed_seconds=time.monotonic() - started)
    result["solutions"].sort(key=lambda solution: solution["objective_value"])
    result["status"] = "complete" if result["solutions"] else "incomplete" if limits else "infeasible"
    return result


def _run_solver(payload, remaining):
    """Validate the worker protocol and retain finished candidates on timeout."""
    from .network_solver import check_zero_bound

    candidates, rejected = [], []
    signatures = set()
    last_solution = 0
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    worker = subprocess.Popen([sys.executable, "-m", "gtnh_data.network_solver"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, creationflags=flags)
    timed_out = False
    try:
        stdout, stderr = worker.communicate(json.dumps(payload), timeout=remaining)
    except subprocess.TimeoutExpired:
        timed_out = True
        worker.kill()
        stdout, stderr = worker.communicate()
    summary = None
    observed_solves = 0
    protocol_error = False
    candidate_error = False
    for line in stdout.splitlines():
        try:
            message = json.loads(line)
            if not isinstance(message, dict) or summary is not None:
                raise ValueError("Invalid message or data after summary")
            kind = message.get("type")
            if kind == "summary":
                if (type(message.get("solves")) is not int or message["solves"] != observed_solves
                        or observed_solves < 1
                        or type(message.get("solution_count")) is not int
                        or message["solution_count"] != len(candidates)
                        or type(message.get("complete")) is not bool
                        or not isinstance(message.get("limit_reasons"), list)
                        or any(not isinstance(reason, str) or not reason for reason in message["limit_reasons"])
                        or message["complete"] != (not message["limit_reasons"])):
                    raise ValueError("Invalid summary")
                if message["complete"] and not candidates and not check_zero_bound(payload, message.get("zero_bound")):
                    raise ValueError("Missing or invalid zero bound")
                summary = message
                continue
            solve = message.get("solve")
            if type(solve) is not int or solve < 1 or solve > payload["max_solves"]:
                raise ValueError("Invalid solve count")
            if kind == "progress":
                if solve != observed_solves + 1:
                    raise ValueError("Invalid progress sequence")
                observed_solves = solve
                continue
            if solve != observed_solves:
                raise ValueError("Message does not match progress")
            if kind == "primary_rejected":
                rejected.append({"reason": "primary_feed_not_net_consumed", "solve": solve})
                continue
            if kind == "invalid_candidate":
                rejected.append({"reason": "Worker candidate verification failed", "solve": solve})
                candidate_error = True
                continue
            if kind != "solution" or not isinstance(message.get("runs"), list):
                raise ValueError("Unknown or malformed solver message")
            if (solve == last_solution or len(candidates) >= payload["max_solutions"]
                    or len(message["runs"]) != len(payload["costs"])
                    or not all(isinstance(v, str) for v in message["runs"])
                    or not isinstance(message.get("objective"), str)):
                raise ValueError("Invalid solution data")
            runs = tuple(Fraction(v) for v in message["runs"])
            if runs in signatures:
                raise ValueError("Duplicate solution")
            candidates.append((runs, Fraction(message["objective"])))
            signatures.add(runs)
            last_solution = solve
        except (json.JSONDecodeError, KeyError, TypeError, ValueError, ZeroDivisionError):
            rejected.append({"reason": "Malformed solver response"})
            protocol_error = True
            continue
    limits = [] if summary is None else list(summary["limit_reasons"])
    if timed_out:
        limits.append("solver_timeout")
    elif worker.returncode != 0:
        limits.append("solver_failure")
        rejected.append({"reason": "Solver process failed", "detail": stderr[-1000:]})
    if summary is None and not timed_out:
        limits.append("solver_incomplete_response")
        rejected.append({"reason": "Solver failed before reporting completion",
                         "detail": stderr[-1000:]})
    if candidate_error:
        limits.append("solver_invalid_candidate")
    if protocol_error:
        limits.append("solver_invalid_response")
    return candidates, rejected, observed_solves, limits


def _verified_solution(columns, costs, runs, objective_value, *, target_id, target_amount, feeds,
                       primary_feed_id, yield_mode, start_stock):
    """Rebuild the witness from recipe records independently of the optimizer."""
    if len(runs) != len(columns) or any(v < 0 for v in runs):
        return None
    active = [(column, count) for column, count in zip(columns, runs) if count > 0]
    records = {column["variant_id"]: column["process"] for column, _ in active}
    selections = {column["variant_id"]: column["selections"] for column, _ in active}
    ledger = net_ledger(records, {column["variant_id"]: count for column, count in active},
                        selections=selections, yield_mode=yield_mode)
    valid = (ledger["status"] == "complete"
             and ledger["net"].get(target_id, Fraction()) == target_amount
             and all(amount >= 0 for resource, amount in ledger["net"].items() if resource not in feeds)
             and (primary_feed_id is None or ledger["net"].get(primary_feed_id, Fraction()) < 0))
    total_objective = sum((cost * count for cost, count in zip(costs, runs)), Fraction())
    if not valid or total_objective != objective_value:
        return None
    scale = lcm(*(count.denominator for _, count in active))
    steps = [{"process_id": column["variant_id"], "runs": count,
              "selections": column["selections"]} for column, count in active]
    normalized = account_steps(records, steps, yield_mode=yield_mode)
    batches = account_steps(records, [dict(step, runs=step["runs"] * scale) for step in steps],
                            yield_mode=yield_mode)
    ordered = _ordered_steps(batches, ledger, feeds, scale, start_stock)
    startup = summarize_witness(ordered, start_stock=start_stock, yield_mode=yield_mode)
    startup.update(batch_scale=scale, target_amount=target_amount * scale,
                   ordering="funded_batches_first_conservative_deadlock_seeds")
    executions = [{"variant_id": column["variant_id"], "process_id": column["process_id"],
                   "runs": count, "selections": column["selections"],
                   "ledger": step["ledger"]} for (column, count), step in zip(active, normalized)]
    unknown = [{"process_id": column["process_id"], "variant_id": column["variant_id"],
                "reason": column["energy_reason"]} for column, _ in active if column["energy"] is None]
    total_eu = None if unknown else sum((column["energy"] * count for column, count in active), Fraction())
    ids = {column["variant_id"]: column["process_id"] for column, _ in active}
    _canonical_ids(startup, ids)
    _canonical_ids(ledger, ids)
    for execution in executions:
        _canonical_ids(execution["ledger"], ids)
    return {"executions": executions, "ledger": ledger,
            "net_imports": {resource: -amount for resource, amount in ledger["net"].items() if amount < 0},
            "net_coproducts": {resource: amount for resource, amount in ledger["net"].items()
                               if amount > 0 and resource != target_id},
            "nominal_energy": {"status": "unknown" if unknown else "known", "total_eu": total_eu,
                               "eu_per_target": total_eu / target_amount if total_eu is not None else None,
                               "unknown_processes": unknown},
            "objective_value": total_objective, "integer_batch_scale": scale,
            "startup": startup, "witness_verified": True}
