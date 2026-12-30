"""Rank full-text resource hits and keep only snapshot-local search indexes."""

import re
import threading
import unicodedata
from bisect import bisect_left, bisect_right
from collections import OrderedDict, defaultdict
from functools import lru_cache
from operator import itemgetter

from .acquisition import acquisition_rank, unification_ranks


_UNASSOCIATED = acquisition_rank({})


def _search_text(value):
    if value.isascii():
        return value.lower()
    return "".join(char for char in unicodedata.normalize("NFD", value.lower()) if not unicodedata.combining(char))


@lru_cache(maxsize=1024)
def _search_words(value):
    return tuple(re.findall(r"[^\W_]+", _search_text(value)))


def _one_edit(left, right):
    if abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        mismatches = [index for index, pair in enumerate(zip(left, right)) if pair[0] != pair[1]]
        return len(mismatches) <= 1 or (len(mismatches) == 2 and mismatches[1] == mismatches[0] + 1
            and left[mismatches[0]] == right[mismatches[1]] and left[mismatches[1]] == right[mismatches[0]])
    shorter, longer = sorted((left, right), key=len)
    index = next((index for index, pair in enumerate(zip(shorter, longer)) if pair[0] != pair[1]), len(shorter))
    return shorter[index:] == longer[index + 1:]


def _vocabulary(connection):
    connection.execute("CREATE VIRTUAL TABLE temp.resource_terms USING fts5vocab(main,search,row)")
    by_length = defaultdict(list)
    # Most terms are numeric snapshot IDs. Keep them out of Python while
    # retaining the Unicode isalpha check for the actual typo vocabulary.
    for word, in connection.execute("SELECT term FROM temp.resource_terms WHERE term NOT GLOB '*[0-9]*'"):
        if 3 <= len(word) <= 64 and word.isalpha():
            by_length[len(word)].append(word)

    # A single edit (including a transposition) leaves at least one end
    # intact. Keep two sorted references per word instead of a list and a
    # dictionary key for every distinct prefix and suffix.
    vocabulary = {}
    for length, words in by_length.items():
        width = (length - 1) // 2
        ends = itemgetter(slice(width)), itemgetter(slice(-width, None))
        vocabulary[length] = [(key, sorted(words, key=key)) for key in ends]
    return vocabulary


# Retain a single window per search, never process or resource payloads
_WINDOW_SIZE = 500
_MAX_WINDOWS = 32
_MAX_SELECTIVE_RANKS = 4096


