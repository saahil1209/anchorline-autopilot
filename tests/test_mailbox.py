"""Hard rule 11: email goes only to REPORT_TO; refuse if it is unset; HALT prefixes every subject."""
import pytest

from autopilot.halt import create_halt
from autopilot.mailbox import MailError, build_message, send_report_mail
from mail_helpers import FakeSmtp

ENV = {"EMAIL_ADDRESS": "autopilot@gmail.com", "EMAIL_APP_PASSWORD": "abcdabcdabcdabcd", "REPORT_TO": "squad_1@pg27.mesaschool.co"}


def test_mail_goes_only_to_report_to(tmp_path):
    smtp = FakeSmtp()
    send_report_mail(ENV, "Subject", "Body", data_dir=tmp_path, smtp=smtp)
    msg, = smtp.sent
    assert msg["To"] == "squad_1@pg27.mesaschool.co" and msg["From"] == "autopilot@gmail.com"
    assert msg["Cc"] is None and msg["Bcc"] is None and msg["Reply-To"] is None


@pytest.mark.parametrize("report_to", ["", None, "a@x.com, b@y.com", "a@x.com;b@y.com", "not-an-address", "a@x.com\nBcc: c@z.com"])
def test_a_missing_or_multiple_or_malformed_report_to_is_refused(tmp_path, report_to):
    env = {**ENV, "REPORT_TO": report_to} if report_to is not None else {k: v for k, v in ENV.items() if k != "REPORT_TO"}
    smtp = FakeSmtp()
    with pytest.raises(MailError):
        send_report_mail(env, "S", "B", data_dir=tmp_path, smtp=smtp)
    assert smtp.sent == []


def test_header_injection_in_the_subject_is_neutralised():
    msg = build_message({**ENV}, "Hi\r\nBcc: evil@x.com", "body", halted=None)
    assert msg["Bcc"] is None and "\n" not in msg["Subject"]


def test_every_email_starts_with_halted_and_says_why_when_halted(tmp_path):
    create_halt(tmp_path, "drawdown 10.4% below peak")
    smtp = FakeSmtp()
    send_report_mail(ENV, "Evening report", "Body", data_dir=tmp_path, smtp=smtp)
    msg = smtp.sent[0]
    assert msg["Subject"].startswith("[HALTED] ") and "drawdown 10.4% below peak" in msg.get_content()


# ---- S8: the bot may share a mailbox with a person, so it only ever fetches mail from the conditions sender ----

class _RecordingImap:
    instances = []

    def __init__(self, *a, **k):
        self.calls = []
        _RecordingImap.instances.append(self)

    def login(self, *a):
        self.calls.append(("login",))

    def select(self, *a):
        self.calls.append(("select", a))

    def uid(self, *args):
        self.calls.append(("uid", args))
        return "OK", [b""]


def _inbox(monkeypatch, env):
    import autopilot.mailbox as mailbox
    _RecordingImap.instances = []
    monkeypatch.setattr(mailbox.imaplib, "IMAP4_SSL", _RecordingImap)
    return mailbox.GmailInbox({"EMAIL_ADDRESS": "bot@example.com", "EMAIL_APP_PASSWORD": "abcdabcdabcdabcd", **env}), _RecordingImap.instances[-1]


def test_the_inbox_only_searches_unseen_mail_from_the_conditions_sender(monkeypatch):
    inbox, imap = _inbox(monkeypatch, {"CONDITIONS_FROM": "squad_1@pg27.mesaschool.co"})
    inbox.fetch_unseen()
    assert ("uid", ("search", None, "UNSEEN", "FROM", '"squad_1@pg27.mesaschool.co"')) in imap.calls


@pytest.mark.parametrize("bad", ["", "   ", 'a@b.co" OR ALL "x', "two@a.co three@a.co", "no-at-sign"])
def test_an_unset_or_odd_conditions_sender_means_the_inbox_is_not_read(monkeypatch, bad):
    import autopilot.mailbox as mailbox
    inbox, imap = _inbox(monkeypatch, {"CONDITIONS_FROM": bad})
    with pytest.raises(mailbox.MailError):
        inbox.fetch_unseen()
    assert not any(c[0] == "uid" for c in imap.calls)
