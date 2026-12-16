"""Execute explicitly declared image-tool CLIs into a candidate area, never directly to final outputs.

The official Harness path should invoke its native image tool and emit the same record schema.
This adapter is only for a real, explicitly supplied CLI; it neither discovers nor invents a model.
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from series_core import image_info, inside, parse_svg, read_json, render_png, sha256_file, write_json
from science_integrity import integrity_report
from model_workflow import (RequestLedger, finish_call_record, new_call_record,
                            materialize_job_attachments, prioritize_jobs)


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
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--max-requests", type=int, default=64)
    parser.add_argument("--total-seconds", type=float, default=900)
    parser.add_argument("--reserve-seconds", type=float, default=120)
    args = parser.parse_args(argv)
    base, out = args.input.resolve(), args.output.resolve()
    work = (args.work_dir or out.parent / "work").resolve()
    candidates = work / "model_candidates"
    candidates.mkdir(parents=True, exist_ok=True)
    jobs_path = args.jobs or out / "image_generation_jobs.json"
    record_path = args.record_out or out / "image_generation_record.json"
    ledger_path = work / "image_generation_request_ledger.json"
    manifest = read_json(jobs_path)
    spec = read_json(args.command_file)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("jobs"), list):
        raise SystemExit("Invalid or missing image_generation_jobs.json")
    if not isinstance(spec, dict) or not isinstance(spec.get("argv"), list) or not spec["argv"]:
        raise SystemExit("Command specification must contain a non-empty argv list")
    spec_dir = args.command_file.resolve().parent
    record = read_json(record_path, {}) if record_path.is_file() else {}
    if not isinstance(record, dict) or not isinstance(record.get("calls"), list):
        record = {"calls": []}
    record.update({"version": 2, "tool": spec.get("tool") or Path(str(spec["argv"][0])).name,
                   "model": spec.get("model"), "evidence_type": "explicit_cli_tool_invocation",
                   "model_request_count_observability": "unknown_inside_external_cli",
                   "status": "running"})
    ledger = RequestLedger(ledger_path, args.max_requests, args.total_seconds, args.reserve_seconds)
    failures = []
    skipped = []
    jobs = prioritize_jobs(manifest["jobs"])
    for job in jobs:
        source = str(job.get("source", ""))
        output_rel = str(job.get("output", ""))
        candidate_rel = str(job.get("candidate_output") or (str(job.get("job_id") or "candidate") + Path(output_rel).suffix))
        job["candidate_output"] = candidate_rel
        candidate_path = inside(candidates, candidate_rel)
        if job.get("derived_from_call_id") and candidate_path.is_file() and job.get("output_sha256") == sha256_file(candidate_path):
            skipped.append(job.get("job_id"))
            continue
        call = new_call_record(job, record.get("tool"), record.get("model"))
        call["started_monotonic"] = time.monotonic()
        previous_candidate = previous_preview = None
        preview_path = None
        ledger_event = None
        try:
            input_path = inside(base, job.get("input"))
            output_path = inside(out, output_rel)
            if not input_path.is_file() or input_path.resolve() == output_path.resolve():
                raise ValueError("input missing or identical to final output")
            attachment_job = dict(job)
            if job.get("deterministic_baseline"):
                attachment_job["deterministic_baseline"] = str(inside(out, job["deterministic_baseline"]))
            materialize_job_attachments(attachment_job, work, base)
            job["attachments"] = attachment_job.get("attachments", [])
            call["input_attachments"] = job.get("attachments", [])
            candidate_path.parent.mkdir(parents=True, exist_ok=True)
            previous_candidate = candidate_path.read_bytes() if candidate_path.is_file() else None
            preview_rel = job.get("preview")
            if preview_rel:
                preview_path = inside(candidates, candidate_rel + ".preview.png")
                previous_preview = preview_path.read_bytes() if preview_path.is_file() else None
            values = {
                "python": sys.executable, "input": input_path, "output": candidate_path,
                "reference": inside(base, job["reference"]) if job.get("reference") else "",
                "prompt": job.get("prompt", ""), "style_json": json.dumps(job.get("style_lock", {}), ensure_ascii=False),
                "assets_json": json.dumps(job.get("asset_requirements", job.get("assets", [])), ensure_ascii=False),
                "attachments_json": json.dumps(job.get("attachments", []), ensure_ascii=False),
                "deterministic_baseline": attachment_job.get("deterministic_baseline", ""),
                "source": source, "work": work,
            }
            command = expanded_argv(spec["argv"], values, spec_dir)
            ledger_event = ledger.before_call(job)
            timeout = min(float(args.timeout), ledger.remaining_seconds())
            if timeout <= 0:
                raise TimeoutError("No time remains for image generation")
            completed = subprocess.run(command, cwd=spec_dir, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       timeout=timeout, check=False)
            if completed.returncode != 0:
                raise RuntimeError(f"tool exited {completed.returncode}: " + completed.stderr.decode("utf-8", "replace")[-400:])
            if not candidate_path.is_file() or candidate_path.stat().st_size == 0:
                raise ValueError("tool did not create the required non-empty candidate")
            current_bytes = candidate_path.read_bytes()
            if previous_candidate is not None and current_bytes == previous_candidate:
                raise ValueError("tool returned the unchanged pre-existing candidate")
            if job.get("kind") == "raster":
                before_info, after_info = image_info(input_path), image_info(candidate_path)
                if after_info.get("blank"):
                    raise ValueError("tool returned a blank raster")
                if (before_info.get("width"), before_info.get("height")) != (after_info.get("width"), after_info.get("height")):
                    raise ValueError("raster dimensions changed")
                if before_info.get("sha256") == after_info.get("sha256"):
                    raise ValueError("tool returned an unchanged input raster")
            else:
                output_root = parse_svg(current_bytes)
                report = integrity_report(parse_svg(input_path.read_bytes()), output_root,
                                          job.get("asset_requirements", job.get("assets")), job.get("terms", {}), mode="model")
                if not report["ok"]:
                    raise ValueError("model scientific semantic audit failed: " + "; ".join(report["errors"][:3]))
                call["scientific_semantic_audit"] = report
                if preview_rel:
                    engine, preview, notes = render_png(candidate_path, preview_path, scale=2.0)
                    if engine is None or not preview:
                        raise ValueError("generated SVG has no valid PNG preview")
                    call["candidate_preview"] = str(preview_path)
            digest = sha256_file(candidate_path)
            job.update({"state": "AUTO_CHECKED", "output_sha256": digest,
                        "derived_from_call_id": call["call_id"], "next_action": "strict_visual_review"})
            finish_call_record(call, "completed", sha256=digest, visual_review=None,
                               tool_invocation_count=1, model_request_count="unknown")
            ledger.after_call(ledger_event, "completed", request_count_observed=None)
        except Exception as exc:
            if candidate_path is not None:
                if previous_candidate is None:
                    candidate_path.unlink(missing_ok=True)
                else:
                    candidate_path.write_bytes(previous_candidate)
            if preview_path is not None:
                if previous_preview is None:
                    preview_path.unlink(missing_ok=True)
                else:
                    preview_path.write_bytes(previous_preview)
            job.update({"state": "CALL_FAILED", "last_error": str(exc)[:700], "next_action": "targeted_retry_or_fail"})
            finish_call_record(call, "failed", error=str(exc)[:700])
            if ledger_event is not None:
                ledger.after_call(ledger_event, "failed", request_count_observed=None)
            failures.append(source)
        record["calls"] = [old for old in record["calls"] if old.get("call_id") != call["call_id"]]
        record["calls"].append(call)
        record["status"] = "awaiting_visual_review" if not failures else "partial"
        write_json(record_path, record)
        write_json(jobs_path, manifest)
    write_json(record_path, record)
    write_json(jobs_path, manifest)
    print(json.dumps({"ok": not failures, "stage": "AWAITING_VISUAL_REVIEW" if not failures else "CALL_FAILED",
                      "record": str(record_path), "jobs": str(jobs_path), "ledger": str(ledger_path),
                      "completed": sum(call["status"] == "completed" for call in record["calls"]),
                      "failed": failures, "resumed_skipped": skipped,
                      "next": "Review full-resolution source/candidate/final evidence; add strict visual_review, then run build-result."},
                     ensure_ascii=False))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
