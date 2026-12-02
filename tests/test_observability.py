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
    csp = r.headers["Content-Security-Policy"]
    # directives without a default-src fallback must be explicit (ZAP 10055)
    for directive in ("base-uri 'none'", "form-action 'self'", "frame-ancestors 'none'"):
        assert directive in csp
    assert r.headers["Cross-Origin-Opener-Policy"] == "same-origin"
    assert r.headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert r.headers["Cross-Origin-Embedder-Policy"] == "require-corp"


def test_csrf_enforced():
    from app import create_app
    from tests.config import TestConfig

    class CsrfOn(TestConfig):
        WTF_CSRF_ENABLED = True
    r = create_app(CsrfOn).test_client().post("/login", data={"username": "a", "password": "b"})
    assert r.status_code == 400



def test_behind_proxy_trusts_one_hop_of_forwarded_headers():
    from flask import request
    from app import create_app
    from tests.config import TestConfig

    class Proxied(TestConfig):
        TRUST_PROXY = True

    app = create_app(Proxied)
    seen = {}

    @app.route("/_probe")
    def _probe():
        seen.update(scheme=request.scheme, ip=request.remote_addr)
        return "ok"

    app.test_client().get("/_probe", environ_base={
        "REMOTE_ADDR": "172.18.0.5",                     # nginx container
        "HTTP_X_FORWARDED_FOR": "6.6.6.6, 203.0.113.7",  # spoofed first value is ignored
        "HTTP_X_FORWARDED_PROTO": "https"})
    assert seen == {"scheme": "https", "ip": "203.0.113.7"}


def test_without_proxy_forwarded_headers_are_ignored():
    from flask import request
    from app import create_app
    from tests.config import TestConfig

    app = create_app(TestConfig)
    seen = {}

    @app.route("/_probe")
    def _probe():
        seen.update(scheme=request.scheme, ip=request.remote_addr)
        return "ok"

    app.test_client().get("/_probe", environ_base={
        "REMOTE_ADDR": "198.51.100.1", "HTTP_X_FORWARDED_FOR": "6.6.6.6",
        "HTTP_X_FORWARDED_PROTO": "https"})
    assert seen == {"scheme": "http", "ip": "198.51.100.1"}


def test_referrer_policy_keeps_same_origin_referer():
    # no-referrer would break Flask-WTF's strict Referer check on HTTPS POSTs
    from app import create_app
    from tests.config import TestConfig
    r = create_app(TestConfig).test_client().get("/login")
    assert r.headers["Referrer-Policy"] == "same-origin"


def test_csrf_over_https_accepts_same_origin_post():
    import re
    from app import create_app
    from tests.config import TestConfig

    class HttpsCsrf(TestConfig):
        WTF_CSRF_ENABLED = True
        TRUST_PROXY = True
    c = create_app(HttpsCsrf).test_client()
    env = {"HTTP_X_FORWARDED_PROTO": "https"}
    page = c.get("/login", environ_base=env).data.decode()
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    data = {"csrf_token": token, "username": "", "password": ""}
    # Without Referer -> rejected (400 CSRF); with same-origin Referer -> reaches the view (400 = empty fields)
    no_ref = c.post("/login", data=data, environ_base=env)
    with_ref = c.post("/login", data=data, environ_base=env,
                      headers={"Referer": "https://localhost/login"})
    assert b"Invalid or expired form" in no_ref.data
    assert b"Username and password are required" in with_ref.data
