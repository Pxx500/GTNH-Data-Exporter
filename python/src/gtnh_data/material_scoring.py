"""Order material candidates without changing ingredient matching or feasibility."""

import json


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

        candidates = []
        pruned = 0
        for pid, _, source, position, distance in self.entries:
            if source in resources or pid in processes:
                continue
            if distance >= remaining:
                pruned += 1
                continue
            candidates.append(scoring.candidate(source, resources[-1], position, pid, distance, reference))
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
        self.source_materials = self.material_for(start_id)
        self.distance_weight = distance_weight

    def material_hint_for(self, rid):
        if rid in self.hints:
            return self.hints[rid]
        self.evidence['prepared_resource_lookups'] += 1
        tokens, basis = self.prepared.execute('SELECT materials,material_basis FROM resources WHERE id=?', (rid,)).fetchone()
        form = None
        if basis == 'opaque':
            kind, _, prefix, _ = self.resource_role(rid)
            form = kind, prefix
        self.hints[rid] = frozenset(json.loads(tokens)), basis, form
        return self.hints[rid]

    def material_for(self, rid):
        return self.material_hint_for(rid)[0]

    def recipe_family(self, pid):
        if pid in self.families:
            self.recovery['recipe_family_cache_hits'] += 1
            return self.families[pid]
        self.recovery['recipe_family_lookups'] += 1
        self.families[pid] = self.prepared.execute('SELECT family FROM processes WHERE id=?', (pid,)).fetchone()[0]
        return self.families[pid]

    def machine_order(self, pid):
        family = self.recipe_family(pid)
        return 0 if family == 'gregtech:gt.recipe.blastfurnace' else 2 if family == 'gregtech:gt.recipe.primitiveblastfurnace' else 1

    def resource_role(self, rid):
        if rid in self.resource_facts:
            self.recovery['resource_fact_cache_hits'] += 1
            return self.resource_facts[rid]
        self.recovery['resource_fact_lookups'] += 1
        self.resource_facts[rid] = tuple(self.canonical.execute('''SELECT json_extract(payload,'$.kind'),
            json_extract(payload,'$.material_facts.association.primary.material.name'),
            json_extract(payload,'$.material_facts.association.prefix'),
            json_extract(payload,'$.material_facts.association.has_explicit_composition')
            FROM records WHERE collection='resources' AND id=?''', (rid,)).fetchone())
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
        left, right = self.material_hint_for(source), self.material_hint_for(dest)
        discontinuity = material_comparison(left, right)
        self.evidence['comparisons'] += 1
        self.evidence['uncertain_disjoint_comparisons'] += int(
            discontinuity == 1 and bool(left[0] and right[0]))
        primitive_blast = self.recipe_family(pid) == 'gregtech:gt.recipe.primitiveblastfurnace'
        self.scores[key] = (discontinuity + (2 if position else 0) + self.recovery_penalty(pid, source, dest)
                + (self.machine_weight if primitive_blast else 0))
        return self.scores[key]
