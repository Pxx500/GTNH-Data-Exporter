"""Build a staged canonical database and verify the same invariants on registry copies."""

import json
import sqlite3

from .artifacts import COLLECTIONS, DatasetError, _json, verified_lines
from .matching import create_ingredient_indexes
from .snapshot_validation import invalid_constant, validate_manifest, validate_record


def build_database(source, manifest, temporary):
    connection = sqlite3.connect(temporary)
    try:
        # Pack more of the multi-kilobyte recipe and resource payloads into
        # each leaf page without increasing SQLite's byte-based cache budget
        connection.execute("PRAGMA page_size=16384")
        _create_schema(connection)
        connection.execute("INSERT INTO metadata VALUES('manifest',?)", (_json(manifest),))
        decode = json.JSONDecoder(parse_constant=invalid_constant).decode
        for collection in COLLECTIONS:
            filename = f"{collection}.jsonl.gz"
            expected = manifest["files"][filename]
            for count, line in verified_lines(source / filename, expected):
                try:
                    record = decode(line)
                    validate_record(collection, record)
                    _insert_record(connection, collection, record)
                except (ValueError, TypeError, KeyError, sqlite3.Error) as exc:
                    raise DatasetError(f"{filename}:{count}: {exc}") from exc
        _create_lookup_indexes(connection)
        _validate_references(connection)
        connection.commit()
    finally:
        connection.close()


def verify_copy(connection, manifest, counts):
    validate_manifest(manifest)
    for collection, count in counts.items():
        if count != manifest['files'][collection + '.jsonl.gz']['records']:
            raise DatasetError(f'{collection}: record count mismatch in copied database')
    _validate_references(connection)
    _validate_lookup_counts(connection, counts)


def _validate_references(connection):
    checks = (
        ("members", "resource_id", "resources"), ("inputs", "resource_id", "resources"),
        ("inputs", "group_id", "groups"), ("outputs", "resource_id", "resources"),
        ("source_outputs", "resource_id", "resources"), ("source_environments", "environment_id", "environments"),
    )
    for table, column, collection in checks:
        row = connection.execute(f"SELECT {column} FROM {table} WHERE {column} IS NOT NULL AND NOT EXISTS (SELECT 1 FROM records WHERE collection=? AND id={table}.{column}) LIMIT 1", (collection,)).fetchone()
        if row is not None:
            raise DatasetError(f"Unresolved {collection} reference: {row[0]}")
    for row in connection.execute("SELECT payload FROM records WHERE collection='sources' AND json_extract(payload,'$.parameters.output_rule.kind')='gt_small_ore_fortune0'"):
        source = json.loads(row[0])
        for field, collection in (('generated_source_id', 'sources'), ('generated_resource_id', 'resources')):
            id = source['parameters'][field]
            if connection.execute('SELECT 1 FROM records WHERE collection=? AND id=?', (collection, id)).fetchone() is None:
                raise DatasetError(f'Unresolved {collection} reference: {id}')
        for output in source['outputs']:
            if connection.execute('SELECT kind FROM resources WHERE id=?', (output['resource_id'],)).fetchone()[0] != 'item':
                raise DatasetError('Small ore rule candidates must reference item resources')


def _validate_lookup_counts(connection, counts):
    """A missing lookup row leaves no dangling reference to detect."""
    expected = {'resources': counts['resources'],
                'search': sum(counts[c] for c in ('resources', 'processes', 'environments'))}
    for table, collection, field in (
            ('members', 'groups', 'members'), ('outputs', 'processes', 'outputs'),
            ('source_outputs', 'sources', 'outputs'), ('source_environments', 'sources', 'environment_ids')):
        expected[table] = connection.execute(
            'SELECT COALESCE(SUM(json_array_length(payload, ?)), 0) FROM records WHERE collection=?',
            ('$.' + field, collection)).fetchone()[0]
    expected['inputs'] = connection.execute("""
        SELECT COALESCE(SUM(json_array_length(slot.value, '$.choices')), 0)
        FROM records, json_each(records.payload, '$.inputs') AS slot WHERE collection='processes'
    """).fetchone()[0]
    for table, count in expected.items():
        if connection.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] != count:
            raise DatasetError(f'{table}: lookup row count mismatch in copied database')


