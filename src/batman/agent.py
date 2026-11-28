"""Batman, the orchestrator: takes pages, opens one Responder per incident, owns the kill switch, runs the
patrol, and writes the morning handoff. The incident loop itself is in responder.py."""
import asyncio
import hashlib
import json
import os
import time
from collections import deque

from .infra import Infra
from .llm import LLM
from .notify import Notifier
from .patrol import Patrol
from .responder import Incident, Responder
from .trace import Bus, Trace
from .trust import track_record


class Batman:
    def __init__(self, cfg, infra: Infra | None = None, llm: LLM | None = None, notifier: Notifier | None = None):
        self.cfg = cfg
        self.bus = Bus()
        self.infra = infra or Infra(cfg)
        self.llm = llm or LLM(cfg)
        self.notifier = notifier or Notifier(cfg)
        self.intake = Trace(cfg.trace_dir, "intake", self.bus)
        self.open: dict[str, Incident] = {}  # by service
        self.tasks: dict[str, asyncio.Task] = {}
        self.responders: dict[str, Responder] = {}
        self.with_human: set[tuple[str, str]] = set()  # alerts Batman escalated; not reopened until they clear
        self.history: deque[Incident] = deque(maxlen=200)
        self.last_restart: dict[str, float] = {}
        self.started = time.time()
        self.track = track_record(cfg.trace_dir)
        self.patrol = Patrol(self)
        # The kill switch survives a restart: it is a file, and only resume() removes it.
        self.stop_file = os.path.join(cfg.trace_dir, "STOPPED")
        self.stopped, self.stopped_by, self.stop_t0 = os.path.exists(self.stop_file), None, None
        if self.stopped:
            self.stopped_by = self.stop_info().get("by", "STOPPED file")
            self.intake.emit("started_stopped", by=self.stopped_by, note="kill switch still on from before the restart")

    # ---- pages ---------------------------------------------------------------------------------
    async def page(self, alert: dict) -> dict:
        """Handle one firing alert from Alertmanager. Returns immediately: this is the ACK."""
        t0 = time.time()
        labels = alert.get("labels", {})
        service, alertname = labels.get("service", ""), labels.get("alertname", "unknown")
        summary = str(alert.get("annotations", {}).get("summary", ""))[:300]
        fp = alert.get("fingerprint") or hashlib.sha256(json.dumps(labels, sort_keys=True).encode()).hexdigest()[:16]
        self.intake.emit("page_in", service=service, alertname=alertname, fingerprint=fp)

        key = (fp, str(alert.get("startsAt", "")))
        if key in self.with_human:  # Alertmanager re-sends a firing alert; the human already has this one
            self.intake.emit("already_with_human", service=service, alertname=alertname, fingerprint=fp)
            return {"status": "already_with_human"}
        if service in self.open:
            inc = self.open[service]
            inc.duplicates += 1
            self.responders[inc.id].trace.emit("duplicate_page", alertname=alertname, fingerprint=fp)
            return {"status": "attached", "incident": inc.id}

        inc = Incident(id=f"{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}-{service or 'unknown'}-{os.urandom(2).hex()}",
                       service=service, alertname=alertname, summary=summary, starts_at=str(alert.get("startsAt", "")), fingerprint=fp)
        trace = Trace(self.cfg.trace_dir, inc.id, self.bus)
        trace.emit("page", service=service, alertname=alertname, summary=summary, starts_at=inc.starts_at, fingerprint=fp)

        services, docker_error = {}, None
        try:
            services = await asyncio.to_thread(self.infra.services)
        except Exception as e:
            docker_error = f"{type(e).__name__}: {str(e)[:200]}"
            trace.emit("error", error=f"cannot list services: {docker_error}")
        inc.known_services = set(services)

        if self.stopped or service not in services:
            if self.stopped:
                reason = "Batman is stopped (kill switch), so this page goes straight to you."
            elif docker_error:
                reason = f"Batman cannot see the services right now ({docker_error}), so it touched nothing."
            else:
                reason = f"{service or 'this alert'!r} is not a service Batman manages, so it touched nothing."
            inc.status, inc.closed = "escalated", time.time()
            trace.emit("escalated", reason=reason, ended_by="passthrough", seconds=0, steps=0, actions_used=0, cost_usd=0)
            self.history.append(inc)
            await self.notify(trace, f"{inc.id}:escalated", f"[PAGE] {alertname} on {service or 'unknown'}", reason)
            return {"status": "passed_to_human", "incident": inc.id}

        inc.scope = {service, *services[service]["depends_on"]}
        self.open[service] = inc
        trace.emit("ack", ack_ms=round((time.time() - t0) * 1000), scope=sorted(inc.scope),
                   note="page acknowledged by Batman; the human is not woken unless Batman escalates")
        self.responders[inc.id] = Responder(self, inc, trace)
        self.tasks[inc.id] = asyncio.create_task(self.responders[inc.id].handle())
        return {"status": "acknowledged", "incident": inc.id}

    def closed(self, inc: Incident) -> None:
        if inc.status in ("escalated", "killed"):  # a human owns it now: no re-paging the same failure
            self.with_human.add((inc.fingerprint, inc.starts_at))
            self.patrol.state["with_human"] = True
        if inc.status == "resolved":
            self.patrol.fixed(inc)
        self.open.pop(inc.service, None)
        self.tasks.pop(inc.id, None)
        self.responders.pop(inc.id, None)
        self.history.append(inc)

    def prior_fixes(self, service: str, alertname: str, action: str) -> int:
        """How often this exact action already 'fixed' this alert recently. Different fixes are not flapping."""
        since = time.time() - self.cfg.flap_window_s
        return sum(1 for i in self.history if i.service == service and i.alertname == alertname and i.status == "resolved"
                   and (i.closed or 0) > since and any(t.startswith(action) for t in i.tried))

    async def notify(self, trace: Trace, key: str, subject: str, body: str) -> None:
        try:
            res = await asyncio.to_thread(self.notifier.send, key, subject, body)
            trace.emit("notify", subject=subject, **res)
        except Exception as e:
            trace.emit("notify_failed", subject=subject, error=repr(e))

    # ---- kill switch ---------------------------------------------------------------------------
    async def stop(self, by: str = "dashboard or API") -> dict:
        """One action stops everything: every running case is cancelled mid-step, queued tool calls never start,
        no new pages are taken and the patrol places no test orders. It holds across restarts until resume()."""
        self.stopped, self.stopped_by, self.stop_t0 = True, by, time.perf_counter()
        Infra._write(self.stop_file, json.dumps({"by": by, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}))
        responders, tasks = list(self.responders.values()), list(self.tasks.values())
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        ms = round((time.perf_counter() - self.stop_t0) * 1000)
        cases = [{"incident": r.inc.id, "interrupted": r.killed.get("interrupted"), "not_run": r.killed.get("not_run"),
                  "finished_on_stop": r.killed.get("finished_on_stop")} for r in responders if r.killed]
        self.intake.emit("stopped", by=by, cancelled=len(tasks), stop_ms=ms, cases=cases)
        return {"stopped": True, "by": by, "cancelled": len(tasks), "stop_ms": ms, "cases": cases}

    def resume(self) -> dict:
        self.stopped, self.stopped_by, self.stop_t0 = False, None, None
        if os.path.exists(self.stop_file):
            os.remove(self.stop_file)
        self.intake.emit("resumed")
        return {"stopped": False}

    def stop_info(self) -> dict:
        try:
            with open(self.stop_file) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    # ---- shift report --------------------------------------------------------------------------
    def shift(self) -> dict:
        h = list(self.history)
        resolved = [i for i in h if i.status == "resolved"]
        ttr = sorted(i.closed - i.opened for i in resolved if i.closed)
        return {"since": self.started, "cases": len(h) + len(self.open), "fixed_alone": len(resolved),
                "humans_woken": sum(1 for i in h if i.status == "escalated"), "stopped_by_operator": sum(1 for i in h if i.status == "killed"),
                "median_fix_s": round(ttr[len(ttr) // 2], 1) if ttr else None, "cost_usd": round(sum(i.cost_usd for i in h), 4)}

    async def handoff(self) -> dict:
        """The morning handoff: one email that tells the human what happened on the night shift."""
        s = self.shift()
        hours = round((time.time() - s["since"]) / 3600, 1)
        lines = [f"Batman's shift report: {hours} h on watch.", "",
                 f"Cases: {s['cases']} | fixed alone, nobody woken: {s['fixed_alone']} | humans woken: {s['humans_woken']} | "
                 f"stopped by operator: {s['stopped_by_operator']}",
                 f"Median time to a verified fix: {s['median_fix_s'] or '-'} s | model cost: ${s['cost_usd']}", ""]
        for i in self.history:
            lines.append(f"- {time.strftime('%H:%M', time.gmtime(i.opened))} UTC {i.alertname} on {i.service}: {i.status.upper()}"
                         + (f" ({', '.join(i.tried)})" if i.tried else "") + f" -> traces/{i.id}.jsonl")
        if self.patrol.state.get("holding"):
            hd = self.patrol.state["holding"]
            lines += ["", f"Last fix is holding: {hd['orders_ok']} real test orders have passed since it."]
        lines += ["", f"Dashboard: {self.cfg.dashboard_url}"]
        res = await asyncio.to_thread(self.notifier.send, f"handoff:{len(self.history)}:{int(time.time() // 60)}",
                                      f"[Batman] Morning handoff: {s['fixed_alone']} fixed, {s['humans_woken']} needed you", "\n".join(lines))
        self.intake.emit("handoff", **res)
        return {**res, "shift": s}

    def snapshot(self) -> dict:
        traces = sorted((f[:-6] for f in os.listdir(self.cfg.trace_dir) if f.endswith(".jsonl") and f != "intake.jsonl"),
                        reverse=True)[:50] if os.path.isdir(self.cfg.trace_dir) else []
        return {"kind": "snapshot", "stopped": self.stopped, "stop": self.stop_info() if self.stopped else None,
                "model": f"{self.cfg.provider}/{self.cfg.model}", "dry_run": self.cfg.dry_run,
                "open": [i.view() for i in self.open.values()], "recent": [i.view() for i in list(self.history)[-20:]],
                "traces": traces, "patrol": self.patrol.view(), "shift": self.shift(), "track": self.track,
                "trust": {"min_attempts": self.cfg.trust_min_attempts, "min_rate": self.cfg.trust_min_rate},
                "budget": {"actions": self.cfg.max_actions, "steps": self.cfg.max_steps,
                           "seconds": self.cfg.max_seconds, "cost_usd": self.cfg.max_cost_usd}}
