"""Case/input discovery, style/asset extraction and output-contract planning."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
from pathlib import Path

from series_core import (
    DEFS, SHAPES, TEXT, URL_RE, XLINK_HREF, browser_renderers, build_term_replacer, cascade, category_key, check_links,
    element_role, is_background, is_color, is_edge, is_visible_row, key, local, load_terms,
    natural_key, normalize_color, normalize_style, number, parse_svg, read_json, safe_stem, inspect_font,
    sha256_bytes, sha256_file, svg_box, svg_info, semantic_role, inside, image_data_uri, image_info, write_json,
)

IMAGE_SUFFIXES = {".svg", ".png", ".jpg", ".jpeg", ".webp", ".gif"}
CONFIG_SUFFIXES = {".json", ".yaml", ".yml", ".toml"}
TEXT_SUFFIXES = {".md", ".txt", ".csv", ".tsv", ".json", ".yaml", ".yml"}


def normalize_output_path(value):
    """Return a safe, relative POSIX output path.

    Only the contract root /app/output is accepted as an absolute path.  In
    particular, do not use lstrip("./") here: it corrupts dotfiles and can
    accidentally turn traversal-like names into apparently safe paths.
    """
    if not isinstance(value, str):
        raise ValueError("Output path must be a string")
    raw = value.strip().strip("`'\"")
    if not raw:
        raise ValueError("Output path is empty")
    raw = raw.replace("\\", "/")
    # Detect absolute/drive/UNC forms before collapsing repeated separators.
    if re.match(r"^[A-Za-z]:", raw):
        raise ValueError("Absolute or drive-relative output path is not allowed: " + value)
    if raw.startswith("/app/output/"):
        raw = raw[len("/app/output/"):]
    elif raw.startswith("/"):
        raise ValueError("Absolute output path outside /app/output is not allowed: " + value)
    raw = re.sub(r"/{2,}", "/", raw)
    while raw.startswith("./"):
        raw = raw[2:]
    if raw.startswith("output/"):
        raw = raw[len("output/"):]
    if not raw or raw == ".":
        raise ValueError("Output path does not name a file: " + value)
    if any(part == ".." for part in raw.split("/")):
        raise ValueError("Parent traversal is not allowed in output path: " + value)
    if "\x00" in raw:
        raise ValueError("NUL is not allowed in output path")
    return raw


def _path_identity(path):
    text = str(Path(path).resolve())
    return text.casefold() if os.name == "nt" else text


def _relative_source_identity(path, base, explicit_id=""):
    """Build a display/result identity without cross-drive relpath failures."""
    try:
        return Path(os.path.relpath(Path(path), Path(base))).as_posix()
    except ValueError:
        explicit = str(explicit_id or "").strip()
        return explicit or Path(path).as_posix()


def _deep_merge(left, right):
    if isinstance(left, dict) and isinstance(right, dict):
        out = dict(left)
        for k, v in right.items():
            out[k] = _deep_merge(out.get(k), v) if k in out else v
        return out
    return right


def _looks_like_style(obj):
    if not isinstance(obj, dict):
        return False
    keys = {key(k) for k in obj}
    style_keys = {
        "palette", "colors", "colorscheme", "colours", "theme", "styletheme", "style", "stylerules",
        "styleconfig", "typography", "font", "fonts", "fontfamily", "fontsize", "strokewidth",
        "linewidth", "background", "backgroundcolor", "primary", "primarycolor", "accent",
        "accentcolor", "nodefill", "nodestroke", "edgecolor", "textcolor",
    }
    return bool(keys & style_keys)


def _flatten_mapping(obj):
    if not isinstance(obj, dict):
        return {}
    result = {}
    for k, v in obj.items():
        if isinstance(v, dict):
            result.update(v)
        elif isinstance(v, str) and v.strip():
            result[str(v).strip()] = k
    return result


def read_yaml_like(path: Path):
    """Use PyYAML when present; otherwise parse a deliberately small subset.

    The fallback accepts nested mappings, scalar lists and inline scalar lists.
    It rejects unsupported YAML instead of silently dropping lines or changing
    the shape of the input.
    """
    if not path or not Path(path).is_file():
        return None
    path = Path(path)
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if path.suffix.lower() == ".json":
        try:
            return json.loads(text)
        except ValueError:
            return None
    if path.suffix.lower() == ".toml":
        try:
            import tomllib  # Python 3.11+
            return tomllib.loads(text)
        except Exception:
            return None
    try:
        import yaml  # type: ignore
    except ImportError:
        yaml = None
    if yaml is not None:
        try:
            return yaml.safe_load(text)
        except Exception as exc:
            raise ValueError(f"Invalid YAML in {path}: {exc}") from exc

    def without_comment(value):
        quote = None
        escaped = False
        for index, char in enumerate(value):
            if escaped:
                escaped = False
                continue
            if char == "\\" and quote == '"':
                escaped = True
                continue
            if char in "'\"":
                if quote == char:
                    quote = None
                elif quote is None:
                    quote = char
            elif char == "#" and quote is None and (index == 0 or value[index - 1].isspace()):
                return value[:index].rstrip()
        return value.strip()

    def split_inline(value):
        parts, start, quote, escaped, depth = [], 0, None, False, 0
        for index, char in enumerate(value):
            if escaped:
                escaped = False
            elif char == "\\" and quote == '"':
                escaped = True
            elif char in "'\"":
                if quote == char:
                    quote = None
                elif quote is None:
                    quote = char
            elif quote is None and char in "[{":
                depth += 1
            elif quote is None and char in "]}":
                depth -= 1
            elif char == "," and quote is None and depth == 0:
                parts.append(value[start:index])
                start = index + 1
        if quote is not None or depth != 0:
            raise ValueError(f"Unsupported unterminated YAML flow value in {path}")
        parts.append(value[start:])
        return parts

    def scalar(value):
        value = without_comment(value.strip())
        if not value:
            return ""
        if value.startswith("{"):
            if not value.endswith("}"):
                raise ValueError(f"Malformed YAML flow mapping in {path}: {value}")
            result = {}
            body = value[1:-1].strip()
            for part in split_inline(body) if body else []:
                field, sep, child = part.partition(":")
                field = field.strip().strip("'\"")
                if not sep or not field or field in result:
                    raise ValueError(f"Invalid YAML flow mapping entry in {path}: {part}")
                result[field] = scalar(child)
            return result
        if value.startswith(("&", "*", "!")):
            raise ValueError(f"Unsupported YAML anchor/tag in {path}: {value}")
        if value.startswith("|") or value.startswith(">"):
            raise ValueError(f"Unsupported YAML block scalar in {path}")
        if value.startswith("[") or value.endswith("]"):
            if not (value.startswith("[") and value.endswith("]")):
                raise ValueError(f"Malformed inline YAML list in {path}: {value}")
            body = value[1:-1].strip()
            return [scalar(part) for part in split_inline(body) if part.strip()] if body else []
        if value.startswith('"'):
            try:
                return json.loads(value)
            except ValueError as exc:
                raise ValueError(f"Invalid quoted YAML scalar in {path}: {value}") from exc
        if value.startswith("'"):
            if len(value) < 2 or not value.endswith("'"):
                raise ValueError(f"Invalid quoted YAML scalar in {path}: {value}")
            return value[1:-1].replace("''", "'")
        lowered = value.casefold()
        if lowered in {"true", "false"}:
            return lowered == "true"
        if lowered in {"null", "~"}:
            return None
        if re.fullmatch(r"[-+]?\d+", value):
            return int(value)
        if re.fullmatch(r"[-+]?(?:\d+\.\d*|\d*\.\d+)(?:e[-+]?\d+)?", value, re.I):
            return float(value)
        return value

    # Normalize block scalars before the indentation parser; quoted JSON strings
    # preserve the same Unicode/newline content through scalar().
    processed_lines = []
    raw_lines = text.splitlines()
    line_index = 0
    while line_index < len(raw_lines):
        raw_line = raw_lines[line_index]
        block = re.match(r"^(\s*(?:-\s+)?[^:#]+:)\s*([>|])[-+]?\s*(?:#.*)?$", raw_line)
        if not block:
            processed_lines.append(raw_line)
            line_index += 1
            continue
        parent_indent = len(raw_line) - len(raw_line.lstrip(" "))
        collected = []
        line_index += 1
        while line_index < len(raw_lines):
            child = raw_lines[line_index]
            if child.strip() and len(child) - len(child.lstrip(" ")) <= parent_indent:
                break
            collected.append(child)
            line_index += 1
        nonblank_indents = [len(child) - len(child.lstrip(" ")) for child in collected if child.strip()]
        content_indent = min(nonblank_indents) if nonblank_indents else parent_indent + 1
        content_lines = [child[content_indent:] if child.strip() else "" for child in collected]
        content = ("\n".join(content_lines) + "\n") if block.group(2) == "|" else (" ".join(content_lines) + "\n")
        processed_lines.append(" " * parent_indent + block.group(1).strip() + " " + json.dumps(content, ensure_ascii=False))

    meaningful = []
    for line_number, raw_line in enumerate(processed_lines, 1):
        if "\t" in raw_line[:len(raw_line) - len(raw_line.lstrip())]:
            raise ValueError(f"Unsupported tab indentation in {path}:{line_number}")
        if not raw_line.strip() or raw_line.lstrip().startswith("#") or raw_line.strip() in {"---", "..."}:
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        meaningful.append((indent, raw_line.strip(), line_number))
    if not meaningful:
        return None
    root = [] if meaningful[0][1] == "-" or meaningful[0][1].startswith("- ") else {}
    stack = [(-1, root)]
    for index, (indent, line, line_number) in enumerate(meaningful):
        while stack and indent <= stack[-1][0]:
            stack.pop()
        if not stack:
            raise ValueError(f"Invalid YAML indentation in {path}:{line_number}")
        parent = stack[-1][1]
        if line == "-" or line.startswith("- "):
            if not isinstance(parent, list):
                raise ValueError(f"Unexpected YAML list item in {path}:{line_number}")
            item = line[1:].strip()
            if not item:
                raise ValueError(f"Unsupported nested YAML list item in {path}:{line_number}")
            if re.match(r"^[^:'\"]+\s*:\s*", item):
                field, _, child_value = item.partition(":")
                field = field.strip()
                mapping = {}
                parent.append(mapping)
                child_value = child_value.strip()
                if child_value:
                    mapping[field] = scalar(child_value)
                    stack.append((indent, mapping))
                else:
                    child = None
                    if index + 1 < len(meaningful) and meaningful[index + 1][0] > indent:
                        next_line = meaningful[index + 1][1]
                        child = [] if next_line == "-" or next_line.startswith("- ") else {}
                    mapping[field] = child
                    stack.append((indent, mapping))
                    if isinstance(child, (dict, list)):
                        stack.append((indent, child))
            else:
                parent.append(scalar(item))
            continue
        if not isinstance(parent, dict):
            raise ValueError(f"Unexpected YAML mapping entry in {path}:{line_number}")
        field, sep, value = line.partition(":")
        if not sep:
            raise ValueError(f"Unsupported YAML syntax in {path}:{line_number}: {line}")
        field = field.strip().strip("'\"")
        if not field or field in {"<<", "?"}:
            raise ValueError(f"Unsupported YAML mapping key in {path}:{line_number}")
        if field in parent:
            raise ValueError(f"Duplicate YAML key {field!r} in {path}:{line_number}")
        value = value.strip()
        if value:
            parent[field] = scalar(value)
            continue
        child = None
        if index + 1 < len(meaningful) and meaningful[index + 1][0] > indent:
            next_line = meaningful[index + 1][1]
            child = [] if next_line == "-" or next_line.startswith("- ") else {}
        parent[field] = child
        if isinstance(child, (dict, list)):
            stack.append((indent, child))
    return root


def find_case_file(base: Path, case_arg=None):
    candidates = []
    if case_arg:
        p = Path(case_arg)
        if not p.is_absolute():
            p = base / p
        if not p.is_file():
            raise ValueError(f"Explicit case JSON not found: {p}")
        return p.resolve()
    candidates.extend([
        base / "case.json",
        base / "input" / "case.json",
        base.parent / "case.json",
        base / "task.json",
    ])
    for c in candidates:
        if c.is_file():
            return c.resolve()
    for p in sorted(base.rglob("*.json")):
        if p.name.casefold() in {"case.json", "request.json", "input.json", "case_spec.json"}:
            return p.resolve()
    return None


def find_task_text(base: Path):
    for name in ("task.md", "TASK.md", "problem.md", "instructions.md", "instruction.md", "README.md", "README"):
        for p in [base / name, base.parent / name]:
            if p.is_file():
                return p.read_text(encoding="utf-8-sig", errors="replace")
    return ""


def scan_files(base: Path, output: Path | None = None):
    files = []
    output = output.resolve() if output else None
    for p in sorted(base.rglob("*")):
        if not p.is_file():
            continue
        if any(part in {".git", "node_modules", "__pycache__", ".venv", "venv"} for part in p.parts):
            continue
        if output and p.resolve().is_relative_to(output):
            continue
        files.append(p.resolve())
    return files


def collect_required_files(contract):
    """Collect paths only from explicit output/delivery declarations."""
    found = []
    suffixes = IMAGE_SUFFIXES | {".json", ".csv", ".tsv", ".yaml", ".yml", ".txt", ".md", ".tex", ".html"}

    def add(value):
        if not isinstance(value, str):
            return
        raw = value.strip().strip("`'\"")
        if not raw or any(ch in raw for ch in "*?{}") or "\n" in raw:
            return
        if Path(raw.replace("\\", "/")).suffix.lower() not in suffixes:
            return
        raw = normalize_output_path(raw)
        if raw not in found:
            found.append(raw)

    delivery_keys = {
        "files", "requiredfiles", "requiredoutputs", "outputs", "outputfiles", "deliverables",
        "artifacts", "artifactsrequired", "requiredartifacts", "requireddeliverables", "resultfiles",
        "expectedfiles", "expectedoutputs", "outputpaths", "paths", "filelist",
    }
    direct_file_keys = {"path", "file", "filename", "output", "target", "outputpath"}
    descriptor_file_keys = direct_file_keys | {"name", "path", "paths"}
    # None of these are delivery contexts.  In particular, a schema example or
    # pattern that happens to end in .svg/.png is not a promised output.
    skip_keys = {
        "default", "defaults", "example", "examples", "const", "enum", "pattern", "patternproperties",
        "defs", "$defs", "definitions", "properties", "items", "additionalproperties", "unevaluatedproperties",
        "schema", "jsonschema", "resultschema", "resultjsonschema", "outputschema", "$schema",
        "allof", "anyof", "oneof", "not", "if", "then", "else", "dependent schemas", "dependentschemas",
    }

    def visit(obj, delivery=False, parent_key=""):
        if isinstance(obj, str):
            if delivery or key(parent_key) in direct_file_keys:
                add(obj)
            return
        if isinstance(obj, list):
            for item in obj:
                visit(item, delivery, parent_key)
            return
        if not isinstance(obj, dict):
            return
        if obj.get("required") is False or obj.get("optional") is True:
            return
        for child_key, value in obj.items():
            normalized = key(child_key)
            if normalized in skip_keys:
                continue
            child_delivery = delivery or normalized in delivery_keys
            if delivery and isinstance(child_key, str) and Path(child_key).suffix.lower() in suffixes:
                add(child_key)
            if normalized in direct_file_keys or (delivery and normalized in descriptor_file_keys):
                if isinstance(value, str):
                    add(value)
                else:
                    visit(value, True, child_key)
            elif child_delivery or delivery:
                visit(value, child_delivery, child_key)
            elif isinstance(value, (dict, list)):
                # Search wrappers for a later explicit delivery key, without
                # treating arbitrary strings in those wrappers as filenames.
                visit(value, False, child_key)

    visit(contract, isinstance(contract, list))
    return found


def collect_result_schemas(contract):
    """Return root result schemas, never property/items/$defs subschemas."""
    if not isinstance(contract, dict):
        return []
    schema_keys = {"resultschema", "resultjsonschema", "schema", "jsonschema", "outputschema"}
    schema_markers = {"$schema", "$ref", "type", "properties", "allOf", "oneOf", "anyOf", "required"}
    skip_keys = {"properties", "items", "$defs", "defs", "definitions", "additionalproperties",
                 "unevaluatedproperties", "patternproperties", "dependentschemas"}
    schemas = []

    def add(schema):
        if isinstance(schema, dict):
            schemas.append(schema)

    # A schema passed directly is one root schema; do not recurse into it.
    if any(marker in contract for marker in schema_markers) and not any(
            key(k) in {"requiredfiles", "requiredoutputs", "deliverables", "outputfiles"} for k in contract):
        add(contract)
    else:
        def visit(obj):
            if isinstance(obj, dict):
                for child_key, value in obj.items():
                    normalized = key(child_key)
                    if normalized in schema_keys:
                        add(value)
                        continue
                    if normalized in {key(name) for name in skip_keys}:
                        continue
                    if isinstance(value, (dict, list)):
                        visit(value)
            elif isinstance(obj, list):
                for item in obj:
                    visit(item)
        visit(contract)

    seen = set()
    out = []
    for schema in schemas:
        try:
            marker = json.dumps(schema, sort_keys=True, ensure_ascii=False)
        except (TypeError, ValueError):
            marker = repr(schema)
        if marker not in seen:
            seen.add(marker)
            out.append(schema)
    return out


def collect_required_fields(contract):
    """Collect root result required fields, including root allOf branches."""
    fields = []

    def add(name):
        if isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", name.strip()):
            name = name.strip()
            if "." not in name and name not in fields:
                fields.append(name)

    def root_required(schema):
        if not isinstance(schema, dict):
            return
        required = schema.get("required")
        if isinstance(required, list):
            for item in required:
                add(item)
        # allOf contributes constraints at the same instance level.  Deliberately
        # do not recurse through properties/items/$defs or other nested schemas.
        branches = schema.get("allOf")
        if isinstance(branches, list):
            for branch in branches:
                if isinstance(branch, dict):
                    root_required(branch)

    schemas = collect_result_schemas(contract)
    for schema in schemas:
        root_required(schema)
    if schemas or not isinstance(contract, dict):
        return fields

    # Backward-compatible, root-only declarative lists for contracts that do
    # not embed a JSON Schema.  Generic/nested 'required' lists are excluded.
    legacy_keys = {"requiredfields", "requiredkeys", "requiredresultkeys", "requiredjsonkeys",
                   "resultrequiredfields", "requiredresultfields", "resultjsonrequiredfields",
                   "resultjsonrequiredkeys", "resultrequired"}
    for child_key, value in contract.items():
        if key(child_key) not in legacy_keys:
            continue
        if isinstance(value, list):
            for item in value:
                add(item)
        elif isinstance(value, dict):
            for item, enabled in value.items():
                if enabled is not False:
                    add(item)
    return fields


def extract_style_raw(case, base, files, style_arg=None):
    warnings = []
    merged = {}
    sources = []
    def merge(obj, label):
        nonlocal merged
        if isinstance(obj, str):
            p = Path(obj)
            if not p.is_file() and not p.is_absolute():
                p = base / p
            if p.is_file():
                data = read_yaml_like(p)
                if isinstance(data, dict):
                    merged = _deep_merge(merged, data)
                    sources.append(str(p))
            return
        if isinstance(obj, dict):
            merged = _deep_merge(merged, obj)
            sources.append(label)
    if style_arg:
        merge(style_arg, "argument")
    explicit_keys = {"style", "stylerules", "styleconfig", "styleguide", "unifiedstyle", "visualstyle",
                     "theme", "design", "designrules", "visualrules", "formatting", "styling", "format",
                     "typography", "font", "fontsettings", "palette", "colorpalette", "colors",
                     "colorscheme", "theme color", "themecolors", "primary", "accent", "nodefill",
                     "nodestroke", "edgecolor", "textcolor", "background", "strokewidth", "linewidth",
                     "fontfamily", "fontsize", "stylepath", "stylefile"}
    if isinstance(case, dict):
        for k, v in case.items():
            nk = key(k)
            if nk in explicit_keys or any(tag in nk for tag in ("style", "palette", "typography", "fontfamily", "strokewidth", "linewidth")):
                if isinstance(v, (dict, str)):
                    merge(v, "case." + k)
    for p in files:
        name = p.name.casefold()
        if p.suffix.lower() not in CONFIG_SUFFIXES or p.suffix.lower() == ".json" and p.stat().st_size > 2_000_000:
            continue
        if re.search(r"(style|theme|palette|typography|design[-_]?system|visual[-_]?rules)", name):
            data = read_yaml_like(p)
            if isinstance(data, dict) and _looks_like_style(data):
                merged = _deep_merge(merged, data)
                sources.append(str(p))
    return merged, sources, warnings


def infer_raster_reference_style(colors):
    """Map dominant raster colors into the same role hints used by SVG references."""
    def rgb(value):
        text = str(value or "").strip().lstrip("#")
        if len(text) == 3:
            text = "".join(ch * 2 for ch in text)
        if len(text) != 6:
            return None
        try:
            return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))
        except ValueError:
            return None

    def luminance(color):
        red, green, blue = color
        return (0.2126 * red + 0.7152 * green + 0.0722 * blue) / 255.0

    def saturation(color):
        high, low = max(color), min(color)
        return 0.0 if high == 0 else (high - low) / high

    colors = [value for value in dict.fromkeys(str(c) for c in colors or []) if rgb(value)]
    if not colors:
        return {}
    ordered = sorted(colors, key=lambda value: luminance(rgb(value)))
    darkest = ordered[0]
    lightest = ordered[-1]
    background = lightest if luminance(rgb(lightest)) >= 0.85 else None
    text = darkest
    remaining = [value for value in ordered if value not in {text, background}]
    accent = max(remaining or [text], key=lambda value: saturation(rgb(value)))
    fill_candidates = [value for value in remaining if value != accent]
    node_fill = min(fill_candidates or [lightest], key=lambda value: abs(luminance(rgb(value)) - 0.82))
    node_stroke = min(remaining or [text], key=lambda value: abs(luminance(rgb(value)) - 0.35))
    result = {"text": text, "node_stroke": node_stroke, "node_fill": node_fill,
              "edge": node_stroke, "accent": accent}
    if background:
        result["background"] = background
    return result


def extract_reference_style(root):
    from collections import Counter
    info = svg_info(root)
    text_colors, node_fills, node_strokes, edge_colors, widths, fonts, sizes = ([] for _ in range(7))
    backgrounds = []
    for element, ancestors, own, style in cascade(root):
        if not is_visible_row((element, ancestors, own, style)):
            continue
        tag = local(element.tag)
        if is_background(element, root):
            color = normalize_color(style.get("fill", own.get("fill")))
            if is_color(color):
                backgrounds.append(color)
            continue
        if tag in TEXT:
            color = normalize_color(style.get("fill"))
            if is_color(color):
                text_colors.append(color)
            fonts.append(str(style.get("font-family", "")))
            sizes.append(str(style.get("font-size", "")))
        elif tag in SHAPES:
            edge = is_edge(element, style, ancestors)
            fill = normalize_color(style.get("fill", "none"))
            stroke = normalize_color(style.get("stroke", "none"))
            if edge:
                if is_color(stroke):
                    edge_colors.append(stroke)
            elif is_color(fill) and not fill.startswith("url("):
                node_fills.append(fill)
            if not edge and is_color(stroke):
                node_strokes.append(stroke)
            if not is_transparent_style(style) and number(style.get("stroke-width"), 1) > 0:
                widths.append(str(style.get("stroke-width")))
    def most(values, default=None):
        values = [v for v in values if v]
        return Counter(values).most_common(1)[0][0] if values else default
    return {
        "text": most(text_colors, "#1a2430"),
        "node_fill": most(node_fills, "#e8f1f8"),
        "node_stroke": most(node_strokes, "#245276"),
        "edge": most(edge_colors, most(node_strokes, "#245276")),
        "background": most(backgrounds, "transparent"),
        "font_family": most(fonts, "DejaVu Sans"),
        "font_size": most(sizes, "16"),
        "stroke_width": most(widths, "2"),
        "info": info,
    }


def is_transparent_style(style):
    return str(style.get("stroke", "none")).strip().lower() in {"none", "transparent", ""} or number(style.get("stroke-width"), 1) <= 0


def find_reference_svg(case, base, files):
    """Find an SVG or raster style reference (historical function name retained)."""
    candidates = []
    extensions = (".svg", ".png", ".jpg", ".jpeg", ".webp", ".gif")
    if isinstance(case, dict):
        for k in ("reference_svg", "reference", "style_reference", "ref_svg", "example_svg",
                  "reference_png", "reference_image", "style_reference_image"):
            v = case.get(k)
            if isinstance(v, dict):
                v = next((v.get(name) for name in ("path", "file", "source", "image", "svg") if isinstance(v.get(name), str)), None)
            if isinstance(v, str) and v.lower().endswith(extensions):
                candidates.append(v)
    for stem in ("reference", "style_reference", "ref", "example", "style"):
        for extension in extensions:
            candidates.append(stem + extension)
    for c in candidates:
        p = Path(c)
        if not p.is_absolute():
            p = base / p
        if p.is_file():
            return p.resolve()
    for p in files:
        if p.suffix.lower() in extensions and re.search(r"(reference|style[_-]?ref|^ref\b|example)", p.stem, re.I):
            if not any(part.casefold() in {"assets", "icons", "materials"} for part in p.parts):
                return p
    return None


def _get_any(obj, names, default=None):
    if not isinstance(obj, dict):
        return default
    for name in names.split():
        for k, v in obj.items():
            if key(k) == key(name) and v not in (None, ""):
                return v
    return default


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return list(value.values())
    return [value]


def _resolve_asset_path(raw, base, case_dir, source_dir, files):
    if not isinstance(raw, str) or not raw.strip():
        return None
    raw = raw.strip()
    if raw.startswith("file://"):
        raw = raw[7:]
    p = Path(raw)
    candidates = []
    if p.is_absolute():
        candidates.append(p)
    else:
        for root in (source_dir, case_dir, base, base / "assets", base / "icons", base / "materials"):
            if root:
                candidates.append(Path(root) / p)
    for c in candidates:
        if c.is_file():
            return c.resolve()
    if Path(raw).name == raw:
        matches = [f for f in files if f.name == raw]
        if len(matches) == 1:
            return matches[0]
    return None


def collect_asset_entries(obj, base, case_dir, files, warnings, errors, default_id="", source_label=""):
    records = []
    def add_record(raw, default_name=""):
        if isinstance(raw, str):
            raw = {"file": raw}
        if not isinstance(raw, dict):
            return
        # Unwrap nested asset object.
        for wrapper in ("asset", "icon", "svg", "image"):
            if isinstance(raw.get(wrapper), dict):
                inner = dict(raw[wrapper])
                for k, v in raw.items():
                    if k != wrapper and k not in inner:
                        inner[k] = v
                raw = inner
                break
        path_value = _get_any(raw, "file path svg_path asset_path icon_path src source svg_file asset_file icon_file "
                                   "href filename url")
        if isinstance(raw.get("svg"), str) and not path_value:
            path_value = raw["svg"]
        if isinstance(raw.get("asset"), str) and not path_value:
            path_value = raw["asset"]
        if isinstance(raw.get("icon"), str) and not path_value:
            path_value = raw["icon"]
        inline = _get_any(raw, "source_svg inline_svg svg_text svg_content content_svg")
        if isinstance(inline, dict):
            inline = None
        if not path_value and not inline:
            nested_found = False
            for k, v in raw.items():
                if key(k) in {"version", "description", "notes", "schema_version", "aliases", "labels"}:
                    continue
                if isinstance(v, (dict, list, str)):
                    nested_found = True
                    collect_asset_entries(v, base, case_dir, files, warnings, errors, default_name or k)
            return
        asset_id = _get_any(raw, "id key name asset_id icon_id concept label title")
        if not isinstance(asset_id, str) or not asset_id.strip():
            asset_id = default_name or (Path(str(path_value)).stem if path_value else "asset")
        asset_id = str(asset_id).strip()
        aliases = [asset_id]
        for name in (default_id, default_name, "label", "node", "node_id", "node_label", "target",
                     "target_id", "selector", "placeholder", "term", "object", "object_name",
                     "component", "symbol", "title", "match", "use_for"):
            value = _get_any(raw, name)
            if isinstance(value, str) and value.strip():
                aliases.append(value.strip())
            elif isinstance(value, dict):
                for k2 in ("id", "name", "label", "text", "term", "title"):
                    v2 = value.get(k2)
                    if isinstance(v2, str) and v2.strip():
                        aliases.append(v2.strip())
        for name in ("aliases", "labels", "keywords", "terms", "targets", "node_ids", "match_labels",
                     "applies_to", "used_for", "synonyms"):
            value = _get_any(raw, name)
            if isinstance(value, str):
                aliases.append(value)
            elif isinstance(value, list):
                aliases.extend(str(v) for v in value if isinstance(v, (str, int, float)))
        if path_value:
            aliases.append(Path(str(path_value)).stem)
        aliases = list(dict.fromkeys(a.strip() for a in aliases if str(a).strip()))

        scope = []
        for name in ("series", "series_scope", "figure", "figures", "diagram", "diagrams", "panel", "panels",
                     "target_figure", "target_figures", "applies_to_figures", "used_in", "in_figures"):
            value = _get_any(raw, name)
            if isinstance(value, (list, tuple)):
                scope.extend(str(v) for v in value)
            elif isinstance(value, dict):
                scope.extend(str(k) for k in value)
            elif isinstance(value, (str, int, float)) and str(value).strip():
                scope.append(str(value))
        scope = list(dict.fromkeys(s for s in scope if s.strip()))
        count_value = _get_any(raw, "count quantity occurrences uses required_count min_count")
        count = None
        if isinstance(count_value, (int, float)):
            count = int(count_value)
        elif isinstance(count_value, str) and re.fullmatch(r"\d+", count_value.strip()):
            count = int(count_value.strip())
        required = True
        if raw.get("required") is False or raw.get("optional") is True:
            required = False
        manifest = {"id": asset_id, "aliases": aliases, "required": required,
                    "series_scope": scope, "count": count, "file": "", "source_file": "",
                    "kind": "svg", "source_svg": None, "data_uri": None, "sha256": "",
                    "reusable": bool(raw.get("reusable", False))}
        if inline:
            try:
                text = str(inline)
                parse_svg(text, allow_external_use=False)
                manifest.update({"kind": "svg", "source_svg": text, "file": asset_id + ".svg",
                                 "sha256": sha256_bytes(text.encode("utf-8"))})
                records.append(manifest)
            except Exception as exc:
                message = f"Asset {asset_id} inline SVG invalid: {exc}"
                warnings.append(message)
                if required:
                    errors.append(message)
            return
        resolved = _resolve_asset_path(str(path_value), base, case_dir, source_label and Path(source_label).parent, files)
        if resolved and resolved.suffix.lower() == ".svg":
            try:
                text = resolved.read_text(encoding="utf-8-sig")
                parse_svg(text, allow_external_use=False)
                manifest.update({"kind": "svg", "source_svg": text, "file": resolved.name,
                                 "source_file": str(resolved), "sha256": sha256_bytes(text.encode("utf-8"))})
                records.append(manifest)
            except Exception as exc:
                message = f"Asset {asset_id} SVG invalid ({resolved}): {exc}"
                warnings.append(message)
                if required:
                    errors.append(message)
        elif resolved and resolved.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
            data = resolved.read_bytes()
            manifest.update({"kind": "image", "data_uri": image_data_uri(resolved),
                             "file": resolved.name, "source_file": str(resolved),
                             "sha256": sha256_bytes(data)})
            records.append(manifest)
        else:
            message = f"Asset {asset_id} file not found: {path_value}"
            warnings.append(message)
            if required:
                errors.append(message)

    if isinstance(obj, list):
        for item in obj:
            for rec in collect_asset_entries(item, base, case_dir, files, warnings, errors, default_id, source_label):
                records.append(rec)
    elif isinstance(obj, dict):
        descriptor_keys = {"file", "path", "svgpath", "source_svg", "inlinesvg", "assetsource",
                           "iconpath", "href", "filename", "assetpath", "sourcefile", "svgfile",
                           "iconfile", "assetfile", "src", "source"}
        if any(key(k) in descriptor_keys for k in obj.keys()):
            add_record(obj, default_id)
            return records
        wrapper_keys = {"assets", "icons", "materials", "mapping", "mappings", "asset_map",
                        "assets_map", "asset_mapping", "items", "symbols", "sprites", "objects"}
        matched_wrapper = False
        for k, v in obj.items():
            if key(k) in {key(w) for w in wrapper_keys}:
                matched_wrapper = True
                for rec in collect_asset_entries(v, base, case_dir, files, warnings, errors, default_id, source_label):
                    records.append(rec)
        if not matched_wrapper:
            # Treat as a keyed map {assetId: path | descriptor}.
            direct = False
            for k, v in obj.items():
                if isinstance(v, str) and (v.lower().endswith(tuple(IMAGE_SUFFIXES)) or Path(v).suffix.lower() in IMAGE_SUFFIXES):
                    direct = True
                    add_record({"id": k, "file": v, "aliases": [k]}, k)
                elif isinstance(v, dict) and _get_any(v, "file path svg_path source_svg file icon asset"):
                    direct = True
                    merged = dict(v)
                    merged.setdefault("id", k)
                    merged.setdefault("aliases", [k])
                    add_record(merged, k)
            if not direct:
                add_record(obj, default_id)
    return records


def collect_asset_usage_entries(obj, default_id=""):
    """Parse usage/count/scope declarations without resolving or reading files."""
    records = []

    def count_value(raw):
        value = _get_any(raw, "count quantity occurrences uses required_count min_count")
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return int(value)
        if isinstance(value, str) and re.fullmatch(r"\d+", value.strip()):
            return int(value.strip())
        return None

    def add(raw, default_name=""):
        if isinstance(raw, str):
            raw = {"id": raw}
        elif isinstance(raw, (int, float)) and not isinstance(raw, bool) and default_name:
            raw = {"id": default_name, "count": raw}
        if not isinstance(raw, dict):
            return
        asset_id = _get_any(raw, "id key name asset_id icon_id concept label title")
        path_hint = _get_any(raw, "file path svg_path asset_path icon_path src source filename")
        if (not isinstance(asset_id, str) or not asset_id.strip()) and path_hint:
            asset_id = Path(str(path_hint)).stem
        if not isinstance(asset_id, str) or not asset_id.strip():
            asset_id = default_name
        if not str(asset_id).strip():
            return
        asset_id = str(asset_id).strip()
        aliases = [asset_id]
        for name in ("aliases", "labels", "keywords", "terms", "targets", "node_ids", "match_labels",
                     "applies_to", "used_for", "synonyms"):
            value = _get_any(raw, name)
            if isinstance(value, str):
                aliases.append(value)
            elif isinstance(value, list):
                aliases.extend(str(item) for item in value if isinstance(item, (str, int, float)))
        scope = []
        for name in ("series", "series_scope", "figure", "figures", "diagram", "diagrams", "panel", "panels",
                     "target_figure", "target_figures", "applies_to_figures", "used_in", "in_figures"):
            value = _get_any(raw, name)
            if isinstance(value, (list, tuple)):
                scope.extend(str(item) for item in value)
            elif isinstance(value, dict):
                scope.extend(str(item) for item in value)
            elif isinstance(value, (str, int, float)) and str(value).strip():
                scope.append(str(value))
        records.append({
            "id": asset_id,
            "aliases": list(dict.fromkeys(item.strip() for item in aliases if item.strip())),
            "required": not (raw.get("required") is False or raw.get("optional") is True),
            "series_scope": list(dict.fromkeys(item for item in scope if item.strip())),
            "count": count_value(raw),
            "file": "", "source_file": "", "kind": "svg", "source_svg": None, "data_uri": None,
            "sha256": "", "reusable": False, "usage_only": True,
        })

    if isinstance(obj, list):
        for item in obj:
            records.extend(collect_asset_usage_entries(item, default_id))
    elif isinstance(obj, dict):
        descriptor = _get_any(obj, "id key name asset_id icon_id count quantity occurrences uses required_count min_count")
        if descriptor is not None:
            add(obj, default_id)
        else:
            for child_key, value in obj.items():
                if key(child_key) in {"assetusage", "assetrequirements", "assetcounts", "requiredassets", "assets", "items"}:
                    records.extend(collect_asset_usage_entries(value, default_id))
                elif isinstance(value, (dict, list, str, int, float)):
                    add(value, str(child_key))
    elif isinstance(obj, str):
        add(obj, default_id)
    return records


def merge_assets(records, extra):
    by_id = {r["id"]: dict(r) for r in records}
    order = [r["id"] for r in records]
    for record in extra:
        aid = record["id"]
        if aid in by_id:
            base = by_id[aid]
            aliases = list(dict.fromkeys(base.get("aliases", []) + record.get("aliases", [])))
            scopes = list(dict.fromkeys(base.get("series_scope", []) + record.get("series_scope", [])))
            old_count = base.get("count")
            new_count = record.get("count")
            base.update({k: v for k, v in record.items()
                         if k not in {"aliases", "series_scope", "count"} and v not in (None, "", [])})
            base["aliases"] = aliases
            base["series_scope"] = scopes
            # Counts are exact per-figure constraints, not additive quantities.
            # A usage declaration supplies/overrides the descriptor's count.
            base["count"] = new_count if new_count is not None else old_count
            base["required"] = bool(base.get("required", True) or record.get("required", False))
            if record.get("source_svg"):
                base["source_svg"] = record["source_svg"]
                base["kind"] = "svg"
            if record.get("data_uri"):
                base["data_uri"] = record["data_uri"]
                base["kind"] = "image"
        else:
            by_id[aid] = dict(record)
            order.append(aid)
    return [by_id[i] for i in order]


def collect_assets(case, base, case_dir, files, warnings, errors, assets_arg=None):
    entries = []
    sources = []
    def merge_from(obj, label, default_id=""):
        if obj is None:
            return
        recs = collect_asset_entries(obj, base, case_dir, files, warnings, errors, default_id, label)
        if recs:
            entries.extend(recs)
            sources.append(label)
    # Explicit asset file / object.
    if assets_arg:
        if isinstance(assets_arg, str):
            p = Path(assets_arg)
            if not p.is_file() and not p.is_absolute():
                p = base / p
            if p.is_file() and p.suffix.lower() in CONFIG_SUFFIXES:
                merge_from(read_yaml_like(p), str(p))
            elif p.is_file():
                merge_from(str(p), "argument")
            else:
                merge_from(assets_arg, "argument")
        else:
            merge_from(assets_arg, "argument")
    for p in files:
        name = p.name.casefold()
        if p.suffix.lower() in CONFIG_SUFFIXES and re.search(r"(asset|icon|material|mapping|object|symbol|sprite|sticker)", name):
            data = read_yaml_like(p)
            if isinstance(data, (dict, list)):
                merge_from(data, str(p))
    if isinstance(case, dict):
        for k, v in case.items():
            if key(k) in {"assets", "assetsmap", "assetmap", "assetmapping", "assetlibrary", "assetdefinitions",
                          "objectmapping", "iconmap", "iconmapping", "materialmap", "icons",
                          "materials", "objectassets", "availableassets", "asset_files", "assetfiles"}:
                if isinstance(v, str):
                    p = base / v if not Path(v).is_absolute() else Path(v)
                    if p.is_file() and p.suffix.lower() in CONFIG_SUFFIXES:
                        merge_from(read_yaml_like(p), str(p))
                    else:
                        merge_from(v, "case." + k)
                else:
                    merge_from(v, "case." + k)
        objects = None
        for k, v in case.items():
            if key(k) in {"objects", "objectspecs", "objectslist", "objectdescriptions", "components"}:
                objects = v
                break
        if objects:
            for item in _as_list(objects):
                if isinstance(item, dict):
                    asset_value = _get_any(item, "asset icon file path svg png image")
                    if isinstance(asset_value, str) or isinstance(asset_value, dict):
                        entry = dict(item)
                        if isinstance(asset_value, str) and _get_any(entry, "file path svg_path") is None:
                            entry["file"] = asset_value
                        rec = collect_asset_entries(entry, base, case_dir, files, warnings, errors, "", "case.objects")
                        if rec:
                            entries.extend(rec)
                            sources.append("case.objects")
    # Auto-discover a materials folder when no mapping names those files.
    asset_dirs = [d for d in base.rglob("*") if d.is_dir() and d.name.casefold() in {"assets", "icons", "materials", "symbols", "sprites"}]
    existing_paths = {Path(r["source_file"]).resolve() for r in entries if r.get("source_file")}
    for directory in asset_dirs:
        for p in sorted(directory.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in {".svg", ".png", ".jpg", ".jpeg"}:
                continue
            if p.name.casefold().startswith(("reference", "style", "legend")):
                continue
            if p.resolve() in existing_paths:
                continue
            rec = collect_asset_entries({"id": p.stem, "file": str(p), "required": False},
                                        base, case_dir, files, warnings, errors, "", str(directory))
            entries.extend(rec)
            existing_paths.add(p.resolve())
    # Case-level asset usage requirements.
    if isinstance(case, dict):
        for k, v in case.items():
            if key(k) in {"assetusage", "assetrequirements", "assetcounts", "requiredassets"}:
                for rec in collect_asset_entries(v, base, case_dir, files, warnings, errors, "", "case." + k):
                    entries = merge_assets(entries, [rec])
    merged = merge_assets([], entries)
    return merged, sources


def collect_terms(case, base, files, warnings, terms_arg=None):
    terms = {}
    sources = []
    def merge(obj, label):
        nonlocal terms
        if not obj:
            return
        loaded = load_terms(obj)
        if loaded:
            terms.update(loaded)
            sources.append(label)
    if terms_arg:
        merge(terms_arg, "argument")
    for p in files:
        if p.suffix.lower() in {".csv", ".tsv", ".json", ".yaml", ".yml"} and re.search(r"(term|terminolog|glossar|rename|synonym)", p.name, re.I):
            data = load_terms(p)
            if data:
                terms.update(data)
                sources.append(str(p))
    if isinstance(case, dict):
        for k, v in case.items():
            if key(k) in {"terms", "terminology", "terminologymap", "replacements", "termreplacements",
                          "renamemap", "labelmap", "term_map", "termscsv", "glossary", "canonicalterms",
                          "canonicallabels"}:
                if isinstance(v, str):
                    p = base / v if not Path(v).is_absolute() else Path(v)
                    if p.is_file():
                        merge(p, "case." + k)
                else:
                    merge(v, "case." + k)
    return terms, sources


def collect_contract(case, base, files, task_text, warnings):
    contract = None
    if isinstance(case, dict):
        for k, v in case.items():
            if key(k) in {"outputcontract", "outputcontracts", "resultcontract", "contract",
                          "deliverablescontract", "deliverablesspec", "outputrequirements", "outputspec",
                          "outputspecification", "outputschema", "resultjsonschema"}:
                contract = v
                break
        if contract is None:
            required = {}
            for k in ("required_outputs", "required_files", "deliverables", "output_files", "artifacts"):
                for kk, vv in case.items():
                    if key(kk) == key(k):
                        required[k] = vv
            if required:
                contract = required
    if contract is None:
        for p in files:
            if p.suffix.lower() == ".json" and p.name.casefold() in {
                    "output_contract.json", "contract.json", "result_contract.json", "output_spec.json"}:
                contract = read_json(p, {})
                break
    if isinstance(contract, str):
        p = base / contract if not Path(contract).is_absolute() else Path(contract)
        if p.is_file():
            contract = read_yaml_like(p)
        else:
            contract = {"required_files": [contract]}
    if isinstance(contract, list):
        contract = {"required_files": contract}
    # Supplement from task.md if contract still lacks file paths.
    if not contract:
        paths = []
        for match in re.finditer(r"(?:/app/output/|output/)([A-Za-z0-9_./-]+\.(?:svg|png|json|csv|ya?ml|md))", task_text or ""):
            value = match.group(1)
            if value not in paths:
                paths.append(value)
        if paths:
            contract = {"required_files": paths}
            warnings.append("Output contract inferred from task.md paths")
    if not isinstance(contract, (dict, list)):
        contract = {}
    return contract


def extract_figure_specs(case, base, files, assets, warnings):
    specs = []
    seen_paths = set()
    unresolved = []
    explicit_declared = False
    def add_spec(raw, default_name="", explicit=False):
        if isinstance(raw, str):
            raw = {"path": raw, "name": default_name or Path(raw).stem}
        if not isinstance(raw, dict):
            if explicit:
                unresolved.append(str(raw))
            return
        path_value = _get_any(raw, "path file source input input_file input_path source_file source_path "
                                   "src svg png image filename name figure_file image_file svg_file png_file")
        resolved = None
        if isinstance(path_value, str):
            resolved = _resolve_asset_path(path_value, base, base, base, files)
        if not resolved:
            # Some descriptors put the filename under 'output' and the input under id/name.
            for k in ("svg", "png", "input", "source", "path", "file", "input_file", "source_file", "figure_file"):
                v = raw.get(k)
                if isinstance(v, str):
                    resolved = _resolve_asset_path(v, base, base, base, files)
                    if resolved:
                        break
        if not resolved or resolved.suffix.lower() not in IMAGE_SUFFIXES:
            if explicit:
                unresolved.append(str(path_value or raw.get("id") or default_name))
            return
        if resolved in seen_paths:
            return
        seen_paths.add(resolved)
        spec = {"id": _get_any(raw, "id key figure_id panel_id name title") or default_name or resolved.stem,
                "name": _get_any(raw, "name title id key figure_id") or resolved.stem,
                "source": str(resolved), "source_name": resolved.name, "stem": resolved.stem,
                "source_id": _relative_source_identity(resolved, base, default_name),
                "kind": "svg" if resolved.suffix.lower() == ".svg" else "raster",
                "spec": raw}
        for out_key in ("output", "output_file", "output_path", "output_svg", "output_svg_file",
                        "svg_output", "target", "target_file", "target_path", "target_svg",
                        "unified_file", "unified_svg"):
            value = _get_any(raw, out_key)
            if isinstance(value, str) and value.strip():
                v = value.strip()
                if v.lower().endswith(".svg") or not Path(v).suffix:
                    spec["output_svg"] = v if v.lower().endswith(".svg") else v + ".svg"
        for out_key in ("output_png", "output_png_file", "png_output", "preview", "preview_png",
                        "target_png", "unified_png"):
            value = _get_any(raw, out_key)
            if isinstance(value, str) and value.strip():
                v = value.strip()
                if v.lower().endswith(".png") or not Path(v).suffix:
                    spec["output_png"] = v if v.lower().endswith(".png") else v + ".png"
        if spec["kind"] == "raster" and "output_png" not in spec:
            for out_key in ("output", "output_file", "target", "target_file", "output_path", "unified_file"):
                value = _get_any(raw, out_key)
                if isinstance(value, str) and value.strip():
                    v = value.strip()
                    if v.lower().endswith(".png"):
                        spec["output_png"] = v
        if spec["kind"] == "svg" and "output_png" not in spec:
            for out_key in ("output", "output_file", "target", "target_file", "output_path", "unified_file"):
                value = _get_any(raw, out_key)
                if isinstance(value, str) and value.strip().lower().endswith(".png"):
                    spec["output_png"] = value.strip()
        listed_assets = _get_any(raw, "assets asset_ids asset_names icons materials required_assets use_assets objects")
        if isinstance(listed_assets, list):
            spec["assets"] = [str(v) for v in listed_assets]
        elif isinstance(listed_assets, str):
            spec["assets"] = [listed_assets]
        specs.append(spec)
    if isinstance(case, dict):
        for k, v in case.items():
            nk = key(k)
            if nk in {"figures", "figurelist", "figurespecs", "series", "serieslist", "images", "imagelist",
                      "panels", "diagrams", "figuresseries", "inputfigures", "figurefiles", "sources",
                      "inputs", "newfigure", "replacementfigure", "replacementfigures", "newfigures"}:
                explicit_declared = True
                if isinstance(v, list):
                    for idx, item in enumerate(v):
                        add_spec(item, f"figure_{idx + 1}", explicit=True)
                elif isinstance(v, dict):
                    if _get_any(v, "path file source input input_file input_path filename"):
                        add_spec(v, k, explicit=True)
                    else:
                        for item_key, item in v.items():
                            if isinstance(item, str) and item.lower().endswith(tuple(IMAGE_SUFFIXES)):
                                add_spec({"path": item, "id": item_key}, item_key, explicit=True)
                            else:
                                add_spec(item, item_key, explicit=True)
                elif isinstance(v, str):
                    add_spec({"path": v}, k, explicit=True)
    if unresolved:
        raise ValueError("Explicit figure inputs could not be resolved: " + "; ".join(unresolved))
    if explicit_declared and not specs:
        raise ValueError("Explicit figure declaration produced no figures")
    if specs:
        return _finalize_figure_identities(specs, base)
    # No explicit figure list: infer figure files by folder/name and exclusion rules.
    asset_paths = {Path(r["source_file"]).resolve() for r in assets if r.get("source_file")}
    asset_ids = {key(r["id"]) for r in assets} | {key(Path(r.get("file", "")).stem) for r in assets}
    candidate_dirs = {"figures", "figs", "series", "panels", "diagrams", "charts", "illustrations"}
    preferred, others = [], []
    for p in files:
        if p.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        if p.resolve() in asset_paths:
            continue
        if any(part.casefold() in {"assets", "icons", "materials", "symbols", "references", "reference", "sprites"} for part in p.relative_to(base).parts[:-1]):
            continue
        stem_key = key(p.stem)
        if stem_key in asset_ids:
            continue
        if re.search(r"(^|[-_ ])(reference|ref|style|template|legend|example|logo|icon|asset|symbol|sprite)($|[-_ ])", p.stem, re.I):
            continue
        if any(part.casefold() in candidate_dirs for part in p.relative_to(base).parts[:-1]):
            preferred.append(p)
        else:
            others.append(p)
    candidates = preferred or others
    # Prefer SVG when the same stem exists as both SVG and raster.
    svg_stems = {p.stem.casefold(): p for p in candidates if p.suffix.lower() == ".svg"}
    chosen = []
    for p in candidates:
        if p.suffix.lower() != ".svg" and p.stem.casefold() in svg_stems:
            continue
        chosen.append(p)
    chosen.sort(key=lambda p: natural_key(str(p.relative_to(base))))
    for idx, p in enumerate(chosen):
        add_spec({"path": str(p), "id": p.stem, "name": p.stem}, p.stem)
        if specs:
            specs[-1]["order"] = idx
    return _finalize_figure_identities(specs, base)


def _finalize_figure_identities(specs, base):
    counts = {}
    for spec in specs:
        counts[spec["source_name"].casefold()] = counts.get(spec["source_name"].casefold(), 0) + 1
    used_ids = set()
    for spec in specs:
        spec.setdefault("source_id", _relative_source_identity(spec["source"], base, spec.get("id", "")))
        if counts[spec["source_name"].casefold()] > 1:
            spec["source_name"] = spec["source_id"]
        candidate = str(spec.get("id") or Path(spec["source_id"]).with_suffix("").as_posix())
        if candidate.casefold() in used_ids:
            candidate = Path(spec["source_id"]).with_suffix("").as_posix()
        if candidate.casefold() in used_ids:
            raise ValueError("Duplicate figure identity: " + candidate)
        spec["id"] = candidate
        used_ids.add(candidate.casefold())
    return specs


def plan_outputs(figures, contract, base, output, warnings):
    required = collect_required_files(contract)
    required_svg = [p for p in required if p.lower().endswith(".svg")]
    required_png = [p for p in required if p.lower().endswith(".png")]
    # Exclude likely input references from contract lists if they point into /input.
    figures = sorted(figures, key=lambda s: s.get("order", 0) if "order" in s else 0)
    svg_figures = [f for f in figures if f["kind"] == "svg"]
    raster_figures = [f for f in figures if f["kind"] != "svg"]
    used_svg, used_png = set(), set()
    svg_index = 0
    raster_index = 0
    def output_identity(name):
        normalized = normalize_output_path(name)
        return normalized.casefold() if os.name == "nt" else normalized
    plan = {}
    for idx, fig in enumerate(figures):
        source = Path(fig["source"])
        svg_name = fig.get("output_svg")
        png_name = fig.get("output_png")
        if fig["kind"] == "svg":
            if not svg_name:
                direct = [p for p in required_svg if key(Path(p).stem) == key(source.stem)]
                contains = [p for p in required_svg if key(source.stem) in key(Path(p).stem)]
                chosen = (direct or contains)
                chosen = [p for p in chosen if p not in used_svg]
                if len(chosen) == 1:
                    svg_name = chosen[0]
                elif len(required_svg) == len(svg_figures) and svg_index < len(required_svg):
                    svg_name = required_svg[svg_index]
            if not svg_name:
                svg_name = safe_stem(source.stem) + ".svg"
            if not png_name:
                png_candidates = [p for p in required_png if key(Path(p).stem) == key(Path(svg_name).stem)]
                png_candidates = [p for p in png_candidates if p not in used_png]
                if len(png_candidates) == 1:
                    png_name = png_candidates[0]
                elif len(required_png) == len(figures) and idx < len(required_png):
                    png_name = required_png[idx]
                elif len(required_png) == len(svg_figures) and svg_index < len(required_png):
                    png_name = required_png[svg_index]
                else:
                    png_name = str(Path(svg_name).with_suffix(".png"))
            svg_name = normalize_output_path(svg_name)
            png_name = normalize_output_path(png_name)
            if output_identity(svg_name) in used_svg or output_identity(png_name) in used_png:
                raise ValueError(f"Output path collision for {source}: {svg_name}, {png_name}")
            svg_path = inside(output, svg_name)
            png_path = inside(output, png_name)
            used_svg.add(output_identity(svg_name))
            used_png.add(output_identity(png_name))
            plan[fig["source"]] = {"svg": svg_name, "png": png_name, "kind": "svg",
                                   "svg_path": str(svg_path), "png_path": str(png_path)}
            svg_index += 1
        else:
            if not png_name:
                direct = [p for p in required_png if key(Path(p).stem) == key(source.stem)]
                if len(direct) == 1 and direct[0] not in used_png:
                    png_name = direct[0]
                elif len(required_png) == len(figures) and idx < len(required_png):
                    png_name = required_png[idx]
                elif not svg_figures and len(required_png) == len(raster_figures) and raster_index < len(required_png):
                    png_name = required_png[raster_index]
                else:
                    png_name = safe_stem(source.stem) + ".png"
            # A contract may ask for an editable SVG even for raster inputs: provide a self-contained wrapper.
            if not svg_name:
                direct_svg = [p for p in required_svg if key(Path(p).stem) == key(source.stem)]
                if len(direct_svg) == 1 and direct_svg[0] not in used_svg:
                    svg_name = direct_svg[0]
                elif len(required_svg) == len(figures) and idx < len(required_svg):
                    svg_name = required_svg[idx]
                elif not svg_figures and len(required_svg) == len(raster_figures) and raster_index < len(required_svg):
                    svg_name = required_svg[raster_index]
            png_name = normalize_output_path(png_name)
            if svg_name:
                svg_name = normalize_output_path(svg_name)
            if output_identity(png_name) in used_png or (svg_name and output_identity(svg_name) in used_svg):
                raise ValueError(f"Output path collision for {source}: {svg_name}, {png_name}")
            used_png.add(output_identity(png_name))
            entry = {"png": png_name, "png_path": str(inside(output, png_name)), "kind": "raster"}
            if svg_name:
                entry["svg"] = svg_name
                entry["svg_path"] = str(inside(output, svg_name))
                used_svg.add(output_identity(svg_name))
            plan[fig["source"]] = entry
            raster_index += 1
    return plan


def normalize_asset_scopes(assets, figures):
    index_map = {str(i + 1): f["source_name"] for i, f in enumerate(figures)}
    stem_map = {}
    for i, f in enumerate(figures):
        for token in (f["source_name"], f["stem"], str(f.get("id", "")), str(i + 1)):
            if token:
                stem_map[key(token)] = f["source_name"]
    for asset in assets:
        scope = []
        for value in asset.get("series_scope", []):
            token = str(value)
            if token in index_map:
                scope.append(index_map[token])
            elif key(token) in stem_map:
                scope.append(stem_map[key(token)])
            else:
                scope.append(token)
        asset["series_scope"] = list(dict.fromkeys(scope))


def inspect_resources(base, case, task_text):
    locations = [
        base / "environment" / "resources.yaml",
        base / "resources.yaml",
        base.parent / "environment" / "resources.yaml",
        Path("/app/environment/resources.yaml"),
        Path("/environment/resources.yaml"),
    ]
    env_path = next((p for p in locations if p.is_file()), None)
    resource_text = ""
    if env_path:
        try:
            resource_text = env_path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            resource_text = ""
    patterns = re.compile(r"image[-_ ]?(?:gen|model|edit|synth|to[-_ ]?image)|text[-_ ]?to[-_ ]?image|img[-_ ]?to[-_ ]?image|diffusion|gpt-image|dall-e|flux|stable-diffusion|生图|图编", re.I)
    tools = []
    for line in resource_text.splitlines():
        clean = line.partition("#")[0].strip()
        if not clean or not patterns.search(clean):
            continue
        for token in re.findall(r"[A-Za-z][\w./-]{2,80}", clean):
            if patterns.search(token) and not re.search(r"key|token|secret|password|credential", token, re.I):
                if token not in tools:
                    tools.append(token)
    modules = []
    for mod in ("cairosvg", "PyQt5", "PySide6", "svglib", "reportlab", "PIL", "jsonschema", "yaml"):
        try:
            if importlib.util.find_spec(mod):
                modules.append(mod)
        except Exception:
            pass
    binaries = [name for name in ("rsvg-convert", "resvg", "inkscape", "magick", "convert") if shutil.which(name)]
    browsers = [name for name, _ in browser_renderers()]
    return {
        "resources_yaml": str(env_path) if env_path else None,
        "image_generation_hints": tools,
        "python_modules": modules,
        "raster_binaries": binaries,
        "browser_renderers": browsers,
        "note": "Availability is reported from local inspection only; never invent an image-model call.",
    }


def assign_category_colors(figures, style, warnings):
    """Assign stable series-wide colors only to explicitly labelled semantic categories."""
    keys = set()
    for fig in figures:
        if fig.get("kind") != "svg":
            continue
        try:
            root = parse_svg(Path(fig["source"]).read_bytes())
        except Exception:
            continue
        for element, ancestors, own, effective in cascade(root):
            if not is_visible_row((element, ancestors, own, effective)) or local(element.tag) not in SHAPES:
                continue
            if semantic_role(element, effective, ancestors, root) == "node":
                value = category_key(element, ancestors)
                if value:
                    keys.add(value)
    if not keys:
        return
    base = [style.get("node_fill"), style.get("secondary"), style.get("accent"), style.get("primary")]
    base += list(style.get("palette", []))
    excluded = {normalize_color(style.get("background")), normalize_color(style.get("text_color"))}
    existing = style.get("category_colors", {})
    stable = {}
    if isinstance(existing, dict):
        for name, value in existing.items():
            color = normalize_color(value)
            if re.fullmatch(r"#[0-9a-f]{6}", color or "") and color not in excluded:
                stable[str(name)] = color
                keys.add(str(name))
    used = set(stable.values())
    colors = []
    for color in base:
        color = normalize_color(color)
        if re.fullmatch(r"#[0-9a-f]{6}", color or "") and color not in excluded and color not in used and color not in colors:
            colors.append(color)
    background = style.get("background", "#ffffff")
    if not re.fullmatch(r"#[0-9a-f]{6}", str(background)):
        background = "#ffffff"
    def blend(color, fraction):
        a = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
        b = tuple(int(background[i:i + 2], 16) for i in (1, 3, 5))
        return "#%02x%02x%02x" % tuple(round(a[i] * (1 - fraction) + b[i] * fraction) for i in range(3))
    new_keys = sorted(keys - set(stable))
    cycle = 1
    while len(colors) < len(new_keys):
        for color in list(base):
            normalized = normalize_color(color)
            if re.fullmatch(r"#[0-9a-f]{6}", normalized or ""):
                candidate = blend(normalized, min(0.18 * cycle, 0.72))
                if candidate not in excluded and candidate not in used and candidate not in colors:
                    colors.append(candidate)
        cycle += 1
        if cycle > 20 and len(colors) < len(new_keys):
            raise ValueError("Unable to allocate distinct stable category colors")
    stable.update({name: colors[index] for index, name in enumerate(new_keys)})
    style["category_colors"] = {name: stable[name] for name in sorted(stable)}
    style["category_palette"] = [style["category_colors"][name] for name in sorted(style["category_colors"])]


def load_context(base, *, case_arg=None, output_arg=None, style_arg=None, assets_arg=None, terms_arg=None):
    base = Path(base).resolve()
    output = Path(output_arg).resolve() if output_arg else None
    if output and base == output:
        raise ValueError("Input and output directories must differ")
    warnings = []
    files = scan_files(base, output)
    case_path = find_case_file(base, case_arg)
    if case_path:
        try:
            case = json.loads(case_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"Invalid explicit case JSON {case_path}: {exc}") from exc
        if not isinstance(case, dict):
            raise ValueError("Explicit case JSON must contain an object")
        if not str(case.get("case_id", "")).strip():
            raise ValueError("Explicit case JSON requires a non-empty case_id")
    else:
        case = {}
    task_text = find_task_text(base)
    case_dir = case_path.parent if case_path else base

    reference = find_reference_svg(case, base, files)
    additional_references = []
    for field in ("references", "style_references", "reference_images"):
        values = case.get(field, []) if isinstance(case, dict) else []
        if not isinstance(values, list):
            values = [values]
        for value in values:
            if isinstance(value, dict):
                value = next((value.get(name) for name in ("path", "file", "source", "image") if isinstance(value.get(name), str)), None)
            if not isinstance(value, str):
                continue
            candidate = Path(value)
            if not candidate.is_absolute():
                candidate = case_dir / candidate
            if candidate.is_file() and candidate.resolve() != reference and candidate.suffix.lower() in IMAGE_SUFFIXES:
                additional_references.append(candidate.resolve())
    additional_references = list(dict.fromkeys(additional_references))
    reference_info = None
    if reference:
        try:
            if reference.suffix.lower() == ".svg":
                reference_info = extract_reference_style(parse_svg(reference))
                reference_info["kind"] = "svg"
            else:
                raster_reference = image_info(reference)
                reference_info = {"kind": "raster", "width": raster_reference.get("width"),
                                  "height": raster_reference.get("height"),
                                  "observed_colors": raster_reference.get("dominant_colors", []),
                                  "sha256": raster_reference.get("sha256"),
                                  "role_inference": "dominant-color role hints only; raster reference remains model style evidence"}
                reference_info.update(infer_raster_reference_style(raster_reference.get("dominant_colors", [])))
                if raster_reference.get("animated"):
                    raise ValueError("Animated raster style references require a static frame")
        except Exception as exc:
            warnings.append(f"Reference image unreadable ({reference}): {exc}")
    style_raw, style_sources, _ = extract_style_raw(case, base, files, style_arg)
    style = normalize_style(style_raw, reference_info, task_text, warnings)
    font_report = inspect_font(style.get("font_family"))
    if font_report.get("substituted") and font_report.get("resolved"):
        style["requested_font_family"] = font_report["requested"]
        style["font_family"] = font_report["resolved"]
        style.setdefault("typography", {})["font_family"] = font_report["resolved"]
        warnings.append(f"Requested font {font_report['requested']} unavailable; using {font_report['resolved']}")
    elif font_report.get("backend"):
        font_report["verification"] = "verified"
        style["font_resolution"] = {k: v for k, v in font_report.items() if k != "path"}
    else:
        font_report["verification"] = "unavailable"
        style["font_resolution"] = {k: v for k, v in font_report.items() if k != "path"}
        warnings.append("Font availability unverified: no supported font-resolution backend")
    asset_errors = []
    assets, asset_sources = collect_assets(case, base, case_dir, files, warnings, asset_errors, assets_arg)
    # After figures are known, merge case figure-level asset requirements into scopes.
    figures = extract_figure_specs(case, base, files, assets, warnings)
    for fig in figures:
        for asset_id in fig.get("assets", []):
            for asset in assets:
                if key(asset["id"]) == key(asset_id) or key(asset_id) in {key(a) for a in asset["aliases"]}:
                    asset["series_scope"] = list(dict.fromkeys(asset["series_scope"] + [fig["source_name"]]))
    normalize_asset_scopes(assets, figures)
    # If an exported reusable map is applied to a new case, scopes referring only to
    # old figure names must not disable the assets. Honor scopes only when at least one
    # scope token identifies a figure in the current case.
    figure_tokens = set()
    for index, fig in enumerate(figures):
        for token in (fig.get("source_name"), fig.get("stem"), fig.get("id"), str(index + 1)):
            if token:
                figure_tokens.add(key(token))
    def has_explicit_assets(value):
        if isinstance(value, dict):
            for name, child in value.items():
                if key(name) in {"assets", "assetsmap", "assetmap", "assetmapping", "icons", "materials",
                                 "objectassets", "availableassets", "assetfiles"}:
                    return True
                if has_explicit_assets(child):
                    return True
        elif isinstance(value, list):
            return any(has_explicit_assets(item) for item in value)
        return False
    allow_scope_generalization = bool(assets_arg) and bool(assets) and all(
        asset.get("reusable") for asset in assets) and not has_explicit_assets(case)
    for asset in assets:
        scope = asset.get("series_scope", [])
        if not scope:
            continue
        matched = [s for s in scope if str(s) in {"*", "all", "all_figures"} or key(s) in figure_tokens]
        if not matched:
            if allow_scope_generalization:
                warnings.append(f"Asset {asset['id']} source scope referred to old figures; generalized only for explicit reusable-map import")
                asset["series_scope"] = []
            else:
                warnings.append(f"Asset {asset['id']} scope does not match current figures; scope retained")
        else:
            asset["series_scope"] = matched
    # Drop style/term reference files from figure candidates if they slipped in.
    pattern = re.compile(r"(^|[-_ ])(reference|ref|style|template|legend|example)($|[-_ ])", re.I)
    figures = [f for f in figures if not pattern.search(Path(f["source"]).stem)]
    assign_category_colors(figures, style, warnings)
    terms, term_sources = collect_terms(case, base, files, warnings, terms_arg)
    contract = collect_contract(case, base, files, task_text, warnings)
    if isinstance(contract, dict) and style_arg and isinstance(style_arg, dict):
        contract.setdefault("output_contract_source", "case/contract")
    plan = plan_outputs(figures, contract, base, output or (base / "output"), warnings)
    # Apply figure-level output hints back to figure records.
    for fig in figures:
        entry = plan.get(fig["source"], {})
        fig["output_svg"] = entry.get("svg")
        fig["output_png"] = entry.get("png")
    if not figures:
        # Last resort: any SVG not used as asset/reference.
        asset_files = {Path(r["source_file"]).resolve() for r in assets if r.get("source_file")}
        leftovers = [p for p in files if p.suffix.lower() in {".svg", ".png", ".jpg", ".jpeg"}
                     and p.resolve() not in asset_files and p != reference]
        for idx, p in enumerate(sorted(leftovers, key=lambda q: natural_key(str(q.relative_to(base))))):
            if p.suffix.lower() != ".svg" and any(q.stem == p.stem and q.suffix.lower() == ".svg" for q in leftovers):
                continue
            spec = {"id": p.stem, "name": p.stem, "source": str(p), "source_name": p.name,
                    "stem": p.stem, "kind": "svg" if p.suffix.lower() == ".svg" else "raster",
                    "spec": {}}
            figures.append(spec)
        figures = _finalize_figure_identities(figures, base)
        plan = plan_outputs(figures, contract, base, output or (base / "output"), warnings)
        for fig in figures:
            entry = plan.get(fig["source"], {})
            fig["output_svg"] = entry.get("svg")
            fig["output_png"] = entry.get("png")
    if not figures:
        raise ValueError("No input figures could be resolved")
    if asset_errors:
        raise ValueError("Required asset errors: " + "; ".join(asset_errors))
    required_files = collect_required_files(contract)
    required_fields = collect_required_fields(contract)
    result_schemas = collect_result_schemas(contract)
    resources = inspect_resources(base, case, task_text)
    from model_workflow import discover_resources
    resources.update(discover_resources(base))
    return {
        "base": str(base),
        "case_path": str(case_path) if case_path else None,
        "case": case,
        "task_text": task_text,
        "style_raw": style_raw,
        "style": style,
        "font": font_report,
        "style_sources": style_sources,
        "reference": str(reference) if reference else None,
        "additional_references": [str(path) for path in additional_references],
        "reference_info": {k: v for k, v in (reference_info or {}).items() if k != "info"},
        "assets": assets,
        "asset_errors": asset_errors,
        "asset_sources": asset_sources,
        "terms": terms,
        "term_sources": term_sources,
        "contract": contract,
        "required_files": required_files,
        "required_fields": required_fields,
        "result_schemas": result_schemas,
        "figures": figures,
        "plan": plan,
        "resources": resources,
        "require_image_generation": os.environ.get("SERIES_DETERMINISTIC_TEST") != "1",
        "warnings": list(dict.fromkeys(warnings)),
    }


def context_report(ctx):
    return {
        "case_id": ctx["case"].get("case_id") if isinstance(ctx["case"], dict) else None,
        "case_file": ctx["case_path"],
        "figures": [{
            "source": f["source_name"], "source_id": f.get("source_id"), "id": f.get("id"), "kind": f["kind"],
            "output_svg": f.get("output_svg"), "output_png": f.get("output_png"),
        } for f in ctx["figures"]],
        "style": ctx["style"],
        "font": ctx.get("font"),
        "style_sources": ctx["style_sources"],
        "reference": ctx["reference"],
        "assets": [{
            "id": a["id"], "file": a.get("file"), "kind": a.get("kind"),
            "required": a.get("required"), "series_scope": a.get("series_scope"),
            "count": a.get("count"), "aliases": a.get("aliases", [])[:12],
        } for a in ctx["assets"]],
        "terms": ctx["terms"],
        "required_files": ctx["required_files"],
        "required_fields": ctx["required_fields"],
        "result_schemas": ctx["result_schemas"],
        "resources": ctx["resources"],
        "warnings": ctx["warnings"],
    }
