"""The audit trail: one JSONL file per incident, written as things happen, and the live event
bus that feeds the dashboard. `batman replay` reads these files back."""
import asyncio
import hashlib
import json
import os
import time

GENESIS = "0" * 64


def digest(rec: dict) -> str:
    body = {k: v for k, v in rec.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _last_hash(path: str) -> str:
    try:
        with open(path, "rb") as f:
            lines = f.read().splitlines()
        return json.loads(lines[-1]).get("hash", GENESIS) if lines else GENESIS
    except (FileNotFoundError, ValueError, IndexError):
        return GENESIS


def verify(path: str) -> dict:
    """Recompute the hash chain. Any edited, deleted, inserted or reordered line breaks it."""
    prev, n = GENESIS, 0
    for n, rec in enumerate(read(path), 1):
        if "hash" not in rec:
            return {"ok": None, "records": n, "reason": "recorded before hash chaining was added"}
        if rec.get("prev") != prev or digest(rec) != rec["hash"]:
            return {"ok": False, "records": n, "broken_at_seq": rec.get("seq"), "reason": "chain broken: this line or one before it was changed"}
        prev = rec["hash"]
    return {"ok": True, "records": n, "head": prev}


class Bus:
    def __init__(self):
        self._subs: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        q = asyncio.Queue(maxsize=1000)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    def publish(self, rec: dict) -> None:
        for q in list(self._subs):
            if q.full():
                q.get_nowait()  # a slow browser loses old events rather than blocking the agent
            q.put_nowait(rec)


class Trace:
    def __init__(self, trace_dir: str, name: str, bus: Bus | None = None):
        os.makedirs(trace_dir, exist_ok=True)
        self.path = os.path.join(trace_dir, f"{name}.jsonl")
        self.name = name
        self.bus = bus
        self.seq = 0
        self.t0 = time.time()
        self.prev = _last_hash(self.path)

    def emit(self, kind: str, **data) -> dict:
        self.seq += 1
        rec = json.loads(json.dumps({"ts": round(time.time(), 3), "t": round(time.time() - self.t0, 2), "seq": self.seq,
                                     "incident": self.name, "kind": kind, **data}, default=str))
        rec["prev"] = self.prev
        rec["hash"] = self.prev = digest(rec)
        with open(self.path, "a") as f:
            f.write(json.dumps(rec) + "\n")
        if self.bus:
            self.bus.publish(rec)
        return rec


def read(path: str) -> list[dict]:
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def describe(rec: dict) -> str:
    k = rec["kind"]
    if k == "page":
        return f"PAGE {rec.get('alertname')} for {rec.get('service')}: {rec.get('summary', '')}"
    if k == "ack":
        return f"ACK in {rec.get('ack_ms')} ms, scope={rec.get('scope')}"
    if k == "model_call":
        return (f"model step {rec.get('step')}: {rec.get('stop_reason')}, {rec.get('input_tokens')}+{rec.get('output_tokens')} tokens, "
                f"total ${rec.get('total_cost_usd'):.4f}")
    if k == "thought":
        return f"thinks: {rec.get('text', '')[:200]}"
    if k == "tool_call":
        return f"wants {rec.get('tool')}({json.dumps(rec.get('args'))})"
    if k == "policy":
        verdict = "ALLOWED" if rec.get("allowed") else f"DENIED [{rec.get('rule')}]"
        return f"policy {verdict}: {rec.get('tool')} {rec.get('reason', '') if not rec.get('allowed') else ''}".rstrip()
    if k == "tool_result":
        flags = " INJECTION SUSPECTED" if rec.get("injection_suspected") else ""
        hidden = f" hidden={rec['hidden']}" if rec.get("hidden") else ""
        return f"{rec.get('tool')} -> {rec.get('summary', '')}{flags}{hidden}"
    if k == "hypotheses":
        return "hypotheses: " + "; ".join(f"[{h.get('confidence')}] {h.get('cause')}" for h in rec.get("items", []))
    if k == "blast_radius":
        return f"blast radius of {rec.get('tool')}({rec.get('service')}): dependents={rec.get('dependents')}"
    if k in ("resolved", "escalated", "killed"):
        return f"{k.upper()}: {rec.get('summary') or rec.get('reason', '')}"
    return f"{k}: " + json.dumps({x: y for x, y in rec.items() if x not in ('ts', 't', 'seq', 'incident', 'kind', 'prev', 'hash')}, default=str)[:300]
