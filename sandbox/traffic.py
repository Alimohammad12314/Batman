"""Simulated customers: one checkout every two seconds, so failures show up in the metrics.
They also show what they see at http://localhost:8001: every recent checkout, green or red.
This page is for people; Batman has no tool that reads it."""
import collections
import contextlib
import json
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

SHOP, PROMETHEUS = "http://shop:8000", "http://prometheus:9090"
RECENT = collections.deque(maxlen=30)
PAGE = (Path(__file__).parent / "customers.html").read_bytes()


def attempt(client: httpx.Client) -> dict:
    """One customer checkout, as the customer experiences it."""
    sku, t0 = random.choice(["mug", "tee", "cap"]), time.time()
    try:
        r = client.post(f"{SHOP}/checkout", json={"sku": sku, "qty": 1}, timeout=5)
        ok = r.status_code == 200
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        what = f"order #{body['order_id']}" if ok else f"failed: {str(body.get('detail') or r.text)[:80]}"
    except (httpx.HTTPError, ValueError, KeyError) as e:
        ok, what = False, {"ConnectError": "shop not answering", "ReadTimeout": "no answer in 5 s"}.get(type(e).__name__, type(e).__name__)
    return {"t": round(t0, 1), "sku": sku, "ok": ok, "what": what, "ms": round((time.time() - t0) * 1000)}


def alarms() -> list[dict]:
    """Monitoring's alarms, live: Prometheus's own alerts page loads once and doesn't refresh itself."""
    try:
        groups = httpx.get(f"{PROMETHEUS}/api/v1/rules", params={"type": "alert"}, timeout=2).json()["data"]["groups"]
        return [{"name": r["name"], "state": r["state"]} for g in groups for r in g["rules"]]
    except (httpx.HTTPError, ValueError, KeyError):
        return []


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/recent":
            body, kind = json.dumps(list(RECENT)).encode(), "application/json"
        elif self.path == "/alarms":
            body, kind = json.dumps(alarms()).encode(), "application/json"
        else:
            body, kind = PAGE, "text/html"
        self.send_response(200)
        self.send_header("content-type", kind)
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # keep the container log quiet
        pass


if __name__ == "__main__":
    threading.Thread(target=ThreadingHTTPServer(("0.0.0.0", 8001), Page).serve_forever, daemon=True).start()
    with httpx.Client() as client:
        while True:
            with contextlib.suppress(Exception):
                RECENT.append(attempt(client))
            time.sleep(2)
