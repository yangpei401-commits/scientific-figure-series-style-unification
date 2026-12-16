"""Checkpoint native Harness image-tool calls into the shared request/time ledger."""
import argparse
import json
from pathlib import Path

from model_workflow import RequestLedger


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("begin", "finish", "status"))
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--job-id", default="native-image-call")
    parser.add_argument("--request-index", type=int)
    parser.add_argument("--status", dest="call_status", default="completed")
    parser.add_argument("--observed-requests", type=int)
    parser.add_argument("--max-requests", type=int, default=64)
    parser.add_argument("--total-seconds", type=float, default=900)
    parser.add_argument("--reserve-seconds", type=float, default=120)
    args = parser.parse_args(argv)
    ledger = RequestLedger(args.ledger, args.max_requests, args.total_seconds, args.reserve_seconds)
    if args.action == "begin":
        event = ledger.before_call({"job_id": args.job_id})
    elif args.action == "finish":
        candidates = [event for event in ledger.data["events"]
                      if event.get("event") == "call_started" and
                      (args.request_index is None or event.get("request_index") == args.request_index)]
        if not candidates:
            raise SystemExit("No matching pending ledger event")
        event = candidates[-1]
        ledger.after_call(event, args.call_status, args.observed_requests)
    else:
        event = None
        ledger.save()
    print(json.dumps({"event": event, "request_count": ledger.data["request_count"],
                      "elapsed_seconds": ledger.data["elapsed_seconds"],
                      "remaining_action_seconds": ledger.remaining_seconds(),
                      "started_wall_time": ledger.data["started_wall_time"]}))


if __name__ == "__main__":
    main()
