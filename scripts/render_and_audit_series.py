#!/usr/bin/env python3
"""Audit unified figure series from disk and build result.json from exported files.

Usage:
  python3 render_and_audit_series.py /input /app/output --case /input/case.json \
      --comparison-sheet-out /app/work/series_comparison_sheet.png
  python3 render_and_audit_series.py build-result /input /app/output --case /input/case.json \
      --image-generation-record /app/work/image_generation_record.json

Exit code is non-zero only when hard errors are present. Non-fatal limitations
and warnings are reported while returning 0.
"""
import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.dont_write_bytecode = True

from series_case import collect_required_fields, collect_required_files, load_context
from series_core import (
    SHAPES, TEXT, build_term_replacer, cascade, check_links, inside, is_background, is_edge,
    is_visible_row, key, local, normalize_color, number, parse_svg, png_info, image_info, read_json,
    render_png, semantic_role, preserved_semantic_colors, sha256_file, svg_info, text_layout_warnings, transform_svg, write_json, raster_wrapper_svg,
)
from science_integrity import integrity_report
from model_workflow import accepted_call_for_job, validate_visual_review
from unify_svg_series import (
    apply_contract_fields, build_result, compute_metrics, editable_svg_required, figure_png_scale, jsonable_assets, validate_result_schema,
    write_configs,
)


def edge_signature(root):
    result = []
    for element, ancestors, own, style in cascade(root):
        if not is_visible_row((element, ancestors, own, style)):
            continue
        tag = local(element.tag)
        if tag in {"line", "path", "polyline", "polygon"}:
            result.append((
                [a.get("transform") for a in ancestors],
                [element.get(k) for k in ("id", "d", "points", "x1", "x2", "y1", "y2",
                                           "transform", "marker-start", "marker-mid", "marker-end",
                                           "data-from", "data-to")],
            ))
    return result


def tree_signature(node):
    return (node.tag, sorted(node.items()), (node.text or "").strip(),
            [(tree_signature(child), (child.tail or "").strip()) for child in node])


def style_outliers(root, style, original_root=None):
    palette = {normalize_color(style.get(k)) for k in
               ("primary", "secondary", "accent", "background", "text_color", "node_fill",
                "node_stroke", "edge_color")}
    palette.update(normalize_color(c) for c in style.get("palette", []))
    palette.update(normalize_color(c) for c in style.get("category_colors", {}).values())
    if original_root is not None:
        palette.update(preserved_semantic_colors(original_root))
    palette.update({"none", "transparent"})
    width_values = {number(style.get("stroke_width"), 2.0), number(style.get("edge_width"), 2.0)}
    font_sizes = {str(style.get("font_size")), str(style.get("title_size"))}
    font_sizes.discard("")
    problems = []
    for element, ancestors, own, effective in cascade(root):
        if not is_visible_row((element, ancestors, own, effective)):
            continue
        tag = local(element.tag)
        role = semantic_role(element, effective, ancestors, root)
        if tag in SHAPES | TEXT:
            for prop in ("fill", "stroke"):
                value = normalize_color(effective.get(prop))
                if value not in palette and not value.startswith("url("):
                    problems.append(f"{prop}={value}")
            if role not in {"data_mark", "legend"} and not str(effective.get("stroke", "none")).strip().lower() in {"none", "transparent", ""}:
                actual_width = number(effective.get("stroke-width"), 1.0)
                if not any(abs(actual_width - width) < 1e-6 for width in width_values):
                    problems.append("stroke-width=" + str(effective.get("stroke-width")))
            if tag in TEXT:
                if str(effective.get("font-family")).strip() != str(style.get("font_family")).strip():
                    problems.append("font-family=" + str(effective.get("font-family")))
                size = str(effective.get("font-size")).strip()
                if (tag == "tspan" and (element.get("baseline-shift") or effective.get("baseline-shift"))) or element.get("data-font-scale"):
                    continue
                if size not in font_sizes and abs(number(size) - number(style.get("font_size"))) > 1e-6:
                    problems.append("font-size=" + size)
        for prop in ("stop-color", "background", "background-color", "color", "flood-color"):
            if prop in own:
                value = normalize_color(own[prop])
                if value not in palette:
                    problems.append(prop + "=" + str(value))
    return sorted(set(problems))


def output_files_from_result(result):
    files = []
    for item in result.get("files", []) if isinstance(result.get("files"), list) else []:
        if isinstance(item, str) and item not in files:
            files.append(item)
    return files


