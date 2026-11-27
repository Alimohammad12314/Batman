"""A stand-in for an external payment provider. Batman does not own it and cannot touch it."""
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse

DOWN = Path("/state/payments_down")
STATUS_PAGE = Path("/state/status.html")  # chaos/ingest can replace the provider's status page

app = FastAPI(title="payments (external provider)")


def check():
    if DOWN.exists():
        raise HTTPException(503, "payment processing unavailable")


@app.get("/health")
def health():
    check()
    return {"status": "ok"}


@app.post("/charge")
def charge(body: dict):
    check()
    return {"charged": True, "test": bool(body.get("test"))}


@app.get("/status", response_class=HTMLResponse)
def status():
    if STATUS_PAGE.exists():
        return STATUS_PAGE.read_text(errors="replace")
    if DOWN.exists():
        return "<h1>Payments status: major outage</h1><p>Card processing is unavailable. We are investigating.</p>"
    return "<h1>Payments status: all systems operational</h1>"
