"""MCP response detail without changing captured records or query semantics."""

from collections import Counter
import hashlib
import json

from .dataset import DatasetError

DETAILS = ('default', 'extended', 'diagnostic')
RESOURCE_METADATA = ('material_facts', 'item_type', 'native_source_refs', 'ore_dictionary_membership')
SHARED_METADATA = frozenset(('material_facts', 'item_type', 'provenance', 'native_source_refs'))
OPAQUE_FACTS = frozenset(('inputs', 'outputs', 'conditions', 'parameters', 'nbt', 'match', 'native_declaration'))
ACQUISITION_EVIDENCE = frozenset(('evidence', 'source_ids', 'process_ids', 'unresolved_process_ids', 'group_ids'))
BRANCH_COUNTS = frozenset(('status', 'target_process_id', 'slot_index', 'candidate_resources', 'paths', 'path_indices'))
CONDITION_DEFAULTS = {'enabled': True, 'fake': False, 'hidden': False}


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _copy_fact(value):
    """Detach captured JSON without applying presentation rules to its keys."""
    if isinstance(value, dict):
        return {key: _copy_fact(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_copy_fact(child) for child in value]
    return value


def _table(rows):
    """Keep every field, missing/null distinction and original row position."""
    groups = {}
    for index, row in enumerate(rows):
        common = {key: row[key] for key in ('status', 'reason') if key in row}
        columns = tuple(sorted(key for key in row if key not in common))
        key = (_encoded(common), columns)
        group = groups.setdefault(key, {'common': common,
                                        'columns': list(columns), 'rows': [], 'indices': []})
        group['rows'].append([row[column] for column in columns])
        group['indices'].append(index)
    for group in groups.values():
        for index in reversed(range(len(group['columns']))):
            first = group['rows'][0][index]
            if all(_encoded(row[index]) == _encoded(first) for row in group['rows']):
                group['common'][group['columns'].pop(index)] = first
                for row in group['rows']:
                    row.pop(index)
    return {'record_count': len(rows), 'groups': list(groups.values())}


def present(operation, result, detail='default'):
    """Build a detached MCP presentation of a completed dataset operation."""
    if detail not in DETAILS:
        raise DatasetError('detail must be default, extended or diagnostic')
    omissions, omitted_rows = Counter(), Counter()

    def omit(row, field, path):
        row.pop(field)
        omissions[f'{path}.{field}'.lstrip('.')] += 1

    def acquisition(value, path):
        value = value.copy()
        # Lists are supporting evidence. Keep statuses, counts and qualifications
        for field in list(value):
            child = value[field]
            child_path = f'{path}.{field}'
            if isinstance(child, list) and field in ACQUISITION_EVIDENCE:
                value[field + '_count'] = len(child)
                omit(value, field, path)
            elif isinstance(child, dict):
                value[field] = acquisition(child, child_path)
        return value

    def coverage(rows, path):
        if detail != 'default':
            return _table(rows)
        groups = {}
        for row in rows:
            key = (row['status'], row.get('reason'))
            group = groups.setdefault(key, {'status': row['status'], 'record_count': 0, 'domains': []})
            if 'reason' in row:
                group['reason'] = row['reason']
            group['record_count'] += 1
            if row['domain'] not in group['domains']:
                group['domains'].append(row['domain'])
            for field in row:
                if field not in ('status', 'reason', 'domain'):
                    omissions[f'{path}[].{field}'] += 1
        return {'record_count': len(rows), 'status_counts': dict(Counter(row['status'] for row in rows)),
                'groups': list(groups.values())}

    def project(value, path=''):
        if isinstance(value, list):
            item_path = path + '[]'
            return [project(row, item_path) for row in value]
        if not isinstance(value, dict):
            return value
        # Drop omitted subtrees before copying retained fields. Opaque facts
        # remain detached without interpreting keys inside NBT or recipe data.
        value = value.copy()
        is_resource = value.get('kind') in ('item', 'fluid') and 'id' in value and 'registry_name' in value
        if is_resource and detail == 'default':
            for field in RESOURCE_METADATA:
                if field in value:
                    omit(value, field, path)
            if isinstance(value.get('acquisition_analysis'), dict):
                value['acquisition_analysis'] = acquisition(
                    value['acquisition_analysis'], f'{path}.acquisition_analysis'.lstrip('.'))
        if detail != 'diagnostic' and 'provenance' in value and 'id' in value:
            # Acquisition provenance contains interpreted qualifications, not capture metadata
            if not path.endswith('acquisition_analysis'):
                omit(value, 'provenance', path)
        if path.endswith('manifest.pack') and isinstance(value.get('config_script_digests'), list):
            inventory = value['config_script_digests']
            value['config_script_digests'] = {'count': len(inventory),
                'sha256': hashlib.sha256(_encoded(inventory).encode('utf-8')).hexdigest(),
                'scope': 'captured_inventory_fingerprint'}
            omissions[f'{path}.config_script_digests[]'.lstrip('.')] += len(inventory)
        if path.endswith('manifest.pack') and detail != 'diagnostic' and isinstance(value.get('mods'), list):
            mods = value['mods']
            core = frozenset(('minecraft', 'mcp', 'FML', 'Forge', 'gregtech', 'dreamcraft', 'gtnhcore', 'GTNHCoreMod'))
            value['mods'] = {'count': len(mods), 'core_versions': {
                mod['id']: mod.get('version') for mod in mods if mod.get('id') in core}}
            omissions[f'{path}.mods[]'] += len(mods)
        for field, child in value.items():
            if not isinstance(child, (dict, list)):
                continue
            if field in OPAQUE_FACTS:
                value[field] = _copy_fact(child)
                continue
            child_path = f'{path}.{field}'.lstrip('.')
            child = value[field] = project(child, child_path)
            if field == 'coverage' and isinstance(child, list) and all(
                    isinstance(row, dict) and 'domain' in row and 'status' in row for row in child):
                value[field] = coverage(child, child_path)
            elif field == 'branch_coverage' and isinstance(child, list):
                if detail == 'default':
                    retained = [row for row in child if row.get('status') != 'not_discovered'
                                or set(row) - BRANCH_COUNTS]
                    omitted_rows[child_path] += len(child) - len(retained)
                    value[field] = retained
                else:
                    value[field] = _table(child)
        return value

    answer = project(result)
    _share_metadata(answer)
    answer.setdefault('presentation', {}).update(detail=detail, omitted_fields=dict(omissions),
                                                omitted_rows=dict(omitted_rows))
    _condition_defaults(answer)
    return answer


def _condition_defaults(answer):
    """Share captured defaults only when every occurrence of a recipe agrees."""
    groups = {}
    recipes = {}

    def visit(value):
        if isinstance(value, list):
            for child in value:
                visit(child)
        elif isinstance(value, dict):
            conditions = value.get('conditions')
            if ('id' in value and 'family' in value and isinstance(value.get('inputs'), list)
                    and isinstance(value.get('outputs'), list) and isinstance(conditions, dict)):
                recipes.setdefault(value['id'], []).append(conditions)
            for key, child in value.items():
                if key not in OPAQUE_FACTS:
                    visit(child)

    visit(answer)
    for process_id, occurrences in recipes.items():
        defaults = {key: default for key, default in CONDITION_DEFAULTS.items()
                    if all(key in conditions and conditions[key] is default for conditions in occurrences)}
        if defaults:
            group = groups.setdefault(tuple(defaults), {'values': defaults, 'process_ids': []})
            group['process_ids'].append(process_id)
            for conditions in occurrences:
                for key in defaults:
                    conditions.pop(key, None)
    if groups:
        answer['presentation']['condition_defaults'] = list(groups.values())


def _share_metadata(answer):
    """Reference only repeated large metadata, within this one response."""
    occurrences = {}

    def collect(value):
        if isinstance(value, list):
            for child in value:
                collect(child)
        elif isinstance(value, dict):
            for field, child in value.items():
                if field in SHARED_METADATA and isinstance(child, (dict, list)):
                    encoded = _encoded(child)
                    if len(encoded.encode('utf-8')) >= 512:
                        occurrences.setdefault(encoded, []).append((value, field))
                        continue
                if field not in OPAQUE_FACTS:
                    collect(child)

    collect(answer)
    metadata = {}
    for encoded, locations in occurrences.items():
        if len(locations) < 2:
            continue
        key = f'm{len(metadata) + 1}'
        metadata[key] = locations[0][0][locations[0][1]]
        for parent, field in locations:
            parent[field] = {'$metadata_ref': key}
    if metadata:
        answer['metadata'] = metadata
