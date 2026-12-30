"""Concrete ingredient predicates shared by search, planning and acquisition."""

import json
from fractions import Fraction

from .artifacts import DatasetError


_DYNAMIC_INPUT = """(json_type(payload,'$.conditions.dynamic_inputs')='text'
    AND length(trim(json_extract(payload,'$.conditions.dynamic_inputs')))>0)"""
_UNRESOLVED_SLOT = "(mode='native_unknown' OR (mode='unified' AND group_id IS NULL))"
UNRESOLVED_INPUT = f"""({_DYNAMIC_INPUT} OR EXISTS (
    SELECT 1 FROM inputs WHERE inputs.process_id=records.id AND {_UNRESOLVED_SLOT}
))"""
UNRESOLVED_OUTPUT = "json_extract(payload,'$.conditions.dynamic_output')='unresolved'"

# Keep the indexed expressions identical to the aggregate query, including
# missing JSON keys (NULL) which contribute zero to either count.
_INPUT_FLAG = f"CASE WHEN {_DYNAMIC_INPUT} THEN 1 ELSE 0 END"
_OUTPUT_FLAG = f"CASE WHEN {UNRESOLVED_OUTPUT} THEN 1 ELSE 0 END"
_DYNAMIC_PROCESSES = f"collection='processes' AND ({_DYNAMIC_INPUT} OR {UNRESOLVED_OUTPUT})"


def create_ingredient_indexes(connection):
    connection.execute("CREATE INDEX input_wildcard ON inputs(resource_id) WHERE mode='wildcard'")
    connection.execute(f"CREATE INDEX unresolved_slot ON inputs(process_id) WHERE {_UNRESOLVED_SLOT}")
    connection.execute(f"""CREATE INDEX dynamic_process ON records(collection, {_INPUT_FLAG}, {_OUTPUT_FLAG})
        WHERE {_DYNAMIC_PROCESSES}""")


def has_unresolved_input(connection, process_id):
    return connection.execute(
        "SELECT 1 FROM records WHERE collection='processes' AND id=? AND " + UNRESOLVED_INPUT,
        (process_id,)).fetchone() is not None


def unresolved_producers(connection, resource_ids):
    """Probe producers in output-index order and stop on the first unresolved recipe."""
    rows = connection.execute(f"""
        SELECT requested.value FROM json_each(?) AS requested
        WHERE EXISTS (
            SELECT 1 FROM outputs
            CROSS JOIN records ON records.collection='processes' AND records.id=outputs.process_id
            WHERE outputs.resource_id=requested.value AND ({UNRESOLVED_OUTPUT} OR {UNRESOLVED_INPUT})
        )
    """, (json.dumps(sorted(resource_ids)),))
    return {rid for rid, in rows}


def match_key(choice):
    return json.dumps({'resource_id': choice.get('resource_id'), 'match': choice['match']}, sort_keys=True, separators=(',', ':'))


def consumes(slot, choice):
    chance = choice.get('consumption_chance', slot.get('consumption_chance'))
    return (slot['role'] == 'consume' and choice['amount'] > 0
            and (chance is None or chance['numerator'] > 0))


def accounting_key(slot, choice, resource_id):
    """Concrete alternatives are equivalent only when their ledger effects agree."""
    chance = choice.get('consumption_chance', slot.get('consumption_chance', {'numerator': 1, 'denominator': 1}))
    probability = None if chance is None else Fraction(chance['numerator'], chance['denominator'])
    return resource_id, choice['amount'], probability


def _anchor(connection, resource_id):
    return connection.execute("SELECT kind,registry_name,metadata,nbt FROM resources WHERE id=?", (resource_id,)).fetchone()


