"""Session credential protection and HTML sanitisation."""
from __future__ import annotations

import base64
import hashlib
from functools import wraps

import nh3
from cryptography.fernet import Fernet, InvalidToken
from flask import current_app, g, redirect, request, session, url_for

# --------------------------------------------------------------- credentials in session
# The webmail must replay IMAP credentials on each request. Flask sessions are
# *signed* cookies, not encrypted, so the password is encrypted with Fernet
# (AES-128-CBC + HMAC) using a key derived from SECRET_KEY.


def _fernet() -> Fernet:
    key = hashlib.sha256(("webmail-creds:" + current_app.config["SECRET_KEY"]).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def store_credentials(username: str, password: str) -> None:
    session.clear()
    session.permanent = True
    session["u"] = username
    session["p"] = _fernet().encrypt(password.encode()).decode()


def load_credentials() -> tuple[str, str] | None:
    if "u" not in session or "p" not in session:
        return None
    try:
        return session["u"], _fernet().decrypt(session["p"].encode()).decode()
    except InvalidToken:
        session.clear()
        return None


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        creds = load_credentials()
        if creds is None:
            return redirect(url_for("auth.login", next=request.path))
        g.username, g.password = creds
        return view(*args, **kwargs)
    return wrapper


# --------------------------------------------------------------- HTML mail bodies
_ALLOWED_TAGS = {"a", "b", "blockquote", "br", "code", "div", "em", "h1", "h2", "h3", "h4",
                 "hr", "i", "li", "ol", "p", "pre", "span", "strong", "table", "tbody", "td",
                 "th", "thead", "tr", "u", "ul"}


def sanitize_html(html: str) -> str:
    """Strip scripts, event handlers, styles and remote images (tracking pixels)."""
    return nh3.clean(html, tags=_ALLOWED_TAGS, url_schemes={"http", "https", "mailto"},
                     link_rel="noopener noreferrer nofollow")


# --------------------------------------------------------------- response headers
def add_security_headers(response):
    response.headers.setdefault("Content-Security-Policy",
                                "default-src 'self'; img-src 'self' data:; style-src 'self'; "
                                "script-src 'self'; object-src 'none'; base-uri 'none'; "
                                "frame-ancestors 'none'; form-action 'self'")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    # same-origin: our own forms get a Referer (required by the CSRF check over HTTPS),
    # external sites linked from an email never do.
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    # Cross-origin isolation (ZAP 90004): no other site may open, embed or read our pages.
    # Every resource is self-hosted, so require-corp breaks nothing.
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    response.headers.setdefault("Cross-Origin-Embedder-Policy", "require-corp")
    if request.endpoint not in ("static", "metrics"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response
