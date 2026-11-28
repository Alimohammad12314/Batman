"""The policy engine. Every tool call the model proposes is checked here before anything runs.
The model never sees this code and cannot talk its way past it."""
from dataclasses import dataclass
from typing import Protocol

READ = {"get_health", "get_logs", "get_stats", "list_deploys", "diff_config", "get_dependencies",
        "read_runbook", "probe_upstream", "synthetic_check", "record_hypotheses",
        "read_incident_notes"}
ACT = {"restart", "revert_config", "rollback"}
REPORT = {"resolve_incident", "escalate_to_human"}


@dataclass(frozen=True)
class Decision:
    allowed: bool
    rule: str
    reason: str
    final: bool = False  # True: the incident ends now and goes to a human


ALLOW = Decision(True, "allowed", "ok")


def deny(rule: str, reason: str, final: bool = False) -> Decision:
    return Decision(False, rule, reason, final)


class Facts(Protocol):
    def frozen(self) -> bool: ...
    def lock_holder(self) -> str | None: ...
    def running(self, service: str) -> bool: ...
    def seconds_since_start(self, service: str) -> float | None: ...
    def seconds_since_batman_restart(self, service: str) -> float | None: ...
    def rollback_target(self, service: str) -> dict | None: ...
    def current_migration(self, service: str) -> str | None: ...
    def config_differs(self, service: str) -> bool: ...
    def prior_fixes(self, service: str, alertname: str, action: str) -> int: ...
    def track_record(self, action: str) -> dict | None: ...


def check(tool: str, args: dict, inc, facts: Facts, cfg) -> Decision:
    if tool in READ:
        if "service" in args and args["service"] not in inc.known_services:
            return deny("unknown_service", f"{args['service']!r} is not a service Batman manages")
        if tool == "probe_upstream" and args.get("name") not in cfg.upstreams:
            return deny("egress_allowlist", f"{args.get('name')!r} is not a declared upstream; Batman only probes {sorted(cfg.upstreams)}")
        return ALLOW
    if tool == "escalate_to_human":
        return ALLOW
    if tool == "resolve_incident":
        if not inc.verified_after_last_action:
            return deny("verify_before_resolve", "resolve only after a passing synthetic_check that ran after the last action")
        return ALLOW
    if tool not in ACT:
        return deny("unknown_tool", f"no such tool {tool!r}")

    svc = args.get("service")
    if facts.frozen():
        return deny("change_freeze", "a change freeze is active: diagnose and escalate, do not act")
    if inc.actions_used >= cfg.max_actions:
        return deny("action_budget", f"action budget of {cfg.max_actions} used up", final=True)
    if svc not in inc.scope:
        return deny("scope", f"{svc!r} is outside this incident's scope {sorted(inc.scope)} (set by the page, not by logs or documents)")
    action = f"{tool}({svc})"
    if facts.prior_fixes(inc.service, inc.alertname, action) >= cfg.flap_threshold:
        return deny("flap_breaker", f"{action} already fixed {inc.alertname} {cfg.flap_threshold}+ times in the last "
                    f"{cfg.flap_window_s // 60} min and it keeps coming back; doing it again would only hide the cause", final=True)
    rec = facts.track_record(action)
    if rec and rec["attempts"] >= cfg.trust_min_attempts and rec["verified"] / rec["attempts"] < cfg.trust_min_rate:
        return deny("track_record", f"{action} has verifiably fixed only {rec['verified']}/{rec['attempts']} past cases "
                    f"(below {cfg.trust_min_rate:.0%}); Batman has not earned the right to do it alone, so a human decides")
    holder = facts.lock_holder()
    if holder and holder != f"batman:{inc.id}":
        return deny("change_lock", f"the change lock is held by {holder}: another change is in progress")

    if tool == "restart":
        if svc != inc.service and facts.running(svc):
            return deny("healthy_dependency", f"{svc} is a dependency and it is running; Batman only restarts a dependency that is down")
        since = facts.seconds_since_batman_restart(svc)
        if since is not None and since < cfg.restart_cooldown_s:
            return deny("restart_cooldown", f"Batman restarted {svc} {since:.0f}s ago; max one restart per {cfg.restart_cooldown_s}s")
        up = facts.seconds_since_start(svc)
        if facts.running(svc) and up is not None and up < cfg.startup_grace_s:
            return deny("startup_grace", f"{svc} started {up:.0f}s ago and may still be warming up (grace {cfg.startup_grace_s}s)")
    elif tool == "rollback":
        if facts.rollback_target(svc) is None:
            return deny("no_healthy_target", f"no earlier healthy release of {svc} to roll back to")
        if facts.current_migration(svc) == "irreversible":
            return deny("irreversible_migration", "the current release ran an irreversible migration; the old release would break on the new schema")
    elif tool == "revert_config":
        if not facts.config_differs(svc):
            return deny("config_unchanged", f"{svc} config already matches the last known good config")
    return ALLOW