class IngredientLookup:
    """Snapshot-local reverse matching for catalog queries and graph traversal."""

    def __init__(self):
        self._counts = None
        self._wildcards = None

    def _wildcard_ids(self, connection, kind, registry):
        # Only declared wildcard anchors can match. Enumerating all metadata
        # variants here makes a single lookup proportional to a whole mod's items.
        if self._wildcards is None:
            groups = {}
            rows = connection.execute("""SELECT kind,registry_name,id FROM resources
                WHERE id IN (SELECT resource_id FROM inputs WHERE mode='wildcard')""")
            for resource_kind, name, rid in rows:
                groups.setdefault((resource_kind, name), []).append(rid)
            self._wildcards = {key: json.dumps(ids) for key, ids in groups.items()}
        return self._wildcards.get((kind, registry), '[]')

    @staticmethod
    def _requested(connection, resource_id):
        # Validate the canonical record as well as its lookup projection
        row = connection.execute("""SELECT kind,registry_name FROM resources
            JOIN records ON records.collection='resources' AND records.id=resources.id
            WHERE resources.id=?""", (resource_id,)).fetchone()
        if row is None:
            raise DatasetError(f"Unknown resources ID: {resource_id}")
        return row

    def using_clause(self, connection, resource_id):
        kind, registry = self._requested(connection, resource_id)
        wildcard_ids = self._wildcard_ids(connection, kind, registry)
        return """id IN (
            WITH requested AS (SELECT * FROM resources WHERE id=?)
            SELECT inputs.process_id FROM requested JOIN inputs ON inputs.resource_id=requested.id
                WHERE inputs.mode='exact'
            UNION
            SELECT inputs.process_id FROM requested
                JOIN resources anchor ON anchor.kind=requested.kind AND anchor.registry_name=requested.registry_name
                    AND anchor.metadata IS requested.metadata
                JOIN inputs ON inputs.resource_id=anchor.id
                WHERE inputs.mode='exact' AND inputs.nbt_sensitive=0
            UNION
            SELECT inputs.process_id FROM requested
                JOIN resources member ON member.kind=requested.kind AND member.registry_name=requested.registry_name
                    AND (member.metadata IS requested.metadata OR member.metadata=32767)
                JOIN members ON members.resource_id=member.id
                JOIN inputs ON inputs.group_id=members.group_id
                LEFT JOIN resources anchor ON anchor.id=inputs.resource_id
                WHERE inputs.mode IN ('ore_dict','unified')
                    AND (inputs.nbt_sensitive IS NOT 1 OR requested.nbt=COALESCE(anchor.nbt,member.nbt))
            UNION
            SELECT inputs.process_id FROM requested
                CROSS JOIN json_each(?) AS candidates
                CROSS JOIN resources anchor ON anchor.id=candidates.value
                CROSS JOIN inputs ON inputs.resource_id=anchor.id
                WHERE inputs.mode='wildcard' AND (inputs.nbt_sensitive=0 OR anchor.nbt=requested.nbt)
        )""", (resource_id, wildcard_ids)

    def declared_clause(self, connection, resource_id):
        self._requested(connection, resource_id)
        return """(
            id IN (SELECT process_id FROM inputs WHERE resource_id=?) OR
            EXISTS (
                SELECT 1 FROM json_each(CASE
                    WHEN json_type(records.payload,'$.conditions.native_inputs')='array'
                    THEN json_extract(records.payload,'$.conditions.native_inputs') ELSE '[]' END) native_slot
                JOIN json_each(CASE WHEN native_slot.type='object' THEN CASE
                    WHEN json_type(native_slot.value,'$.choices')='array'
                    THEN json_extract(native_slot.value,'$.choices') ELSE '[]' END ELSE '[]' END) native_choice
                WHERE CASE WHEN native_choice.type='object' THEN CASE
                    WHEN json_type(native_choice.value,'$.resource_id')='text'
                    THEN json_extract(native_choice.value,'$.resource_id') END END = ?
            )
        )""", (resource_id, resource_id)

    def counts(self, connection):
        # The catalog predicate accepts more dynamic input markers than the
        # prepared material index. Keep these totals local to this snapshot.
        if self._counts is None:
            # Count dynamic markers from the sparse index. Add each recipe with
            # unsupported slots once, excluding those already counted as dynamic.
            inputs, outputs = connection.execute(f"""
                SELECT COALESCE(SUM({_INPUT_FLAG}), 0) + (
                    SELECT COUNT(*) FROM records WHERE collection='processes'
                    AND id IN (SELECT process_id FROM inputs WHERE {_UNRESOLVED_SLOT})
                    AND {_INPUT_FLAG}=0
                ), COALESCE(SUM({_OUTPUT_FLAG}), 0)
                FROM records WHERE {_DYNAMIC_PROCESSES}
            """).fetchone()
            self._counts = {'unresolved_inputs': inputs, 'unresolved_outputs': outputs}
        return self._counts

    def unresolved_count(self, connection, output_id, family):
        if output_id is None and family is None:
            return self.counts(connection)['unresolved_inputs']
        extra_clauses = [UNRESOLVED_INPUT]
        extra_values = ()
        if output_id is not None:
            extra_clauses.append("id IN (SELECT process_id FROM outputs WHERE resource_id=?)")
            extra_values += (output_id,)
        if family is not None:
            extra_clauses.append("json_extract(payload,'$.family')=?")
            extra_values += (family,)
        return connection.execute("SELECT COUNT(*) FROM records WHERE collection='processes' AND " + " AND ".join(extra_clauses), extra_values).fetchone()[0]


