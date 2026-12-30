"""Source-search evidence from one imported process declaration."""

import json
import re

from .balance import _native_projection_model
from .dataset import DatasetError


# Exact exporter bindings. The registry's mod need not supply the recipe class.
_HOST_MODS = {
    'GTRecipe': 'gregtech',
    'RecipeAssemblyLine.sAssemblylineRecipes': 'gregtech',
    'gtnhintergalactic.recipe.SpacePumpingRecipes.RECIPES': 'gtnhintergalactic',
    'ExtremeCraftingManager': 'Avaritia',
    'CrusherRecipeManager.getRecipes': 'EnderIO',
    'AlloyRecipeManager.getRecipes': 'EnderIO',
    'RecipeManagers.centrifugeManager.recipes': 'Forestry',
    'RecipeManagers.squeezerManager.recipes': 'Forestry',
    'RecipeManagers.carpenterManager.recipes': 'Forestry',
    'RecipeManagers.stillManager.recipes': 'Forestry',
    'BotaniaAPI.manaInfusionRecipes': 'Botania',
    'BotaniaAPI.runeAltarRecipes': 'Botania',
    'BotaniaAPI.petalRecipes': 'Botania',
}
_GT_CRAFTING = ('gregtech.api.util.GTShapedRecipe', 'gregtech.api.util.GTShapelessRecipe')
_OUTPUT_LIMIT = 8
_KEY_LIMIT = 12


def _artifact(dataset, owner, implementation, version):
    if implementation in _GT_CRAFTING or implementation == 'gregtech.api.util.GTRecipe':
        mod_id, role = 'gregtech', 'implementation'
    elif isinstance(owner, str) and owner in _HOST_MODS:
        mod_id, role = _HOST_MODS[owner], 'registry_host'
    else:
        return {'status': 'unknown'}
    result = {'status': 'unknown', 'mod_id': mod_id, 'role': role}
    mods = json.loads(dataset._manifest_json)['pack'].get('mods')
    if not isinstance(mods, list):
        return result
    matches = [mod for mod in mods if isinstance(mod, dict) and mod.get('id') == mod_id]
    if len(matches) != 1:
        return result
    mod = matches[0]
    if (not isinstance(mod.get('source'), str) or not mod['source'].lower().endswith('.jar')
            or not isinstance(mod.get('version'), str) or not mod['version'].strip()
            or not isinstance(mod.get('sha256'), str) or not re.fullmatch('[0-9a-f]{64}', mod['sha256'])
            or (version is not None and version != mod['version'])):
        return result
    return {**result, 'status': 'verified_manifest', 'source': mod['source'],
            'version': mod['version'], 'sha256': mod['sha256']}


def _registration(provenance):
    if 'native_registration_callsites' not in provenance:
        return {'status': 'not_captured'}
    calls = provenance['native_registration_callsites']
    if (not isinstance(calls, dict) or not isinstance(calls.get('status'), str)
            or not isinstance(calls.get('traces', []), list) or not isinstance(calls.get('issues', []), list)):
        raise DatasetError('Invalid native_registration_callsites')
    result = {key: calls[key] for key in ('status', 'source_api', 'scope', 'observed_trace_count') if key in calls}
    # Keep original trace and frame positions, including any native nulls.
    result['traces'] = []
    for trace in calls.get('traces', []):
        if (not isinstance(trace, dict) or 'native_trace_index' not in trace
                or not isinstance(trace.get('frames'), list)):
            raise DatasetError('Invalid native registration trace')
        frames = trace['frames']
        result['traces'].append({'native_trace_index': trace['native_trace_index'],
                                 'observed_frame_count': trace.get('observed_frame_count'),
                                 'frames': frames[:6], 'omitted_retained_frames': max(0, len(frames) - 6)})
    result['issue_reasons'] = list(dict.fromkeys(issue['reason'] for issue in calls.get('issues', [])
                                                 if isinstance(issue, dict) and isinstance(issue.get('reason'), str)))
    return result


def _output(resource):
    tag = resource['nbt']
    result = {key: resource[key] for key in ('registry_name', 'metadata', 'display_name')}
    result.update(resource_id=resource['id'], nbt_type=tag['type'] if tag else None)
    if tag and tag['type'] == 'compound':
        keys = tag['value']
        shown = [key for key in keys if len(key) <= 96][:_KEY_LIMIT]
        result.update(nbt_keys=shown, omitted_keys=len(keys) - len(shown))
    return result


def inspect_process_source(dataset, id):
    """Trace a declaration to captured code identifiers without resolving source files."""
    if not isinstance(id, str) or not id.strip():
        raise DatasetError('id must be a nonempty process ID')
    with dataset._connect() as connection, connection:
        connection.execute('BEGIN')
        process = dataset._record(connection, 'processes', id)
        ids = [row['resource_id'] for row in process['outputs'][:_OUTPUT_LIMIT]]
        outputs = [_output(row) for row in dataset._ordered_records(connection, 'resources', ids)]

    provenance, conditions = process['provenance'], process['conditions']
    owner = provenance.get('owner')
    host = {key: provenance[key] for key in ('owner', 'index', 'map', 'map_class') if key in provenance}
    for key in ('scope', 'handler_id', 'native_registry_class', 'crafting_manager_index', 'native_version'):
        if key in conditions or key in provenance:
            host[key] = conditions.get(key, provenance.get(key))
    native = conditions.get('native_class') or provenance.get('native_class')
    display = host.get('scope') == 'nei_display_only'
    if display:
        host['handler_class'] = native
    implementation = None if display else provenance.get('recipe_class') or native
    model = _native_projection_model(process)
    decision = {key: conditions[key] for key in (
        'dynamic_inputs', 'dynamic_output', 'keeping_nbt', 'overwrite_nbt', 'nbt_sensitive',
        'native_output_evidence', 'output_transformations') if key in conditions}
    terms = [model, implementation, host.get('handler_class'), host.get('map'), owner, host.get('native_registry_class')]
    if implementation in _GT_CRAFTING:
        terms.extend(['getCraftingResult', 'mKeepingNBT'])
        if implementation == 'gregtech.api.util.GTShapelessRecipe':
            terms.append('overwriteNBT')
    return {
        'snapshot_id': dataset.snapshot_id, 'process_id': process['id'], 'family': process['family'],
        'display_name': process['display_name'], 'executable': process['executable'],
        'host': host, 'implementation_class': implementation, 'native_model': model,
        'artifact': _artifact(dataset, owner, implementation, host.get('native_version')),
        'registration': _registration(provenance),
        'search_terms': list(dict.fromkeys(term for term in terms if isinstance(term, str) and term)),
        'output_decision': decision, 'declared_outputs': outputs, 'omitted_outputs': len(process['outputs']) - len(outputs),
    }
