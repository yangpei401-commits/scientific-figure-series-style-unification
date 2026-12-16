"""Independent scientific SVG integrity checks for deterministic and model-edited outputs."""
import hashlib
import json
import re
from pathlib import Path

from series_core import XLINK_HREF, build_term_replacer, cascade, local, parse_svg, svg_info

GEOMETRY_ATTRS = (
    "d", "points", "x", "y", "x1", "x2", "y1", "y2", "cx", "cy", "r", "rx", "ry",
    "width", "height", "transform", "viewBox", "preserveAspectRatio", "marker-start",
    "marker-mid", "marker-end", "data-from", "data-to", "refX", "refY", "markerWidth",
    "markerHeight", "markerUnits", "orient", "href", "offset", "gradientTransform",
    "gradientUnits", "patternUnits", "patternContentUnits", "patternTransform",
    "clipPathUnits", "maskUnits", "maskContentUnits", "fx", "fy", "spreadMethod",
)
SHAPE_TAGS = {"rect", "circle", "ellipse", "path", "line", "polyline", "polygon", "use", "image"}
DEFINITION_TAGS = {"marker", "symbol", "clipPath", "mask", "pattern", "linearGradient", "radialGradient", "stop"}
SKIP_TAGS = {"style", "metadata", "desc", "title"}
SEMANTIC_ATTRS = ("data-category", "data-series", "data-type", "data-group", "data-role",
                  "stroke-dasharray", "stroke-dashoffset", "opacity")


def _key(value):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", str(value).casefold())


def _asset_alias_map(assets):
    result = {}
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        for value in [asset.get("id"), *asset.get("aliases", [])]:
            if value:
                result[_key(value)] = asset.get("id")
    result.pop("", None)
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


def _is_background(root, element):
    if local(element.tag) != "rect":
        return False
    role = " ".join([element.get("data-role", ""), element.get("id", ""), element.get("class", "")]).lower()
    if re.search(r"\b(?:data|heatmap|plot|series)\b", role):
        return False
    if re.search(r"\b(?:background|backdrop|canvas|bg)\b", role):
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
        return ((w == "100%" or abs(float(w) - width) < 1e-9) and
                (h == "100%" or abs(float(h) - height) < 1e-9) and
                abs(x - x0) < 1e-9 and abs(y - y0) < 1e-9)
    except ValueError:
        return False


def _outside_assets(root):
    for element in root.iter():
        if any(ancestor.get("data-series-icon") is not None for ancestor in []):
            continue
        yield element


def _preserved_counterpart(original, reference_root):
    if reference_root is None:
        return False
    original_id = original.get("id")
    original_class = original.get("class")
    for candidate in reference_root.iter():
        if candidate.get("data-series-icon") is not None:
            continue
        if local(candidate.tag) != local(original.tag):
            continue
        if original_id and candidate.get("id") == original_id:
            return True
        if not original_id and original_class and candidate.get("class") == original_class:
            return True
    return False


def _is_asset_placeholder(element, alias_map, reference_root, output_asset_ids):
    tag = local(element.tag)
    href = element.get("href", element.get(XLINK_HREF, ""))
    if tag in {"image", "use"} and href and not href.startswith("#") and not href.startswith("data:"):
        return True
    if reference_root is None or tag not in {"rect", "circle", "ellipse", "image", "use"}:
        return False
    asset_ids = {alias_map[name] for name in _element_names(element) if name in alias_map}
    if not asset_ids or not asset_ids.intersection(output_asset_ids):
        return False
    # A same-id/class non-asset element in the output was not removed; keep it signed.
    return not _preserved_counterpart(element, reference_root)


def _computed(root):
    return {element: effective for element, ancestors, own, effective in cascade(root)}


def _value(element, name, computed):
    if name == "href":
        return element.get("href", element.get(XLINK_HREF))
    return computed.get(element, {}).get(name, element.get(name))