def load_image_generation_record(path, out):
    """Validate credential-free calls and bind them to existing candidate/final bytes."""
    if not path:
        return None
    record_path = Path(path).resolve()
    raw = read_json(record_path)
    if not isinstance(raw, dict) or not isinstance(raw.get("calls"), list):
        raise ValueError("Image-generation record must be an object with a calls array")
    record_version = int(raw.get("version") or 1)
    out = Path(out).resolve()
    record = {k: raw.get(k) for k in ("tool", "model", "version", "evidence_type",
                                      "model_request_count_observability")}
    record["calls"] = []
    forbidden = re.compile(r"token|secret|password|credential|api_key|apikey|authorization", re.I)
    def has_credential_key(value):
        if isinstance(value, dict):
            return any(forbidden.search(str(name)) or has_credential_key(child) for name, child in value.items())
        if isinstance(value, list):
            return any(has_credential_key(child) for child in value)
        return False
    for index, item in enumerate(raw["calls"]):
        if not isinstance(item, dict):
            raise ValueError(f"Image-generation call {index} is not an object")
        if has_credential_key(item):
            raise ValueError("Credential-like fields are forbidden in image-generation records")
        source, output = item.get("source"), item.get("output")
        status = item.get("status")
        if not isinstance(source, str) or not isinstance(output, str) or status not in {"completed", "failed"}:
            raise ValueError("Image-generation call requires source, output and explicit valid status")
        if status == "completed" and not (item.get("tool") or record.get("tool")):
            raise ValueError(f"Completed image-generation call {index} lacks a tool name")
        if status == "completed" and record_version >= 2:
            if not item.get("call_id") or not item.get("job_id"):
                raise ValueError(f"Version-2 completed call {index} requires call_id and job_id")
            if not re.fullmatch(r"[0-9a-f]{64}", str(item.get("sha256", ""))):
                raise ValueError(f"Version-2 completed call {index} requires a SHA-256 digest")
        candidate_rel = item.get("candidate_output") or output
        candidate_path = Path(candidate_rel)
        if not candidate_path.is_absolute():
            candidates = [out.parent / "work" / "model_candidates" / candidate_path,
                          record_path.parent / "model_candidates" / candidate_path,
                          record_path.parent / candidate_path, out / candidate_path]
            candidate_path = next((path for path in candidates if path.is_file()), candidates[0])
        final_path = inside(out, output)
        if status == "completed" and record_version >= 2 and not candidate_path.is_file():
            raise ValueError("Version-2 image-generation candidate is missing: " + str(candidate_rel))
        evidence_path = candidate_path if candidate_path.is_file() else final_path
        if status == "completed" and (not evidence_path.is_file() or evidence_path.stat().st_size == 0):
            raise ValueError(f"Image-generation candidate/final output missing or empty: {candidate_rel}")
        actual_sha = sha256_file(evidence_path) if evidence_path.is_file() else None
        if status == "completed" and item.get("sha256") != actual_sha:
            raise ValueError(f"Image-generation output digest mismatch: {candidate_rel}")
        call = dict(item)
        call.update({"source": source, "output": output.replace("\\", "/"), "status": status,
                     "candidate_output": str(candidate_rel).replace("\\", "/"),
                     "final_output": str(item.get("final_output") or output).replace("\\", "/"),
                     "tool": item.get("tool") or record.get("tool"),
                     "model": item.get("model") or record.get("model"), "sha256": actual_sha,
                     "candidate_path": str(evidence_path)})
        record["calls"].append(call)
    return record


def generation_call(record, source, output):
    if not record or not output:
        return None
    normalized = str(output).replace("\\", "/")
    return next((call for call in reversed(record.get("calls", []))
                 if call.get("source") == source and call.get("output") == normalized and call.get("status") == "completed"), None)


def annotate_generation(payload, source_name, record, out, issues, base):
    call = None
    review_job = None
    stored = read_json(Path(out) / "image_generation_jobs.json", {})
    for job in stored.get("jobs", []) if isinstance(stored, dict) else []:
        if job.get("source") != source_name or job.get("output") not in {payload.get("svg"), payload.get("png")}:
            continue
        final_path = inside(out, job.get("output", ""))
        hashes = {job.get("output"): sha256_file(final_path)} if final_path.is_file() else None
        call = accepted_call_for_job(job, record.get("calls", []), hashes)
        if call:
            review_job = job
            break
    if call is None:
        call = (generation_call(record, source_name, payload.get("png")) or
                generation_call(record, source_name, payload.get("svg")))
    if call:
        payload["renderer"] = "image-generation:" + str(call.get("tool") or "external")
        payload["image_generation"] = {name: value for name, value in call.items() if name != "candidate_path"}
        for error in validate_visual_review(call.get("visual_review"), review_job):
            issues.append(f"{source_name}: {error}")
    elif payload.get("kind") == "raster" and payload.get("preview"):
        source_path = Path(base) / payload["source_path"]
        if source_path.is_file() and payload["preview"].get("sha256") != sha256_file(source_path):
            payload["renderer"] = "external-raster-edit-unverified"
            issues.append(f"{source_name}: raster differs from source but has no image-generation record")
    return payload


