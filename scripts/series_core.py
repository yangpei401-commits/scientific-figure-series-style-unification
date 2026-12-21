"""Core SVG/style/rendering utilities for the scientific figure series Skill.

Only the Python standard library is required for SVG parsing, deterministic style
unification and audits. Pillow and an SVG rasterizer are used when available.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zlib
from collections import Counter
from pathlib import Path

SYSTEM_QUOTE = "Keep every scientific label, node count, topology, orientation and qualifier intact."
SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
INKSCAPE_NS = "http://www.inkscape.org/namespaces/inkscape"
XLINK_HREF = "{" + XLINK_NS + "}href"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)
ET.register_namespace("inkscape", INKSCAPE_NS)

_RENDERER_CACHE = None
_ACTIVE_RENDER_DEADLINE = None

SHAPES = {"rect", "circle", "ellipse", "polygon", "path", "line", "polyline", "use", "image"}
TEXT = {"text", "tspan", "textPath"}
DEFS = {"defs", "symbol", "marker", "pattern", "mask", "clipPath", "filter"}
PRESENTATION = {
    "fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-opacity",
    "stroke-dasharray", "stroke-dashoffset", "stroke-linecap", "stroke-linejoin",
    "stroke-miterlimit", "color", "font-family", "font-size", "font-weight",
    "font-style", "font-variant", "text-anchor", "dominant-baseline", "letter-spacing",
    "word-spacing", "opacity", "visibility", "display", "marker-start", "marker-mid",
    "marker-end", "stop-color", "stop-opacity", "flood-color", "background",
    "background-color",
}
RESET_PROPS = {
    "fill", "stroke", "color", "stroke-width", "font-family", "font-size",
    "font-weight", "stop-color", "flood-color", "background", "background-color",
}
INHERITED = {
    "fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-opacity",
    "stroke-dasharray", "stroke-dashoffset", "stroke-linecap", "stroke-linejoin",
    "stroke-miterlimit", "color", "font-family", "font-size", "font-weight",
    "font-style", "font-variant", "text-anchor", "dominant-baseline", "letter-spacing",
    "word-spacing", "visibility",
}
DEFAULTS = {
    "fill": "black", "stroke": "none", "color": "black", "stroke-width": "1",
    "font-family": "sans-serif", "font-size": "16", "font-weight": "normal",
    "font-style": "normal", "text-anchor": "start", "visibility": "visible",
    "display": "inline", "opacity": "1", "fill-opacity": "1", "stroke-opacity": "1",
}
NUM_RE = re.compile(r"[-+]?(?:\d*\.?\d+)(?:[eE][-+]?\d+)?")
URL_RE = re.compile(r"""url\s*\(\s*['"]?([^'")\s]+)""", re.I)
DATA_IMAGE_RE = re.compile(r"^data:image/(?:png|jpeg|jpg|webp|gif|svg\+xml);base64,", re.I)

SAFE_NAMED_COLORS = {
    "black": "#000000", "white": "#ffffff", "red": "#ff0000", "green": "#008000",
    "blue": "#0000ff", "gray": "#808080", "grey": "#808080", "yellow": "#ffff00",
    "orange": "#ffa500", "purple": "#800080", "navy": "#000080", "teal": "#008080",
    "cyan": "#00ffff", "magenta": "#ff00ff", "brown": "#a52a2a", "silver": "#c0c0c0",
    "maroon": "#800000", "olive": "#808000", "lime": "#00ff00", "aqua": "#00ffff",
    "pink": "#ffc0cb", "darkgray": "#a9a9a9", "lightgray": "#d3d3d3",
}


# ---------------------------------------------------------------------------
# Basic helpers
# ---------------------------------------------------------------------------

def local(value) -> str:
    return str(value).rsplit("}", 1)[-1]


def number(value, default=0.0) -> float:
    match = NUM_RE.match(str(value if value is not None else ""))
    return float(match.group()) if match else float(default)


def key(value) -> str:
    return re.sub(r"[\W_]+", "", str(value).casefold())


def natural_key(value):
    return [int(part) if part.isdigit() else part.casefold()
            for part in re.split(r"(\d+)", str(value))]


def safe_stem(value) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value)).strip("._-")
    return stem or "figure"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def read_json(path, default=None):
    try:
        if path and Path(path).is_file():
            return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        pass
    return default


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                             encoding="utf-8")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def inside(base: Path, relative) -> Path:
    base = Path(base).resolve()
    candidate = (base / relative).resolve() if not Path(relative).is_absolute() else Path(relative).resolve()
    if not candidate.is_relative_to(base):
        raise ValueError("Path leaves directory: " + str(relative))
    return candidate


def normalize_color(value) -> str:
    if value is None:
        return value
    raw = str(value).strip()
    if not raw:
        return raw
    low = raw.lower()
    if low in {"none", "transparent", "currentcolor", "inherit"} or low.startswith("url("):
        return low
    if low in SAFE_NAMED_COLORS:
        return SAFE_NAMED_COLORS[low]
    if raw.startswith("#"):
        hex_value = raw[1:]
        if len(hex_value) in (3, 4):
            hex_value = "".join(ch * 2 for ch in hex_value)
        if len(hex_value) in (6, 8) and re.fullmatch(r"[0-9a-fA-F]+", hex_value):
            return "#" + hex_value.lower()
        return raw
    match = re.fullmatch(r"rgba?\(([^)]*)\)", low)
    if match:
        parts = [p.strip() for p in re.split(r"[,/]", match.group(1)) if p.strip()]
        if len(parts) >= 3:
            rgb = []
            for p in parts[:3]:
                if p.endswith("%"):
                    rgb.append(max(0, min(255, round(float(p[:-1]) * 2.55))))
                else:
                    rgb.append(max(0, min(255, round(float(p)))))
            alpha = 255
            if len(parts) > 3:
                a = parts[3]
                alpha = round(float(a[:-1]) * 2.55) if a.endswith("%") else round(float(a) * 255)
            if alpha < 255:
                return "#" + "".join(f"{v:02x}" for v in (*rgb, max(0, min(255, alpha))))
            return "#" + "".join(f"{v:02x}" for v in rgb)
    try:
        from PIL import ImageColor
        rgb = ImageColor.getrgb(raw)
        if len(rgb) == 4 and rgb[3] == 255:
            rgb = rgb[:3]
        return "#" + "".join(f"{v:02x}" for v in rgb)
    except Exception:
        return raw


def is_color(value) -> bool:
    if value is None:
        return False
    low = str(value).strip().lower()
    return bool(low) and low not in {"none", "transparent", "inherit"} and not low.startswith("url(")


def is_transparent(value) -> bool:
    return str(value or "").strip().lower() in {"none", "transparent", ""}


# ---------------------------------------------------------------------------
# SVG parsing, CSS cascade and inspection
# ---------------------------------------------------------------------------

def parse_svg(data, *, allow_external_use=True):
    if isinstance(data, Path):
        data = data.read_bytes()
    if isinstance(data, bytes):
        data = data.decode("utf-8-sig", "replace")
    if re.search(r"<!ENTITY|<!DOCTYPE[^>]*\[|<\?xml-stylesheet", data, re.I):
        raise ValueError("Untrusted XML declaration")
    root = ET.fromstring(data)
    if local(root.tag) != "svg":
        raise ValueError("Expected an <svg> root")
    seen = set()
    blocked = {"script", "foreignObject", "set", "animate", "animateTransform",
               "animateMotion", "animateColor", "iframe", "audio", "video", "discard"}
    for element in root.iter():
        tag = local(element.tag)
        if tag in blocked:
            raise ValueError("Active SVG element: " + tag)
        if element.get("id"):
            if element.get("id") in seen:
                raise ValueError("Duplicate SVG id: " + element.get("id"))
            seen.add(element.get("id"))
        for name, value in element.items():
            lname = local(name).lower()
            if lname.startswith("on") or lname == "base":
                raise ValueError("Active SVG attribute: " + name)
            if lname in ("href", "src") and value and not value.startswith("#"):
                if not (allow_external_use and tag in {"image", "use"}):
                    raise ValueError("External reference is not allowed: " + value[:80])
            text = element.text if tag == "style" else ""
            for candidate in (value or "", text or ""):
                if re.search(r"@import|javascript:|expression\s*\(", candidate, re.I):
                    raise ValueError("Active CSS or JavaScript")
                if any(not ref.startswith("#") for ref in URL_RE.findall(candidate or "")):
                    raise ValueError("External CSS URL")
    return root


def check_links(root):
    ids = {element.get("id") for element in root.iter() if element.get("id")}
    problems = []
    for element in root.iter():
        tag = local(element.tag)
        for name, value in element.items():
            if not value:
                continue
            refs = [value] if local(name).lower() == "href" else URL_RE.findall(value)
            for ref in refs:
                if ref.startswith("data:"):
                    continue
                if ref.startswith("#"):
                    if ref[1:] not in ids:
                        problems.append("Broken internal reference: " + ref)
                else:
                    problems.append("External reference remains: " + ref[:100])
    if problems:
        raise ValueError("; ".join(dict.fromkeys(problems)))


def split_declarations(raw):
    out = {}
    if not raw:
        return out
    parts, buf, depth, quote = [], [], 0, None
    for ch in raw:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == ";" and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf))
    for part in parts:
        prop, sep, value = part.partition(":")
        if sep and prop.strip() and value.strip():
            out[prop.strip().lower()] = value.strip()
    return out


def parse_simple_selector(token):
    """Parse tag/#id/.class/[attr] compounds into a predicate description."""
    token = token.strip()
    if not token:
        return None
    if ":" in token:
        # Pseudo-classes are uncommon in static scientific SVGs; ignore them safely.
        return None
    tag_match = re.match(r"([A-Za-z_][\w-]*|\*)", token)
    tag = tag_match.group(1) if tag_match else None
    rest = token[tag_match.end():] if tag_match else token
    ids = re.findall(r"#([\w-]+)", rest)
    classes = re.findall(r"\.([\w-]+)", rest)
    attrs = []
    for match in re.finditer(r"\[([\w:-]+)(?:\s*(=|\^=|\$=|\*=|~=|\|=)\s*(?:\"([^\"]*)\"|'([^']*)'|([^\]]*)))?\]", rest):
        name, op = match.group(1), match.group(2)
        value = next((v for v in match.groups()[2:] if v is not None), "")
        attrs.append((name, op, value.strip()))
    def predicate(element):
        if tag and tag != "*" and local(element.tag) != tag:
            return False
        element_id = element.get("id", "")
        if any(i != element_id for i in ids):
            return False
        class_set = set(element.get("class", "").split())
        if any(c not in class_set for c in classes):
            return False
        for name, op, value in attrs:
            actual = element.get(name)
            if actual is None:
                return False
            if op is None:
                continue
            if op == "=" and actual != value:
                return False
            if op == "^=" and not actual.startswith(value):
                return False
            if op == "$=" and not actual.endswith(value):
                return False
            if op == "*=" and value not in actual:
                return False
            if op == "~=" and value not in actual.split():
                return False
            if op == "|=" and not (actual == value or actual.startswith(value + "-")):
                return False
        return True
    specificity = (len(ids), len(classes) + len(attrs), 1 if tag and tag != "*" else 0)
    return predicate, specificity


def selector_parts(selector):
    parts = [p for p in re.split(r"(\s*>\s*|\s+)", selector.strip()) if p]
    tokens, combinators = [], []
    for part in parts:
        if not part.strip():
            # Whitespace between compounds is the descendant combinator.
            if tokens and len(combinators) == len(tokens) - 1:
                combinators.append(" ")
        elif part.strip() == ">":
            combinators.append(">")
        else:
            parsed = parse_simple_selector(part)
            if parsed is None:
                return None
            tokens.append(parsed)
    if not tokens or len(combinators) != len(tokens) - 1:
        return None
    return tokens, combinators


