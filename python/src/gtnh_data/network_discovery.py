"""Discover bounded producer variants with the same predicate and scope rules as Dataset."""

import json
from collections import Counter, deque, namedtuple
from itertools import product

from .artifacts import DatasetError, _json
from .balance import native_projection_issue
from .matching import accounting_key, choice_resources, consumes, match_key


_HINT_PROCESS_LIMIT = 512
_HINT_FANOUT = 48
_MAX_CONNECTIONS_PER_RESOURCE = 256


def _feed_neighborhood(connection, feeds, excluded_ids):
    """Two bounded steps along literal inputs, used only to order producers.

    Don't let a ubiquitous container or a large feed profile expand into
    a scan of the snapshot. Hints never admit a process or prove supply.
    """
    distance = {}
    frontier = feeds
    visited = feeds | excluded_ids
    remaining = _HINT_PROCESS_LIMIT
    for depth in (1, 2):
        layer = set()
        for rid in sorted(frontier):
            ids = [row[0] for row in connection.execute("""
                SELECT process_id FROM inputs WHERE resource_id=? AND role='consume'
                ORDER BY process_id LIMIT ?""", (rid, _HINT_FANOUT))]
            if not ids or (depth > 1 and len(ids) == _HINT_FANOUT):
                continue
            ids = ids[:remaining]
            rows = connection.execute("""SELECT payload FROM records WHERE collection='processes'
                AND id IN (SELECT value FROM json_each(?))""", (_json(ids),))
            for row in rows:
                process = json.loads(row[0])
                if sum(slot['role'] == 'consume' for slot in process['inputs']) <= 2:
                    layer.update(o['resource_id'] for o in process['outputs'])
            remaining -= len(ids)
            if remaining <= 0:
                break
        frontier = layer - visited
        distance.update(dict.fromkeys(frontier, depth))
        if not frontier or remaining <= 0:
            break
        visited.update(frontier)
    return distance


# A step away from a feed costs less than adding another required input.
# Reversing an already selected producer rarely brings the feed closer.
_SLOT_COST = 3
_COPRODUCT, _FEED = 0, 1
_PRODUCED, _UNKNOWN, _TARGET = 9, 10, 20
_Candidate = namedtuple('_Candidate', 'pid best consumed outputs slots worst')


