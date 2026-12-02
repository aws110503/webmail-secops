"""Regression tests for the IMAP failures found by the first DAST scan (ZAP 90022).

Under attack load GreenMail dropped connections; raw imaplib exceptions escaped
the mail client and Flask answered 500 INTERNAL SERVER ERROR.
"""
import imaplib

import pytest

from app.mail_client import MailClient, MailError, _fetch_item, _safe_logout

CFG = {"IMAP_HOST": "x", "IMAP_PORT": 1, "SMTP_HOST": "x", "SMTP_PORT": 1,
       "MAIL_TIMEOUT": 1, "MAIL_DOMAIN": "webmail.local"}


class FakeConn:
    """Minimal imaplib.IMAP4 stand-in."""

    def __init__(self, fetch=None, logout_error=None, uid_error=None):
        self.fetch = fetch
        self.logout_error = logout_error
        self.uid_error = uid_error
        self.shut = False
        self.commands = []

    def select(self, *a, **k):
        return "OK", [b"1"]

    def uid(self, command, *args):
        self.commands.append((command, *args))
        if self.uid_error:
            raise self.uid_error
        if command == "SEARCH":
            return "OK", [b"1 2"]
        return "OK", self.fetch

    def logout(self):
        if self.logout_error:
            raise self.logout_error
        return "BYE", []

    def shutdown(self):
        self.shut = True


def client_with(monkeypatch, conn):
    c = MailClient(CFG, "alice", "pw")
    monkeypatch.setattr(c, "_imap", lambda: conn)
    return c


def test_logout_eof_never_fails_the_request(monkeypatch):
    raw = b"From: bob@webmail.local\r\nSubject: hi\r\n\r\nbody"
    conn = FakeConn(fetch=[(b"2 (UID 2 RFC822 {40}", raw), b")"],
                    logout_error=imaplib.IMAP4.abort("command: LOGOUT => socket error: EOF"))
    msg = client_with(monkeypatch, conn).get_message("inbox", "2")
    assert msg.subject == "hi"
    assert conn.shut                       # socket closed anyway


def test_dropped_connection_becomes_mailerror(monkeypatch):
    conn = FakeConn(uid_error=imaplib.IMAP4.abort("socket error: EOF"))
    with pytest.raises(MailError):
        client_with(monkeypatch, conn).get_message("inbox", "1")
    with pytest.raises(MailError):
        client_with(monkeypatch, FakeConn(uid_error=TimeoutError())).list_messages("inbox")


def test_fetch_response_without_literal_is_skipped(monkeypatch):
    # bytes-only item (message expunged meanwhile): used to raise
    # AttributeError: 'int' object has no attribute 'decode'
    conn = FakeConn(fetch=[b"1 (FLAGS (\\Seen))"])
    assert client_with(monkeypatch, conn).list_messages("inbox") == []
    with pytest.raises(MailError):
        client_with(monkeypatch, FakeConn(fetch=[b"1 (FLAGS ())"])).get_message("inbox", "1")


def test_fetch_item_picks_the_literal():
    item = (b"1 (FLAGS (\\Seen) BODY[HEADER] {10}", b"Subject: x")
    assert _fetch_item([b"* 3 EXPUNGE", item, b")"]) is item
    assert _fetch_item([None]) is None
    assert _fetch_item(None) is None


def test_safe_logout_swallows_socket_errors():
    conn = FakeConn(logout_error=OSError("broken pipe"))
    _safe_logout(conn)
    assert conn.shut


def test_read_route_never_500_on_backend_drop(logged_in, monkeypatch):
    from tests.conftest import FakeMailClient

    def boom(self, folder, uid):
        raise MailError("IMAP error: socket error: EOF")
    monkeypatch.setattr(FakeMailClient, "get_message", boom)
    assert logged_in.get("/mail/inbox/1").status_code == 404


# ----------------------------------------------------------------------------- Step 8
from app.mail_client import _parse_header_fetch  # noqa: E402


def hdr(subject):
    return f"From: bob@webmail.local\r\nSubject: {subject}\r\n\r\n".encode()


def test_list_uses_one_batched_fetch(monkeypatch):
    """N messages = 1 FETCH round trip (was N): the Step 8 bottleneck."""
    conn = FakeConn(fetch=[
        (b"1 (UID 1 FLAGS (\\Seen) BODY[HEADER.FIELDS (FROM TO SUBJECT DATE)] {50}", hdr("old")),
        b")",
        (b"2 (UID 2 FLAGS () BODY[HEADER.FIELDS (FROM TO SUBJECT DATE)] {50}", hdr("new")),
        b")",
    ])
    msgs = client_with(monkeypatch, conn).list_messages("inbox")
    fetches = [c for c in conn.commands if c[0] == "FETCH"]
    assert len(fetches) == 1 and fetches[0][1] == "1,2"
    assert [(m.uid, m.subject, m.seen) for m in msgs] == [("2", "new", False), ("1", "old", True)]


def test_parse_flags_after_the_literal():
    # some servers send FLAGS after the header literal
    data = [(b"7 (UID 42 BODY[HEADER.FIELDS (SUBJECT)] {20}", hdr("x")), b" FLAGS (\\Seen))"]
    assert _parse_header_fetch(data) == [("42", "\\Seen", hdr("x"))]


def test_parse_skips_items_without_uid_or_literal():
    data = [b"* 3 EXPUNGE", (b"1 (FLAGS ()) {5}", b"xxxxx"), b")", None]
    assert _parse_header_fetch(data) == []


def test_empty_folder_sends_no_fetch(monkeypatch):
    conn = FakeConn()
    monkeypatch.setattr(conn, "uid", lambda command, *a: ("OK", [b""]))
    assert client_with(monkeypatch, conn).list_messages("inbox") == []
