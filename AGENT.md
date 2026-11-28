# AGENT.md

## Track
Developer Workflow: on-call first response.

## Models
| Use | Model | Why |
|---|---|---|
| Default with a Gemini key | `gemini-3.5-flash-lite` (Google, Interactions API, `store=False`) | Free tier: judges can run it at no cost |
| Default with an Anthropic key | `claude-haiku-5-5` | Cheap paid option |
| Optional | `gemini-3.6-flash`, `gemini-3.8-flash`, `claude-sonnet-5-5` via `BATMAN_MODEL` | |

## Stack
| Layer | Choice |
|---|---|
| Agent | Python 3.12: an orchestrator ([agent.py](src/batman/agent.py)) that runs one hand-written tool-use loop per case ([responder.py](src/batman/responder.py)) over a provider-neutral chat ([llm.py](src/batman/llm.py)): `google-genai` 3.x or `anthropic` 2.x |
| Web | FastAPI + uvicorn: Alertmanager webhook `POST /page`, SSE dashboard, `POST /stop`, `POST /api/ask` (Ask Batman: one model call with no tools, over live state and traces) |
| Docker | `docker` SDK through `wollomatic/socket-proxy` (per-endpoint regex allowlist) |
| Sandbox | FastAPI shop + Postgres 16, a mock payment provider, simulated traffic ([sandbox/](sandbox/)) |
| Paging | Prometheus 3.8 alert rules → Alertmanager 0.28 → webhook |
| On-call "phone" | Mailpit |
| Quality | `ruff` lint and `pytest` (52 tests) in GitHub Actions, which also rebuilds the incident ledger from the committed traces and fails if it differs |
| AI dev tools | Claude Code (planning, writing and testing the code with the builder) |

No agent framework. The loop is hand-written because the policy engine must judge every proposed call before it runs, the kill switch must be able to cancel between any two steps, and budgets are counted per step.

## Loop
0. **Patrol** ([patrol.py](src/batman/patrol.py); no model, no cost): every 10 s Batman reads the health of each service and the upstream; every 30 s it places one real test order. Two failed orders in a row with no open case and Batman pages itself (`TestOrdersFailing`). After a fix it counts passing orders to show the fix holds; a failure within 10 min of a fix is labelled a regression.
1. **Page.** The Alertmanager webhook (or the patrol) opens a case. The webhook is validated ([server.py](src/batman/server.py)); malformed payloads get a 400. The incident's scope (the paged service plus its declared dependencies) comes only from this trusted page and the compose labels.
2. **ACK** in milliseconds. Duplicate pages for the same service attach to the open incident.
3. **Observe** with read-only tools.
4. **Hypothesize** with `record_hypotheses`: 1–3 ranked causes with evidence for and against, shown live on the dashboard.
5. **Test** the cheapest discriminating check before acting.
6. **Policy** ([policy.py](src/batman/policy.py)) allows or denies each proposed call.
7. **Act**: one reversible action under the shared change lock, after logging its blast radius.
8. **Verify** with `synthetic_check`: 3 real test orders, each read back from the database.
9. **Resolve** (only allowed after a passing check) or **escalate**. Budgets, model failure and some policy denials end the incident in code, not by the model's choice.

## Tools ([tools.py](src/batman/tools.py))
| Tool | Tier |
|---|---|
| `get_health`, `get_logs`, `get_stats`, `list_deploys`, `diff_config`, `get_dependencies`, `read_runbook`, `probe_upstream`, `synthetic_check` | read |
| `record_hypotheses` | think (writes the ledger) |
| `restart`, `revert_config`, `rollback` | act (reversible, policy-gated, change lock) |
| `resolve_incident`, `escalate_to_human` | report (ends the incident) |

Service and upstream names are enums built from the Docker labels and config, so the model cannot name a target that doesn't exist. There is no shell, SQL, volume, image or scale tool, and no tool takes an email recipient.

## Permissions
| Component | Can | Cannot |
|---|---|---|
| Batman | GET version, container list, inspect, logs; POST `containers/{id}/restart` (nothing else: the proxy returns 403, checked live); read/write the shared deploy state; HTTP to the shop, Prometheus and declared upstreams; SMTP to Mailpit | exec, create, remove, stop, kill, images, volumes, networks. No other container may connect to the proxy |
| Chaos (test harness) | full Docker socket | is not part of Batman and is never started by `up` |