def selector_matches(element, ancestors, parts):
    tokens, combinators = parts
    if not tokens[-1][0](element):
        return False
    index = len(tokens) - 2
    ancestor_index = len(ancestors) - 1
    while index >= 0:
        comb = combinators[index]
        found = False
        if comb == ">":
            if ancestor_index >= 0 and tokens[index][0](ancestors[ancestor_index]):
                found = True
                ancestor_index -= 1
        else:
            while ancestor_index >= 0:
                if tokens[index][0](ancestors[ancestor_index]):
                    found = True
                    ancestor_index -= 1
                    break
                ancestor_index -= 1
        if not found:
            return False
        index -= 1
    return True


def stylesheet_rules(root, warnings=None):
    rules = []
    counter = 0
    for element in root.iter():
        if local(element.tag) != "style":
            continue
        css = re.sub(r"/\*.*?\*/", "", element.text or "", flags=re.S)
        consumed = 0
        for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
            consumed += len(match.group(0))
            group, block = match.group(1), match.group(2)
            props = split_declarations(block)
            if not props:
                continue
            if any("var(" in value for value in props.values()):
                raise ValueError("CSS var() cannot be safely materialized for scientific SVG")
            for selector in group.split(","):
                selector = selector.strip()
                if not selector or selector.startswith("@"):
                    continue
                parts = selector_parts(selector)
                if parts is None:
                    raise ValueError("Unsupported CSS selector cannot be safely materialized: " + selector)
                # CSS specificity is the sum across all compounds in a complex selector.
                weight = tuple(sum(compound[1][i] for compound in parts[0]) for i in range(3))
                rules.append((weight, counter, parts, props))
                counter += 1
        remainder = re.sub(r"[^{}]+\{[^{}]*\}", "", css).strip()
        if remainder:
            raise ValueError("Unsupported stylesheet content cannot be safely materialized")
    rules.sort(key=lambda item: (item[0], item[1]))
    return rules


def cascade(root, warnings=None):
    """Yield (element, ancestors, own_props, effective_props)."""
    rules = stylesheet_rules(root, warnings)

    def walk(element, ancestors, inherited):
        tag = local(element.tag)
        own = {local(k).lower(): v for k, v in element.items() if local(k).lower() in PRESENTATION}
        important = {}

        def apply(props):
            for prop, value in props.items():
                if value.endswith("!important"):
                    important[prop] = value[:-10].strip()
                else:
                    own[prop] = value

        for _, _, parts, props in rules:
            if selector_matches(element, ancestors, parts):
                apply(props)
        inline_props = split_declarations(element.get("style", ""))
        if any("var(" in value for value in inline_props.values()):
            raise ValueError("Inline CSS var() cannot be safely materialized for scientific SVG")
        apply(inline_props)
        own.update(important)
        effective = dict(inherited)
        effective.update({k: v for k, v in own.items() if v != "inherit"})
        for prop in ("fill", "stroke"):
            if effective.get(prop, "").strip().lower() == "currentcolor":
                effective[prop] = effective.get("color", "black")
        yield element, ancestors, own, effective
        if (str(effective.get("display", "inline")).lower() == "none" or
                number(effective.get("opacity"), 1.0) <= 0):
            return
        child_inherited = {k: effective.get(k, DEFAULTS.get(k, "initial")) for k in INHERITED if k in effective}
        for child in element:
            yield from walk(child, ancestors + [element], child_inherited)

    yield from walk(root, [], dict(DEFAULTS))


def svg_box(root):
    values = re.findall(NUM_RE, root.get("viewBox", ""))
    if len(values) == 4:
        return tuple(float(v) for v in values)
    return 0.0, 0.0, number(root.get("width"), 0.0), number(root.get("height"), 0.0)


def element_center(element, ancestors):
    tag = local(element.tag)
    points = []
    if tag == "path":
        points = [point for subpath in _flatten_path(element.get("d", "")) for point in subpath]
    elif tag in {"polyline", "polygon"}:
        values = [float(v) for v in re.findall(NUM_RE, element.get("points", ""))]
        points = list(zip(values[::2], values[1::2]))
    elif tag == "line":
        points = [(number(element.get("x1")), number(element.get("y1"))),
                  (number(element.get("x2")), number(element.get("y2")))]
    if points:
        x = (min(point[0] for point in points) + max(point[0] for point in points)) / 2
        y = (min(point[1] for point in points) + max(point[1] for point in points)) / 2
    else:
        x = number(element.get("cx", element.get("x"))) + number(element.get("width")) / 2
        y = number(element.get("cy", element.get("y"))) + number(element.get("height")) / 2
    matrix = _identity_matrix()
    for node in [*ancestors, element]:
        matrix = _matrix_mul(matrix, _transform_matrix(node.get("transform", "")))
    return _apply_matrix(matrix, x, y)


def element_role(element) -> str:
    return " ".join(element.get(k, "") for k in
                    ("data-role", "role", "id", "class", "data-type", "data-name",
                     "aria-label", "data-node", "data-object")).lower()


def is_background(element, root) -> bool:
    if local(element.tag) != "rect":
        return False
    if re.search(r"\b(?:background|bg|canvas|backdrop)\b", element_role(element)):
        return True
    x0, y0, width, height = svg_box(root)
    if width <= 0 or height <= 0:
        return False
    def matches(value, target):
        return value == "100%" or (target > 0 and number(value) == target)
    return (matches(element.get("width", ""), width)
            and matches(element.get("height", ""), height)
            and number(element.get("x", 0)) == x0 and number(element.get("y", 0)) == y0)


def _role_text(element, ancestors=()):
    return " ".join([element_role(element), *(element_role(a) for a in ancestors)])


def _has_semantic_role(element, ancestors, pattern):
    bounded = r"(?<![A-Za-z0-9])(?:" + pattern + r")(?![A-Za-z0-9])"
    return bool(re.search(bounded, _role_text(element, ancestors), re.I))


def is_edge(element, style, ancestors=()) -> bool:
    """Classify connectors without treating every open scientific path as an edge."""
    tag = local(element.tag)
    if tag not in {"line", "polyline", "path", "polygon"}:
        return False
    if _has_semantic_role(element, ancestors, r"edge|link|connector|arrow|relation|flow"):
        return True
    if any(element.get(name) for name in ("marker-end", "marker-start", "marker-mid")):
        return True
    # Explicit data/icon/plot roles take precedence over geometry heuristics.
    if _has_semantic_role(element, ancestors,
                          r"data|series|plot|curve|heatmap|axis|legend|icon|glyph|symbol|molecule|organelle"):
        return False
    if tag in {"line", "polyline"}:
        return True
    if tag == "polygon":
        return False
    data = element.get("d", "").strip()
    if not data or data.lower().rstrip().endswith("z") or is_transparent(style.get("fill")) is False:
        return False
    # Only simple, single-subpath strokes are plausible unlabelled connectors.
    if len(re.findall(r"[Mm]", data)) != 1:
        return False
    commands = re.findall(r"[A-Za-z]", data)
    return len(commands) <= 4 and not re.search(r"[Aa]", data)


def semantic_role(element, style, ancestors=(), root=None):
    if _has_semantic_role(element, ancestors, r"legend|colorbar|colourbar|color-scale|colormap"):
        return "legend"
    if _has_semantic_role(element, ancestors,
                          r"data|series|plot|curve|heatmap|axis|colormap|bar-chart|scatter|scale-bar"):
        return "data_mark"
    if _has_semantic_role(element, ancestors, r"icon|glyph|symbol") or any(
            a.get("data-series-icon") is not None for a in ancestors):
        return "icon"
    if root is not None and is_background(element, root):
        return "background"
    if is_edge(element, style, ancestors):
        return "connector"
    return "node"


def category_key(element, ancestors=()):
    """Stable explicit category key; generic layout ids/classes are deliberately ignored."""
    generic = {"node", "step", "stage", "box", "cell", "panel", "module", "block", "unit",
               "component", "process", "group", "shape", "label", "icon", "asset"}
    for owner in (element, *reversed(ancestors)):
        for name in ("data-category", "data-series", "data-group", "data-type", "data-class"):
            value = owner.get(name)
            if value and value.strip().lower() not in generic:
                return value.strip()
        for token in owner.get("class", "").split():
            if token.strip().lower() not in generic and re.search(r"category|series|class-|type-|group-", token, re.I):
                return token.strip()
    return ""


def preserved_semantic_colors(root):
    colors = set()
    for element, ancestors, own, style in cascade(root):
        if not is_visible_row((element, ancestors, own, style)):
            continue
        role = semantic_role(element, style, ancestors, root)
        if role not in {"data_mark", "legend"}:
            continue
        for prop in ("fill", "stroke", "stop-color"):
            value = normalize_color(style.get(prop))
            if is_color(value):
                colors.add(value)
    return colors


def is_visible_row(row):
    element, ancestors, _, style = row
    chain = [*ancestors, element]
    visibility = "visible"
    for node in chain:
        if local(node.tag) in DEFS:
            return False
        if node.get("data-series-icon") is not None:
            return False
        if node.get("display", "").lower() == "none":
            return False
        node_style = split_declarations(node.get("style", ""))
        if node_style.get("display", "").lower() == "none":
            return False
        visibility = node_style.get("visibility", node.get("visibility", visibility)).lower()
        op = node_style.get("opacity", node.get("opacity", "1"))
        if number(op, 1.0) <= 0:
            return False
    return (style.get("display", "inline") != "none" and
            style.get("visibility", visibility) not in {"hidden", "collapse"} and visibility not in {"hidden", "collapse"})


def _numeric_values(values):
    out = []
    for value in values:
        match = NUM_RE.search(str(value))
        if match:
            out.append(float(match.group()))
    return out


