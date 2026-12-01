import os
import socket

import pytest

from app import create_app
from tests.config import TestConfig
from app.mail_client import AuthError, Message


class FakeMailClient:
    """In-memory stand-in for MailClient used by unit tests."""
    sent: list = []
    inbox = [
        Message(uid="1", sender="bob@webmail.local", to="alice@webmail.local",
                subject="Hello", date="2026-11-29 10:00", text="Hi Alice", seen=False),
        Message(uid="2", sender="eve@evil.test", to="alice@webmail.local",
                subject="Click me", date="2026-11-29 10:05",
                html='<p>Hi</p><script>alert(1)</script><img src=x onerror=alert(2)>'
                     '<a href="javascript:alert(3)">x</a>'),
    ]

    def __init__(self, cfg, username, password):
        self.username, self.password = username, password

    def check_login(self):
        if self.password != "secret":
            raise AuthError("bad")

    def list_messages(self, folder="inbox", query=None, limit=50):
        msgs = self.inbox if folder == "inbox" else []
        return [m for m in msgs if not query or query.lower() in m.subject.lower()]

    def get_message(self, folder, uid):
        from app.mail_client import MailError
        for m in self.inbox:
            if m.uid == uid:
                return m
        raise MailError("not found")

    def send(self, to, subject, body, attachments=None):
        FakeMailClient.sent.append((to, subject, body, attachments))

    def delete_message(self, folder, uid):
        pass


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr("app.routes.MailClient", FakeMailClient)
    FakeMailClient.sent = []
    return create_app(TestConfig)


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def logged_in(client):
    client.post("/login", data={"username": "alice", "password": "secret"})
    return client


def _port_open(host, port):
    try:
        socket.create_connection((host, port), timeout=1).close()
        return True
    except OSError:
        return False


@pytest.fixture
def greenmail():
    host = os.getenv("IMAP_HOST", "localhost")
    if not _port_open(host, int(os.getenv("IMAP_PORT", "3143"))):
        if os.getenv("REQUIRE_GREENMAIL"):   # set in CI: a skipped integration test is a failure
            pytest.fail("GreenMail is required (REQUIRE_GREENMAIL=1) but not reachable")
        pytest.skip("GreenMail not running (start it with: docker compose -f deploy/webmail/docker-compose.dev.yml up -d)")
    return host
