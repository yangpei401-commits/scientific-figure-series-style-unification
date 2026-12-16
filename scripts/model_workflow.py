"""Credential-free model-resource, attachment, evidence and budget helpers."""
from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from series_core import read_json, safe_stem, sha256_bytes, sha256_file, write_json

STATES = (
    "DISCOVERED", "PREPARED", "MODEL_CALL_COMPLETED", "AUTO_CHECKED",
    "VISUALLY_ACCEPTED", "FINAL_EXPORTED", "AUDITED",
    "CALL_FAILED", "AUTO_REJECTED", "VISUAL_REJECTED",
)
REVIEW_FIELDS = ("labels_preserved", "topology_preserved", "assets_preserved",
                 "style_consistent", "layout_clear")
SAFE_TOOL_FIELDS = {"id", "name", "type", "model", "capabilities", "inputs", "outputs",
                    "input_schema", "output_schema", "timeout", "description", "provider"}
IMAGE_CAPABILITIES = re.compile(r"image|diffusion|text.to.image|image.edit|图|生图|图编", re.I)


def _json_safe(value, depth=0):
    if depth > 5:
        return None
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [_json_safe(item, depth + 1) for item in value[:100]]
    if isinstance(value, dict):
        result = {}
        for key, child in value.items():
            if re.search(r"key|token|secret|password|credential|authorization", str(key), re.I):
                continue
            result[str(key)] = _json_safe(child, depth + 1)
        return result
    return str(value)


def parse_resource_document(document):
    """Extract structured image tools without treating comments/names as proof of readiness."""
    tools = []
    seen = set()

    def visit(value):
        if isinstance(value, list):
            for item in value:
                visit(item)
            return
        if not isinstance(value, dict):
            return
        identifier = next((value.get(name) for name in ("id", "tool_id", "name", "tool")
                           if isinstance(value.get(name), str) and value.get(name).strip()), "")
        type_name = str(value.get("type", value.get("kind", "")))
        model = value.get("model") if isinstance(value.get("model"), str) else None
        capabilities = value.get("capabilities", value.get("capability", []))
        searchable = " ".join([identifier, type_name, model or "", json.dumps(_json_safe(capabilities), ensure_ascii=False)])
        structured = bool(identifier and (type_name or model or capabilities or value.get("inputs") or value.get("input_schema")))
        if structured and IMAGE_CAPABILITIES.search(searchable):
            tool = {}
            for key in SAFE_TOOL_FIELDS:
                if key in value:
                    tool[key] = _json_safe(value[key])
            tool["id"] = identifier
            tool["model"] = model
            tool["state"] = "resolved" if identifier and (type_name or capabilities or value.get("inputs") or value.get("input_schema")) else "declared"
            marker = json.dumps(tool, sort_keys=True, ensure_ascii=False)
            if marker not in seen:
                seen.add(marker)
                tools.append(tool)
        for child in value.values():
            if isinstance(child, (dict, list)):
                visit(child)

    visit(document)
    return tools


def discover_resources(base):
    from series_case import read_yaml_like
    base = Path(base)
    candidates = [base / "environment" / "resources.yaml", base / "resources.yaml",
                  base.parent / "environment" / "resources.yaml",
                  Path("/app/environment/resources.yaml"), Path("/environment/resources.yaml")]
    path = next((candidate for candidate in candidates if candidate.is_file()), None)
    document = None
    error = None
    if path:
        try:
            document = read_yaml_like(path)
        except Exception as exc:
            error = str(exc)
    tools = parse_resource_document(document)
    resolved = [tool for tool in tools if tool.get("state") == "resolved"]
    return {"resources_yaml": str(path) if path else None, "image_tools": tools,
            "image_generation_hints": [tool["id"] for tool in tools],
            "resolution_state": "resolved" if resolved else ("declared" if tools else "unavailable"),
            "ready_for_model": bool(resolved), "parse_error": error,
            "note": "Resolved resources still require a real call and accepted evidence; declarations are not calls."}


