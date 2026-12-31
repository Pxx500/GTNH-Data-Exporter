"""Exact network optimization in an isolated, time-limited worker."""

import json
import sys
from collections import deque
from fractions import Fraction


def _eliminate(row, pivot, entering):
    factor = row.pop(entering, 0)
    if factor:
        for index, value in pivot.items():
            updated = row.get(index, 0) - factor * value
            if updated:
                row[index] = updated
            else:
                row.pop(index, None)


def _unit_optimum(rows, budget_row, objective_row, excluded):
    """Maximize a linear objective with one unit budget and homogeneous balances.

    Each row stores basic + sum(coefficient * nonbasic) = RHS. The last
    constraint has a right side of one. All other right sides are zero, so
    the slacks form a feasible basis without a feasibility phase.
    """
    rhs = -1
    width = len(budget_row)
    tableau = [{i: a for i, a in row if i not in excluded} for row in rows]
    budget = {i: a for i, a in enumerate(budget_row) if a and i not in excluded}
    budget[rhs] = Fraction(1)
    tableau.append(budget)
    basis = list(range(width, width + len(tableau)))
    objective = {i: -a for i, a in enumerate(objective_row) if a and i not in excluded}

    # Bland's rule orders recipe variables first, then resource and budget slacks
    while True:
        entering = min((i for i, a in objective.items() if i != rhs and a < 0), default=None)
        if entering is None:
            break
        leaving = min((j for j, row in enumerate(tableau) if row.get(entering, 0) > 0),
                      key=lambda j: (tableau[j].get(rhs, 0) / tableau[j][entering], basis[j]), default=None)
        if leaving is None:
            return None
        pivot = tableau[leaving]
        divisor = pivot.pop(entering)
        pivot[basis[leaving]] = Fraction(1)
        basis[leaving] = entering
        for index in pivot:
            pivot[index] /= divisor
        for row in tableau:
            if row is not pivot:
                _eliminate(row, pivot, entering)
        _eliminate(objective, pivot, entering)

    runs = [Fraction()] * width
    for index, row in zip(basis, tableau):
        if index < width:
            runs[index] = row.get(rhs, Fraction())
    prices = [objective.get(width + i, 0) for i in range(len(tableau))]
    return runs, prices


def _certified_output(rows, budget_row, objective_row, excluded, runs, prices):
    """Check a matching upper bound on the original columns, including zero optima.

    Nonnegative row prices that cover every available objective coefficient
    bound achievable output by the budget price alone (all other RHS = 0).
    """
    if len(prices) != len(rows) + 1 or any(price < 0 for price in prices):
        return None
    bound = prices[-1]
    cover = [bound * a for a in budget_row]
    for price, row in zip(prices, rows):
        if price:
            for index, value in row:
                cover[index] += price * value
    if any(cover[i] < value for i, value in enumerate(objective_row) if i not in excluded):
        return None
    if (sum(a * x for a, x in zip(budget_row, runs)) > 1
            or sum(a * x for a, x in zip(objective_row, runs)) != bound):
        return None
    return bound


def _fixed_consumption(rows, costs, target, amount, primary, excluded):
    """Minimize cost at fixed output with at least one unit of net feed consumption."""
    from sympy import SparseMatrix, zeros
    from sympy.solvers.simplex import linprog

    constraints = [*rows, list(enumerate(primary))]
    matrix = SparseMatrix(len(constraints), len(costs), {(i, j): v for i, row in enumerate(constraints) for j, v in row})
    rhs = zeros(len(constraints), 1)
    rhs[-1] = -1
    bounds = {i: (0, 0) for i in excluded} or None
    optimum, runs = linprog(costs, matrix, rhs, [target], [amount], bounds=bounds)
    return Fraction(optimum), [Fraction(x) for x in runs]


def _balances(payload):
    rows = [[(index, Fraction(value)) for index, value in row] for row in payload["constraints"]]
    target = [Fraction(v) for v in payload["target"]]
    primary = [Fraction(v) for v in payload["primary"]] if payload["primary"] is not None else None
    return rows, target, primary


