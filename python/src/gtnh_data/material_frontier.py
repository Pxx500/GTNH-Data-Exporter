"""Material-search dominance and deferred expansion of a single concrete child at a time."""

from heapq import heappop, heappush


class Frontier:
    """Defer dominated continuations until their representative fails a return proof."""

    def __init__(self):
        self.best = {}
        self.deferred = {}
        self.rejected = set()
        self.distinct_histories = False

    def admit(self, key, entry):
        if self.distinct_histories:
            return True
        score, _, resources, processes = entry
        depth = len(processes)
        frontier = self.best.setdefault(key, [])
        for previous, length, history in frontier:
            if previous <= score and length <= depth and history not in self.rejected:
                self.deferred.setdefault(history, []).append(entry)
                return False
        frontier[:] = [(s, d, h) for s, d, h in frontier if not (score <= s and depth <= d)]
        frontier.append((score, depth, (resources, processes)))
        return True

    def reopen(self, resources, processes, size):
        # Only prefixes containing the closing recipe could have suppressed
        # an alternative that avoids this return. The first two steps already
        # distinguish that recipe in the state key.
        for depth in range(len(processes) - size + 3, len(processes)):
            history = resources[:depth + 1], processes[:depth]
            self.rejected.add(history)
            yield from self.deferred.pop(history, ())

    def remaining_histories(self):
        # A representative can also dead-end at a repeated item or recipe.
        # Before proving absence, exhaust the suppressed histories without
        # merging them again. The same work and state limits still apply.
        self.distinct_histories = True
        self.best.clear()
        self.rejected.clear()
        while self.deferred:
            yield from self.deferred.popitem()[1]


class ExpansionQueue:
    """Share admission limits across endpoint heaps while keeping each cursor on its own job."""

    def __init__(self, search, reasons):
        self.search = search
        self.reasons = reasons
        partial = {'created_cursors': 0, 'cursor_admissions': 0, 'cursor_resumes': 0, 'cursor_pops': 0,
                   'released_cursors': 0, 'candidate_validations': 0, 'sorted_candidates': 0,
                   'deferred_candidates': 0, 'peak_deferred_candidates': 0,
                   'retained_candidates': 0, 'peak_retained_candidates': 0}
        search['partial_expansion'] = partial
        self.partial = partial

    def _release(self, job, cursor_id):
        cursor = job['cursors'].pop(cursor_id)
        self.partial['retained_candidates'] -= len(cursor['choices'])
        self.partial['deferred_candidates'] -= len(cursor['choices']) - cursor['next']
        self.partial['released_cursors'] += 1

    def clear(self, job):
        job['heap'].clear()
        job.pop('seen', None)
        for cursor_id in list(job['cursors']):
            self._release(job, cursor_id)

    def _push(self, job, entry):
        if self.search['queued_states'] >= self.search['state_limit']:
            self.reasons.add('search_state_limit')
            return False
        heappush(job['heap'], entry)
        self.search['queued_states'] += 1
        self.search['peak_queue'] = max(self.search['peak_queue'], len(job['heap']))
        return True

    def _enqueue(self, job, cursor_id):
        cursor = job['cursors'][cursor_id]
        delta, distance, pid, input_id = cursor['choices'][cursor['next']]
        bound = len(cursor['processes']) + 1 + distance
        score = cursor['base'] + delta
        if job.get('objective') == 'hops':
            score = bound, score
        # One heap entry is one concrete child. Deferred choices share the parent history.
        entry = score, bound, cursor['resources'] + (input_id,), cursor['processes'] + (pid,), cursor_id
        if not self._push(job, entry):
            return
        if cursor['next']:
            self.partial['cursor_resumes'] += 1
        cursor['next'] += 1
        self.partial['cursor_admissions'] += 1
        self.partial['deferred_candidates'] -= 1

    def requeue(self, job, alternatives):
        for entry in alternatives:
            if not self._push(job, entry):
                return

    def pop(self, job):
        entry = heappop(job['heap'])
        if len(entry) == 5:
            cursor_id = entry[4]
            cursor = job['cursors'][cursor_id]
            self.partial['cursor_pops'] += 1
            if cursor['next'] < len(cursor['choices']):
                self._enqueue(job, cursor_id)
            else:
                self._release(job, cursor_id)
        return entry[:4]

    def defer(self, job, rr, pp, choices, base):
        cursor_id = self.partial['created_cursors']
        self.partial['created_cursors'] += 1
        self.partial['sorted_candidates'] += len(choices)
        self.partial['retained_candidates'] += len(choices)
        self.partial['deferred_candidates'] += len(choices)
        for counter in ('retained_candidates', 'deferred_candidates'):
            peak = 'peak_' + counter
            self.partial[peak] = max(self.partial[peak], self.partial[counter])
        job['cursors'][cursor_id] = {'resources': rr, 'processes': pp, 'choices': choices, 'base': base, 'next': 0}
        self._enqueue(job, cursor_id)