def svg_info(root, include_font_metrics=True):
    rows = list(cascade(root))
    visible = [(e, p, o, s) for e, p, o, s in rows if is_visible_row((e, p, o, s))]
    strict_scene = [(e, p, o, s) for e, p, o, s in visible
                    if not any(local(a.tag) in DEFS for a in p)]
    nodes, groups, labels, links, points, text_points = [], [], [], [], [], []
    colors, fonts, sizes, widths = set(), set(), set(), set()
    role_styles = {}
    for element, ancestors, own, style in visible:
        tag = local(element.tag)
        if tag in SHAPES or tag in TEXT or tag == "stop":
            for prop in (("stop-color",) if tag == "stop" else ("fill", "stroke")):
                value = normalize_color(style.get(prop, "none"))
                if is_color(value) and not value.startswith("url("):
                    colors.add(value)
            if not is_transparent(style.get("stroke")) and number(style.get("stroke-width"), 1) > 0:
                widths.add(str(style.get("stroke-width", "1")).strip())
            if tag in TEXT:
                fonts.add(str(style.get("font-family", "sans-serif")).strip())
                sizes.add(str(style.get("font-size", "16")).strip())
        for prop in ("background-color", "background", "color", "flood-color"):
            if prop in own:
                value = normalize_color(own[prop])
                if is_color(value):
                    colors.add(value)
    for element, ancestors, own, style in strict_scene:
        tag = local(element.tag)
        if tag == "text":
            labels.append("".join(element.itertext()))
            text_points.append(element_center(element, ancestors))
        role_text = element_role(element)
        role = semantic_role(element, style, ancestors, root)
        if tag == "text":
            text_role = "title" if re.search(r"title|heading|header|caption|标题|题名", role_text) else "body"
            key_name = "text:" + text_role
            record = {"font-family": style.get("font-family"), "font-size": style.get("font-size"),
                      "font-weight": style.get("font-weight"), "fill": normalize_color(style.get("fill"))}
            role_styles.setdefault(key_name, set()).add(json.dumps(record, sort_keys=True, ensure_ascii=False))
        elif tag in SHAPES and role in {"node", "connector", "background"}:
            category = category_key(element, ancestors) or "default"
            accent = "accent" if re.search(r"accent|highlight|emphasis|primary|active|selected", role_text) else "normal"
            key_name = f"{role}:{category}:{accent}"
            record = {"fill": normalize_color(style.get("fill")), "stroke": normalize_color(style.get("stroke")),
                      "stroke-width": style.get("stroke-width")}
            role_styles.setdefault(key_name, set()).add(json.dumps(record, sort_keys=True, ensure_ascii=False))
        if tag == "g" and role not in {"data_mark", "legend"} and not any(group in ancestors for group in groups) and (re.search(
                r"(?:^|[\s_-])(?:node|step|stage|box|cell|module|block|unit|component|process)(?:\d|[\s_-]|$)",
                role_text) or category_key(element, ancestors)):
            groups.append(element)
        if role == "connector":
            links.append(element)
        elif tag in {"image", "use"}:
            href = element.get("href", element.get(XLINK_HREF, ""))
            if href and not href.startswith("#") and not href.startswith("data:"):
                # External <image>/<use> is an asset placeholder until embedded.
                continue
            if tag == "image" or href.startswith("#"):
                if role == "node":
                    nodes.append((element, ancestors))
        elif tag in SHAPES and role == "node" and not is_background(element, root):
            nodes.append((element, ancestors))
    if groups:
        points = []
        for group in groups:
            owner = next(((e, p) for e, p in nodes if group in p), None)
            points.append(element_center(owner[0], owner[1]) if owner else
                          element_center(group, next((p for e, p, _, _ in strict_scene if e is group), [])))
    else:
        points = [element_center(element, ancestors) for element, ancestors in nodes]
    if len(set(points)) < 2:
        points = text_points if len(set(text_points)) >= 2 else points
    x, y, width, height = svg_box(root)
    if len(set(points)) > 1:
        xs, ys = zip(*points)
        width, height = max(xs) - min(xs), max(ys) - min(ys)
    return {
        "viewBox": root.get("viewBox"),
        "width": root.get("width"),
        "height": root.get("height"),
        "direction": "horizontal" if width >= height else "vertical",
        "node_count": len(groups) or len(nodes) or len(labels),
        "edge_count": len(links),
        "labels": labels,
        "colors": sorted(colors),
        "font_families": sorted(fonts),
        "font_sizes": sorted(sizes, key=lambda v: (number(v), v)),
        "stroke_widths": sorted(widths, key=lambda v: (number(v), v)),
        "role_styles": [{"key": name, "values": sorted(values)} for name, values in sorted(role_styles.items())],
    }


# ---------------------------------------------------------------------------
# Terms and style extraction
# ---------------------------------------------------------------------------

def load_terms(path_or_obj):
    """Load old->new terminology pairs from CSV/TSV/JSON or a mapping object."""
    if not path_or_obj:
        return {}
    if isinstance(path_or_obj, dict):
        return {str(k).strip(): str(v).strip() for k, v in path_or_obj.items()
                if str(k).strip() and str(v).strip()}
    if isinstance(path_or_obj, list):
        result = {}
        for row in path_or_obj:
            if isinstance(row, dict):
                old = next((row.get(k) for k in ("old", "source", "from", "term", "original", "wrong")
                            if row.get(k)), "")
                new = next((row.get(k) for k in ("new", "target", "to", "replace", "correct", "fixed")
                            if row.get(k)), "")
                if old and new:
                    result[str(old).strip()] = str(new).strip()
            elif isinstance(row, (list, tuple)) and len(row) >= 2:
                result[str(row[0]).strip()] = str(row[1]).strip()
        return result
    path = Path(path_or_obj)
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".json":
        try:
            return load_terms(json.loads(text))
        except ValueError as exc:
            raise ValueError("Invalid terminology JSON: " + str(exc)) from exc
    if path.suffix.lower() in {".yaml", ".yml"}:
        try:
            import yaml
        except ImportError:
            result = {}
            for line in text.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("-") or ":" not in line:
                    raise ValueError("YAML terminology requires PyYAML for non-flat mappings")
                old, new = line.split(":", 1)
                old, new = old.strip().strip("'\""), new.strip().strip("'\"")
                if old and new:
                    result[old] = new
            return result
        return load_terms(yaml.safe_load(text))
    delimiter = max((",", ";", "\t"), key=text.splitlines()[0].count if text.splitlines() else ",", )
    rows = []
    import csv
    for row in csv.reader(text.splitlines(), delimiter=delimiter):
        if any(cell.strip() for cell in row):
            rows.append(row)
    if not rows:
        return {}
    def norm_header(value):
        return re.sub(r"[\W_]+", "", value.casefold())
    head = [norm_header(v) for v in rows[0]]
    old_names = {norm_header(v) for v in (
        "old", "source", "from", "term", "original", "wrong", "before", "variant", "alias",
        "old_term", "source_term", "原词", "原术语")}
    new_names = {norm_header(v) for v in (
        "new", "target", "to", "replace", "correct", "fixed", "after", "canonical", "standard",
        "new_term", "target_term", "规范术语", "标准术语")}
    old_col = next((i for i, h in enumerate(head) if h in old_names), None)
    new_col = next((i for i, h in enumerate(head) if h in new_names), None)
    has_header = old_col is not None or new_col is not None
    if old_col is None:
        old_col = 0
    if new_col is None:
        new_col = 1 if old_col == 0 else 0
    result = {}
    for row in rows[1 if has_header else 0:]:
        if len(row) <= max(old_col, new_col):
            continue
        old, new = row[old_col].strip(), row[new_col].strip()
        if old and new:
            result.setdefault(old, new)
    return result


def build_term_replacer(terms):
    if not terms:
        return lambda text: text
    def bounded(word):
        left = r"(?<![A-Za-z0-9_])" if word and word[0].isascii() and word[0].isalnum() else ""
        right = r"(?![A-Za-z0-9_])" if word and word[-1].isascii() and word[-1].isalnum() else ""
        return left + re.escape(word) + right
    pattern = re.compile("|".join(bounded(word) for word in sorted(terms, key=len, reverse=True)))
    def replace(text):
        return pattern.sub(lambda m: terms[m.group(0)], text)
    replace.pattern = pattern
    return replace


def replace_terms(root, terms):
    if not terms:
        return
    replacer = build_term_replacer(terms)
    def slots(element):
        yield element, "text"
        for child in element:
            yield from slots(child)
            yield child, "tail"
    for label in root.iter():
        if local(label.tag) not in {"text", "title", "desc"}:
            continue
        values = [(e, a) for e, a in slots(label) if getattr(e, a)]
        segments = []
        for value in values:
            element, attr = value
            independent = (local(element.tag) == "textpath" or
                           (element is not label and attr == "text" and
                            (any(element.get(name) is not None for name in ("x", "y", "rotate")) or
                             abs(number(element.get("dx"), 0.0)) > 0.01 or
                             abs(number(element.get("dy"), 0.0)) > 0.01)))
            if independent or not segments:
                segments.append([value])
            else:
                segments[-1].append(value)
        for segment in segments:
            joined = "".join(getattr(e, a) for e, a in segment)
            matches = list(replacer.pattern.finditer(joined))
            for match in reversed(matches):
                start, end = match.span()
                replacement = terms[match.group(0)]
                spans = []
                position = 0
                for index, (element, attr) in enumerate(segment):
                    part = getattr(element, attr)
                    overlap_start = max(start, position)
                    overlap_end = min(end, position + len(part))
                    if overlap_start < overlap_end:
                        spans.append((index, overlap_start - position, overlap_end - position))
                    position += len(part)
                if not spans:
                    continue
                first_index, first_left, first_right = spans[0]
                first_element, first_attr = segment[first_index]
                first_part = getattr(first_element, first_attr)
                setattr(first_element, first_attr, first_part[:first_left] + replacement + first_part[first_right:])
                for index, left, right in spans[1:]:
                    element, attr = segment[index]
                    part = getattr(element, attr)
                    setattr(element, attr, part[:left] + part[right:])


def flatten_fields(obj, prefix=""):
    fields = {}
    if not isinstance(obj, dict):
        return fields
    for k, v in obj.items():
        name = key(k)
        full = (prefix + name) if prefix else name
        if isinstance(v, dict):
            fields.update(flatten_fields(v, full))
            fields.update(flatten_fields(v, ""))
        elif isinstance(v, list) and name in {"palette", "colors", "colorscheme", "themecolors", "colours"}:
            fields["palette"] = [str(c).strip() for c in v if isinstance(c, (str, int, float)) and str(c).strip()]
        elif isinstance(v, (int, float, str)):
            fields[full] = str(v).strip()
            if prefix:
                fields.setdefault(name, str(v).strip())
    return fields