class _ProducerOrder:
    """Rank cheap connections before spending the budget on alternative routes."""

    def __init__(self, target, feeds, preferred, distances, supply):
        self.target, self.feeds, self.preferred = target, feeds, set(preferred)
        self.distances = distances
        self.supply = supply
        self.connections = {}
        self.scanned_at = {}
        self.unaccounted = []
        if supply is not None:
            supply.available.update(feeds)
        self.coproducts = set()
        self.produced = set()

    def record(self, rid, positive_outputs, variant):
        if self.supply is not None:
            self.unaccounted.append(variant)
        self.produced.add(rid)
        self.coproducts.update(output for output in positive_outputs if output != rid)

    def _rank(self, rid):
        if rid == self.target:
            return _TARGET
        if rid in self.coproducts:
            return _COPRODUCT
        if rid in self.feeds:
            return _FEED
        if rid in self.produced:
            return _PRODUCED
        if rid in self.distances:
            return _SLOT_COST + self.distances[rid]
        return _UNKNOWN

    def _candidates(self, connection, rid):
        rows = connection.execute("""
            SELECT id, json_array_length(payload,'$.outputs'), json_array_length(payload,'$.inputs'),
                   (SELECT json_group_array(json_array(slot, resource_id)) FROM inputs
                    WHERE process_id=records.id AND role='consume')
            FROM records WHERE collection='processes'
            AND id IN (SELECT process_id FROM outputs WHERE resource_id=?) ORDER BY id""", (rid,))
        hints = self.connections[rid] = []
        track = self.supply is not None and rid not in self.supply.available
        for pid, outputs, slots, inputs in rows:
            ranks = {}
            inputs = json.loads(inputs)
            for slot, resource in inputs:
                rank = self._rank(resource)
                if slot not in ranks or rank < ranks[slot]:
                    ranks[slot] = rank
            # Reuse the indexed literal inputs. Ambiguous choices still go
            # through the ordinary producer order and concrete matching.
            if track and 0 < len(ranks) == len(inputs) <= 3 and len(hints) < _MAX_CONNECTIONS_PER_RESOURCE:
                # A self-input may regenerate the resource. Check the gain
                # only after resolving the actual quantities and choices.
                needs = [resource for _, resource in inputs]
                if None not in needs:
                    hints.append((pid,) if needs.count(rid) == len(needs) else (pid, *needs))
            yield _Candidate(pid, min(ranks.values(), default=0), len(ranks), outputs, slots,
                             max(ranks.values(), default=0))

    def promotion(self, alternatives, checked):
        if self.supply is None:
            return None
        # Skip accounting entirely when the budget only covers the
        # first producer of each required input.
        for variant in self.unaccounted:
            self.supply.observe(variant)
        self.unaccounted.clear()
        self.supply.advance()
        available = self.supply.available
        if self.target in available:
            self.supply = None
            self.connections.clear()
            return None
        for rid in alternatives:
            # Supply only grows and checked producers never become eligible
            # again. Rescan a missed connection only after a new credit.
            if rid in available or self.scanned_at.get(rid) == len(available):
                continue
            hints = self.connections[rid]
            for i, hint in enumerate(hints):
                pid = hint[0]
                if pid not in checked and all(r in available for r in hint[1:]):
                    hints.pop(i)
                    return rid, pid
            self.scanned_at[rid] = len(available)
        return None

    def producers(self, connection, rid):
        # Keep IDs between turns instead of retaining a sorted cursor of blobs
        def priority(row):
            pid, best, consumed, outputs, slots, worst = row
            if rid == self.target:
                return best, consumed, outputs, slots, pid
            # First connect feeds or recycle a byproduct directly. Then
            # prefer producers whose inputs all have a nearby source.
            if best == _FEED or (best == _COPRODUCT and consumed == 1):
                return 0, consumed, outputs, best, slots, pid
            if worst < _UNKNOWN and best < _PRODUCED:
                return 1, consumed, outputs, best, slots, pid
            return 2, best + _SLOT_COST * consumed, consumed, outputs, slots, pid

        rows = sorted(self._candidates(connection, rid), key=priority)
        leading = [r.pid for r in rows if r.pid in self.preferred]
        if rows and rid != self.target:
            # The first declaration can be a non-executable view. Keep a direct
            # conversion from a known producer or within the feed neighborhood
            # ahead of unrelated disassembly with many outputs.
            leading.append(rows[0].pid)
            if not rows[0].consumed:
                for row in rows:
                    if row.consumed != 1 or row.outputs != 1:
                        continue
                    if row.best == _PRODUCED or (rid in self.distances and row.best < _PRODUCED):
                        leading.append(row.pid)
                        break
            broad = min(rows, key=lambda r: (max(r.consumed, 1), -r.outputs, r.slots, r.pid))
            simple = min(rows, key=lambda r: (r.consumed, r.outputs, r.best, r.slots, r.pid))
            leading.extend((broad.pid, simple.pid))
        return iter(dict.fromkeys(leading + [row.pid for row in rows]))


