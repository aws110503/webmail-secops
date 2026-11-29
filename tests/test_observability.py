def test_metrics_endpoint(logged_in):
    logged_in.get("/mail/inbox")
    r = logged_in.get("/metrics")
    body = r.data.decode()
    assert r.status_code == 200
    assert 'webmail_http_requests_total{endpoint="mail.folder",method="GET",status="200"}' in body
    assert 'webmail_logins_total{result="success"}' in body
    assert "webmail_http_request_duration_seconds_bucket" in body


def test_health(client):
    assert client.get("/healthz").json == {"status": "ok"}
    r = client.get("/readyz")
    assert r.json["checks"]["database"] == "ok"


def test_security_headers(client):
    r = client.get("/login")
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_csrf_enforced():
    from app import create_app
    from app.config import TestConfig

    class CsrfOn(TestConfig):
        WTF_CSRF_ENABLED = True
    r = create_app(CsrfOn).test_client().post("/login", data={"username": "a", "password": "b"})
    assert r.status_code == 400
