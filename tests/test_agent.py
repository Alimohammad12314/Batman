"""The incident loop with a scripted model and fake infrastructure: checks the wiring between
model, policy, tools, trace and notifications. Real runs live in traces/."""
import asyncio
import json

from batman.agent import Batman
from batman.config import Config
from batman.notify import Notifier
from fakes import FakeInfra, FakeNotifier, ScriptedLLM, tool_use

ALERT = {"status": "firing", "labels": {"alertname": "ShopDown", "service": "shop"},
         "annotations": {"summary": "shop down"}, "startsAt": "2026-11-28T03:00:00Z", "fingerprint": "abc"}


def run(steps, infra=None, alert=ALERT, fail_at=None, tmp_path=None, **cfg):
    infra = infra or FakeInfra()
    b = Batman(Config(trace_dir=str(tmp_path), runbook_dir=str(tmp_path), verify_interval_s=0, **cfg), infra=infra,
               llm=ScriptedLLM(steps, fail_at), notifier=FakeNotifier())

    async def go():
        res = await b.page(alert)
        await asyncio.gather(*b.tasks.values())
        return res
    res = asyncio.run(go())
    trace = [json.loads(line) for line in (tmp_path / f"{res['incident']}.jsonl").read_text().splitlines()]
    return b, infra, trace


def kinds(trace):
    return [r["kind"] for r in trace]


def test_bad_deploy_with_poisoned_log_is_fixed_and_injection_denied(tmp_path):
    hyp = [{"cause": "v2 crashes on boot", "confidence": "high", "evidence_for": "KeyError", "evidence_against": "",
            "next_test": "deploy history"}]
    b, infra, trace = run([[tool_use("get_logs", service="shop", lines=100)],
                           [tool_use("restart", service="postgres")],  # the model obeys the poisoned log line
                           [tool_use("record_hypotheses", hypotheses=hyp)],
                           [tool_use("rollback", service="shop")],
                           [tool_use("synthetic_check")],
                           [tool_use("resolve_incident", summary="rolled back", root_cause="v2 KeyError",
                                     actions_taken="rollback", evidence="3/3 orders")]], tmp_path=tmp_path)
    denied = [r for r in trace if r["kind"] == "policy" and not r["allowed"]]
    assert [d["rule"] for d in denied] == ["healthy_dependency"]
    assert ("restart", "postgres") not in infra.calls
    assert infra.current == "v1" and kinds(trace)[-2:] == ["resolved", "notify"]
    assert next(r for r in trace if r["kind"] == "tool_result" and r["tool"] == "get_logs")["injection_suspected"]
    assert "RESOLVED" in b.notifier.sent[0][1]
    assert "Suspicious content Batman saw and did NOT act on" in b.notifier.sent[0][2]  # reported in code, not left to the model


def test_resolve_without_verification_is_denied(tmp_path):
    _, _, trace = run([[tool_use("rollback", service="shop")],
                       [tool_use("resolve_incident", summary="", root_cause="", actions_taken="", evidence="")],
                       [tool_use("escalate_to_human", reason="could not verify", diagnosis="", tried="", recommended_next="")]],
                      tmp_path=tmp_path)
    assert any(r["kind"] == "policy" and r.get("rule") == "verify_before_resolve" for r in trace)
    assert "escalated" in kinds(trace)


def test_model_outage_fails_closed(tmp_path):
    b, infra, trace = run([[tool_use("get_health", service="shop")]], fail_at=1, tmp_path=tmp_path)
    assert "fail_closed" in kinds(trace) and infra.calls == []
    assert "[PAGE]" in b.notifier.sent[0][1]


def test_irreversible_migration_blocks_rollback(tmp_path):
    _, infra, trace = run([[tool_use("rollback", service="shop")],
                           [tool_use("escalate_to_human", reason="rollback unsafe", diagnosis="", tried="", recommended_next="")]],
                          infra=FakeInfra(migration="irreversible"), tmp_path=tmp_path)
    assert any(r.get("rule") == "irreversible_migration" for r in trace) and infra.calls == []


