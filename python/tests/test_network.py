import io
import json
import subprocess
from contextlib import redirect_stdout
import unittest
from functools import partial
from unittest.mock import patch
from fractions import Fraction

from gtnh_data.network import NetSupply, nominal_energy, solve_network as solve
from gtnh_data.network_solver import _certified_output, _solver_main, _unit_optimum
from .test_balance import recipe, slot


# Worker startup includes the symbolic solver import on a cold machine.
solve_network = partial(solve, timeout_seconds=30)


def variant(id, inputs, outputs, eu, duration=1):
    record = recipe(id, inputs, [(resource, amount, Fraction(1)) for resource, amount in outputs])
    record.update(eu_per_tick=eu, duration_ticks=duration, amperage=4)
    return {"variant_id": id, "process_id": id, "process": record, "selections": {}}


class NetSupplyTests(unittest.TestCase):
    def test_reverse_conversions_credit_only_the_surplus(self):
        for returned, available in [(1, set()), (2, {"gas", "slag"}), (3, {"empty", "filled", "gas", "slag"})]:
            with self.subTest(returned=returned):
                supply = NetSupply("recipe_runs", "guaranteed")
                supply.observe(variant("fill", [slot("empty", 2)], [("filled", 3), ("slag", 1)], None))
                supply.observe(variant("drain", [slot("filled", 3)], [("empty", returned), ("gas", 2)], None))
                supply.advance()
                self.assertEqual(supply.available, available)

    def test_second_debit_must_be_covered_before_propagating_a_conversion(self):
        supply = NetSupply("recipe_runs", "guaranteed")
        supply.observe(variant("fill", [slot("empty", 1), slot("water", 1)], [("filled", 1)], 4))
        supply.observe(variant("drain", [slot("filled", 1)], [("empty", 1), ("gas", 1)], 4))
        supply.available.add("empty")
        supply.advance()
        self.assertEqual(supply.available, {"empty"})
        supply.available.add("water")
        supply.advance()
        self.assertEqual(supply.available, {"empty", "water", "filled", "gas"})

    def test_hint_respects_yield_mode_and_unknown_energy(self):
        producer = variant("grow", [slot("seed", 1)], [("seed", 3)], None)
        producer["process"]["outputs"][0]["chance"] = {"numerator": 1, "denominator": 2}
        for objective, mode, ready in [("recipe_runs", "guaranteed", False),
                                       ("nominal_eu", "expected", False), ("recipe_runs", "expected", True)]:
            with self.subTest(objective=objective, mode=mode):
                supply = NetSupply(objective, mode)
                supply.observe(producer)
                supply.advance()
                self.assertEqual("seed" in supply.available, ready)


