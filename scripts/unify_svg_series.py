#!/usr/bin/env python3
"""Unify a series of scientific SVG figures and export reusable style/assets configs.

Usage:
  python3 unify_svg_series.py /input /app/output --case /input/case.json
  python3 unify_svg_series.py /input_new /app/output --style /app/output/unified_style.json \
      --assets-map /app/output/reusable_assets_map.json --case /input_new/case.json

Outputs: unified SVG/PNG figures, unified_style.json, reusable_assets_map.json,
optional contract-named config aliases, and result.json.
"""
import argparse
import datetime as _datetime
import ipaddress
import json
import os
import re
import shutil
import sys
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

sys.dont_write_bytecode = True

from series_case import collect_required_fields, collect_required_files, load_context, read_yaml_like
from series_core import (
    build_term_replacer, check_links, convert_to_png, flatten_fields, image_info, inside, normalize_style, number, parse_svg,
    raster_wrapper_svg, read_json, render_png, sha256_file, style_lock_prompt, svg_box, svg_info,
    svg_tag, transform_svg, write_json, text_layout_warnings,
)
from science_integrity import integrity_report, visual_review_targets
from model_workflow import accepted_call_for_job, build_model_prompt, validate_visual_review


def jsonable_assets(assets, base=None):
    records = []
    for asset in assets:
        record = {
            "id": asset["id"],
            "file": asset.get("file", ""),
            "kind": asset.get("kind", "svg"),
            "aliases": asset.get("aliases", []),
            "required": asset.get("required", True),
            "reusable": True,
            "series_scope": asset.get("series_scope", []),
            "count": asset.get("count"),
            "sha256": asset.get("sha256", ""),
        }
        if asset.get("source_file"):
            source_file = Path(asset["source_file"])
            if base:
                try:
                    source_file = Path(os.path.relpath(source_file, base))
                except ValueError:
                    source_file = Path(source_file.name)
            record["source_file"] = source_file.as_posix()
        if asset.get("source_svg"):
            record["source_svg"] = asset["source_svg"]
        if asset.get("data_uri"):
            record["data_uri"] = asset["data_uri"]
        records.append(record)
    return {"version": 1, "assets": records}


def normalized_labels(labels, replacer):
    out = []
    for label in labels or []:
        try:
            out.append(replacer(label))
        except Exception:
            out.append(label)
    return out


def compute_metrics(before_items, after_items, terms):
    from itertools import combinations
    from statistics import fmean, pvariance
    replacer = build_term_replacer(terms or {})
    palettes, sizes, widths = [], [], []
    kept = objects = term_hits = term_total = label_total = label_kept = 0
    for before, after in zip(before_items, after_items):
        if not before or not after:
            continue
        palettes.append({c.lower() for c in after.get("colors", [])})
        for field, bucket in (("font_sizes", sizes), ("stroke_widths", widths)):
            values = [number(v) for v in after.get(field, []) if number(v) > 0]
            if values:
                bucket.append(fmean(values))
        before_nodes = before.get("node_count", 0)
        after_nodes = after.get("node_count", 0)
        kept += min(before_nodes, after_nodes)
        objects += max(before_nodes, after_nodes)
        before_labels = before.get("labels", [])
        after_labels = after.get("labels", [])
        label_total += len(before_labels)
        for i, label in enumerate(before_labels):
            normalized = replacer(label)
            if i < len(after_labels) and normalized == after_labels[i]:
                label_kept += 1
            if terms:
                matches = list(replacer.pattern.finditer(label))
                term_total += len(matches)
                if i < len(after_labels) and normalized == after_labels[i]:
                    term_hits += len(matches)
    overlaps = [len(a & b) / len(a | b) if a | b else 1.0 for a, b in combinations(palettes, 2)]
    role_maps = []
    for after in after_items:
        if not after:
            continue
        role_maps.append({row.get("key"): tuple(row.get("values", [])) for row in after.get("role_styles", [])
                          if isinstance(row, dict) and row.get("key")})
    role_comparisons = []
    for left, right in combinations(role_maps, 2):
        shared = set(left) & set(right)
        if shared:
            role_comparisons.append(sum(left[name] == right[name] for name in shared) / len(shared))
    return {
        "palette_overlap_ratio": fmean(overlaps) if overlaps else (1.0 if palettes else None),
        "role_style_consistency_ratio": fmean(role_comparisons) if role_comparisons else (1.0 if role_maps else None),
        "font_size_variance": pvariance(sizes) if len(sizes) > 1 else (0.0 if sizes else None),
        "stroke_width_variance": pvariance(widths) if len(widths) > 1 else (0.0 if widths else None),
        "node_conservation_ratio": kept / objects if objects else (1.0 if palettes else None),
        "label_conservation_ratio": label_kept / label_total if label_total else (1.0 if palettes else None),
        "terms_hit_rate": term_hits / term_total if term_total else (1.0 if palettes else None),
        "terms_hits": term_hits,
        "terms_total": term_total,
    }


def contract_config_names(required_files):
    names = {"style": [], "assets": [], "terms": []}
    for rel in required_files:
        low = rel.lower()
        if not low.endswith((".json", ".yaml", ".yml")):
            continue
        stem = Path(rel).stem.lower()
        if "style" in stem or "theme" in stem or "palette" in stem:
            names["style"].append(rel)
        elif "asset" in stem or "icon" in stem or "mapping" in stem or "material" in stem:
            names["assets"].append(rel)
        elif "term" in stem or "glossary" in stem:
            names["terms"].append(rel)
    return names


def write_configs(ctx, out, style, assets_record, required_files):
    out = Path(out)
    write_json(out / "unified_style.json", style)
    write_json(out / "reusable_assets_map.json", assets_record)
    contract_names = contract_config_names(required_files)
    written = {"style": "unified_style.json", "assets": "reusable_assets_map.json"}
    for rel in contract_names["style"]:
        if "result" in Path(rel).stem.casefold():
            raise ValueError("One output path cannot be both style config and result manifest: " + rel)
        if Path(rel).name != "unified_style.json":
            write_json(inside(out, rel), style)
            written["style"] = rel
    for rel in contract_names["assets"]:
        if "result" in Path(rel).stem.casefold():
            raise ValueError("One output path cannot be both asset map and result manifest: " + rel)
        if Path(rel).name != "reusable_assets_map.json":
            write_json(inside(out, rel), assets_record)
            written["assets"] = rel
    if contract_names["terms"]:
        write_json(inside(out, contract_names["terms"][0]), ctx.get("terms", {}))
    return written


