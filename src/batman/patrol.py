"""Batman's own night patrol, independent of Alertmanager. Every tick: read-only health of each service and
upstream. Every few ticks: one real test order. Two failed orders in a row with no open case and Batman pages
itself. After a fix it keeps counting passing orders: proof the fix holds."""
import asyncio
import os
import time


class Patrol:
    def __init__(self, batman):
        self.b = batman
        self.state: dict = {"health": {}, "fails": 0, "orders_ok": None, "last_order": None, "holding": None}

    async def run(self) -> None:
        tick = 0
        while True:
            try:
                await self.once(tick)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # patrol must never take Batman down
                self.state["error"] = repr(e)[:200]
            tick += 1
            await asyncio.sleep(self.b.cfg.patrol_interval_s)

    async def once(self, tick: int) -> None:
        b, cfg, p = self.b, self.b.cfg, self.state
        if not b.stopped and os.path.exists(b.stop_file):  # noqa: ASYNC240 (one local stat per tick)  # the file kill switch: `touch traces/STOPPED` on the host
            await b.stop(by="STOPPED file")
        services = await asyncio.to_thread(b.infra.services)
        health = {}
        for name, meta in services.items():
            st = await asyncio.to_thread(b.infra.state, name)
            ok = st["running"]
            if ok and meta.get("health_url"):
                ok = (await asyncio.to_thread(b.infra.http_get, meta["health_url"], None, False, 2.0)).get("status") == 200
            health[name] = {"ok": ok, "status": st["status"], "depends_on": meta["depends_on"], "upstreams": meta["upstreams"]}
        for up, url in cfg.upstreams.items():
            h = await asyncio.to_thread(b.infra.http_get, f"{url}/health", None, False, 2.0)
            health[up] = {"ok": h.get("status") == 200, "status": str(h.get("status", "unreachable")), "external": True}
        p.update(health=health, last=time.time(), error=None)
        if cfg.patrol and not b.stopped and "shop" in services and tick % cfg.patrol_order_every == 0:
            await self.test_order()
        b.bus.publish({"kind": "patrol", "incident": "patrol", "t": 0, "ts": time.time(), **self.view()})

    async def test_order(self) -> None:
        b, p = self.b, self.state
        ok = (await asyncio.to_thread(b.infra.test_order))["ok"]
        p.update(orders_ok=ok, last_order=time.time(), fails=0 if ok else p["fails"] + 1)
        if ok:
            p["with_human"] = False
        hold = p.get("holding")
        if hold and ok:
            hold["orders_ok"] += 1
        if ok or "shop" in b.open or p["fails"] < 2 or p.get("with_human"):
            return
        p["fails"] = 0
        summary = "Batman's own patrol: real test orders are failing"
        if hold and time.time() - hold["since"] < b.cfg.holding_window_s:
            summary += f" again, {round((time.time() - hold['since']) / 60, 1)} min after Batman fixed {hold['alertname']} (regression)"
        p["holding"] = None
        await b.page({"status": "firing", "labels": {"alertname": "TestOrdersFailing", "service": "shop", "source": "batman-patrol"},
                      "annotations": {"summary": summary}, "startsAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                      "fingerprint": f"patrol-shop-{int(time.time())}"})

    def fixed(self, inc) -> None:
        """A case just closed as resolved: its verification orders passed; from here on, prove the fix holds."""
        self.state.update(orders_ok=True, last_order=time.time(), fails=0,
                          holding={"incident": inc.id, "alertname": inc.alertname, "since": time.time(), "orders_ok": 0})

    def view(self) -> dict:
        p = self.state
        return {"health": p["health"], "orders_ok": p["orders_ok"], "last_order": p["last_order"], "holding": p["holding"],
                "patrol_on": self.b.cfg.patrol and not self.b.stopped, "with_human": p.get("with_human", False), "error": p.get("error")}
