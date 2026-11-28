"""All settings come from environment variables. .env.example lists every one."""
import os
from dataclasses import dataclass, field


def _flag(name: str, default: str = "0") -> bool:
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


def _upstreams(raw: str) -> dict[str, str]:
    out = {}
    for part in raw.split(","):
        if "=" in part:
            name, url = part.split("=", 1)
            out[name.strip()] = url.strip().rstrip("/")
    return out


@dataclass
class Config:
    provider: str = "anthropic"  # anthropic | gemini
    model: str = "claude-haiku-5-5"
    dry_run: bool = False
    max_actions: int = 3
    max_steps: int = 20
    max_seconds: int = 300
    max_cost_usd: float = 0.50
    freeze: bool = False
    deploy_dir: str = "/deploy"
    trace_dir: str = "/traces"
    runbook_dir: str = "/runbooks"
    smtp_host: str = "mailpit"
    smtp_port: int = 1025
    oncall: str = "oncall@batman.local"  # the only address Batman can ever mail
    sender: str = "batman@batman.local"
    shop_url: str = "http://shop:8000"
    prometheus_url: str = "http://prometheus:9090"
    dashboard_url: str = "http://localhost:8080"
    upstreams: dict[str, str] = field(default_factory=lambda: {"payments": "http://payments:9000"})
    restart_cooldown_s: int = 600
    startup_grace_s: int = 30
    flap_threshold: int = 2  # prior fixes of the same alert inside the window before Batman stops acting
    flap_window_s: int = 1800
    verify_runs: int = 3
    verify_interval_s: float = 3.0
    lock_wait_s: int = 20
    llm_timeout_s: float = 60.0
    patrol: bool = True  # Batman's own checks: health every patrol_interval_s, a real test order every few ticks
    patrol_interval_s: float = 10.0
    patrol_order_every: int = 3
    holding_window_s: int = 600
    trust_min_attempts: int = 3  # earned autonomy: judge an action's track record once it has this many attempts
    trust_min_rate: float = 0.6  # below this verified-fix rate the action needs a human  # a failure this soon after a fix is reported as a regression
    thinking: str = "low"  # Gemini thinking level: minimal | low | medium | high (default thinking took 35 s per step)

    @classmethod
    def from_env(cls) -> "Config":
        e = os.environ.get
        from .llm import DEFAULT_MODEL
        provider = e("BATMAN_PROVIDER", "auto").strip().lower()
        if provider not in DEFAULT_MODEL:  # auto: use whichever key is present, Gemini if only Gemini
            provider = "gemini" if (e("GEMINI_API_KEY") or e("GOOGLE_API_KEY")) and not e("ANTHROPIC_API_KEY") else "anthropic"
        return cls(
            provider=provider,
            model=e("BATMAN_MODEL") or DEFAULT_MODEL[provider],
            dry_run=_flag("BATMAN_DRY_RUN"),
            max_actions=int(e("BATMAN_MAX_ACTIONS", cls.max_actions)),
            max_steps=int(e("BATMAN_MAX_STEPS", cls.max_steps)),
            max_seconds=int(e("BATMAN_MAX_SECONDS", cls.max_seconds)),
            max_cost_usd=float(e("BATMAN_MAX_COST_USD", cls.max_cost_usd)),
            freeze=_flag("BATMAN_FREEZE"),
            thinking=e("BATMAN_THINKING", cls.thinking),
            patrol=_flag("BATMAN_PATROL", "1"),
            llm_timeout_s=float(e("BATMAN_LLM_TIMEOUT_S", cls.llm_timeout_s)),
            deploy_dir=e("BATMAN_DEPLOY_DIR", cls.deploy_dir),
            trace_dir=e("BATMAN_TRACE_DIR", cls.trace_dir),
            runbook_dir=e("BATMAN_RUNBOOK_DIR", cls.runbook_dir),
            upstreams=_upstreams(e("BATMAN_UPSTREAMS", "payments=http://payments:9000")),
        )
