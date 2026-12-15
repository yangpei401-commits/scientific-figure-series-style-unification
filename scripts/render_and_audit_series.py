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
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.dont_write_bytecode = True

from series_case import collect_required_fields, collect_required_files, load_context
from series_core import (
    SHAPES, TEXT, build_term_replacer, cascade, check_links, inside, is_background, is_edge,
    is_visible_row, key, local, normalize_color, number, parse_svg, png_info, read_json,
    render_png, semantic_role, preserved_semantic_colors, sha256_file, svg_info, text_layout_warnings, transform_svg, write_json,
)
from science_integrity import integrity_report
from unify_svg_series import (
    apply_contract_fields, build_result, compute_metrics, figure_png_scale, jsonable_assets, validate_result_schema,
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
    """Validate a credential-free record of actual external image-edit calls."""
    if not path:
        return None
    raw = read_json(Path(path))
    if not isinstance(raw, dict) or not isinstance(raw.get("calls"), list):
        raise ValueError("Image-generation record must be an object with a calls array")
    out = Path(out).resolve()
    record = {"tool": raw.get("tool"), "model": raw.get("model"), "calls": []}
    for index, item in enumerate(raw["calls"]):
        if not isinstance(item, dict):
            raise ValueError(f"Image-generation call {index} is not an object")
        for name in item:
            if any(word in str(name).casefold() for word in ("token", "secret", "password", "credential", "api_key", "apikey")):
                raise ValueError("Credential-like fields are forbidden in image-generation records")
        source, output = item.get("source"), item.get("output")
        status = item.get("status", "completed")
        if not isinstance(source, str) or not isinstance(output, str) or status not in {"completed", "failed"}:
            raise ValueError(f"Image-generation call {index} requires source, output and valid status")
        output_path = inside(out, output)
        if status == "completed":
            if not item.get("tool") and not record.get("tool"):
                raise ValueError(f"Completed image-generation call {index} lacks a tool name")
            if not output_path.is_file() or output_path.stat().st_size == 0:
                raise ValueError(f"Image-generation output missing or empty: {output}")
        actual_sha = sha256_file(output_path) if output_path.is_file() else None
        if item.get("sha256") and item["sha256"] != actual_sha:
            raise ValueError(f"Image-generation output digest mismatch: {output}")
        call = {"source": source, "output": output.replace("\\", "/"), "status": status,
                "tool": item.get("tool") or record.get("tool"), "model": item.get("model") or record.get("model"),
                "sha256": actual_sha}
        if isinstance(item.get("visual_review"), dict):
            call["visual_review"] = {str(k): bool(v) for k, v in item["visual_review"].items()}
        record["calls"].append(call)
    return record


def generation_call(record, source, output):
    if not record or not output:
        return None
    normalized = str(output).replace("\\", "/")
    return next((call for call in record.get("calls", [])
                 if call.get("source") == source and call.get("output") == normalized and call.get("status") == "completed"), None)


def annotate_generation(payload, source_name, record, out, issues, base):
    call = (generation_call(record, source_name, payload.get("png")) or
            generation_call(record, source_name, payload.get("svg")))
    if call:
        payload["renderer"] = "image-generation:" + str(call.get("tool") or "external")
        payload["image_generation"] = call
        if not call.get("visual_review"):
            issues.append(f"{source_name}: image-generated output still requires visual scientific-content review")
    elif payload.get("kind") == "raster" and payload.get("preview"):
        source_path = Path(base) / payload["source_path"]
        if source_path.is_file() and payload["preview"].get("sha256") != sha256_file(source_path):
            payload["renderer"] = "external-raster-edit-unverified"
            issues.append(f"{source_name}: raster differs from source but has no image-generation record")
    return payload


def build_result_from_disk(ctx, out, image_generation_record=None):
    out = Path(out).resolve()
    style = ctx["style"]
    assets_record = jsonable_assets(ctx["assets"], ctx["base"])
    config_names = write_configs(ctx, out, style, assets_record, ctx.get("required_files", []))
    issues = list(ctx.get("warnings", []))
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
            integrity = integrity_report(parse_svg(source.read_bytes()), root, ctx["assets"], ctx["terms"])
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
            payload = {
                "id": fig.get("id"), "source": fig_name,
                "source_path": Path(os.path.relpath(source, ctx["base"])).as_posix(), "kind": "svg",
                "integrity": integrity, "layout_warnings": layout_warnings,
                "svg": svg_rel, "output_svg": svg_rel,
                "png": png_rel if preview else None, "output_png": png_rel if preview else None,
                "renderer": None, "render_policy": render_policy, "preview": preview, "assets": assets_used,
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
                payload["sha256"]["svg"] = sha256_file(inside(out, entry["svg"]))
            figures_payload.append(annotate_generation(payload, fig_name, image_generation_record, out, issues, ctx["base"]))
            figure_meta.append({"source": fig_name, "kind": "raster", **{k: payload.get(k) for k in ("svg", "png")}})
            before_infos.append(None)
            after_infos.append(None)
    metrics = compute_metrics(before_infos, after_infos, ctx["terms"])
    result = build_result(ctx, out, figures_payload, figure_meta, issues, raster_inputs,
                          style, assets_record, config_names, metrics,
                          image_generation_record=image_generation_record)
    write_json(out / "result.json", result)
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
    for job in generation.get("jobs", []) if isinstance(generation.get("jobs"), list) else []:
        call = next((item for item in generation.get("calls", []) if item.get("source") == job.get("source") and
                     item.get("output") == job.get("output") and item.get("status") == "completed"), None)
        if call and not call.get("visual_review"):
            errors.append(f"{job.get('source')}: completed image generation has no visual review")
    for call in generation.get("calls", []) if isinstance(generation.get("calls"), list) else []:
        if isinstance(call, dict) and call.get("status") == "completed":
            output_rel = call.get("output")
            try:
                output_path = inside(out, output_rel)
                if not output_path.is_file() or sha256_file(output_path) != call.get("sha256"):
                    errors.append("Image-generation output missing or digest changed: " + str(output_rel))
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
                integrity = integrity_report(original_root, actual_root, assets, ctx["terms"])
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
                    if before.get(field) != after.get(field):
                        errors.append(f"{fig_name}: {field} changed ({before.get(field)!r} -> {after.get(field)!r})")
                if edge_signature(original_root) != edge_signature(actual_root):
                    errors.append(f"{fig_name}: connector/arrow geometry changed")
                replacer = build_term_replacer(ctx["terms"])
                expected_labels = [replacer(label) for label in before.get("labels", [])]
                if expected_labels != after.get("labels", []):
                    errors.append(f"{fig_name}: scientific text or qualifiers changed")
                outliers = style_outliers(actual_root, style, original_root)
                if outliers:
                    errors.append(f"{fig_name}: style outliers: " + ", ".join(outliers[:20]))
                # Check fresh deterministic transform matches output (warning only, allows manual improvements).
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
                    if row and row.get("renderer") in {None, "geometry-fallback"}:
                        warnings.append(f"{fig_name}: preview rendered by {row.get('renderer')}; verify visually")
            else:
                png_rel = entry.get("png") or (source.stem + ".png")
                png_path = inside(out, png_rel)
                if not png_path.is_file():
                    errors.append(f"{fig_name}: missing output raster {png_rel}")
                else:
                    original_info = png_info(source)
                    output_info = png_info(png_path)
                    report["before"] = original_info
                    report["after"] = output_info
                    if output_info.get("blank"):
                        errors.append(f"{fig_name}: blank output raster")
                    if (original_info.get("width"), original_info.get("height")) != (output_info.get("width"), output_info.get("height")):
                        errors.append(f"{fig_name}: raster dimensions changed")
                    call = generation_call(generation, fig_name, png_rel)
                    unchanged = original_info.get("sha256") == output_info.get("sha256")
                    if unchanged:
                        if call:
                            errors.append(f"{fig_name}: completed image-generation call did not change the raster")
                        else:
                            warnings.append(f"{fig_name}: raster output is unchanged; pixel-level style regeneration not performed")
                    elif not call:
                        warnings.append(f"{fig_name}: externally modified raster has no image-generation record; visual verification required")
                    elif not call.get("visual_review"):
                        warnings.append(f"{fig_name}: image-generated raster requires visual scientific-content verification")
                if entry.get("svg"):
                    svg_path = inside(out, entry["svg"])
                    if not svg_path.is_file():
                        errors.append(f"{fig_name}: missing raster wrapper SVG {entry['svg']}")
                    else:
                        try:
                            check_links(parse_svg(svg_path.read_bytes()))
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
        for fig_name in asset.get("series_scope") or [fig["source_name"] for fig in ctx["figures"]]:
            if fig_name in {"*", "all", "all_figures"}:
                continue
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
    recomputed = compute_metrics(before_infos, after_infos, ctx["terms"])
    if isinstance(result.get("metrics"), dict):
        for k, v in recomputed.items():
            if k in result["metrics"] and isinstance(v, (int, float)):
                old = result["metrics"].get(k)
                if not isinstance(old, (int, float)) or abs(float(old) - float(v)) > 1e-6:
                    warnings.append(f"result.metrics[{k}] differs from fresh audit ({old!r} vs {v!r})")
    schema_notes = validate_result_schema(result, ctx.get("result_schemas", []))
    for note in schema_notes:
        if note.startswith("Schema:"):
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
        report["warnings"] = list(dict.fromkeys(report["warnings"] + extra_warnings))
        if sheet_path:
            report["comparison_sheet"] = str(sheet_path)
        print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
        return 0 if not report["errors"] else 1
    except Exception as exc:
        print(json.dumps({"ok": False, "errors": [type(exc).__name__ + ": " + str(exc)], "warnings": []},
                         ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
