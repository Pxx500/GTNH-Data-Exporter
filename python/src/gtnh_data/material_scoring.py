"""Order material candidates without changing ingredient matching or feasibility."""

import json

from .artifacts import DatasetError


_RECOVERY_FAMILIES = frozenset(('gregtech:gt.recipe.macerator', 'gregtech:gt.recipe.arcfurnace',
                                'gregtech:gt.recipe.alloysmelter'))
_DUST_FORMS = frozenset(('dust', 'dustSmall', 'dustTiny'))
_SIMPLE_FORMS = frozenset(('dust', 'dustSmall', 'dustTiny', 'ingot', 'ingotHot', 'nugget',
                         'plate', 'plateDouble', 'plateDense', 'foil', 'stick', 'stickLong',
                         'gearGt', 'gearGtSmall', 'ring', 'bolt', 'screw', 'rotor', 'wireFine', 'frameGt', 'block'))
_CRAFTED_FORMS = _SIMPLE_FORMS - _DUST_FORMS - {'ingot', 'ingotHot', 'nugget'}
_RECOVERY_WEIGHT = 2


def material_comparison(left, right):
    left_tokens, left_basis, left_form = left
    right_tokens, right_basis, right_form = right
    if left_tokens & right_tokens:
        return 0
    if not left_tokens or not right_tokens:
        return 1
    # Declaration completeness is evidence scope, not purity or atom provenance.
    # Missing component trees do not establish disjoint composition for two
    # intermediates of the same form (for example, two different dusts).
    if ((left_basis == 'structured_complete' and right_basis in ('opaque', 'partial'))
            or (right_basis == 'structured_complete' and left_basis in ('opaque', 'partial'))
            or (left_basis == right_basis == 'opaque' and left_form == right_form)):
        return 1
    return 4


class Predecessors:
    """One validated reverse lookup, shared by histories reaching the same resource."""

    _MIN_INDEXED_ROWS = 32
    _MAX_ORDERS = 8

    def __init__(self, remaining, entries):
        self.remaining = remaining
        self.entries = entries
        self._orders = None
        # Small lists cost less to scan than to index and retain per history
        if len(entries) >= self._MIN_INDEXED_ROWS:
            self._orders = {}
            self._inputs = frozenset(row[2] for row in entries)
            self._processes = frozenset(row[0] for row in entries)

    def choices(self, scoring, resources, processes, remaining, reference, search):
        # Only history members present in this lookup can close a cycle.
        # Depth and objective still affect eligibility and sibling order.
        key = None
        if self._orders is not None:
            key = (remaining, reference, self._inputs.intersection(resources),
                   self._processes.intersection(processes))
            cached = self._orders.get(key)
            if cached is not None:
                ordered, pruned = cached
                search['distance_pruned_states'] += pruned
                return ordered

        eligible = []
        pruned = 0
        for row in self.entries:
            pid, _, source, position, distance = row
            if source in resources or pid in processes:
                continue
            if distance >= remaining:
                pruned += 1
                continue
            eligible.append(row)
        if eligible:
            scoring.prepare(eligible, resources[-1])
        candidates = [scoring.candidate(source, resources[-1], position, pid, distance, reference)
                      for pid, _, source, position, distance in eligible]
        ordered = tuple(scoring.ordered_candidates(candidates, reference)) if candidates else ()
        search['distance_pruned_states'] += pruned
        partial = search['partial_expansion']
        partial['candidate_validations'] += len(self.entries)
        partial['sorted_candidates'] += len(ordered)
        if key is not None:
            # Bound retained orderings even when each path excludes a different edge
            if len(self._orders) == self._MAX_ORDERS:
                self._orders.pop(next(iter(self._orders)))
            self._orders[key] = ordered, pruned
        return ordered