def _mime(path):
    suffix = Path(path).suffix.lower()
    return {".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".webp": "image/webp", ".gif": "image/gif"}.get(suffix) or mimetypes.guess_type(str(path))[0] or "application/octet-stream"


def file_attachment(path, role, asset_id=None):
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError(f"Missing {role} attachment: {path}")
    record = {"role": role, "path": str(path), "mime": _mime(path), "sha256": sha256_file(path)}
    if asset_id:
        record["asset_id"] = asset_id
    return record


def materialize_asset(asset, work_dir):
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    asset_id = str(asset.get("id", "asset"))
    if asset.get("source_file") and Path(asset["source_file"]).is_file():
        return file_attachment(asset["source_file"], "asset", asset_id)
    stem = safe_stem(asset_id)
    if asset.get("source_svg"):
        path = work_dir / f"{stem}.svg"
        payload = str(asset["source_svg"]).encode("utf-8")
        path.write_bytes(payload)
    elif asset.get("data_uri"):
        match = re.match(r"data:([^;]+);base64,(.*)$", asset["data_uri"], re.S)
        if not match:
            raise ValueError(f"Invalid asset data URI: {asset_id}")
        suffix = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}.get(match.group(1).lower())
        if not suffix:
            raise ValueError(f"Unsupported inline asset MIME: {match.group(1)}")
        payload = base64.b64decode(match.group(2), validate=True)
        path = work_dir / f"{stem}{suffix}"
        path.write_bytes(payload)
    else:
        raise ValueError(f"Asset has no materializable source: {asset_id}")
    record = file_attachment(path, "asset", asset_id)
    if asset.get("sha256") and record["sha256"] != asset["sha256"]:
        raise ValueError(f"Materialized asset digest mismatch: {asset_id}")
    return record


