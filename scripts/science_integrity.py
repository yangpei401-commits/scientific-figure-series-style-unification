"""Independent raw-XML integrity checks for scientific SVG content.

This module deliberately avoids the transformer's node/edge heuristics. It compares
scientific geometry and text before/after style changes while excluding declared
asset placeholders and embedded asset payloads.
"""
import hashlib
import json
import re
from pathlib import Path

from series_core import XLINK_HREF, build_term_replacer, local

GEOMETRY_ATTRS = (
    "d", "points", "x", "y", "x1", "x2", "y1", "y2", "cx", "cy", "r", "rx", "ry",
    "width", "height", "transform", "viewBox", "preserveAspectRatio", "marker-start",
    "marker-mid", "marker-end", "data-from", "data-to", "refX", "refY", "markerWidth",
    "markerHeight", "orient",
)
SHAPE_TAGS = {"rect", "circle", "ellipse", "path", "line", "polyline", "polygon", "use"}
SKIP_TAGS = {"style", "metadata", "desc", "title"}


def _key(value):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", str(value).casefold())


def _aliases(assets):
    result = set()
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        for value in [asset.get("id"), *asset.get("aliases", [])]:
            if value:
                result.add(_key(value))
    result.discard("")
    return result


def _element_names(element):
    values = []
    for name, value in element.items():
        if local(name).lower() in {"id", "class", "label", "data-name", "data-asset", "data-icon",
                                   "data-node", "data-label", "role"}:
            values.extend(str(value).split())
    href = element.get("href", element.get(XLINK_HREF, ""))
    if href and not href.startswith("data:"):
        values.append(Path(href.split("#")[0]).stem)
    return {_key(value) for value in values if _key(value)}


def _is_asset_placeholder(element, aliases):
    tag = local(element.tag)
    href = element.get("href", element.get(XLINK_HREF, ""))
    if tag in {"image", "use"} and href and not href.startswith("#") and not href.startswith("data:"):
        return True
    if tag in {"rect", "circle", "ellipse", "image", "use"}:
        return bool(_element_names(element) & aliases)
    return False


def _is_background(root, element):
    if local(element.tag) != "rect":
        return False
    role = " ".join([element.get("data-role", ""), element.get("id", ""), element.get("class", "")]).lower()
    if re.search(r"data|heatmap|plot|series", role):
        return False
    if re.search(r"background|backdrop|canvas|\bbg\b", role):
        return True
    values = re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", root.get("viewBox", ""))
    if len(values) != 4:
        return False
    x0, y0, width, height = map(float, values)
    try:
        x = float(element.get("x", "0"))
        y = float(element.get("y", "0"))
        w = element.get("width", "")
        h = element.get("height", "")
        width_match = w == "100%" or abs(float(w) - width) < 1e-9
        height_match = h == "100%" or abs(float(h) - height) < 1e-9
        return width_match and height_match and abs(x - x0) < 1e-9 and abs(y - y0) < 1e-9
    except ValueError:
        return False


def scientific_signature(root, assets=(), terms=None):
    """Return ordered scientific element signatures from raw XML."""
    replacer = build_term_replacer(terms or {})
    aliases = _aliases(assets)
    entries = []

    def walk(element, ancestors, in_asset=False):
        in_asset = in_asset or element.get("data-series-icon") is not None
        if in_asset:
            return
        tag = local(element.tag)
        if tag in SKIP_TAGS or _is_asset_placeholder(element, aliases) or _is_background(root, element):
            return
        ancestor_transforms = tuple(a.get("transform", "") for a in ancestors if a.get("transform"))
        if tag in SHAPE_TAGS:
            geometry = tuple((name, element.get(name)) for name in GEOMETRY_ATTRS if element.get(name) is not None)
            entries.append({"tag": tag, "id": element.get("id", ""), "geometry": geometry,
                            "ancestor_transforms": ancestor_transforms})
        elif tag == "text":
            text = replacer("".join(element.itertext()))
            shifts = tuple(child.get("baseline-shift", "") for child in element.iter() if local(child.tag) == "tspan")
            geometry = tuple((name, element.get(name)) for name in
                             ("x", "y", "dx", "dy", "transform", "text-anchor") if element.get(name) is not None)
            entries.append({"tag": "text", "id": element.get("id", ""), "text": text,
                            "geometry": geometry, "baseline_shifts": shifts,
                            "ancestor_transforms": ancestor_transforms})
        for index, child in enumerate(list(element)):
            walk(child, [*ancestors, element], in_asset)

    walk(root, [])
    return entries


def integrity_report(original_root, output_root, assets=(), terms=None):
    before = scientific_signature(original_root, assets, terms)
    after = scientific_signature(output_root, assets, {})
    errors = []
    for index in range(max(len(before), len(after))):
        if index >= len(before):
            errors.append(f"scientific element {index}: unexpected additional {after[index].get('tag')}")
            continue
        if index >= len(after):
            errors.append(f"scientific element {index}: missing {before[index].get('tag')} {before[index].get('id', '')}")
            continue
        left, right = before[index], after[index]
        if left != right:
            changed = sorted(set(left) | set(right))
            fields = [name for name in changed if left.get(name) != right.get(name)]
            errors.append(f"scientific element {index} ({left.get('tag')} {left.get('id', '')}): changed {', '.join(fields)}")
    canonical_before = json.dumps(before, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    canonical_after = json.dumps(after, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "ok": not errors,
        "errors": errors,
        "scientific_element_count_before": len(before),
        "scientific_element_count_after": len(after),
        "signature_sha256_before": hashlib.sha256(canonical_before).hexdigest(),
        "signature_sha256_after": hashlib.sha256(canonical_after).hexdigest(),
        "method": "independent raw-XML geometry/text/ancestor-transform signature",
    }
