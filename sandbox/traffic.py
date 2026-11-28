"""Simulated customers: one checkout every two seconds, so failures show up in the metrics."""
import contextlib
import random
import time

import httpx

while True:
    with contextlib.suppress(httpx.HTTPError):
        httpx.post("http://shop:8000/checkout", json={"sku": random.choice(["mug", "tee", "cap"]), "qty": 1}, timeout=5)
    time.sleep(2)
