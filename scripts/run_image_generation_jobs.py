"""Execute explicit per-figure image-generation/edit commands without inventing a model.

Command specification JSON:
{
  "tool": "local-tool-name",
  "model": "optional-real-model-name",
  "argv": ["{python}", "adapter.py", "--input", "{input}",
           "--output", "{output}", "--prompt", "{prompt}"]
}
Supported placeholders: {python}, {input}, {output}, {reference}, {prompt}, {style_json},
{assets_json}, {source}. No shell is invoked and no credential is read by this script.
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from series_core import inside, parse_svg, png_info, read_json, render_png, sha256_file, write_json
from science_integrity import integrity_report


def expanded_argv(template, values, spec_dir):
    result = []
    for item in template:
        text = str(item)
        for name, value in values.items():
            text = text.replace("{" + name + "}", str(value))
        if text.endswith(".py") and not Path(text).is_absolute():
            text = str((spec_dir / text).resolve())
        result.append(text)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--command-file", type=Path, required=True)
    parser.add_argument("--jobs", type=Path)
    parser.add_argument("--record-out", type=Path)
    parser.add_argument("--timeout", type=float, default=300)
    args = parser.parse_args(argv)
    base, out = args.input.resolve(), args.output.resolve()
    jobs_path = args.jobs or out / "image_generation_jobs.json"
    record_path = args.record_out or out / "image_generation_record.json"
    manifest = read_json(jobs_path)
    spec = read_json(args.command_file)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("jobs"), list):
        raise SystemExit("Invalid or missing image_generation_jobs.json")
    if not isinstance(spec, dict) or not isinstance(spec.get("argv"), list) or not spec["argv"]:
        raise SystemExit("Command specification must contain a non-empty argv list")
    spec_dir = args.command_file.resolve().parent
    record = {"version": 1, "tool": spec.get("tool") or Path(str(spec["argv"][0])).name,
              "model": spec.get("model"), "calls": []}
    failures = []
    for job in manifest["jobs"]:
        source = str(job.get("source", ""))
        output_rel = str(job.get("output", ""))
        call = {"source": source, "output": output_rel, "status": "pending"}
        previous_output = previous_preview = None
        output_path = preview_path = None
        try:
            input_path = inside(base, job.get("input"))
            output_path = inside(out, output_rel)
            if not input_path.is_file() or input_path.resolve() == output_path.resolve():
                raise ValueError("input missing or identical to output")
            output_path.parent.mkdir(parents=True, exist_ok=True)
            previous_output = output_path.read_bytes() if output_path.is_file() else None
            preview_rel = job.get("preview")
            if preview_rel:
                preview_path = inside(out, preview_rel)
                previous_preview = preview_path.read_bytes() if preview_path.is_file() else None
            values = {
                "python": sys.executable,
                "input": input_path,
                "output": output_path,
                "reference": inside(base, job["reference"]) if job.get("reference") else "",
                "prompt": job.get("prompt", ""),
                "style_json": json.dumps(job.get("style_lock", {}), ensure_ascii=False),
                "assets_json": json.dumps(job.get("assets", []), ensure_ascii=False),
                "source": source,
            }
            command = expanded_argv(spec["argv"], values, spec_dir)
            completed = subprocess.run(command, cwd=spec_dir, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       timeout=args.timeout, check=False)
            if completed.returncode != 0:
                raise RuntimeError(f"tool exited {completed.returncode}: " +
                                   completed.stderr.decode("utf-8", "replace")[-400:])
            if not output_path.is_file() or output_path.stat().st_size == 0:
                raise ValueError("tool did not create the required non-empty output file")
            current_bytes = output_path.read_bytes()
            if previous_output is not None and current_bytes == previous_output:
                raise ValueError("tool returned the unchanged pre-existing output")
            if job.get("kind") == "raster":
                before_info, after_info = png_info(input_path), png_info(output_path)
                if after_info.get("blank"):
                    raise ValueError("tool returned a blank raster")
                if (before_info.get("width"), before_info.get("height")) != (after_info.get("width"), after_info.get("height")):
                    raise ValueError("raster dimensions changed")
                if before_info.get("sha256") == after_info.get("sha256"):
                    raise ValueError("tool returned an unchanged input raster")
            else:
                output_root = parse_svg(current_bytes)
                report = integrity_report(parse_svg(input_path.read_bytes()), output_root, job.get("assets"), {})
                if not report["ok"]:
                    raise ValueError("scientific integrity failed: " + "; ".join(report["errors"][:3]))
                if preview_path:
                    engine, preview, notes = render_png(output_path, preview_path, scale=2.0)
                    if engine is None or not preview:
                        raise ValueError("generated SVG has no valid PNG preview")
            call.update({"status": "completed", "sha256": sha256_file(output_path),
                         "visual_review": None})
        except Exception as exc:
            if output_path is not None:
                if previous_output is None:
                    output_path.unlink(missing_ok=True)
                else:
                    output_path.write_bytes(previous_output)
            if preview_path is not None:
                if previous_preview is None:
                    preview_path.unlink(missing_ok=True)
                else:
                    preview_path.write_bytes(previous_preview)
            call.update({"status": "failed", "error": str(exc)[:700]})
            failures.append(source)
        record["calls"].append(call)
    write_json(record_path, record)
    print(json.dumps({"ok": not failures, "record": record_path.name,
                      "completed": sum(call["status"] == "completed" for call in record["calls"]),
                      "failed": failures,
                      "next": "Visually review outputs, add visual_review to completed calls, then run build-result."},
                     ensure_ascii=False))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