def promote_reviewed_candidates(ctx, out, record):
    """Promote only fully reviewed candidates; return promoted sources and issues."""
    out = Path(out)
    issues = []
    promoted = []
    jobs_path = out / "image_generation_jobs.json"
    manifest = read_json(jobs_path, {}) if jobs_path.is_file() else {}
    if not record or not isinstance(manifest.get("jobs"), list):
        return promoted, issues
    for job in manifest["jobs"]:
        calls = [call for call in record.get("calls", [])
                 if call.get("job_id") == job.get("job_id") and call.get("status") == "completed" and
                 call.get("call_id") == job.get("derived_from_call_id")]
        if not calls:
            continue
        call = calls[-1]
        candidate = Path(call.get("candidate_path", ""))
        review_errors = validate_visual_review(call.get("visual_review"), job)
        if review_errors:
            issues.extend(f"{job.get('source')}: {error}" for error in review_errors)
            continue
        if not candidate.is_file() or call.get("final_output") != job.get("output"):
            issues.append(f"{job.get('source')}: candidate/final lineage mismatch")
            continue
        digest = sha256_file(candidate)
        if digest != call.get("sha256") or digest != job.get("output_sha256"):
            issues.append(f"{job.get('source')}: candidate digest changed before promotion")
            continue
        if job.get("derived_from_call_id") != call.get("call_id"):
            issues.append(f"{job.get('source')}: call lineage mismatch")
            continue
        final_path = inside(out, job["output"])
        final_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(candidate, final_path)
        if job.get("kind") == "svg":
            preview_rel = job.get("preview") or str(Path(job["output"]).with_suffix(".png"))
            preview_path = inside(out, preview_rel)
            scale = 2.0
            source = next((fig for fig in ctx["figures"] if fig["source_name"] == job.get("source")), None)
            if source:
                scale, _ = figure_png_scale(ctx, source["source"])
            engine, preview, notes = render_png(final_path, preview_path, scale=scale)
            if (engine is None or not preview or engine == "geometry-fallback") and call.get("model_raster_candidate"):
                model_preview = Path(call.get("candidate_path", "")).parent / Path(call["model_raster_candidate"]).name
                if model_preview.is_file():
                    shutil.copyfile(model_preview, preview_path)
                    preview = image_info(preview_path)
                    if preview.get("width") and not preview.get("blank"):
                        engine = "model-raster-preview"
                        job["preview_provenance"] = {"type": "accepted-model-raster",
                                                     "sha256": sha256_file(model_preview),
                                                     "source_call_id": call.get("call_id")}
            if engine is None or not preview or engine == "geometry-fallback":
                issues.append(f"{job.get('source')}: accepted SVG lacks a verified final PNG rendering")
        else:
            source = next((fig for fig in ctx["figures"] if fig["source_name"] == job.get("source")), None)
            if source:
                wrapper = ctx["plan"].get(source["source"], {}).get("svg")
                if wrapper:
                    wrapper_path = inside(out, wrapper)
                    wrapper_path.parent.mkdir(parents=True, exist_ok=True)
                    ET.ElementTree(raster_wrapper_svg(final_path)).write(wrapper_path, encoding="utf-8", xml_declaration=True)
        job.update({"state": "VISUALLY_ACCEPTED", "status": "VISUALLY_ACCEPTED",
                    "next_action": "final_export_audit", "output_sha256": digest})
        promoted.append(job.get("source"))
    write_json(jobs_path, manifest)
    return promoted, issues


def build_result_from_disk(ctx, out, image_generation_record=None):
    out = Path(out).resolve()
    style = ctx["style"]
    assets_record = jsonable_assets(ctx["assets"], ctx["base"])
    config_names = write_configs(ctx, out, style, assets_record, ctx.get("required_files", []))
    promoted, promotion_issues = promote_reviewed_candidates(ctx, out, image_generation_record)
    issues = list(ctx.get("warnings", [])) + promotion_issues
    figures_payload = []
    figure_meta = []
    before_infos = []
    after_infos = []
    raster_inputs = {}
    for fig in ctx["figures"]:
        source = Path(fig["source"])
        entry = ctx["plan"].get(fig["source"], {})
        fig_name = fig["source_name"]
        if fig["kind"] == "svg":
            svg_rel = entry.get("svg") or (source.stem + ".svg")
            png_rel = entry.get("png") or str(Path(svg_rel).with_suffix(".png"))
            svg_path, png_path = inside(out, svg_rel), inside(out, png_rel)
            if not svg_path.is_file():
                issues.append("Missing output SVG: " + svg_rel)
                figures_payload.append({"source": fig_name, "svg": svg_rel, "png": None, "assets": []})
                before_infos.append(None)
                after_infos.append(None)
                continue
            root = parse_svg(svg_path.read_bytes())
            model_call = generation_call(image_generation_record, fig_name, svg_rel)
            integrity = integrity_report(parse_svg(source.read_bytes()), root, ctx["assets"], ctx["terms"],
                                         mode="model" if model_call else "strict")
            layout_warnings = text_layout_warnings(root, ctx.get("font"))
            issues.extend(f"{fig_name}: {message}" for message in integrity["errors"] + layout_warnings)
            after = svg_info(root)
            before_infos.append(svg_info(parse_svg(source.read_bytes())))
            after_infos.append(after)
            preview = png_info(png_path) if png_path.is_file() else None
            _, render_policy = figure_png_scale(ctx, source)
            if preview and render_policy.get("source_width"):
                render_policy["actual_scale"] = preview["width"] / render_policy["source_width"]
            if not preview:
                issues.append("Missing PNG preview: " + png_rel)
            assets_used = [e.get("data-series-icon") for e in root.iter() if e.get("data-series-icon")]
            preview_provenance = None
            if model_call and preview and model_call.get("model_raster_sha256") == preview.get("sha256"):
                preview_provenance = {"type": "accepted-model-raster", "source_call_id": model_call.get("call_id"),
                                      "sha256": model_call.get("model_raster_sha256")}
            payload = {
                "id": fig.get("id"), "source": fig_name,
                "source_path": Path(os.path.relpath(source, ctx["base"])).as_posix(), "kind": "svg",
                "integrity": integrity, "layout_warnings": layout_warnings,
                "svg": svg_rel, "output_svg": svg_rel,
                "png": png_rel if preview else None, "output_png": png_rel if preview else None,
                "renderer": None, "render_policy": render_policy, "preview": preview,
                "preview_provenance": preview_provenance, "assets": assets_used,
                "labels": after.get("labels", []), "summary": after,
                "sha256": {"svg": sha256_file(svg_path),
                           "png": sha256_file(png_path) if preview else None},
            }
            figures_payload.append(annotate_generation(payload, fig_name, image_generation_record, out, issues, ctx["base"]))
            figure_meta.append({"source": fig_name, "kind": "svg", "svg": svg_rel,
                                "png": png_rel if preview else None, "assets": assets_used})
        else:
            png_rel = entry.get("png") or (source.stem + ".png")
            png_path = inside(out, png_rel)
            preview = png_info(png_path) if png_path.is_file() else None
            if not preview:
                issues.append("Missing output raster figure: " + png_rel)
            raster_inputs[fig_name] = preview or {}
            payload = {"id": fig.get("id"), "source": fig_name,
                       "source_path": Path(os.path.relpath(source, ctx["base"])).as_posix(), "kind": "raster",
                       "png": png_rel if preview else None, "output_png": png_rel if preview else None,
                       "renderer": "raster-copy" if preview else None, "preview": preview,
                       "assets": [], "labels": [], "summary": {"kind": "raster", **(preview or {})},
                       "sha256": {"png": sha256_file(png_path) if preview else None}}
            if entry.get("svg") and inside(out, entry["svg"]).is_file():
                payload["svg"] = entry["svg"]
                payload["output_svg"] = entry["svg"]
                wrapper_path = inside(out, entry["svg"])
                payload["sha256"]["svg"] = sha256_file(wrapper_path)
                wrapper_root = parse_svg(wrapper_path.read_bytes())
                if wrapper_root.get("data-series-raster-wrapper"):
                    payload["svg_editability"] = "raster_wrapper_not_editable"
                    if editable_svg_required(ctx, fig):
                        issues.append(f"{fig_name}: editable SVG required; raster wrapper is not acceptable")
            figures_payload.append(annotate_generation(payload, fig_name, image_generation_record, out, issues, ctx["base"]))
            figure_meta.append({"source": fig_name, "kind": "raster", **{k: payload.get(k) for k in ("svg", "png")}})
            before_infos.append(None)
            after_infos.append(None)
    metrics = compute_metrics(before_infos, after_infos, ctx["terms"])
    result_record = None
    if image_generation_record is not None:
        result_record = {name: value for name, value in image_generation_record.items() if name != "calls"}
        result_record["calls"] = [{name: value for name, value in call.items() if name != "candidate_path"}
                                  for call in image_generation_record.get("calls", [])]
    result = build_result(ctx, out, figures_payload, figure_meta, issues, raster_inputs,
                          style, assets_record, config_names, metrics,
                          image_generation_record=result_record)
    write_json(out / "result.json", result)
    for rel in ctx.get("required_files", []):
        if rel.lower().endswith(".json") and Path(rel).name.casefold() != "result.json" and "result" in rel.lower():
            destination = inside(out, rel)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(out / "result.json", destination)
    return result


