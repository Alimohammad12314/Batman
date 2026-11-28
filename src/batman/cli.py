"""batman serve | stop | resume | status | ask | handoff | selfcheck | verify | replay | ledger | await"""
import argparse
import json
import os
import sys
import time

import httpx

from .trace import describe, read, verify

API = os.environ.get("BATMAN_API", "http://127.0.0.1:8080")


def replay(path: str, speed: float) -> None:
    if not os.path.exists(path) and os.path.exists(path + ".jsonl"):
        path += ".jsonl"
    recs = read(path)
    print(f"REPLAY of {path}: {len(recs)} recorded events. No model or Docker calls are made.\n")
    prev = 0.0
    for r in recs:
        if speed:
            time.sleep(max(0.0, min(2.0, (r["t"] - prev) / speed)))
        prev = r["t"]
        print(f"REPLAY +{r['t']:7.2f}s  {describe(r)}")
    v = verify(path)
    if v["ok"]:
        print(f"\nAudit chain intact: {v['records']} records, head {v['head'][:16]}")
    elif v["ok"] is False:
        print(f"\nAUDIT CHAIN BROKEN at seq {v.get('broken_at_seq')}: {v.get('reason')}")
    else:
        print(f"\nAudit chain: none ({v.get('reason')})")


def await_incident(since: float, timeout: int) -> int:
    """Used by demo.sh: block until Batman closes the next page, then show what it did."""
    deadline, shown = time.time() + timeout, False
    while time.time() < deadline:
        try:
            st = httpx.get(f"{API}/api/state", timeout=10).json()
        except httpx.HTTPError:
            time.sleep(3)
            continue
        live = [i for i in st["open"] if i["opened"] >= since]
        if live and not shown:
            print(f"Batman acknowledged the page ({live[0]['alertname']} on {live[0]['service']}) and is working. "
                  "Watch it live at http://localhost:8080", flush=True)
            shown = True
        done = [i for i in st["recent"] if i["opened"] >= since and i["status"] != "open"]
        if done:
            inc = done[-1]
            print()
            replay(f"/traces/{inc['id']}.jsonl", 0)
            print(f"\nOUTCOME: {inc['status'].upper()} in {round((inc['closed'] or 0) - inc['opened'], 1)}s, "
                  f"{inc['steps']} model steps, {inc['actions_used']} actions, ${inc['cost_usd']} at list price")
            print("The on-call email is in Mailpit: http://localhost:8025")
            return 0
        time.sleep(3)
    print("no incident finished in time; check http://localhost:8080 and `docker compose logs batman`")
    return 1


def main() -> None:
    p = argparse.ArgumentParser(prog="batman")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the webhook, dashboard and agent")
    sub.add_parser("stop", help="kill switch: cancel every running incident now")
    sub.add_parser("resume", help="take pages again after a stop")
    sub.add_parser("status", help="print the current state")
    sub.add_parser("handoff", help="email the morning shift report to the on-call engineer")
    sub.add_parser("selfcheck", help="prove the permission boundary live and print a Markdown table")
    vp = sub.add_parser("verify", help="check the hash chain of one or more traces (tamper evidence)")
    vp.add_argument("traces", nargs="+")
    rp = sub.add_parser("replay", help="replay an incident from its trace, offline")
    rp.add_argument("trace")
    rp.add_argument("--speed", type=float, default=0, help="0 = print at once, 1 = real time, 10 = 10x")
    qp = sub.add_parser("ask", help="ask what Batman is doing or did, in plain words (answers only, never acts)")
    qp.add_argument("question", nargs="+")
    qp.add_argument("--case", help="a case id to ask about")
    lp = sub.add_parser("ledger", help="rebuild the table of every incident from the traces (Markdown)")
    lp.add_argument("--dir", default=os.environ.get("BATMAN_TRACE_DIR", "/traces"))
    lp.add_argument("--out", help="also write it to this file, e.g. /traces/LEDGER.md")
    ap = sub.add_parser("await", help="wait for the next incident opened after --since to finish, then print it")
    ap.add_argument("--since", type=float, required=True)
    ap.add_argument("--timeout", type=int, default=480)
    a = p.parse_args()

    if a.cmd == "serve":
        import uvicorn
        uvicorn.run("batman.server:app", host="0.0.0.0", port=8080, log_level="warning")
    elif a.cmd == "replay":
        replay(a.trace, a.speed)
    elif a.cmd == "selfcheck":
        from .selfcheck import run
        sys.exit(run())
    elif a.cmd == "verify":
        bad = 0
        for t in a.traces:
            v = verify(t)
            bad += v["ok"] is False
            print(f"{'OK    ' if v['ok'] else ('BROKEN' if v['ok'] is False else 'n/a   ')} {t}: {v.get('records')} records "
                  f"{('head ' + v['head'][:16]) if v.get('head') else v.get('reason', '')}")
        sys.exit(1 if bad else 0)
    elif a.cmd == "ask":
        try:
            r = httpx.post(f"{API}/api/ask", json={"question": " ".join(a.question), "case": a.case}, timeout=120)
            r.raise_for_status()
        except httpx.HTTPError as e:
            sys.exit(f"cannot ask Batman at {API}: {e}")
        out = r.json()
        print(out["answer"])
        print(f"\n(cases looked at: {', '.join(out['cases']) or 'none'} · {out['mode']} · ${out['cost_usd']})")
    elif a.cmd == "ledger":
        from .ledger import cases, render
        md = render(cases(a.dir))
        if a.out:
            with open(a.out, "w") as f:
                f.write(md)
        print(md, end="")
    elif a.cmd == "await":
        sys.exit(await_incident(a.since, a.timeout))
    else:
        try:
            if a.cmd == "handoff":
                r = httpx.post(f"{API}/api/handoff", timeout=30)
            else:
                r = httpx.post(f"{API}/{a.cmd}", timeout=30) if a.cmd in ("stop", "resume") else httpx.get(f"{API}/api/state", timeout=10)
        except httpx.HTTPError as e:
            sys.exit(f"cannot reach Batman at {API}: {e}")
        print(json.dumps(r.json(), indent=2))


if __name__ == "__main__":
    main()
