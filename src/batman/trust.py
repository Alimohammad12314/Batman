"""Earned autonomy, computed from the audit trail: for each action, how many times Batman ran it and how many
of those runs were followed by passing test orders before the next action or the end of the case.
The policy engine stops trusting an action whose record drops below the configured rate."""
import json
import os
from pathlib import Path


def track_record(trace_dir: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not os.path.isdir(trace_dir):
        return out
    for f in os.listdir(trace_dir):
        if f.endswith(".jsonl") and f != "intake.jsonl":
            learn(out, os.path.join(trace_dir, f))
    return out


def learn(track: dict, path: str) -> None:
    """Add one trace's actions to the record."""
    try:
        recs = [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]
    except (OSError, ValueError):
        return
    pending = None
    for r in recs:
        if r.get("kind") == "blast_radius":
            pending = f"{r['tool']}({r['service']})"
            track.setdefault(pending, {"attempts": 0, "verified": 0})["attempts"] += 1
        elif r.get("kind") == "tool_result" and pending and r.get("summary") == "dry run":
            track[pending]["attempts"] -= 1  # a dry run is not an attempt
            pending = None
        elif r.get("kind") == "verify" and r.get("passed") and pending:
            track[pending]["verified"] += 1
            pending = None
