"""End-to-end against a real GreenMail server (skipped if not running)."""
import time

from app.config import Config
from app.mail_client import AuthError, MailClient

import pytest


def _cfg(host):
    return {"IMAP_HOST": host, "IMAP_PORT": 3143, "SMTP_HOST": host, "SMTP_PORT": 3025,
            "MAIL_DOMAIN": "webmail.local", "MAIL_TIMEOUT": 5}


def test_send_receive_read_delete(greenmail):
    cfg = _cfg(greenmail)
    bob, alice = MailClient(cfg, "bob", "bob123"), MailClient(cfg, "alice", "alice123")
    subject = f"integration-{time.time()}"
    bob.send("alice@webmail.local", subject, "Hello from Bob",
             [("note.txt", "text/plain", b"attached!")])
    for _ in range(20):
        msgs = [m for m in alice.list_messages("inbox") if m.subject == subject]
        if msgs:
            break
        time.sleep(0.25)
    assert msgs, "mail not delivered"
    full = alice.get_message("inbox", msgs[0].uid)
    assert "Hello from Bob" in full.text
    assert full.attachments[0].filename == "note.txt"
    name, _, data = alice.get_attachment("inbox", msgs[0].uid, full.attachments[0].index)
    assert data == b"attached!"
    assert [m for m in alice.list_messages("inbox", query=subject)]
    assert [m for m in bob.list_messages("sent") if m.subject == subject]
    alice.delete_message("inbox", msgs[0].uid)
    assert not [m for m in alice.list_messages("inbox") if m.subject == subject]


def test_bad_password(greenmail):
    with pytest.raises(AuthError):
        MailClient(_cfg(greenmail), "alice", "nope").check_login()
