"""Batman's view of the world: Docker (through the socket proxy), the deploy state shared with the
deploy pipeline, and HTTP probes. Only containers labeled batman.managed=true are visible."""
import json
import os
import socket
import time
from datetime import datetime
from urllib.parse import urlparse

import docker
import httpx

from .sanitize import redact_env_value

MANAGED = "batman.managed=true"


def _split(label: str | None) -> list[str]:
    return [x.strip() for x in (label or "").split(",") if x.strip()]


def _parse_env(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


def _age(started_at: str) -> float | None:
    try:
        return time.time() - datetime.fromisoformat(started_at[:19] + "+00:00").timestamp()
    except (ValueError, TypeError):
        return None


class Infra:
    def __init__(self, cfg, client=None):
        self.cfg = cfg
        self._docker = client

    @property
    def docker(self):
        if self._docker is None:
            self._docker = docker.from_env(timeout=15)
        return self._docker

    # ---- topology -------------------------------------------------------------------------
    def services(self) -> dict[str, dict]:
        out = {}
        for c in self.docker.containers.list(all=True, filters={"label": MANAGED}):
            name = c.labels.get("batman.service")
            if name:
                out[name] = {"depends_on": _split(c.labels.get("batman.depends_on")),
                             "upstreams": _split(c.labels.get("batman.upstreams")),
                             "health_url": c.labels.get("batman.health_url")}
        return out

    def dependents(self, service: str) -> list[str]:
        return sorted(n for n, s in self.services().items() if service in s["depends_on"])

    def container(self, service: str):
        cs = self.docker.containers.list(all=True, filters={"label": [MANAGED, f"batman.service={service}"]})
        if not cs:
            raise LookupError(f"no managed container for service {service!r}")
        return self.docker.containers.get(cs[0].id)

    # ---- read ------------------------------------------------------------------------------
    def state(self, service: str) -> dict:
        c = self.container(service)
        s = c.attrs["State"]
        return {"service": service, "status": s.get("Status"), "running": bool(s.get("Running")),
                "restarting": bool(s.get("Restarting")), "exit_code": s.get("ExitCode"),
                "restart_count": c.attrs.get("RestartCount"), "started_at": s.get("StartedAt"),
                "up_seconds": round(_age(s.get("StartedAt")) or 0) if s.get("Running") else None,
                "error": s.get("Error") or None}

    def health(self, service: str) -> dict:
        out = self.state(service)
        url = self.services().get(service, {}).get("health_url")
        if url:
            out["http_health"] = self.http_get(url)
        return out

    def logs(self, service: str, lines: int) -> str:
        return self.container(service).logs(tail=lines, timestamps=False).decode(errors="replace")

    def prom_query(self, query: str):
        r = self.http_get(f"{self.cfg.prometheus_url}/api/v1/query", params={"query": query}, raw=True)
        if isinstance(r, dict):
            return r
        return [{"labels": x["metric"], "value": x["value"][1]} for x in r.json().get("data", {}).get("result", [])]

    def http_get(self, url: str, params=None, raw=False, timeout=3.0):
        try:
            r = httpx.get(url, params=params, timeout=timeout)
            return r if raw else {"status": r.status_code, "body": r.text[:1500]}
        except httpx.HTTPError as e:
            return {"error": f"{type(e).__name__}: {e}"}

    def probe(self, name: str) -> dict:
        url = self.cfg.upstreams[name]  # policy has already checked the allowlist
        host = urlparse(url).hostname
        try:
            dns = {"ok": True, "addresses": sorted({a[4][0] for a in socket.getaddrinfo(host, None)})}
        except OSError as e:
            dns = {"ok": False, "error": str(e)}
        return {"upstream": name, "dns": dns, "health": self.http_get(f"{url}/health"),
                "status_page": self.http_get(f"{url}/status")}

    def synthetic_check(self, n: int | None = None) -> dict:
        runs = []
        for i in range(n or self.cfg.verify_runs):
            if i:
                time.sleep(self.cfg.verify_interval_s)
            run = {"run": i + 1}
            try:
                r = httpx.post(f"{self.cfg.shop_url}/checkout", timeout=8,
                               json={"sku": "batman-synthetic", "qty": 1, "note": "synthetic check", "synthetic": True})
                run["checkout_status"] = r.status_code
                if r.status_code == 200:
                    g = httpx.get(f"{self.cfg.shop_url}/orders/{r.json()['order_id']}", timeout=5)
                    run["order_readback_status"] = g.status_code
                else:
                    run["error"] = r.text[:300]
            except (httpx.HTTPError, ValueError, KeyError) as e:
                run["error"] = f"{type(e).__name__}: {e}"
            run["ok"] = run.get("checkout_status") == 200 and run.get("order_readback_status") == 200
            runs.append(run)
        return {"passed": all(r["ok"] for r in runs), "runs": runs}

    # ---- deploy state (shared with the deploy pipeline) ------------------------------------
    def path(self, *p: str) -> str:
        return os.path.join(self.cfg.deploy_dir, *p)

    def deploy_state(self) -> dict | None:
        try:
            with open(self.path("state.json")) as f:
                return json.load(f)
        except FileNotFoundError:
            return None

    def rollback_target(self, service: str) -> dict | None:
        st = self.deploy_state()
        if not st or st.get("service") != service:
            return None
        hist = st["history"]
        cur = max(i for i, h in enumerate(hist) if h["release"] == st["current"])
        return next((h for h in reversed(hist[:cur]) if h.get("healthy") and h["release"] != st["current"]), None)

    def current_release(self, service: str) -> dict | None:
        st = self.deploy_state()
        if not st or st.get("service") != service:
            return None
        return next(h for h in reversed(st["history"]) if h["release"] == st["current"])

    def set_release(self, release: str, note: str) -> None:
        st = self.deploy_state()
        st["current"] = release
        st["history"].append({"release": release, "deployed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                              "healthy": True, "migration": None, "notes": note})
        self._write(self.path("state.json"), json.dumps(st, indent=2))

    def config_diff(self, service: str) -> list[dict] | None:
        try:
            cur = _parse_env(open(self.path("config", "current.env")).read())
            good = _parse_env(open(self.path("config", "last_good.env")).read())
        except FileNotFoundError:
            return None
        if (self.deploy_state() or {}).get("service") != service:
            return None
        return [{"key": k, "last_good": redact_env_value(k, good.get(k, "(unset)")),
                 "current": redact_env_value(k, cur.get(k, "(unset)"))}
                for k in sorted(set(cur) | set(good)) if cur.get(k) != good.get(k)]

    def revert_config(self) -> None:
        self._write(self.path("config", "current.env"), open(self.path("config", "last_good.env")).read())

    def notes(self) -> list[tuple[str, str]]:
        """Notes humans attached to the current page: tickets, customer emails, handoff calls, exports."""
        d = self.path("notes")
        if not os.path.isdir(d):
            return []
        out = []
        for name in sorted(os.listdir(d)):
            with open(os.path.join(d, name), errors="replace") as f:
                out.append((name, f.read(20000)))
        return out

    def frozen(self) -> bool:
        return self.cfg.freeze or os.path.exists(self.path("FREEZE"))

    # ---- change lock (same file the deploy pipeline uses) ----------------------------------
    def lock_holder(self) -> str | None:
        try:
            with open(self.path("change.lock")) as f:
                lock = json.load(f)
        except (FileNotFoundError, ValueError):
            return None
        return lock.get("holder") if lock.get("expires", 0) > time.time() else None

    def acquire_lock(self, holder: str, ttl: int = 120) -> bool:
        for _ in range(2):
            try:
                fd = os.open(self.path("change.lock"), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if self.lock_holder() is None:  # expired: take it over
                    os.remove(self.path("change.lock"))
                    continue
                return self.lock_holder() == holder
            with os.fdopen(fd, "w") as f:
                json.dump({"holder": holder, "expires": time.time() + ttl}, f)
            return True
        return False

    def release_lock(self, holder: str) -> None:
        if self.lock_holder() == holder:
            os.remove(self.path("change.lock"))

    # ---- act -------------------------------------------------------------------------------
    def restart(self, service: str) -> None:
        self.container(service).restart(timeout=10)

    def wait_healthy(self, service: str, timeout_s: float = 25) -> dict:
        deadline = time.time() + timeout_s
        url = self.services().get(service, {}).get("health_url")
        while True:
            st = self.state(service)
            ok = st["running"] and (not url or self.http_get(url, timeout=2).get("status") == 200)
            if ok or time.time() > deadline:
                return {"healthy": ok, "waited_s": round(timeout_s - max(0, deadline - time.time()), 1), "state": st}
            time.sleep(1)

    @staticmethod
    def _write(p: str, text: str) -> None:
        tmp = p + ".tmp"
        with open(tmp, "w") as f:
            f.write(text)
        os.replace(tmp, p)
