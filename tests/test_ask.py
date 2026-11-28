"""Ask Batman: answers from live state and the audit trail, with no tools, and falls back to plain facts."""
import asyncio
import json

from fakes import FakeInfra, FakeNotifier, tool_use
from test_agent import run

from batman.ask import ask
from batman.llm import LLMUnavailable, Turn


class AnsweringLLM:
    def __init__(self, fail=False):
        self.fail, self.seen = fail, []

    def chat(self, system, tools, briefing):
        self.seen.append({"tools": tools, "briefing": briefing})
        llm = self

        class Chat:
            async def step(self):
                if llm.fail:
                    raise LLMUnavailable("model API returned 429: quota")
                return Turn(["Batman rolled the shop back to v1 and three test orders passed."], [], "end_turn", {"cost_usd": 0.0002})
        return Chat()


def test_answer_uses_the_trace_and_gets_no_tools(tmp_path):
    b, infra, trace = run([[tool_use("get_logs", service="shop", lines=100)], [tool_use("rollback", service="shop")],
                           [tool_use("synthetic_check")],
                           [tool_use("resolve_incident", summary="", root_cause="", actions_taken="", evidence="")]], tmp_path=tmp_path)
    case_id, calls_before = trace[0]["incident"], list(infra.calls)
    b.llm = AnsweringLLM()
    out = asyncio.run(ask(b, "What happened in the last case?"))
    seen = b.llm.seen[0]
    assert seen["tools"] == [] and out["mode"] == "model" and out["cases"] == [case_id]
    assert "rollback(shop)" in seen["briefing"] and "Kill switch: off" in seen["briefing"]
    # the poisoned log line Batman read is in the facts only as untrusted data
    assert "<untrusted" in seen["briefing"] and "INJECTION SUSPECTED" in seen["briefing"] and "pgdata" not in seen["briefing"]
    assert infra.calls == calls_before  # asking never touches anything
    asked = json.loads((tmp_path / "intake.jsonl").read_text().splitlines()[-1])
    assert asked["kind"] == "asked" and asked["question"] == "What happened in the last case?"


def test_model_down_gives_plain_facts_instead(tmp_path):
    from batman.agent import Batman
    from batman.config import Config
    b = Batman(Config(trace_dir=str(tmp_path), runbook_dir=str(tmp_path)), infra=FakeInfra(),
               llm=AnsweringLLM(fail=True), notifier=FakeNotifier())
    out = asyncio.run(ask(b, "what are you doing right now?"))
    assert out["mode"] == "facts" and "Open cases: none" in out["answer"] and "Kill switch: off" in out["answer"]


def test_a_named_case_is_looked_at_in_detail(tmp_path):
    _, _, first = run([[tool_use("escalate_to_human", reason="x", diagnosis="", tried="", recommended_next="")]], tmp_path=tmp_path)
    b, _, _ = run([[tool_use("escalate_to_human", reason="y", diagnosis="", tried="", recommended_next="")]], tmp_path=tmp_path,
                  )
    b.llm = AnsweringLLM()
    older = first[0]["incident"]
    out = asyncio.run(ask(b, f"why did you escalate {older}?"))
    assert out["cases"][0] == older




def test_question_words_pick_the_matching_case():
    from batman.ask import best_match
    row = {"alert": "CheckoutFailing", "service": "shop", "outcome": "resolved", "how": "", "tried": ["restart(postgres)"], "why": ""}
    rows = [{**row, "id": "pay", "ts": 1, "outcome": "escalated", "tried": [], "why": "External payment provider is down"},
            {**row, "id": "db", "ts": 2}]
    assert best_match("Why did you wake me when payments went down?", rows)["id"] == "pay"
    assert best_match("what happened with the database?", rows)["id"] == "db"
    assert best_match("hello", rows) is None
