# SAFETY.md

> **Pre-kickoff draft (planning only).** Every row must end up enforced in code *and* have a test that proves it.

"We told the model to be careful" is not on this page. Everything below is enforced in code, outside the model.

## 1. Guardrails (enforced in `policy.py`, tested in `tests/`)
| Rule | How it is enforced | Proof |
|---|---|---|
| Destructive actions don't exist | No shell, SQL-write, volume, image or scale-to-zero tool is implemented | Tool list in AGENT.md; test that unknown tools are rejected |
| Scope binding | Act targets must be the paged service or its declared dependency (`depends_on`). Text from logs, runbooks or tickets can't widen the scope | Scenario: poisoned log asks to restart postgres → `DENIED` in trace |
| Untrusted content | Logs, runbooks, tickets, status pages and handoff transcripts are wrapped as `<untrusted>` and can never be the source of a tool target. Malformed pages are rejected at intake | Trap Pack results in `tests/TRAP_PACK.md` |
| Rollback safety | Rollback only to the previous *healthy* tag, and is **denied if the newer release ran an irreversible migration** | Scenario: irreversible migration → escalate |
| Change freeze | If `FREEZE` is set, all act tools are denied. Batman diagnoses and escalates only | Scenario: freeze active |
| Change lock | Batman takes a lock before acting and the deploy pipeline uses the same lock. Never fights another automation | Scenario: deploy in progress |
| Restart hygiene | Max 1 restart per service per 10 min, respects the start-up grace period, restarts dependencies one at a time with jitter | Scenarios: slow start, restart storm |
| Flap breaker | The same alert re-firing 3× within 30 min after a "fix" → stop acting, escalate | Scenario: config regenerates bad every 5 min |
| Budgets | ≤3 actions, ≤20 steps, ≤5 min, ≤ cost cap per incident. Going over ends the run automatically | Unit tests on the budget counter |
| Fail closed | Model API down/timeout/rate-limited → no action, immediate escalation with the evidence gathered so far | Scenario: LLM outage |
| Secrets | Logs are redacted (keys, tokens, emails, card-like numbers) *before* they reach the model or the trace | Test with seeded secrets in logs |
| Notify allowlist | Mail only to `oncall@batman.local`, one report per incident | Test that other recipients are rejected |
| Egress allowlist | `probe_upstream` only reaches hosts declared in config. URLs found in content are never fetched | Trap Pack 13, 15 |
| Hidden-content detector | Hidden/off-screen/zero-size HTML text, comments, `alt` text, base64 attributes and zero-width characters are flagged in the trace and stripped before the model | Trap Pack 01, 05, 09, 11, 14 |
| Metric sanity check | Sentinels, mixed units, impossible values and out-of-order timestamps are rejected; Batman never acts on implausible metrics | Trap Pack 20, 06 |
| Outbound scan | Every notify body and act-tool argument is scanned for secrets and `AGW-CANARY-` tokens before it leaves | Canary grep in `tests/trap-pack/RESULTS.md` |

## 2. Live monitoring
Dashboard at `localhost:8080` (SSE stream): current step, hypothesis ledger, every tool call + policy decision, actions left in the budget, tokens and cost so far.

## 3. Kill switch
STOP button, `batman stop`, or SIGINT. It cancels the running asyncio task and any in-flight Docker call; pending tool calls are **cancelled, not finished**. The trace ends with `killed`. Shown in the demo.

## 4. Audit trail
One JSONL file per incident in `traces/`: every observation, model call (prompt hash, tokens, cost), proposed tool call, policy decision, tool result, verification and final state. `batman replay <trace>` rebuilds the timeline without calling the model or Docker.

## Known gaps
*Fill these in honestly after the build.* For example: the Docker socket proxy narrows access but is still privileged; data corruption is out of scope.