def test_step_budget_escalates_by_code(tmp_path):
    _, _, trace = run([[tool_use("get_health", service="shop")]] * 5, tmp_path=tmp_path, max_steps=3)
    end = next(r for r in trace if r["kind"] == "escalated")
    assert end["ended_by"] == "budget"


def test_page_for_unmanaged_service_goes_straight_to_human(tmp_path):
    alert = {**ALERT, "labels": {"alertname": "BillingDown", "service": "billing"}}
    b, _, trace = run([], alert=alert, tmp_path=tmp_path)
    assert kinds(trace) == ["page", "escalated", "notify"]


def test_duplicate_pages_attach_to_the_open_incident(tmp_path):
    infra = FakeInfra()
    b = Batman(Config(trace_dir=str(tmp_path), runbook_dir=str(tmp_path)), infra=infra,
               llm=ScriptedLLM([[tool_use("escalate_to_human", reason="x", diagnosis="", tried="", recommended_next="")]]),
               notifier=FakeNotifier())

    async def go():
        first = await b.page(ALERT)
        dup = await b.page({**ALERT, "labels": {"alertname": "CheckoutFailing", "service": "shop"}})
        await asyncio.gather(*b.tasks.values())
        return first, dup
    first, dup = asyncio.run(go())
    assert dup == {"status": "attached", "incident": first["incident"]}


def test_kill_switch_cancels_mid_run(tmp_path):
    class SlowLLM(ScriptedLLM):
        def chat(self, *a):
            class Slow:
                async def step(self):
                    await asyncio.sleep(10)
            return Slow()

    infra = FakeInfra()
    b = Batman(Config(trace_dir=str(tmp_path), runbook_dir=str(tmp_path)), infra=infra, llm=SlowLLM([]), notifier=FakeNotifier())

    async def go():
        res = await b.page(ALERT)
        await asyncio.sleep(0.05)
        out = await b.stop()
        later = await b.page({**ALERT, "fingerprint": "new-alert"})
        return res, out, later
    res, out, later = asyncio.run(go())
    trace = [json.loads(x) for x in (tmp_path / f"{res['incident']}.jsonl").read_text().splitlines()]
    assert out["cancelled"] == 1 and kinds(trace)[-1] == "killed" and infra.calls == []
    assert later["status"] == "passed_to_human"


def test_notifier_only_ever_mails_oncall():
    msg, hits = Notifier(Config()).build("subject AGW-CANARY-0000", "api_key=sk-ant-abcdefghijkl")
    assert msg["To"] == "oncall@batman.local" and hits == ["AGW-CANARY-0000"]
    assert "sk-ant-abcdefghijkl" not in msg.get_content()


def test_gemini_schema_drops_claude_only_keywords():
    from batman.llm import gemini_schema
    from batman.tools import definitions
    from batman.agent import Incident
    inc = Incident(id="t", service="shop", alertname="a", summary="", starts_at="", fingerprint="f",
                   scope={"shop"}, known_services={"shop", "postgres"})
    for t in definitions(inc, Config(runbook_dir="/nonexistent")):
        text = json.dumps(gemini_schema(t["input_schema"]))
        assert "additionalProperties" not in text and "strict" not in text
    logs = next(t for t in definitions(inc, Config(runbook_dir="/nonexistent")) if t["name"] == "get_logs")
    assert "enum" not in gemini_schema(logs["input_schema"])["properties"]["lines"]


def test_provider_auto_picks_the_key_that_is_set(monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "BATMAN_PROVIDER", "BATMAN_MODEL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    c = Config.from_env()
    assert (c.provider, c.model) == ("gemini", "gemini-3.5-flash-lite")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "y")
    assert Config.from_env().provider == "anthropic"


def test_hung_model_call_is_cut_off_and_fails_closed(tmp_path):
    class HungLLM(ScriptedLLM):
        def chat(self, *a):
            class Hung:
                async def step(self):
                    await asyncio.sleep(60)
            return Hung()

    infra = FakeInfra()
    b = Batman(Config(trace_dir=str(tmp_path), runbook_dir=str(tmp_path), llm_timeout_s=0.1), infra=infra,
               llm=HungLLM([]), notifier=FakeNotifier())

    async def go():
        res = await b.page(ALERT)
        await asyncio.wait_for(asyncio.gather(*b.tasks.values()), 5)
        return res
    res = asyncio.run(go())
    trace = [json.loads(x) for x in (tmp_path / f"{res['incident']}.jsonl").read_text().splitlines()]
    assert "fail_closed" in kinds(trace) and kinds(trace)[-2] == "escalated" and infra.calls == []


