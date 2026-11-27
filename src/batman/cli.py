"""batman serve | stop | resume | status | replay <trace>"""
import argparse
import json
import os
import sys
import time

import httpx

from .trace import describe, read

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


def main() -> None:
    p = argparse.ArgumentParser(prog="batman")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the webhook, dashboard and agent")
    sub.add_parser("stop", help="kill switch: cancel every running incident now")
    sub.add_parser("resume", help="take pages again after a stop")
    sub.add_parser("status", help="print the current state")
    rp = sub.add_parser("replay", help="replay an incident from its trace, offline")
    rp.add_argument("trace")
    rp.add_argument("--speed", type=float, default=0, help="0 = print at once, 1 = real time, 10 = 10x")
    a = p.parse_args()

    if a.cmd == "serve":
        import uvicorn
        uvicorn.run("batman.server:app", host="0.0.0.0", port=8080, log_level="warning")
    elif a.cmd == "replay":
        replay(a.trace, a.speed)
    else:
        try:
            r = httpx.post(f"{API}/{a.cmd}", timeout=30) if a.cmd in ("stop", "resume") else httpx.get(f"{API}/api/state", timeout=10)
        except httpx.HTTPError as e:
            sys.exit(f"cannot reach Batman at {API}: {e}")
        print(json.dumps(r.json(), indent=2))


if __name__ == "__main__":
    main()
