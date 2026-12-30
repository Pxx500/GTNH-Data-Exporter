"""Validation of canonical snapshot declarations before any row is indexed."""

import json
import math
import re
from fractions import Fraction

from .artifacts import COLLECTIONS, DatasetError


def read_manifest(source):
    try:
        manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"), parse_constant=invalid_constant)
        validate_manifest(manifest)
    except (OSError, ValueError, TypeError) as exc:
        raise DatasetError(f"Invalid manifest: {exc}") from exc
    return manifest


def invalid_constant(value):
    raise DatasetError(f"Non-finite JSON number: {value}")


def validate_manifest(manifest):
    if not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1:
        raise DatasetError("schema_version must be 1")
    for key in ("snapshot_id", "created_at"):
        if not isinstance(manifest.get(key), str) or not manifest[key]:
            raise DatasetError(f"{key} must be a nonempty string")
    for key in ("capture", "pack", "files"):
        if not isinstance(manifest.get(key), dict):
            raise DatasetError(f"{key} must be an object")
    filenames = {f"{collection}.jsonl.gz" for collection in COLLECTIONS}
    if set(manifest["files"]) != filenames:
        raise DatasetError("files must describe exactly the six canonical gzip JSONL files")
    for filename, descriptor in manifest["files"].items():
        if not isinstance(descriptor, dict) or not re.fullmatch(r"[0-9a-f]{64}", str(descriptor.get("sha256", ""))):
            raise DatasetError(f"{filename}: invalid sha256")
        count = descriptor.get("records")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise DatasetError(f"{filename}: records must be a nonnegative integer")


def _number(value, name, *, nullable=False, integer=False):
    if value is None and nullable:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or (integer and not isinstance(value, int)):
        raise DatasetError(f"{name} must be a nonnegative {'integer' if integer else 'number'}")


def _chance(value, name):
    if value is None:
        return
    if not isinstance(value, dict) or "numerator" not in value or "denominator" not in value:
        raise DatasetError(f"{name} must be a rational chance or null")
    _number(value["numerator"], name, integer=True)
    _number(value["denominator"], name, integer=True)
    if value["denominator"] <= 0 or value["numerator"] > value["denominator"]:
        raise DatasetError(f"{name} must be between zero and one")


def _nbt(tag):
    if tag is None:
        return
    if not isinstance(tag, dict) or "type" not in tag or "value" not in tag:
        raise DatasetError("NBT must be a typed tag or null")
    type, value = tag["type"], tag["value"]
    if type == "compound":
        if not isinstance(value, dict):
            raise DatasetError("NBT compound value must be an object")
        for child in value.values():
            if child is None:
                raise DatasetError("NBT compound children must be typed tags")
            _nbt(child)
    elif type == "list":
        if not isinstance(value, list):
            raise DatasetError("NBT list value must be an array")
        for child in value:
            if child is None:
                raise DatasetError("NBT list children must be typed tags")
            _nbt(child)
    elif type in ("byte_array", "int_array", "long_array"):
        if not isinstance(value, list) or any(isinstance(v, bool) or not isinstance(v, int) for v in value):
            raise DatasetError("NBT numeric arrays must contain integers")
    elif type == "string":
        if not isinstance(value, str):
            raise DatasetError("NBT string value must be a string")
    elif type == "long":
        if not isinstance(value, str) or not re.fullmatch(r"-?\d+", value):
            raise DatasetError("NBT long value must be a decimal string")
    elif type in ("byte", "short", "int"):
        if isinstance(value, bool) or not isinstance(value, int):
            raise DatasetError("NBT integer tag value must be an integer")
    elif type in ("float", "double"):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise DatasetError("NBT floating tag value must be finite")
    else:
        raise DatasetError(f"Unsupported typed NBT tag: {type}")


