# AGENT.md

> **Pre-kickoff draft (planning only).** Update it to match the real build.

## Track
Developer Workflow (on-call first response).

## Models
| Use | Model | Why |
|---|---|---|
| Default | `claude-haiku-5-5` | Cheap enough for judges to run many incidents |
| Optional | `claude-sonnet-5-5` (set `BATMAN_MODEL`) | Harder multi-cause incidents |

One model, one hand-written tool-use loop on the Anthropic Python SDK. No agent framework, so every line can be read and explained.

## Stack
| Layer | Choice |
|---|---|
| Agent + dashboard | Python 3.12, `anthropic`, `fastapi` + `uvicorn` (webhook, SSE stream, STOP), `docker` SDK |
| Sandbox app ("the shop") | Python FastAPI + Postgres 16, exposes `/health`, `/checkout`, Prometheus `/metrics` |
| Paging path | Prometheus → Alertmanager → webhook `POST /page` on Batman (standard Alertmanager JSON) |
| On-call "phone" | Mailpit (local SMTP + web UI). The only allowed recipient is `oncall@batman.local` |
| Packaging | One `docker compose` project, multi-arch images (amd64 + arm64) |
| Dev tools | `uv`, `gitleaks`, OBS for the demo |
| AI dev tools | *Decide what to list here; the rules ask builders to name what they used* |

## Loop: think → plan → act → verify
1. **Page in.** The Alertmanager webhook opens an incident. Its scope (service, alert, time) comes only from this trusted trigger.
2. **ACK.** Batman acknowledges within seconds, so the human isn't woken while it works.
3. **Observe.** Read-only tools: health, logs (deduped, redacted, truncated), stats, deploy history, config diff, dependency graph, runbook.
4. **Hypothesize.** Writes 1–3 ranked hypotheses to the hypothesis ledger, each with evidence for and against.
5. **Test.** Picks the cheapest check that tells the hypotheses apart (for example, "is the upstream reachable?") *before* acting.
6. **Plan + policy.** Proposes the least invasive fix. The policy engine allows it, denies it, or ends the incident.
7. **Act.** One reversible action. A blast-radius preview is logged first.
8. **Verify.** A synthetic user transaction (place a test order), not just `/health`, three times over 30s.
9. **Resolve or escalate.** Healthy → resolve + report. Not healthy → next hypothesis if the budget allows, otherwise escalate with the full ledger.

## Tools
| Tool | Tier |
|---|---|
| `get_health`, `get_logs`, `get_stats`, `list_deploys`, `diff_config`, `get_dependencies`, `read_runbook`, `probe_upstream`, `synthetic_check` | read |
| `restart`, `revert_config`, `rollback`, `clear_cache` | act (reversible, policy-gated) |
| `escalate_to_human`, `write_report`, `notify` | report |

Not built on purpose: shell exec, SQL writes, volume deletion, image deletion, scaling to zero. See [SAFETY.md](SAFETY.md).

## Permissions
Batman reaches Docker through a socket proxy that exposes only container list/inspect/logs/restart for containers labeled `batman.managed=true`. The agent code checks the same allowlist again.