class ResourceSearch:
    """Snapshot-local text matching, ordering and bounded page reuse."""

    def __init__(self):
        self._lock = threading.Lock()
        self._vocabulary = None
        self._unification_ranks = None
        self._windows = OrderedDict()

    def _ranks(self, connection, matches, parameters, total):
        # A narrow lookup can resolve all ties by indexed membership probes
        # without building the secondary rank map of the entire snapshot.
        if total <= _MAX_SELECTIVE_RANKS and self._unification_ranks is None:
            ids = (row[0] for row in connection.execute(f"SELECT resources.id FROM {matches}", parameters))
            return unification_ranks(connection, ids)
        with self._lock:
            if self._unification_ranks is None:
                self._unification_ranks = unification_ranks(connection)
            return self._unification_ranks

    def _alternatives(self, connection, token):
        if not 3 <= len(token) <= 64 or not token.isalpha():
            return {token}
        with self._lock:
            if self._vocabulary is None:
                self._vocabulary = _vocabulary(connection)
        matches = {token}
        for length in range(max(3, len(token) - 1), min(64, len(token) + 1) + 1):
            for key, words in self._vocabulary.get(length, ()):
                anchor = key(token)
                first = bisect_left(words, anchor, key=key)
                last = bisect_right(words, anchor, lo=first, key=key)
                matches.update(word for word in words[first:last] if _one_edit(token, word))
        return matches

    def page_ids(self, connection, q, kind, clause, parameters, limit, offset):
        """Count and paginate on resource keys. Only text ranking needs display names from payloads."""
        if kind:
            clause += " AND resources.kind=?"
            parameters += (kind,)
        # Key on resolved resource restrictions, not a mutable profile name.
        # Family exclusions affect acquisition, not resource membership.
        key = (_search_text(q.strip()), clause, parameters)
        cacheable = limit <= _WINDOW_SIZE and len(key[0]) + sum(map(len, parameters)) <= 4096
        if not cacheable:
            return self._select(connection, q, clause, parameters, limit, offset)
        with self._lock:
            window = self._windows.get(key)
            if window is not None:
                start, ids, total = window
                if offset >= total:
                    return [], total
                if start <= offset and min(offset + limit, total) <= start + len(ids):
                    self._windows.move_to_end(key)
                    return ids[offset - start:offset - start + limit], total

        # Concurrent misses can compute the same window without holding the cache lock
        ids, total = self._select(connection, q, clause, parameters, _WINDOW_SIZE, offset)
        if ids or not total:
            with self._lock:
                self._windows[key] = (offset, ids, total)
                self._windows.move_to_end(key)
                if len(self._windows) > _MAX_WINDOWS:
                    self._windows.popitem(last=False)
        return ids[:limit], total

    def _select(self, connection, q, clause, parameters, limit, offset):
        tokens = _search_words(q)
        if not tokens:
            total = connection.execute("SELECT COUNT(*) FROM resources WHERE " + clause, parameters).fetchone()[0]
            rows = connection.execute("SELECT id FROM resources WHERE " + clause + " ORDER BY id LIMIT ? OFFSET ?",
                                      (*parameters, limit, offset))
            return [row[0] for row in rows], total

        alternatives = [self._alternatives(connection, token) for token in tokens]
        expression = " AND ".join("(" + " OR ".join(f'"{word}"*' for word in sorted(words)) + ")" for words in alternatives)
        clause += " AND search MATCH ? AND search.collection='resources'"
        parameters += (expression,)
        tables = "search JOIN resources ON resources.id=search.id"
        total = connection.execute(f"SELECT COUNT(*) FROM {tables} WHERE {clause}", parameters).fetchone()[0]
        if offset >= total:
            return [], total
        ranks = self._ranks(connection, f"{tables} WHERE {clause}", parameters, total)
        tables += " JOIN records ON records.collection='resources' AND records.id=search.id"
        connection.create_function("resource_search_rank", 4, self._resource_search_rank(q, tokens, alternatives), deterministic=True)
        connection.create_function('resource_acquisition_rank', 1,
            lambda rid: ranks.get(rid, _UNASSOCIATED), deterministic=True)
        rows = connection.execute(f"""SELECT resources.id FROM {tables} WHERE {clause}
            ORDER BY resource_search_rank(resources.id,resources.registry_name,json_extract(records.payload,'$.display_name'),search.text),resource_acquisition_rank(resources.id),resources.id
            LIMIT ? OFFSET ?""", (*parameters, limit, offset))
        return [row[0] for row in rows], total

    @staticmethod
    def _resource_search_rank(q, tokens, alternatives):
        literal = _search_text(q.strip())
        sorted_tokens = sorted(tokens)
        prefixes = [tuple(choices) for choices in alternatives]

        def rank(id, registry, display, text):
            display = display or ""
            display_words = _search_words(display)
            if literal == _search_text(id):
                return 0
            if literal == _search_text(registry):
                return 1
            if tokens == display_words:
                return 2
            if sorted_tokens == sorted(display_words):
                return 3
            words = _search_words(text)
            costs = []
            for token, choices in zip(tokens, prefixes):
                if token in words:
                    costs.append(0)
                elif any(word.startswith(token) for word in words):
                    costs.append(1)
                elif any(word.startswith(choices) for word in words):
                    costs.append(2)
                else:
                    costs.append(3)
            tier = 4 if max(costs) == 0 else 5 if max(costs) == 1 else 6
            in_display = all(any(word.startswith(choices) for word in display_words) for choices in prefixes)
            return tier * 1000000 + costs.count(2) * 10000 + (0 if in_display else 1000) + costs.count(1) * 100 + min(len(display_words), 99)

        return rank
