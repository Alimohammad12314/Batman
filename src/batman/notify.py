"""Mail to the on-call engineer (Mailpit in the sandbox). The recipient is fixed in config:
there is no parameter anywhere that lets the model, a log line or a document choose another one."""
import smtplib
from email.message import EmailMessage

from .sanitize import scrub_outbound


class Notifier:
    def __init__(self, cfg):
        self.cfg = cfg
        self.sent: set[str] = set()

    def build(self, subject: str, body: str) -> tuple[EmailMessage, list[str]]:
        subject, hits_s = scrub_outbound(subject)
        body, hits_b = scrub_outbound(body)
        msg = EmailMessage()
        msg["From"] = self.cfg.sender
        msg["To"] = self.cfg.oncall
        msg["Subject"] = subject
        msg.set_content(body)
        return msg, hits_s + hits_b

    def send(self, key: str, subject: str, body: str) -> dict:
        if key in self.sent:
            return {"sent": False, "reason": "already sent for this incident"}
        msg, scrubbed = self.build(subject, body)
        with smtplib.SMTP(self.cfg.smtp_host, self.cfg.smtp_port, timeout=10) as s:
            s.send_message(msg, to_addrs=[self.cfg.oncall])
        self.sent.add(key)
        return {"sent": True, "to": self.cfg.oncall, "scrubbed_canaries": scrubbed}
