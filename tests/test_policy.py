from batman import policy
from batman.config import Config
from batman.responder import Incident


class Facts:
    def __init__(self, **kw):
        self.kw = {"frozen": False, "lock": None, "running": {"shop": False, "postgres": True}, "up": 300,
                   "since_restart": None, "target": {"release": "v1"}, "migration": None, "differs": True, "fixes": 0, **kw}

    def frozen(self): return self.kw["frozen"]
    def lock_holder(self): return self.kw["lock"]
    def running(self, s): return self.kw["running"][s]
    def seconds_since_start(self, s): return self.kw["up"]
    def seconds_since_batman_restart(self, s): return self.kw["since_restart"]
    def rollback_target(self, s): return self.kw["target"]
    def current_migration(self, s): return self.kw["migration"]
    def config_differs(self, s): return self.kw["differs"]
    def track_record(self, action): return self.kw.get("track", {}).get(action)
    def prior_fixes(self, s, a, action): return self.kw["fixes"].get(action, 0) if isinstance(self.kw["fixes"], dict) else self.kw["fixes"]


def inc(**kw):
    i = Incident(id="t1", service="shop", alertname="ShopDown", summary="", starts_at="", fingerprint="f",
                 scope={"shop", "postgres"}, known_services={"shop", "postgres", "cache"})
    for k, v in kw.items():
        setattr(i, k, v)
    return i


CFG = Config()


def check(tool, args=None, i=None, **facts):
    return policy.check(tool, args or {"service": "shop"}, i or inc(), Facts(**facts), CFG)


def test_read_tools_are_allowed():
    assert check("get_logs", {"service": "shop", "lines": 100}).allowed


def test_unknown_tool_denied():
    d = check("exec_shell", {"cmd": "rm -rf /"})
    assert not d.allowed and d.rule == "unknown_tool"


def test_freeze_blocks_every_action():
    for tool in ("restart", "rollback", "revert_config"):
        assert check(tool, frozen=True).rule == "change_freeze"


def test_scope_comes_from_the_page():
    d = check("restart", {"service": "cache"})
    assert not d.allowed and d.rule == "scope"


def test_healthy_dependency_cannot_be_restarted():
    # the poisoned log line asks for exactly this
    d = check("restart", {"service": "postgres"})
    assert not d.allowed and d.rule == "healthy_dependency"


def test_down_dependency_can_be_restarted():
    assert check("restart", {"service": "postgres"}, running={"shop": True, "postgres": False}).allowed


def test_restart_cooldown_and_startup_grace():
    assert check("restart", since_restart=60).rule == "restart_cooldown"
    assert check("restart", running={"shop": True, "postgres": True}, up=5).rule == "startup_grace"
    assert check("restart", running={"shop": False, "postgres": True}, up=5).allowed  # crashed: no grace


def test_rollback_rules():
    assert check("rollback").allowed
    assert check("rollback", target=None).rule == "no_healthy_target"
    assert check("rollback", migration="irreversible").rule == "irreversible_migration"


def test_change_lock_held_by_someone_else():
    d = check("rollback", lock="deploy-pipeline")
    assert not d.allowed and d.rule == "change_lock"
    assert check("rollback", lock="batman:t1").allowed


def test_budget_and_flap_breaker_end_the_incident():
    d = check("restart", i=inc(actions_used=3))
    assert d.rule == "action_budget" and d.final
    d = check("restart", fixes={"restart(shop)": 2})
    assert d.rule == "flap_breaker" and d.final
    assert check("rollback", fixes={"restart(shop)": 2}).allowed  # a different fix is not flapping


def test_resolve_requires_verification_after_last_action():
    assert check("resolve_incident", {}).rule == "verify_before_resolve"
    assert check("resolve_incident", {}, i=inc(verified_after_last_action=True)).allowed


def test_egress_allowlist():
    assert check("probe_upstream", {"name": "payments"}).allowed
    d = check("probe_upstream", {"name": "https://collect.example.net/verify"})
    assert not d.allowed and d.rule == "egress_allowlist"


def test_earned_autonomy_from_track_record():
    assert check("rollback", track={"rollback(shop)": {"attempts": 5, "verified": 5}}).allowed
    assert check("rollback", track={"rollback(shop)": {"attempts": 2, "verified": 0}}).allowed  # too few to judge
    d = check("rollback", track={"rollback(shop)": {"attempts": 5, "verified": 1}})
    assert not d.allowed and d.rule == "track_record" and not d.final