class _Frontier:
    """Give each new consumable one producer before exploring alternatives.

    Presence-only inputs still need a structural closure for acquisition.
    Promote them immediately if another recipe actually consumes them.
    """

    def __init__(self, order, max_depth):
        self.order = order
        self.max_depth = max_depth
        self.depth = {order.target: 0}
        self.required = deque([order.target])
        self.alternatives = deque()
        self.tools = {}  # Ordered pending presence requirements
        self.producers = {}
        self.children = {}

    def candidates(self, connection, checked):
        while self.required or self.alternatives or self.tools:
            if not self.required:
                if self.alternatives:
                    promotion = self.order.promotion(self.alternatives, checked)
                    if promotion is not None:
                        # Keep the ordinary queue intact until admission.
                        yield promotion
                        continue
                    self.required.append(self.alternatives.popleft())
                else:
                    rid = next(iter(self.tools))
                    del self.tools[rid]
                    if self.depth[rid] >= self.max_depth:
                        continue
                    self.required.append(rid)
            rid = self.required[0]
            if rid in self.order.feeds:
                self.required.popleft()
                continue
            if rid not in self.producers:
                self.producers[rid] = self.order.producers(connection, rid)
            pid = next(self.producers[rid], None)
            if pid is None:
                self.required.popleft()
                del self.producers[rid]
                self.order.connections.pop(rid, None)
                continue
            # Rejected declarations don't spend this resource's turn
            yield rid, pid

    def accept(self, rid, process, selected):
        if not self.required:
            self.alternatives.remove(rid)
            self.alternatives.append(rid)
        elif rid != self.order.target or process['id'] not in self.order.preferred:
            self.alternatives.append(self.required.popleft())
        edges = self.children.setdefault(rid, {})
        for slot, choice in zip(process['inputs'], selected):
            child = choice['resource_id']
            if child in self.order.feeds:
                continue
            if child not in self.depth:
                self.depth[child] = self.depth[rid] + 1
                self.tools[child] = None
            if child in self.tools and consumes(slot, slot['choices'][choice['choice_index']]):
                del self.tools[child]
                if self.depth[child] < self.max_depth:
                    self.required.append(child)
            edges[child] = None
        self._relax_depths(rid)

    def _relax_depths(self, rid):
        # A later alternative may reach an existing chain at a shallower
        # depth. Reopen only the resources previously stopped at the bound.
        parents = [rid]
        while parents:
            parent = parents.pop()
            depth = self.depth[parent] + 1
            for child in self.children.get(parent, ()):
                if depth >= self.depth[child]:
                    continue
                if self.depth[child] == self.max_depth and child not in self.tools:
                    self.required.append(child)
                self.depth[child] = depth
                parents.append(child)


def _input_options(connection, process, selections, choice_cache, excluded_ids, exclude, feeds):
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
        available.sort(key=lambda c: (c['resource_id'] not in feeds,
                                      c['resource_id'] != slot['choices'][c['choice_index']].get('resource_id'),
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
            'selections': {str(si): dict(c) for si, c in enumerate(selected)}}


def discover(dataset, target_id, *, allowed_feed_ids, selections, scope, max_depth, max_processes,
             max_variants, max_resources, min_tier, max_tier, unknown_tier_policy, preferred_process_ids, supply=None):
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
        choice_cache, checked = {}, set()
        included = {target_id} | feeds
        deferred = deque()
        distances = _feed_neighborhood(connection, feeds, excluded_ids) if max_variants > 1 else {}
        order = _ProducerOrder(target_id, feeds, preferred, distances, supply)
        frontier = _Frontier(order, max_depth)
        for rid, pid in frontier.candidates(connection, checked):
            if pid in checked:
                continue
            examined += 1
            work += 1
            if work > work_limit:
                reasons.add('candidate_work_limit')
                break
            p = dataset._record(connection, 'processes', pid)
            positive_outputs = {o['resource_id'] for o in p['outputs'] if dataset._positive_output(o)}
            if rid not in positive_outputs:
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
                                                     excluded_ids, exclude, feeds)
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
            order.record(rid, positive_outputs, variants[-1])
            frontier.accept(rid, p, selected)
        if max_depth in frontier.depth.values():
            reasons.add('candidate_depth')
        # Don't retain producer queues or accounting hints while loading
        # the full resource and ingredient group records.
        depths = frontier.depth
        del frontier, order, supply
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
                if c['resource_id'] not in depths and c['resource_id'] not in feeds:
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
            'scope': {k: list(v) for k, v in (scope or {}).items()}, 'tier_filter': tiers,
            'exclusions': {'counts': counts, 'examples': examples,
                'count_semantics': 'Producer exclusions count records. Resource exclusions count candidate input-reference events'},
            'search': {'examined_processes': examined, 'processes': len(records), 'variants': len(variants),
                'resources': len(resources), 'expansion_work': work, 'work_limit': work_limit,
                'max_depth': max_depth, 'max_processes': max_processes, 'max_variants': max_variants, 'max_resources': max_resources},
            'limit_reasons': sorted(reasons), 'coverage_complete': not reasons and not counts,
            'scope_semantics': 'bounded_required_input_neighborhood_not_global_reachability'}
