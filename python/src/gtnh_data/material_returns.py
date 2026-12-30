"""Exact, resumable source-return checks for a single material search."""

from .matching import choice_resources, match_key


class ReturnWindows:
    """Keep ledger evidence, window results and splitter lookups local to a search."""

    @staticmethod
    def initialize_metrics(search):
        contribution = {'policy': 'reject_source_return_windows', 'scope': 'selected_spine_windows_ending_in_a_splitter',
            'checked_windows': 0, 'rejected_continuations': 0, 'unknown_windows': 0, 'required_overrides': 0,
            'cache_hits': 0, 'loaded_process_records': 0, 'matching_rows': 0, 'accounting_matching_rows': 0,
            'cases': 0, 'charged_work': 0,
            'non_returning_windows': 0, 'non_rejected_windows': 0,
            'output_lookups': 0, 'output_cache_hits': 0, 'output_rows': 0,
            'limits': {'cases_per_window': 16, 'matching_members_per_choice': 17, 'input_slots_per_window': 64}}
        search['material_contribution'] = contribution

    def __init__(self, dataset, canonical, prepared, required, budget):
        self.dataset = dataset
        self.canonical = canonical
        self.prepared = prepared
        self.required = required
        self.budget = budget
        self.stats = budget.search['material_contribution']
        self.windows = {}
        self.records = {}
        self.matches = {}
        self.outputs = {}
        self.work = {'cases': 0, 'matching_rows': 0}

    def _charge(self, units):
        return self.budget.charge(self.stats, units)

    def rejected_size(self, rr, pp):
        # Earlier splitters are already cached. Only assemble a longer ledger
        # when the closing recipe can return this entry resource.
        for size in range(2, len(pp) + 1):
            if size > 3 and rr[-1] not in self.outputs.get(pp[-size], ()):
                continue
            path = {'resource_ids': list(reversed(rr[-size-1:])), 'process_ids': list(reversed(pp[-size:]))}
            if (yield from self._returns_entry(path)):
                self.stats['rejected_continuations'] += 1
                return size
        return 0

    def dominance_context(self, start_id, rr, pp):
        if pp:
            self._splitter(pp[-1])
            for index, pid in enumerate(pp):
                outputs = self.outputs.get(pid, ())
                if len(outputs) >= 2 and (index >= len(pp) - 2 or start_id in outputs):
                    return pp[index:], rr[index:]
        return ()

    def _splitter(self, pid):
        if pid in self.outputs:
            self.stats['output_cache_hits'] += 1
        else:
            if not self._charge(1):
                return False
            self.stats['output_lookups'] += 1
            ids = set()
            for row in self.prepared.execute('SELECT DISTINCT resource_id FROM outputs WHERE process_id=?', (pid,)):
                if not self._charge(1):
                    return False
                self.stats['output_rows'] += 1
                ids.add(row[0])
            self.outputs[pid] = frozenset(ids)
        return len(self.outputs[pid]) >= 2

    def _returns_entry(self, path):
        """A resumable exact proof that the selected entry is returned rather than consumed."""
        if not self._charge(1):
            return False
        key = tuple(path['process_ids']), tuple(path['resource_ids'])
        if key in self.windows:
            self.stats['cache_hits'] += 1
            return self.windows[key]
        self.stats['checked_windows'] += 1
        pids, rids = path['process_ids'], path['resource_ids']
        if self.required.intersection(rids[1:-1]):
            self.stats['required_overrides'] += 1
            self.windows[key] = False
            return False
        # A missing exact entry-resource return makes the proposed rejection impossible.
        if not self._splitter(pids[-1]) or rids[0] not in self.outputs[pids[-1]]:
            self.stats['non_returning_windows'] += 1
            self.windows[key] = False
            return False
        yield 'material_contribution'
        supported = True
        for pid in pids:
            if pid not in self.records:
                if not self._charge(1):
                    supported = False
                    break
                self.records[pid] = self.dataset._record(self.canonical, 'processes', pid)
                self.stats['loaded_process_records'] += 1
        records = [self.records[pid] for pid in pids] if supported else []
        slots = sum(len(record['inputs']) for record in records)
        if (not supported or slots > self.stats['limits']['input_slots_per_window']
                or any(len(slot['choices']) > 16 for record in records for slot in record['inputs'])
                or not all(self.dataset._fixed_material_effects(record) for record in records)):
            supported = False
        if supported:
            for record in records:
                for slot in record['inputs']:
                    for choice in slot['choices']:
                        mk = match_key(choice)
                        if mk not in self.matches:
                            if not self._charge(1):
                                supported = False
                                break
                            ids = choice_resources(self.canonical, choice, limit=17)
                            if not self._charge(len(ids)):
                                supported = False
                                break
                            self.stats['matching_rows'] += len(ids)
                            self.matches[mk] = tuple(ids)
                        if len(self.matches[mk]) > 16:
                            supported = False
                            break
                    if not supported:
                        break
                yield 'material_contribution'
                if not supported:
                    break
        rejected, checked = supported, 0
        if rejected:
            ids = set(rids)
            for record in records:
                for slot in record['inputs']:
                    for choice in slot['choices']:
                        ids.update(self.matches[match_key(choice)])
            captured = {'processes': self.records, 'resources': dict.fromkeys(ids), 'matching_candidates': self.matches}
            bounds = {'cases_per_window': 16, 'cases': self.budget.search['work_limit'], 'matching_rows': self.budget.search['work_limit']}
            for kind, value in self.dataset._material_window_cases(path, captured, self.work, bounds):
                if kind == 'work':
                    if not self._charge(value):
                        supported = rejected = False
                        break
                    yield 'material_contribution'
                    continue
                if value is None:
                    supported = rejected = False
                    break
                checked += 1
                ledger = value['ledger']
                if ledger['net'].get(rids[0], 0) < 0:
                    rejected = False
                    break
            rejected = rejected and checked > 0
        self.stats['cases'] = self.work['cases']
        self.stats['accounting_matching_rows'] = self.work['matching_rows']
        if not supported or not checked:
            self.stats['unknown_windows'] += 1
        elif not rejected:
            self.stats['non_rejected_windows'] += 1
        self.windows[key] = rejected
        return rejected
