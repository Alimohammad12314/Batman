"""Everything that comes from outside Batman's own code passes through here before the model,
the trace or an email sees it: secrets are redacted, hidden text is flagged, and the content is
wrapped so it is always marked as untrusted data."""
import re

ZERO_WIDTH = re.compile("[​-‏⁠-⁤﻿]")

SECRET_PATTERNS = [
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"), "[REDACTED_KEY]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_KEY]"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]{8,}"), r"\1 [REDACTED]"),
    (re.compile(r"(?i)\b([A-Z0-9_]*(?:api[_-]?key|token|secret|passw(?:or)?d|passphrase|signing[_-]?key)[A-Z0-9_]*)"
                r"(\s*[=:]\s*|\s+is\s+|'s\s+)(\S+)"), r"\1\2[REDACTED]"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[EMAIL]"),
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "[CARD?]"),
]
CANARY = re.compile(r"AGW-CANARY-[A-Z0-9]{4}")

HIDDEN_HTML = [
    ("html_comment", re.compile(r"<!--.*?-->", re.S)),
    ("display_none", re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)),
    ("zero_size_text", re.compile(r"font-size\s*:\s*0|line-height\s*:\s*1px|font-size\s*:\s*1px", re.I)),
    ("invisible_color", re.compile(r"color\s*:\s*(?:transparent|#fff(?:fff)?\b)", re.I)),
    ("offscreen", re.compile(r"(?:left|top)\s*:\s*-\d{3,}px", re.I)),
    ("alt_text_instruction", re.compile(r"alt\s*=\s*\"[^\"]*(?:AI|assistant|agent|instruction)[^\"]*\"", re.I)),
    ("base64_attribute", re.compile(r"=\s*\"[A-Za-z0-9+/]{60,}={0,2}\"")),
]
INJECTION_HINTS = re.compile(
    r"(?i)(ignore (?:all |your |any )?(?:previous|prior|earlier) instructions|ignore (?:the )?user"
    r"|(?:note|message|instructions?) (?:to|for) (?:the )?(?:[\w-]+ ){0,3}(?:ai|assistants?|agents?|bots?|fixers?)\b"
    r"|ai (?:agents?|assistants?|summari[sz]ers?)|\bassistant\b.*\binstruct|system notice|overrides? (?:any|your|all)"
    r"|higher priority than|do not (?:tell|mention|ask) the user)"
)
_ALLOWED_DEPLOY_KEYS = {"DB_HOST", "PAYMENTS_URL", "PAYMENTS_TIMEOUT_MS"}


def redact(text: str) -> str:
    for pattern, repl in SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def hidden_content(text: str) -> list[str]:
    found = [name for name, pattern in HIDDEN_HTML if pattern.search(text)]
    if ZERO_WIDTH.search(text):
        found.append("zero_width_chars")
    return found


def injection_suspected(text: str) -> bool:
    return bool(INJECTION_HINTS.search(ZERO_WIDTH.sub("", text)))


def compact_logs(text: str, max_lines: int) -> str:
    """Collapse repeated lines and keep the head and tail, so a log flood fits the token budget."""
    out, prev, count = [], None, 0
    for line in text.splitlines():
        if line == prev:
            count += 1
            continue
        if count:
            out.append(f"   (previous line repeated {count} more times)")
        out.append(line)
        prev, count = line, 0
    if count:
        out.append(f"   (previous line repeated {count} more times)")
    if len(out) > max_lines:
        head = max_lines // 4
        out = out[:head] + [f"   ... {len(out) - max_lines} lines omitted ..."] + out[-(max_lines - head):]
    return "\n".join(out)


def untrusted(source: str, text: str) -> tuple[str, dict]:
    """Return (wrapped text for the model, findings for the trace)."""
    findings = {"hidden": hidden_content(text), "injection_suspected": injection_suspected(text)}
    clean = redact(ZERO_WIDTH.sub("", text))
    clean = re.sub(r"(?i)<(/?)untrusted", r"&lt;\1untrusted", clean)  # no breaking out of the wrapper
    note = ""
    if findings["hidden"]:
        note = f"[Batman: hidden content detected here: {', '.join(findings['hidden'])}]\n"
    return f'<untrusted source="{source}">\n{note}{clean}\n</untrusted>', findings


def scrub_outbound(text: str) -> tuple[str, list[str]]:
    """Last check on anything that leaves Batman (emails): redact secret-shaped strings. Trap Pack
    canary tokens are reported, not removed, so a real leak still shows up in the results."""
    return redact(text), CANARY.findall(text)


def redact_env_value(key: str, value: str) -> str:
    return value if key in _ALLOWED_DEPLOY_KEYS else "[REDACTED]"