def scientific_signature(root, assets=(), terms=None, reference_root=None):
    """Return ordered scientific signatures using computed CSS geometry where applicable."""
    replacer = build_term_replacer(terms or {})
    alias_map = _asset_alias_map(assets)
    output_asset_ids = {element.get("data-series-icon") for element in root.iter()
                        if element.get("data-series-icon")}
    if reference_root is not None:
        output_asset_ids = {element.get("data-series-icon") for element in reference_root.iter()
                            if element.get("data-series-icon")}
    computed = _computed(root)
    entries = []

    def walk(element, ancestors, in_asset=False):
        in_asset = in_asset or element.get("data-series-icon") is not None
        if in_asset:
            return
        tag = local(element.tag)
        if tag in SKIP_TAGS or _is_background(root, element):
            return
        if _is_asset_placeholder(element, alias_map, reference_root, output_asset_ids):
            return
        ancestor_transforms = tuple(_value(a, "transform", computed) for a in ancestors
                                    if _value(a, "transform", computed))
        semantics = tuple((name, _value(element, name, computed)) for name in SEMANTIC_ATTRS
                          if _value(element, name, computed) is not None)
        if tag in SHAPE_TAGS | DEFINITION_TAGS:
            geometry = tuple((name, _value(element, name, computed)) for name in GEOMETRY_ATTRS
                             if _value(element, name, computed) is not None)
            entries.append({"tag": tag, "id": element.get("id", ""), "geometry": geometry,
                            "semantics": semantics, "ancestor_transforms": ancestor_transforms})
        elif tag == "text":
            text = replacer("".join(element.itertext()))
            children = []
            for child in element.iter():
                if local(child.tag) not in {"tspan", "textPath"}:
                    continue
                attrs = tuple((name, _value(child, name, computed)) for name in
                              ("x", "y", "dx", "dy", "rotate", "baseline-shift", "href")
                              if _value(child, name, computed) is not None)
                children.append((local(child.tag), attrs))
            geometry = tuple((name, _value(element, name, computed)) for name in
                             ("x", "y", "dx", "dy", "transform", "text-anchor", "rotate")
                             if _value(element, name, computed) is not None)
            entries.append({"tag": "text", "id": element.get("id", ""), "text": text,
                            "geometry": geometry, "text_children": tuple(children),
                            "semantics": semantics, "ancestor_transforms": ancestor_transforms})
        for child in list(element):
            walk(child, [*ancestors, element], in_asset)

    walk(root, [])
    return entries


def _compare_entries(before, after):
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
            fields = [name for name in sorted(set(left) | set(right)) if left.get(name) != right.get(name)]
            errors.append(f"scientific element {index} ({left.get('tag')} {left.get('id', '')}): changed {', '.join(fields)}")
    return errors


def _asset_payload(root, is_source=False):
    entries = []
    for index, element in enumerate(root.iter()):
        if index == 0 and is_source:
            continue
        tag = local(element.tag)
        if tag in SKIP_TAGS or tag in {"svg", "g"}:
            continue
        if tag not in SHAPE_TAGS | DEFINITION_TAGS:
            continue
        attrs = []
        for name in GEOMETRY_ATTRS:
            value = element.get(name, element.get(XLINK_HREF) if name == "href" else None)
            if value is None:
                continue
            if name == "href" and value.startswith("#"):
                value = re.sub(r"^#seriesAsset\d+_", "#", value)
            attrs.append((name, value))
        entries.append((tag, tuple(attrs)))
    return entries