def choice_resources(connection, choice, *, limit=None, candidate_id=None):
    """Resolve all matches or probe one concrete input without expanding its group."""
    match = choice["match"]
    if match['mode'] == 'native_unknown' or (match['mode'] in ('ore_dict', 'unified') and not match.get('group_id')):
        return []
    limit_clause = '' if limit is None else ' LIMIT ?'
    if match["mode"] in ("ore_dict", "unified") and match.get("group_id"):
        nbt_clause, values = "", (match["group_id"],)
        if match.get("nbt_sensitive") is True:
            if choice.get("resource_id") is not None:
                anchor = _anchor(connection, choice["resource_id"])
                nbt_clause = " AND candidate.nbt=?"
                values += (anchor[3],)
            else:
                nbt_clause = " AND candidate.nbt=member.nbt"
        if candidate_id is not None:
            nbt_clause += " AND candidate.id=?"
            values += (candidate_id,)
        # Separate wildcard members so the exact branch can use the metadata
        # column of resource_identity. UNION deduplicates overlapping members
        # before the global ordering and limit.
        base = """
            SELECT candidate.id FROM members
            CROSS JOIN resources member ON member.id=members.resource_id
            JOIN resources candidate ON candidate.kind=member.kind AND candidate.registry_name=member.registry_name
            WHERE members.group_id=?
        """ + nbt_clause
        exact = base + " AND member.metadata IS NOT 32767 AND candidate.metadata IS member.metadata"
        wildcard = base + " AND member.metadata=32767"
        query = exact + " UNION " + wildcard + " ORDER BY 1" + limit_clause
        parameters = values + values + ((limit,) if limit is not None else ())
        return [row[0] for row in connection.execute(query, parameters)]
    resource_id = choice.get("resource_id")
    if resource_id is None:
        return []
    if match["mode"] == "wildcard" or (match["mode"] == "exact" and match.get("nbt_sensitive") is False):
        anchor = _anchor(connection, resource_id)
        clause = "kind=? AND registry_name=?"
        values = (anchor[0], anchor[1])
        if match["mode"] == "exact":
            clause += " AND metadata IS ?"
            values += (anchor[2],)
        if match.get("nbt_sensitive", True):
            clause += " AND nbt=?"
            values += (anchor[3],)
        if candidate_id is not None:
            clause += " AND id=?"
            values += (candidate_id,)
        if limit is not None:
            values += (limit,)
        return [row[0] for row in connection.execute("SELECT id FROM resources WHERE " + clause + " ORDER BY id" + limit_clause, values)]
    return [resource_id] if candidate_id is None or resource_id == candidate_id else []
