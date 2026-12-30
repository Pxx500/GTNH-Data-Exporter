"""Bounded comparisons of declarations across independent snapshot namespaces."""

from collections import defaultdict, deque

from .dataset import DatasetError, _json


PRODUCER_LIMIT = 4096


class _Capture:
    def __init__(self, dataset, connection, symbols):
        self.dataset = dataset
        self.connection = connection
        self.symbols = symbols
        self.identities = {}
        self.groups = {}

    def identity(self, rid):
        if rid not in self.identities:
            row = self.connection.execute(
                'SELECT kind,registry_name,metadata,nbt FROM resources WHERE id=?', (rid,)).fetchone()
            if row is None:
                raise DatasetError(f'Unknown resources ID: {rid}')
            self.identities[rid] = tuple(row)
        return self.identities[rid]

    def resolve(self, identity):
        rows = self.connection.execute("""
            SELECT id FROM resources WHERE kind=? AND registry_name=? AND metadata IS ? AND nbt=?
            ORDER BY id LIMIT 2
        """, identity).fetchall()
        if len(rows) > 1:
            raise DatasetError('Ambiguous resource identity in other snapshot')
        return rows[0][0] if rows else None

    def symbol(self, rid):
        # Share short keys across both captures without copying large NBT into each recipe
        return self.symbols.setdefault(self.identity(rid), len(self.symbols))

    def group(self, gid):
        if gid not in self.groups:
            group = self.dataset._record(self.connection, 'groups', gid)
            name = group['name']
            if (group['kind'] == 'unified' and gid == 'unified:' + name
                    and self.connection.execute('SELECT 1 FROM resources WHERE id=?', (name,)).fetchone()):
                name = self.symbol(name)
            members = sorted(self.symbol(rid) for rid in group['members'])
            self.groups[gid] = (group['kind'], name, members)
        return self.groups[gid]

    def native_value(self, value):
        if isinstance(value, list):
            return [self.native_value(item) for item in value]
        if (isinstance(value, dict) and value.get('type') in ('item_stack', 'fluid_stack')
                and isinstance(value.get('resource_id'), str)):
            return dict(value, resource_id=self.symbol(value['resource_id']))
        return value

    def conditions(self, record):
        result = dict(record['conditions'])
        metadata = result.get('native_metadata')
        if isinstance(metadata, dict):
            result['native_metadata'] = {k: self.native_value(v) for k, v in metadata.items()}
        if 'special_items' in result:
            result['special_items'] = self.native_value(result['special_items'])
        research = result.get('research')
        if (record['family'] == 'gregtech:assembly_line' and isinstance(research, dict)
                and isinstance(research.get('resource_id'), str)):
            result['research'] = dict(research, resource_id=self.symbol(research['resource_id']))
        return result

    def input_slot(self, slot):
        choices = []
        for choice in slot['choices']:
            match = dict(choice['match'])
            if match.get('group_id') is not None:
                match['group_id'] = self.group(match['group_id'])
            rid = choice.get('resource_id')
            choices.append(dict(choice, match=match, resource_id=self.symbol(rid) if rid is not None else None))
        return dict(slot, choices=choices)

    def output(self, row):
        return dict(row, resource_id=self.symbol(row['resource_id']))

    def declaration(self, record):
        # Normalize only declared references. Opaque native conditions and NBT
        # can contain arbitrary strings that happen to look like local IDs.
        inputs = [self.input_slot(slot) for slot in record['inputs']]
        outputs = [self.output(out) for out in record['outputs']]
        fields = {k: v for k, v in record.items() if k not in ('id', 'display_name', 'provenance')}
        fields.update(inputs=inputs, outputs=outputs, conditions=self.conditions(record))
        return {k: _json(v) for k, v in fields.items()}

    def producer_ids(self, rid):
        rows = self.connection.execute("""
            SELECT DISTINCT process_id FROM outputs WHERE resource_id=? ORDER BY process_id LIMIT ?
        """, (rid, PRODUCER_LIMIT + 1)).fetchall()
        if len(rows) > PRODUCER_LIMIT:
            return None
        return [r[0] for r in rows]

    def producers(self, rid):
        ids = self.producer_ids(rid)
        if ids is not None:
            return self.dataset._ordered_records(self.connection, 'processes', ids)

    def flow(self, process, source, target):
        return self.dataset._transition(self.connection, process, source, target)['potential_flow']


def _differences(before, after):
    return sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))