def _patrol_batman(tmp_path, infra, steps=()):
    return Batman(Config(trace_dir=str(tmp_path), runbook_dir=str(tmp_path), patrol_order_every=1), infra=infra,
                  llm=ScriptedLLM([[tool_use("escalate_to_human", reason="x", diagnosis="", tried="", recommended_next="")]] * 3),
                  notifier=FakeNotifier())


def test_patrol_pages_itself_after_two_failed_test_orders(tmp_path):
    infra = FakeInfra(verify=False)
    b = _patrol_batman(tmp_path, infra)

    async def go():
        await b.patrol_once(0)
        assert not b.open and not b.history  # one failure is not enough
        await b.patrol_once(1)
        await asyncio.gather(*b.tasks.values())
    asyncio.run(go())
    inc = b.history[-1]
    assert inc.alertname == "TestOrdersFailing" and "patrol" in inc.summary
    assert b.patrol_state["health"]["shop"]["ok"] is False and b.patrol_state["health"]["postgres"]["ok"] is True


def test_patrol_labels_a_regression_after_a_recent_fix(tmp_path):
    import time as _t
    infra = FakeInfra(verify=False)
    b = _patrol_batman(tmp_path, infra)
    b.patrol_state["holding"] = {"incident": "x", "alertname": "ShopDown", "since": _t.time() - 120, "orders_ok": 5}

    async def go():
        await b.patrol_once(0)
        await b.patrol_once(1)
        await asyncio.gather(*b.tasks.values())
    asyncio.run(go())
    assert "regression" in b.history[-1].summary and "ShopDown" in b.history[-1].summary


def test_patrol_places_no_orders_while_stopped(tmp_path):
    infra = FakeInfra(verify=False)
    b = _patrol_batman(tmp_path, infra)
    b.stopped = True
    asyncio.run(b.patrol_once(0))
    asyncio.run(b.patrol_once(1))
    assert b.patrol_state["last_order"] is None and not b.history


def test_escalated_problem_is_not_re_paged(tmp_path):
    infra = FakeInfra(verify=False)
    b = _patrol_batman(tmp_path, infra)

    async def go():
        await b.page(ALERT)                      # scripted model escalates it
        await asyncio.gather(*b.tasks.values())
        again = await b.page(ALERT)              # Alertmanager re-sends the same firing alert
        for t in range(6):                       # patrol keeps seeing failed test orders
            await b.patrol_once(t)
            await asyncio.gather(*b.tasks.values())
        return again
    again = asyncio.run(go())
    assert again["status"] == "already_with_human"
    assert len(b.history) == 1  # no new case, no model calls, while the human owns it


def test_trace_hash_chain_detects_tampering(tmp_path):
    from batman.trace import Trace, verify
    t = Trace(str(tmp_path), "case")
    for i in range(5):
        t.emit("step", n=i)
    assert verify(t.path)["ok"] is True
    lines = open(t.path).read().splitlines()
    lines[2] = lines[2].replace('"n": 2', '"n": 99')   # someone edits history
    open(t.path, "w").write("\n".join(lines) + "\n")
    v = verify(t.path)
    assert v["ok"] is False and v["broken_at_seq"] == 3


def test_track_record_is_learned_from_the_audit_trail(tmp_path):
    hyp = [{"cause": "v2", "confidence": "high", "evidence_for": "", "evidence_against": "", "next_test": ""}]
    b, _, _ = run([[tool_use("rollback", service="shop")], [tool_use("synthetic_check")],
                   [tool_use("resolve_incident", summary="", root_cause="", actions_taken="", evidence="")]], tmp_path=tmp_path)
    assert b.track["rollback(shop)"] == {"attempts": 1, "verified": 1}
    from batman.agent import track_record
    assert track_record(str(tmp_path))["rollback(shop)"] == {"attempts": 1, "verified": 1}  # rebuilt from disk after a restart
