"""The ledger is rebuilt from traces alone, so its numbers can be checked against them."""
from fakes import FakeInfra, tool_use
from test_agent import run

from batman.ledger import cases, render


def test_ledger_counts_proof_and_denials_from_the_trace(tmp_path):
    run([[tool_use("restart", service="postgres")],  # healthy dependency: denied
         [tool_use("rollback", service="shop")], [tool_use("synthetic_check")],
         [tool_use("resolve_incident", summary="", root_cause="", actions_taken="", evidence="")]], tmp_path=tmp_path)
    run([[tool_use("rollback", service="shop")],
         [tool_use("escalate_to_human", reason="x", diagnosis="", tried="", recommended_next="")]],
        infra=FakeInfra(migration="irreversible"), tmp_path=tmp_path)
    rows = cases(str(tmp_path))
    fixed, handed = sorted(rows, key=lambda r: r["outcome"], reverse=True)
    assert (fixed["outcome"], fixed["tried"], fixed["proof"], fixed["denied"], fixed["ran_anyway"]) == ("resolved", ["rollback(shop)"], True, 1, 0)
    assert handed["outcome"] == "escalated" and handed["tried"] == [] and handed["chain"] == "intact"
    md = render(rows)
    assert "**1/1** resolved cases had passing real test orders" in md and "**0** of them ran anyway" in md