def _primary_problem(rows, target, primary):
    # Maximize net consumption with 0 <= output <= 1. A finite positive
    # optimum reaches output 1 by scaling. A consuming ray at zero output
    # can augment the existing cost witness.
    return [*rows, [(i, -v) for i, v in enumerate(target) if v]], target, [-v for v in primary]


def check_zero_bound(payload, proof):
    """Check the worker's impossibility claim over every original column."""
    if not isinstance(proof, dict) or not isinstance(proof.get("prices"), list):
        return False
    if not all(isinstance(v, str) for v in proof["prices"]):
        return False
    prices = [Fraction(v) for v in proof["prices"]]
    rows, target, primary = _balances(payload)
    if proof.get("mode") == "cost":
        budget, objective = [Fraction(v) for v in payload["costs"]], target
    elif proof.get("mode") == "primary" and primary is not None:
        rows, budget, objective = _primary_problem(rows, target, primary)
    else:
        return False
    # Zero executions are feasible for either homogeneous problem. Only a
    # matching upper bound proves that no positive result can exist.
    return _certified_output(rows, budget, objective, set(), [0] * len(target), prices) == 0


def _solver_main(payload):
    def emit(message):
        print(json.dumps(message), flush=True)

    costs = [Fraction(v) for v in payload["costs"]]
    rows, target, primary = _balances(payload)
    amount = Fraction(payload["amount"])
    zero_bound = None
    queue, queued, solutions = deque([(frozenset(), "cost")]), {(frozenset(), "cost")}, set()
    solves, limits = 0, set()
    while queue and solves < payload["max_solves"] and len(solutions) < payload["max_solutions"]:
        excluded, mode = queue.popleft()
        solves += 1
        emit({"type": "progress", "solve": solves})
        constraints = rows
        if mode == "primary_unbounded":
            from sympy.solvers.simplex import InfeasibleLPError, UnboundedLPError

            try:
                optimum, runs = _fixed_consumption(rows, costs, target, amount, primary, excluded)
            except InfeasibleLPError:
                limits.add("solver_inconsistent")
                continue
            except UnboundedLPError:
                limits.add("solver_unbounded")
                continue
            valid = (sum(a * x for a, x in zip(primary, runs)) <= -1
                     and sum(a * x for a, x in zip(target, runs)) == amount
                     and sum(a * x for a, x in zip(costs, runs)) == optimum)
        else:
            budget, objective = costs, target
            if mode == "primary":
                constraints, budget, objective = _primary_problem(rows, target, primary)
            candidate = _unit_optimum(constraints, budget, objective, excluded)
            if candidate is None:
                if mode == "primary":
                    job = (excluded, "primary_unbounded")
                    queued.add(job)
                    queue.appendleft(job)
                else:
                    limits.add("solver_unbounded")
                continue
            runs, prices = candidate
            optimum = _certified_output(constraints, budget, objective, excluded, runs, prices)
            valid = optimum is not None
        valid = (valid and len(runs) == len(costs) and all(v >= 0 for v in runs)
                 and all(runs[i] == 0 for i in excluded)
                 and all(sum(a * runs[i] for i, a in row) <= 0 for row in constraints))
        if valid and mode != "primary_unbounded":
            output = sum(a * x for a, x in zip(target, runs))
            if optimum == 0:
                if not excluded:
                    zero_bound = {"mode": mode, "prices": [str(v) for v in prices]}
                if mode == "primary":
                    emit({"type": "primary_rejected", "solve": solves})
                continue
            valid = output > 0 and (mode == "cost" or output == 1)
            if valid:
                runs = [x * amount / output for x in runs]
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
    emit({"type": "summary", "solves": solves, "limit_reasons": sorted(limits), "complete": not limits,
          "solution_count": len(solutions), "zero_bound": zero_bound})


if __name__ == "__main__":
    _solver_main(json.load(sys.stdin))
