"""Apply an actually performed visual review without hand-editing workflow state."""
import argparse
import json
from pathlib import Path

from series_core import read_json, write_json
from model_workflow import apply_visual_review


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("--jobs", type=Path, required=True)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--call-id", required=True)
    parser.add_argument("--review", type=Path, required=True,
                        help="JSON containing observed review fields, not an automatically generated approval")
    parser.add_argument("--propagate-style-reference", action="store_true",
                        help="Use this accepted candidate as an additional style reference for pending jobs")
    parser.add_argument("--candidate-root", type=Path, default=Path("/app/work/model_candidates"))
    args = parser.parse_args(argv)
    record = read_json(args.record)
    manifest = read_json(args.jobs)
    job = next((item for item in manifest.get("jobs", []) if item.get("job_id") == args.job_id), None)
    call = next((item for item in record.get("calls", []) if item.get("call_id") == args.call_id), None)
    if job is None or call is None or call.get("status") != "completed":
        raise SystemExit("No matching completed job/call")
    review = read_json(args.review)
    errors = apply_visual_review(job, call, review)
    if not errors and args.propagate_style_reference:
        candidate = args.candidate_root / str(call.get("candidate_output", ""))
        if not candidate.is_file():
            raise SystemExit("Cannot propagate a missing accepted candidate")
        for other in manifest.get("jobs", []):
            if other.get("job_id") != args.job_id and other.get("state") in {"DISCOVERED", "PREPARED"}:
                other["series_style_reference"] = str(candidate.resolve())
                other["series_style_reference_call_id"] = call.get("call_id")
    write_json(args.record, record)
    write_json(args.jobs, manifest)
    print(json.dumps({"ok": not errors, "state": job["state"], "errors": errors,
                      "next_action": job["next_action"]}, ensure_ascii=False))
    return 0 if not errors else 2


if __name__ == "__main__":
    raise SystemExit(main())