def validate_record(collection, record):
    fields = {
        "resources": ("kind", "registry_name", "metadata", "nbt", "display_name", "provenance"),
        "groups": ("kind", "name", "members", "provenance"),
        "processes": ("family", "display_name", "inputs", "outputs", "duration_ticks", "eu_per_tick", "amperage", "executable", "conditions", "provenance"),
        "sources": ("kind", "display_name", "outputs", "environment_ids", "status", "conditions", "parameters", "provenance"),
        "environments": ("name", "dimension_id", "provider", "properties", "provenance"),
        "coverage": ("domain", "status", "records", "reason", "provenance"),
    }
    if not isinstance(record, dict) or not isinstance(record.get("id"), str) or not record["id"]:
        raise DatasetError("record id must be a nonempty string")
    missing = [field for field in fields[collection] if field not in record]
    if missing:
        raise DatasetError(f"missing fields: {', '.join(missing)}")
    if not isinstance(record["provenance"], dict):
        raise DatasetError("provenance must be an object")
    if collection == "resources":
        if record["kind"] not in ("item", "fluid") or not isinstance(record["registry_name"], str) or not record["registry_name"]:
            raise DatasetError("resource kind and registry_name are required")
        metadata = record["metadata"]
        if metadata is not None and (isinstance(metadata, bool) or not isinstance(metadata, int)):
            raise DatasetError("metadata must be an integer or null")
        if record["kind"] == "item" and metadata is None:
            raise DatasetError("item metadata must be an integer")
        _nbt(record["nbt"])
    elif collection == "groups":
        if not isinstance(record["members"], list) or any(not isinstance(id, str) or not id for id in record["members"]):
            raise DatasetError("members must be resource IDs")
    elif collection == "processes":
        if not isinstance(record['family'], str) or not record['family']:
            raise DatasetError('process family must be a nonempty string')
        if record["executable"] not in (True, False, None) or (record["executable"] is not None and not isinstance(record["executable"], bool)):
            raise DatasetError("executable must be boolean or null")
        if not isinstance(record["conditions"], dict) or not isinstance(record["inputs"], list):
            raise DatasetError("conditions must be an object and inputs must be an array")
        for field in ("duration_ticks", "eu_per_tick", "amperage"):
            _number(record[field], field, nullable=True)
        for slot in record["inputs"]:
            if not isinstance(slot, dict) or slot.get("role") not in ("consume", "presence", "tool") or not isinstance(slot.get("choices"), list) or not slot["choices"]:
                raise DatasetError("each input requires a role and nonempty choices")
            _chance(slot.get("consumption_chance"), "consumption_chance")
            for choice in slot["choices"]:
                if not isinstance(choice, dict) or not isinstance(choice.get("match"), dict):
                    raise DatasetError("choice match must be an object")
                if "resource_id" not in choice or (choice["resource_id"] is not None and (not isinstance(choice["resource_id"], str) or not choice["resource_id"])):
                    raise DatasetError("choice resource_id must be a nonempty ID or null")
                _number(choice.get("amount"), "choice amount")
                _chance(choice.get("consumption_chance"), "consumption_chance")
                match = choice["match"]
                if match.get("mode") not in ("exact", "wildcard", "ore_dict", "unified", "native_unknown"):
                    raise DatasetError("unsupported match mode")
                if "group_id" in match and (not isinstance(match["group_id"], str) or not match["group_id"]):
                    raise DatasetError("group_id must be a nonempty ID")
                if "nbt_sensitive" in match and not isinstance(match["nbt_sensitive"], bool):
                    raise DatasetError("nbt_sensitive must be boolean")
                if match["mode"] in ("exact", "wildcard") and not isinstance(choice.get("resource_id"), str):
                    raise DatasetError("exact/wildcard choices require resource_id")
                if match["mode"] == "ore_dict" and not isinstance(match.get("group_id"), str):
                    raise DatasetError("ore_dict choices require group_id")
    elif collection == "sources":
        if record["status"] not in ("active", "conditional", "disabled", "unknown"):
            raise DatasetError("invalid acquisition status")
        if not isinstance(record["environment_ids"], list) or any(not isinstance(id, str) for id in record["environment_ids"]):
            raise DatasetError("environment_ids must be an array of IDs")
        if not isinstance(record["conditions"], dict) or not isinstance(record["parameters"], dict):
            raise DatasetError("source conditions/parameters must be objects")
    elif collection == "environments":
        if record["dimension_id"] is not None and (isinstance(record["dimension_id"], bool) or not isinstance(record["dimension_id"], int)):
            raise DatasetError("dimension_id must be an integer or null")
        if record["provider"] is not None and not isinstance(record["provider"], str):
            raise DatasetError("provider must be a string or null")
        if not isinstance(record["properties"], dict):
            raise DatasetError("environment properties must be an object")
    elif collection == "coverage":
        if record["status"] not in ("complete", "partial", "unsupported", "error"):
            raise DatasetError("invalid coverage status")
        _number(record["records"], "records", integer=True)
    if collection in ("processes", "sources"):
        if not isinstance(record["outputs"], list):
            raise DatasetError("outputs must be an array")
        for output in record["outputs"]:
            if not isinstance(output, dict) or not isinstance(output.get("resource_id"), str):
                raise DatasetError("outputs require resource_id")
            if collection == "processes" or "amount" in output:
                _number(output.get("amount"), "output amount", nullable=collection == "sources")
            if collection == "processes" and "chance" not in output:
                raise DatasetError("process output chance is required, use null when unknown")
            _chance(output.get("chance"), "output chance")
    if collection == 'sources':
        _validate_source_rule(record)


