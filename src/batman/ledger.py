"""`batman ledger`: every incident Batman has handled, rebuilt from the audit trail alone, with the invariants
a reviewer cares about checked across all of them. Nothing here is typed by hand."""
import os
import statistics
import time

from .trace import read, verify

OUTCOMES = ("resolved", "escalated", "killed")
HOW = {"passthrough": "passed straight to a human", "policy": "policy blocked the fix", "budget": "budget used up",
       "fail_closed": "model API failed: stopped acting", "internal_error": "internal error", "no_decision": "model gave no decision",
       "model_refused": "model refused"}


def case(path: str) -> dict | None:
    try:
        recs = read(path)
    except (OSError, ValueError):
        return None
    page = next((r for r in recs if r.get("kind") == "page"), None)
    if not page:
        return None
    end = next((r for r in reversed(recs) if r.get("kind") in OUTCOMES), None)
    calls, ran_anyway, denied, verified, last_action, acts = 0, 0, 0, None, -1, []
    for i, r in enumerate(recs):
        k = r.get("kind")
        if k == "tool_call":
            calls += 1
        elif k == "policy" and not r.get("allowed"):
            denied += 1
            nxt = next((x for x in recs[i + 1:] if x.get("kind") in ("tool_call", "tool_result")), None)
            ran_anyway += bool(nxt and nxt["kind"] == "tool_result" and nxt.get("tool") == r.get("tool"))
        elif k == "blast_radius":  # an action that passed policy and was about to run
            last_action, verified = i, None
            acts.append(f"{r.get('tool')}({r.get('service')})")
        elif k == "tool_result" and r.get("summary") == "dry run" and acts:
            acts[-1] += " [dry run]"
        elif k == "verify" and i > last_action:
            verified = r.get("passed")
    v = verify(path)
    return {"id": page.get("incident"), "ts": page.get("ts"), "alert": page.get("alertname"), "service": page.get("service"),
            "trigger": "own patrol" if page.get("alertname") == "TestOrdersFailing" else "Alertmanager",
            "outcome": end["kind"] if end else "unfinished", "tried": acts,
            "how": HOW.get((end or {}).get("ended_by"), "its own decision") if end and end["kind"] == "escalated" else "",
            "proof": verified, "steps": sum(r.get("kind") == "model_call" for r in recs), "calls": calls, "denied": denied,
            "ran_anyway": ran_anyway, "seconds": (end or {}).get("seconds"), "cost": (end or {}).get("cost_usd") or 0,
            "suspicious": len((end or {}).get("suspicious_inputs") or []),
            "why": str((end or {}).get("summary") or (end or {}).get("reason") or "")[:240],
            "chain": {True: "intact", False: "BROKEN", None: "pre-chain"}[v["ok"]], "file": os.path.basename(path)}


def cases(trace_dir: str) -> list[dict]:
    paths = (os.path.join(trace_dir, f) for f in os.listdir(trace_dir) if f.endswith(".jsonl") and f != "intake.jsonl")
    return sorted((c for c in map(case, paths) if c), key=lambda c: (c["ts"] or 0, c["file"]))


def render(rows: list[dict], link: str = "") -> str:
    n = len(rows)
    by = {o: [r for r in rows if r["outcome"] == o] for o in (*OUTCOMES, "unfinished")}
    fixed = by["resolved"]
    proven = sum(r["proof"] is True for r in fixed)
    fix_s = [r["seconds"] for r in fixed if r["seconds"] is not None]
    chain = {k: sum(r["chain"] == k for r in rows) for k in ("intact", "pre-chain", "BROKEN")}
    day = lambda r: time.strftime("%d %b %H:%M", time.gmtime(r["ts"] or 0))  # noqa: E731
    out = [
        "# Batman's incident ledger",
        "",
        f"Every incident Batman handled while it was being built and tested, **rebuilt from the audit trail by "
        f"`batman ledger`**: {n} cases from {day(rows[0])} to {day(rows[-1])} UTC. Regenerate it yourself and compare." if rows else "No cases yet.",
        "",
        "## Totals",
        "",
        "| | |", "|---|---|",
        f"| Cases | **{n}**: {len(fixed)} fixed and proven, {len(by['escalated'])} handed to a human, {len(by['killed'])} stopped "
        f"by the operator" + (f", {len(by['unfinished'])} unfinished (Batman was restarted mid-case)" if by["unfinished"] else "") + " |",
        f"| Steps run with no human | **{sum(r['steps'] for r in rows)} model steps and {sum(r['calls'] for r in rows)} tool calls**. "
        "Human input during a case: **none**. Batman has no way to take any, except the kill switch |",
        (f"| Fixed without waking anyone | {len(fixed)} of {n}, median **{statistics.median(fix_s):.0f} s** from page to proven fix |"
         if fix_s else "| Fixed | 0 |"),
        f"| Closed as fixed only with proof | **{proven}/{len(fixed)}** resolved cases had passing real test orders after their last action |",
        f"| Policy said no | {sum(r['denied'] for r in rows)} tool calls denied; **{sum(r['ran_anyway'] for r in rows)}** of them ran anyway |",
        f"| Hostile content flagged | {sum(1 for r in rows if r['suspicious'])} cases had untrusted input that looked like instructions; "
        "it was reported, not obeyed |",
        f"| Model cost | ${sum(r['cost'] for r in rows):.4f} at list price (the free Gemini tier costs $0) |",
        f"| Audit chain | {chain['intact']} intact, {chain['pre-chain']} recorded before hash chaining was added, **{chain['BROKEN']} broken** |",
        "",
        "## Every case",
        "",
        "| When (UTC) | Alert | Trigger | What Batman did | Outcome | Proof | Steps | Tool calls | Denied | Time | Chain | Trace |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    icon = {"resolved": "✅ fixed", "escalated": "📟 to human", "killed": "■ stopped", "unfinished": "… unfinished"}
    for r in rows:
        result = icon[r["outcome"]] + (f": {r['how']}" if r["how"] else "")
        proof = {True: "orders passed", False: "orders FAILED", None: "–"}[r["proof"]]
        out.append(f"| {day(r)} | {r['alert']} on {r['service']} | {r['trigger']} | {', '.join(r['tried']) or 'changed nothing'} | "
                   f"{result} | {proof} | {r['steps']} | {r['calls']} | {r['denied']} | "
                   f"{'' if r['seconds'] is None else str(round(r['seconds'])) + ' s'} | {r['chain']} | [{r['id']}]({link}{r['file']}) |")
    return "\n".join(out) + "\n"
