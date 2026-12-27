"""Compare persisted canonical recipes with a deliberately scoped NEI presentation reference.

The canonical side comes exclusively from checksummed snapshot streams. Native
RecipeId API records are inventoried separately, never used as canonical recipes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import time
from collections import Counter, defaultdict
from fractions import Fraction
from pathlib import Path

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python' / 'src'))

from gtnh_data.artifacts import verified_lines
from gtnh_data.balance import native_projection_issue

GT_HANDLER = 'gregtech.nei.GTNEIDefaultHandler'
FURNACE_HANDLER = 'codechicken.nei.recipe.FurnaceRecipeHandler'
GT_FRONTEND = 'gregtech.api.recipe.RecipeMapFrontend'
DEFAULT_SERIALIZER = 'codechicken.nei.recipe.stackinfo.DefaultStackStringifyHandler'
BUILTIN_SERIALIZERS = frozenset((DEFAULT_SERIALIZER, 'codechicken.nei.recipe.stackinfo.FluidDisplayStackStringifyHandler',
                                'codechicken.nei.recipe.stackinfo.GTFluidStackStringifyHandler'))
ITEM_PROJECTION_API = 'StackInfo.itemStackToNBT(stack,true)->NBTJson.toJsonObject'
ITEM_DISPATCH_API = 'StackInfo.stackStringifyHandlers.reverse.convertItemStackToNBT(stack,true)->NBTJson.toJsonObject'
HANDLER_ITEM_FACTS = {'version': 1, 'stage': 'before_native_serialization', 'identity': 'registry_metadata_typed_nbt',
                      'quantity': 'positioned_item_stack_size', 'native_input': 'detached_positioned_copy',
                      'native_api': ITEM_DISPATCH_API, 'count_classification': 'selected_default_at_observed_quantity'}
GT_FAMILIES = frozenset('gregtech:gt.recipe.' + name for name in ('alloysmelter', 'metalbender', 'macerator', 'orewasher', 'fluidsolidifier'))
HISTORICAL_GT_FAMILIES = frozenset(('gregtech:gt.recipe.alloysmelter', 'gregtech:gt.recipe.metalbender',
                                   'gregtech:gt.recipe.macerator', 'gregtech:gt.recipe.orewasher'))
STILL_HANDLER = 'forestry.factory.recipes.nei.NEIHandlerStill'
STILL_CACHED_RECIPE = STILL_HANDLER + '$CachedStillRecipe'
STILL_PROFILE = ('forestry:still', 'forestry_still')
STILL_SOURCE_SCOPE = {
    'forestry_commit': 'f2e85073d33f50f9eec874cdabef41e1a85b297f',
    'family': 'forestry:still', 'projection': 'unscaled_per_unit_templates',
}
SOURCE_SCOPE = {
    'nei_commit': '550e85c456ff2a2ac92c47af4235ad3aa46beecb',
    'gt_source_cache_sha256': 'de60b02fc35b9bf535123920eecfc1e7b67ea9692dc518daa49a5eea34131302',
    'gt_families': sorted(GT_FAMILIES),
    'sources': [
        'https://github.com/GTNewHorizons/NotEnoughItems/blob/550e85c456ff2a2ac92c47af4235ad3aa46beecb/src/main/java/codechicken/nei/util/NBTJson.java',
        'https://github.com/GTNewHorizons/NotEnoughItems/blob/550e85c456ff2a2ac92c47af4235ad3aa46beecb/src/main/java/codechicken/nei/recipe/FurnaceRecipeHandler.java',
        'gregtech/nei/GTNEIDefaultHandler.java:610-934',
        'gregtech/api/recipe/RecipeMaps.java:138,589,1229,1239',
        'gregtech/api/recipe/NEIRecipePropertiesBuilder.java:35-46',
    ],
}


class ComparisonError(ValueError):
    """The reference cannot be bound to the pinned canonical cohort."""


class Unsupported(ValueError):
    """A presentation rule or identity cannot be established by this adapter."""


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _records(directory, filename, files):
    expected = files.get(filename)
    if not isinstance(expected, dict) or type(expected.get('records')) is not int or expected['records'] < 0:
        raise ComparisonError(f'Missing count/hash declaration for {filename}')
    try:
        for count, line in verified_lines(directory / filename, expected):
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f'{filename}:{count}: expected object')
            yield value
    except ValueError as exc:
        raise ComparisonError(str(exc)) from exc


def _presentation_context(reference, summary, manifest, resources):
    pointer = summary['files'].get('presentation-context.json')
    if pointer is None:
        return None, {'available': False, 'complete': False, 'failure_count': 0,
                      'reason': 'Independent item presentation context was not captured'}
    if not isinstance(pointer, dict) or not isinstance(pointer.get('sha256'), str):
        raise ComparisonError('Invalid presentation-context.json pointer')
    path = reference / 'presentation-context.json'
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != pointer['sha256']:
        raise ComparisonError('presentation-context.json: checksum mismatch')
    metadata = json.loads(content)
    if type(metadata.get('schema_version')) is not int or metadata['schema_version'] not in (1, 2, 3):
        raise ComparisonError('Only presentation context schema versions 1, 2 and 3 are mapped')
    if metadata.get('canonical_snapshot_id') != manifest['snapshot_id'] or metadata.get('canonical_pack') != manifest['pack']:
        raise ComparisonError('Presentation context snapshot identity or pack/config cohort does not match')
    expected_files = {name: manifest['files'][name] for name in ('resources.jsonl.gz', 'processes.jsonl.gz')}
    if metadata.get('canonical_files') != expected_files:
        raise ComparisonError('Presentation context canonical file binding does not match')
    scope = metadata.get('scope') or {}
    advertised = scope.get('gt_families')
    if not isinstance(advertised, list) or any(not isinstance(family, str) for family in advertised):
        raise ComparisonError('Invalid presentation context GT scope')
    captured_families = frozenset(advertised)
    if (captured_families not in (HISTORICAL_GT_FAMILIES, GT_FAMILIES) or len(advertised) != len(captured_families)
            or scope.get('furnace_family') != 'minecraft:smelting'
            or type(scope.get('alias_template_amount')) is not int or scope['alias_template_amount'] != 1):
        raise ComparisonError('Presentation context scope is not the pinned item adapter scope')
    if metadata['schema_version'] == 3 and scope.get('supplementary_families') != ['botania:mana_infusion']:
        raise ComparisonError('Invalid supplementary declaration scope')
    if type(metadata.get('complete')) is not bool or not isinstance(metadata.get('failures'), list):
        raise ComparisonError('Presentation context completeness/failures were not captured')
    aliases, pools, projections = {}, {}, {}
    counts = Counter()
    for filename, target, key, field in (
            ('gt-display-aliases.jsonl.gz', aliases, 'resource_id', 'alternatives'),
            ('item-pools.jsonl.gz', pools, 'registry_name', 'entries')):
        for record in _records(reference, filename, metadata.get('files', {})):
            id = record.get(key)
            if not isinstance(id, str) or not id or id in target:
                raise ComparisonError(f'{filename}: null, invalid or duplicate {key}')
            if key == 'resource_id' and (id not in resources or resources[id]['kind'] != 'item'):
                raise ComparisonError(f'{filename}: unresolved canonical item resource_id {id}')
            status = record.get('status')
            if status not in ('ok', 'empty', 'failed') or not isinstance(record.get(field), list):
                raise ComparisonError(f'{filename}: invalid status or stack collection')
            stacks = record[field]
            if (status == 'ok' and not stacks) or (status != 'ok' and stacks):
                raise ComparisonError(f'{filename}: status disagrees with stack collection')
            if status == 'failed' and not record.get('failure'):
                raise ComparisonError(f'{filename}: failed entry has no failure evidence')
            if status != 'failed' and record.get('failure'):
                raise ComparisonError(f'{filename}: successful entry has failure evidence')
            for stack in stacks:
                if (not isinstance(stack, dict) or not isinstance(stack.get('registry_name'), str)
                        or not stack['registry_name'] or type(stack.get('metadata')) is not int
                        or type(stack.get('amount')) is not int or 'nbt' not in stack):
                    raise ComparisonError(f'{filename}: invalid typed item stack')
                if key == 'resource_id' and stack['amount'] != 1:
                    raise ComparisonError(f'{filename}: alias is not a quantity-one template')
            target[id] = record
            counts[filename + ':' + status] += 1
    registry_supported = False
    if metadata['schema_version'] >= 2:
        capability = metadata.get('item_projection')
        expected_api = ITEM_DISPATCH_API if metadata['schema_version'] == 3 else ITEM_PROJECTION_API
        expected_classification = 'selected_pinned_default_item_count' if metadata['schema_version'] == 3 else 'pinned_builtin_default_item_count'
        if (not isinstance(capability, dict) or capability.get('api') != expected_api
                or type(capability.get('template_item_amount')) is not int or capability['template_item_amount'] != 1
                or capability.get('classification') != expected_classification
                or not isinstance(capability.get('serializer_classes'), list)
                or any(not isinstance(name, str) or not name for name in capability['serializer_classes'])):
            raise ComparisonError('Invalid native item projection capability/serializer registry')
        classes = capability['serializer_classes']
        registry_supported = bool(classes) and DEFAULT_SERIALIZER in classes and set(classes) <= BUILTIN_SERIALIZERS
        for record in _records(reference, 'item-projections.jsonl.gz', metadata['files']):
            if (not isinstance(record.get('registry_name'), str) or not record['registry_name']
                    or type(record.get('metadata')) is not int or 'nbt' not in record):
                raise ComparisonError('item-projections.jsonl.gz: invalid typed identity')
            key = _typed_item_key(record)
            if key in projections:
                raise ComparisonError('item-projections.jsonl.gz: duplicate typed identity')
            status = record.get('status')
            if (status not in ('ok', 'failed') or (status == 'ok' and not isinstance(record.get('native_stack'), dict))
                    or (status == 'failed' and (record.get('native_stack') is not None or not record.get('failure')))
                    or (status == 'ok' and record.get('failure'))
                    or record.get('count_semantics') not in ('item_stack_size', 'native_conversion', 'unknown')
                    or (record.get('serializer_class') is not None and not isinstance(record['serializer_class'], str))):
                raise ComparisonError('item-projections.jsonl.gz: invalid projection status/payload/classification')
            if metadata['schema_version'] == 3 and status == 'ok' and (not isinstance(record.get('serializer_class'), str)
                    or not record['serializer_class'] or record['serializer_class'] not in classes):
                raise ComparisonError('item-projections.jsonl.gz: selected serializer is absent from the declared registry')
            projections[key] = record
            counts['item-projections.jsonl.gz:' + status] += 1
    entry_failures = [{'stream': name, key: id, 'failure': record['failure']}
                      for name, mapping, key in (('gt-display-aliases.jsonl.gz', aliases, 'resource_id'),
                                                 ('item-pools.jsonl.gz', pools, 'registry_name'))
                      for id, record in mapping.items() if record['status'] == 'failed']
    entry_failures.extend({'stream': 'item-projections.jsonl.gz', 'identity': key, 'failure': record['failure']}
                          for key, record in projections.items() if record['status'] == 'failed')
    failures = len(metadata['failures']) + len(entry_failures)
    if failures and metadata['complete']:
        raise ComparisonError('Presentation context claims complete despite captured failures')
    return {'aliases': aliases, 'pools': pools, 'failures': metadata['failures'], 'version': metadata['schema_version'],
            'projections': projections, 'registry_supported': registry_supported, 'gt_families': captured_families}, {
        'available': True, 'complete': metadata['complete'], 'failure_count': failures,
        'failures': metadata['failures'], 'entry_failures': entry_failures, 'failure_unit': 'events, not distinct affected recipes',
        'entry_counts': dict(counts), 'readiness': metadata.get('readiness')}


def _context_items(context):
    if context is not None:
        for mapping, field in ((context['aliases'], 'alternatives'), (context['pools'], 'entries')):
            for record in mapping.values():
                for stack in record[field]:
                    yield dict(stack, kind='item')
        for record in context.get('projections', {}).values():
            yield dict(record, kind='item')


def _item_presentation(resource_id, resource, amount, unify, context):
    declared = [dict(resource, amount=amount)]
    if unify:
        if context is None:
            raise Unsupported('Independent GT display alias context was not captured')
        record = context['aliases'].get(resource_id)
        if record is None:
            raise Unsupported(f'GT display alias context is missing for {resource_id}')
        if record['status'] != 'ok':
            raise Unsupported(f'GT display alias context is {record["status"]} for {resource_id}: {_json(record.get("failure"))}')
        declared = [dict(stack, kind='item', amount=amount) for stack in record['alternatives']]
    expanded = []
    for stack in declared:
        if stack['metadata'] != 32767:
            expanded.append(stack)
            continue
        if context is None:
            raise Unsupported('Independent NEI wildcard item pool was not captured')
        pool = context['pools'].get(stack['registry_name'])
        if pool is None:
            raise Unsupported(f'NEI wildcard item pool is missing for {stack["registry_name"]}')
        if pool['status'] == 'failed':
            raise Unsupported(f'NEI wildcard item pool failed for {stack["registry_name"]}: {_json(pool["failure"])}')
        if pool['status'] == 'empty':
            expanded.append(dict(stack, metadata=0))
        else:
            expanded.extend(dict(entry, kind='item', amount=amount) for entry in pool['entries'])
    return expanded


def _typed_nbt(tag):
    if tag is None:
        return None
    kind, value = tag['type'], tag['value']
    if kind == 'compound':
        return {key: _typed_nbt(child) for key, child in value.items()}
    if kind in ('int', 'string'):
        return value
    if kind in ('byte', 'short', 'long'):
        return str(value) + {'byte': 'B', 'short': 'S', 'long': 'L'}[kind]
    if kind in ('float', 'double'):
        raise Unsupported('NBT floating-point Java formatting is not independently mapped')
    if kind == 'list':
        if not value:
            raise Unsupported('Empty NBT list loses its element type in NBTJson')
        return [_typed_nbt(child) for child in value]
    if kind in ('byte_array', 'int_array') and value:
        return [str(item) + 'B' for item in value] if kind == 'byte_array' else value
    raise Unsupported(f'NBT projection not mapped: {kind}')


def _typed_item_key(resource):
    return _json([resource['registry_name'], resource['metadata'], resource['nbt']])


def _exact_typed_nbt(tag):
    """Validate native typed evidence without converting it through NBTJson."""
    if tag is None:
        return
    if not isinstance(tag, dict) or 'type' not in tag or 'value' not in tag:
        raise Unsupported('Malformed typed fluid NBT')
    kind, value = tag['type'], tag['value']
    names = ('end', 'byte', 'short', 'int', 'long', 'float', 'double', 'byte_array', 'string', 'list', 'compound', 'int_array')
    if kind not in names or set(tag) != ({'type', 'value', 'element_type_id'} if kind == 'list' else {'type', 'value'}):
        raise Unsupported('Malformed typed fluid NBT fields/type')
    if kind == 'compound':
        valid = isinstance(value, dict)
        if valid:
            for child in value.values():
                _exact_typed_nbt(child)
                if child is None or child['type'] == 'end':
                    valid = False
    elif kind == 'list':
        element = tag['element_type_id']
        valid = type(element) is int and 0 <= element < len(names) and isinstance(value, list)
        if valid:
            for child in value:
                _exact_typed_nbt(child)
                if child is None or child['type'] == 'end' or child['type'] != names[element]:
                    valid = False
    elif kind in ('byte', 'short', 'int'):
        bits = {'byte': 8, 'short': 16, 'int': 32}[kind]
        valid = type(value) is int and -(2 ** (bits - 1)) <= value < 2 ** (bits - 1)
    elif kind in ('byte_array', 'int_array'):
        bits = 8 if kind == 'byte_array' else 32
        valid = isinstance(value, list) and all(type(entry) is int and -(2 ** (bits - 1)) <= entry < 2 ** (bits - 1) for entry in value)
    elif kind == 'long':
        valid = isinstance(value, str) and re.fullmatch(r'-?(0|[1-9][0-9]*)', value) is not None and -(2 ** 63) <= int(value) < 2 ** 63
    elif kind in ('float', 'double'):
        valid = type(value) in (int, float) and math.isfinite(value) and (kind != 'float' or abs(value) <= 3.4028235e38)
    elif kind == 'string':
        valid = isinstance(value, str)
    else:
        valid = value is None
    if not valid:
        raise Unsupported('Malformed typed fluid NBT value')


def _still_fluid(template, resources=None):
    if (not isinstance(template, dict) or not isinstance(template.get('registry_name'), str) or not template['registry_name']
            or type(template.get('amount')) is not int or not 0 < template['amount'] <= 2147483647 or 'nbt' not in template):
        raise Unsupported('Still fluid template requires a registered identity, positive int32 amount and typed NBT')
    _exact_typed_nbt(template['nbt'])
    identity = _json(['fluid', template['registry_name'], None, template['nbt']])
    if resources is not None:
        if template.get('status') != 'registered' or not isinstance(template.get('native_fluid_class'), str) or not template['native_fluid_class']:
            raise Unsupported('Still canonical fluid template is not a captured registered fluid')
        if 'resource_id' in template:
            resource = resources.get(template['resource_id']) if isinstance(template['resource_id'], str) else None
            if (resource is None or resource.get('kind') != 'fluid' or resource.get('metadata') is not None
                    or resource.get('registry_name') != template['registry_name'] or 'nbt' not in resource
                    or _json(resource['nbt']) != _json(template['nbt'])):
                raise Unsupported('Still canonical fluid template resource link does not preserve exact identity/NBT')
    return _slot([[identity, template['amount']]], None)


def _still_view_projection(handler, view):
    if (handler.get('native_class') != STILL_HANDLER or handler.get('queried_native_class') != STILL_HANDLER
            or handler.get('handler_id') != STILL_HANDLER or handler.get('native_recipe_id') != 'forestry.still'):
        raise Unsupported('Still handler identity is outside the verified exact native class/ID')
    facts = view.get('forestry_still_tanks')
    if (not isinstance(facts, dict) or facts.get('status') != 'captured' or facts.get('reason') is not None
            or facts.get('failure') is not None or view.get('failure') or view.get('failures')):
        raise Unsupported('Still typed tank observation is missing, unsupported or failed')
    if (view.get('ingredients') != [] or view.get('other_stacks') != [] or 'result' not in view or view['result'] is not None
            or facts.get('quantity_scope') != 'unscaled_per_unit_templates' or facts.get('cached_recipe_class') != STILL_CACHED_RECIPE
            or facts.get('getter_declaring_class') != STILL_CACHED_RECIPE or facts.get('source_api') != STILL_CACHED_RECIPE + '.getFluidTanks'):
        raise Unsupported('Still view capability or generic item shape is outside the verified tank projection')
    tanks = facts.get('tanks')
    if not isinstance(tanks, list) or len(tanks) != 2:
        raise Unsupported('Still view requires exactly two ordered tank positions')
    slots = []
    for ordinal, (tank, x) in enumerate(zip(tanks, (30, 120))):
        if (not isinstance(tank, dict) or type(tank.get('ordinal')) is not int or tank['ordinal'] != ordinal
                or tank.get('native_class') != 'forestry.core.recipes.nei.PositionedFluidTank'
                or tank.get('position') != {'x': x, 'y': 4, 'width': 16, 'height': 58}
                or tank.get('show_amount') is not True or tank.get('per_tick') is not False
                or not isinstance(tank.get('alternatives'), list) or len(tank['alternatives']) != 1):
            raise Unsupported('Still positioned tank shape/order is outside the verified handler')
        alternative = tank['alternatives'][0]
        if (not isinstance(alternative, dict) or type(alternative.get('ordinal')) is not int or alternative['ordinal'] != 0
                or alternative.get('native_class') != 'net.minecraftforge.fluids.FluidTank'
                or type(alternative.get('capacity')) is not int or alternative['capacity'] != 10000):
            raise Unsupported('Still tank alternative class, ordinal or capacity is unsupported')
        slots.append(_still_fluid(alternative.get('fluid')))
    return _projection([slots[0]], [slots[1]])


def _still_canonical_projection(process, resources):
    facts = process.get('conditions') or {}
    if (facts.get('native_class') != 'forestry.factory.recipes.StillRecipe'
            or facts.get('declaration_status') != 'captured_exact_native_class'):
        raise Unsupported('Still canonical declaration is outside the supported exact recipe class')
    return _projection([_still_fluid(facts.get('native_input_template'), resources)],
                       [_still_fluid(facts.get('native_output_template'), resources)])


def _ordinary_item_projection(context, record):
    return (record['serializer_class'] == DEFAULT_SERIALIZER and record['count_semantics'] == 'item_stack_size'
            and (context['version'] == 3 or context['registry_supported']))


def _resource_identity(resource, context=None):
    if resource['kind'] == 'item' and context is not None and context['version'] >= 2:
        record = context['projections'].get(_typed_item_key(resource))
        if record is None:
            raise Unsupported('Exact native item projection is missing for this typed identity')
        if record['status'] == 'failed':
            raise Unsupported('Exact native item projection failed: ' + _json(record['failure']))
        if not _ordinary_item_projection(context, record):
            raise Unsupported('Native item projection serializer/conversion does not establish ordinary item count semantics')
        identity, count = _native_identity(record['native_stack'])
        native = json.loads(identity)
        if count != 1 or native[:3] != ['item', resource['registry_name'], resource['metadata']]:
            raise Unsupported('Native item projection does not preserve the declared ordinary item identity/template count')
        if not context.get('handler_item_facts') and (resource['registry_name'], resource['metadata']) in context.get('uncertain_buckets', set()):
            raise Unsupported('A typed variant in this item identity bucket has an unresolved native projection')
        if context.get('handler_item_facts'):
            return _lossless_item_identity(resource, record['native_stack'])
        return identity
    nbt = _typed_nbt(resource.get('nbt'))
    if resource['kind'] == 'fluid' and nbt not in (None, {}):
        raise Unsupported('Fluid display serializers omit fluid NBT')
    return _json([resource['kind'], resource['registry_name'], resource['metadata'] if resource['kind'] == 'item' else None, nbt or None])


def _chance(value):
    if not isinstance(value, dict):
        raise Unsupported('Chance is unknown in the canonical record')
    fraction = Fraction(value['numerator'], value['denominator'])
    return [fraction.numerator, fraction.denominator]


def _slot(alternatives, chance, real_amount=None):
    # Duplicate entries within an OR set do not create another required slot.
    return {'alternatives': sorted({_json(entry) for entry in alternatives}), 'chance': chance, 'real_amount': real_amount}


def _projection(inputs, outputs):
    return {'inputs': sorted(inputs, key=_json), 'outputs': sorted(outputs, key=_json)}


def _native_identity(stack):
    if not isinstance(stack, dict):
        raise Unsupported('Null or unsupported native stack serialization')
    if 'neiFluidName' in stack and set(stack) <= {'neiFluidName', 'Count'}:
        count = stack.get('Count')
        if isinstance(count, str) and re.fullmatch(r'-?\d+L', count):
            count = int(count[:-1])
        identity = _json(['fluid', stack['neiFluidName'], None, None])
    elif 'strId' in stack and set(stack) <= {'strId', 'Count', 'Damage', 'tag'}:
        if type(stack.get('Damage')) is not int:
            raise Unsupported('Item metadata is not the pinned DefaultStackStringifyHandler integer')
        count = stack.get('Count')
        identity = _json(['item', stack['strId'], stack['Damage'], stack.get('tag') or None])
    else:
        raise Unsupported('Native stack serializer is outside the pinned item/fluid mapping')
    if type(count) is not int:
        raise Unsupported('Native Count is not a supported integer/long projection')
    return identity, count


def _lossless_item_identity(facts, native_stack):
    return _json(['item', facts['registry_name'], facts['metadata'], facts['nbt'],
                  {key: value for key, value in native_stack.items() if key != 'Count'}])


def _profile(handler, view, context=None):
    if handler['native_class'] == FURNACE_HANDLER:
        return ('minecraft:smelting', 'furnace', True, False)
    family = handler.get('gt_recipe_map_id')
    fields = view.get('displayed_fields') or {}
    if handler['native_class'] != GT_HANDLER or family not in GT_FAMILIES:
        raise Unsupported('Handler/map is outside the source-proven adapter allowlist')
    if context is not None and family not in context['gt_families']:
        raise Unsupported('Handler/map is outside the captured presentation context scope')
    if fields.get('frontend_class') != GT_FRONTEND:
        raise Unsupported('Custom or unknown GT frontend transformations are not mapped')
    if type(fields.get('render_real_stack_sizes')) is not bool or type(fields.get('unificate_output')) is not bool:
        raise Unsupported('GT display normalization properties were not captured')
    return (family, 'gt', fields['render_real_stack_sizes'], fields['unificate_output'])


def _view_projection(view, profile, ambiguous, context=None):
    if view.get('failure') or view.get('failures'):
        raise Unsupported('Handler getter failed during reference capture')
    family, adapter, _, _ = profile
    if not isinstance(view.get('ingredients'), list) or not isinstance(view.get('other_stacks'), list):
        raise Unsupported('A handler category was not captured')
    outputs = view['other_stacks'] if adapter == 'gt' else [view['result']] if view.get('result') else []
    if adapter == 'gt' and view.get('result') is not None:
        raise Unsupported('GT default handler unexpectedly has a primary result')
    if not outputs:
        raise Unsupported('No displayed output identity')

    def positioned(value):
        alternatives = []
        kinds = set()
        for alternative in value['alternatives']:
            if alternative.get('failure'):
                raise Unsupported('Stack serialization failed during reference capture')
            identity, count = _native_identity(alternative.get('native_stack'))
            native = json.loads(identity)
            lossless = context is not None and context.get('handler_item_facts')
            if lossless:
                if alternative.get('item_facts_failure'):
                    raise Unsupported('Original handler item facts failed during reference capture')
                facts = alternative.get('item_facts')
                if (not isinstance(facts, dict) or not isinstance(facts.get('registry_name'), str) or not facts['registry_name']
                        or type(facts.get('metadata')) is not int or type(facts.get('amount')) is not int or 'nbt' not in facts
                        or (facts['nbt'] is not None and (not isinstance(facts['nbt'], dict) or facts['nbt'].get('type') != 'compound'
                            or not isinstance(facts['nbt'].get('value'), dict)))):
                    raise Unsupported('Original handler item facts are missing or invalid')
                if native[0] == 'item':
                    if (alternative.get('serializer_class') != DEFAULT_SERIALIZER or alternative.get('count_semantics') != 'item_stack_size'
                            or native[1:3] != [facts['registry_name'], facts['metadata']] or count != facts['amount']):
                        raise Unsupported('Observed item writer does not establish ordinary identity/count semantics')
                    identity = _lossless_item_identity(facts, alternative['native_stack'])
                elif (alternative.get('serializer_class') not in BUILTIN_SERIALIZERS - {DEFAULT_SERIALIZER}
                      or alternative.get('count_semantics') != 'native_conversion'):
                    raise Unsupported('Observed fluid wrapper writer/volume semantics are not source-proven')
            if context is not None and context['version'] >= 2:
                if not (lossless and native[0] == 'item') and (identity in context.get('uncertain_native_identities', set())
                        or (native[0] == 'item' and ((context['version'] == 2 and not context['registry_supported'])
                            or (native[1], native[2]) in context.get('uncertain_buckets', set())))):
                    raise Unsupported('Independent native item projection coverage/count semantics are unresolved for this identity')
            if identity in ambiguous:
                raise Unsupported('Ambiguous identity: different typed NBT resources have the same NBTJson projection')
            alternatives.append([identity, count])
            kinds.add(json.loads(identity)[0])
        if not alternatives:
            raise Unsupported('Empty displayed alternative set')
        probability = None
        if adapter == 'gt':
            if value.get('native_class') != GT_HANDLER + '$FixedPositionedStack':
                raise Unsupported('Positioned stack is outside the source-proven GT chance mapping')
            if type(value.get('chance')) is not int:
                raise Unsupported('GT positioned chance was not captured')
            probability = _chance({'numerator': value['chance'], 'denominator': 10000})
        real_amount = value.get('real_stack_size') if adapter == 'gt' and kinds == {'item'} else None
        if adapter == 'gt' and kinds == {'item'} and type(real_amount) is not int:
            raise Unsupported('GT real stack size was not captured')
        return _slot(alternatives, probability, real_amount)

    return _projection([positioned(value) for value in view['ingredients']], [positioned(value) for value in outputs])


def _canonical_projection(process, profile, resources, ambiguous, context):
    _, adapter, render_real, unify_output = profile
    conditions = process.get('conditions', {})
    if conditions.get('dynamic_output') == 'unresolved':
        raise Unsupported('Declared outputs are unresolved native display templates')
    if adapter == 'gt' and conditions.get('special_items') is not None:
        raise Unsupported('GT special-slot presentation is not mapped')

    def alternatives(resource_id, amount, unify, *, is_input=False):
        if resource_id is None:
            raise Unsupported('Declared native item has no registered canonical resource anchor')
        resource = resources[resource_id]
        stacks = _item_presentation(resource_id, resource, amount, unify, context) if resource['kind'] == 'item' else [dict(resource, amount=amount)]
        entries = []
        for stack in stacks:
            identity = _resource_identity(stack, context)
            if identity in ambiguous:
                raise Unsupported('Ambiguous identity: different typed NBT resources have the same NBTJson projection')
            display_amount = 1 if (adapter == 'furnace' and is_input) or (stack['kind'] == 'item' and not render_real) else stack['amount']
            entries.append([identity, display_amount])
        return entries, stacks[0]['amount'] if resource['kind'] == 'item' and stacks else None

    outputs = []
    for output in process['outputs']:
        entries, first_amount = alternatives(output['resource_id'], output['amount'], adapter == 'gt' and unify_output)
        kind = resources[output['resource_id']]['kind']
        outputs.append(_slot(entries, _chance(output['chance']) if adapter == 'gt' else None, first_amount if adapter == 'gt' and kind == 'item' else None))
    try:
        inputs = []
        for slot in process['inputs']:
            entries, kinds, first_amount = [], set(), None
            for choice in slot['choices']:
                if choice['match']['mode'] not in ('exact', 'unified', 'ore_dict', 'wildcard'):
                    if choice.get('resource_id') is None:
                        raise Unsupported('Declared native item has no registered canonical resource anchor')
                    raise Unsupported('Ingredient display predicate/declared alternatives are not mapped')
                amount = choice.get('native_amount', choice['amount'])
                choices, representative = alternatives(choice.get('resource_id'), amount, adapter == 'gt', is_input=True)
                if not entries:
                    first_amount = representative
                entries.extend(choices)
                kinds.add(resources[choice['resource_id']]['kind'])
            probability = _chance(slot.get('consumption_chance')) if adapter == 'gt' else None
            inputs.append(_slot(entries, probability, first_amount if adapter == 'gt' and kinds == {'item'} else None))
    except Unsupported as error:
        # Known outputs bind an unresolved input projection to its reference case.
        error.output_key = _output_key({'outputs': outputs})
        raise
    return _projection(inputs, outputs)


def _output_key(projection):
    def anchor(entry):
        identity = json.loads(entry)[0]
        value = json.loads(identity)
        if value[0] == 'item' and len(value) == 5:
            identity = _native_identity(dict(value[4], Count=1))[0]
        return identity
    return _json(sorted(sorted(anchor(entry) for entry in slot['alternatives']) for slot in projection['outputs']))


def _differences(left, right):
    fields = []
    for name in ('inputs', 'outputs'):
        identities = lambda slots: sorted(sorted(json.loads(entry)[0] for entry in slot['alternatives']) for slot in slots)
        amounts = lambda slots: sorted(_json([slot['alternatives'], slot['real_amount']]) for slot in slots)
        chances = lambda slots: sorted(_json([sorted(json.loads(entry)[0] for entry in slot['alternatives']), slot['chance']]) for slot in slots)
        if identities(left[name]) != identities(right[name]):
            fields.append('alternatives')
            continue
        if amounts(left[name]) != amounts(right[name]):
            fields.append('amounts')
        if chances(left[name]) != chances(right[name]):
            fields.append('chances')
    return sorted(set(fields))


def compare(snapshot, reference, *, example_limit=20, profile='default'):
    started = time.perf_counter()
    phase_started = started
    timings = {}

    def finish_phase(name):
        nonlocal phase_started
        now = time.perf_counter()
        timings[name] = round(now - phase_started, 3)
        phase_started = now

    if type(example_limit) is not int or not 0 <= example_limit <= 1000:
        raise ComparisonError('example_limit must be between 0 and 1000')
    if profile not in ('default', 'forestry_still'):
        raise ComparisonError('profile must be default or forestry_still')
    selected_profile = profile
    still = profile == 'forestry_still'
    snapshot, reference = Path(snapshot), Path(reference)
    manifest = json.loads((snapshot / 'manifest.json').read_text(encoding='utf-8'))
    summary = json.loads((reference / 'summary.json').read_text(encoding='utf-8'))
    if summary.get('profile') == 'handler_inventory':
        raise ComparisonError('Handler inventory contains no recipe comparison views. Use coverage mode')
    if manifest.get('schema_version') != 1 or type(summary.get('schema_version')) is not int or summary['schema_version'] not in ((3,) if still else (1, 2)):
        raise ComparisonError('Profile requires canonical schema 1 and reference schema ' + ('3' if still else '1/2'))
    if still:
        if (summary.get('profile') != 'forestry_still' or summary.get('view_projection') != 'forestry_still_fluid_tanks_v1'
                or summary.get('signature_projection') != 'not_applicable_fluid_tank_profile'
                or summary.get('canonical_files') != manifest['files']
                or summary.get('item_presentation_context') != {'status': 'not_applicable', 'reason': 'fluid_only_profile'}
                or 'handler_item_facts' in summary
                or set(summary.get('files', {})) != {'handlers.jsonl.gz', 'signatures.jsonl.gz', 'handler-views.jsonl.gz'}
                or (reference / 'presentation-context.json').exists()):
            raise ComparisonError('Still reference capability, canonical file binding or item-context scope is invalid')
        selection = summary.get('selection')
        observations = summary.get('tank_observations')
        if (not isinstance(selection, dict) or set(selection) != {'selected_handlers', 'excluded_handlers', 'failure'}
                or any(type(selection.get(name)) is not int or selection[name] < 0 for name in ('selected_handlers', 'excluded_handlers'))
                or (selection['failure'] is not None and (not isinstance(selection['failure'], dict)
                    or not isinstance(selection['failure'].get('reason'), str) or not selection['failure']['reason'].strip()))
                or not isinstance(observations, dict) or set(observations) != {'captured', 'unsupported', 'failed'}
                or any(type(value) is not int or value < 0 for value in observations.values())
                or not isinstance(summary.get('counts'), dict)
                or any(type(value) is not int or value < 0 for value in summary['counts'].values())
                or any(type(summary.get(name)) is not int or summary[name] < 0
                       for name in ('failed_handlers', 'failed_signatures', 'failed_views', 'failed_stacks'))):
            raise ComparisonError('Still selection, observation or failure counters are invalid')
    lossless = summary['schema_version'] == 2
    if lossless and summary.get('handler_item_facts') != HANDLER_ITEM_FACTS:
        raise ComparisonError('Reference handler item-facts capability is missing or unmapped')
    if lossless and (type(summary.get('failed_item_facts')) is not int or summary['failed_item_facts'] < 0):
        raise ComparisonError('Reference failed_item_facts event count is missing or invalid')
    if summary.get('canonical_snapshot_id') != manifest['snapshot_id'] or summary.get('canonical_pack') != manifest['pack']:
        raise ComparisonError('Reference snapshot identity or pack/config cohort does not match')
    mods = {mod['id']: mod for mod in manifest['pack']['mods']}
    for id in (('Forestry', 'NotEnoughItems') if still else ('gregtech', 'NotEnoughItems')):
        mod = mods.get(id, {})
        if (not isinstance(mod.get('version'), str) or not mod['version']
                or not re.fullmatch(r'[0-9a-f]{64}', str(mod.get('sha256', '')))):
            raise ComparisonError(f'Missing current runtime artifact identity for {id}')
    handler_records = list(_records(reference, 'handlers.jsonl.gz', summary['files']))
    handlers = {record['handler_key']: record for record in handler_records}
    if len(handlers) != len(handler_records):
        raise ComparisonError('Duplicate handler_key in reference inventory')
    finish_phase('cohort_and_handlers')

    def validate_reference(record, seen_indexes):
        if record['handler_key'] not in handlers:
            raise ComparisonError('Reference record has an unresolved handler_key')
        if type(record.get('recipe_index')) is not int or record['recipe_index'] < 0:
            raise ComparisonError('Invalid reference recipe_index')
        key = (record['handler_key'], record['recipe_index'])
        if key in seen_indexes:
            raise ComparisonError('Duplicate reference handler/recipe index')
        seen_indexes.add(key)

    signature_indexes = set()
    observed_failures = sum(bool(handler.get('failure')) or handler.get('enumeration_status') == 'failed' for handler in handlers.values())
    if still:
        observed_failures += bool(selection['failure'])
    for signature in _records(reference, 'signatures.jsonl.gz', summary['files']):
        validate_reference(signature, signature_indexes)
        if signature.get('projection') != 'native_recipe_id_api':
            raise ComparisonError('Signature projection label is not the pinned native RecipeId API')
        observed_failures += bool(signature.get('failure'))
    signature_count = len(signature_indexes)
    if still and signature_count:
        raise ComparisonError('Still reference signatures must be empty and explicitly not applicable')
    del signature_indexes
    finish_phase('reference_signatures')
    resources = {record['id']: record for record in _records(snapshot, 'resources.jsonl.gz', manifest['files'])}
    for _ in _records(snapshot, 'groups.jsonl.gz', manifest['files']):
        pass
    if still:
        context = None
        context_report = {'available': False, 'complete': None, 'failure_count': 0,
                          'status': 'not_applicable', 'reason': 'fluid_only_profile'}
    else:
        context, context_report = _presentation_context(reference, summary, manifest, resources)
    if lossless:
        if context is None or context['version'] != 3:
            raise ComparisonError('Lossless handler item facts require independent context schema 3')
        context['handler_item_facts'] = True
    typed_identities = defaultdict(set)
    uncertain_buckets = set()
    for resource in (() if still else resources.values()):
        try:
            identity = _resource_identity(resource, context)
            typed_identities[identity].add(_json([resource['kind'], resource['registry_name'], resource['metadata'], resource['nbt']]))
        except Unsupported:
            if resource['kind'] == 'item':
                uncertain_buckets.add((resource['registry_name'], resource['metadata']))
    for resource in _context_items(context):
        try:
            identity = _resource_identity(resource, context)
            typed_identities[identity].add(_json(['item', resource['registry_name'], resource['metadata'], resource['nbt']]))
        except Unsupported:
            uncertain_buckets.add((resource['registry_name'], resource['metadata']))
    if context is not None and context['version'] >= 2:
        context['uncertain_buckets'] = uncertain_buckets
        context['uncertain_native_identities'] = set()
        for record in context['projections'].values():
            if record['status'] == 'ok' and not _ordinary_item_projection(context, record):
                try:
                    context['uncertain_native_identities'].add(_native_identity(record['native_stack'])[0])
                except Unsupported:
                    pass
    ambiguous = {identity for identity, typed in typed_identities.items() if len(typed) > 1}
    del typed_identities
    finish_phase('canonical_resources_and_groups')
    counts = Counter(matched=0, differences=0, missing_canonical=0, missing_nei=0, unsupported=0, excluded_hidden=0,
                     canonical_records=0, canonical_outside_mapped_profiles=0, reference_handlers=len(handlers), reference_views=0)
    examples = {name: [] for name in ('differences', 'missing_canonical', 'missing_nei', 'unsupported')}
    reasons = Counter()

    def unsupported(reason, detail):
        counts['unsupported'] += 1
        reasons[reason] += 1
        if len(examples['unsupported']) < example_limit:
            examples['unsupported'].append({'reason': reason, **detail})

    profiles, normalized_views = ({STILL_PROFILE} if still else set()), []
    tank_observations = Counter(captured=0, unsupported=0, failed=0)
    unresolved_reference_outputs = set()
    handlers_with_views, view_indexes = set(), set()
    for view in _records(reference, 'handler-views.jsonl.gz', summary['files']):
        validate_reference(view, view_indexes)
        counts['reference_views'] += 1
        handlers_with_views.add(view['handler_key'])
        observed_failures += bool(view.get('failure') or view.get('failures'))
        if still:
            facts = view.get('forestry_still_tanks')
            status = facts.get('status') if isinstance(facts, dict) else None
            if status not in tank_observations:
                raise ComparisonError('Still view has no valid tank observation status')
            tank_observations[status] += 1
            observed_failures += status == 'failed' and not (view.get('failure') or view.get('failures'))
        positions = [] if still else (view.get('ingredients') or []) + (view.get('other_stacks') or []) + ([view['result']] if view.get('result') else [])
        observed_failures += sum(bool(alternative.get('failure')) + (bool(alternative.get('item_facts_failure')) if lossless else 0)
                                 for positioned in positions for alternative in positioned.get('alternatives', []))
        handler = handlers[view['handler_key']]
        profile = None
        try:
            profile = STILL_PROFILE if still else _profile(handler, view, context)
            profiles.add(profile)
            normalized_views.append(({'handler_key': view['handler_key'], 'recipe_index': view['recipe_index']}, profile,
                                     _still_view_projection(handler, view) if still else _view_projection(view, profile, ambiguous, context)))
        except Unsupported as error:
            unsupported(str(error), {'side': 'nei', 'handler_key': view['handler_key'], 'recipe_index': view['recipe_index']})
            if lossless and profile is not None:
                # Observed output anchors mark uncertainty, never expected alternatives or a successful match.
                try:
                    outputs = view['other_stacks'] if profile[1] == 'gt' else [view['result']] if view.get('result') else []
                    anchors = [[_native_identity(alternative.get('native_stack'))[0] for alternative in value['alternatives']] for value in outputs]
                    if anchors and all(anchors):
                        unresolved_reference_outputs.add((profile, _json(sorted(sorted(slot) for slot in anchors))))
                except (Unsupported, KeyError, TypeError):
                    pass
    for handler in handlers.values():
        if handler['handler_key'] not in handlers_with_views:
            unsupported('Handler has no captured views. Its recipe coverage is unverified', {'side': 'nei', 'handler_key': handler['handler_key'],
                        'enumeration_status': handler['enumeration_status'], 'recipe_count': handler.get('recipe_count')})
    if summary.get('counts') != {'handlers': len(handlers), 'signatures': signature_count, 'handler_views': counts['reference_views']}:
        raise ComparisonError('Reference summary counts do not match the streams')
    if still and observations != dict(tank_observations):
        raise ComparisonError('Still tank observation counters do not match the views')
    reference_complete = summary.get('complete') is True
    if still:
        reference_complete = (reference_complete and selection['selected_handlers'] == 1 and selection['failure'] is None
                              and len(handlers) == 1 and counts['reference_views'] > 0 and counts['unsupported'] == 0
                              and tank_observations['captured'] == counts['reference_views'] and not observed_failures)
        if len(handlers) == 1:
            handler = next(iter(handlers.values()))
            reference_complete = (reference_complete and handler.get('enumeration_status') == 'ok'
                                  and type(handler.get('recipe_count')) is int and handler['recipe_count'] == counts['reference_views']
                                  and {index for key, index in view_indexes} == set(range(counts['reference_views'])))
    del view_indexes
    finish_phase('reference_views_projection')
    catalog = defaultdict(dict)
    output_index = defaultdict(set)
    unresolved_outputs = defaultdict(list)
    unresolved_anchors = defaultdict(list)
    for process in _records(snapshot, 'processes.jsonl.gz', manifest['files']):
        counts['canonical_records'] += 1
        applicable = [profile for profile in profiles if profile[0] == process['family']]
        if not applicable:
            counts['canonical_outside_mapped_profiles'] += 1
            continue
        if not still and process.get('conditions', {}).get('hidden') is True:
            counts['excluded_hidden'] += 1
            continue
        for profile in applicable:
            try:
                projection = _still_canonical_projection(process, resources) if still else _canonical_projection(process, profile, resources, ambiguous, context)
                key = _json(projection)
                catalog[profile].setdefault(key, {'projection': projection, 'process_ids': []})['process_ids'].append(process['id'])
                output_index[(profile, _output_key(projection))].add(key)
            except Unsupported as error:
                unsupported(str(error), {'side': 'canonical', 'process_id': process['id'], 'family': process['family']})
                unresolved = {'process_id': process['id'], 'reason': str(error)}
                if hasattr(error, 'output_key'):
                    unresolved_outputs[(profile, error.output_key)].append(unresolved)
                elif not still:
                    try:
                        anchors = {_resource_identity(resources[output['resource_id']], context) for output in process['outputs']}
                        if anchors and not anchors.intersection(ambiguous) and all(json.loads(identity)[2] != 32767 for identity in anchors):
                            unresolved['anchors'] = anchors
                            for identity in anchors:
                                unresolved_anchors[(profile, identity)].append(unresolved)
                    except (Unsupported, KeyError):
                        pass
    finish_phase('canonical_recipe_projection')
    seen, uncertain = set(), set()
    for view, profile, projection in normalized_views:
        exact = _json(projection)
        detail = {'handler_key': view['handler_key'], 'recipe_index': view['recipe_index'], 'family': profile[0]}
        if exact in catalog[profile]:
            counts['matched'] += 1
            seen.add((profile, exact))
            continue
        output_key = _output_key(projection)
        candidates = output_index.get((profile, output_key), set())
        unresolved = list(unresolved_outputs.get((profile, output_key), []))
        output_identities = {json.loads(entry)[0] for slot in projection['outputs'] for entry in slot['alternatives']}
        # Direct canonical output anchors only identify unresolved boundaries.
        # They never establish expected alternatives or a successful match.
        unresolved.extend(item for identity in output_identities for item in unresolved_anchors.get((profile, identity), [])
                          if item['anchors'] <= output_identities)
        if unresolved:
            unsupported('Canonical presentation dependencies are unresolved: ' + ' | '.join(sorted({item['reason'] for item in unresolved})),
                        {'side': 'nei', **detail, 'canonical_process_ids': sorted({item['process_id'] for item in unresolved})[:example_limit]})
            uncertain.update((profile, key) for key in candidates)
        elif len(candidates) == 1:
            key = next(iter(candidates))
            candidate = catalog[profile][key]
            counts['differences'] += 1
            seen.add((profile, key))
            if len(examples['differences']) < example_limit:
                examples['differences'].append({**detail, 'process_ids': candidate['process_ids'][:example_limit],
                    'fields': _differences(candidate['projection'], projection), 'canonical': candidate['projection'], 'nei': projection})
        elif candidates:
            unsupported('Ambiguous recipe identity: multiple canonical candidates share displayed output identities', detail)
            uncertain.update((profile, key) for key in candidates)
        else:
            counts['missing_canonical'] += 1
            if len(examples['missing_canonical']) < example_limit:
                examples['missing_canonical'].append({**detail, 'nei': projection})
    accounted = seen | uncertain
    for profile, records in catalog.items():
        for key, candidate in records.items():
            if (profile, key) not in accounted:
                if (profile, _output_key(candidate['projection'])) in unresolved_reference_outputs:
                    unsupported('A captured reference view with these outputs has unresolved item facts or writer semantics',
                                {'side': 'canonical', 'family': profile[0], 'process_ids': candidate['process_ids'][:example_limit]})
                    continue
                counts['missing_nei'] += 1
                if len(examples['missing_nei']) < example_limit:
                    examples['missing_nei'].append({'family': profile[0], 'process_ids': candidate['process_ids'][:example_limit], 'canonical': candidate['projection'],
                        'reason': 'Not displayed by captured mapped handlers. Category enable/merge settings may limit NEI presentation'})
    finish_phase('semantic_matching')
    # Verify the remaining canonical streams too, without inventing recipe semantics for them.
    for filename in ('sources.jsonl.gz', 'environments.jsonl.gz', 'coverage.jsonl.gz'):
        for _ in _records(snapshot, filename, manifest['files']):
            pass
    failure_fields = ('failed_handlers', 'failed_signatures', 'failed_views', 'failed_stacks') + (('failed_item_facts',) if lossless else ())
    capture_failures = max(observed_failures, sum(summary.get(name, 0) for name in failure_fields))
    finish_phase('remaining_stream_validation')
    timings['total'] = round(time.perf_counter() - started, 3)
    report = {'schema_version': 1, 'canonical_snapshot_id': manifest['snapshot_id'], 'scope': STILL_SOURCE_SCOPE if still else SOURCE_SCOPE, 'counts': dict(counts),
            'unsupported_reasons': dict(reasons), 'examples': examples, 'example_limit': example_limit,
            'reference_complete': reference_complete and (not still or (counts['unsupported'] == 0 and capture_failures == 0)), 'capture_failures': capture_failures,
            'presentation_context': context_report,
            'handler_item_facts': summary.get('handler_item_facts') if lossless else None,
            'capture_failure_unit': 'events, not distinct affected recipes',
            'mapped_profiles': [list(profile) for profile in sorted(profiles)], 'ambiguous_resource_projections': len(ambiguous),
            'ambiguous_canonical_candidates': len(uncertain - seen),
            'timings_seconds': timings,
            'native_signatures': {'records': signature_count, 'comparison_to_canonical': False, 'scope': 'Capture integrity and native API projection label only'},
            'limitations': ['No pack-wide equivalence claim', 'Display agreement does not prove execution, yields or native machine predicates',
                            'Exact typed ordinary item facts and native projections compared' if lossless else 'NBTJson is not injective. Typed NBT agreement is not proven',
                            'Fluid NBT and custom writer semantics remain unverified', 'Generic handler chances are not production probability',
                            'Unmapped handlers, recipe maps, frontends and crafting layouts remain unverified',
                            'Hidden GT recipes excluded. Disabled/fake recipes are retained for display comparison',
                            'Furnace auxiliary fuel is not an output. Fuel, time, EU and XP are unverified',
                            'Counts compare unique canonical presentation projections, not duplicate registration multiplicities']}
    if still:
        report['profile'] = selected_profile
        report['native_signatures']['scope'] = 'Not applicable to the fluid-tank profile. The signatures stream must be empty'
        view_occurrences = defaultdict(list)
        for view, _, projection in normalized_views:
            view_occurrences[_json(projection)].append(view)
        occurrences = [{'projection': json.loads(key), 'canonical_process_ids': catalog[STILL_PROFILE].get(key, {}).get('process_ids', []),
                        'nei_views': view_occurrences.get(key, [])}
                       for key in dict.fromkeys([*catalog[STILL_PROFILE], *view_occurrences])]
        report['duplicate_occurrences'] = {'canonical': sum(len(value['process_ids']) - 1 for value in catalog[STILL_PROFILE].values()),
                                           'nei': sum(len(views) - 1 for views in view_occurrences.values())}
        report['projection_occurrences'] = occurrences
        report['catalog_occurrence_counts_equal'] = (counts['unsupported'] == 0 and counts['differences'] == 0
            and counts['missing_canonical'] == 0 and counts['missing_nei'] == 0
            and report['reference_complete']
            and all(len(candidate['process_ids']) == len(view_occurrences[key]) for key, candidate in catalog[STILL_PROFILE].items()))
        report['limitations'] = ['Only source-verified Still per-unit fluid templates are compared, including exact typed NBT and tank order',
                                'Template agreement does not prove batch yield, accepted output, execution, matching, timing or energy',
                                'Unique projection equality does not prove catalog occurrence equality. Occurrences are reported separately',
                                'No authority or equivalence claim for GT maps or other NEI handlers']
    return report


INVENTORY_ROSTERS = ('craftinghandlers', 'serialCraftingHandlers', 'usagehandlers', 'serialUsageHandlers')
# Exact source-verified handler classes, never inherited or substring matches.
INVENTORY_BINDINGS = {
    'codechicken.nei.recipe.ShapedRecipeHandler': ('NotEnoughItems', 'minecraft:crafting', 'minecraft.crafting', 'CraftingManager.getRecipeList, shaped declarations'),
    'codechicken.nei.recipe.ShapelessRecipeHandler': ('NotEnoughItems', 'minecraft:crafting', 'minecraft.crafting', 'CraftingManager.getRecipeList, shapeless declarations'),
    FURNACE_HANDLER: ('NotEnoughItems', 'minecraft:smelting', 'minecraft.smelting', 'FurnaceRecipes.smelting().getSmeltingList'),
    'fox.spiteful.avaritia.compat.nei.ExtremeShapedRecipeHandler': ('Avaritia', 'avaritia:extreme_crafting', 'avaritia.extreme_crafting', 'ExtremeCraftingManager.getRecipeList, shaped subset'),
    'fox.spiteful.avaritia.compat.nei.ExtremeShapelessRecipeHandler': ('Avaritia', 'avaritia:extreme_crafting', 'avaritia.extreme_crafting', 'ExtremeCraftingManager.getRecipeList, shapeless subset'),
    'vazkii.botania.client.integration.nei.recipe.RecipeHandlerManaPool': ('Botania', 'botania:mana_infusion', 'botania:mana_infusion', 'BotaniaAPI.manaInfusionRecipes'),
    'vazkii.botania.client.integration.nei.recipe.RecipeHandlerRunicAltar': ('Botania', 'botania:runic_altar', 'botania:runic_altar', 'BotaniaAPI.runeAltarRecipes'),
    'vazkii.botania.client.integration.nei.recipe.RecipeHandlerPetalApothecary': ('Botania', 'botania:petal_apothecary', 'botania:petal_apothecary', 'BotaniaAPI.petalRecipes, seed/water accounting unresolved'),
    'forestry.factory.recipes.nei.NEIHandlerCentrifuge': ('Forestry', 'forestry:centrifuge', 'forestry:centrifuge', 'RecipeManagers.centrifugeManager.recipes'),
    'forestry.factory.recipes.nei.NEIHandlerSqueezer': ('Forestry', 'forestry:squeezer', 'forestry:squeezer', 'RecipeManagers.squeezerManager.recipes, additional container recipe views unbound'),
    'forestry.factory.recipes.nei.NEIHandlerCarpenter': ('Forestry', 'forestry:carpenter', 'forestry:carpenter', 'RecipeManagers.carpenterManager.recipes'),
    STILL_HANDLER: ('Forestry', 'forestry:still', 'forestry:still', 'RecipeManagers.stillManager.recipes'),
    'crazypants.enderio.nei.SagMillRecipeHandler': ('EnderIO', 'enderio:sag_mill', 'enderio:sag_mill', 'CrusherRecipeManager.getRecipes, no-ball baseline only'),
    'crazypants.enderio.nei.AlloySmelterRecipeHandler': ('EnderIO', 'enderio:alloy_smelter', 'enderio:alloy_smelter', 'AlloyRecipeManager.getRecipes, vanilla smelting helper unbound'),
}
INVENTORY_PARTIAL = {
    'forestry.factory.recipes.nei.NEIHandlerSqueezer': ('forestry.other_factories', 'SqueezerRecipeManager.containerRecipes views are outside the static Squeezer capture'),
    'crazypants.enderio.nei.SagMillRecipeHandler': ('enderio.grinding_ball_variants', 'Grinding ball auxiliary views and modifier variants are outside the no-ball capture'),
    'crazypants.enderio.nei.AlloySmelterRecipeHandler': ('enderio.alloy_vanilla_smelting', 'Handler unions configured alloy recipes with the unbound vanilla smelting helper'),
}
INVENTORY_OTHER_SOURCES = {
    'codechicken.nei.recipe.InformationHandler': ('NotEnoughItems', 'informational', None, 'Information pages, not material recipe declarations'),
    'codechicken.nei.recipe.ProfilerRecipeHandler': ('NotEnoughItems', 'informational', None, 'NEI profiling instrumentation'),
    'vazkii.botania.client.integration.nei.recipe.RecipeHandlerLexicaBotania': ('Botania', 'informational', None, 'BotaniaAPI.getAllEntries/getDisplayedRecipes information pages'),
}
NATIVE_CATALOGS = {
    'fox.spiteful.avaritia.compat.nei.CompressionHandler': ('Avaritia', 'avaritia:compressor', 'CompressorManager.getRecipes'),
    'vazkii.botania.client.integration.nei.recipe.RecipeHandlerElvenTrade': ('Botania', 'botania:elven_trade', 'BotaniaAPI.elvenTradeRecipes'),
    'vazkii.botania.client.integration.nei.recipe.RecipeHandlerBrewery': ('Botania', 'botania:brewery', 'BotaniaAPI.brewRecipes'),
    'vazkii.botania.client.integration.nei.recipe.RecipeHandlerPureDaisy': ('Botania', 'botania:pure_daisy', 'BotaniaAPI.pureDaisyRecipes'),
    'forestry.factory.recipes.nei.NEIHandlerFabricator': ('Forestry', 'forestry:fabricator', 'RecipeManagers.fabricatorManager.recipes'),
    'forestry.factory.recipes.nei.NEIHandlerFermenter': ('Forestry', 'forestry:fermenter', 'RecipeManagers.fermenterManager.recipes'),
    'forestry.factory.recipes.nei.NEIHandlerMoistener': ('Forestry', 'forestry:moistener', 'RecipeManagers.moistenerManager.recipes'),
    'crazypants.enderio.nei.VatRecipeHandler': ('EnderIO', 'enderio:vat', 'VatRecipeManager.getRecipes'),
    'crazypants.enderio.nei.EnchanterRecipeHandler': ('EnderIO', 'enderio:enchanter', 'EnchanterRecipeManager.getRecipes'),
    'crazypants.enderio.nei.SliceAndSpliceRecipeHandler': ('EnderIO', 'enderio:slice_and_splice', 'SliceAndSpliceRecipeManager.getRecipes'),
    'crazypants.enderio.nei.SoulBinderRecipeHandler': ('EnderIO', 'enderio:soul_binder', 'MachineRecipeRegistry.getRecipesForMachine'),
}


# Compare native counts with their own stream. One registry entry can generate many views.
NATIVE_VIEW_SOURCES = {
    'de.katzenpapst.amunra.nei.recipehandler.ARNasaWorkbenchShuttle': ('amunra:shuttle', 'RecipeHelper.getAllRecipesFor(shuttleItem)'),
    'tconstruct.plugins.nei.RecipeHandlerCastingTable': ('tconstruct:casting_table', 'Table casting recipes'),
    'tconstruct.plugins.nei.RecipeHandlerCastingBasin': ('tconstruct:casting_basin', 'Basin casting recipes'),
    'net.bdew.gendustry.nei.SamplerHandler': ('gendustry:sampler', 'GeneticsCache.geneSamples'),
    'net.bdew.gendustry.nei.ExtractorHandler': ('gendustry:extractor', 'LiquidDNASources.values'),
    'net.bdew.gendustry.nei.MutatronHandler': ('gendustry:mutatron', 'Forestry mutations and Mutatron overrides'),
    'appeng.integration.modules.NEIHelpers.NEIFacadeRecipeHandler': ('appliedenergistics2:facade', 'Registered FacadeRecipe'),
    'com.gtnewhorizons.aspectrecipeindex.nei.AlchemyRecipeHandler': ('thaumcraft:crucible', 'CrucibleRecipe'),
    'com.gtnewhorizons.aspectrecipeindex.nei.InfusionRecipeHandler': ('thaumcraft:infusion', 'InfusionRecipe'),
    'com.gtnewhorizons.aspectrecipeindex.nei.arcaneworkbench.ShapedArcaneRecipeHandler':
        ('thaumcraft:arcane_shaped', 'ShapedArcaneRecipe'),
    'com.gtnewhorizons.aspectrecipeindex.nei.arcaneworkbench.ShapelessArcaneRecipeHandler':
        ('thaumcraft:arcane_shapeless', 'ShapelessArcaneRecipe'),
}


def _catalog_profiles():
    profiles = dict(NATIVE_CATALOGS)
    path = Path(__file__).resolve().parents[1] / 'exporter/src/main/resources/nei-catalogs.txt'
    for line in path.read_text(encoding='utf-8').splitlines():
        if line.startswith('#'):
            continue
        name, owner, mode, evidence = line.split(';')
        if name in profiles or name in INVENTORY_BINDINGS or mode not in {
                'views', 'informational', 'out_of_scope', 'minecraft:crafting', 'gtnhintergalactic:space_pumping'}:
            raise ComparisonError(f'Invalid or duplicate catalog profile: {name}')
        profiles[name] = (owner, mode, evidence)
    return profiles


def _catalog_capture(row, profile, manifest, families, domains):
    name = row['native_class']
    owner, mode, proof = profile
    mod = _inventory_owner(row, owner, manifest)
    if not mod:
        return {'status': 'unresolved', 'sources': [], 'reason': 'Handler owner or artifact not verified'}
    capture = {'status': mode, 'sources': [], 'reason': proof,
               'profile': {'owner': owner, 'sha256': mod['sha256'], 'version': mod['version'], 'class': name}}
    if mode in ('informational', 'out_of_scope'):
        return capture
    views = mode == 'views'
    if views:
        proof = f'{name} all-recipes display, including only fields exposed by the handler'
    if name in NATIVE_CATALOGS:
        capture['profile'] = _inventory_profile(owner, name, manifest)
    sources = [('nei:' + name if views else mode, proof)]
    if mode == 'forestry:fabricator':
        sources.append(('forestry:fabricator_smelting', 'RecipeManagers.fabricatorSmeltingManager.recipes'))
    if views and name in NATIVE_VIEW_SOURCES:
        native = NATIVE_VIEW_SOURCES[name]
        if native[0] in domains or native[0] in families:
            sources.append(native)
    for family, evidence in sources:
        display = family.startswith('nei:')
        domain = family if views or name in NATIVE_CATALOGS else family.replace(':', '.')
        coverage = domains.get(domain, [])
        stats = families.get(family)
        count = stats['canonical_records'] if stats else 0
        if not coverage:
            capture.update(status='adapter_missing', reason=evidence + ' has no capture in this snapshot')
            continue
        status = 'display_only' if display else 'covered_declarations'
        if len(coverage) != 1 or coverage[0]['status'] not in ('complete', 'partial') or coverage[0]['records'] != count:
            status = 'capture_error'
        elif display:
            details = coverage[0].get('details', {})
            if 'native_source' in details:
                capture['native_observation'] = details['native_source']
            if details.get('handler') != name or details.get('display_count') != count or details.get('failures') != []:
                status = 'capture_error'
            elif not count:
                status = 'empty_display'
        elif not count:
            if coverage[0].get('details', {}).get('source_status') == 'unavailable':
                status = 'source_unavailable'
                proof = coverage[0].get('reason', 'Native source unavailable')
            else:
                status = 'empty_native'
                proof = 'No native declarations captured. This does not establish an empty registry'
        if stats:
            stats['handler_registration_keys'].append(row['registration_key'])
        capture['sources'].append({'family': family, 'domain': domain, 'canonical_records': count,
            'coverage': coverage, 'mapping_proof': evidence, 'capture_status': status})
        if views and not display and status == 'covered_declarations':
            status = 'partially_covered_declarations'
            proof = evidence + ' and independent NEI views. No one-to-one mapping or execution is implied'
        if capture['status'] not in ('adapter_missing', 'capture_error'):
            capture.update(status=status, reason=evidence if status == 'capture_error' else proof)
    return capture


INVENTORY_SOURCE_REVISIONS = {
    'NotEnoughItems': ('NotEnoughItems', '897a22ad17509f3ae36ed2d5fdd61dbf94613b7f'),
    'gregtech': ('GT5-Unofficial', 'a74eaa4642f6097d7703650a1aa695d9983b8d47'),
    'Avaritia': ('Avaritia', 'f02c7bfe69b4eff4c0187b4808d5cc581f22c1e9'),
    'Botania': ('Botania', '8c5c51e6fa892b2c8e45b0b9890e88194f2cf10c'),
    'Forestry': ('ForestryMC', '4b310d407f9881b64567b405ef2cabebc46c4b44'),
    'EnderIO': ('EnderIO', '87e5a32b89b6585af6f38e4a73ad29a055984f88'),
}


def _inventory_profile(owner, native_class, manifest):
    repository, revision = INVENTORY_SOURCE_REVISIONS[owner]
    mod = next(mod for mod in manifest['pack']['mods'] if mod['id'] == owner)
    version, checksum = mod.get('version'), mod['sha256']
    return {'owner': owner, 'version': version, 'sha256': checksum, 'source_revision': revision,
        'source_reference_scope': 'historical_api_contract_not_current_artifact_equivalence',
        'handler_source': f'https://github.com/GTNewHorizons/{repository}/blob/{revision}/src/main/java/' + native_class.replace('.', '/') + '.java'}


def _inventory_owner(row, id, manifest, *, declaring_class=None):
    for entry in row['hierarchy']:
        evidence = entry['source']
        if entry['class'] != (declaring_class or row['native_class']) or evidence['status'] != 'jar':
            continue
        if evidence.get('basis') != 'unique_class_resource':
            continue
        for mod in evidence['owner_candidates']:
            if (mod['id'] == id and mod in manifest['pack']['mods']
                    and isinstance(mod.get('sha256'), str)
                    and evidence.get('sha256') == mod['sha256']):
                return mod
    return None


def _pack_digest(pack):
    # Gson's compact JSON preserves object order and escapes the JavaScript line separators.
    encoded = json.dumps(pack, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(encoded.replace('\u2028', '\\u2028').replace('\u2029', '\\u2029').encode('utf-8')).hexdigest()


def _inventory_rows(reference, summary, manifest):
    if (not isinstance(summary, dict) or type(summary.get('schema_version')) is not int or summary['schema_version'] != 1
            or summary.get('profile') != 'handler_inventory'):
        raise ComparisonError('Coverage requires handler_inventory schema 1')
    if (summary.get('canonical_snapshot_id') != manifest['snapshot_id']
            or summary.get('canonical_pack') != manifest['pack']
            or summary.get('canonical_pack_sha256') != _pack_digest(manifest['pack'])
            or summary.get('canonical_files') != manifest['files']):
        raise ComparisonError('Inventory snapshot, pack checksum or canonical file binding does not match')
    if (summary.get('signature_projection') != 'not_applicable'
            or summary.get('view_projection') != 'not_applicable'
            or summary.get('item_presentation_context') != {'status': 'not_applicable', 'reason': 'inventory_only'}
            or set(summary.get('files', {})) != {'handlers.jsonl.gz', 'signatures.jsonl.gz', 'handler-views.jsonl.gz'}):
        raise ComparisonError('Invalid inventory-only capability or stream declaration')
    for name in ('signatures.jsonl.gz', 'handler-views.jsonl.gz'):
        if list(_records(reference, name, summary['files'])):
            raise ComparisonError('Inventory-only recipe streams must be empty')
    rows = list(_records(reference, 'handlers.jsonl.gz', summary['files']))
    rosters = summary.get('rosters')
    if (not isinstance(rosters, dict) or any(type(rosters.get(key)) is not int or rosters[key] < 0
            for key in INVENTORY_ROSTERS)
            or any(type(rosters.get(key)) is not bool for key in ('stable', 'references_unchanged'))
            or type(summary.get('complete')) is not bool
            or type(summary.get('failed_handlers')) is not int or summary['failed_handlers'] < 0):
        raise ComparisonError('Invalid roster completeness or count declarations')
    if (summary.get('counts') != {'handlers': len(rows), 'signatures': 0, 'handler_views': 0}
            or any(type(value) is not int for value in summary['counts'].values())):
        raise ComparisonError('Inventory stream counts do not match')
    if sum(rosters[key] for key in INVENTORY_ROSTERS) != len(rows):
        raise ComparisonError('Roster registration counts do not match')
    order = (key for key in INVENTORY_ROSTERS for _ in range(rosters[key]))
    local, instances, census = Counter(), {}, Counter()
    failures = 0
    for index, row in enumerate(rows):
        registration = row.get('registration')
        if (registration != next(order)
                or type(row.get('global_index')) is not int or row['global_index'] != index
                or row.get('registration_key') != f'h{index}'
                or type(row.get('registration_index')) is not int or row['registration_index'] != local[registration]
                or (row.get('object_key') is not None and (not isinstance(row['object_key'], str)
                    or not re.fullmatch(r'o[0-9]+', row['object_key'])))
                or not isinstance(row.get('failures'), list)
                or not isinstance(row.get('hierarchy'), list) or not isinstance(row.get('interfaces'), list)
                or (row.get('native_class') is not None and not isinstance(row['native_class'], str))):
            raise ComparisonError('Invalid inventory registration occurrence')
        local[registration] += 1
        first = instances.get(row['object_key']) if row['object_key'] is not None else None
        if row.get('same_instance_as') != first:
            raise ComparisonError('Inventory instance alias does not point to its first registration')
        if row['object_key'] is not None:
            if first is None and row['object_key'] != f'o{len(instances)}':
                raise ComparisonError('Inventory object keys do not follow first-observed identity order')
            instances.setdefault(row['object_key'], row['registration_key'])
        elif row['native_class'] is not None or not row['failures']:
            raise ComparisonError('Null retained handlers need explicit failure evidence')
        source = row.get('native_source')
        if (not isinstance(source, dict) or source.get('status') not in ('mapped', 'unresolved', 'unsupported_profile', 'failed')
                or not isinstance(source.get('source_ids'), list) or not isinstance(source.get('map_registry_keys'), list)):
            raise ComparisonError('Invalid native source inspection')
        census[source['status']] += 1
        failures += bool(row['failures'])
        for entry in row['hierarchy']:
            evidence = entry.get('source')
            if (not isinstance(entry.get('class'), str) or not isinstance(evidence, dict)
                    or evidence.get('status') not in ('jar', 'directory', 'unavailable', 'failed')
                    or not isinstance(evidence.get('owner_candidates'), list)):
                raise ComparisonError('Invalid class source evidence')
            if evidence['status'] == 'jar' and not re.fullmatch(r'[0-9a-f]{64}', str(evidence.get('sha256', ''))):
                raise ComparisonError('Class JAR evidence has no valid checksum')
            if any(owner not in manifest['pack']['mods'] or owner.get('sha256') != evidence.get('sha256')
                   for owner in evidence['owner_candidates']):
                raise ComparisonError('Class owner evidence does not match the canonical pack')
    if any(local[key] != rosters[key] for key in INVENTORY_ROSTERS):
        raise ComparisonError('Roster registration counts do not match')
    if (summary.get('source_census') != {key: census[key] for key in ('mapped', 'unresolved', 'unsupported_profile', 'failed')}
            or any(type(value) is not int for value in summary['source_census'].values())
            or summary['failed_handlers'] != failures):
        raise ComparisonError('Inventory source/failure census does not match')
    class_counts = dict(Counter(row['native_class'] for row in rows if row['native_class'] is not None))
    if (summary.get('class_counts') != class_counts or not isinstance(summary.get('native_files'), list)
            or any(type(value) is not int for value in summary['class_counts'].values())):
        raise ComparisonError('Inventory class/source census does not match')
    authority = summary.get('authority')
    if (not isinstance(authority, dict) or authority.get('status') not in ('verified', 'unsupported', 'failed')
            or not isinstance(authority.get('failures'), list)):
        raise ComparisonError('Invalid inventory authority')
    mods = {mod['id']: mod for mod in manifest['pack']['mods']}
    if len(mods) != len(manifest['pack']['mods']):
        raise ComparisonError('Canonical pack has duplicate mod IDs')
    for key, id in (('nei', 'NotEnoughItems'), ('gt', 'gregtech')):
        verified = authority.get(key + '_artifact_verified')
        if type(verified) is not bool:
            raise ComparisonError('Inventory component artifact verification is missing')
        if authority.get(key) is not None and authority[key] != mods.get(id):
            raise ComparisonError('Inventory component identity does not match its canonical mod')
        if verified:
            mod = mods.get(id, {})
            if authority.get(key) != mod or not re.fullmatch(r'[0-9a-f]{64}', str(mod.get('sha256', ''))):
                raise ComparisonError('Unverified runtime claiming verified inventory authority')
            if not any(isinstance(item, dict) and item.get('status') == 'jar'
                       and item.get('sha256') == mod['sha256'] for item in summary['native_files']):
                raise ComparisonError('Verified inventory component has no captured JAR evidence')
    if (authority['status'] == 'verified') != authority['nei_artifact_verified']:
        raise ComparisonError('Inventory authority disagrees with its NEI artifact evidence')
    if summary['complete'] and (failures or not rosters['stable'] or not rosters['references_unchanged']
                               or not authority['nei_artifact_verified']):
        raise ComparisonError('Inventory claims complete despite failed or unstable collection')
    return rows


def inventory_coverage(snapshot, inventory):
    """Bind all retained NEI registration occurrences to canonical source evidence."""
    try:
        return _inventory_coverage(snapshot, inventory)
    except ComparisonError:
        raise
    except (OSError, ValueError, KeyError, TypeError, EOFError) as error:
        raise ComparisonError(f'Invalid inventory or canonical artifact: {error}') from error


RECIPE_GROUP_LIMIT = 512
RECIPE_SAMPLE_LIMIT = 3


def _family_stats(family):
    return {'family': family, 'canonical_records': 0,
        'captured_executability': {'true': 0, 'false': 0, 'unknown': 0},
        'native_flags': {key: {'true': 0, 'false': 0, 'unknown': 0} for key in ('enabled', 'fake', 'hidden')},
        'unresolved_inputs': 0, 'unresolved_outputs': 0, 'handler_registration_keys': [],
        'recipe_groups': {}, 'ungrouped_records': 0}


def _input_cause(record, status, decision):
    conditions = record['conditions']
    if status == 'unresolved':
        if conditions.get('custom_inventory_validator') == 'native_unknown':
            return 'custom_inventory_validator'
        if conditions.get('native_input_correlation') == 'uninterpreted':
            return 'keeping_nbt' if conditions.get('keeping_nbt') else 'native_input_correlation'
        if record['family'] == 'minecraft:crafting' and decision == 'unsupported_native_class':
            return decision
        matching = conditions.get('input_matching')
        if isinstance(matching, str) and matching.endswith('_unresolved'):
            return matching
        if 'native_inputs' in conditions:
            return conditions.get('material_projection', 'native_declaration_only')
    elif status not in (None, 'resolved_static'):
        return status
    if 'unknown_ingredient' in conditions:
        return 'unknown_ingredient'
    if any(choice['match']['mode'] == 'native_unknown' for slot in record['inputs'] for choice in slot['choices']):
        return 'native_unknown_match'
    return status if status == 'unresolved' else None


def _output_cause(record, status, decision):
    if status in (None, 'resolved_static'):
        return None
    if status != 'unresolved':
        return status
    if decision:
        return decision
    conditions = record['conditions']
    if conditions.get('unresolved_products'):
        return 'unresolved_products'
    if conditions.get('output_quantity_scope'):
        return conditions['output_quantity_scope']
    if not record['outputs']:
        return 'no_canonical_output'
    if 'native_inputs' in conditions:
        return 'native_declaration_only'
    if any(item.get('native_output_semantics') == 'declared_getter_template' for item in record['outputs']):
        return 'declared_getter_template'
    return status


def _eligibility_cause(record, input_cause, output_cause):
    conditions = record['conditions']
    if conditions.get('fake') is True:
        return 'fake'
    if conditions.get('enabled') is False:
        return 'disabled'
    if record['executable'] is False:
        return 'executable_false'
    projection = native_projection_issue(record)
    if projection:
        return projection['native_model']
    if input_cause and output_cause:
        return 'unresolved_inputs_and_output'
    if input_cause or output_cause:
        return 'unresolved_inputs' if input_cause else 'unresolved_output'
    if record['executable'] is not True:
        return conditions.get('native_precedence') or conditions.get('machine_behavior') or 'unknown_executability'
    return None


def _recipe_evidence(record):
    """Keep captured decisions separate from interpretation of accounting eligibility."""
    conditions, provenance = record['conditions'], record['provenance']
    display = record['family'].startswith('nei:') or conditions.get('scope') == 'nei_display_only'
    native_class = conditions.get('native_class') or provenance.get('recipe_class') or provenance.get('native_class')
    inputs, output = conditions.get('dynamic_inputs'), conditions.get('dynamic_output')
    if display:
        input_cause = output_cause = eligibility = 'nei_display_only'
    else:
        evidence = conditions.get('native_output_evidence')
        decision = evidence.get('reason') if isinstance(evidence, dict) else None
        input_cause = _input_cause(record, inputs, decision)
        output_cause = _output_cause(record, output, decision)
        eligibility = _eligibility_cause(record, input_cause, output_cause)
    return {'source_kind': 'nei_display' if display else 'native_declaration', 'native_class': native_class,
        'executable': record['executable'], 'dynamic_inputs': inputs, 'dynamic_output': output,
        'input_cause': input_cause, 'output_cause': output_cause, 'eligibility_cause': eligibility}


def _count_recipe(stats, record):
    def count_flag(counts, value):
        counts['true' if value is True else 'false' if value is False else 'unknown'] += 1

    stats['canonical_records'] += 1
    count_flag(stats['captured_executability'], record['executable'])
    for key, counts in stats['native_flags'].items():
        count_flag(counts, record['conditions'].get(key))
    evidence = _recipe_evidence(record)
    stats['unresolved_inputs'] += evidence['dynamic_inputs'] not in (None, 'resolved_static')
    stats['unresolved_outputs'] += evidence['dynamic_output'] not in (None, 'resolved_static')
    groups = stats['recipe_groups']
    key = tuple(evidence.values())
    if key not in groups:
        if len(groups) >= RECIPE_GROUP_LIMIT:
            stats['ungrouped_records'] += 1
            return
        groups[key] = dict(evidence, records=0, sample_process_ids=[])
    group = groups[key]
    group['records'] += 1
    if len(group['sample_process_ids']) < RECIPE_SAMPLE_LIMIT:
        group['sample_process_ids'].append(record['id'])


def _inventory_coverage(snapshot, inventory):
    snapshot, inventory = Path(snapshot), Path(inventory)
    manifest_bytes = (snapshot / 'manifest.json').read_bytes()
    summary_bytes = (inventory / 'summary.json').read_bytes()
    manifest, summary = json.loads(manifest_bytes), json.loads(summary_bytes)
    filenames = {name + '.jsonl.gz' for name in ('resources', 'groups', 'processes', 'sources', 'environments', 'coverage')}
    if (not isinstance(manifest, dict) or type(manifest.get('schema_version')) is not int or manifest['schema_version'] != 1
            or not isinstance(manifest.get('pack'), dict) or not isinstance(manifest.get('files'), dict)
            or set(manifest['files']) != filenames or not isinstance(manifest.get('snapshot_id'), str)):
        raise ComparisonError('Invalid canonical manifest for coverage inventory')
    rows = _inventory_rows(inventory, summary, manifest)
    profiles = _catalog_profiles()
    families, domains, acquisition = {}, [], Counter()
    for filename in sorted(filenames):
        for record in _records(snapshot, filename, manifest['files']):
            if filename == 'processes.jsonl.gz':
                family = record['family']
                if family not in families:
                    families[family] = _family_stats(family)
                _count_recipe(families[family], record)
            elif filename == 'coverage.jsonl.gz':
                domains.append(record)
            elif filename == 'sources.jsonl.gz':
                acquisition[(record['kind'], record['provenance'].get('owner'), record['status'])] += 1
    by_domain = defaultdict(list)
    gt_domains = {}
    for domain in domains:
        by_domain[domain['domain']].append(domain)
        if domain['domain'].startswith('gregtech.map:'):
            family = 'gregtech:' + domain['domain'][len('gregtech.map:'):]
            gt_domains[family] = domain['domain']
            families.setdefault(family, _family_stats(family))
    family_domains = {binding[1]: binding[2] for binding in INVENTORY_BINDINGS.values()}
    family_domains.update(gt_domains)
    family_domains.update({family: family for _, family, _ in NATIVE_CATALOGS.values()})
    family_domains.update({family: family for family, _ in NATIVE_VIEW_SOURCES.values()})
    family_domains['thaumcraft:infusion_enchantment'] = 'thaumcraft:infusion_enchantment'
    family_domains.update({key: key for key in families if key.startswith('nei:')})
    family_domains['gtnhintergalactic:space_pumping'] = 'gtnhintergalactic.space_pumping'
    family_domains['forestry:fabricator_smelting'] = 'forestry:fabricator_smelting'
    for family, stats in families.items():
        domain = family_domains.get(family)
        stats['coverage'] = by_domain[domain] if domain else []
        stats['recipe_groups'] = sorted(stats['recipe_groups'].values(), key=lambda group: -group['records'])
    counts = Counter()
    result_rows = []
    for original in rows:
        row = dict(original)
        capture = {'status': 'unresolved', 'sources': [], 'reason': 'No exact source-verified handler mapping'}
        source = row['native_source']
        mapped_owner = None
        if (summary['authority']['gt_artifact_verified']
                and source['status'] == 'mapped' and source.get('profile') == 'gt_nei_recipe_map_field_v1'
                and source.get('api') == 'gregtech.nei.GTNEIDefaultHandler.recipeMap'
                and _inventory_owner(row, 'gregtech', manifest, declaring_class=GT_HANDLER)):
            ids, keys = source['source_ids'], source['map_registry_keys']
            if (not keys or any(not isinstance(key, str) or not key for key in keys)
                    or ids != ['gregtech:' + key for key in keys] or len(set(keys)) != len(keys)):
                raise ComparisonError('Mapped GT source identities disagree with native registry keys')
            subclass = row['native_class'] != GT_HANDLER
            capture = {'status': 'associated_declared_map' if subclass else 'covered_declarations', 'sources': [],
                'reason': 'Verified GT base recipeMap field associates the declared source. Subclass behavior remains unknown'
                    if subclass else 'Exact native RecipeMap identity',
                'handler_behavior': 'unresolved_subclass' if subclass else 'verified_base_source'}
            mapped_owner = 'gregtech'
            for family, key in zip(ids, keys):
                domain = 'gregtech.map:' + key
                coverage = by_domain[domain]
                family_stats = families.get(family)
                if family_stats is not None:
                    family_stats['handler_registration_keys'].append(row['registration_key'])
                supported = bool(coverage) and all(item['status'] in ('complete', 'partial') for item in coverage)
                if not supported and not subclass:
                    capture['status'] = 'unresolved'
                capture['sources'].append({'family': family, 'domain': domain,
                    'canonical_records': family_stats['canonical_records'] if family_stats else 0,
                    'coverage': coverage, 'mapping_proof': 'GTNEIDefaultHandler.recipeMap -> RecipeMap.ALL_RECIPE_MAPS keys',
                    'capture_status': 'covered_declarations' if supported else 'unresolved'})
        elif summary['authority']['status'] == 'verified' and row['native_class'] in INVENTORY_BINDINGS:
            owner, family, domain, proof = INVENTORY_BINDINGS[row['native_class']]
            if _inventory_owner(row, owner, manifest):
                mapped_owner = owner
                family_stats, coverage = families.get(family), by_domain[domain]
                if family_stats is not None:
                    family_stats['handler_registration_keys'].append(row['registration_key'])
                supported = bool(coverage) and all(item['status'] in ('complete', 'partial') for item in coverage)
                status = 'covered_declarations' if supported else 'unresolved'
                capture = {'status': status, 'reason': 'Exact handler class and source JAR profile',
                    'sources': [{'family': family, 'domain': domain, 'canonical_records': family_stats['canonical_records'] if family_stats else 0,
                        'coverage': coverage, 'mapping_proof': proof, 'capture_status': status}]}
                if supported and row['native_class'] in INVENTORY_PARTIAL:
                    missing_domain, reason = INVENTORY_PARTIAL[row['native_class']]
                    capture.update(status='partially_covered_declarations', limitations=[{
                        'domain': missing_domain, 'coverage': by_domain[missing_domain], 'reason': reason}])
        elif summary['authority']['status'] == 'verified' and row['native_class'] in profiles:
            capture = _catalog_capture(row, profiles[row['native_class']], manifest, families, by_domain)
        elif summary['authority']['status'] == 'verified' and row['native_class'] in INVENTORY_OTHER_SOURCES:
            owner, status, domain, proof = INVENTORY_OTHER_SOURCES[row['native_class']]
            if _inventory_owner(row, owner, manifest):
                mapped_owner = owner
                capture = {'status': status, 'sources': [], 'reason': proof, 'mapping_proof': proof,
                    'coverage': by_domain[domain] if domain else []}
        if mapped_owner is not None:
            capture['profile'] = _inventory_profile(mapped_owner, GT_HANDLER if mapped_owner == 'gregtech' else row['native_class'], manifest)
        row['capture'] = capture
        row['accounting'] = {'status': 'not_performed',
            'scope': 'No complete recipe ledger or machine-condition validation. Captured flags are separate observations',
            'captured_sources': [{'family': item['family'], 'captured_executability': families[item['family']]['captured_executability'],
                'unresolved_inputs': families[item['family']]['unresolved_inputs'],
                'unresolved_outputs': families[item['family']]['unresolved_outputs'],
                'native_flags': families[item['family']]['native_flags']}
                for item in capture['sources'] if item['family'] in families]}
        row['comparison_verification'] = {'status': 'not_performed', 'reason': 'inventory_only_no_recipe_views'}
        counts[capture['status']] += 1
        result_rows.append(row)
    return {'schema_version': 1, 'report_kind': 'nei_handler_source_coverage',
        'canonical_snapshot_id': manifest['snapshot_id'], 'binding': {'canonical_manifest_sha256': hashlib.sha256(manifest_bytes).hexdigest(),
            'inventory_summary_sha256': hashlib.sha256(summary_bytes).hexdigest(), 'canonical_files': manifest['files'],
            'inventory_files': summary['files'], 'canonical_pack_sha256': summary['canonical_pack_sha256']},
        'inventory_complete': summary['complete'], 'rosters': summary['rosters'], 'authority': summary['authority'],
        'class_counts': summary['class_counts'], 'native_files': summary['native_files'],
        'handlers': result_rows, 'counts': {'registrations': len(rows),
            'distinct_instances': len({row['object_key'] for row in rows if row['object_key'] is not None}),
            'distinct_classes': len({row['native_class'] for row in rows if row['native_class'] is not None}),
            'capture_status': dict(counts)}, 'canonical_sources': {'families': sorted(families.values(), key=lambda value: value['family']),
            'recipe_group_limits': {'groups_per_family': RECIPE_GROUP_LIMIT, 'samples_per_group': RECIPE_SAMPLE_LIMIT},
            'coverage': domains, 'acquisition': [{'kind': key[0], 'owner': key[1], 'status': key[2], 'records': count}
                for key, count in sorted(acquisition.items(), key=lambda item: str(item[0]))]},
        'gaps': [{'registration_key': row['registration_key'], 'status': row['capture']['status'],
                 'reason': row['capture']['reason']} for row in result_rows if row['capture']['status'] not in ('covered_declarations', 'informational', 'out_of_scope')],
        'limitations': ['Every handler row is a registration, not a recipe or missing-recipe count',
            'Recipe groups count canonical records once per family. Unknown evidence does not establish missing recipes',
            'Eligibility causes identify one observed limitation per group. A null cause does not certify execution or accounting validity',
            'Family unresolved totals use dynamic flags. Input causes also include unknown ingredients and native matching',
            'Duplicate registrations share canonical source counts. Do not sum those counts as distinct recipes',
            'Display-only counts do not verify native transactions or all custom-rendered fields', 'Unknown source mappings do not prove missing adapters', 'Inventory-only capture does not verify recipe presentation']}


def inventory_markdown(report):
    """Render every registration and canonical family without an example cap."""
    def cell(value):
        return str(value).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace('|', '\\|').replace('\n', ' ')

    counts = report['counts']
    lines = ['# NEI handler/source coverage', '', 'Snapshot: ' + report['canonical_snapshot_id'], '',
        'Inventory collection complete: ' + ('yes' if report['inventory_complete'] else 'no') + '.',
        f"Observed {counts['registrations']} registrations, {counts['distinct_instances']} distinct objects and "
        f"{counts['distinct_classes']} distinct handler classes.", '',
        'Registrations are not recipes. Accounting validation and recipe comparison were not performed.', '',
        '| Capture status | Registrations | Meaning |', '|---|---|---|']
    for status, label, meaning in (
            ('covered_declarations', 'Captured declarations', 'The native source has captured catalog declarations. This does not prove execution.'),
            ('associated_declared_map', 'Declared map association', 'The verified GT base field identifies a declared map. Subclass behavior remains unknown.'),
            ('partially_covered_declarations', 'Partially captured source', 'Some native source declarations are captured. Additional handler sources or variants remain outside that scope.'),
            ('display_only', 'NEI display', 'Observed recipe views only. Custom fields and execution require native verification.'),
            ('empty_display', 'Empty NEI display', 'The all-recipes query returned no views. A native registry may still exist.'),
            ('empty_native', 'No native declarations', 'The adapter emitted no declarations. See the source observation for registry size.'),
            ('source_unavailable', 'Source unavailable', 'A required native item or registry was unavailable. No declarations were captured.'),
            ('out_of_scope', 'Outside scope', 'Excluded from the recipe catalog for the reason below.'),
            ('capture_error', 'Incomplete capture', 'The source is identified but a read failed or counts disagree.'),
            ('adapter_missing', 'Confirmed adapter gap', 'The exact native source is known and has no capture adapter. This is not a missing-recipe count.'),
            ('informational', 'Informational', 'Source evidence identifies information or instrumentation rather than a material recipe catalog.'),
            ('unresolved', 'Unresolved', 'Source identity, artifact proof or capture binding is insufficient. This does not establish a missing adapter.')):
        lines.append('| ' + ' | '.join((label + ' (`' + status + '`)',
            str(counts['capture_status'].get(status, 0)), meaning)) + ' |')
    gaps = {}
    for row in report['handlers']:
        if row['capture']['status'] == 'adapter_missing':
            group = gaps.setdefault(row['native_class'], {'registrations': 0, 'reasons': set()})
            group['registrations'] += 1
            group['reasons'].add(row['capture']['reason'])
    lines += ['', '## Confirmed adapter gaps', '',
        'One row per exact handler class. Counts are registration occurrences, not missing recipes.', '']
    if gaps:
        lines += ['| Exact handler class | Registrations | Existing source proof |', '|---|---|---|']
        for native_class, group in sorted(gaps.items()):
            lines.append('| ' + ' | '.join(cell(value) for value in (native_class, group['registrations'],
                ' '.join(sorted(group['reasons'])))) + ' |')
    else:
        lines.append('No source-proven adapter gaps were identified in this inventory.')
    lines += ['', '## All registrations', '',
        '| Registration | Class | Native sources | Capture | Accounting | Comparison | Evidence and limits |', '|---|---|---|---|---|---|---|']
    for row in report['handlers']:
        values = [row['registration_key'] + ' (' + row['registration'] + ')', row['native_class'],
            ', '.join(item['family'] for item in row['capture']['sources']), row['capture']['status'],
            row['accounting']['status'], row['comparison_verification']['status'],
            row['capture']['reason'] + ' '.join(' ' + item['reason'] for item in row['capture'].get('limitations', []))]
        lines.append('| ' + ' | '.join(cell(value) for value in values) + ' |')
    observed = {row['native_class']: row['capture']['native_observation'] for row in report['handlers']
                if 'native_observation' in row['capture']}
    if observed:
        lines += ['', '## Native observations', '', 'Counts refer to the indicated registry, item types or loot pools.',
                  '', '| Handler | Native observation |', '|---|---|']
        for name, observation in sorted(observed.items()):
            lines.append(f'| {cell(name)} | {cell(json.dumps(observation, sort_keys=True))} |')
    lines += ['', '## Canonical source families', '', '| Family | Records | Bound registrations |', '|---|---|---|']
    for family in report['canonical_sources']['families']:
        lines.append('| ' + ' | '.join(cell(value) for value in (family['family'], family['canonical_records'],
            ', '.join(family['handler_registration_keys']) or 'unbound')) + ' |')
    limits = report['canonical_sources']['recipe_group_limits']
    lines += ['', '## Recipe coverage by family and captured class', '',
        'Each canonical process counts once. NEI displays identify handler classes and do not verify native transactions.',
        'Inputs and outputs show captured limitations or an explicit static decision. Unknown evidence does not establish missing recipes.',
        'Eligibility shows one observed limitation. A blank cause does not certify execution or accounting validity.',
        f"The first {limits['groups_per_family']} groups per family retain up to {limits['samples_per_group']} "
        'process IDs each in snapshot order. Additional records outside those groups are tallied separately.', '',
        '| Family | Source | Captured class | Records | Executable | Inputs | Output | Eligibility cause | Sample process IDs |',
        '|---|---|---|---|---|---|---|---|---|']
    for family in report['canonical_sources']['families']:
        for group in family['recipe_groups']:
            values = (family['family'], group['source_kind'], group['native_class'] or 'unknown', group['records'],
                'unknown' if group['executable'] is None else str(group['executable']).lower(),
                group['input_cause'] or group['dynamic_inputs'] or '', group['output_cause'] or group['dynamic_output'] or '',
                group['eligibility_cause'] or '', ', '.join(group['sample_process_ids']))
            lines.append('| ' + ' | '.join(cell(value) for value in values) + ' |')
        if family['ungrouped_records']:
            lines.append(f"| {cell(family['family'])} | group limit reached | | {family['ungrouped_records']} | | | | | |")
    lines += ['', '## Canonical coverage evidence', '', '| Domain | Status | Records | Reason |', '|---|---|---|---|']
    for domain in report['canonical_sources']['coverage']:
        lines.append('| ' + ' | '.join(cell(domain[key]) for key in ('domain', 'status', 'records', 'reason')) + ' |')
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('--reference', type=Path)
    parser.add_argument('--mode', choices=('compare', 'coverage'), default='compare')
    parser.add_argument('--markdown', type=Path)
    parser.add_argument('--profile', choices=('default', 'forestry_still'))
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--example-limit', type=int)
    parser.add_argument('--max-missing', type=int)
    parser.add_argument('--max-differences', type=int)
    parser.add_argument('--max-capture-failures', type=int)
    parser.add_argument('--max-unsupported', type=int)
    args = parser.parse_args(argv)
    try:
        if args.mode == 'coverage':
            if any(value is not None for value in (args.profile, args.example_limit, args.max_missing,
                    args.max_differences, args.max_capture_failures, args.max_unsupported)):
                raise ComparisonError('Recipe comparison profiles/thresholds do not apply to inventory coverage')
            report = inventory_coverage(args.snapshot, args.reference or args.snapshot / 'nei-reference')
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(_json(report) + '\n', encoding='utf-8')
            if args.markdown:
                args.markdown.parent.mkdir(parents=True, exist_ok=True)
                args.markdown.write_text(inventory_markdown(report), encoding='utf-8')
            print(_json({'scope': 'NEI registration source coverage only', 'counts': report['counts'],
                'inventory_complete': report['inventory_complete'], 'report': str(args.report)}))
            return 0
        if args.markdown is not None:
            raise ComparisonError('--markdown is available only for inventory coverage')
        args.profile = args.profile or 'default'
        args.example_limit = 20 if args.example_limit is None else args.example_limit
        args.max_missing = 0 if args.max_missing is None else args.max_missing
        args.max_differences = 0 if args.max_differences is None else args.max_differences
        args.max_capture_failures = 0 if args.max_capture_failures is None else args.max_capture_failures
        for value in (args.max_missing, args.max_differences, args.max_capture_failures, args.max_unsupported):
            if value is not None and value < 0:
                raise ComparisonError('Thresholds must be nonnegative')
        report = compare(args.snapshot, args.reference or args.snapshot / 'nei-reference', example_limit=args.example_limit, profile=args.profile)
        counts = report['counts']
        passed = (counts['matched'] + counts['differences'] > 0
                  and counts['missing_canonical'] + counts['missing_nei'] <= args.max_missing and counts['differences'] <= args.max_differences
                  and report['capture_failures'] <= args.max_capture_failures and report['reference_complete']
                  and (not report['presentation_context']['available'] or report['presentation_context']['complete'])
                  and (args.max_unsupported is None or counts['unsupported'] <= args.max_unsupported))
        report['thresholds'] = {'max_missing': args.max_missing, 'max_differences': args.max_differences,
                                'max_capture_failures': args.max_capture_failures, 'max_unsupported': args.max_unsupported, 'passed': passed}
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(_json(report) + '\n', encoding='utf-8')
        print(_json({'scope': 'Mapped NEI presentation only', 'counts': counts, 'capture_failures': report['capture_failures'],
                     'reference_complete': report['reference_complete'],
                     'presentation_context': {key: report['presentation_context'][key] for key in ('available', 'complete', 'failure_count')},
                     'thresholds_passed': passed, 'report': str(args.report)}))
        return 0 if passed else 1
    except (ComparisonError, OSError, ValueError, KeyError, TypeError, EOFError) as error:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(_json({'status': 'invalid_reference_or_canonical_artifact', 'error': str(error)}) + '\n', encoding='utf-8')
        print(_json({'error': str(error), 'report': str(args.report)}), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
