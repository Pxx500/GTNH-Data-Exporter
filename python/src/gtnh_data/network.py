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
from collections import Counter, defaultdict, deque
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
    pending = list(steps)
    ordered = []
    while pending:
        # A deadlock can require cycle stock. The ledger reports these additions.
        funded = next((index for index, step in enumerate(pending)
                       if all(stock.get(resource, 0) >= amount
                              for resource, amount in step["ledger"]["requirements"].items())), 0)
        step = pending.pop(funded)
        accounting = step["ledger"]
        for resource, amount in accounting["requirements"].items():
            stock[resource] = max(stock.get(resource, 0), amount)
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
    target_amount = quantity(target_amount)
    if target_amount <= 0:
        raise ValueError("target_amount must be positive")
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
        record = dict(process, id=vid)
        selections = {vid: variant["selections"]}
        ledger = net_ledger({vid: record}, {vid: 1}, selections=selections, yield_mode=yield_mode)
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
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    worker = subprocess.Popen([sys.executable, "-m", "gtnh_data.network", "--solve"], stdin=subprocess.PIPE,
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
                        or type(message.get("complete")) is not bool
                        or not isinstance(message.get("limit_reasons"), list)
                        or any(not isinstance(reason, str) or not reason for reason in message["limit_reasons"])
                        or message["complete"] != (not message["limit_reasons"])):
                    raise ValueError("Invalid summary")
                summary = message
                continue
            solve = message.get("solve")
            if type(solve) is not int or solve < 1 or solve > max_solves:
                raise ValueError("Invalid solve count")
            if kind == "progress":
                if solve != observed_solves + 1:
                    raise ValueError("Invalid progress sequence")
                observed_solves = solve
                continue
            if solve != observed_solves:
                raise ValueError("Message does not match progress")
            if kind == "primary_rejected":
                result["rejected_witnesses"].append({"reason": "primary_feed_not_net_consumed", "solve": solve})
                continue
            if kind == "invalid_candidate":
                result["rejected_witnesses"].append({"reason": "Worker candidate verification failed", "solve": solve})
                candidate_error = True
                continue
            if kind != "solution" or not isinstance(message.get("runs"), list):
                raise ValueError("Unknown or malformed solver message")
            runs = [Fraction(v) for v in message["runs"]]
            objective_value = Fraction(message["objective"])
        except (json.JSONDecodeError, KeyError, TypeError, ValueError, ZeroDivisionError):
            result["rejected_witnesses"].append({"reason": "Malformed solver response"})
            protocol_error = True
            continue
        active = [(column, count) for column, count in zip(columns, runs) if count > 0]
        records = {column["variant_id"]: column["process"] for column, _ in active}
        selections = {column["variant_id"]: column["selections"] for column, _ in active}
        ledger = net_ledger(records, {column["variant_id"]: count for column, count in active},
                            selections=selections, yield_mode=yield_mode)
        valid = (len(runs) == len(columns) and all(v >= 0 for v in runs) and ledger["status"] == "complete"
                 and ledger["net"].get(target_id, Fraction()) == target_amount
                 and all(amount >= 0 for resource, amount in ledger["net"].items() if resource not in feeds)
                 and (primary_feed_id is None or ledger["net"].get(primary_feed_id, Fraction()) < 0))
        total_objective = sum((cost * count for cost, count in zip(costs, runs)), Fraction())
        if not valid or total_objective != objective_value:
            result["rejected_witnesses"].append({"reason": "Exact independent witness verification failed"})
            protocol_error = True
            continue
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
        result["solutions"].append({"executions": executions, "ledger": ledger,
            "net_imports": {resource: -amount for resource, amount in ledger["net"].items() if amount < 0},
            "net_coproducts": {resource: amount for resource, amount in ledger["net"].items()
                               if amount > 0 and resource != target_id},
            "nominal_energy": {"status": "unknown" if unknown else "known", "total_eu": total_eu,
                               "eu_per_target": total_eu / target_amount if total_eu is not None else None,
                               "unknown_processes": unknown},
            "objective_value": total_objective, "integer_batch_scale": scale,
            "startup": startup, "witness_verified": True})
    limits = [] if summary is None else list(summary["limit_reasons"])
    if timed_out:
        limits.append("solver_timeout")
    elif worker.returncode != 0:
        limits.append("solver_failure")
        result["rejected_witnesses"].append({"reason": "Solver process failed", "detail": stderr[-1000:]})
    if summary is None and not timed_out:
        limits.append("solver_incomplete_response")
        result["rejected_witnesses"].append({"reason": "Solver failed before reporting completion",
                                             "detail": stderr[-1000:]})
    if candidate_error:
        limits.append("solver_invalid_candidate")
    if protocol_error:
        limits.append("solver_invalid_response")
    result["search"].update(solves=summary["solves"] if summary else observed_solves,
        complete=bool(summary and summary["complete"] and not limits), truncated=bool(limits),
        limit_reasons=sorted(set(limits)), elapsed_seconds=time.monotonic() - started)
    result["solutions"].sort(key=lambda solution: solution["objective_value"])
    result["status"] = ("complete" if result["solutions"] else "incomplete" if limits
                        else "infeasible" if summary else "unsupported")
    return result