class MaterialScoring:
    """Evidence and memoized scores belong to one resumable search."""

    @staticmethod
    def initialize_metrics(search):
        recovery = {'policy': 'native_recycling_association_hint', 'weight': _RECOVERY_WEIGHT,
                    'recipe_family_source': 'prepared_process_metadata',
                    'recipe_family_lookups': 0, 'recipe_family_cache_hits': 0,
                    'resource_fact_lookups': 0, 'resource_fact_cache_hits': 0,
                    'penalty_evaluations': 0, 'penalized_evaluations': 0}
        search['recovery_preference'] = recovery
        material_evidence = {'policy': 'native_declaration_basis', 'prepared_resource_lookups': 0,
                             'comparisons': 0, 'uncertain_disjoint_comparisons': 0}
        search['material_evidence'] = material_evidence
        machine_preference = {'policy': 'deprioritize_primitive_blast_furnace', 'weight': 1,
                              'scope': 'material_search_order_only'}
        search['machine_preference'] = machine_preference

    def __init__(self, canonical, prepared, search, start_id, distance_weight):
        self.canonical = canonical
        self.prepared = prepared
        self.recovery = search['recovery_preference']
        self.evidence = search['material_evidence']
        self.machine_weight = search['machine_preference']['weight']
        self.families = {}
        self.resource_facts = {}
        self.hints = {}
        self.scores = {}
        self.candidates = {}
        self.distance_weight = distance_weight
        self.prepare([], start_id)
        self.source_materials = self.material_for(start_id)

    def prepare(self, entries, dest):
        """Read only evidence needed by this batch of eligible edges."""
        processes = {row[0] for row in entries if row[0] not in self.families}
        if processes:
            self.families.update(self.prepared.execute("""
                SELECT id,family FROM processes WHERE id IN (SELECT value FROM json_each(?))
            """, (json.dumps(list(processes)),)))
            if any(pid not in self.families for pid in processes):
                raise DatasetError('Missing prepared process family')

        resources = {row[2] for row in entries if row[2] not in self.hints}
        if dest not in self.hints:
            resources.add(dest)
        roles = set()
        for pid, _, source, _, _ in entries:
            if self.families[pid] in _RECOVERY_FAMILIES:
                roles.add(source)
                roles.add(dest)
        pending = []
        if resources:
            pending = self.prepared.execute("""
                SELECT id,materials,material_basis FROM resources WHERE id IN (SELECT value FROM json_each(?))
            """, (json.dumps(list(resources)),)).fetchall()
            if len(pending) != len(resources):
                raise DatasetError('Missing prepared material evidence')
            roles.update(rid for rid, _, basis in pending if basis == 'opaque')

        roles.difference_update(self.resource_facts)
        if roles:
            rows = self.canonical.execute("""
                SELECT id,json_extract(payload,'$.kind'),
                    json_extract(payload,'$.material_facts.association.primary.material.name'),
                    json_extract(payload,'$.material_facts.association.prefix'),
                    json_extract(payload,'$.material_facts.association.has_explicit_composition')
                FROM records WHERE collection='resources' AND id IN (SELECT value FROM json_each(?))
            """, (json.dumps(list(roles)),))
            self.resource_facts.update((row[0], row[1:]) for row in rows)
            if any(rid not in self.resource_facts for rid in roles):
                raise DatasetError('Missing canonical resource evidence')

        # Keep lookup counters in units of distinct facts, independent of SQL batching.
        self.recovery['recipe_family_lookups'] += len(processes)
        self.recovery['resource_fact_lookups'] += len(roles)
        self.evidence['prepared_resource_lookups'] += len(pending)
        self._new_families = processes
        self._new_roles = roles
        for rid, tokens, basis in pending:
            form = None
            if basis == 'opaque':
                kind, _, prefix, _ = self.resource_role(rid)
                form = kind, prefix
            self.hints[rid] = frozenset(json.loads(tokens)), basis, form

    def material_for(self, rid):
        return self.hints[rid][0]

    def recipe_family(self, pid):
        if pid in self._new_families:
            self._new_families.remove(pid)
        else:
            self.recovery['recipe_family_cache_hits'] += 1
        return self.families[pid]

    def machine_order(self, pid):
        family = self.recipe_family(pid)
        return 0 if family == 'gregtech:gt.recipe.blastfurnace' else 2 if family == 'gregtech:gt.recipe.primitiveblastfurnace' else 1

    def resource_role(self, rid):
        if rid in self._new_roles:
            self._new_roles.remove(rid)
        else:
            self.recovery['resource_fact_cache_hits'] += 1
        return self.resource_facts[rid]

    def recovery_penalty(self, pid, source, dest):
        self.recovery['penalty_evaluations'] += 1
        if self.recipe_family(pid) not in _RECOVERY_FAMILIES:
            return 0
        left_kind, left_material, left_form, explicit = self.resource_role(source)
        right_kind, right_material, right_form, _ = self.resource_role(dest)
        if left_kind != 'item' or right_kind != 'item' or right_material is None:
            return 0
        # Recycling composition describes the item, not the selected input's atom provenance.
        composite = explicit == 1 and left_form is None and right_form in _SIMPLE_FORMS
        crafted = (left_material is not None and left_material == right_material
                   and left_form in _CRAFTED_FORMS and right_form in _DUST_FORMS)
        if composite or crafted:
            self.recovery['penalized_evaluations'] += 1
            return _RECOVERY_WEIGHT
        return 0

    def candidate(self, source, dest, position, pid, distance, reference):
        # The parent score and depth are constant across siblings. Store only
        # edge-local terms so every cursor reaching this output can share them.
        key = source, dest, position, pid, reference
        if key not in self.candidates:
            delta = self.penalty(source, dest, position, pid)
            if not reference:
                overlap = self.material_for(source) & self.source_materials
                delta += self.distance_weight * distance + int(not overlap)
            self.candidates[key] = delta, distance, pid, source
        return self.candidates[key]

    def ordered_candidates(self, choices, reference):
        # Repeated AND slots retain one recipe witness and the same spine continuation.
        # The reference minimizes hops and breaks ties by continuity.
        def order(choice):
            delta, distance, pid, source = choice
            rank = (distance, delta) if reference else (delta, distance)
            return rank, source, self.machine_order(pid), pid

        return sorted(set(choices), key=order)

    def penalty(self, source, dest, position, pid):
        key = source, dest, position, pid
        if key in self.scores:
            return self.scores[key]
        left, right = self.hints[source], self.hints[dest]
        discontinuity = material_comparison(left, right)
        self.evidence['comparisons'] += 1
        self.evidence['uncertain_disjoint_comparisons'] += int(
            discontinuity == 1 and bool(left[0] and right[0]))
        primitive_blast = self.recipe_family(pid) == 'gregtech:gt.recipe.primitiveblastfurnace'
        self.scores[key] = (discontinuity + (2 if position else 0) + self.recovery_penalty(pid, source, dest)
                + (self.machine_weight if primitive_blast else 0))
        return self.scores[key]
