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


def _unit_optimum(rows, costs, target, excluded):
    """Maximize target per unit cost from the feasible all-zero network.

    Each row stores basic + sum(coefficient * nonbasic) = RHS. The last
    constraint bounds cost by one. All other right sides are zero, so
    the slacks form a feasible basis without a feasibility phase.
    """
    rhs = -1
    width = len(costs)
    tableau = [{i: a for i, a in row if i not in excluded} for row in rows]
    budget = {i: cost for i, cost in enumerate(costs) if i not in excluded}
    budget[rhs] = Fraction(1)
    tableau.append(budget)
    basis = list(range(width, width + len(tableau)))
    objective = {i: -a for i, a in enumerate(target) if a and i not in excluded}

    # Bland's rule orders recipe variables first, then resource and cost slacks
    while True:
        entering = min((i for i, a in objective.items() if i != rhs and a < 0), default=None)
        if entering is None:
            break
        leaving = min((j for j, row in enumerate(tableau) if row.get(entering, 0) > 0),
                      key=lambda j: (tableau[j].get(rhs, 0) / tableau[j][entering], basis[j]))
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


def _certified_output(rows, costs, target, excluded, runs, prices):
    """Check a matching upper bound on the original columns, including zero optima.

    Nonnegative row prices that cover every available target coefficient
    bound achievable output by the cost-row price alone (all other RHS = 0).
    """
    if len(prices) != len(rows) + 1 or any(price < 0 for price in prices):
        return None
    bound = prices[-1]
    cover = [bound * cost for cost in costs]
    for price, row in zip(prices, rows):
        if price:
            for index, value in row:
                cover[index] += price * value
    if any(cover[i] < value for i, value in enumerate(target) if i not in excluded):
        return None
    if sum(c * x for c, x in zip(costs, runs)) > 1 or sum(a * x for a, x in zip(target, runs)) != bound:
        return None
    return bound


def _primary_probe(rows, costs, target, amount, primary, excluded, mode):
    """Fixed-output probes need a feasibility phase, unlike the unit problem."""
    from sympy import SparseMatrix, zeros
    from sympy.solvers.simplex import linprog

    constraints = rows
    if mode == "primary_unbounded":
        constraints = [*rows, list(enumerate(primary))]
    height = max(1, len(constraints))
    matrix = SparseMatrix(height, len(costs), {(i, j): v for i, row in enumerate(constraints) for j, v in row})
    rhs = zeros(height, 1)
    if mode == "primary_unbounded":
        rhs[-1] = -1
    bounds = {i: (0, 0) for i in excluded} or None
    objective = primary if mode == "primary" else costs
    optimum, runs = linprog(objective, matrix, rhs, [target], [amount], bounds=bounds)
    return Fraction(optimum), [Fraction(x) for x in runs]


def _solver_main(payload):
    def emit(message):
        print(json.dumps(message), flush=True)

    costs = [Fraction(v) for v in payload["costs"]]
    rows = [[(index, Fraction(value)) for index, value in row] for row in payload["constraints"]]
    target = [Fraction(v) for v in payload["target"]]
    amount = Fraction(payload["amount"])
    primary = [Fraction(v) for v in payload["primary"]] if payload["primary"] is not None else None
    queue, queued, solutions = deque([(frozenset(), "cost")]), {(frozenset(), "cost")}, set()
    solves, limits = 0, set()
    while queue and solves < payload["max_solves"] and len(solutions) < payload["max_solutions"]:
        excluded, mode = queue.popleft()
        solves += 1
        emit({"type": "progress", "solve": solves})
        if mode == "cost":
            runs, prices = _unit_optimum(rows, costs, target, excluded)
        else:
            from sympy.solvers.simplex import InfeasibleLPError, UnboundedLPError

            try:
                optimum, runs = _primary_probe(rows, costs, target, amount, primary, excluded, mode)
            except InfeasibleLPError:
                # The verified cost witness already proves fixed-output feasibility
                limits.add("solver_inconsistent")
                continue
            except UnboundedLPError:
                if mode == "primary":
                    # Unbounded consumption implies primary <= -1 is feasible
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
            output = _certified_output(rows, costs, target, excluded, runs, prices)
            if output == 0:
                # Any positive output at finite cost could scale to positive unit output
                continue
            valid = output is not None
            if valid:
                runs = [x * amount / output for x in runs]
        elif valid:
            objective = primary if mode == "primary" else costs
            valid = (sum(a * x for a, x in zip(target, runs)) == amount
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
