"""Concrete ingredient predicates shared by search, planning and acquisition."""

import json
from fractions import Fraction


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