def normalize_style(raw_style, reference_info=None, task_text="", warnings=None):
    warnings = warnings if warnings is not None else []
    fields = flatten_fields(raw_style or {})
    palette = fields.get("palette") or []
    if isinstance(palette, str):
        palette = [palette]
    palette = [normalize_color(c) for c in palette if is_color(normalize_color(c))]

    def pick(names, fallback=None):
        for name in names.split():
            value = fields.get(name)
            if value is not None and str(value).strip() != "":
                return str(value).strip()
        return fallback

    # Explicit role dictionaries may be nested; flatten_fields also exposes keys.
    ref = reference_info or {}
    primary = pick("primary primarycolor main maincolor theme theme color primaryfill", palette[0] if palette else None)
    secondary = pick("secondary secondarycolor auxiliary secondaryfill", palette[1] if len(palette) > 1 else None)
    accent = pick("accent accentcolor highlight highlightcolor emphasis key", palette[2] if len(palette) > 2 else ref.get("accent", primary))
    text_color = pick("text textcolor fontcolor textfill labelcolor foreground ink", palette[3] if len(palette) > 3 else None)
    background = pick("background backgroundcolor backgroundfill canvas canvascolor canvasbackground bg bgcolor",
                      palette[4] if len(palette) > 4 else None)
    if not primary:
        primary = ref.get("node_stroke") or ref.get("edge") or "#245276"
    if not secondary:
        secondary = ref.get("node_fill") or "#e8f1f8"
    if not accent:
        accent = primary
    if not text_color:
        text_color = ref.get("text") or "#1a2430"
    if not background:
        background = ref.get("background") or "transparent"
    node_fill = pick("nodefill nodefillcolor nodesfill nodebackground nodebg nodecolor boxfill surface secondary secondarycolor",
                     secondary)
    node_stroke = pick("nodestroke nodebordercolor nodeborder bordercolor outline strokecolor border", primary)
    edge_color = pick("edgecolor edgestroke arrowcolor arrowstroke connectorcolor connectorstroke linecolor edge arrow connector line",
                      ref.get("edge", node_stroke))
    stroke_width = pick("strokewidth strokewidthpx linewidth linewidthpx lineweight borderwidth", ref.get("stroke_width", "2"))
    edge_width = pick("edgewidth edgestrokewidth arrowwidth connectorwidth", stroke_width)
    font_family = pick("fontfamily fontname typographyfamily family font typeface fontstack",
                       ref.get("font_family", "DejaVu Sans"))
    font_size = pick("fontsize fontsizepx fontbasepx basefontsize basefontsizepx labelfontsize labelsize labelsizepx textsize typographysize size",
                     ref.get("font_size", "16"))
    title_size = pick("titlefontsize titlesize headingfontsize headingsize", "")
    font_weight = pick("fontweight typographyweight weight", "")
    font_style = pick("fontstyle typeface style italic", "")
    linecap = pick("linecap strokelinecap cap", "")
    linejoin = pick("linejoin strokelinejoin join", "")
    dasharray = pick("dasharray strokedasharray linedash dash", "")
    fill_opacity = pick("fillopacity", "")
    stroke_opacity = pick("strokeopacity", "")
    opacity = pick("opacity", "")
    letter_spacing = pick("letterspacing tracking", "")
    text_anchor = pick("textanchor anchor", "")
    default_palette = [primary, node_fill, accent, text_color]
    if background and not is_transparent(background):
        default_palette.append(background)
    if not palette:
        palette = [normalize_color(c) for c in default_palette if is_color(normalize_color(c))]
    if not palette:
        palette = ["#245276", "#e8f1f8", "#d97925", "#1a2430"]
    style = {
        "schema_version": "series-style/v1",
        "palette": list(dict.fromkeys(normalize_color(c) for c in palette if is_color(normalize_color(c)))),
        "primary": normalize_color(primary),
        "secondary": normalize_color(node_fill),
        "accent": normalize_color(accent),
        "background": normalize_color(background),
        "text_color": normalize_color(text_color),
        "node_fill": normalize_color(node_fill),
        "node_stroke": normalize_color(node_stroke),
        "edge_color": normalize_color(edge_color),
        "stroke_width": str(stroke_width),
        "edge_width": str(edge_width),
        "font_family": str(font_family),
        "font_size": str(font_size),
        "title_size": str(title_size),
        "font_weight": str(font_weight),
        "font_style": str(font_style),
        "linecap": str(linecap),
        "linejoin": str(linejoin),
        "dasharray": str(dasharray),
        "fill_opacity": str(fill_opacity),
        "stroke_opacity": str(stroke_opacity),
        "opacity": str(opacity),
        "letter_spacing": str(letter_spacing),
        "text_anchor": str(text_anchor),
        "colors": {
            "primary": normalize_color(primary),
            "secondary": normalize_color(node_fill),
            "accent": normalize_color(accent),
            "text": normalize_color(text_color),
            "background": normalize_color(background),
            "node_fill": normalize_color(node_fill),
            "node_stroke": normalize_color(node_stroke),
            "edge": normalize_color(edge_color),
        },
        "typography": {
            "font_family": str(font_family),
            "font_size": str(font_size),
            "title_size": str(title_size),
            "font_weight": str(font_weight),
        },
        "stroke": {
            "node_width": str(stroke_width),
            "edge_width": str(edge_width),
        },
    }

    if isinstance(raw_style, dict):
        for extra in ("category_colors", "category_palette", "png_scale", "png_width", "png_height"):
            if extra in raw_style:
                style[extra] = raw_style[extra]

    # Task text hints when no structured palette/font was supplied.
    if task_text:
        hexes = re.findall(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b", task_text)
        if hexes and not raw_style:
            style["palette"] = list(dict.fromkeys(normalize_color(h) for h in hexes))
            style["primary"] = style["node_stroke"] = style["palette"][0]
            if len(style["palette"]) > 1:
                style["node_fill"] = style["secondary"] = style["palette"][1]
            if len(style["palette"]) > 2:
                style["accent"] = style["palette"][2]
            if len(style["palette"]) > 3:
                style["text_color"] = style["palette"][3]
        if not raw_style:
            font_match = re.search(r"(?:font|字体|typeface|字体族)[^A-Za-z0-9]{0,20}([A-Za-z][A-Za-z0-9 _-]{2,40})", task_text, re.I)
            if font_match and not fields:
                style["font_family"] = font_match.group(1).strip()

    def valid_length(value):
        return bool(re.fullmatch(r"\d*\.?\d+(?:px|pt|em|rem|%)?", str(value))) and number(value) > 0

    for field in ("stroke_width", "edge_width", "font_size"):
        if not valid_length(style[field]):
            warnings.append("Invalid numeric style value for " + field + "; using fallback")
            style[field] = "2" if "width" in field else "16"
    if style["title_size"] and not valid_length(style["title_size"]):
        warnings.append("Invalid title font size; ignored")
        style["title_size"] = ""
    if style["title_size"] and number(style["title_size"]) < number(style["font_size"]):
        style["title_size"] = style["font_size"]
    return style


# ---------------------------------------------------------------------------
# Painting, asset embedding and transformation
# ---------------------------------------------------------------------------

def svg_tag(name):
    return "{" + SVG_NS + "}" + name


def paint_svg(root, style, *, icon=False, warnings=None):
    """Materialize CSS and apply the unified palette/typography without moving geometry."""
    rows = list(cascade(root, warnings))
    effective_by_element = {element: effective for element, ancestors, own, effective in rows}
    has_background = False
    data_definitions = set()
    for element, ancestors, own, effective in rows:
        if semantic_role(element, effective, ancestors, root) in {"data_mark", "legend"}:
            for prop in ("fill", "stroke", "marker-start", "marker-mid", "marker-end", "clip-path", "mask"):
                for match in URL_RE.finditer(str(effective.get(prop, ""))):
                    data_definitions.add(match.group(1).lstrip("#"))
            href = element.get("href", element.get(XLINK_HREF, ""))
            if href.startswith("#"):
                data_definitions.add(href[1:])
    # Include definitions nested below a protected symbol/pattern/marker.
    for _ in range(len(data_definitions) + 1):
        before_count = len(data_definitions)
        for element in root.iter():
            if element.get("id") not in data_definitions:
                continue
            for descendant in element.iter():
                for value in descendant.attrib.values():
                    for match in URL_RE.finditer(str(value)):
                        data_definitions.add(match.group(1).lstrip("#"))
                href = descendant.get("href", descendant.get(XLINK_HREF, ""))
                if href.startswith("#"):
                    data_definitions.add(href[1:])
        if len(data_definitions) == before_count:
            break
    for element, ancestors, own, effective in rows:
        tag = local(element.tag)
        if tag == "style":
            parent = ancestors[-1] if ancestors else None
            if parent is not None:
                parent.remove(element)
            continue
        if tag == "svg" or not element.tag.startswith("{"):
            element.tag = svg_tag(tag)
        element.attrib.pop("style", None)
        for prop in RESET_PROPS:
            element.attrib.pop(prop, None)
        for name, value in own.items():
            if name not in RESET_PROPS:
                element.set(name, value)
        if tag == "stop":
            if any(ancestor.get("id") in data_definitions for ancestor in ancestors):
                element.set("stop-color", effective.get("stop-color", element.get("stop-color", "#000000")))
            else:
                offset = number(element.get("offset"), 0.0)
                element.set("stop-color", style["accent"] if offset > 0.5 else style["node_fill"])
            continue
        if tag not in SHAPES | TEXT:
            continue
        protected_definition = any(ancestor.get("id") in data_definitions for ancestor in ancestors)
        marker = any(local(a.tag) == "marker" for a in ancestors) and not protected_definition
        role = "data_mark" if protected_definition else semantic_role(element, effective, ancestors, root)
        edge = role == "connector" or marker
        accent_role = bool(re.search(r"accent|highlight|emphasis|primary|key|active|selected", element_role(element)))
        category = category_key(element, ancestors)
        if tag in TEXT:
            fill = style["text_color"]
        elif role in {"data_mark", "legend"}:
            fill = normalize_color(effective.get("fill", "none"))
        elif edge:
            if str(effective.get("fill", "")).strip().lower() in {"none", "transparent"}:
                fill = "none"
            else:
                fill = style["edge_color"]
        elif effective.get("fill", "").strip().lower() in {"none", "transparent"}:
            fill = "none"
        elif is_background(element, root) and not icon and not any(local(a.tag) in DEFS for a in ancestors):
            fill = style["background"]
            has_background = True
        elif category and category in style.get("category_colors", {}):
            fill = style["category_colors"][category]
        elif style.get("node_fill") and not str(style.get("node_fill")).lower() == "none":
            fill = style["accent"] if (icon or accent_role) else style["node_fill"]
        else:
            fill = normalize_color(effective.get("fill", "none"))
        if icon and tag not in TEXT and not edge and fill not in {"none", "transparent"}:
            fill = style["accent"] if accent_role else style["node_fill"]
        element.set("fill", fill)
        original_stroke = effective.get("stroke", "none")
        width = number(effective.get("stroke-width"), 1.0)
        if tag in TEXT:
            explicit_stroke = own.get("stroke")
            if explicit_stroke is None or is_transparent(explicit_stroke):
                element.set("stroke", "none")
            else:
                element.set("stroke", style["node_stroke"])
                element.set("stroke-width", style["stroke_width"])
        elif is_transparent(original_stroke) or width <= 0:
            element.set("stroke", "none")
        elif role in {"data_mark", "legend"}:
            element.set("stroke", normalize_color(original_stroke))
            element.set("stroke-width", effective.get("stroke-width", str(width)))
        else:
            element.set("stroke", style["edge_color"] if edge else style["node_stroke"])
            element.set("stroke-width", style["edge_width"] if edge else style["stroke_width"])
        if tag not in TEXT and role not in {"data_mark", "legend"}:
            for out_name, style_key in (("stroke-linecap", "linecap"), ("stroke-linejoin", "linejoin"),
                                        ("stroke-dasharray", "dasharray")):
                if style.get(style_key):
                    element.set(out_name, style[style_key])
        if style.get("fill_opacity") and (tag in TEXT or role not in {"data_mark", "legend"}):
            element.set("fill-opacity", style["fill_opacity"])
        if style.get("stroke_opacity") and (tag in TEXT or role not in {"data_mark", "legend"}):
            element.set("stroke-opacity", style["stroke_opacity"])
        if style.get("opacity") and role not in {"data_mark", "legend"}:
            element.set("opacity", style["opacity"])
        if tag in TEXT:
            role_text = element_role(element)
            title = bool(re.search(r"title|heading|header|caption|标题|题名", role_text)) or bool(
                any(re.search(r"title|heading|header|标题|题名", element_role(a)) for a in ancestors))
            element.set("font-family", style["font_family"])
            base_size = style["title_size"] if title and style.get("title_size") else style["font_size"]
            if tag == "tspan" and ancestors:
                parent_effective = effective_by_element.get(ancestors[-1], {})
                original_parent = number(parent_effective.get("font-size"), number(base_size, 16.0))
                original_child = number(effective.get("font-size"), original_parent)
                is_script = bool(element.get("baseline-shift") or effective.get("baseline-shift")) or str(effective.get("font-size", "")).strip().endswith("%")
                if is_script and original_parent > 0 and original_child > 0:
                    ratio = original_child / original_parent
                    base_size = str(number(base_size, 16.0) * ratio)
                    element.set("data-font-scale", f"{ratio:.10g}")
            element.set("font-size", str(base_size))
            if style.get("font_weight"):
                element.set("font-weight", style["font_weight"])
            elif effective.get("font-weight"):
                element.set("font-weight", effective["font-weight"])
            if style.get("font_style"):
                element.set("font-style", style["font_style"])
            if style.get("letter_spacing"):
                element.set("letter-spacing", style["letter_spacing"])
            if style.get("text_anchor"):
                element.set("text-anchor", style["text_anchor"])
    if not icon and not has_background and not is_transparent(style.get("background")):
        x, y, width, height = svg_box(root)
        if width > 0 and height > 0:
            root.insert(0, ET.Element(svg_tag("rect"), {
                "data-role": "background", "x": str(x), "y": str(y),
                "width": str(width), "height": str(height),
                "fill": style["background"], "stroke": "none",
            }))
    return root


def _transformed_box(box, transform):
    x, y, width, height = box
    matrix = _transform_matrix(transform)
    points = [_apply_matrix(matrix, px, py) for px, py in
              ((x, y), (x + width, y), (x + width, y + height), (x, y + height))]
    left = min(point[0] for point in points)
    top = min(point[1] for point in points)
    return left, top, max(point[0] for point in points) - left, max(point[1] for point in points) - top


def _bounds(element, root, ancestors):
    tag = local(element.tag)
    x = number(element.get("x", element.get("data-x", 0)))
    y = number(element.get("y", element.get("data-y", 0)))
    width = number(element.get("width"), 0.0)
    height = number(element.get("height"), 0.0)
    if tag in {"circle", "ellipse"}:
        radius_x = number(element.get("r", element.get("rx")), 0.0)
        radius_y = number(element.get("r", element.get("ry")), 0.0)
        x = number(element.get("cx"), 0.0) - radius_x
        y = number(element.get("cy"), 0.0) - radius_y
        width, height = 2 * radius_x, 2 * radius_y
    elif tag == "path":
        points = [point for subpath in _flatten_path(element.get("d", "")) for point in subpath]
        if points:
            x = min(point[0] for point in points)
            y = min(point[1] for point in points)
            width = max(point[0] for point in points) - x
            height = max(point[1] for point in points) - y
    elif tag in {"polyline", "polygon"}:
        values = [float(v) for v in re.findall(NUM_RE, element.get("points", ""))]
        points = list(zip(values[::2], values[1::2]))
        if points:
            x = min(point[0] for point in points)
            y = min(point[1] for point in points)
            width = max(point[0] for point in points) - x
            height = max(point[1] for point in points) - y
    elif tag == "line":
        points = [(number(element.get("x1")), number(element.get("y1"))),
                  (number(element.get("x2")), number(element.get("y2")))]
        x = min(point[0] for point in points)
        y = min(point[1] for point in points)
        width = abs(points[1][0] - points[0][0])
        height = abs(points[1][1] - points[0][1])
    elif tag == "text":
        size = number(element.get("font-size"), 16.0)
        text = "".join(element.itertext())
        width = width or max(size * 0.6, len(text) * size * 0.6)
        height = height or size * 1.25
        anchor = element.get("text-anchor", "start")
        x = x - width / 2 if anchor == "middle" else (x - width if anchor == "end" else x)
        y = y - size
    elif tag == "use" and not width:
        width, height = 24.0, 24.0
    if width <= 0 or height <= 0:
        child_boxes = []
        for child in element:
            if local(child.tag) in SHAPES | TEXT | {"g", "svg"}:
                child_box = _bounds(child, root, [])
                child_boxes.append(_transformed_box(child_box, child.get("transform", "")))
        if child_boxes:
            x = min(b[0] for b in child_boxes)
            y = min(b[1] for b in child_boxes)
            width = max(b[0] + b[2] for b in child_boxes) - x
            height = max(b[1] + b[3] for b in child_boxes) - y
    if width <= 0:
        width = 24.0
    if height <= 0:
        height = 24.0
    return x, y, width, height


def _prefix_ids(root, prefix):
    for element in root.iter():
        if element.get("id"):
            element.set("id", prefix + element.get("id"))
        for name, value in list(element.items()):
            if local(name).lower() == "href" and value.startswith("#"):
                element.set(name, "#" + prefix + value[1:])
            elif URL_RE.search(value):
                element.set(name, URL_RE.sub(lambda m: m.group(0).replace("#", "#" + prefix) if "#" in m.group(0) else m.group(0), value))


def _inline_asset_group(asset, index, bounds, style, warnings=None, preserve_aspect="xMidYMid meet"):
    x, y, width, height = bounds
    preserve_aspect = preserve_aspect or "xMidYMid meet"
    prefix = f"seriesAsset{index}_"
    kind = asset.get("kind", "svg")
    if kind == "image":
        data_uri = asset.get("data_uri")
        if not data_uri:
            return None
        g = ET.Element(svg_tag("g"), {
            "data-series-icon": asset["id"],
            "data-source-sha256": asset.get("sha256", ""),
        })
        image = ET.SubElement(g, svg_tag("image"), {
            "x": "0", "y": "0", "width": str(width), "height": str(height),
            "preserveAspectRatio": preserve_aspect, "href": data_uri,
            "{http://www.w3.org/1999/xlink}href": data_uri,
        })
        g.set("transform", f"translate({x:g} {y:g})")
        return g
    try:
        original = parse_svg(asset["source_svg"], allow_external_use=False)
    except Exception as exc:
        if warnings is not None:
            warnings.append(f"Asset {asset['id']} parse failed: {exc}")
        return None
    paint_svg(original, style, icon=True, warnings=warnings)
    _prefix_ids(original, prefix)
    _, _, asset_width, asset_height = svg_box(original)
    if asset_width <= 0 or asset_height <= 0:
        if warnings is not None:
            warnings.append(f"Asset {asset['id']} has zero viewBox")
        return None
    parts = preserve_aspect.split()
    alignment = parts[0] if parts and parts[0] != "defer" else "xMidYMid"
    mode = parts[1] if len(parts) > 1 else (parts[0] if parts and parts[0] in {"meet", "slice"} else "meet")
    if mode not in {"meet", "slice"}:
        mode = "meet"
    if alignment == "none" or mode == "none":
        scale_x, scale_y = width / asset_width, height / asset_height
        transform = f"translate({x:g} {y:g}) scale({scale_x:.10g} {scale_y:.10g}) translate({-svg_box(original)[0]:g} {-svg_box(original)[1]:g})"
        group = ET.Element(svg_tag("g"), {
            "data-series-icon": asset["id"], "data-source-sha256": asset.get("sha256", ""),
            "data-preserve-aspect-ratio": "none", "transform": transform,
        })
    else:
        scale = min(width / asset_width, height / asset_height) if mode == "meet" else max(width / asset_width, height / asset_height)
        align_x = 0.0 if "xMin" in alignment else (1.0 if "xMax" in alignment else 0.5)
        align_y = 0.0 if "YMin" in alignment else (1.0 if "YMax" in alignment else 0.5)
        offset_x = x + (width - scale * asset_width) * align_x
        offset_y = y + (height - scale * asset_height) * align_y
        if mode == "slice":
            # A nested viewport clips the overflow produced by slice.
            group = ET.Element(svg_tag("svg"), {
                "x": f"{x:g}", "y": f"{y:g}", "width": f"{width:g}", "height": f"{height:g}",
                "overflow": "hidden", "data-series-icon": asset["id"],
                "data-source-sha256": asset.get("sha256", ""), "data-preserve-aspect-ratio": preserve_aspect,
            })
            offset_x -= x
            offset_y -= y
        else:
            group = ET.Element(svg_tag("g"), {
                "data-series-icon": asset["id"], "data-source-sha256": asset.get("sha256", ""),
                "data-preserve-aspect-ratio": preserve_aspect,
            })
        transform = f"translate({offset_x:g} {offset_y:g}) scale({scale:.10g}) translate({-svg_box(original)[0]:g} {-svg_box(original)[1]:g})"
        if group.tag == svg_tag("g"):
            group.set("transform", transform)
    original_viewbox = original.get("viewBox") or f"0 0 {asset_width:g} {asset_height:g}"
    original_aspect = original.get("preserveAspectRatio")
    original.tag = svg_tag("svg")
    original.set("x", "0")
    original.set("y", "0")
    original.set("width", f"{asset_width:g}")
    original.set("height", f"{asset_height:g}")
    original.set("viewBox", original_viewbox)
    if original_aspect:
        original.set("preserveAspectRatio", original_aspect)
    else:
        original.attrib.pop("preserveAspectRatio", None)
    if group.tag == svg_tag("svg"):
        inner = ET.SubElement(group, svg_tag("g"), {"transform": transform})
        inner.append(original)
    else:
        group.append(original)
    group.set("data-placement", f"{x:g},{y:g},{width:g},{height:g}")
    return group


def embed_assets(root, assets, figure_name, style, terms, warnings=None):
    warnings = warnings if warnings is not None else []
    rows = [row for row in cascade(root) if is_visible_row(row)]
    replacer = build_term_replacer(terms or {})
    used = []
    used_details = []
    occupied = set()
    for asset in assets:
        scope = asset.get("series_scope")
        if scope and not {"*", "all", figure_name, Path(figure_name).stem, "all_figures"}.intersection(
                {str(s) for s in scope}):
            continue
        aliases = set()
        for alias in asset.get("aliases", []) + [asset.get("id", "")]:
            if alias:
                aliases.add(key(alias))
                aliases.add(key(replacer(str(alias))))
        aliases.discard("")
        if not aliases:
            continue
        places, placeholders, label_places = [], [], []
        for element, ancestors, own, effective in rows:
            if not ancestors or any(local(a.tag) in DEFS for a in ancestors):
                continue
            tag = local(element.tag)
            href = element.get("href", element.get(XLINK_HREF, ""))
            names = [element.get(k, "") for k in (
                "id", "data-asset", "data-icon", "data-asset-id", "data-series-icon", "data-asset-name",
                "data-node", "data-label", "data-name", "data-key", "aria-label", "role",
                "{http://www.inkscape.org/namespaces/inkscape}label")]
            names.extend(v for k, v in element.items() if local(k) == "label")
            names.extend(element.get("class", "").split())
            names.extend(re.sub(r"^(?:icon|asset|node|placeholder|object)[-_ ]+", "", v, flags=re.I) for v in list(names))
            if href and not href.startswith("data:"):
                names.append(Path(href.split("#")[0]).stem or href.lstrip("#"))
            name_keys = {key(v) for v in names if v}
            if tag == "text":
                label = key("".join(element.itertext()))
                if aliases.intersection(name_keys) or any(
                        alias == label or (len(alias) >= 4 and re.search(
                            r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])", label)) for alias in aliases):
                    label_places.append((element, ancestors))
            elif tag in {"image", "use", "g", "rect", "circle", "ellipse"} and not is_background(element, root):
                if aliases.intersection(name_keys):
                    (places if tag in {"image", "use"} else placeholders).append((element, ancestors))
        if places:
            places = places + placeholders
        else:
            places = placeholders or label_places
        for element, ancestors in places:
            if element in occupied:
                raise ValueError(f"Ambiguous asset mapping in {figure_name}: element matched more than one asset, including {asset['id']}")
        limit = asset.get("count")
        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValueError(f"Asset {asset['id']} count must be a non-negative integer")
        if isinstance(limit, int) and limit >= 0:
            if len(places) > limit:
                raise ValueError(f"Asset {asset['id']} matched {len(places)} locations in {figure_name}, exceeding exact count {limit}")
            places = places[:limit]
        for element, ancestors in places:
            parent = ancestors[-1]
            tag = local(element.tag)
            bounds = _bounds(element, root, ancestors)
            if tag == "text":
                size = number(style.get("font_size"), 16.0)
                bounds = (max(0.0, bounds[0]), max(0.0, bounds[1] - size), size * 1.25, size * 1.25)
            elif tag in {"rect", "circle", "ellipse"}:
                x, y, width, height = bounds
                side = min(width * 0.35, height * 0.35)
                bounds = (x + (width - side) / 2, y + height * 0.04, side, side)
            group = _inline_asset_group(asset, len(used), bounds, style, warnings,
                                        element.get("preserveAspectRatio", "xMidYMid meet"))
            if group is None:
                continue
            if tag in {"image", "use"}:
                for name, value in element.items():
                    if local(name).lower() not in {"href", "xlink:href", "x", "y", "width", "height",
                                                   "preserveaspectratio", "transform"}:
                        group.set(name, value)
                if element.get("transform"):
                    group.set("transform", element.get("transform") + " " + group.get("transform", ""))
                group.tail = element.tail
                parent.insert(list(parent).index(element), group)
                parent.remove(element)
            else:
                if element.get("transform"):
                    group.set("transform", element.get("transform") + " " + group.get("transform", ""))
                if tag in {"g", "text"}:
                    parent.append(group)
                else:
                    role_text = element_role(element)
                    dedicated_placeholder = bool(
                        re.search(r"placeholder|icon|asset|symbol|glyph", role_text)
                        or (local(element.tag) in {"rect", "circle", "ellipse"}
                            and number(element.get("width", element.get("r", element.get("rx"))), 100) <= 100
                            and number(element.get("height", element.get("r", element.get("ry"))), 100) <= 100
                            and not any(local(a.tag) == "g" and re.search(
                                r"node|step|stage|box|panel|cell|unit", element_role(a)) for a in ancestors)))
                    parent.insert(list(parent).index(element), group)
                    if dedicated_placeholder:
                        parent.remove(element)
                    else:
                        parent.remove(group)
                        parent.insert(list(parent).index(element) + 1, group)
            occupied.add(element)
            used.append(asset["id"])
            used_details.append({"asset": asset["id"], "figure": figure_name,
                                 "matched_tag": tag, "source_sha256": asset.get("sha256", "")})
    return used, used_details


def transform_svg(path: Path, style, assets, terms, figure_name, warnings=None):
    warnings = warnings if warnings is not None else []
    root = parse_svg(path.read_bytes())
    replace_terms(root, terms)
    paint_svg(root, style, warnings=warnings)
    used, details = embed_assets(root, assets, figure_name, style, terms, warnings)
    try:
        check_links(root)
    except ValueError as exc:
        # Try one final local-only inline of any remaining external <image>/<use>.
        warnings.append(f"{figure_name}: {exc}")
    return root, used, details


# ---------------------------------------------------------------------------
# PNG inspection and rendering
# ---------------------------------------------------------------------------

def png_info(path: Path):
    data = Path(path).read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Bad PNG signature")
    i, stream, chunks = 8, bytearray(), []
    while i + 8 <= len(data):
        n, kind = struct.unpack_from(">I4s", data, i)
        if i + 12 + n > len(data):
            raise ValueError("Truncated PNG chunk")
        raw = data[i + 8:i + 8 + n]
        if zlib.crc32(kind + raw) != struct.unpack_from(">I", data, i + 8 + n)[0]:
            raise ValueError("Bad PNG CRC")
        chunks.append(kind)
        if kind == b"IDAT":
            stream.extend(raw)
        i += n + 12
    if not chunks or chunks[0] != b"IHDR" or chunks[-1] != b"IEND" or not stream:
        raise ValueError("Incomplete PNG")
    width, height, depth, color_type, comp, filt, interlace = struct.unpack_from(">IIBBBBB", data, 16)
    if not width or not height or width * height > 80_000_000 or comp or filt or interlace > 1:
        raise ValueError("Invalid or oversized PNG")
    bits_per_pixel = depth * {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
    row_size = 1 + (bits_per_pixel * width + 7) // 8
    dec = zlib.decompressobj()
    pixels = dec.decompress(stream, (row_size + 16) * height + 128)
    if not dec.eof or (not interlace and (len(pixels) != row_size * height or any(b > 4 for b in pixels[::row_size]))):
        raise ValueError("Invalid PNG scanlines")
    info = {"width": width, "height": height, "sha256": sha256_bytes(data)}
    try:
        from PIL import Image
        with Image.open(path) as image:
            image.load()
            rgba = image.convert("RGBA")
            info["blank"] = all(low == high for low, high in rgba.getextrema()) or not rgba.getbbox()
            small = rgba.copy()
            small.thumbnail((128, 128))
            info["dominant_colors"] = ["#%02x%02x%02x" % p[:3] for p, _ in Counter(
                p for p in small.getdata() if p[3] > 0).most_common(8)]
    except ImportError:
        info["limitations"] = ["Pillow unavailable; blank/pixel checks skipped"]
    return info


def image_info(path):
    """Return raster metadata without assuming that every input is PNG."""
    path = Path(path)
    if path.suffix.lower() == ".png":
        return png_info(path)
    try:
        from PIL import Image
        from collections import Counter
        with Image.open(path) as source:
            rgba = source.convert("RGBA")
            small = rgba.copy()
            small.thumbnail((128, 128))
            return {"width": source.width, "height": source.height, "format": source.format,
                    "animated": bool(getattr(source, "is_animated", False)),
                    "frames": int(getattr(source, "n_frames", 1)),
                    "sha256": sha256_file(path),
                    "blank": all(low == high for low, high in rgba.getextrema()) or not rgba.getbbox(),
                    "dominant_colors": ["#%02x%02x%02x" % pixel[:3] for pixel, _ in Counter(
                        pixel for pixel in small.getdata() if pixel[3] > 0).most_common(8)]}
    except ImportError:
        return {"sha256": sha256_file(path), "limitations": ["Pillow unavailable; non-PNG raster checks unavailable"]}


def convert_to_png(source, destination):
    """Copy PNG bytes or perform a real raster conversion for other formats."""
    source, destination = Path(source), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.suffix.lower() == ".png":
        if source.resolve() != destination.resolve():
            shutil.copyfile(source, destination)
        return
    from PIL import Image, ImageOps
    with Image.open(source) as image:
        if getattr(image, "is_animated", False):
            raise ValueError("Animated raster input is unsupported; provide a specific static frame")
        icc_profile = image.info.get("icc_profile")
        image = ImageOps.exif_transpose(image)
        if image.mode not in {"RGB", "RGBA"}:
            image = image.convert("RGBA")
        save_options = {"format": "PNG"}
        if icc_profile:
            save_options["icc_profile"] = icc_profile
        image.save(destination, **save_options)


def _run_renderer(command, timeout=60):
    if _ACTIVE_RENDER_DEADLINE is not None:
        timeout = min(timeout, _ACTIVE_RENDER_DEADLINE - time.monotonic())
        if timeout <= 0:
            return False, "global rendering deadline exhausted"
    try:
        completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   timeout=timeout, check=False)
        return completed.returncode == 0, (completed.stderr or completed.stdout or b"").decode("utf-8", "replace")[:400]
    except (OSError, subprocess.SubprocessError) as exc:
        return False, type(exc).__name__ + ": " + str(exc)


def _qt_python_code():
    return r"""
import sys
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QGuiApplication, QImage, QPainter
from PyQt5.QtSvg import QSvgRenderer
app = QGuiApplication(['preview', '-platform', 'offscreen'])
renderer = QSvgRenderer(sys.argv[1])
size = renderer.defaultSize()
zoom = float(sys.argv[3]) if len(sys.argv) > 3 else 1.0
if not renderer.isValid() or size.width() <= 0 or size.height() <= 0 or size.width() * size.height() * zoom * zoom > 80000000:
    sys.exit(1)
image = QImage(round(size.width() * zoom), round(size.height() * zoom), QImage.Format_ARGB32)
image.fill(Qt.transparent)
painter = QPainter(image)
painter.scale(zoom, zoom)
renderer.render(painter)
painter.end()
sys.exit(0 if image.save(sys.argv[2]) else 1)
"""


def _pyside_python_code():
    return _qt_python_code().replace("PyQt5", "PySide6")


def _svglib_render(svg_path, png_path, zoom=1.0):
    try:
        from svglib.svglib import svg2rlg
        from reportlab.graphics import renderPM
        drawing = svg2rlg(str(svg_path))
        if drawing is None:
            return False, "svglib returned no drawing"
        renderPM.drawToFile(drawing, str(png_path), fmt="PNG", dpi=96 * zoom)
        return png_path.is_file(), "svglib/reportlab failed"
    except Exception as exc:
        return False, type(exc).__name__ + ": " + str(exc)


def browser_renderers():
    """Return available Chromium-family executables without machine-specific session paths."""
    candidates = []
    override = os.environ.get("SERIES_BROWSER")
    if override:
        candidates.append(("custom-browser", override))
    for name, binary in (("msedge", "msedge"), ("chromium", "chromium"),
                         ("chrome", "google-chrome"), ("chrome", "chrome")):
        exe = shutil.which(binary)
        if exe:
            candidates.append((name, exe))
    if os.name == "nt":
        roots = [os.environ.get("PROGRAMFILES(X86)"), os.environ.get("PROGRAMFILES"),
                 os.environ.get("LOCALAPPDATA")]
        program_files = os.environ.get("PROGRAMFILES")
        if program_files:
            roots.insert(0, str(Path(program_files).parent / "Program Files (x86)"))
        for root in filter(None, roots):
            for name, relative in (
                    ("msedge", r"Microsoft\Edge\Application\msedge.exe"),
                    ("chrome", r"Google\Chrome\Application\chrome.exe"),
                    ("chromium", r"Chromium\Application\chrome.exe")):
                exe = Path(root) / relative
                if exe.is_file():
                    candidates.append((name, str(exe)))
    unique = []
    seen = set()
    for name, exe in candidates:
        resolved = str(Path(exe).resolve())
        if resolved not in seen:
            seen.add(resolved)
            unique.append((name, resolved))
    return unique


def _browser_render(svg_path, png_path, executable, zoom=1.0):
    root = parse_svg(Path(svg_path).read_bytes())
    _, _, width, height = svg_box(root)
    if width <= 0 or height <= 0:
        return False, "invalid SVG canvas"
    scale = zoom * min(1.0, 4096 / (width * zoom), 4096 / (height * zoom), 1400 / (height * zoom))
    pixel_width = max(1, round(width * scale))
    pixel_height = max(1, round(height * scale))
    with tempfile.TemporaryDirectory(prefix="series-browser-") as tmp:
        tmp = Path(tmp)
        profile = tmp / "profile"
        profile.mkdir()
        html_path = tmp / "preview.html"
        svg_text = ET.tostring(root, encoding="unicode")
        html_path.write_text(
            "<!doctype html><html><head><meta charset='utf-8'><style>"
            "html,body{margin:0;width:100%;height:100%;overflow:hidden;background:#fff}"
            "svg{display:block;width:100vw!important;height:100vh!important}"
            "</style></head><body>" + svg_text + "</body></html>", encoding="utf-8")
        command = [
            executable, "--headless=new", "--disable-gpu", "--disable-extensions",
            "--no-sandbox", "--disable-dev-shm-usage", "--disable-background-networking",
            "--no-first-run", "--no-default-browser-check", "--hide-scrollbars", "--force-device-scale-factor=1",
            "--allow-file-access-from-files", "--user-data-dir=" + str(profile),
            f"--window-size={pixel_width},{pixel_height}", "--screenshot=" + str(png_path),
            html_path.resolve().as_uri(),
        ]
        ok, message = _run_renderer(command, timeout=90)
        if not ok or not Path(png_path).is_file():
            return False, message or "browser produced no screenshot"
    info = png_info(png_path)
    if (info.get("width"), info.get("height")) != (pixel_width, pixel_height):
        return False, f"browser screenshot dimensions {info.get('width')}x{info.get('height')} != {pixel_width}x{pixel_height}"
    return True, ""


def render_png(svg_path: Path, png_path: Path, *, allow_geometry_fallback=True, scale=1.0, deadline=None):
    """Render SVG with a verified backend, optional global monotonic deadline and backend caching."""
    svg_path, png_path = Path(svg_path), Path(png_path)
    scale = max(0.1, min(float(scale or 1.0), 8.0))
    png_path.parent.mkdir(parents=True, exist_ok=True)
    notes = []
    candidates = []

    def try_backend(name, action):
        safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", name)
        temp = png_path.with_name(png_path.stem + f".{safe_name}.tmp.png")
        try:
            ok, message = action(temp)
            if not ok or not temp.is_file():
                notes.append(f"{name}: {message or 'failed'}")
                return None
            info = png_info(temp)
            if info.get("blank"):
                notes.append(f"{name}: blank output")
                return None
            os.replace(temp, png_path)
            return name, info
        except Exception as exc:
            notes.append(f"{name}: {type(exc).__name__}: {str(exc)[:180]}")
            return None
        finally:
            if temp.exists():
                try:
                    temp.unlink()
                except OSError:
                    pass

    # 1) cairosvg in a child process for isolation.
    def cairo_action(out):
        code = ("import cairosvg,sys; cairosvg.svg2png(url=sys.argv[1], write_to=sys.argv[2], scale=float(sys.argv[3]))")
        return _run_renderer([sys.executable, "-B", "-c", code, str(svg_path), str(out), str(scale)], timeout=90)
    candidates.append(("cairosvg", cairo_action))

    # 2) Native CLI renderers.
    for binary, args in (
        ("rsvg-convert", lambda s, o: [s, "--zoom", str(scale), "-o", o]),
        ("resvg", lambda s, o: [s, "--zoom", str(scale), o]),
        ("inkscape", lambda s, o: [s, "--export-type=png", "--export-dpi=" + str(96 * scale), "--export-filename=" + o]),
        ("magick", lambda s, o: ["-density", str(96 * scale), s, o]),
    ):
        exe = shutil.which(binary)
        if exe:
            candidates.append((binary, lambda out, exe=exe, args=args: _run_renderer([exe, *args(str(svg_path), str(out))], timeout=90)))
    if os.name != "nt":
        exe = shutil.which("convert")
        if exe:
            candidates.append(("convert", lambda out, exe=exe: _run_renderer([exe, "-density", str(96 * scale), str(svg_path), str(out)], timeout=90)))

    # 3) Chromium-family browsers render the complete SVG, including text and markers.
    for browser_name, executable in browser_renderers():
        candidates.append((browser_name + "/headless",
                           lambda out, executable=executable: _browser_render(svg_path, out, executable, scale)))

    # 4) Qt bindings.
    for module_name, code in (("PyQt5", _qt_python_code()), ("PySide6", _pyside_python_code())):
        if shutil.which(sys.executable):
            try:
                import importlib.util
                if importlib.util.find_spec(module_name):
                    candidates.append((module_name + "/QtSvg",
                                       lambda out, code=code: _run_renderer([sys.executable, "-B", "-c", code, str(svg_path), str(out), str(scale)], timeout=90)))
            except Exception:
                pass

    # 5) svglib/reportlab pure-Python fallback.
    try:
        import importlib.util
        if importlib.util.find_spec("svglib") and importlib.util.find_spec("reportlab"):
            candidates.append(("svglib", lambda out: _svglib_render(svg_path, out, scale)))
    except Exception:
        pass

    global _RENDERER_CACHE, _ACTIVE_RENDER_DEADLINE
    if _RENDERER_CACHE:
        candidates.sort(key=lambda item: 0 if item[0] == _RENDERER_CACHE else 1)
    previous_deadline = _ACTIVE_RENDER_DEADLINE
    _ACTIVE_RENDER_DEADLINE = deadline
    try:
        for name, action in candidates:
            if deadline is not None and time.monotonic() >= deadline:
                notes.append("global rendering deadline exhausted")
                break
            result = try_backend(name, action)
            if result:
                _RENDERER_CACHE = name
                return result[0], result[1], notes
        if allow_geometry_fallback and (deadline is None or time.monotonic() < deadline):
            engine, info, extra = geometry_render(svg_path, png_path, scale=scale)
            notes.extend(extra)
            if engine:
                return engine, info, notes
        return None, None, notes + ["No verified SVG rasterizer available within the time budget"]
    finally:
        _ACTIVE_RENDER_DEADLINE = previous_deadline


def _identity_matrix():
    return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _matrix_mul(left, right):
    a, b, c, d, e, f = left
    g, h, i, j, k, l = right
    return (a * g + c * h, b * g + d * h,
            a * i + c * j, b * i + d * j,
            a * k + c * l + e, b * k + d * l + f)


def _transform_matrix(text):
    matrix = _identity_matrix()
    for op, raw in re.findall(r"(\w+)\(([^)]*)\)", text or ""):
        args = [float(v) for v in re.findall(NUM_RE, raw)]
        if not args:
            continue
        if op == "translate":
            step = (1.0, 0.0, 0.0, 1.0, args[0], args[1] if len(args) > 1 else 0.0)
        elif op == "scale":
            sx = args[0]
            sy = args[1] if len(args) > 1 else sx
            step = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif op == "matrix" and len(args) >= 6:
            step = tuple(args[:6])
        elif op == "rotate":
            angle = math.radians(args[0])
            cos_v, sin_v = math.cos(angle), math.sin(angle)
            rotate = (cos_v, sin_v, -sin_v, cos_v, 0.0, 0.0)
            if len(args) >= 3:
                cx, cy = args[1], args[2]
                to_origin = (1.0, 0.0, 0.0, 1.0, -cx, -cy)
                back = (1.0, 0.0, 0.0, 1.0, cx, cy)
                step = _matrix_mul(_matrix_mul(back, rotate), to_origin)
            else:
                step = rotate
        elif op == "skewX":
            step = (1.0, 0.0, math.tan(math.radians(args[0])), 1.0, 0.0, 0.0)
        elif op == "skewY":
            step = (1.0, math.tan(math.radians(args[0])), 0.0, 1.0, 0.0, 0.0)
        else:
            continue
        matrix = _matrix_mul(matrix, step)
    return matrix


def _apply_matrix(matrix, x, y):
    a, b, c, d, e, f = matrix
    return a * x + c * y + e, b * x + d * y + f


def _flatten_path(data):
    tokens = re.findall(r"[MmZzLlHhVvCcSsQqTtAa]|[-+]?(?:\d*\.?\d+)(?:[eE][-+]?\d+)?", data or "")
    index = 0
    command = ""
    current = (0.0, 0.0)
    start = (0.0, 0.0)
    previous_ctrl = None
    previous_cmd = ""
    subpaths = []
    points = []

    def take(count):
        nonlocal index
        values = [float(tokens[index + i]) for i in range(count) if index + i < len(tokens) and not re.match(r"[A-Za-z]", tokens[index + i])]
        index += count
        return values if len(values) == count else None

    while index < len(tokens):
        token = tokens[index]
        if re.match(r"[A-Za-z]", token):
            command = token
            index += 1
        elif not command:
            break
        relative = command.islower()
        upper = command.upper()
        if upper == "Z":
            if points:
                points.append(start)
                subpaths.append(points)
                points = []
            current = start
            previous_ctrl = None
            previous_cmd = upper
            command = ""
            continue
        if upper in {"M", "L", "T"}:
            values = take(2)
            if not values:
                break
            x, y = values
            if relative:
                x, y = current[0] + x, current[1] + y
            if upper == "M":
                if len(points) > 1:
                    subpaths.append(points)
                points = [(x, y)]
                start = (x, y)
                command = "l" if relative else "L"
            elif upper == "T":
                ctrl = (2 * current[0] - previous_ctrl[0], 2 * current[1] - previous_ctrl[1]) if previous_ctrl else current
                for step in range(1, 21):
                    t = step / 20
                    px = (1 - t) ** 2 * current[0] + 2 * (1 - t) * t * ctrl[0] + t ** 2 * x
                    py = (1 - t) ** 2 * current[1] + 2 * (1 - t) * t * ctrl[1] + t ** 2 * y
                    points.append((px, py))
                previous_ctrl = ctrl
            else:
                points.append((x, y))
                previous_ctrl = None
            current = (x, y)
        elif upper in {"H", "V"}:
            value = take(1)
            if not value:
                break
            x, y = current
            if upper == "H":
                x = x + value[0] if relative else value[0]
            else:
                y = y + value[0] if relative else value[0]
            current = (x, y)
            points.append(current)
            previous_ctrl = None
        elif upper in {"C", "S", "Q"}:
            values = take(6 if upper == "C" else 4)
            if not values:
                break
            if upper == "C":
                c1, c2, end = (values[0], values[1]), (values[2], values[3]), (values[4], values[5])
                if relative:
                    c1 = (current[0] + c1[0], current[1] + c1[1])
                    c2 = (current[0] + c2[0], current[1] + c2[1])
                    end = (current[0] + end[0], current[1] + end[1])
            elif upper == "S":
                c1 = (2 * current[0] - previous_ctrl[0], 2 * current[1] - previous_ctrl[1]) if previous_ctrl and previous_cmd in {"C", "S"} else current
                c2, end = (values[0], values[1]), (values[2], values[3])
                if relative:
                    c2 = (current[0] + c2[0], current[1] + c2[1])
                    end = (current[0] + end[0], current[1] + end[1])
            else:
                c1, end = (values[0], values[1]), (values[2], values[3])
                if relative:
                    c1 = (current[0] + c1[0], current[1] + c1[1])
                    end = (current[0] + end[0], current[1] + end[1])
                c2 = c1
            for step in range(1, 25):
                t = step / 24
                if upper == "Q":
                    px = (1 - t) ** 2 * current[0] + 2 * (1 - t) * t * c1[0] + t ** 2 * end[0]
                    py = (1 - t) ** 2 * current[1] + 2 * (1 - t) * t * c1[1] + t ** 2 * end[1]
                else:
                    px = ((1 - t) ** 3 * current[0] + 3 * (1 - t) ** 2 * t * c1[0]
                          + 3 * (1 - t) * t ** 2 * c2[0] + t ** 3 * end[0])
                    py = ((1 - t) ** 3 * current[1] + 3 * (1 - t) ** 2 * t * c1[1]
                          + 3 * (1 - t) * t ** 2 * c2[1] + t ** 3 * end[1])
                points.append((px, py))
            previous_ctrl = c2 if upper in {"C", "S"} else c1
            current = end
        elif upper == "A":
            values = take(7)
            if not values:
                break
            rx, ry, rotation, large_arc, sweep, x, y = values
            if relative:
                x, y = current[0] + x, current[1] + y
            # Approximate an arc by a straight chord; sufficient for a fallback preview.
            points.append((x, y))
            current = (x, y)
            previous_ctrl = None
        else:
            break
        previous_cmd = upper
    if len(points) > 1:
        subpaths.append(points)
    return subpaths


def geometry_render(svg_path: Path, png_path: Path, height=720, scale=None):
    """Approximate primitives/path preview used only when no real SVG rasterizer exists."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None, None, ["Pillow unavailable for geometry fallback"]
    root = parse_svg(svg_path.read_bytes())
    x0, y0, width, height_box = svg_box(root)
    if width <= 0 or height_box <= 0:
        return None, None, ["Invalid SVG canvas for geometry fallback"]
    if scale is not None:
        scale = min(float(scale), 4096 / max(width, 1), 4096 / max(height_box, 1))
    else:
        scale = min(4096 / max(width, 1), 4096 / max(height_box, 1), 1400 / max(height_box, 1))
    image = Image.new("RGB", (max(1, round(width * scale)), max(1, round(height_box * scale))), "white")
    draw = ImageDraw.Draw(image)
    for element, ancestors, own, style in cascade(root):
        if not is_visible_row((element, ancestors, own, style)):
            continue
        tag = local(element.tag)
        if tag in {"g", "svg", "defs", "style", "title", "desc", "metadata"}:
            continue
        def val(name, default=0.0):
            return number(element.get(name), default)
        matrix = _identity_matrix()
        for node in [*ancestors, element]:
            matrix = _matrix_mul(matrix, _transform_matrix(node.get("transform", "")))
        def pt(x, y):
            px, py = _apply_matrix(matrix, x, y)
            return ((px - x0) * scale, (py - y0) * scale)
        fill = None if str(style.get("fill", "none")).lower() in {"none", "transparent"} else normalize_color(style.get("fill"))
        stroke = None if str(style.get("stroke", "none")).lower() in {"none", "transparent"} else normalize_color(style.get("stroke"))
        line_width = max(1, round(number(style.get("stroke-width"), 1) * scale))
        try:
            if tag == "rect":
                left, top = val("x"), val("y")
                right, bottom = left + val("width"), top + val("height")
                corners = [pt(left, top), pt(right, top), pt(right, bottom), pt(left, bottom)]
                draw.polygon(corners, fill=fill, outline=stroke)
                if stroke and line_width > 1:
                    draw.line(corners + [corners[0]], fill=stroke, width=line_width)
            elif tag in {"circle", "ellipse"}:
                cx, cy = val("cx"), val("cy")
                rx = val("r", val("rx"))
                ry = val("r", val("ry"))
                points = [pt(cx + rx * math.cos(2 * math.pi * i / 32), cy + ry * math.sin(2 * math.pi * i / 32))
                          for i in range(32)]
                draw.polygon(points, fill=fill, outline=stroke)
                if stroke and line_width > 1:
                    draw.line(points + [points[0]], fill=stroke, width=line_width)
            elif tag == "line":
                draw.line([pt(val("x1"), val("y1")), pt(val("x2"), val("y2"))],
                          fill=stroke or "#000000", width=line_width)
            elif tag == "path":
                for subpath in _flatten_path(element.get("d", "")):
                    points = [pt(x, y) for x, y in subpath]
                    if len(points) >= 3 and fill:
                        draw.polygon(points, fill=fill, outline=stroke)
                    if len(points) >= 2 and stroke:
                        draw.line(points, fill=stroke, width=line_width)
            elif tag in {"polygon", "polyline"}:
                values = list(map(float, re.findall(NUM_RE, element.get("points", ""))))
                points = [pt(values[i], values[i + 1]) for i in range(0, len(values) - 1, 2)]
                if len(points) >= 2:
                    if tag == "polygon":
                        draw.polygon(points, fill=fill, outline=stroke)
                        if stroke and line_width > 1:
                            draw.line(points + [points[0]], fill=stroke, width=line_width)
                    else:
                        draw.line(points, fill=stroke or "#000000", width=line_width)
            elif tag == "text":
                text = "".join(element.itertext())
                if text.strip():
                    px = max(7, round(number(style.get("font-size"), 16) * scale))
                    try:
                        font = ImageFont.load_default(size=px)
                    except TypeError:
                        font = ImageFont.load_default()
                    tx, ty = pt(val("x"), val("y"))
                    anchor = str(style.get("text-anchor", "start")).lower()
                    if anchor == "middle":
                        tx -= px * len(text) * 0.28
                    elif anchor == "end":
                        tx -= px * len(text) * 0.56
                    draw.text((tx, ty - px), text, fill=fill or "#000000", font=font)
        except Exception:
            continue
    png_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(png_path)
    info = png_info(png_path)
    return "geometry-fallback", info, ["Approximate geometry fallback used; complex SVG features may be simplified"]


def image_data_uri(path: Path) -> str:
    suffix = path.suffix.lower()
    mime = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}.get(suffix.lstrip("."), "image/png")
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def raster_wrapper_svg(raster_path: Path, width=None, height=None):
    uri = image_data_uri(raster_path)
    if width is None or height is None:
        try:
            from PIL import Image
            with Image.open(raster_path) as image:
                width, height = image.size
        except Exception:
            width, height = 1200, 800
    root = ET.Element(svg_tag("svg"), {
        "viewBox": f"0 0 {int(width)} {int(height)}",
        "width": str(int(width)), "height": str(int(height)),
        "data-series-raster-wrapper": "true", "data-editability": "raster-only",
    })
    ET.SubElement(root, svg_tag("image"), {"x": "0", "y": "0", "width": str(int(width)),
                                           "height": str(int(height)), "href": uri})
    return root


def inspect_font(requested_family):
    """Resolve a requested font to an actually installed font when possible."""
    requested = str(requested_family or "DejaVu Sans").split(",")[0].strip().strip("'\"")
    report = {"requested": requested, "resolved": requested, "available": None,
              "substituted": False, "backend": None, "path": None}
    fc_match = shutil.which("fc-match")
    if fc_match:
        try:
            completed = subprocess.run([fc_match, "-f", "%{family}\n%{file}\n", requested],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15, check=False)
            if completed.returncode == 0:
                lines = completed.stdout.decode("utf-8", "replace").splitlines()
                if lines and lines[0].strip():
                    resolved = lines[0].split(",")[0].strip()
                    report.update({"resolved": resolved, "available": key(resolved) == key(requested),
                                   "substituted": key(resolved) != key(requested), "backend": "fc-match",
                                   "path": lines[1].strip() if len(lines) > 1 else None})
                    return report
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        from matplotlib import font_manager
        try:
            path = font_manager.findfont(font_manager.FontProperties(family=requested), fallback_to_default=False)
            report.update({"available": True, "backend": "matplotlib", "path": str(path)})
            return report
        except ValueError:
            fallback = font_manager.findfont(font_manager.FontProperties(family="DejaVu Sans"))
            report.update({"resolved": "DejaVu Sans", "available": False, "substituted": True,
                           "backend": "matplotlib", "path": str(fallback)})
            return report
    except Exception:
        pass
    if os.name == "nt":
        fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        common = {"arial": "arial.ttf", "times new roman": "times.ttf", "courier new": "cour.ttf",
                  "calibri": "calibri.ttf", "segoe ui": "segoeui.ttf"}
        candidate = fonts_dir / common.get(requested.lower(), "")
        if candidate.is_file():
            report.update({"available": True, "backend": "windows-fonts", "path": str(candidate)})
            return report
        if (fonts_dir / "arial.ttf").is_file():
            report.update({"resolved": "Arial", "available": False, "substituted": True,
                           "backend": "windows-fonts", "path": str(fonts_dir / "arial.ttf")})
    return report


def text_layout_warnings(root, font_report=None):
    """Conservative canvas/node overflow and text overlap checks after font normalization."""
    font_report = font_report or {}
    try:
        from PIL import ImageFont
    except ImportError:
        ImageFont = None
    font_path = font_report.get("path")
    x0, y0, canvas_width, canvas_height = svg_box(root)
    warnings, text_boxes, asset_boxes = [], [], []
    clip_paths = {element.get("id"): element for element in root.iter()
                  if local(element.tag) == "clipPath" and element.get("id")}
    all_rows = list(cascade(root))
    rows = [row for row in all_rows if is_visible_row(row)]
    for element, ancestors, own, style in all_rows:
        placement = element.get("data-placement")
        if element.get("data-series-icon") and placement:
            values = [number(value) for value in placement.split(",")]
            if len(values) == 4:
                asset_boxes.append(tuple(values))
        elif local(element.tag) in {"image", "use"}:
            href = element.get("href", element.get(XLINK_HREF, ""))
            if href and not href.startswith("data:"):
                asset_boxes.append(_bounds(element, root, ancestors))

    def intersection(left, right):
        ax, ay, aw, ah = left
        bx, by, bw, bh = right
        return max(0.0, min(ax + aw, bx + bw) - max(ax, bx)) * max(0.0, min(ay + ah, by + bh) - max(ay, by))

    for element, ancestors, own, style in rows:
        if local(element.tag) != "text":
            continue
        text = "".join(element.itertext()).strip()
        if not text:
            continue
        size = max(1.0, number(style.get("font-size"), 16.0))
        width = len(text) * size * 0.56
        if ImageFont and font_path and Path(font_path).is_file():
            try:
                font = ImageFont.truetype(font_path, max(1, round(size * 4)))
                width = font.getlength(text) / 4
            except Exception:
                pass
        x = number(element.get("x"), 0.0)
        y = number(element.get("y"), 0.0)
        anchor = str(style.get("text-anchor", "start")).lower()
        left = x - width / 2 if anchor == "middle" else (x - width if anchor == "end" else x)
        local_box = (left, y - size, width, size * 1.25)
        matrix = _identity_matrix()
        for node in [*ancestors, element]:
            matrix = _matrix_mul(matrix, _transform_matrix(node.get("transform", "")))
        corners = [_apply_matrix(matrix, px, py) for px, py in
                   ((left, local_box[1]), (left + width, local_box[1]),
                    (left + width, local_box[1] + local_box[3]), (left, local_box[1] + local_box[3]))]
        box = (min(point[0] for point in corners), min(point[1] for point in corners),
               max(point[0] for point in corners) - min(point[0] for point in corners),
               max(point[1] for point in corners) - min(point[1] for point in corners))
        left, top, box_width, box_height = box
        label = text[:40]
        text_boxes.append((box, label))
        if left < x0 - 0.5 or left + box_width > x0 + canvas_width + 0.5 or top < y0 - 0.5 or top + box_height > y0 + canvas_height + 0.5:
            warnings.append(f"Text outside canvas: {label}")
        clip_reference = next((node.get("clip-path") for node in (element, *reversed(ancestors))
                               if node.get("clip-path")), None)
        match = URL_RE.search(clip_reference or "")
        clip = clip_paths.get(match.group(1).lstrip("#")) if match else None
        clip_rect = next((child for child in clip if local(child.tag) == "rect"), None) if clip is not None else None
        if clip_rect is not None:
            clip_box = (number(clip_rect.get("x")), number(clip_rect.get("y")),
                        number(clip_rect.get("width")), number(clip_rect.get("height")))
            if clip_rect.get("transform") or (clip is not None and clip.get("transform")):
                warnings.append(f"Text clip geometry requires visual review: {label}")
            elif intersection(box, clip_box) < 0.98 * box_width * box_height:
                warnings.append(f"Text may be clipped by clipPath: {label}")
        for ancestor in reversed(ancestors):
            if local(ancestor.tag) != "g" or not (
                    re.search(r"node|step|stage|box|cell|panel|module", element_role(ancestor)) or category_key(ancestor)):
                continue
            rect = next((child for child in ancestor if local(child.tag) == "rect"), None)
            if rect is None:
                continue
            rect_width = number(rect.get("width"), 0.0)
            if rect_width > 0 and width > rect_width * 1.08:
                warnings.append(f"Text may overflow node ({width:.1f} > {rect_width:.1f}): {label}")
            break
        for asset_box in asset_boxes:
            if intersection(box, asset_box) > 0.03 * width * size:
                warnings.append(f"Text overlaps asset icon: {label}")
                break
    for index, (left, left_label) in enumerate(text_boxes):
        for right, right_label in text_boxes[index + 1:]:
            area = intersection(left, right)
            if area > 0.08 * min(left[2] * left[3], right[2] * right[3]):
                warnings.append(f"Text overlap: {left_label} / {right_label}")
    return list(dict.fromkeys(warnings))


def style_lock_prompt(style, labels_by_figure=None, extra_rules=None):
    data = {
        "style": {k: style[k] for k in ("palette", "primary", "secondary", "accent", "background",
                                        "text_color", "node_fill", "node_stroke", "edge_color",
                                        "stroke_width", "edge_width", "font_family", "font_size",
                                        "title_size", "font_weight") if k in style},
        "labels": labels_by_figure or {},
        "rules": extra_rules or [],
    }
    return (
        "Use the reference style lock exactly. Keep all figure panels, node counts, connector "
        "endpoints and directions, text labels, numbers, units and scientific qualifiers unchanged. "
        "Use one consistent icon per object from reusable_assets_map.json and never invent new "
        "scientific objects. Keep backgrounds, palette, stroke widths and font hierarchy identical "
        "across every figure in the series. Style lock JSON: "
        + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    )
