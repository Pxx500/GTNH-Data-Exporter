"""Read the documented diagnostic wire format for transport comparisons."""

import json


def expand_response(result):
    result = json.loads(json.dumps(result, allow_nan=False))
    condition_defaults = {}
    for group in result.get('presentation', {}).get('condition_defaults', []):
        for process_id in group['process_ids']:
            condition_defaults[process_id] = group['values']
    metadata = result.get('metadata', {})

    def expand(value):
        if isinstance(value, list):
            return [expand(item) for item in value]
        if not isinstance(value, dict):
            return value
        if set(value) == {'$metadata_ref'}:
            return expand(metadata[value['$metadata_ref']])
        if ('id' in value and 'family' in value and isinstance(value.get('inputs'), list)
                and isinstance(value.get('outputs'), list) and isinstance(value.get('conditions'), dict)):
            for key, default in condition_defaults.get(value['id'], {}).items():
                assert key not in value['conditions']
                value['conditions'][key] = default
        if ('record_count' in value and 'groups' in value and 'status_counts' not in value
                and all('columns' in group and 'rows' in group and 'common' in group for group in value['groups'])):
            records = []
            for group in value['groups']:
                indices = group['indices']
                for index, row in zip(indices, group['rows'], strict=True):
                    record = {**group['common'], **dict(zip(group['columns'], row, strict=True))}
                    records.append((index, expand(record)))
            assert len(records) == value['record_count']
            return [record for _, record in sorted(records, key=lambda item: item[0])]
        opaque = ('inputs', 'outputs', 'conditions', 'parameters', 'nbt', 'match', 'native_declaration')
        expanded = {key: item if key in opaque else expand(item) for key, item in value.items()}
        if isinstance(expanded.get('presentation'), dict):
            presentation = expanded['presentation']
            for key in ('detail', 'omitted_fields', 'omitted_rows', 'condition_defaults'):
                presentation.pop(key, None)
            if not presentation:
                expanded.pop('presentation')
        return expanded

    expanded = expand(result)
    expanded.pop('metadata', None)
    return expanded


async def call_diagnostic(session, name, arguments):
    answer = await session.call_tool(name, {**arguments, 'detail': 'diagnostic'})
    if answer.structured_content is not None:
        answer = answer.model_copy(update={'structured_content': expand_response(answer.structured_content)})
    return answer