def materialize_job_attachments(job, work_dir, base=None):
    attachments = []
    for field, role in (("input", "source"), ("reference", "style_reference"),
                        ("deterministic_baseline", "deterministic_baseline")):
        value = job.get(field)
        if value:
            path = Path(value)
            if not path.is_absolute() and base is not None:
                path = Path(base) / path
            if path.is_file():
                attachments.append(file_attachment(path, role))
    for asset in job.get("asset_requirements", job.get("assets", [])):
        attachments.append(materialize_asset(asset, Path(work_dir) / "model_inputs"))
    job["attachments"] = attachments
    job["attachment_manifest_sha256"] = hashlib.sha256(json.dumps(
        attachments, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    return attachments


def build_model_prompt(job):
    lines = [job.get("prompt", ""), "Preserve the exact scientific content and the requested canvas.",
             "Do not invent labels, quantities, nodes, arrows, icons or annotations."]
    labels = job.get("labels") or []
    if labels:
        lines.append("Exact labels, numbers and units: " + json.dumps(labels, ensure_ascii=False))
    structure = {key: job.get(key) for key in ("node_count", "edge_count", "direction", "width", "height",
                                                "viewBox", "layout_constraints") if job.get(key) not in (None, "", [], {})}
    if structure:
        lines.append("Structure and topology constraints: " + json.dumps(structure, ensure_ascii=False))
    requirements = job.get("asset_requirements", [])
    for asset in requirements:
        lines.append(json.dumps({"object": asset.get("target_object", asset.get("id")),
                                 "asset_id": asset.get("id"), "attachment_role": "asset",
                                 "exact_count_per_figure": asset.get("count"),
                                 "scope": asset.get("series_scope", [])}, ensure_ascii=False))
    if requirements:
        lines.append("Use each supplied asset for its mapped object and exact count; do not substitute a lookalike.")
    lines.append("Style lock: " + json.dumps(job.get("style_lock", {}), ensure_ascii=False, sort_keys=True))
    return "\n".join(line for line in lines if line)


def validate_visual_review(review, job=None):
    errors = []
    if not isinstance(review, dict):
        return ["visual_review must be an object"]
    for field in REVIEW_FIELDS:
        if field not in review:
            errors.append("visual_review missing " + field)
        elif type(review[field]) is not bool or review[field] is not True:
            errors.append("visual_review." + field + " must be JSON true")
    requirements = (job or {}).get("asset_requirements", [])
    required_assets = {asset.get("id"): asset.get("count") for asset in requirements
                       if asset.get("id") and asset.get("count") is not None}
    if required_assets:
        observations = review.get("asset_reviews")
        if not isinstance(observations, list):
            errors.append("visual_review.asset_reviews must record each required asset")
        else:
            by_id = {item.get("asset_id"): item for item in observations if isinstance(item, dict)}
            for asset_id, expected in required_assets.items():
                item = by_id.get(asset_id)
                if not isinstance(item, dict):
                    errors.append(f"missing visual asset review: {asset_id}")
                elif item.get("confirmed") is not True or type(item.get("confirmed")) is not bool:
                    errors.append(f"visual asset review not explicitly confirmed: {asset_id}")
                elif item.get("observed_count") != expected or item.get("expected_count") != expected:
                    errors.append(f"visual asset count mismatch: {asset_id}")
    return errors


def new_call_record(job, tool=None, model=None):
    return {"call_id": uuid.uuid4().hex, "job_id": job.get("job_id"), "source": job.get("source"),
            "output": job.get("output"), "candidate_output": job.get("candidate_output", job.get("output")),
            "final_output": job.get("output"), "tool": tool, "model": model,
            "started_at": datetime.now(timezone.utc).isoformat(), "status": "pending",
            "input_attachments": job.get("attachments", []),
            "prompt_sha256": hashlib.sha256(str(job.get("prompt", "")).encode("utf-8")).hexdigest()}


def finish_call_record(call, status, **fields):
    call.update(fields)
    call["status"] = status
    call["finished_at"] = datetime.now(timezone.utc).isoformat()
    if call.get("started_monotonic") is not None:
        call["duration_seconds"] = max(0.0, time.monotonic() - call.pop("started_monotonic"))
    return call


def accepted_call_for_job(job, calls, final_hashes=None):
    errors = []
    matches = []
    for call in calls:
        if call.get("job_id") != job.get("job_id") or call.get("status") != "completed":
            continue
        if call.get("candidate_output") != job.get("candidate_output", job.get("output")):
            continue
        if call.get("final_output") != job.get("output"):
            continue
        if call.get("sha256") != job.get("output_sha256"):
            continue
        if final_hashes is not None and final_hashes.get(job.get("output")) != call.get("sha256"):
            continue
        review_errors = validate_visual_review(call.get("visual_review"), job)
        if review_errors:
            errors.extend(review_errors)
            continue
        if job.get("derived_from_call_id") and job.get("derived_from_call_id") != call.get("call_id"):
            continue
        matches.append(call)
    return matches[-1] if matches else None


def prioritize_jobs(jobs):
    """First-pass coverage precedes targeted retries."""
    first, retry, done = [], [], []
    for job in jobs:
        if job.get("state") in {"VISUALLY_ACCEPTED", "FINAL_EXPORTED", "AUDITED"}:
            done.append(job)
        elif job.get("state") in {"CALL_FAILED", "AUTO_REJECTED", "VISUAL_REJECTED"}:
            retry.append(job)
        else:
            first.append(job)
    return first + retry + done


class RequestLedger:
    def __init__(self, path, max_requests=64, total_seconds=900, reserve_seconds=120):
        self.path = Path(path)
        existing = read_json(self.path, {}) if self.path.is_file() else {}
        self.data = existing if isinstance(existing, dict) else {}
        self.data.setdefault("events", [])
        self.data.setdefault("request_count", 0)
        self.data.setdefault("elapsed_seconds", 0.0)
        self.max_requests = int(max_requests)
        self.started = time.monotonic()
        self.deadline = self.started + max(0.0, float(total_seconds) - float(self.data["elapsed_seconds"]))
        self.reserve_seconds = float(reserve_seconds)

    def remaining_seconds(self):
        return max(0.0, self.deadline - time.monotonic() - self.reserve_seconds)

    def can_call(self):
        return self.data["request_count"] < self.max_requests and self.remaining_seconds() > 0

    def before_call(self, job):
        if not self.can_call():
            raise TimeoutError("Global image-generation request/time budget exhausted")
        event = {"event": "call_started", "job_id": job.get("job_id"), "time": time.time(),
                 "request_index": self.data["request_count"] + 1}
        self.data["request_count"] += 1
        self.data["events"].append(event)
        self.save()
        return event

    def after_call(self, event, status, request_count_observed=None):
        event.update({"event": "call_finished", "status": status, "finished_time": time.time(),
                      "request_count_observed": request_count_observed})
        self.data["elapsed_seconds"] = float(self.data.get("elapsed_seconds", 0.0)) + max(0.0, time.time() - event["time"])
        self.save()

    def save(self):
        self.data["remaining_action_seconds"] = self.remaining_seconds()
        self.data["max_requests"] = self.max_requests
        write_json(self.path, self.data)