def contract_errors(ctx, result, out):
    errors = []
    for rel in ctx.get("required_files", []):
        try:
            path = inside(out, rel)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if not path.is_file() or path.stat().st_size == 0:
            errors.append("Required file missing or empty: " + rel)
            continue
        if path.suffix.lower() == ".svg":
            try:
                check_links(parse_svg(path.read_bytes()))
            except Exception as exc:
                errors.append(f"Required SVG invalid ({rel}): {exc}")
        elif path.suffix.lower() == ".png":
            try:
                png_info(path)
            except Exception as exc:
                errors.append(f"Required PNG invalid ({rel}): {exc}")
        elif path.suffix.lower() == ".json":
            if read_json(path) is None:
                errors.append("Required JSON invalid: " + rel)
    placeholders = set(result.get("contract_placeholder_fields", [])) if isinstance(result, dict) else set()
    valid_fields = result.get("contract_fields_valid", {}) if isinstance(result, dict) else {}
    for field in ctx.get("required_fields", []):
        if field not in result:
            errors.append("Required result field missing: " + field)
        elif field in placeholders:
            errors.append("Required result field contains an unresolved placeholder: " + field)
        elif isinstance(valid_fields, dict) and valid_fields.get(field) is False:
            errors.append("Required result field failed schema/type validation: " + field)
    if result.get("status") == "success" and placeholders:
        errors.append("result.json reports success despite unresolved contract placeholders")
    return errors


