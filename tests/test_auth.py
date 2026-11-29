def test_login_page(client):
    r = client.get("/login")
    assert r.status_code == 200
    assert b"Sign in" in r.data


def test_protected_pages_redirect_to_login(client):
    for url in ("/mail/inbox", "/compose", "/contacts/"):
        r = client.get(url)
        assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_login_failure(client):
    r = client.post("/login", data={"username": "alice", "password": "wrong"})
    assert r.status_code == 401
    assert b"Invalid username or password" in r.data


def test_login_success_and_logout(client):
    r = client.post("/login", data={"username": "alice", "password": "secret"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/mail/inbox")
    assert client.get("/mail/inbox").status_code == 200
    client.post("/logout")
    assert client.get("/mail/inbox").status_code == 302


def test_password_not_readable_in_cookie(client):
    client.post("/login", data={"username": "alice", "password": "secret"})
    cookie = client.get_cookie("session")
    import base64, zlib
    payload = cookie.value.split(".")[0 if not cookie.value.startswith(".") else 1]
    raw = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    try:
        raw = zlib.decompress(raw)
    except zlib.error:
        pass
    assert b"secret" not in raw


def test_open_redirect_blocked(client):
    r = client.post("/login?next=//evil.test/x", data={"username": "alice", "password": "secret"})
    assert "evil.test" not in r.headers["Location"]
    r = client.post("/login?next=https://evil.test", data={"username": "alice", "password": "secret"})
    assert "evil.test" not in r.headers["Location"]
