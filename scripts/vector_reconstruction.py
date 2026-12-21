"""Derive an editable vector candidate from a model raster and a deterministic SVG baseline.

The source SVG remains the authority for scientific geometry and text. The model raster is
style evidence, not an embedded substitute for editable vector content. Optional recipes may
only override visual style fields supported by normalize_style/paint_svg.
"""
from pathlib import Path
import xml.etree.ElementTree as ET

from series_core import (image_info, normalize_style, paint_svg, parse_svg, sha256_file,
                         svg_info)
from science_integrity import integrity_report


def reconstruct_editable_svg(*, source_svg, baseline_svg, model_raster, output_svg,
                              assets=(), terms=None, base_style=None, recipe=None,
                              aspect_tolerance=0.03):
    source_svg, baseline_svg = Path(source_svg), Path(baseline_svg)
    model_raster, output_svg = Path(model_raster), Path(output_svg)
    raster = image_info(model_raster)
    if raster.get("blank"):
        raise ValueError("Model raster is blank")
    if not raster.get("width") or not raster.get("height"):
        raise ValueError("Model raster dimensions are unavailable")
    if recipe is not None and not isinstance(recipe, dict):
        raise ValueError("Vector reconstruction recipe must be an object")
    tolerance = float(aspect_tolerance)
    if recipe and "aspect_tolerance" in recipe:
        tolerance = recipe.get("aspect_tolerance")
    if (not isinstance(tolerance, (int, float)) or isinstance(tolerance, bool)
            or tolerance < 0 or tolerance > 0.25):
        raise ValueError("aspect_tolerance must be between 0 and 0.25")
    source_root = parse_svg(source_svg.read_bytes())
    baseline_root = parse_svg(baseline_svg.read_bytes())
    source_info = svg_info(source_root)
    if source_info.get("width") and source_info.get("height"):
        expected_ratio = float(source_info["width"]) / float(source_info["height"])
        actual_ratio = raster["width"] / raster["height"]
        if expected_ratio > 0 and abs(actual_ratio / expected_ratio - 1.0) > tolerance:
            raise ValueError(f"Model raster aspect ratio differs from source: {actual_ratio:.5f} vs {expected_ratio:.5f}")
    if recipe:
        forbidden = {"geometry", "labels", "terms", "topology", "nodes", "edges", "assets", "viewBox", "width", "height"}
        supplied = set(recipe.get("style", recipe)) if isinstance(recipe.get("style", recipe), dict) else set()
        if supplied & forbidden:
            raise ValueError("Vector reconstruction recipe may only contain visual style fields")
        style_fields = {k: v for k, v in (recipe.get("style", recipe) if isinstance(recipe.get("style", recipe), dict) else {}).items()
                        if k != "aspect_tolerance"}
        merged = dict(base_style or {})
        merged.update(style_fields)
        style = normalize_style(merged, reference_info=svg_info(baseline_root))
        paint_svg(baseline_root, style)
    baseline_root.set("data-editability", "editable-vector")
    baseline_root.set("data-derivation", "model-raster-reviewed-vector-baseline")
    baseline_root.set("data-model-raster-sha256", sha256_file(model_raster))
    output_svg.parent.mkdir(parents=True, exist_ok=True)
    output_svg.write_bytes(b'<?xml version="1.0" encoding="UTF-8"?>\n' +
                           ET.tostring(baseline_root, encoding="utf-8", xml_declaration=False))
    strict = integrity_report(source_root, parse_svg(output_svg.read_bytes()), assets, terms or {}, mode="strict")
    if not strict["ok"]:
        output_svg.unlink(missing_ok=True)
        raise ValueError("Vector reconstruction violated scientific integrity: " + "; ".join(strict["errors"][:4]))
    return {"output": output_svg.name, "sha256": sha256_file(output_svg),
            "model_raster_sha256": sha256_file(model_raster),
            "model_raster": {"width": raster["width"], "height": raster["height"]},
            "derivation": "model-raster-reviewed-vector-baseline",
            "editability": "editable-vector", "strict_integrity": strict}
