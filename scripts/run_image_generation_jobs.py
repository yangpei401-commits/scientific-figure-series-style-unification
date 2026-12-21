"""Execute explicitly declared image-tool CLIs into a candidate area, never directly to final outputs.

The official Harness path should invoke its native image tool and emit the same record schema.
This adapter is only for a real, explicitly supplied CLI; it neither discovers nor invents a model.
"""
import argparse
import hashlib
import json
import re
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
from vector_reconstruction import reconstruct_editable_svg
from model_workflow import (RequestLedger, finish_call_record, new_call_record,
                            materialize_job_attachments, prioritize_jobs)


class AutoRejectError(ValueError):
    """The tool ran, but its candidate failed deterministic automatic checks."""


def response_evidence(completed):
    stdout = completed.stdout or b""
    stderr = completed.stderr or b""
    def redacted_tail(payload):
        text = payload.decode("utf-8", "replace")[-1200:]
        text = re.sub(r'''(?i)(["']?(?:token|secret|password|api[_-]?key|authorization)["']?\s*[:=]\s*)("[^"]*"|'[^']*'|\S+)''',
                      r"\1<redacted>", text)
        return re.sub(r"(?i)Bear" + r"er\s+[A-Za-z0-9._~+/-]+", "Authorization <redacted>", text)
    evidence = {"exit_code": completed.returncode,
                "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
                "stderr_sha256": hashlib.sha256(stderr).hexdigest(),
                "stdout_tail": redacted_tail(stdout), "stderr_tail": redacted_tail(stderr)}
    try:
        payload = json.loads(stdout.decode("utf-8"))
        if isinstance(payload, dict):
            evidence["response"] = {name: payload.get(name) for name in
                                    ("request_id", "id", "model", "status", "provider")
                                    if isinstance(payload.get(name), (str, int, float, bool))}
            if "request_id" not in evidence["response"] and "id" in evidence["response"]:
                evidence["response"]["request_id"] = evidence["response"]["id"]
            evidence["stdout_tail"] = json.dumps(evidence["response"], ensure_ascii=False)
    except (ValueError, UnicodeDecodeError):
        pass
    return evidence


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
    failure_states = {}
    skipped = []
    jobs = prioritize_jobs(manifest["jobs"])
    for job in jobs:
        source = str(job.get("source", ""))
        output_rel = str(job.get("output", ""))
        existing_rel = job.get("candidate_output")
        existing_path = inside(candidates, existing_rel) if existing_rel else None
        if (job.get("derived_from_call_id") and existing_path and existing_path.is_file() and
                job.get("output_sha256") == sha256_file(existing_path)):
            skipped.append(job.get("job_id"))
            continue
        base_candidate = str(existing_rel or (str(job.get("job_id") or "candidate") + Path(output_rel).suffix))
        call = new_call_record({**job, "candidate_output": base_candidate}, record.get("tool"), record.get("model"))
        suffix = Path(base_candidate).suffix or (".png" if job.get("kind") == "raster" else ".svg")
        candidate_rel = (Path(str(job.get("job_id") or "candidate")) / (call["call_id"] + suffix)).as_posix()
        candidate_path = inside(candidates, candidate_rel)
        job["candidate_output"] = candidate_rel
        call["candidate_output"] = candidate_rel
        call["started_monotonic"] = time.monotonic()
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
            preview_rel = job.get("preview")
            if preview_rel:
                preview_path = inside(candidates, candidate_rel + ".preview.png")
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
            call["tool_response"] = response_evidence(completed)
            response_model = call["tool_response"].get("response", {}).get("model")
            if response_model:
                call["model"] = response_model
            response_request_id = call["tool_response"].get("response", {}).get("request_id")
            if response_request_id:
                call["request_id"] = response_request_id
            if completed.returncode != 0:
                raise RuntimeError(f"tool exited {completed.returncode}: " + call["tool_response"]["stderr_tail"][-400:])
            if not candidate_path.is_file() or candidate_path.stat().st_size == 0:
                raise ValueError("tool did not create the required non-empty candidate")
            current_bytes = candidate_path.read_bytes()
            if job.get("kind") == "raster":
                before_info, after_info = image_info(input_path), image_info(candidate_path)
                if after_info.get("blank"):
                    raise AutoRejectError("tool returned a blank raster")
                expected_width = round(job["target_width"]) if job.get("target_width") else before_info.get("width")
                expected_height = round(job["target_height"]) if job.get("target_height") else before_info.get("height")
                if job.get("target_width") and not job.get("target_height") and before_info.get("width"):
                    expected_height = round(before_info.get("height") * job["target_width"] / before_info["width"])
                if job.get("target_height") and not job.get("target_width") and before_info.get("height"):
                    expected_width = round(before_info.get("width") * job["target_height"] / before_info["height"])
                if (after_info.get("width"), after_info.get("height")) != (expected_width, expected_height):
                    raise AutoRejectError(f"raster dimensions {(after_info.get('width'), after_info.get('height'))} do not match target {(expected_width, expected_height)}")
                if before_info.get("sha256") == after_info.get("sha256"):
                    raise AutoRejectError("tool returned an unchanged input raster")
            else:
                output_root = None
                try:
                    output_root = parse_svg(current_bytes)
                except Exception as xml_error:
                    # Real image tools commonly return PNG bytes even for an SVG job.
                    raster_path = inside(candidates, candidate_rel + ".model.png")
                    candidate_path.rename(raster_path)
                    call["model_raster_candidate"] = raster_path.relative_to(candidates).as_posix()
                    try:
                        raster_info = image_info(raster_path)
                        if raster_info.get("blank") or not raster_info.get("width"):
                            raise AutoRejectError("SVG job returned neither valid SVG nor a readable non-blank raster")
                        baseline_rel = job.get("deterministic_baseline")
                        if not baseline_rel:
                            raise AutoRejectError("Raster model candidate has no deterministic vector baseline")
                        recipe = spec.get("vector_recipes", {}).get(str(job.get("job_id"))) if isinstance(spec.get("vector_recipes"), dict) else None
                        recipe_path = work / "vector_recipes" / (str(job.get("job_id")) + ".json")
                        if recipe is None and recipe_path.is_file():
                            recipe = read_json(recipe_path)
                        reconstruction = reconstruct_editable_svg(
                            source_svg=input_path, baseline_svg=inside(out, baseline_rel),
                            model_raster=raster_path, output_svg=candidate_path,
                            assets=job.get("asset_requirements", job.get("assets")), terms=job.get("terms", {}),
                            base_style=job.get("style_lock", {}), recipe=recipe,
                            aspect_tolerance=job.get("aspect_tolerance", 0.03))
                        call["model_raster_candidate"] = raster_path.relative_to(candidates).as_posix()
                        call["model_raster_sha256"] = reconstruction["model_raster_sha256"]
                        call["vector_reconstruction"] = reconstruction
                        job["model_raster_candidate"] = call["model_raster_candidate"]
                        output_root = parse_svg(candidate_path.read_bytes())
                        report = reconstruction["strict_integrity"]
                    except AutoRejectError:
                        raise
                    except Exception as reconstruction_error:
                        raise AutoRejectError("raster-to-vector reconstruction failed: " + str(reconstruction_error)) from xml_error
                if call.get("vector_reconstruction") is None:
                    if not job.get("allow_unchanged"):
                        unchanged = sha256_file(input_path) == sha256_file(candidate_path)
                        baseline_rel = job.get("deterministic_baseline")
                        if baseline_rel and inside(out, baseline_rel).is_file():
                            unchanged = unchanged or sha256_file(inside(out, baseline_rel)) == sha256_file(candidate_path)
                        if unchanged:
                            raise AutoRejectError("SVG candidate is an unchanged input/baseline copy")
                    report = integrity_report(parse_svg(input_path.read_bytes()), output_root,
                                              job.get("asset_requirements", job.get("assets")), job.get("terms", {}), mode="model")
                if not report["ok"]:
                    raise AutoRejectError("model scientific semantic audit failed: " + "; ".join(report["errors"][:3]))
                call["scientific_semantic_audit"] = report
                if preview_rel:
                    engine, preview, notes = render_png(candidate_path, preview_path, allow_geometry_fallback=False, scale=2.0,
                                                        deadline=time.monotonic() + max(0.0, ledger.remaining_seconds()))
                    if engine is None or not preview:
                        raise AutoRejectError("generated SVG has no real-rendered PNG preview: " + "; ".join(notes[-3:]))
                    call["candidate_preview"] = str(preview_path)
            digest = sha256_file(candidate_path)
            job.update({"state": "AUTO_CHECKED", "output_sha256": digest,
                        "derived_from_call_id": call["call_id"], "next_action": "strict_visual_review"})
            finish_call_record(call, "completed", sha256=digest, visual_review=None,
                               tool_invocation_count=1, model_request_count="unknown")
            ledger.after_call(ledger_event, "completed", request_count_observed=None)
        except Exception as exc:
            failure_stage = "AUTO_REJECTED" if isinstance(exc, AutoRejectError) else "CALL_FAILED"
            rejected = []
            artifacts = [candidate_path]
            if preview_path is not None:
                artifacts.append(preview_path)
            if call.get("model_raster_candidate"):
                artifacts.append(inside(candidates, call["model_raster_candidate"]))
            for artifact in artifacts:
                if artifact and artifact.is_file():
                    destination = work / "rejected_candidates" / call["call_id"] / artifact.name
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    artifact.rename(destination)
                    rejected.append(str(destination))
            job.update({"state": failure_stage, "last_error": str(exc)[:700],
                        "next_action": "inspect_rejected_candidate" if failure_stage == "AUTO_REJECTED" else "retry_tool_or_report_unavailable"})
            finish_call_record(call, "failed", error=str(exc)[:700], failure_stage=failure_stage,
                               rejected_candidate_paths=rejected)
            if ledger_event is not None:
                ledger.after_call(ledger_event, "failed", request_count_observed=None)
            failures.append(source)
            failure_states[source] = failure_stage
        record["calls"] = [old for old in record["calls"] if old.get("call_id") != call["call_id"]]
        record["calls"].append(call)
        record["status"] = "awaiting_visual_review" if not failures else "partial"
        write_json(record_path, record)
        write_json(jobs_path, manifest)
    write_json(record_path, record)
    write_json(jobs_path, manifest)
    print(json.dumps({"ok": not failures, "stage": "AWAITING_VISUAL_REVIEW" if not failures else "PARTIAL_FAILURE",
                      "record": str(record_path), "jobs": str(jobs_path), "ledger": str(ledger_path),
                      "completed": sum(call["status"] == "completed" for call in record["calls"]),
                      "failed": failures, "failure_states": failure_states, "resumed_skipped": skipped,
                      "next": "Review full-resolution source/candidate/final evidence; add strict visual_review, then run build-result."},
                     ensure_ascii=False))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