def _create_schema(connection):
    connection.executescript("""
        CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE records(collection TEXT NOT NULL, id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(collection,id));
        CREATE TABLE resources(id TEXT PRIMARY KEY, kind TEXT, registry_name TEXT, metadata INTEGER, nbt TEXT);
        CREATE TABLE members(group_id TEXT, resource_id TEXT, PRIMARY KEY(group_id,resource_id));
        CREATE TABLE inputs(process_id TEXT, slot INTEGER, choice INTEGER, resource_id TEXT, mode TEXT, group_id TEXT, role TEXT, nbt_sensitive INTEGER);
        CREATE TABLE outputs(process_id TEXT, resource_id TEXT);
        CREATE TABLE source_outputs(source_id TEXT, resource_id TEXT);
        CREATE TABLE source_environments(source_id TEXT, environment_id TEXT);
        CREATE VIRTUAL TABLE search USING fts5(collection UNINDEXED, id UNINDEXED, text);
    """)


def _create_lookup_indexes(connection):
    # Build secondary indexes once after the bulk load, within the staging transaction
    for statement in (
        "CREATE INDEX resource_kind_id ON resources(kind,id)",
        "CREATE INDEX resource_identity ON resources(kind,registry_name,metadata,nbt)",
        "CREATE INDEX member_resource ON members(resource_id,group_id)",
        "CREATE INDEX input_resource ON inputs(resource_id,process_id)",
        "CREATE INDEX input_group ON inputs(group_id,process_id) WHERE group_id IS NOT NULL",
        "CREATE INDEX input_process ON inputs(process_id)",
        "CREATE INDEX output_resource ON outputs(resource_id,process_id)",
        "CREATE INDEX source_resource ON source_outputs(resource_id,source_id)",
        "CREATE INDEX source_environment ON source_environments(environment_id,source_id)",
    ):
        connection.execute(statement)
    create_ingredient_indexes(connection)
    # Without selectivity statistics SQLite can prefer scanning every item
    # in catalog order over looking up a single ingredient by registry name
    connection.execute("ANALYZE resources")


def _insert_record(connection, collection, record):
    id = record["id"]
    connection.execute("INSERT INTO records VALUES(?,?,?)", (collection, id, _json(record)))
    if collection == "resources":
        connection.execute("INSERT INTO resources VALUES(?,?,?,?,?)", (id, record["kind"], record["registry_name"], record.get("metadata"), _json(record.get("nbt"))))
    elif collection == "groups":
        connection.executemany("INSERT INTO members VALUES(?,?)", ((id, member) for member in record["members"]))
    elif collection == "processes":
        for slot, input in enumerate(record["inputs"]):
            for choice, entry in enumerate(input["choices"]):
                match = entry["match"]
                nbt_sensitive = match.get("nbt_sensitive", True if match["mode"] in ("exact", "wildcard") else None)
                connection.execute("INSERT INTO inputs VALUES(?,?,?,?,?,?,?,?)", (id, slot, choice, entry.get("resource_id"), match["mode"], match.get("group_id"), input["role"], nbt_sensitive))
        connection.executemany("INSERT INTO outputs VALUES(?,?)", ((id, entry["resource_id"]) for entry in record["outputs"]))
    elif collection == "sources":
        connection.executemany("INSERT INTO source_outputs VALUES(?,?)", ((id, entry["resource_id"]) for entry in record["outputs"]))
        connection.executemany("INSERT INTO source_environments VALUES(?,?)", ((id, entry) for entry in record["environment_ids"]))
    if collection in ("resources", "processes", "environments"):
        text = " ".join(str(record.get(key) or "") for key in ("id", "display_name", "registry_name", "name", "family", "provider"))
        connection.execute("INSERT INTO search VALUES(?,?,?)", (collection, id, text))