def _output(left, right, rid, limit):
    other = right.resolve(left.identity(rid))
    result = {'output_id': rid, 'other_output_id': other}
    if other is None:
        return dict(result, status='output_identity_absent')
    before, after = left.producers(rid), right.producers(other)
    if before is None or after is None:
        return dict(result, status='producer_limit')
    # Match the multiset first. Duplicate declarations are meaningful.
    index = defaultdict(deque)
    for record in after:
        index[tuple(sorted(right.declaration(record).items()))].append(record['id'])
    removed, common = [], 0
    for record in before:
        matches = index[tuple(sorted(left.declaration(record).items()))]
        if matches:
            matches.popleft()
            common += 1
        else:
            removed.append(record['id'])
    added = sorted(pid for remaining in index.values() for pid in remaining)
    return dict(result, status='different' if removed or added else 'equal',
                common_count=common, only_here_count=len(removed), only_there_count=len(added),
                only_here=removed[:limit], only_there=added[:limit], samples_truncated=max(len(removed), len(added)) > limit)


def _step(left, right, pid, source, target, mapped, limit, *, inspection_budget=None):
    """Batch impact needs one exact witness. Explicit path comparison enumerates duplicates."""
    recipe = left.dataset._record(left.connection, 'processes', pid)
    if not left.flow(recipe, source, target):
        raise DatasetError(f'No captured consumption/output transition for {pid}: {source} -> {target}')
    result = {'process_id': pid}
    if None in mapped:
        return dict(result, status='resource_identity_absent')
    other_source, other_target = mapped
    ids = right.producer_ids(other_target)
    if ids is None:
        return dict(result, status='producer_limit')
    if inspection_budget is not None and len(ids) > inspection_budget:
        return dict(result, status='inspection_limit')
    candidates = right.dataset._ordered_records(right.connection, 'processes', ids)
    original = left.declaration(recipe)
    matches, alternatives = [], []
    examined = 0
    for candidate in candidates:
        examined += 1
        if not right.flow(candidate, other_source, other_target):
            continue
        summary = {k: candidate[k] for k in ('id', 'family', 'executable')}
        for key in ('dynamic_inputs', 'dynamic_output'):
            if candidate['conditions'].get(key) == 'unresolved':
                summary[key] = 'unresolved'
        if candidate['family'] != recipe['family']:
            alternatives.append(summary)
            continue
        fields = _differences(original, right.declaration(candidate))
        if not fields:
            if inspection_budget is not None:
                return dict(result, status='declaration_found', examined=examined)
            matches.append(candidate['id'])
        else:
            alternatives.append(dict(summary, different_fields=fields))
    if matches:
        return dict(result, status='declaration_found', other_process_ids=matches[:limit],
                    samples_truncated=len(matches) > limit)
    if inspection_budget is not None:
        result['examined'] = examined
        result['candidate_count'] = len(alternatives)
        alternatives.sort(key=lambda row: (row['family'] != recipe['family'], len(row.get('different_fields', ())), row['id']))
    else:
        alternatives.sort(key=lambda row: (row['family'] != recipe['family'], row['id']))
    return dict(result, status='other_transitions' if alternatives else 'no_matching_transition',
                candidates=alternatives[:limit], samples_truncated=len(alternatives) > limit)


def compare(before, after, output_id, process_ids, path_resource_ids, limit):
    if type(limit) is not int or not 1 <= limit <= 50:
        raise DatasetError('limit must be an integer from 1 to 50')
    result = {'snapshot_id': before.snapshot_id, 'other_snapshot_id': after.snapshot_id,
              'producer_limit': PRODUCER_LIMIT,
              'scope': 'Captured declarations only, excluding IDs, display names and provenance. '
                       'Opaque conditions including native_text compare literally and may vary between runs. '
                       'Differences may reflect capture coverage. '
                       'Possible transitions do not establish native execution or a balanced path.'}
    with before._connect() as a, after._connect() as b:
        symbols = {}
        left, right = _Capture(before, a, symbols), _Capture(after, b, symbols)
        if output_id is not None:
            if not isinstance(output_id, str) or not output_id.strip() or process_ids is not None or path_resource_ids is not None:
                raise DatasetError('Provide output_id alone or a trace path')
            return dict(result, **_output(left, right, output_id, limit))
        if (not isinstance(process_ids, list) or not 1 <= len(process_ids) <= 20
                or not isinstance(path_resource_ids, list) or len(path_resource_ids) != len(process_ids) + 1
                or any(not isinstance(i, str) or not i.strip() for i in process_ids + path_resource_ids)):
            raise DatasetError('Provide output_id or 1 to 20 process_ids and one more path_resource_ids entry')
        mapped = [right.resolve(left.identity(rid)) for rid in path_resource_ids]
        steps = [_step(left, right, pid, path_resource_ids[i], path_resource_ids[i + 1], mapped[i:i + 2], limit)
                 for i, pid in enumerate(process_ids)]
        return dict(result, path_resource_ids=path_resource_ids, other_path_resource_ids=mapped, steps=steps)