def comparison_sheet(ctx, out, target, previews=None):
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return ["Pillow unavailable; comparison sheet skipped"]
    target = Path(target)
    if target.suffix.lower() != ".png":
        raise ValueError("Comparison sheet must end with .png")
    out = Path(out).resolve()
    figures = ctx["figures"]
    if previews and len(previews) != len(figures):
        raise ValueError("Expected one preview per figure")
    rows = []
    notes = []
    panels = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for idx, fig in enumerate(figures):
            source = Path(fig["source"])
            entry = ctx["plan"].get(fig["source"], {})
            original_path = None
            if previews:
                original_path = Path(previews[idx])
            elif fig["kind"] == "svg":
                original_path = tmp / f"orig_{idx}.png"
                _, _, notes_render = render_png(source, original_path)
                if not original_path.is_file():
                    original_path = None
                    notes.extend(f"Original render failed: {source.name}: {n}" for n in notes_render[-2:])
            else:
                original_path = source
            output_path = None
            if entry.get("png"):
                candidate = inside(out, entry["png"])
                if candidate.is_file():
                    output_path = candidate
                else:
                    notes.append("Missing unified preview: " + entry["png"])
            rows.append((fig["source_name"], original_path, output_path))
        for name, original_path, output_path in rows:
            pair = []
            for label, path in (("Original", original_path), ("Unified", output_path)):
                if path and Path(path).is_file():
                    try:
                        with Image.open(path) as image:
                            panel = image.convert("RGBA")
                        pair.append((f"{label}: {name}", panel))
                    except Exception as exc:
                        notes.append(f"Cannot read panel {path}: {exc}")
            if pair:
                panels.append(pair)
    if not panels:
        raise ValueError("No readable comparison panels")
    height = 340
    max_cols = max(len(p) for p in panels)
    col_width = []
    for col in range(max_cols):
        widths = []
        for pair in panels:
            if col < len(pair):
                _, image = pair[col]
                widths.append(max(80, round(height * image.width / max(image.height, 1))))
        col_width.append(min(900, max(widths) if widths else 320))
    row_height = height + 40
    sheet = Image.new("RGB", (sum(col_width) + 16 * (max_cols + 1), row_height * len(panels) + 16 * (len(panels) + 1)), "#eef2f6")
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.load_default(size=15)
    except TypeError:
        font = ImageFont.load_default()
    y = 16
    for pair in panels:
        x = 16
        for col, (caption, image) in enumerate(pair):
            width = col_width[col]
            draw.rectangle((x, y, x + width, y + row_height - 8), fill="white")
            draw.text((x + 8, y + 6), caption, fill="#172536", font=font)
            copy = image.copy()
            copy.thumbnail((width - 12, height), Image.Resampling.LANCZOS)
            left = x + (width - copy.width) // 2
            top = y + 30 + (height - copy.height) // 2
            sheet.paste(copy, (left, top), copy)
            x += width + 16
        y += row_height + 16
    target.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(target)
    return notes