def field_alias_value(field, result, out):
    norm = re.sub(r"[\W_]+", "", field.casefold())
    if norm in {"caseid", "case", "id"}:
        return result.get("case_id")
    if norm in {"status", "outcome"}:
        return result.get("status")
    if norm in {"ok", "success", "valid", "passed"}:
        return result.get("status") == "success"
    if norm in {"resultjson", "resultpath", "resultfile", "manifest", "manifestpath"}:
        return "result.json"
    if norm in {"harderrors", "blockingerrors"}:
        return result.get("hard_errors", [])
    if norm in {"imagegeneration", "generation", "generationstatus"}:
        return result.get("image_generation")
    if norm in {"unifiedstyle", "styleconfig", "styleconfigpath", "stylepath", "stylefile", "style"}:
        return result.get("style_config")
    if norm in {"reusableassetsmap", "assetmapping", "assetmap", "assetsmap", "assetsconfig", "assetsconfigpath"}:
        return result.get("asset_mapping")
    if norm in {"files", "outputs", "outputfiles", "deliverables", "artifacts", "requiredfiles", "filelist",
                "generatedfiles", "generatedartifacts", "outputartifacts"}:
        return result.get("files")
    if norm in {"figures", "images", "panels", "unifiedfigures"}:
        return result.get("figures")
    if norm in {"figurefiles", "imagefiles", "outputimages", "generatedfigures", "generatedimages",
                "unifiedimages", "previewfiles", "previews"}:
        return result.get("image_files")
    if norm in {"metrics", "qualitymetrics", "checks"}:
        return result.get("metrics")
    if norm in {"warnings", "limitations", "notes", "issues", "errors", "caveats"}:
        return result.get("warnings")
    if norm in {"stylelockprompt", "prompt", "generationprompt", "imagegenerationprompt", "styleprompt"}:
        return result.get("style_lock_prompt")
    if norm in {"outputcontract", "contract", "deliverablecontract"}:
        return result.get("output_contract")
    if norm in {"resources", "environment", "tools", "toolresources", "runtime"}:
        return result.get("resources")
    if norm in {"assets", "assetindex", "assetlist", "assetsindex", "assetinventory"}:
        return result.get("assets_index")
    if norm in {"summary", "description", "overview", "abstract"}:
        return result.get("summary")
    if norm in {"imagegenerationjobs", "jobs", "generationjobs"}:
        return result.get("image_generation_jobs")
    if norm in {"audit", "auditreport", "auditresult", "auditlog"}:
        return result.get("audit_report")
    if norm in {"styleguide", "styleconfigfile", "styleconfigpath", "styledocument"}:
        return result.get("style_config")
    if norm in {"assetmappingpath", "assetmappingfile", "assetmapfile", "reusableassetsfile"}:
        return result.get("asset_mapping")
    return None


def schema_property_type(schema, field):
    if not isinstance(schema, dict):
        return None
    props = schema.get("properties")
    if isinstance(props, dict):
        item = props.get(field)
        if isinstance(item, dict):
            typ = item.get("type")
            if isinstance(typ, list):
                return next((t for t in typ if t != "null"), None)
            return typ
    return None


def _schema_type_matches(value, expected):
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def _schema_format_error(value, format_name):
    if not isinstance(value, str):
        return None
    try:
        if format_name == "date":
            _datetime.date.fromisoformat(value)
        elif format_name == "time":
            _datetime.time.fromisoformat(value.replace("Z", "+00:00"))
        elif format_name == "date-time":
            _datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
        elif format_name == "email":
            if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
                raise ValueError("invalid email")
        elif format_name == "uri":
            if not urllib.parse.urlparse(value).scheme:
                raise ValueError("URI requires a scheme")
        elif format_name == "uri-reference":
            if re.search(r"\s", value):
                raise ValueError("URI reference contains whitespace")
        elif format_name in {"ipv4", "ipv6"}:
            address = ipaddress.ip_address(value)
            if address.version != int(format_name[-1]):
                raise ValueError("wrong IP version")
        elif format_name == "uuid":
            uuid.UUID(value)
        elif format_name == "regex":
            re.compile(value)
        elif format_name == "json-pointer":
            if value and (not value.startswith("/") or re.search(r"~(?:[^01]|$)", value)):
                raise ValueError("invalid JSON pointer")
        else:
            return f"format {format_name!r} cannot be verified without a full JSON Schema backend"
    except (ValueError, TypeError, re.error):
        return f"does not match format {format_name!r}"
    return None