def _solver_main(payload):
    """Run bounded exact LP subproblems in a disposable worker process."""
    from sympy import Matrix, Rational, SparseMatrix, zeros
    from sympy.solvers.simplex import InfeasibleLPError, UnboundedLPError, linprog

    def emit(message):
        print(json.dumps(message), flush=True)

    costs = [Rational(v) for v in payload["costs"]]
    rows = [[(index, Rational(value)) for index, value in row] for row in payload["constraints"]]
    # linprog needs a shaped inequality matrix even for a target-only network
    height = max(1, len(rows))
    matrix = SparseMatrix(height, len(costs), {(i, j): v for i, row in enumerate(rows) for j, v in row})
    bounds_rhs = zeros(height, 1)
    target = [[Rational(v) for v in payload["target"]]]
    amount = [Rational(payload["amount"])]
    primary = [Rational(v) for v in payload["primary"]] if payload["primary"] is not None else None

    # All admitted costs are positive and material balances are homogeneous.
    # Maximize output per unit cost from the feasible zero vector, then scale
    # to the requested amount. This avoids an artificial infeasible start
    # when zero-stock constraints and the target equality compete for a pivot.
    unit_matrix = matrix.col_join(Matrix([costs]))
    unit_rhs = bounds_rhs.col_join(Matrix([1]))
    maximize_target = [-value for value in target[0]]
    queue, queued, solutions = deque([(frozenset(), "cost")]), {(frozenset(), "cost")}, set()
    solves, limits = 0, set()
    while queue and solves < payload["max_solves"] and len(solutions) < payload["max_solutions"]:
        excluded, mode = queue.popleft()
        solves += 1
        emit({"type": "progress", "solve": solves})
        objective = primary if mode == "primary" else costs
        bounds = {i: (0, 0) for i in excluded} or None
        try:
            if mode == "cost":
                optimum, runs = linprog(maximize_target, unit_matrix, unit_rhs, bounds=bounds)
            else:
                solve_matrix, solve_rhs = matrix, bounds_rhs
                if mode == "primary_unbounded":
                    solve_matrix = matrix.col_join(Matrix([primary]))
                    solve_rhs = bounds_rhs.col_join(Matrix([-1]))
                optimum, runs = linprog(objective, solve_matrix, solve_rhs, target, amount, bounds=bounds)
        except InfeasibleLPError:
            # Zero always satisfies the unit problem. A primary probe is
            # only scheduled after a verified witness with this support.
            limits.add("solver_inconsistent")
            continue
        except UnboundedLPError:
            if mode == "primary":
                # Unbounded negative primary balance implies primary <= -1 is feasible.
                job = (excluded, "primary_unbounded")
                queued.add(job)
                queue.appendleft(job)
            else:
                limits.add("solver_unbounded")
            continue
        valid = (len(runs) == len(costs) and all(v >= 0 for v in runs)
                 and all(runs[i] == 0 for i in excluded)
                 and all(sum(a * runs[i] for i, a in row) <= 0 for row in rows)
                 and (mode != "primary_unbounded" or sum(a * x for a, x in zip(primary, runs)) <= -1))
        if valid and mode == "cost":
            output = sum(a * x for a, x in zip(target[0], runs))
            cost = sum(a * x for a, x in zip(costs, runs))
            valid = output == -optimum and output >= 0 and cost <= 1
            if valid and output == 0:
                # A positive target at any finite cost would scale to positive unit output
                continue
            if valid:
                valid = cost == 1
                runs = [x * amount[0] / output for x in runs]
        elif valid:
            valid = (sum(a * x for a, x in zip(target[0], runs)) == amount[0]
                     and sum(a * x for a, x in zip(objective, runs)) == optimum)
        if not valid:
            limits.add("solver_invalid_candidate")
            emit({"type": "invalid_candidate", "solve": solves})
            continue
        if primary is not None and sum(v * n for v, n in zip(primary, runs)) >= 0:
            emit({"type": "primary_rejected", "solve": solves})
            if mode == "cost":
                job = (excluded, "primary")
                if job not in queued:
                    queued.add(job)
                    queue.appendleft(job)
            continue
        active = [i for i, count in enumerate(runs) if count > 0]
        for index in active:
            job = (excluded | {index}, "cost")
            if job not in queued:
                if len(queued) >= payload["max_solves"]:
                    limits.add("alternative_support_limit")
                    break
                queued.add(job)
                queue.append(job)
        signature = tuple(runs)
        if signature not in solutions:
            solutions.add(signature)
            total_cost = sum(v * n for v, n in zip(costs, runs))
            emit({"type": "solution", "runs": [str(v) for v in runs], "objective": str(total_cost), "solve": solves})
    if queue:
        limits.add("solution_limit" if len(solutions) >= payload["max_solutions"] else "solve_limit")
    emit({"type": "summary", "solves": solves, "limit_reasons": sorted(limits), "complete": not limits})


if __name__ == "__main__":
    _solver_main(json.load(sys.stdin))