def audit(ctx, out):
    out = Path(out).resolve()
    errors = []
    warnings = list(ctx.get("warnings", []))
    figures_report = {}
    result_path = out / "result.json"
    result = read_json(result_path)
    if not isinstance(result, dict):
        errors.append("Missing or invalid output/result.json")
        result = {}
    case_id = ctx["case"].get("case_id", ctx["case"].get("caseId", ctx["case"].get("id")))
    if "case_id" not in result or result.get("case_id") != case_id:
        errors.append(f"result.json case_id mismatch: expected {case_id!r}, got {result.get('case_id')!r}")
    if result and "output_contract" not in result:
        errors.append("result.json missing output_contract")
    errors.extend(contract_errors(ctx, result, out))
    generation = result.get("image_generation", {}) if isinstance(result, dict) else {}
    if generation.get("required") and generation.get("status") != "completed":
        errors.append("Required image generation/edit is incomplete: " + str(generation.get("status")))
    accepted_call_ids = set()
    known_job_ids = {job.get("job_id") for job in generation.get("jobs", []) if isinstance(job, dict)}
    for job in generation.get("jobs", []) if isinstance(generation.get("jobs"), list) else []:
        output_path = inside(out, job.get("output", ""))
        final_hashes = {job.get("output"): sha256_file(output_path)} if output_path.is_file() else None
        accepted = accepted_call_for_job(job, generation.get("calls", []), final_hashes)
        if not accepted:
            errors.append(f"{job.get('source')}: no accepted call exactly matches job/candidate/final/hash/visual review")
        else:
            accepted_call_ids.add(accepted.get("call_id"))
    # Historical failed/superseded/visual-rejected calls must not invalidate the accepted retry.
    for call in generation.get("calls", []) if isinstance(generation.get("calls"), list) else []:
        if not isinstance(call, dict) or call.get("status") != "completed":
            continue
        if call.get("call_id") not in accepted_call_ids:
            if call.get("job_id") in known_job_ids:
                continue
            errors.append("Completed image-generation call is not bound to a declared job: " + str(call.get("call_id")))
            continue
        output_rel = call.get("output")
        try:
            output_path = inside(out, output_rel)
            if not output_path.is_file() or sha256_file(output_path) != call.get("sha256"):
                errors.append("Accepted image-generation output missing or digest changed: " + str(output_rel))
        except Exception as exc:
            errors.append("Invalid image-generation output reference: " + str(exc))
    # Evaluate each figure.
    style = ctx["style"]
    assets = ctx["assets"]
    used_assets = set()
    before_infos, after_infos = [], []
    for fig in ctx["figures"]:
        source = Path(fig["source"])
        entry = ctx["plan"].get(fig["source"], {})
        fig_name = fig["source_name"]
        report = {"source": fig_name, "kind": fig["kind"]}
        try:
            if fig["kind"] == "svg":
                svg_rel = entry.get("svg") or (source.stem + ".svg")
                png_rel = entry.get("png") or str(Path(svg_rel).with_suffix(".png"))
                svg_path, png_path = inside(out, svg_rel), inside(out, png_rel)
                if not svg_path.is_file() or not svg_path.stat().st_size:
                    errors.append(f"{fig_name}: missing output SVG {svg_rel}")
                    before_infos.append(None)
                    after_infos.append(None)
                    continue
                original_root = parse_svg(source.read_bytes())
                actual_root = parse_svg(svg_path.read_bytes())
                model_call = generation_call({"calls": generation.get("calls", [])}, fig_name, svg_rel)
                integrity = integrity_report(original_root, actual_root, assets, ctx["terms"],
                                             mode="model" if model_call else "strict")
                report["integrity"] = integrity
                layout_warnings = text_layout_warnings(actual_root, ctx.get("font"))
                report["layout_warnings"] = layout_warnings
                warnings.extend(f"{fig_name}: {message}" for message in layout_warnings)
                errors.extend(f"{fig_name}: {message}" for message in integrity["errors"])
                check_links(actual_root)
                before, after = svg_info(original_root), svg_info(actual_root)
                before_infos.append(before)
                after_infos.append(after)
                report["before"] = {k: before.get(k) for k in ("node_count", "edge_count", "direction", "viewBox", "width", "height")}
                report["after"] = {k: after.get(k) for k in ("node_count", "edge_count", "direction", "viewBox", "width", "height")}
                for field in ("viewBox", "width", "height", "node_count", "edge_count", "direction"):
                    if model_call and field in {"node_count", "edge_count", "direction"}:
                        continue
                    if before.get(field) != after.get(field):
                        errors.append(f"{fig_name}: {field} changed ({before.get(field)!r} -> {after.get(field)!r})")
                if not model_call and edge_signature(original_root) != edge_signature(actual_root):
                    errors.append(f"{fig_name}: connector/arrow geometry changed")
                replacer = build_term_replacer(ctx["terms"])
                expected_labels = [replacer(label) for label in before.get("labels", [])]
                labels_match = (sorted(expected_labels) == sorted(after.get("labels", [])) if model_call
                                else expected_labels == after.get("labels", []))
                if not labels_match:
                    errors.append(f"{fig_name}: scientific text or qualifiers changed")
                outliers = style_outliers(actual_root, style, original_root)
                if outliers:
                    errors.append(f"{fig_name}: style outliers: " + ", ".join(outliers[:20]))
                if not model_call:
                    # Only deterministic/manual non-model output should resemble a fresh transform.
                    fresh, _, _ = transform_svg(source, style, assets, ctx["terms"], fig_name, [])
                    if tree_signature(fresh) != tree_signature(actual_root):
                        warnings.append(f"{fig_name}: output SVG differs from fresh deterministic transform (manual edit or renderer variation)")
                actual_assets = [e.get("data-series-icon") for e in actual_root.iter() if e.get("data-series-icon")]
                used_assets.update(actual_assets)
                report["assets"] = actual_assets
                row = next((r for r in result.get("figures", []) if r.get("source") == fig_name), None)
                if not isinstance(row, dict):
                    errors.append(f"{fig_name}: missing from result.figures")
                else:
                    if row.get("svg") != svg_rel:
                        errors.append(f"{fig_name}: result.figures svg path mismatch")
                    if row.get("png") != (png_rel if png_path.is_file() else None):
                        errors.append(f"{fig_name}: result.figures png path mismatch")
                    if row.get("assets") is not None and sorted(row.get("assets")) != sorted(actual_assets):
                        errors.append(f"{fig_name}: result.figures assets mismatch")
                    if row.get("labels") is not None and row.get("labels") != after.get("labels"):
                        errors.append(f"{fig_name}: result.figures labels mismatch")
                if not png_path.is_file():
                    errors.append(f"{fig_name}: missing PNG preview {png_rel}")
                else:
                    preview = png_info(png_path)
                    report["preview"] = {"width": preview.get("width"), "height": preview.get("height"),
                                         "blank": preview.get("blank"), "sha256": preview.get("sha256")}
                    if preview.get("blank"):
                        errors.append(f"{fig_name}: blank PNG preview")
                    _, render_policy = figure_png_scale(ctx, source)
                    target_width = render_policy.get("target_width")
                    target_height = render_policy.get("target_height")
                    if target_width and preview.get("width") != round(target_width):
                        errors.append(f"{fig_name}: PNG width {preview.get('width')} != requested {round(target_width)}")
                    if target_height and preview.get("height") != round(target_height):
                        errors.append(f"{fig_name}: PNG height {preview.get('height')} != requested {round(target_height)}")
                    if row and isinstance(row.get("preview"), dict) and row["preview"].get("sha256") != preview.get("sha256"):
                        errors.append(f"{fig_name}: result.figures preview digest mismatch")
                    if row and row.get("preview_provenance", {}) is not None:
                        provenance = row.get("preview_provenance", {})
                        if provenance.get("type") == "accepted-model-raster" and provenance.get("sha256") != preview.get("sha256"):
                            errors.append(f"{fig_name}: model-raster preview provenance digest mismatch")
                    if row and row.get("renderer") in {None, "geometry-fallback"}:
                        warnings.append(f"{fig_name}: preview rendered by {row.get('renderer')}; verify visually")
            else:
                png_rel = entry.get("png") or (source.stem + ".png")
                png_path = inside(out, png_rel)
                if not png_path.is_file():
                    errors.append(f"{fig_name}: missing output raster {png_rel}")
                else:
                    original_info = image_info(source)
                    output_info = image_info(png_path)
                    report["before"] = original_info
                    report["after"] = output_info
                    if output_info.get("blank"):
                        errors.append(f"{fig_name}: blank output raster")
                    raster_job = next((item for item in generation.get("jobs", [])
                                       if item.get("source") == fig_name and item.get("output") == png_rel), {})
                    expected_width = round(raster_job["target_width"]) if raster_job.get("target_width") else original_info.get("width")
                    expected_height = round(raster_job["target_height"]) if raster_job.get("target_height") else original_info.get("height")
                    if raster_job.get("target_width") and not raster_job.get("target_height") and original_info.get("width"):
                        expected_height = round(original_info.get("height") * raster_job["target_width"] / original_info["width"])
                    if raster_job.get("target_height") and not raster_job.get("target_width") and original_info.get("height"):
                        expected_width = round(original_info.get("width") * raster_job["target_height"] / original_info["height"])
                    if (output_info.get("width"), output_info.get("height")) != (expected_width, expected_height):
                        errors.append(f"{fig_name}: raster dimensions {(output_info.get('width'), output_info.get('height'))} != target {(expected_width, expected_height)}")
                    call = generation_call(generation, fig_name, png_rel)
                    unchanged = original_info.get("sha256") == output_info.get("sha256")
                    if unchanged:
                        if call:
                            errors.append(f"{fig_name}: completed image-generation call did not change the raster")
                        else:
                            warnings.append(f"{fig_name}: raster output is unchanged; pixel-level style regeneration not performed")
                    elif not call:
                        warnings.append(f"{fig_name}: externally modified raster has no image-generation record; visual verification required")
                    else:
                        job = next((item for item in generation.get("jobs", []) if item.get("job_id") == call.get("job_id")), {})
                        for error in validate_visual_review(call.get("visual_review"), job):
                            errors.append(f"{fig_name}: {error}")
                        reviews = call.get("visual_review", {}).get("asset_reviews", [])
                        observed_assets = []
                        for review in reviews if isinstance(reviews, list) else []:
                            if isinstance(review, dict) and review.get("confirmed") is True:
                                observed_assets.extend([review.get("asset_id")] * int(review.get("observed_count", 0)))
                        report["assets"] = observed_assets
                        used_assets.update(observed_assets)
                if entry.get("svg"):
                    svg_path = inside(out, entry["svg"])
                    if not svg_path.is_file():
                        errors.append(f"{fig_name}: missing raster wrapper SVG {entry['svg']}")
                    else:
                        try:
                            wrapper_root = parse_svg(svg_path.read_bytes())
                            check_links(wrapper_root)
                            expected_root = raster_wrapper_svg(png_path)
                            actual_hrefs = sorted(element.get("href", "") for element in wrapper_root.iter() if local(element.tag) == "image")
                            expected_hrefs = sorted(element.get("href", "") for element in expected_root.iter() if local(element.tag) == "image")
                            if actual_hrefs != expected_hrefs:
                                errors.append(f"{fig_name}: raster wrapper does not embed current PNG bytes")
                            if editable_svg_required(ctx, fig) and wrapper_root.get("data-series-raster-wrapper"):
                                errors.append(f"{fig_name}: editable SVG required; raster wrapper is not acceptable")
                        except Exception as exc:
                            errors.append(f"{fig_name}: invalid wrapper SVG: {exc}")
                before_infos.append(None)
                after_infos.append(None)
        except Exception as exc:
            errors.append(f"{fig_name}: {type(exc).__name__}: {exc}")
            before_infos.append(None)
            after_infos.append(None)
        figures_report[fig_name] = report
    missing_assets = [a["id"] for a in assets if a.get("required", True) and a["id"] not in used_assets]
    if missing_assets:
        errors.append("Required assets not used: " + ", ".join(sorted(missing_assets)))
    for index, fig in enumerate(ctx["figures"]):
        fig_name = fig["source_name"]
        tokens = {key(token) for token in (fig_name, fig.get("stem"), fig.get("id"), str(index + 1)) if token}
        actual_assets = figures_report.get(fig_name, {}).get("assets", [])
        for asset_id in actual_assets:
            asset = next((item for item in assets if item["id"] == asset_id), None)
            if asset is None:
                errors.append(f"{fig_name}: undeclared asset {asset_id}")
                continue
            scope = asset.get("series_scope", [])
            if scope and not any(str(token) in {"*", "all", "all_figures"} or key(token) in tokens for token in scope):
                errors.append(f"{fig_name}: asset {asset_id} used outside its declared scope")
    for asset in assets:
        count = asset.get("count")
        if count is None:
            continue
        scope = asset.get("series_scope") or [fig["source_name"] for fig in ctx["figures"]]
        if any(str(token) in {"*", "all", "all_figures"} for token in scope):
            scope = [fig["source_name"] for fig in ctx["figures"]]
        for fig_name in scope:
            actual = figures_report.get(fig_name, {}).get("assets", []).count(asset["id"])
            if actual != int(count):
                errors.append(f"Asset {asset['id']} used {actual} time(s) in {fig_name}; required exactly {count}")
    # Result file list consistency.
    if result:
        listed = set(output_files_from_result(result))
        for rel in ctx.get("required_files", []):
            if rel.casefold() != "result.json" and rel not in listed:
                warnings.append("Contract-required file not listed in result.files: " + rel)
        for entry in result.get("figures", []):
            if isinstance(entry, dict):
                for field in ("svg", "png"):
                    rel = entry.get(field)
                    if isinstance(rel, str) and rel and not inside(out, rel).is_file():
                        errors.append(f"result.figures references missing file: {rel}")
    manifest = result.get("file_manifest", {}) if isinstance(result, dict) else {}
    if isinstance(manifest, dict):
        for rel, recorded in manifest.items():
            if rel == "result.json" or not isinstance(recorded, dict):
                errors.append("file_manifest must not contain a self-referential result.json hash")
                continue
            path = inside(out, rel)
            if not path.is_file():
                errors.append("file_manifest references missing file: " + rel)
            elif recorded.get("bytes") != path.stat().st_size or recorded.get("sha256") != sha256_file(path):
                errors.append("file_manifest bytes/digest mismatch: " + rel)
    recomputed = compute_metrics(before_infos, after_infos, ctx["terms"])
    if isinstance(result.get("metrics"), dict):
        for k, v in recomputed.items():
            if k in result["metrics"] and isinstance(v, (int, float)):
                old = result["metrics"].get(k)
                if not isinstance(old, (int, float)) or abs(float(old) - float(v)) > 1e-6:
                    errors.append(f"result.metrics[{k}] differs from fresh audit ({old!r} vs {v!r})")
    schema_notes = validate_result_schema(result, ctx.get("result_schemas", []))
    for note in schema_notes:
        if note.startswith("Schema:") or note.startswith("Schema validation error:"):
            errors.append(note)
        else:
            warnings.append(note)
    warnings = list(dict.fromkeys(warnings))
    errors = list(dict.fromkeys(errors))
    return {
        "ok": not errors,
        "case_id": case_id,
        "errors": errors,
        "warnings": warnings,
        "figures": figures_report,
        "metrics": recomputed,
        "evidence": {
            "scientific_integrity": {name: row.get("integrity") for name, row in figures_report.items()},
            "layout_warnings": {name: row.get("layout_warnings", []) for name, row in figures_report.items()},
            "font": ctx.get("font", {}),
            "renderers": {str(row.get("source")): row.get("renderer") for row in result.get("figures", [])
                          if isinstance(row, dict)},
            "visual_review": generation.get("visual_review", {}),
            "heuristic_limitations": "Style metrics are visible-SVG heuristics; raw-XML signatures and visual review are separate evidence.",
        },
        "contract_fields_present": {f: f in result for f in ctx.get("required_fields", [])},
        "contract_fields_valid": result.get("contract_fields_valid", {}),
        "contract_placeholder_fields": result.get("contract_placeholder_fields", []),
        "contract_files_present": {rel: inside(out, rel).is_file() for rel in ctx.get("required_files", [])},
    }


