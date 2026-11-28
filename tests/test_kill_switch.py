"""The kill switch: one action stops everything mid-run, queued tool calls never start, and it holds across restarts."""
import asyncio
import json
import time

from fakes import FakeInfra, FakeNotifier, ScriptedLLM, tool_use

from batman.agent import Batman
from batman.config import Config

ALERT = {"status": "firing", "labels": {"alertname": "ShopDown", "service": "shop"},
         "annotations": {"summary": "shop down"}, "startsAt": "2026-11-28T03:00:00Z", "fingerprint": "abc"}


class SlowInfra(FakeInfra):
    def logs(self, s, n):
        time.sleep(0.5)
        return super().logs(s, n)

    def restart(self, s):
        time.sleep(0.3)
        super().restart(s)


def batman(tmp_path, steps, infra=None):
    return Batman(Config(trace_dir=str(tmp_path), runbook_dir=str(tmp_path), verify_interval_s=0), infra=infra or SlowInfra(),
                  llm=ScriptedLLM(steps), notifier=FakeNotifier())


def stop_after(b, seconds):
    async def go():
        res = await b.page(ALERT)
        await asyncio.sleep(seconds)
        return res, await b.stop()
    return asyncio.run(go())


def last(tmp_path, inc_id):
    return json.loads((tmp_path / f"{inc_id}.jsonl").read_text().splitlines()[-1])


def test_queued_tool_calls_never_start(tmp_path):
    b = batman(tmp_path, [[tool_use("get_logs", service="shop", lines=100), tool_use("rollback", service="shop")]])
    res, out = stop_after(b, 0.1)
    killed = last(tmp_path, res["incident"])
    assert killed["kind"] == "killed" and killed["interrupted"] == "get_logs(shop, 100)"
    assert killed["not_run"] == ["rollback(shop)"] and b.infra.calls == []  # the rollback the model asked for never ran
    assert out["cancelled"] == 1 and out["cases"][0]["not_run"] == ["rollback(shop)"] and out["stop_ms"] < 400


def test_docker_change_already_sent_finishes_and_nothing_after_it_runs(tmp_path):
    b = batman(tmp_path, [[tool_use("rollback", service="shop"), tool_use("synthetic_check")]])
    res, out = stop_after(b, 0.1)  # STOP lands while Docker is restarting the shop
    killed = last(tmp_path, res["incident"])
    assert killed["finished_on_stop"] == "rollback(shop) to v1" and killed["not_run"] == ["synthetic_check()"]
    assert killed["done_before_stop"] == ["rollback(shop) to v1"]
    assert b.infra.calls == [("set_release", "v1"), ("restart", "shop")]  # one unit: release written and restarted onto
    assert b.infra.lock_holder() is None and not getattr(b.infra, "orders", 0)  # lock released, no test order placed


def test_stop_while_waiting_for_health_says_the_fix_was_already_done(tmp_path):
    class SlowToHeal(FakeInfra):
        def check_healthy(self, s):
            return {"healthy": False, "state": self.state(s)}
    b = batman(tmp_path, [[tool_use("rollback", service="shop")]], infra=SlowToHeal())
    res, _ = stop_after(b, 0.3)
    killed = last(tmp_path, res["incident"])
    assert killed["done_before_stop"] == ["rollback(shop) to v1"] and killed["interrupted"].startswith("waiting for shop to report healthy")


def test_kill_switch_holds_across_a_restart_until_resume(tmp_path):
    b = batman(tmp_path, [])
    asyncio.run(b.stop())
    again = batman(tmp_path, [])  # Batman's container restarts
    assert again.stopped and again.snapshot()["stop"]["by"] == "dashboard or API"
    assert asyncio.run(again.page(ALERT))["status"] == "passed_to_human"
    again.resume()
    assert not batman(tmp_path, []).stopped


def test_stop_file_on_the_host_stops_batman(tmp_path):
    b = batman(tmp_path, [], infra=FakeInfra())
    (tmp_path / "STOPPED").write_text("")
    asyncio.run(b.patrol.once(0))
    assert b.stopped and b.stopped_by == "STOPPED file" and b.patrol.state["last_order"] is None
