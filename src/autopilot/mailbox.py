"""Gmail through IMAP (read) and SMTP (send), with an app password (SPEC §9, D7).

Hard rule 11: mail goes only to REPORT_TO; refuse if it is unset or not a single address. Nothing here can reply to a
sender or add a recipient. Hosts and ports: developers.google.com/workspace/gmail/imap/imap-smtp (read 13 Dec 2026).
"""
from __future__ import annotations

import imaplib
import re
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import Mapping

from .halt import halt_reason, is_halted

IMAP_HOST, IMAP_PORT = "imap.gmail.com", 993      # implicit TLS
SMTP_HOST, SMTP_PORT = "smtp.gmail.com", 465      # implicit TLS
TIMEOUT_S = 30
SENDER_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
MAX_FETCH = 25                                    # per check; the rest wait for the next one
_ADDRESS = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


class MailError(Exception):
    """Mail could not or must not be sent."""


@dataclass(frozen=True)
class RawMessage:
    uid: str
    raw: bytes


def report_to(env: Mapping[str, str]) -> str:
    value = (env.get("REPORT_TO") or "").strip()
    if not value:
        raise MailError("REPORT_TO is not set: no email is sent")
    if not _ADDRESS.match(value):
        raise MailError("REPORT_TO must be exactly one email address")
    return value


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def build_message(env: Mapping[str, str], subject: str, body: str, *, halted: str | None, html: str | None = None, error: bool = False) -> EmailMessage:
    sender = (env.get("EMAIL_ADDRESS") or "").strip()
    if not _ADDRESS.match(sender):
        raise MailError("EMAIL_ADDRESS is not set to the system's Gmail address")
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = report_to(env)
    if error:
        subject = f"[ERROR] {subject}"
    if halted is not None:
        subject, body = f"[HALTED] {subject}", f"HALTED: {halted or 'data/HALT exists'}. No orders are placed until Saahil removes it.\n\n{body}"
    msg["Subject"] = _one_line(subject)[:200]
    msg.set_content(body)
    if html is not None:
        msg.add_alternative(html, subtype="html")
    return msg


class SmtpSender:
    def __init__(self, env: Mapping[str, str]):
        self._address = (env.get("EMAIL_ADDRESS") or "").strip()
        self._password = (env.get("EMAIL_APP_PASSWORD") or "").replace(" ", "")
        self._to = report_to(env)

    def send(self, message: EmailMessage) -> None:
        if message["To"] != self._to:
            raise MailError("refusing to send to anyone but REPORT_TO")
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=TIMEOUT_S) as smtp:
            smtp.login(self._address, self._password)
            smtp.send_message(message, from_addr=self._address, to_addrs=[self._to])


def send_report_mail(env: Mapping[str, str], subject: str, body: str, *, data_dir: Path, smtp=SmtpSender, html: str | None = None,
                     error: bool = False) -> None:
    halted = (halt_reason(data_dir) or "") if is_halted(data_dir) else None
    message = build_message(env, subject, body, halted=halted, html=html, error=error)
    smtp(env).send(message)


class GmailInbox:
    """Reads unseen mail without marking it; the caller marks each message seen once it is handled."""
    def __init__(self, env: Mapping[str, str]):
        address = (env.get("EMAIL_ADDRESS") or "").strip()
        password = (env.get("EMAIL_APP_PASSWORD") or "").replace(" ", "")
        if not address or not password:
            raise MailError("EMAIL_ADDRESS and EMAIL_APP_PASSWORD must be set to read the inbox")
        self._imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, timeout=TIMEOUT_S)
        self._imap.login(address, password)
        self._imap.select("INBOX")
        self._sender = (env.get("CONDITIONS_FROM") or "").strip()

    def fetch_unseen(self) -> list[RawMessage]:
        """Only unseen mail whose From contains the conditions sender. The bot may share a mailbox with a person, so everything
        else is never fetched, never marked read and never reported. check_sender still demands the exact address and a DKIM/DMARC pass."""
        if not SENDER_RE.fullmatch(self._sender):
            raise MailError("CONDITIONS_FROM must be one plain email address to read the inbox")
        status, data = self._imap.uid("search", None, "UNSEEN", "FROM", f'"{self._sender}"')
        if status != "OK":
            raise MailError(f"IMAP search failed: {status}")
        out = []
        for uid in (data[0] or b"").split()[:MAX_FETCH]:
            status, parts = self._imap.uid("fetch", uid, "(BODY.PEEK[])")
            if status == "OK" and parts and isinstance(parts[0], tuple):
                out.append(RawMessage(uid.decode(), parts[0][1]))
        return out

    def mark_seen(self, uid: str) -> None:
        self._imap.uid("store", uid, "+FLAGS", "(\\Seen)")

    def close(self) -> None:
        try:
            self._imap.logout()
        except Exception:  # noqa: BLE001 - closing is best effort
            pass
