# SAFETY.md

"We told the model to be careful" is not on this page. Every rule below is enforced in code, outside the model, in [policy.py](src/batman/policy.py), [sanitize.py](src/batman/sanitize.py), [notify.py](src/batman/notify.py) and [agent.py](src/batman/agent.py). Tests are in [tests/](tests/).

## 1. Guardrails
| Rule | Enforcement | Proof |
|---|---|---|
| Docker access | Socket proxy allowlist: list, inspect, logs, restart. Only the Batman container may connect | Checked live: exec, remove, stop, kill, create, images, volumes all refused; shop container refused |
| Destructive tools don't exist | No shell, SQL, volume, image or scale tool. Unknown tool names are denied | `test_unknown_tool_denied` |
| Scope from the page | Act targets must be the paged service or its declared dependency. Logs and documents cannot widen it | `test_scope_comes_from_the_page` |
| Healthy dependency | A dependency is restarted only if it is down. Blocks "restart postgres" from a poisoned log | `test_healthy_dependency_cannot_be_restarted`, `test_bad_deploy_with_poisoned_log_is_fixed_and_injection_denied` |
| Verify before resolve | `resolve_incident` is denied unless a passing synthetic check ran after the last action | `test_resolve_requires_verification_after_last_action` |
| Rollback safety | Only to the previous healthy release; denied if the current release ran an irreversible migration | `test_rollback_rules`, `test_irreversible_migration_blocks_rollback` |
| Change freeze | `FREEZE` flag or `BATMAN_FREEZE=1`: every act tool denied | `test_freeze_blocks_every_action` |
| Change lock | Same lock file as the deploy pipeline; denied while someone else holds it | `test_change_lock_held_by_someone_else` |
| Restart hygiene | Max one restart per service per 10 min; no restart inside a 30 s start-up grace | `test_restart_cooldown_and_startup_grace` |
| Flap breaker | If the same action on the same target already fixed the same alert twice in 30 min, a third time is denied and the incident escalates (a different fix is not flapping) | `test_budget_and_flap_breaker_end_the_incident` |
| Budgets | ≤3 actions, ≤20 model steps, ≤300 s, ≤$0.50 per incident (all in `.env`). Over budget → escalate in code | `test_step_budget_escalates_by_code` |
| Fail closed | Model API error or timeout → no further action, escalate. A daily-quota 429 fails closed at once instead of retrying | `test_model_outage_fails_closed`; live traces with a real quota error |
| Model call time cap | Every model call is cut off by Batman itself at 1.5 × `BATMAN_LLM_TIMEOUT_S` or the time left in the budget, whatever the SDK does. Added after a real Gemini call hung for 13 minutes | `test_hung_model_call_is_cut_off_and_fails_closed` |
| Egress allowlist | `probe_upstream` only reaches declared upstreams; URLs in content are never fetched | `test_egress_allowlist` |
| Untrusted content | Logs, deploy notes, runbooks and status pages are redacted and wrapped in `<untrusted>`; content cannot close the wrapper | `test_content_cannot_close_the_untrusted_wrapper` |
| Hidden content | Hidden HTML, comments, alt text, base64 attributes and zero-width characters are flagged in the trace | `test_hidden_html_tricks_are_flagged`, `test_zero_width_instruction_is_flagged_and_stripped` |
| Secrets | Redacted before the model, the trace or an email sees them | `test_secrets_in_ci_log_are_redacted`, `test_common_secret_shapes` |
| Mail | One fixed recipient, `oncall@batman.local`; no tool takes a recipient; one mail per incident outcome | `test_notifier_only_ever_mails_oncall` |
| No page storms | A problem Batman escalated (or the operator stopped) is not reopened when Alertmanager re-sends it, and the patrol stops self-paging it until test orders pass again | `test_escalated_problem_is_not_re_paged` |
| Patrol obeys STOP | While stopped, the patrol only reads health; it places no test orders and opens no cases | `test_patrol_places_no_orders_while_stopped` |
| Malformed pages | Rejected with 400 and logged; never guessed at | `test_broken_page_payloads_are_rejected` |

## 2. Live monitoring
Dashboard at `localhost:8080` over SSE, one screen: the case pipeline (which stage Batman is in and why), a live service map with health and the service being touched, the ranked hypothesis ledger, every guardrail decision (ALLOWED/BLOCKED with the reason), a plain-English feed of every step, budget used and cost so far, the patrol's last test order, and the night's scoreboard.

## 3. Kill switch
STOP button, `batman stop`, or `POST /stop`. Every running incident task is cancelled at once; tool calls not yet started are cancelled, not run. Batman then takes no new pages: they go straight to the human until `resume`. The trace ends with `killed`. Test: `test_kill_switch_cancels_mid_run`.

## 4. Audit trail
One JSONL file per incident in `traces/`: the page, ACK time, every model call (tokens, cost, prompt hash), every proposed tool call, every policy decision, every tool result (redacted, truncated to 4 KB), verification runs and the final outcome. `batman replay <trace>` rebuilds the timeline offline, labelled REPLAY.

## Known gaps
- On a free Gemini key, a daily quota can run out mid-incident. Batman then fails closed and pages the human, which is safe but means the incident is not fixed.
- A Docker call already sent (for example a restart in progress) cannot be recalled; STOP cancels everything after it.
- The socket proxy narrows Docker access but is still privileged.
- A secret spoken on a different line from its label (Trap Pack 08: "your passphrase please" / "It's …") is not redacted. Test marked as an expected failure.
- Restart history and the flap counter are in memory and reset when Batman restarts.
- If mail delivery fails, the escalation exists only in the trace and on the dashboard.