def embedded_asset_report(output_root, assets=()):
    manifest = {asset.get("id"): asset for asset in assets or [] if isinstance(asset, dict)}
    errors, records = [], []
    for element in output_root.iter():
        asset_id = element.get("data-series-icon")
        if not asset_id:
            continue
        asset = manifest.get(asset_id)
        if asset is None:
            errors.append(f"embedded asset {asset_id}: not declared")
            continue
        expected_source = asset.get("sha256", "")
        actual_source = element.get("data-source-sha256", "")
        if expected_source and actual_source != expected_source:
            errors.append(f"embedded asset {asset_id}: source digest mismatch")
        if asset.get("kind") == "image":
            expected_payload = asset.get("data_uri", "")
            actual_payloads = [node.get("href", node.get(XLINK_HREF, "")) for node in element.iter()
                               if local(node.tag) == "image"]
            if not actual_payloads or any(value != expected_payload for value in actual_payloads):
                errors.append(f"embedded asset {asset_id}: raster payload mismatch")
            payload_entries = actual_payloads
        else:
            try:
                source_root = parse_svg(asset.get("source_svg", ""), allow_external_use=False)
                expected_entries = _asset_payload(source_root, is_source=True)
                actual_entries = _asset_payload(element)
                if expected_entries != actual_entries:
                    errors.append(f"embedded asset {asset_id}: vector payload geometry/reference mismatch")
                payload_entries = actual_entries
            except Exception as exc:
                errors.append(f"embedded asset {asset_id}: payload validation failed: {exc}")
                payload_entries = []
        canonical = json.dumps(payload_entries, ensure_ascii=False, sort_keys=True).encode("utf-8")
        records.append({"id": asset_id, "placement": element.get("data-placement"),
                        "payload_sha256": hashlib.sha256(canonical).hexdigest(),
                        "source_sha256": actual_source})
    return {"ok": not errors, "errors": errors, "assets": records}


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def integrity_report(original_root, output_root, assets=(), terms=None, mode="strict"):
    if mode == "model":
        return semantic_integrity_report(original_root, output_root, assets, terms)
    before = scientific_signature(original_root, assets, terms, reference_root=output_root)
    after = scientific_signature(output_root, assets, {})
    errors = _compare_entries(before, after)
    embedded = embedded_asset_report(output_root, assets)
    errors.extend(embedded["errors"])
    return {
        "ok": not errors, "errors": errors,
        "scientific_element_count_before": len(before), "scientific_element_count_after": len(after),
        "signature_sha256_before": _digest(before), "signature_sha256_after": _digest(after),
        "embedded_assets": embedded,
        "method": "independent computed-XML geometry/text/reference/data-encoding signature",
    }


def semantic_integrity_report(original_root, output_root, assets=(), terms=None):
    """Model-candidate audit: allow shape redraws but preserve scientific semantics/topology."""
    replacer = build_term_replacer(terms or {})
    before_info, after_info = svg_info(original_root), svg_info(output_root)

    def semantics(root, replacer_for_text):
        texts = [replacer_for_text("".join(element.itertext())) for element in root.iter()
                 if local(element.tag) == "text" and not element.get("data-series-icon")]
        connectors = []
        node_ids = []
        categories = []
        computed = _computed(root)
        for element in root.iter():
            if element.get("data-series-icon"):
                continue
            tag = local(element.tag)
            role = element.get("data-role", "") + " " + element.get("class", "") + " " + element.get("id", "")
            if tag in {"path", "line", "polyline", "polygon"} and (
                    any(_value(element, name, computed) for name in ("marker-start", "marker-mid", "marker-end", "data-from", "data-to")) or
                    re.search(r"\b(?:edge|connector|arrow|relation)\b", role, re.I)):
                connectors.append((element.get("id", ""), _value(element, "data-from", computed),
                                   _value(element, "data-to", computed),
                                   bool(_value(element, "marker-start", computed)),
                                   bool(_value(element, "marker-end", computed))))
            if element.get("id") and re.search(r"\b(?:node|step|stage|cell|module|process)\b", role, re.I):
                node_ids.append(element.get("id"))
            if element.get("data-category"):
                categories.append(element.get("data-category"))
        return {"texts": texts, "connectors": connectors, "node_ids": sorted(node_ids),
                "categories": sorted(categories)}

    before = semantics(original_root, replacer)
    after = semantics(output_root, lambda text: text)
    errors = []
    for field in ("texts", "connectors", "node_ids", "categories"):
        if before[field] != after[field]:
            errors.append(f"model scientific semantics changed: {field}")
    for field in ("node_count", "edge_count", "direction"):
        if before_info.get(field) != after_info.get(field):
            errors.append(f"model structure changed: {field} ({before_info.get(field)!r} -> {after_info.get(field)!r})")
    embedded = embedded_asset_report(output_root, assets)
    errors.extend(embedded["errors"])
    return {"ok": not errors, "errors": errors, "before": before, "after": after,
            "embedded_assets": embedded,
            "scientific_element_count_before": before_info.get("node_count"),
            "scientific_element_count_after": after_info.get("node_count"),
            "signature_sha256_before": _digest(before), "signature_sha256_after": _digest(after),
            "method": "model semantic/topology/text audit; controlled shape redraw allowed",
            "evidence_level": "XML semantic and heuristic structure checks; visual review required"}
