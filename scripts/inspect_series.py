#!/usr/bin/env python3
"""Read-only inventory of a scientific figure series and its case contract.

Usage:
  python3 inspect_series.py /input --case /input/case.json [--output /app/output]

The script only reports structure, style, assets, terms, contract hints and
environment capabilities. It never modifies inputs or writes deliverables.
"""
import argparse
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

from series_case import context_report, load_context, scan_files
from series_core import parse_svg, image_info, read_json, style_lock_prompt, svg_info, sha256_file


def figure_info(path: Path):
    if path.suffix.lower() == ".svg":
        try:
            info = svg_info(parse_svg(path.read_bytes()))
            info["sha256"] = sha256_file(path)
            return info
        except Exception as exc:
            return {"error": type(exc).__name__ + ": " + str(exc)}
    try:
        info = image_info(path)
        info["kind"] = "raster"
        return info
    except Exception as exc:
        return {"error": type(exc).__name__ + ": " + str(exc)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", help="Input directory (default /input or /app/input)")
    parser.add_argument("--input-dir", "--input", "--inputs", dest="base")
    parser.add_argument("--case")
    parser.add_argument("--style")
    parser.add_argument("--assets-map", "--assets", dest="assets")
    parser.add_argument("--terms", dest="terms_file")
    parser.add_argument("--output", "--output-dir", "--out", dest="output", help="Output directory to exclude from input scan")
    args = parser.parse_args(argv)
    base = args.base or args.directory or ("/input" if Path("/input/case.json").is_file() else "/app/input")
    try:
        ctx = load_context(
            base,
            case_arg=args.case,
            output_arg=args.output,
            style_arg=args.style,
            assets_arg=args.assets,
            terms_arg=args.terms_file,
        )
        report = context_report(ctx)
        report["style_lock_prompt"] = style_lock_prompt(ctx["style"])
        report["figures_detail"] = []
        for fig in ctx["figures"]:
            info = figure_info(Path(fig["source"]))
            entry = {"source": fig["source_name"], "kind": fig["kind"], "info": info,
                     "output_svg": fig.get("output_svg"), "output_png": fig.get("output_png")}
            if isinstance(fig.get("spec"), dict) and fig["spec"]:
                entry["spec_keys"] = sorted(fig["spec"].keys())
            report["figures_detail"].append(entry)
        # Cross-figure style differences.
        differences = {}
        for field in ("colors", "font_families", "font_sizes", "stroke_widths", "direction", "node_count", "edge_count"):
            values = {f["source"]: f["info"].get(field) for f in report["figures_detail"] if field in f["info"]}
            if len({json.dumps(v, sort_keys=True, ensure_ascii=False) for v in values.values()}) > 1:
                differences[field] = values
        report["differences"] = differences
        report["ok"] = not any("error" in f["info"] for f in report["figures_detail"])
        print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
        return 0 if report["ok"] else 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error": type(exc).__name__ + ": " + str(exc),
                          "warnings": []}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
