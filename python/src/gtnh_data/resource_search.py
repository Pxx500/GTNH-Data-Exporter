"""Rank full-text resource hits and keep only snapshot-local search indexes."""

import re
import threading
import unicodedata
from functools import lru_cache

from .acquisition import acquisition_rank, unification_ranks


_UNASSOCIATED = acquisition_rank({})


@lru_cache(maxsize=16384)
def _search_text(value):
    return "".join(char for char in unicodedata.normalize("NFD", value.lower()) if not unicodedata.combining(char))


@lru_cache(maxsize=16384)
def _search_words(value):
    return tuple(re.findall(r"[^\W_]+", _search_text(value)))


def _anchors(word, length):
    # With one insertion, deletion, substitution or adjacent swap, at least
    # one end survives. Leave a middle character between the two anchors.
    width = (length - 1) // 2
    return (length, word[:width]), (length, word[-width:])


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
    vocabulary = {}
    for word, in connection.execute("SELECT term FROM temp.resource_terms"):
        if 3 <= len(word) <= 64 and word.isalpha():
            for key in set(_anchors(word, len(word))):
                vocabulary.setdefault(key, []).append(word)
    return vocabulary


class ResourceSearch:
    """One lazy vocabulary and secondary rank index per immutable snapshot."""

    def __init__(self):
        self._lock = threading.Lock()
        self._vocabulary = None
        self._unification_ranks = None

    def _ranks(self, connection):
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
            for key in _anchors(token, length):
                matches.update(word for word in self._vocabulary.get(key, ()) if _one_edit(token, word))
        return matches

    def page_ids(self, connection, q, kind, clause, parameters, limit, offset):
        """Count and paginate on resource keys. Only text ranking needs display names from payloads."""
        if kind:
            clause += " AND resources.kind=?"
            parameters += (kind,)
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
        tables += " JOIN records ON records.collection='resources' AND records.id=search.id"
        connection.create_function("resource_search_rank", 4, self._resource_search_rank(q, tokens, alternatives), deterministic=True)
        ranks = self._ranks(connection)
        connection.create_function('resource_acquisition_rank', 1,
            lambda rid: ranks.get(rid, _UNASSOCIATED), deterministic=True)
        rows = connection.execute(f"""SELECT resources.id FROM {tables} WHERE {clause}
            ORDER BY resource_search_rank(resources.id,resources.registry_name,json_extract(records.payload,'$.display_name'),search.text),resource_acquisition_rank(resources.id),resources.id
            LIMIT ? OFFSET ?""", (*parameters, limit, offset))
        return [row[0] for row in rows], total

    @staticmethod
    def _resource_search_rank(q, tokens, alternatives):
        literal = _search_text(q.strip())

        def rank(id, registry, display, text):
            display = display or ""
            display_words = _search_words(display)
            if literal == _search_text(id):
                return 0
            if literal == _search_text(registry):
                return 1
            if tokens == display_words:
                return 2
            if sorted(tokens) == sorted(display_words):
                return 3
            words = _search_words(text)
            costs = [min((0 if word == token else 1 if word.startswith(token) else 2
                for word in words if any(word.startswith(alternative) for alternative in choices)), default=3)
                for token, choices in zip(tokens, alternatives)]
            tier = 4 if max(costs) == 0 else 5 if max(costs) == 1 else 6
            in_display = all(any(word.startswith(alternative) for word in display_words for alternative in choices) for choices in alternatives)
            return tier * 1000000 + costs.count(2) * 10000 + (0 if in_display else 1000) + costs.count(1) * 100 + min(len(display_words), 99)

        return rank
