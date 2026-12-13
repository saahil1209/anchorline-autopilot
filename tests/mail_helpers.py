"""Fake mailbox, fake SMTP and raw-email builders for S6."""
from email.message import EmailMessage
from email.utils import format_datetime
from datetime import datetime, timezone

KARTHIK = "squad_1@pg27.mesaschool.co"
DOMAIN = "pg27.mesaschool.co"
WHEN = datetime(2026, 12, 14, 13, 0, tzinfo=timezone.utc)
GOOD_AUTH = (f"mx.google.com; dkim=pass header.i=@{DOMAIN} header.s=google header.b=abc; "
             f"spf=pass (google.com: domain of {KARTHIK} designates 1.2.3.4 as permitted sender) smtp.mailfrom={KARTHIK}; "
             f"dmarc=pass (p=NONE sp=NONE dis=NONE) header.from={DOMAIN}")


def raw_email(body="Please lower max_weight to 8%.", *, sender=KARTHIK, subject="Pilot change", auth=(GOOD_AUTH,), msg_id="<m1@x>",
              arc=None, attachment=False) -> bytes:
    m = EmailMessage()
    for header in auth:                       # topmost first, the way Gmail prepends its own
        m["Authentication-Results"] = header
    if arc:
        m["ARC-Authentication-Results"] = arc
    m["From"] = f"Karthik <{sender}>"
    m["To"] = "autopilot@gmail.com"
    m["Subject"] = subject
    m["Message-ID"] = msg_id
    m["Date"] = format_datetime(WHEN)
    m.set_content(body)
    if attachment:
        m.add_attachment(b"%PDF-1.4 evil", maintype="application", subtype="pdf", filename="orders.pdf")
    return bytes(m)


class FakeMailbox:
    def __init__(self, *raws, error=None):
        self.messages = {str(i + 1): r for i, r in enumerate(raws)}
        self.seen, self.error = [], error

    def fetch_unseen(self):
        from autopilot.mailbox import RawMessage
        if self.error:
            raise self.error
        return [RawMessage(uid, raw) for uid, raw in self.messages.items() if uid not in self.seen]

    def mark_seen(self, uid):
        self.seen.append(uid)


class FakeSmtp:
    def __init__(self):
        self.sent = []

    def __call__(self, env):
        return self

    def send(self, message):
        self.sent.append(message)
