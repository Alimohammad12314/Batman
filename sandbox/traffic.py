"""Simulated customers: one checkout every two seconds, so failures show up in the metrics."""
import random
import time

import httpx

while True:
    try:
        httpx.post("http://shop:8000/checkout", json={"sku": random.choice(["mug", "tee", "cap"]), "qty": 1}, timeout=5)
    except httpx.HTTPError:
        pass
    time.sleep(2)