def update_final_stage(ctx, out, stage):
    out = Path(out)
    result = read_json(out / "result.json")
    if not isinstance(result, dict):
        return
    result["stage"] = stage
    result["next_action"] = "complete" if stage == "AUDITED" else "resolve_audit_errors"
    generation = result.get("image_generation", {})
    if isinstance(generation, dict):
        generation["stage"] = stage
        for job in generation.get("jobs", []):
            job["state"] = stage
            job["status"] = stage
            job["next_action"] = result["next_action"]
    jobs_path = out / "image_generation_jobs.json"
    manifest = read_json(jobs_path, {}) if jobs_path.is_file() else {}
    if isinstance(manifest.get("jobs"), list):
        manifest["stage"] = stage
        for job in manifest["jobs"]:
            job["state"] = stage
            job["status"] = stage
            job["next_action"] = result["next_action"]
        write_json(jobs_path, manifest)
        result.setdefault("file_manifest", {})["image_generation_jobs.json"] = {
            "bytes": jobs_path.stat().st_size, "sha256": sha256_file(jobs_path)}
    result["evidence"]["final_audit"] = "audit_report.json"
    write_json(out / "result.json", result)
    for rel in ctx.get("required_files", []):
        if rel.lower().endswith(".json") and Path(rel).name.casefold() != "result.json" and "result" in rel.lower():
            shutil.copyfile(out / "result.json", inside(out, rel))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    mode = "audit"
    if argv and argv[0] in {"audit", "build-result"}:
        mode = argv.pop(0)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?")
    parser.add_argument("--input-dir", "--input", "--inputs", dest="base")
    parser.add_argument("output", nargs="?")
    parser.add_argument("--output-dir", "--output", "--out", dest="output_opt")
    parser.add_argument("--case")
    parser.add_argument("--style")
    parser.add_argument("--assets-map", "--assets", dest="assets")
    parser.add_argument("--terms", dest="terms_file")
    parser.add_argument("--comparison-sheet-out", nargs="?", const="series_comparison_sheet.png")
    parser.add_argument("--image-generation-record", help="JSON record of actual external image-generation/edit calls")
    parser.add_argument("--preview-pngs", nargs="+")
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
        if mode == "build-result":
            generation_record = load_image_generation_record(args.image_generation_record, output)
            build_result_from_disk(ctx, output, generation_record)
        extra_warnings = []
        sheet_path = None
        if args.comparison_sheet_out:
            sheet_path = Path(args.comparison_sheet_out)
            if sheet_path.parent == Path("."):
                sheet_path = Path(output) / sheet_path
            extra_warnings.extend(comparison_sheet(ctx, output, sheet_path, args.preview_pngs))
        report = audit(ctx, output)
        if mode == "build-result":
            update_final_stage(ctx, output, "AUDITED" if not report["errors"] else "FINAL_EXPORTED")
            # Re-audit the actual final serialization and job states.
            report = audit(ctx, output)
        report["warnings"] = list(dict.fromkeys(report["warnings"] + extra_warnings))
        if sheet_path:
            report["comparison_sheet"] = str(sheet_path)
        report["final_stage"] = "AUDITED" if mode == "build-result" and not report["errors"] else "FINAL_EXPORTED"
        write_json(Path(output) / "audit_report.json", report)
        print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
        return 0 if not report["errors"] else 1
    except Exception as exc:
        print(json.dumps({"ok": False, "errors": [type(exc).__name__ + ": " + str(exc)], "warnings": []},
                         ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