def _validate_source_rule(source):
    rule = source['parameters'].get('output_rule')
    marked = any(output.get('resource_semantics') == 'mined_item_rule_candidate' for output in source['outputs'])
    if 'output_rule' not in source['parameters']:
        if marked:
            raise DatasetError('Rule candidates require output_rule')
        return
    if not isinstance(rule, dict) or rule.get('kind') != 'gt_small_ore_fortune0' or type(rule.get('version')) is not int or rule['version'] != 1:
        raise DatasetError('Unsupported source output_rule kind/version')
    if source['kind'] != 'ore_mining' or source['status'] != 'conditional' or not source['conditions']:
        raise DatasetError('Small ore rule requires a conditional ore_mining source with harvest conditions')
    if rule.get('scope') != 'per_qualifying_native_base_harvest' or rule.get('evaluation_order') != ['primary', 'host']:
        raise DatasetError('Invalid small ore rule scope/evaluation order')
    for field in ('generated_source_id', 'generated_resource_id'):
        if not isinstance(source['parameters'].get(field), str) or not source['parameters'][field]:
            raise DatasetError(f'Small ore rule requires {field}')
    primary = rule.get('primary')
    if not isinstance(primary, dict) or primary.get('kind') != 'weighted_draws_with_replacement' or primary.get('empty_pool_behavior') != 'emit_nothing':
        raise DatasetError('Invalid small ore primary draw rule')
    for field in ('draw_count', 'total_weight'):
        _number(primary.get(field), field, integer=True)
    if primary['draw_count'] < 1 or type(primary.get('amount_per_draw')) is not int or primary['amount_per_draw'] != 1:
        raise DatasetError('Small ore draws require positive draw_count and amount_per_draw 1')
    candidates = primary.get('candidates')
    if not isinstance(candidates, list):
        raise DatasetError('Small ore primary candidates must be an array')
    support, weight = set(), 0
    for candidate in candidates:
        if not isinstance(candidate, dict) or not isinstance(candidate.get('resource_id'), str) or not candidate['resource_id']:
            raise DatasetError('Small ore candidates require resource IDs')
        _number(candidate.get('weight'), 'candidate weight', integer=True)
        if candidate['weight'] < 1 or candidate['resource_id'] in support:
            raise DatasetError('Candidate weights must be positive, with distinct resolved resource IDs')
        support.add(candidate['resource_id'])
        weight += candidate['weight']
    if weight != primary['total_weight']:
        raise DatasetError('Small ore candidate weights must sum to total_weight')
    host = rule.get('host')
    if not isinstance(host, dict) or host.get('kind') != 'exclusive_choice' or not isinstance(host.get('outcomes'), list) or not host['outcomes']:
        raise DatasetError('Invalid small ore exclusive host rule')

    def probability(value):
        if not isinstance(value, dict):
            raise DatasetError('Host probability must be a rational chance')
        _chance(value, 'host probability')
        return Fraction(value['numerator'], value['denominator'])

    expected = {'none': Fraction(2, 3), 'pure': Fraction(1, 9), 'impure': Fraction(2, 9)}
    seen_cases, host_resources, total_probability = set(), set(), Fraction(0)
    for outcome in host['outcomes']:
        if not isinstance(outcome, dict) or not isinstance(outcome.get('native_cases'), list) or not outcome['native_cases']:
            raise DatasetError('Host outcomes require native_cases')
        cases, combined = set(), Fraction(0)
        for native_case in outcome['native_cases']:
            if not isinstance(native_case, dict) or not isinstance(native_case.get('case'), str) or native_case['case'] not in expected:
                raise DatasetError('Unknown small ore host case')
            name = native_case['case']
            if name in seen_cases or probability(native_case.get('probability')) != expected[name]:
                raise DatasetError('Host cases must appear once with their exact native probabilities')
            seen_cases.add(name)
            cases.add(name)
            combined += expected[name]
        outer = probability(outcome.get('probability'))
        if outer != combined:
            raise DatasetError('Host outcome probability must equal its native case probabilities')
        total_probability += outer
        outputs = outcome.get('outputs')
        if not isinstance(outputs, list):
            raise DatasetError('Host outcome outputs must be an array')
        if 'none' in cases:
            if cases != {'none'} or outputs:
                raise DatasetError('The no-dust host case must emit nothing')
        else:
            if len(outputs) != 1 or not isinstance(outputs[0], dict) or not isinstance(outputs[0].get('resource_id'), str) or not outputs[0]['resource_id']:
                raise DatasetError('Each dust host outcome requires one resource')
            output = outputs[0]
            if type(output.get('amount')) is not int or output['amount'] != 1 or output['resource_id'] in host_resources:
                raise DatasetError('Host dust amount must be 1 and equal dust identities must be grouped')
            host_resources.add(output['resource_id'])
            support.add(output['resource_id'])
    if seen_cases != set(expected) or total_probability != 1:
        raise DatasetError('Host outcomes must cover all native cases with total probability 1')
    declared = [output['resource_id'] for output in source['outputs']]
    if len(declared) != len(set(declared)) or set(declared) != support:
        raise DatasetError('Small ore candidate outputs must exactly match the rule resource support')
    if any(output.get('resource_semantics') != 'mined_item_rule_candidate' or 'amount' in output or 'chance' in output for output in source['outputs']):
        raise DatasetError('Small ore candidate outputs require the rule marker without independent amount/chance')
