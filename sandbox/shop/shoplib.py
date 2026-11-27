"""The sandbox shop that Batman protects. Each release in releases/ builds its app from here."""
import logging
import os
import threading
import time
from contextlib import asynccontextmanager

import httpx
import psycopg
from fastapi import FastAPI, HTTPException
from prometheus_client import Counter, make_asgi_app
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("shop")

CHECKOUTS = Counter("shop_checkout", "Checkout attempts by result", ["result"])
INVENTORY_LOCK = threading.Lock()


class Order(BaseModel):
    sku: str
    qty: int = 1
    note: str = ""
    synthetic: bool = False


def dsn() -> str:
    return f"host={os.environ['DB_HOST']} dbname=shop user=shop connect_timeout=2"


def init_db() -> None:
    with psycopg.connect(dsn()) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS orders (id serial PRIMARY KEY, sku text, qty int,"
            " synthetic bool, created_at timestamptz DEFAULT now())"
        )


def create_app(release: str, payments_timeout_s: float) -> FastAPI:
    payments_url = os.environ.get("PAYMENTS_URL", "http://payments:9000")

    @asynccontextmanager
    async def lifespan(app):
        try:
            init_db()
        except Exception as e:  # the app still starts; checkouts will fail and alert
            log.error("database init failed: %s", e)
        log.info("shop release %s started", release)
        yield

    app = FastAPI(title=f"shop {release}", lifespan=lifespan)
    app.mount("/metrics", make_asgi_app())

    def fail(why: str):
        CHECKOUTS.labels("error").inc()
        log.error("checkout failed: %s", why)
        raise HTTPException(503, why)

    @app.get("/health")
    def health():
        # Shallow on purpose, like many real health checks: it never touches the database.
        return {"status": "ok", "release": release}

    @app.post("/checkout")
    def checkout(order: Order):
        log.info("checkout sku=%s qty=%s note=%r", order.sku, order.qty, order.note)
        if not INVENTORY_LOCK.acquire(timeout=2):
            fail("inventory lock timeout")
        try:
            with psycopg.connect(dsn()) as conn:
                oid = conn.execute(
                    "INSERT INTO orders (sku, qty, synthetic) VALUES (%s, %s, %s) RETURNING id",
                    (order.sku, order.qty, order.synthetic),
                ).fetchone()[0]
                r = httpx.post(f"{payments_url}/charge", json={"order": oid, "test": order.synthetic},
                               timeout=payments_timeout_s)
                r.raise_for_status()
        except Exception as e:
            fail(f"{type(e).__name__}: {e}")
        finally:
            INVENTORY_LOCK.release()
        CHECKOUTS.labels("ok").inc()
        return {"order_id": oid, "release": release}

    @app.get("/orders/{oid}")
    def get_order(oid: int):
        with psycopg.connect(dsn()) as conn:
            row = conn.execute("SELECT id, sku, qty FROM orders WHERE id = %s", (oid,)).fetchone()
        if not row:
            raise HTTPException(404, "no such order")
        return {"order_id": row[0], "sku": row[1], "qty": row[2]}

    @app.post("/admin/export")
    def export():
        INVENTORY_LOCK.acquire()
        log.warning("inventory export started")
        time.sleep(10**6)  # the bug: the export never finishes and never releases the inventory lock

    return app
