"""The customers' view records each checkout the way a customer experiences it."""
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent.parent / "sandbox"))
import traffic  # noqa: E402


def answer(handler):
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return traffic.attempt(client)


def test_each_checkout_as_the_customer_sees_it():
    assert answer(lambda req: httpx.Response(200, json={"order_id": 7}))["what"] == "order #7"
    failed = answer(lambda req: httpx.Response(503, json={"detail": "inventory lock timeout"}))
    assert not failed["ok"] and failed["what"] == "failed: inventory lock timeout"

    def down(req):
        raise httpx.ConnectError("refused")
    gone = answer(down)
    assert not gone["ok"] and gone["what"] == "shop not answering"


def test_alarm_states_come_from_prometheus(monkeypatch):
    rules = {"data": {"groups": [{"rules": [{"name": "ShopDown", "state": "inactive"}, {"name": "CheckoutFailing", "state": "firing"}]}]}}
    monkeypatch.setattr(traffic.httpx, "get", lambda *a, **kw: httpx.Response(200, json=rules))
    assert traffic.alarms() == [{"name": "ShopDown", "state": "inactive"}, {"name": "CheckoutFailing", "state": "firing"}]

    def down(*a, **kw):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(traffic.httpx, "get", down)
    assert traffic.alarms() == []
