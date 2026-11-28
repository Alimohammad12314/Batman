"""HTTP surface: the Alertmanager webhook, the live dashboard (SSE) and the kill switch."""
import asyncio
import json
import os
import re
from contextlib import asynccontextmanager
from importlib.resources import files

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from .agent import Batman
from .ask import MAX_QUESTION, ask
from .config import Config
from .trace import read, verify

MAX_PAGE_BYTES = 256 * 1024
batman: Batman | None = None


@asynccontextmanager
async def lifespan(app):
    global batman
    batman = Batman(Config.from_env())
    patrol = asyncio.create_task(batman.patrol.run())
    yield
    patrol.cancel()
    await batman.stop()


app = FastAPI(title="Batman", lifespan=lifespan)


def parse_page(body: bytes) -> list[dict]:
    """Validate an Alertmanager webhook payload. Anything malformed is rejected, never guessed at."""
    if len(body) > MAX_PAGE_BYTES:
        raise ValueError("payload too large")
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError(f"not valid JSON: {e}") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("alerts"), list):
        raise ValueError("expected an Alertmanager payload with an 'alerts' list")
    alerts = []
    for i, a in enumerate(payload["alerts"]):
        labels = a.get("labels") if isinstance(a, dict) else None
        if not isinstance(labels, dict) or not isinstance(labels.get("alertname"), str):
            raise ValueError(f"alert {i} has no labels.alertname")
        if not all(isinstance(v, str) for v in labels.values()):
            raise ValueError(f"alert {i} has non-string labels")
        if a.get("status", "firing") == "firing":
            alerts.append(a)
    return alerts


@app.post("/page")
async def page(request: Request):
    body = await request.body()
    try:
        alerts = parse_page(body)
    except ValueError as e:
        batman.intake.emit("page_rejected", error=str(e), bytes=len(body))
        raise HTTPException(400, f"rejected: {e}")
    return {"ack": True, "results": [await batman.page(a) for a in alerts]}


@app.post("/stop")
async def stop():
    return await batman.stop()


@app.post("/resume")
async def resume():
    return batman.resume()


@app.post("/api/handoff")
async def handoff():
    return await batman.handoff()


@app.post("/api/ask")
async def ask_batman(request: Request):
    """Ask what Batman is doing or did. Answers only: no tool, action or setting can be reached from here."""
    try:
        body = json.loads(await request.body() or b"{}")
    except ValueError:
        raise HTTPException(400, "send JSON: {\"question\": \"...\"}")
    q, case = body.get("question") if isinstance(body, dict) else None, body.get("case") if isinstance(body, dict) else None
    if not isinstance(q, str) or not q.strip() or len(q) > MAX_QUESTION:
        raise HTTPException(400, f"question must be 1-{MAX_QUESTION} characters")
    if case is not None and not (isinstance(case, str) and re.fullmatch(r"[\w-]+", case)):
        raise HTTPException(400, "bad case id")
    return await ask(batman, q, case)


@app.get("/api/state")
async def state():
    return batman.snapshot()


def trace_path(name: str) -> str:
    if not re.fullmatch(r"[\w-]+", name):  # no slashes or dots: a name can never leave the trace directory
        raise HTTPException(400, "bad trace name")
    p = os.path.join(batman.cfg.trace_dir, f"{name}.jsonl")
    if not os.path.exists(p):
        raise HTTPException(404, "no such trace")
    return p


@app.get("/api/traces/{name}")
async def get_trace(name: str):
    return JSONResponse(read(trace_path(name)))


@app.get("/api/traces/{name}/verify")
async def verify_trace(name: str):
    return verify(trace_path(name))


@app.get("/events")
async def events(request: Request):
    q = batman.bus.subscribe()

    async def stream():
        try:
            yield f"data: {json.dumps(batman.snapshot(), default=str)}\n\n"
            while not await request.is_disconnected():
                try:
                    rec = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {json.dumps(rec, default=str)}\n\n"
                except TimeoutError:
                    yield f"data: {json.dumps(batman.snapshot(), default=str)}\n\n"
        finally:
            batman.bus.unsubscribe(q)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.get("/", response_class=HTMLResponse)
async def dashboard():
    return files("batman").joinpath("static/index.html").read_text()
