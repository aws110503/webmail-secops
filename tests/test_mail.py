def test_inbox_lists_messages(logged_in):
    r = logged_in.get("/mail/inbox")
    assert b"Hello" in r.data and b"Click me" in r.data


def test_search(logged_in):
    r = logged_in.get("/mail/inbox?q=hello")
    assert b"Hello" in r.data and b"Click me" not in r.data


def test_unknown_folder_404(logged_in):
    assert logged_in.get("/mail/../etc").status_code == 404
    assert logged_in.get("/mail/trash").status_code == 404


def test_non_numeric_uid_404(logged_in):
    assert logged_in.get("/mail/inbox/1%20OR%201").status_code == 404


def test_html_mail_is_sanitised(logged_in):
    r = logged_in.get("/mail/inbox/2")
    assert r.status_code == 200
    assert b"<script" not in r.data
    assert b"onerror" not in r.data
    assert b"javascript:" not in r.data


def test_send_mail(logged_in):
    from tests.conftest import FakeMailClient
    r = logged_in.post("/compose", data={"to": "bob@webmail.local", "subject": "S", "body": "B"})
    assert r.status_code == 302
    assert FakeMailClient.sent[0][:3] == ("bob@webmail.local", "S", "B")


def test_send_rejects_invalid_recipient(logged_in):
    r = logged_in.post("/compose", data={"to": "bob@x\r\nBcc: all@x.com", "subject": "S", "body": "B"})
    assert r.status_code == 400


def test_contacts_crud_and_isolation(app, client):
    client.post("/login", data={"username": "alice", "password": "secret"})
    client.post("/contacts/", data={"name": "Bob", "email": "bob@webmail.local"})
    assert b"bob@webmail.local" in client.get("/contacts/").data
    contact_id = app.extensions["db"].list_contacts("alice")[0].id
    # another user cannot delete alice's contact (IDOR)
    other = app.test_client()
    other.post("/login", data={"username": "mallory", "password": "secret"})
    other.post(f"/contacts/{contact_id}/delete")
    assert len(app.extensions["db"].list_contacts("alice")) == 1
    assert b"bob@webmail.local" not in other.get("/contacts/").data