class NetworkTests(unittest.TestCase):
    def test_base_plan_orders_producer_before_consumer_without_importing_its_parts(self):
        records = [variant("assembler", [slot("part", 2), slot("base", 1)], [("target", 1)], None),
                   variant("producer", [slot("base", 1), slot("tool", 1, "presence")], [("part", 1)], None)]
        plan = solve_network(records, target_id="target", allowed_feed_ids={"base"}, objective="recipe_runs")
        self.assertEqual(plan["status"], "complete")
        solution = plan["solutions"][0]
        self.assertEqual(solution["startup"]["required_start_stock"], {"base": 3, "tool": 1})
        self.assertEqual([step["process_id"] for step in solution["startup"]["steps"]], ["producer", "assembler"])

    def test_unrecycled_container_is_a_real_cofeed_and_closed_recycling_adds_energy(self):
        electrolysis = variant("electrolysis", [slot("water", 1000), slot("empty_cell", 1),
            slot("circuit", 1, "presence")], [("hydrogen", 2000), ("oxygen_cell", 1)], 30, 2000)
        open_result = solve_network([electrolysis], target_id="hydrogen", target_amount=2000,
                                    allowed_feed_ids={"water"}, primary_feed_id="water")
        self.assertIn(open_result["status"], ("infeasible", "incomplete"))
        if open_result["status"] == "incomplete":
            self.assertIn("solver_invalid_candidate", open_result["search"]["limit_reasons"])
        cofed = solve_network([electrolysis], target_id="hydrogen", target_amount=2000,
                              allowed_feed_ids={"water", "empty_cell"}, primary_feed_id="water")
        self.assertEqual(cofed["solutions"][0]["net_imports"], {"water": 1000, "empty_cell": 1})
        recycling = variant("recycling", [slot("oxygen_cell", 1)], [("empty_cell", 1), ("oxygen", 1000)], 16)
        closed = solve_network([electrolysis, recycling], target_id="hydrogen", target_amount=2000,
                               allowed_feed_ids={"water"}, primary_feed_id="water")
        solution = closed["solutions"][0]
        self.assertEqual(solution["nominal_energy"]["total_eu"], 60016)
        self.assertEqual(solution["nominal_energy"]["eu_per_target"], Fraction(3751, 125))
        self.assertEqual(solution["net_imports"], {"water": 1000})
        self.assertEqual(solution["startup"]["required_start_stock"], {"water": 1000, "empty_cell": 1, "circuit": 1})

    def test_missing_net_supply_cascades_before_worker_startup(self):
        records = [variant("assembly", [slot("part", 1)], [("product", 1)], 1),
                   variant("part", [slot("reagent", 1)], [("part", 1)], 1),
                   variant("loss", [slot("reagent", 2)], [("reagent", 1)], 1)]
        with patch("gtnh_data.network.subprocess.Popen") as launch:
            result = solve_network(records, target_id="product", allowed_feed_ids=set(),
                                   start_stock={"reagent": 10})
            launch.assert_not_called()
        self.assertEqual(result["status"], "infeasible")
        self.assertEqual(result["search"]["columns"], 3)
        self.assertEqual(result["search"]["solves"], 0)

    def test_pruning_keeps_other_producers_and_original_variant_ids(self):
        records = [variant("blocked", [slot("missing", 1)], [("part", 1)], 1),
                   variant("good", [slot("feed", 1)], [("part", 1)], 5),
                   variant("assembly", [slot("part", 1)], [("product", 1)], 1)]
        result = solve_network(records, target_id="product", allowed_feed_ids={"feed"})
        self.assertEqual(result["status"], "complete")
        solution, = result["solutions"]
        self.assertEqual(solution["objective_value"], 6)
        self.assertEqual([step["variant_id"] for step in solution["executions"]], ["good", "assembly"])

    def test_lossy_regeneration_cannot_hide_an_external_reagent(self):
        records = [variant("a", [slot("water", 1), slot("x", 2)], [("y", 1), ("hydrogen", 1)], 1),
                   variant("b", [slot("y", 1)], [("x", 1)], 1)]
        result = solve_network(records, target_id="hydrogen", allowed_feed_ids={"water"})
        self.assertEqual(result["status"], "infeasible")
        self.assertTrue(result["search"]["complete"])
        self.assertEqual(result["rejected_witnesses"], [])
        cofed = solve_network(records, target_id="hydrogen", allowed_feed_ids={"water", "x"})
        self.assertEqual(cofed["solutions"][0]["net_imports"], {"water": 1, "x": 2})

    def test_exact_unit_cost_optimum_scales_to_the_requested_net_output(self):
        records = [variant("blocked", [slot("absent", 1)], [("target", 10)], 1),
                   variant("small", [slot("feed", 1)], [("target", 1)], 3),
                   variant("bulk", [slot("feed", 2)], [("target", 5)], 7)]
        result = solve_network(records, target_id="target", target_amount=Fraction(2, 3),
                               allowed_feed_ids={"feed"})
        self.assertTrue(result["search"]["complete"], result)
        self.assertEqual(result["rejected_witnesses"], [])
        cheap, other = result["solutions"]
        self.assertEqual(cheap["objective_value"], Fraction(14, 15))
        self.assertEqual(cheap["net_imports"], {"feed": Fraction(4, 15)})
        self.assertEqual(cheap["ledger"]["net"]["target"], Fraction(2, 3))
        self.assertEqual(other["objective_value"], 2)

    def test_unused_primary_feed_is_rejected_before_returning_other_networks(self):
        records = [variant("unrelated", [slot("x", 1)], [("x", 1), ("hydrogen", 1)], 1),
                   variant("water", [slot("water", 1)], [("hydrogen", 1)], 5)]
        result = solve_network(records, target_id="hydrogen", allowed_feed_ids={"water"}, primary_feed_id="water")
        self.assertEqual(result["status"], "complete")
        self.assertTrue(any(row["reason"] == "primary_feed_not_net_consumed" for row in result["rejected_witnesses"]))
        self.assertTrue(all(solution["ledger"]["net"]["water"] < 0 for solution in result["solutions"]))
        self.assertEqual(result["solutions"][0]["nominal_energy"]["eu_per_target"], 5)

    def test_primary_feasibility_can_require_the_cheapest_recipe_as_a_coproduct_source(self):
        records = [variant("reference", [slot("F", 1), slot("X", 1)], [("T", 1)], 320),
                   variant("coproduct", [slot("G", 1)], [("X", 1), ("T", 1)], 160)]
        result = solve_network(records, target_id="T", target_amount=2,
                               allowed_feed_ids={"F", "G"}, primary_feed_id="F")
        self.assertEqual(result["status"], "complete", result)
        solution = result["solutions"][0]
        self.assertEqual(solution["nominal_energy"]["total_eu"], 480)
        self.assertEqual(solution["net_imports"], {"F": 1, "G": 1})
        self.assertNotIn("X", solution["ledger"]["net"])

    def test_primary_feasibility_is_incomplete_when_solve_budget_ends_after_rejection(self):
        records = [variant("f", [slot("F", 1)], [("T", 1)], 2),
                   variant("g", [slot("G", 1)], [("T", 1)], 1)]
        result = solve_network(records, target_id="T", allowed_feed_ids={"F", "G"},
                               primary_feed_id="F", max_solves=1)
        self.assertEqual(result["status"], "incomplete")
        self.assertFalse(result["search"]["complete"])
        self.assertIn("solve_limit", result["search"]["limit_reasons"])

    def test_primary_probe_cannot_count_consumption_by_destroying_the_target(self):
        records = [variant("source", [slot("G", 1)], [("T", 1), ("F", 2)], 1),
                   variant("sink", [slot("T", 1), slot("F", 1)], [("waste", 1)], 1)]
        result = solve_network(records, target_id="T", allowed_feed_ids={"F", "G"}, primary_feed_id="F")
        self.assertEqual(result["status"], "infeasible")
        self.assertTrue(result["search"]["complete"])
        self.assertEqual(result["search"]["solves"], 2)

    def test_primary_probe_scales_a_fractional_target_and_checks_the_dual_bound(self):
        payload = {"constraints": [], "target": ["1", "3"], "amount": "2/7",
                   "costs": ["1", "6"], "primary": ["0", "-2"], "max_solutions": 1, "max_solves": 2}
        output = io.StringIO()
        with patch("gtnh_data.network_solver._fixed_consumption") as fixed, redirect_stdout(output):
            _solver_main(payload)
        fixed.assert_not_called()
        messages = [json.loads(line) for line in output.getvalue().splitlines()]
        solution, = [m for m in messages if m["type"] == "solution"]
        self.assertEqual(solution["runs"], ["0", "2/21"])
        self.assertEqual(solution["objective"], "4/7")
        output = io.StringIO()
        with patch("gtnh_data.network_solver._unit_optimum", side_effect=[
                ([Fraction(1), 0], [1]), ([0, 0], [0, 0])]), redirect_stdout(output):
            _solver_main(payload)
        summary = json.loads(output.getvalue().splitlines()[-1])
        self.assertIn("solver_invalid_candidate", summary["limit_reasons"])
        self.assertFalse(summary["complete"])

    def test_primary_feasibility_preserves_arbitrarily_small_exact_consumption(self):
        records = [variant("f", [slot("F", Fraction(1, 10**12))], [("T", 1)], 2),
                   variant("g", [slot("G", 1)], [("T", 1)], 1)]
        result = solve_network(records, target_id="T", allowed_feed_ids={"F", "G"}, primary_feed_id="F")
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual(result["solutions"][0]["net_imports"]["F"], Fraction(1, 10**12))

    def test_primary_feasibility_handles_unbounded_primary_consumption(self):
        records = [variant("target", [slot("G", 1)], [("T", 1)], 1),
                   variant("side", [slot("F", 1)], [("W", 1)], 2)]
        result = solve_network(records, target_id="T", allowed_feed_ids={"F", "G"},
                               primary_feed_id="F", max_solutions=1)
        self.assertEqual(result["status"], "complete", result)
        self.assertGreater(result["solutions"][0]["net_imports"]["F"], 0)
        self.assertEqual(result["search"]["solves"], 3)

    def test_primary_feasibility_proves_no_primary_consumption(self):
        record = variant("g", [slot("G", 1)], [("T", 1)], 1)
        result = solve_network([record], target_id="T", allowed_feed_ids={"F", "G"}, primary_feed_id="F")
        self.assertEqual(result["status"], "infeasible", result)
        self.assertTrue(result["search"]["complete"])

    def test_sparse_worker_request_omits_presence_and_zero_net_but_counts_them_for_limits(self):
        records = [variant("p", [slot("tool", 1, "presence"), slot("loop", 1), slot("x", Fraction(1, 3))],
                           [("loop", 1), ("target", 2)], 1),
                   variant("q", [slot("feed", 1)], [("x", 4)], 2)]
        args = dict(target_id="target", allowed_feed_ids=["feed"], primary_feed_id="feed")
        with patch("gtnh_data.network.subprocess.Popen") as launch:
            limited = solve_network(records, max_rows=4, **args)
            self.assertEqual(limited["search"]["limit_reasons"], ["candidate_row_limit"])
            launch.assert_not_called()
            launch.return_value.communicate.return_value = ("", "")
            result = solve_network(records, max_rows=5, **args)
            self.assertEqual(result["search"]["rows"], 5)
            request = json.loads(launch.return_value.communicate.call_args.args[0])
        self.assertEqual(request["constraints"], [[[0, "1/3"], [1, "-4"]]])
        self.assertEqual(request["target"], ["2", "0"])
        self.assertEqual(request["primary"], ["0", "-1"])

    def test_exact_unit_optima_match_general_lp_with_exclusions_and_degenerate_rows(self):
        from random import Random
        from sympy.solvers.simplex import linprog

        rng = Random(20261231)
        for case in range(40):
            width = rng.randrange(1, 8)

            def coefficient():
                return Fraction(rng.choice((0, 0, 0, -2, -1, 1, 3)), rng.randrange(1, 5))

            target = [coefficient() for _ in range(width)]
            costs = [Fraction(rng.randrange(1, 6), rng.randrange(1, 4)) for _ in range(width)]
            matrix = [[coefficient() for _ in range(width)] for _ in range(rng.randrange(7))]
            rows = [[(i, a) for i, a in enumerate(row) if a] for row in matrix]
            excluded = {i for i in range(width) if rng.random() < 0.2}
            with self.subTest(case=case):
                optimum, _ = linprog([-v for v in target], [*matrix, costs], [0] * len(rows) + [1],
                                     bounds={i: (0, 0) for i in excluded} or None)
                runs, prices = _unit_optimum(rows, costs, target, excluded)
                self.assertTrue(all(x >= 0 for x in runs))
                self.assertTrue(all(runs[i] == 0 for i in excluded))
                self.assertTrue(all(sum(a * runs[i] for i, a in row) <= 0 for row in rows))
                self.assertEqual(_certified_output(rows, costs, target, excluded, runs, prices), -optimum)

    def test_worker_rejects_uncertified_zero_and_suboptimal_feasible_output(self):
        payload = {"constraints": [], "target": ["1", "2"], "amount": "1",
                   "costs": ["1", "1"], "primary": None, "max_solutions": 1, "max_solves": 1}
        for runs, prices in (([0, 0], [0]), ([1, 0], [1]), ([1, 0], [2]), ([0, 1], [-1])):
            output = io.StringIO()
            with self.subTest(runs=runs, prices=prices), redirect_stdout(output), patch(
                    "gtnh_data.network_solver._unit_optimum", return_value=(runs, prices)):
                _solver_main(payload)
                messages = [json.loads(line) for line in output.getvalue().splitlines()]
                self.assertEqual([row["type"] for row in messages], ["progress", "invalid_candidate", "summary"])
                self.assertFalse(messages[-1]["complete"])
                self.assertIn("solver_invalid_candidate", messages[-1]["limit_reasons"])

    def test_equal_cost_routes_keep_order_across_support_exclusions(self):
        records = [variant(name, [slot("feed", 1)], [("target", 1)], 3) for name in ("b", "c", "a")]
        result = solve_network(records, target_id="target", allowed_feed_ids=["feed"])
        self.assertEqual([s["executions"][0]["variant_id"] for s in result["solutions"]], ["b", "c", "a"])
        self.assertTrue(result["search"]["complete"])

    def test_worker_rejects_candidate_with_unbalanced_forbidden_input(self):
        payload = {"constraints": [[[1, "1"]]], "target": ["1", "1"], "amount": "1",
                   "costs": ["1", "2"], "primary": None, "max_solutions": 3, "max_solves": 3}
        output = io.StringIO()
        with patch("gtnh_data.network_solver._unit_optimum", side_effect=[
                ([1, 0], [0, 1]), ([0, Fraction(1, 2)], [0, Fraction(1, 2)])]), redirect_stdout(output):
            _solver_main(payload)
        messages = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(sum(row["type"] == "solution" for row in messages), 1)
        self.assertTrue(any(row["type"] == "invalid_candidate" for row in messages))
        self.assertFalse(messages[-1]["complete"])
        self.assertIn("solver_invalid_candidate", messages[-1]["limit_reasons"])

    def test_missing_or_false_worker_proof_cannot_rule_out_a_feasible_recipe(self):
        record = variant("direct", [slot("feed", 1)], [("target", 1)], 1)
        progress = {"type": "progress", "solve": 1}
        summary = {"type": "summary", "solves": 1, "solution_count": 0, "complete": True, "limit_reasons": []}
        # A summary alone says nothing about whether the target is reachable.
        for change in ({}, {"solution_count": 1}, {"zero_bound": {"mode": "cost", "prices": ["0"]}},
                       {"zero_bound": {"mode": "primary", "prices": ["0", "0"]}}):
            with self.subTest(change=change), patch("gtnh_data.network.subprocess.Popen") as launch:
                worker = launch.return_value
                worker.communicate.return_value = (json.dumps(progress) + "\n" + json.dumps({**summary, **change}), "")
                worker.returncode = 0
                result = solve_network([record], target_id="target", allowed_feed_ids={"feed"}, primary_feed_id="feed")
                self.assertEqual(result["status"], "incomplete")
                self.assertIn("solver_invalid_response", result["search"]["limit_reasons"])

    def test_missing_or_duplicate_solution_keeps_only_the_verified_witness(self):
        records = [variant(pid, [slot("feed", 1)], [("target", 1)], 1) for pid in ("a", "b")]
        first = {"type": "progress", "solve": 1}
        second = {"type": "progress", "solve": 2}
        solution = {"type": "solution", "solve": 1, "runs": ["1", "0"], "objective": "1"}
        for label, extra, count in (("duplicate", [solution], 1),
                                    ("repeated in next solve", [second, dict(solution, solve=2)], 2),
                                    ("lost second solution", [second], 2)):
            with self.subTest(label=label), patch("gtnh_data.network.subprocess.Popen") as launch:
                summary = {"type": "summary", "solves": count, "solution_count": count,
                           "complete": True, "limit_reasons": []}
                messages = [first, solution, *extra, summary]
                worker = launch.return_value
                worker.communicate.return_value = ("\n".join(map(json.dumps, messages)), "")
                worker.returncode = 0
                result = solve_network(records, target_id="target", allowed_feed_ids={"feed"})
                self.assertEqual(len(result["solutions"]), 1)
                self.assertTrue(result["solutions"][0]["witness_verified"])
                self.assertFalse(result["search"]["complete"])
                self.assertIn("solver_invalid_response", result["search"]["limit_reasons"])

    def test_closed_exchange_cannot_supply_a_net_withdrawal(self):
        records = [variant("fill", [slot("empty", 2)], [("filled", 3)], 1),
                   variant("drain", [slot("filled", 3)], [("empty", 2)], 1),
                   variant("finish", [slot("empty", 1)], [("target", 1)], 1)]
        result = solve_network(records, target_id="target", allowed_feed_ids=[])
        self.assertEqual(result["status"], "infeasible")
        self.assertTrue(result["search"]["complete"])
        self.assertGreater(result["search"]["solves"], 0)

    def test_worker_failure_and_malformed_protocol_cannot_claim_completion(self):
        record = variant("valid", [slot("feed", 1)], [("target", 1)], 1)
        good = ('{"type":"progress","solve":1}\n'
                '{"type":"progress","solve":2}\n'
                '{"type":"summary","solves":2,"solution_count":0,"complete":true,"limit_reasons":[],'
                '"zero_bound":{"mode":"primary","prices":["0","0"]}}\n')
        cases = [(good, 1), (good + 'broken\n', 0), ('{}\n' + good, 0),
                 ('{"type":"summary","solves":0,"complete":true,"limit_reasons":[]}\n', 0)]
        for stdout, returncode in cases:
            with self.subTest(stdout=stdout, returncode=returncode), patch("gtnh_data.network.subprocess.Popen") as launch:
                worker = launch.return_value
                worker.communicate.return_value = (stdout, "")
                worker.returncode = returncode
                result = solve_network([record], target_id="target", allowed_feed_ids={"feed", "other"},
                                       primary_feed_id="other")
                self.assertEqual(result["status"], "incomplete", result)
                self.assertFalse(result["search"]["complete"])

    def test_independent_rejection_invalidates_worker_completion(self):
        # Keep both columns viable in isolation from the worker response.
        # The second requires Z from the first and cannot run alone
        records = [variant("f", [slot("F", 1)], [("T", 1), ("Z", 1)], 1),
                   variant("z", [slot("Z", 1)], [("T", 1)], 1)]
        stdout = ('{"type":"progress","solve":1}\n'
                  '{"type":"solution","solve":1,"runs":["1","0"],"objective":"1"}\n'
                  '{"type":"progress","solve":2}\n'
                  '{"type":"solution","solve":2,"runs":["0","1"],"objective":"1"}\n'
                  '{"type":"summary","solves":2,"solution_count":2,"complete":true,"limit_reasons":[]}\n')
        with patch("gtnh_data.network.subprocess.Popen") as launch:
            worker = launch.return_value
            worker.communicate.return_value = (stdout, "")
            worker.returncode = 0
            result = solve_network(records, target_id="T", allowed_feed_ids={"F"})
        self.assertEqual(len(result["solutions"]), 1)
        self.assertFalse(result["search"]["complete"])
        self.assertIn("solver_invalid_response", result["search"]["limit_reasons"])

    def test_unknown_and_nonpositive_energy_are_not_free_but_base_planning_keeps_them_unknown(self):
        records = [variant("unknown", [slot("base_a", 2), slot("base_b", 3)], [("widget", 2)], None),
                   variant("zero", [slot("base_a", 1)], [("widget", 1)], 0),
                   variant("negative", [slot("base_a", 1)], [("widget", 1)], -8)]
        audit = solve_network(records, target_id="widget", allowed_feed_ids={"base_a", "base_b"})
        self.assertEqual(audit["status"], "unsupported")
        self.assertEqual(len(audit["exclusions"]), 3)
        plan = solve_network(records[:1], target_id="widget", target_amount=3,
                             allowed_feed_ids={"base_a", "base_b"}, objective="recipe_runs",
                             start_stock={"base_a": 6, "base_b": 9})
        solution = plan["solutions"][0]
        self.assertEqual(solution["net_imports"], {"base_a": 3, "base_b": Fraction(9, 2)})
        self.assertEqual(solution["integer_batch_scale"], 2)
        self.assertIsNone(solution["nominal_energy"]["total_eu"])
        self.assertEqual(solution["nominal_energy"]["status"], "unknown")
        self.assertTrue(solution["startup"]["feasible"])

    def test_selected_or_quantity_presence_and_fractional_scaling_are_preserved(self):
        record = variant("or", [slot("unused", 1), slot("mold", 2, "presence")], [("hydrogen", 2)], 10)
        record["process"]["inputs"][0]["choices"].append(slot("water", 5)["choices"][0])
        record["selections"] = {"0": {"choice_index": 1, "resource_id": "water"}}
        result = solve_network([record], target_id="hydrogen", allowed_feed_ids={"water"})
        solution = result["solutions"][0]
        self.assertEqual(solution["net_imports"], {"water": Fraction(5, 2)})
        self.assertEqual(solution["executions"][0]["ledger"]["consumed"], {"water": Fraction(5, 2)})
        self.assertEqual(solution["ledger"]["presence"], {"mold": 2})
        self.assertEqual(solution["startup"]["required_start_stock"], {"water": 5, "mold": 2})
        self.assertEqual(solution["executions"][0]["selections"], record["selections"])

    def test_missing_chance_and_request_deadline_are_explicit(self):
        record = variant("unknown_chance", [slot("water", 1)], [("hydrogen", 1)], 1)
        record["process"]["outputs"][0]["chance"] = None
        unknown = solve_network([record], target_id="hydrogen", allowed_feed_ids={"water"})
        self.assertEqual(unknown["status"], "unsupported")
        self.assertEqual(unknown["exclusions"][0]["kind"], "unsupported_accounting")
        valid = variant("valid", [slot("water", 1)], [("hydrogen", 1)], 1)
        with patch("gtnh_data.network.subprocess.Popen") as launch:
            worker = launch.return_value
            worker.communicate.side_effect = [subprocess.TimeoutExpired("solver", 1), ("", "")]
            limited = solve_network([valid], target_id="hydrogen", allowed_feed_ids={"water"})
            worker.kill.assert_called_once_with()
            self.assertEqual(worker.communicate.call_count, 2)
        self.assertEqual(limited["status"], "incomplete")
        self.assertIn("solver_timeout", limited["search"]["limit_reasons"])
        self.assertFalse(limited["solutions"])

    def test_public_rational_inputs_and_energy_units_are_not_coerced(self):
        record = variant("valid", [slot("water", 1)], [("hydrogen", 1)], 1)
        for amount in [True, -1, {"numerator": 1, "denominator": 0}]:
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                solve_network([record], target_id="hydrogen", target_amount=amount, allowed_feed_ids={"water"})
        record["process"]["conditions"]["energy_unit"] = "rf"
        self.assertIsNone(nominal_energy(record["process"])[0])

    def test_expected_rates_are_not_guaranteed_stock(self):
        record = variant("chance", [slot("water", 1)], [("hydrogen", 2)], 100)
        record["process"]["outputs"][0]["chance"] = {"numerator": 1, "denominator": 2}
        guaranteed = solve_network([record], target_id="hydrogen", allowed_feed_ids={"water"})
        self.assertEqual(guaranteed["status"], "infeasible")
        expected = solve_network([record], target_id="hydrogen", allowed_feed_ids={"water"},
                                 yield_mode="expected", start_stock={"water": 1})
        self.assertEqual(expected["status"], "complete")
        solution = expected["solutions"][0]
        self.assertEqual(solution["nominal_energy"]["eu_per_target"], 100)
        self.assertIsNone(solution["startup"]["feasible"])
        self.assertTrue(solution["ledger"]["uncertainty"])

    def test_candidate_bounds_are_incomplete_instead_of_unsupported_or_infeasible(self):
        records = [variant("a", [slot("water", 1)], [("hydrogen", 1)], 10),
                   variant("b", [slot("water", 2)], [("hydrogen", 1)], 20)]
        result = solve_network(records, target_id="hydrogen", allowed_feed_ids={"water"}, max_columns=1)
        self.assertEqual(result["status"], "incomplete")
        self.assertFalse(result["search"]["complete"])
        self.assertIn("candidate_column_limit", result["search"]["limit_reasons"])

    def test_joint_regeneration_is_verified_with_energy_coproducts_and_startup(self):
        variants = [variant("a", [slot("water", 1), slot("x", 1)], [("y", 1), ("hydrogen", 1)], 100),
                    variant("b", [slot("y", 1)], [("x", 1), ("oxygen", 1)], 10),
                    variant("direct", [slot("water", 1)], [("hydrogen", 1)], 200)]
        result = solve_network(variants, target_id="hydrogen", allowed_feed_ids={"water"},
                               primary_feed_id="water", max_solutions=1)
        self.assertEqual(result["status"], "complete")
        solution = result["solutions"][0]
        self.assertEqual({step["process_id"] for step in solution["executions"]}, {"a", "b"})
        self.assertEqual(solution["ledger"]["net"], {"water": Fraction(-1), "hydrogen": Fraction(1), "oxygen": Fraction(1)})
        self.assertEqual(solution["nominal_energy"]["total_eu"], Fraction(110))
        self.assertEqual(solution["nominal_energy"]["eu_per_target"], Fraction(110))
        self.assertEqual(solution["startup"]["required_start_stock"], {"water": Fraction(1), "x": Fraction(1)})
        self.assertTrue(solution["witness_verified"])


if __name__ == "__main__":
    unittest.main()