def validate_schema_subset(value, schema, path="$", _root=None):
    """Dependency-free validation with local refs and fail-closed unsupported keywords."""
    if isinstance(schema, bool):
        return [] if schema else [f"{path}: rejected by false schema"]
    if not isinstance(schema, dict):
        return [f"{path}: invalid non-object schema"]
    root = schema if _root is None else _root
    errors = []
    annotations = {"$schema", "$id", "$anchor", "$comment", "$defs", "definitions", "title", "description",
                   "default", "examples", "readOnly", "writeOnly", "deprecated", "contentEncoding", "contentMediaType"}
    supported = {"$ref", "format", "allOf", "anyOf", "oneOf", "not", "if", "then", "else", "type", "const", "enum",
                 "required", "properties", "dependentRequired", "dependentSchemas", "dependencies", "additionalProperties",
                 "patternProperties", "propertyNames", "minProperties", "maxProperties", "minItems", "maxItems",
                 "uniqueItems", "prefixItems", "contains", "minContains", "maxContains", "items", "additionalItems",
                 "minLength", "maxLength", "pattern", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"}
    for keyword in sorted(set(schema) - annotations - supported):
        if not str(keyword).lower().startswith("x-"):
            errors.append(f"{path}: unsupported schema keyword {keyword!r}")
    if "$ref" in schema:
        reference = schema["$ref"]
        if not isinstance(reference, str) or not reference.startswith("#/"):
            return [f"{path}: unsupported external $ref {reference!r}"]
        target = root
        try:
            for token in reference[2:].split("/"):
                token = token.replace("~1", "/").replace("~0", "~")
                target = target[token] if isinstance(target, dict) else target[int(token)]
        except (KeyError, IndexError, ValueError, TypeError):
            return [f"{path}: unresolvable $ref {reference}"]
        errors.extend(validate_schema_subset(value, target, path, root))
    if "format" in schema:
        format_error = _schema_format_error(value, schema["format"])
        if format_error:
            errors.append(f"{path}: {format_error}")
    if schema.get("allOf"):
        for part in schema["allOf"]:
            errors.extend(validate_schema_subset(value, part, path, root))
    for combinator in ("anyOf", "oneOf"):
        branches = schema.get(combinator)
        if isinstance(branches, list) and branches:
            matches = sum(not validate_schema_subset(value, branch, path, root) for branch in branches)
            if (combinator == "anyOf" and matches == 0) or (combinator == "oneOf" and matches != 1):
                errors.append(f"{path}: does not satisfy {combinator}")
    if isinstance(schema.get("not"), dict) and not validate_schema_subset(value, schema["not"], path, root):
        errors.append(f"{path}: matches prohibited 'not' schema")
    if isinstance(schema.get("if"), dict):
        branch = schema.get("then" if not validate_schema_subset(value, schema["if"], path, root) else "else")
        if isinstance(branch, dict):
            errors.extend(validate_schema_subset(value, branch, path, root))
    expected = schema.get("type")
    if expected:
        allowed = expected if isinstance(expected, list) else [expected]
        if not any(_schema_type_matches(value, typ) for typ in allowed):
            return errors + [f"{path}: expected type {expected}, got {type(value).__name__}"]
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: does not equal const")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: not in enum")
    if isinstance(value, dict):
        if "minProperties" in schema and len(value) < schema["minProperties"]:
            errors.append(f"{path}: fewer than minProperties {schema['minProperties']}")
        if "maxProperties" in schema and len(value) > schema["maxProperties"]:
            errors.append(f"{path}: more than maxProperties {schema['maxProperties']}")
        for name in schema.get("required", []):
            if name not in value:
                errors.append(f"{path}: missing required property {name}")
        properties = schema.get("properties", {})
        if isinstance(properties, dict):
            for name, child in properties.items():
                if name in value:
                    errors.extend(validate_schema_subset(value[name], child, f"{path}.{name}", root))
        patterns = schema.get("patternProperties", {})
        patterned = set()
        if isinstance(patterns, dict):
            for pattern, child in patterns.items():
                try:
                    for name in value:
                        if re.search(pattern, name):
                            patterned.add(name)
                            errors.extend(validate_schema_subset(value[name], child, f"{path}.{name}", root))
                except re.error:
                    errors.append(f"{path}: invalid patternProperties expression {pattern!r}")
        property_names = schema.get("propertyNames")
        if isinstance(property_names, (dict, bool)):
            for name in value:
                errors.extend(validate_schema_subset(name, property_names, f"{path}.{name}<name>", root))
        dependent = schema.get("dependentRequired", {})
        if isinstance(dependent, dict):
            for name, requirements in dependent.items():
                if name in value:
                    for requirement in requirements if isinstance(requirements, list) else []:
                        if requirement not in value:
                            errors.append(f"{path}: {name} requires {requirement}")
        dependent_schemas = schema.get("dependentSchemas", {})
        if isinstance(dependent_schemas, dict):
            for name, child in dependent_schemas.items():
                if name in value:
                    errors.extend(validate_schema_subset(value, child, path, root))
        dependencies = schema.get("dependencies", {})
        if isinstance(dependencies, dict):
            for name, requirement in dependencies.items():
                if name not in value:
                    continue
                if isinstance(requirement, list):
                    for needed in requirement:
                        if needed not in value:
                            errors.append(f"{path}: {name} requires {needed}")
                else:
                    errors.extend(validate_schema_subset(value, requirement, path, root))
        extras = sorted(set(value) - (set(properties) if isinstance(properties, dict) else set()) - patterned)
        additional = schema.get("additionalProperties", True)
        if additional is False and extras:
            errors.append(f"{path}: additional properties not allowed: {', '.join(extras)}")
        elif isinstance(additional, dict):
            for name in extras:
                errors.extend(validate_schema_subset(value[name], additional, f"{path}.{name}", root))
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: expected at least {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: expected at most {schema['maxItems']} items")
        if schema.get("uniqueItems"):
            canonical = [json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":")) for item in value]
            if len(set(canonical)) != len(canonical):
                errors.append(f"{path}: array items are not unique")
        prefix = schema.get("prefixItems")
        if isinstance(prefix, list):
            for index, child in enumerate(prefix[:len(value)]):
                errors.extend(validate_schema_subset(value[index], child, f"{path}[{index}]", root))
        if isinstance(schema.get("contains"), (dict, bool)):
            matches = sum(not validate_schema_subset(item, schema["contains"], f"{path}[{index}]", root)
                          for index, item in enumerate(value))
            minimum = schema.get("minContains", 1)
            if matches < minimum:
                errors.append(f"{path}: contains matched {matches}, expected at least {minimum}")
            if "maxContains" in schema and matches > schema["maxContains"]:
                errors.append(f"{path}: contains matched {matches}, expected at most {schema['maxContains']}")
        items = schema.get("items")
        if isinstance(items, list):
            for index, child in enumerate(items[:len(value)]):
                errors.extend(validate_schema_subset(value[index], child, f"{path}[{index}]", root))
            if len(value) > len(items):
                additional = schema.get("additionalItems", True)
                if additional is False:
                    errors.append(f"{path}: additional tuple items are not allowed")
                elif isinstance(additional, dict):
                    for index in range(len(items), len(value)):
                        errors.extend(validate_schema_subset(value[index], additional, f"{path}[{index}]", root))
        elif isinstance(items, (dict, bool)):
            start = len(prefix) if isinstance(prefix, list) else 0
            for index, item in enumerate(value[start:], start):
                errors.extend(validate_schema_subset(item, items, f"{path}[{index}]", root))
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: shorter than minLength {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: longer than maxLength {schema['maxLength']}")
        if schema.get("pattern"):
            try:
                if not re.search(schema["pattern"], value):
                    errors.append(f"{path}: does not match pattern")
            except re.error:
                errors.append(f"{path}: invalid schema pattern")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: below minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: above maximum {schema['maximum']}")
        exclusive_minimum = schema.get("exclusiveMinimum")
        exclusive_maximum = schema.get("exclusiveMaximum")
        if isinstance(exclusive_minimum, (int, float)) and not isinstance(exclusive_minimum, bool) and value <= exclusive_minimum:
            errors.append(f"{path}: not above exclusiveMinimum {exclusive_minimum}")
        if exclusive_minimum is True and "minimum" in schema and value <= schema["minimum"]:
            errors.append(f"{path}: not above exclusive minimum {schema['minimum']}")
        if isinstance(exclusive_maximum, (int, float)) and not isinstance(exclusive_maximum, bool) and value >= exclusive_maximum:
            errors.append(f"{path}: not below exclusiveMaximum {exclusive_maximum}")
        if exclusive_maximum is True and "maximum" in schema and value >= schema["maximum"]:
            errors.append(f"{path}: not below exclusive maximum {schema['maximum']}")
        if "multipleOf" in schema:
            divisor = schema["multipleOf"]
            if not isinstance(divisor, (int, float)) or isinstance(divisor, bool) or divisor <= 0:
                errors.append(f"{path}: invalid multipleOf {divisor!r}")
            else:
                quotient = value / divisor
                if abs(quotient - round(quotient)) > 1e-9 * max(1.0, abs(quotient)):
                    errors.append(f"{path}: not a multiple of {divisor}")
    return errors


def schema_field_errors(result, schemas, field):
    errors = []
    for schema in schemas:
        if not isinstance(schema, dict):
            continue
        properties = schema.get("properties", {})
        if isinstance(properties, dict) and isinstance(properties.get(field), (dict, bool)) and field in result:
            errors.extend(validate_schema_subset(result[field], properties[field], "$." + field, schema))
    return errors


def apply_contract_fields(result, ctx, out):
    missing_notes = []
    placeholders = []
    schemas = ctx.get("result_schemas", [])
    for field in ctx.get("required_fields", []):
        if field in result and result[field] is not None:
            continue
        value = field_alias_value(field, result, out)
        if value is not None:
            result[field] = value
            continue
        # Try schema-guided placeholder without inventing scientific values.
        schema_type = None
        for schema in schemas:
            schema_type = schema_property_type(schema, field)
            if schema_type:
                break
        if schema_type == "array":
            result[field] = []
        elif schema_type == "object":
            result[field] = {}
        elif schema_type in {"integer", "number"}:
            result[field] = 0
        elif schema_type == "boolean":
            result[field] = False
        elif schema_type == "string":
            result[field] = ""
        else:
            result[field] = None
        placeholders.append(field)
        missing_notes.append(f"Contract field '{field}' was not derivable; placeholder of type {schema_type or 'null'} inserted.")
    return missing_notes, placeholders


def validate_result_schema(result, schemas):
    notes = []
    if not schemas:
        return notes
    try:
        import jsonschema  # type: ignore
    except ImportError:
        jsonschema = None
    for schema in schemas:
        if jsonschema is None:
            for message in validate_schema_subset(result, schema):
                notes.append("Schema: " + message)
        else:
            try:
                validator = jsonschema.validators.validator_for(schema)(schema)
                for error in validator.iter_errors(result):
                    notes.append("Schema: " + error.message)
            except Exception as exc:
                notes.append("Schema validation error: " + type(exc).__name__ + ": " + str(exc))
    if jsonschema is None:
        notes.append("jsonschema unavailable; built-in required/type checks used")
    return list(dict.fromkeys(notes))


def output_file_manifest(out, files):
    manifest = {}
    for rel in files:
        p = inside(out, rel)
        if p.is_file():
            manifest[rel] = {"bytes": p.stat().st_size, "sha256": sha256_file(p)}
    return manifest


def image_generation_jobs(ctx, figure_meta, figures_payload, out):
    payload_by_source = {str(row.get("source")): row for row in figures_payload}
    jobs = []
    reference = ctx.get("reference")
    if reference:
        reference = Path(os.path.relpath(reference, ctx["base"])).as_posix()
    additional_references = [Path(os.path.relpath(path, ctx["base"])).as_posix()
                             for path in ctx.get("additional_references", [])]
    for meta in figure_meta:
        source = str(meta.get("source"))
        payload = payload_by_source.get(source, {})
        output = meta.get("svg") if meta.get("kind") == "svg" else meta.get("png")
        job_id = re.sub(r"[^A-Za-z0-9_.-]+", "-", source)
        relevant_assets = []
        for asset in ctx.get("assets", []):
            scope = asset.get("series_scope", [])
            if not scope or source in scope or any(str(token) in {"*", "all", "all_figures"} for token in scope):
                record = dict(asset)
                if record.get("source_file"):
                    try:
                        record["source_file"] = Path(os.path.relpath(record["source_file"], ctx["base"])).as_posix()
                    except ValueError:
                        record["source_file"] = Path(record["source_file"]).name
                record["target_object"] = asset.get("target_object", asset.get("id"))
                relevant_assets.append(record)
        summary = payload.get("summary", {})
        source_labels = [str(value) for value in (payload.get("labels", []) or [])]
        declared_labels = []
        for value in meta.get("labels", []) or []:
            if isinstance(value, dict):
                value = next((value.get(name) for name in ("text", "label", "value", "name") if value.get(name) is not None), None)
            if value is not None:
                declared_labels.append(str(value))
        labels = list(dict.fromkeys(declared_labels + source_labels)) if declared_labels else source_labels
        baseline_svg_rel = meta.get("svg") or (output if str(output).lower().endswith(".svg") else None)
        review_targets = {}
        if baseline_svg_rel:
            baseline_svg_path = inside(out, baseline_svg_rel)
            if baseline_svg_path.is_file():
                review_targets = visual_review_targets(parse_svg(baseline_svg_path.read_bytes()))
        labels = list(dict.fromkeys(labels + review_targets.get("labels", [])))
        base_prompt = style_lock_prompt(ctx["style"], {source: labels}, extra_rules=[
            "Edit the deterministic_baseline attachment; keep its canvas, geometry and every scientific label.",
            "Use only the listed assets and preserve their exact count and target object.",
            "Preserve the listed canvas, node count, connector count, direction and every label verbatim.",
            "Return editable SVG when supported; otherwise return a non-blank lossless PNG with the same aspect ratio for vector derivation.",
            "Do not crop, add watermarks, add text, replace labels, or return instructions or an unchanged input copy.",
        ])
        job = {
            "job_id": job_id, "source": source, "kind": meta.get("kind"),
            "input": payload.get("source_path", source), "output": output,
            "candidate_output": job_id + Path(output or ".png").suffix,
            "deterministic_baseline": output, "preview": meta.get("png"), "reference": reference,
            "additional_references": additional_references,
            "assets": relevant_assets, "asset_requirements": relevant_assets,
            "asset_placements": payload.get("asset_details", []),
            "canvas": {name: summary.get(name) for name in ("viewBox", "width", "height")},
            "width": summary.get("width"), "height": summary.get("height"), "viewBox": summary.get("viewBox"),
            "labels": labels, "node_count": summary.get("node_count"), "edge_count": summary.get("edge_count"),
            "direction": summary.get("direction"),
            "scientific_constraints": {"labels": labels, "node_count": summary.get("node_count"),
                                       "edge_count": summary.get("edge_count"), "direction": summary.get("direction")},
            "reference_roles": {"source": "source", "style_reference": "style_reference",
                                "deterministic_baseline": "deterministic_baseline", "assets": "asset"},
            "style_lock": ctx["style"], "terms": ctx.get("terms", {}),
            "state": "PREPARED", "status": "PREPARED", "model_invocation_required": True,
            "next_action": "invoke_native_image_tool_or_declared_cli",
            "call_policy": {"first_pass_before_retries": True, "global_max_requests": 64,
                            "global_total_seconds": 900, "reserve_export_audit_seconds": 120},
            "review_checklist": {"labels": list(labels),
                                 "objects": review_targets.get("objects", []),
                                 "connectors": review_targets.get("connectors", []),
                                 "connector_count": summary.get("edge_count"),
                                 "direction": summary.get("direction"),
                                 "assets": [{"asset_id": asset.get("id"), "expected_count": asset.get("count"),
                                             "target_object": asset.get("target_object")} for asset in relevant_assets],
                                 "required_boolean_fields": ["labels_preserved", "topology_preserved", "assets_preserved",
                                                              "style_consistent", "layout_clear"]},
        }
        job["prompt"] = build_model_prompt({**job, "prompt": base_prompt})
        job["tool_candidates"] = [{name: tool.get(name) for name in
                                   ("id", "type", "model", "capabilities", "inputs", "outputs", "input_schema", "output_schema", "timeout")
                                   if tool.get(name) is not None}
                                  for tool in ctx.get("resources", {}).get("image_tools", [])]
        job["output_policy"] = {"preferred": "editable_svg", "accepted_model_candidate": ["svg", "png"],
                                "raster_derivation": "model-raster-reviewed-vector-baseline",
                                "raster_wrapper_allowed_as_editable": False}
        if meta.get("kind") == "raster":
            render_fields = flatten_fields({"case": ctx.get("case", {}), "contract": ctx.get("contract", {}),
                                            "style": ctx.get("style", {})})
            job["target_width"] = number(render_fields.get("pngwidth", render_fields.get("targetwidth", 0)), 0.0) or None
            job["target_height"] = number(render_fields.get("pngheight", render_fields.get("targetheight", 0)), 0.0) or None
        jobs.append(job)
    return jobs


def image_generation_summary(ctx, figure_meta, record=None, figures_payload=None, jobs=None, out=None):
    def explicitly_required(value):
        if isinstance(value, dict):
            for name, child in value.items():
                normalized = re.sub(r"[\W_]+", "", str(name).casefold())
                if normalized in {"requireimagegeneration", "imagegenerationrequired", "mustuseimagemodel",
                                  "requireimageedit", "forceimagemodel"} and (
                        child is True or str(child).strip().lower() in {"1", "true", "yes", "required"}):
                    return True
                if explicitly_required(child):
                    return True
        elif isinstance(value, list):
            return any(explicitly_required(item) for item in value)
        return False
    required = bool(figure_meta) and (bool(ctx.get("require_image_generation", True)) or
                                     explicitly_required(ctx.get("case", {})) or
                                     any(item.get("kind") == "raster" for item in figure_meta))
    calls = list((record or {}).get("calls", [])) if isinstance(record, dict) else []
    jobs = list(jobs if jobs is not None else image_generation_jobs(ctx, figure_meta, figures_payload or [], out)) if required else []
    payload_by_source = {str(row.get("source")): row for row in figures_payload or []}
    accepted = []
    awaiting_review = []
    for job in jobs:
        payload = payload_by_source.get(str(job.get("source")), {})
        digest = payload.get("sha256", {}).get("svg" if job.get("kind") == "svg" else "png")
        if digest:
            job["output_sha256"] = digest
        final_hashes = {job.get("output"): digest} if digest else None
        call = accepted_call_for_job(job, calls, final_hashes)
        if call:
            accepted.append(job["source"])
            job.update({"state": "VISUALLY_ACCEPTED", "status": "VISUALLY_ACCEPTED",
                        "derived_from_call_id": call.get("call_id"), "next_action": "final_export_audit"})
        elif any(call.get("job_id") == job.get("job_id") and call.get("status") == "completed" for call in calls):
            awaiting_review.append(job["source"])
            job["next_action"] = "strict_visual_review"
    if not required:
        status, stage = "not_required_test_mode", "DETERMINISTIC_TEST"
    elif len(accepted) == len(jobs):
        status, stage = "completed", "VISUALLY_ACCEPTED"
    elif awaiting_review:
        status, stage = "awaiting_visual_review", "AUTO_CHECKED"
    elif accepted:
        status, stage = "partially_completed", "MODEL_CALL_COMPLETED"
    elif ctx.get("resources", {}).get("ready_for_model"):
        status, stage = "ready_for_model", "PREPARED"
    else:
        status, stage = "required_unavailable", "PREPARED"
    visual_review = {str(call.get("source")): call.get("visual_review") for call in calls
                     if call.get("status") == "completed"}
    return {
        "required": required, "status": status, "stage": stage, "jobs": jobs,
        "jobs_file": "image_generation_jobs.json" if required else None,
        "visual_review": visual_review, "accepted_sources": accepted,
        "available_hints": ctx.get("resources", {}).get("image_generation_hints", []),
        "resource_resolution": ctx.get("resources", {}).get("resolution_state"),
        "tool": (record or {}).get("tool") if isinstance(record, dict) else None,
        "model": (record or {}).get("model") if isinstance(record, dict) else None,
        "calls": calls,
        "request_budget": {"max_requests": 64, "total_seconds": 900, "reserve_export_audit_seconds": 120},
        "note": "Completion requires a job/call/candidate/final/hash match and strict visual acceptance for every figure.",
    }


def evidence_report(ctx, figures_payload, generation):
    return {
        "scientific_integrity": {str(row.get("source")): row.get("integrity") for row in figures_payload
                                 if row.get("integrity") is not None},
        "text_geometry_method": "Independent computed-XML text, geometry, marker/use reference and data-encoding comparison; embedded asset payloads verified separately.",
        "renderers": {str(row.get("source")): row.get("renderer") for row in figures_payload},
        "png_render_policy": {str(row.get("source")): row.get("render_policy") for row in figures_payload
                              if row.get("render_policy") is not None},
        "font": ctx.get("font", {}),
        "layout_warnings": {str(row.get("source")): row.get("layout_warnings", []) for row in figures_payload},
        "visual_review": generation.get("visual_review", {}),
        "heuristic_limitations": [
            "Palette/font/stroke metrics are visible-SVG summary statistics, not scientific correctness scores.",
            "Node and connector counts use semantic roles plus geometry heuristics; raw-XML signatures are the stronger integrity check.",
            "Text overflow and affine-bounds overlap checks are conservative and do not replace visual review of clipping, masks or generated raster content.",
            "Image-generation records prove file-backed execution and digest consistency, not model identity or scientific fidelity.",
        ],
    }


def is_hard_issue(message):
    text = str(message)
    soft_markers = ("Text overlaps", "Text may be clipped", "font availability unverified",
                    "Requested font", "jsonschema unavailable", "scope does not match",
                    "source scope referred", "Output contract inferred", "pairwise overlap")
    return not any(marker.casefold() in text.casefold() for marker in soft_markers)


def build_result(ctx, out, figures_payload, figure_meta, issues, raster_inputs, style, assets_record, config_names, metrics,
                 blocking_issues=None, image_generation_record=None):
    out = Path(out)
    blocking_issues = [issue for issue in issues if is_hard_issue(issue)] if blocking_issues is None else list(blocking_issues)
    stored_jobs = None
    if image_generation_record is not None and (out / "image_generation_jobs.json").is_file():
        stored = read_json(out / "image_generation_jobs.json", {})
        if isinstance(stored, dict) and isinstance(stored.get("jobs"), list):
            stored_jobs = stored["jobs"]
    generation = image_generation_summary(ctx, figure_meta, image_generation_record, figures_payload, stored_jobs, out)
    if generation["required"]:
        accepted_sources = set(generation.get("accepted_sources", []))
        for job in generation["jobs"]:
            if job.get("source") in accepted_sources:
                continue
            current = next((call for call in reversed(generation["calls"])
                            if call.get("job_id") == job.get("job_id") and call.get("status") == "completed" and
                            call.get("candidate_output") == job.get("candidate_output")), None)
            if current:
                for error in validate_visual_review(current.get("visual_review"), job):
                    message = f"{job['source']}: {error}"
                    issues.append(message)
                    blocking_issues.append(message)
        write_json(out / "image_generation_jobs.json", {
            "version": 2, "case_id": ctx["case"].get("case_id", ctx["case"].get("caseId", ctx["case"].get("id"))),
            "stage": generation["stage"], "jobs": generation["jobs"],
            "request_budget": generation["request_budget"],
        })
    files = []
    if generation["required"]:
        files.append("image_generation_jobs.json")
    for rel in [config_names["style"], config_names["assets"]]:
        if rel not in files:
            files.append(rel)
    for entry in figures_payload:
        for key_name in ("svg", "png"):
            if entry.get(key_name) and entry[key_name] not in files:
                files.append(entry[key_name])
    for field in ("output_contract",):
        pass
    # Include other contract-required files that we actually wrote (excluding result.json).
    for rel in ctx.get("required_files", []):
        if rel.casefold() == "result.json":
            continue
        p = inside(out, rel)
        if p.is_file() and rel not in files:
            files.append(rel)
    image_files = [entry[k] for entry in figures_payload for k in ("svg", "png")
                   if entry.get(k) and entry[k].lower().endswith((".svg", ".png"))]
    case_id = ctx["case"].get("case_id", ctx["case"].get("caseId", ctx["case"].get("id")))
    labels_by_figure = {entry["source"]: entry.get("labels", []) for entry in figures_payload}
    prompt = style_lock_prompt(style, labels_by_figure, extra_rules=[
        "Honor every case-specific asset-to-figure mapping and count.",
        "Do not add, remove, flip or rewrite scientific content, node counts or connectors.",
    ])
    def partition_issue_lists(values, blocking):
        unique = list(dict.fromkeys(values))
        blocking_set = set(blocking)
        capability_markers = ("raster input preserved", "image generation/edit required", "font availability unverified",
                              "requested font", "jsonschema unavailable", "placeholder", "schema:", "approximate geometry",
                              "no verified png", "editable svg required", "unavailable", "not accepted for every figure")
        limitations = [item for item in unique if item in blocking_set or
                       any(marker in item.casefold() for marker in capability_markers)]
        warnings = [item for item in unique if item not in limitations]
        return limitations, warnings

    initial_limitations, initial_warnings = partition_issue_lists(issues, blocking_issues)
    result = {
        "case_id": case_id,
        "status": "success" if not blocking_issues else "partial",
        "stage": generation["stage"],
        "next_action": "complete" if not blocking_issues and generation["status"] == "completed" else generation["jobs"][0].get("next_action") if generation["jobs"] else "resolve_blocking_issues",
        "ok": not blocking_issues and generation["status"] == "completed",
        "result_json": "result.json",
        "hard_errors": list(dict.fromkeys(blocking_issues)),
        "summary": ("Deterministic baselines and model jobs prepared; image generation/acceptance remains incomplete."
                    if generation["required"] and generation["status"] != "completed" else
                    "Unified {n} figure(s); preserved scientific labels/topology; exported reusable style and asset map."
                    .format(n=len(figures_payload)) if not blocking_issues else
                    "Partial outputs generated; scientific or contract issues require resolution."),
        "image_generation": generation,
        "evidence": evidence_report(ctx, figures_payload, generation),
        "metric_scope": {
            "palette_overlap_ratio": "Visible SVG summary colors only; semantic data/legend colors are preserved separately.",
            "role_style_consistency_ratio": "Shared ordinary node/connector/background/category and text-role style records; not a scientific correctness score.",
            "font_size_variance": "Normalized visible SVG font sizes; not a raster OCR measurement.",
            "stroke_width_variance": "Normalized visible SVG strokes; data-series strokes may intentionally differ.",
            "node_conservation_ratio": "Semantic/heuristic counts; see per-figure raw-XML integrity signatures for exact comparison.",
            "label_conservation_ratio": "Visible SVG text comparison after authorized terminology replacement.",
        },
        "font": ctx.get("font", {}),
        "figures": figures_payload,
        "image_files": image_files,
        "files": files,
        "outputs": files,
        "unified_style": "unified_style.json",
        "reusable_assets_map": "reusable_assets_map.json",
        "style_config": config_names["style"],
        "style_config_path": config_names["style"],
        "asset_mapping": config_names["assets"],
        "asset_map": config_names["assets"],
        "assets_index": [{"id": a["id"], "file": a.get("file"), "required": a.get("required", True),
                          "series_scope": a.get("series_scope", []), "count": a.get("count")}
                         for a in assets_record["assets"]],
        "unified_style_values": style,
        "metrics": metrics,
        "limitations": initial_limitations,
        "warnings": initial_warnings,
        "output_contract": ctx.get("contract", {}),
        "contract": ctx.get("contract", {}),
        "style_lock_prompt": prompt,
        "resources": ctx.get("resources", {}),
        "raster_inputs": raster_inputs,
        "figures_meta": figure_meta,
        "file_manifest": output_file_manifest(out, files),
    }
    generation = result["image_generation"]
    if generation["required"] and generation["status"] != "completed":
        note = "Image generation/edit required but not accepted for every figure; recorded status: " + generation["status"]
        result["limitations"] = list(dict.fromkeys(result["limitations"] + [note]))
        result["status"] = "partial"
        result["stage"] = generation["stage"]
    notes, placeholders = apply_contract_fields(result, ctx, out)
    if notes:
        result["limitations"] = list(dict.fromkeys(result["limitations"] + notes))
    result["contract_placeholder_fields"] = placeholders
    schema_notes = validate_result_schema(result, ctx.get("result_schemas", []))
    if schema_notes:
        schema_limitations, schema_warnings = partition_issue_lists(schema_notes, schema_notes)
        result["limitations"] = list(dict.fromkeys(result["limitations"] + schema_limitations))
        result["warnings"] = list(dict.fromkeys(result["warnings"] + schema_warnings))
    schema_failures = [note for note in schema_notes if note.startswith("Schema:") or note.startswith("Schema validation error:")]
    if placeholders or schema_failures:
        result["status"] = "partial"
        result["stage"] = "CONTRACT_INVALID"
    result["contract_fields_present"] = {field: field in result for field in ctx.get("required_fields", [])}
    result["contract_fields_valid"] = {
        field: (field in result and field not in placeholders and
                not schema_field_errors(result, ctx.get("result_schemas", []), field))
        for field in ctx.get("required_fields", [])
    }
    result["contract_files_present"] = {
        rel: (rel.replace("\\", "/").casefold() == "result.json" or inside(out, rel).is_file())
        for rel in ctx.get("required_files", [])
    }
    result["hard_errors"] = list(dict.fromkeys(blocking_issues + notes + schema_failures))
    generation_incomplete = generation.get("required") and generation.get("status") != "completed"
    if result["hard_errors"] or generation_incomplete or placeholders or schema_failures:
        result["status"] = "partial"
    if placeholders or schema_failures:
        result["stage"] = "CONTRACT_INVALID"
        result["next_action"] = "resolve_contract_errors"
    elif generation_incomplete:
        pending = next((job for job in generation.get("jobs", []) if job.get("source") not in generation.get("accepted_sources", [])), None)
        result["next_action"] = (pending or {}).get("next_action", "complete_image_generation_and_review")
    elif result["hard_errors"]:
        result["next_action"] = "resolve_blocking_issues"
    else:
        result["next_action"] = "complete"
    result["ok"] = (result["status"] == "success" and not result["hard_errors"] and not generation_incomplete and
                    not placeholders and not schema_failures and all(result["contract_files_present"].values()))
    result["file_manifest"] = output_file_manifest(out, files)
    return result


def editable_svg_required(ctx, fig):
    fields = flatten_fields({"figure": fig.get("spec", {}), "case": ctx.get("case", {}),
                             "contract": ctx.get("contract", {})})
    for name in ("editablesvg", "requireeditablesvg", "vectoreditable", "editablevector"):
        if str(fields.get(name, "")).strip().lower() in {"1", "true", "yes", "required"}:
            return True
    return bool(re.search(r"editable\s+(?:scientific\s+)?svg|可编辑\s*(?:科学\s*)?svg", ctx.get("task_text", ""), re.I))


def figure_png_scale(ctx, source):
    fields = flatten_fields({"case": ctx.get("case", {}), "contract": ctx.get("contract", {}),
                             "style": ctx.get("style", {})})
    _, _, width, height = svg_box(parse_svg(Path(source).read_bytes()))
    scale = number(fields.get("pngscale", fields.get("renderscale", 2.0)), 2.0)
    target_width = number(fields.get("pngwidth", fields.get("targetwidth", 0)), 0.0)
    target_height = number(fields.get("pngheight", fields.get("targetheight", 0)), 0.0)
    if target_width > 0 and width > 0:
        scale = target_width / width
    elif target_height > 0 and height > 0:
        scale = target_height / height
    return max(0.1, min(scale, 8.0)), {"requested_scale": scale, "target_width": target_width or None,
                                      "target_height": target_height or None,
                                      "source_width": width, "source_height": height}


def unify(ctx, out):
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    issues = list(ctx.get("warnings", [])) + list(ctx.get("asset_errors", []))
    blocking_issues = list(ctx.get("asset_errors", []))
    style = ctx["style"]
    assets = ctx["assets"]
    assets_record = jsonable_assets(assets, ctx["base"])
    config_names = write_configs(ctx, out, style, assets_record, ctx.get("required_files", []))

    figures_payload = []
    figure_meta = []
    raster_inputs = {}
    before_infos = []
    after_infos = []
    used_assets = set()
    used_counts = {}
    rendering_deadline = time.monotonic() + 180.0
    for fig in ctx["figures"]:
        source = Path(fig["source"])
        entry = ctx["plan"].get(fig["source"], {})
        fig_name = fig["source_name"]
        meta = {"source": fig_name, "kind": fig["kind"], "output_svg": entry.get("svg"),
                "output_png": entry.get("png"), "labels": fig.get("spec", {}).get("labels", [])}
        if fig["kind"] == "svg":
            try:
                original_root = parse_svg(source.read_bytes())
                before = svg_info(original_root)
                root, used, details = transform_svg(source, style, assets, ctx["terms"], fig_name, issues)
                integrity = integrity_report(original_root, root, assets, ctx["terms"])
                layout_warnings = text_layout_warnings(root, ctx.get("font"))
                issues.extend(f"{fig_name}: {message}" for message in layout_warnings)
                if not integrity["ok"]:
                    for message in integrity["errors"]:
                        issues.append(f"{fig_name}: {message}")
                        blocking_issues.append(f"{fig_name}: {message}")
                try:
                    check_links(root)
                except ValueError as exc:
                    issues.append(f"{fig_name}: {exc}")
                    blocking_issues.append(f"{fig_name}: {exc}")
                svg_rel = entry.get("svg") or (source.stem + ".svg")
                png_rel = entry.get("png") or str(Path(svg_rel).with_suffix(".png"))
                svg_path = inside(out, svg_rel)
                png_path = inside(out, png_rel)
                svg_path.parent.mkdir(parents=True, exist_ok=True)
                ET.ElementTree(root).write(svg_path, encoding="utf-8", xml_declaration=True)
                render_scale, render_policy = figure_png_scale(ctx, source)
                engine, preview, notes = render_png(svg_path, png_path, scale=render_scale, deadline=rendering_deadline)
                issues.extend(f"{fig_name}: {note}" for note in notes if note and not note.startswith("cairosvg:"))
                if engine is None:
                    message = f"{fig_name}: no verified PNG preview could be rendered"
                    issues.append(message)
                    blocking_issues.append(message)
                elif engine == "geometry-fallback":
                    message = f"{fig_name}: approximate geometry fallback used; final rendering remains unverified"
                    issues.append(message)
                    blocking_issues.append(message)
                after = svg_info(root)
                if preview and render_policy.get("source_width"):
                    render_policy["actual_scale"] = preview["width"] / render_policy["source_width"]
                before_infos.append(before)
                after_infos.append(after)
                used_assets.update(used)
                for detail in details:
                    used_counts[(detail["asset"], detail["figure"])] = used_counts.get((detail["asset"], detail["figure"]), 0) + 1
                payload = {
                    "id": fig.get("id"),
                    "source": fig_name,
                    "source_path": Path(os.path.relpath(source, ctx["base"])).as_posix(),
                    "integrity": integrity,
                    "layout_warnings": layout_warnings,
                    "svg": svg_rel,
                    "output_svg": svg_rel,
                    "png": png_rel if preview else None,
                    "output_png": png_rel if preview else None,
                    "renderer": engine,
                    "render_policy": render_policy,
                    "preview": preview,
                    "assets": used,
                    "asset_details": details,
                    "labels": after.get("labels", []),
                    "summary": after,
                    "sha256": {"svg": sha256_file(svg_path),
                               "png": sha256_file(png_path) if preview and png_path.is_file() else None},
                }
                figures_payload.append(payload)
                meta.update({"svg": svg_rel, "png": png_rel if preview else None,
                             "renderer": engine, "assets": used})
            except Exception as exc:
                message = f"{fig_name}: {type(exc).__name__}: {exc}"
                issues.append(message)
                blocking_issues.append(message)
                figures_payload.append({"source": fig_name, "svg": entry.get("svg"),
                                        "png": None, "assets": [], "error": str(exc)})
                before_infos.append(None)
                after_infos.append(None)
        else:
            png_rel = entry.get("png") or (source.stem + ".png")
            png_path = inside(out, png_rel)
            png_path.parent.mkdir(parents=True, exist_ok=True)
            convert_to_png(source, png_path)
            try:
                info = image_info(png_path)
            except Exception as exc:
                info = {"error": str(exc)}
                issues.append(f"{fig_name}: raster copy unreadable: {exc}")
            raster_inputs[fig_name] = info
            payload = {
                "id": fig.get("id"),
                "source": fig_name,
                "source_path": Path(os.path.relpath(source, ctx["base"])).as_posix(),
                "png": png_rel,
                "output_png": png_rel,
                "renderer": "raster-copy",
                "preview": info,
                "assets": [],
                "labels": [],
                "summary": {"kind": "raster", **{k: info.get(k) for k in ("width", "height", "sha256")}},
                "sha256": {"png": sha256_file(png_path) if png_path.is_file() else None},
            }
            if entry.get("svg"):
                svg_rel = entry["svg"]
                svg_path = inside(out, svg_rel)
                root = raster_wrapper_svg(png_path)
                svg_path.parent.mkdir(parents=True, exist_ok=True)
                ET.ElementTree(root).write(svg_path, encoding="utf-8", xml_declaration=True)
                payload["svg"] = svg_rel
                payload["output_svg"] = svg_rel
                payload["svg_editability"] = "raster_wrapper_not_editable"
                payload["sha256"]["svg"] = sha256_file(svg_path)
                if editable_svg_required(ctx, fig):
                    message = f"{fig_name}: editable SVG required; a raster wrapper is not an acceptable vector deliverable"
                    issues.append(message)
                    blocking_issues.append(message)
            message = f"{fig_name}: raster input preserved without pixel-level style regeneration; " \
                      "use the image-generation/edit protocol and visual review for full unification"
            issues.append(message)
            blocking_issues.append(message)
            figures_payload.append(payload)
            meta.update({"png": png_rel, "svg": payload.get("svg")})
            before_infos.append(None)
            after_infos.append(None)
        figure_meta.append(meta)

    # Verify required asset usage.
    missing_assets = []
    for asset in assets:
        if not asset.get("required", True):
            continue
        if asset["id"] not in used_assets:
            missing_assets.append(asset["id"])
    if missing_assets:
        message = "Unmatched required assets: " + ", ".join(sorted(missing_assets))
        issues.append(message)
        blocking_issues.append(message)
    # Verify explicit per-figure counts where supplied.
    count_notes = []
    for asset in assets:
        count = asset.get("count")
        if count is None:
            continue
        scope = asset.get("series_scope") or [fig["source_name"] for fig in ctx["figures"]]
        if any(str(token) in {"*", "all", "all_figures"} for token in scope):
            scope = [fig["source_name"] for fig in ctx["figures"]]
        for fig_name in scope:
            actual = used_counts.get((asset["id"], fig_name), 0)
            if actual != int(count):
                count_notes.append(f"Asset {asset['id']} used {actual} time(s) in {fig_name}; required exactly {count}")
    if count_notes:
        issues.extend(count_notes)
        blocking_issues.extend(count_notes)

    metrics = compute_metrics(before_infos, after_infos, ctx["terms"])
    result = build_result(ctx, out, figures_payload, figure_meta, issues, raster_inputs,
                          style, assets_record, config_names, metrics, blocking_issues)
    write_json(out / "result.json", result)
    # Result aliases are exact copies of the final serialization, never separate manifests.
    for rel in ctx.get("required_files", []):
        low = rel.lower()
        if low.endswith(".json") and Path(rel).name.casefold() != "result.json" and "result" in low:
            destination = inside(out, rel)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(out / "result.json", destination)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?")
    parser.add_argument("--input-dir", "--input", "--inputs", dest="base")
    parser.add_argument("output", nargs="?")
    parser.add_argument("--output-dir", "--output", "--out", dest="output_opt")
    parser.add_argument("--case")
    parser.add_argument("--style")
    parser.add_argument("--assets-map", "--assets", dest="assets")
    parser.add_argument("--terms", dest="terms_file")
    args = parser.parse_args(argv)
    base = args.base or args.directory or ("/input" if Path("/input/case.json").is_file() else "/app/input")
    output = args.output_opt or args.output or (
        "/app/output" if (Path("/app").is_dir() or Path("/app/input").exists()) else str(Path(base) / "output"))
    try:
        ctx = load_context(
            base,
            case_arg=args.case,
            output_arg=output,
            style_arg=args.style,
            assets_arg=args.assets,
            terms_arg=args.terms_file,
        )
        result = unify(ctx, output)
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": type(exc).__name__ + ": " + str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
