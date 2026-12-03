"""HTTP routes: authentication, mailbox, contacts, health."""
from __future__ import annotations

import io
import logging
import re
from urllib.parse import urlparse

from flask import (Blueprint, abort, current_app, flash, g, redirect, render_template, request,
                   send_file, url_for)
from werkzeug.utils import secure_filename

from .mail_client import FOLDERS, AuthError, MailClient, MailError
from .observability import LOGINS, MAILS_SENT
from .security import login_required, sanitize_html, store_credentials

log = logging.getLogger("webmail.audit")

auth_bp = Blueprint("auth", __name__)
mail_bp = Blueprint("mail", __name__)
contacts_bp = Blueprint("contacts", __name__, url_prefix="/contacts")
health_bp = Blueprint("health", __name__)

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


def _client() -> MailClient:
    return MailClient(current_app.config, g.username, g.password)


def _ip() -> str:
    return request.headers.get("X-Real-IP", request.remote_addr or "-")


def _audit(user: str, action: str, success: bool, **extra) -> None:
    log.info("audit", extra={"event": action, "user": user, "success": success,
                             "client_ip": _ip(), **extra})
    try:
        current_app.extensions["db"].audit(user, action, _ip(), success)
    except Exception:  # audit must never break the user flow
        log.exception("audit_write_failed")


def _safe_next(target: str | None) -> str:
    """Only allow local redirects (prevents open redirect)."""
    if target and urlparse(target).netloc == "" and target.startswith("/") \
            and not target.startswith("//"):
        return target
    return url_for("mail.folder", name="inbox")


# =========================================================================== auth
@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()[:255]
        password = request.form.get("password", "")
        if not username or not password:
            flash("Username and password are required.", "error")
            return render_template("login.html"), 400
        try:
            MailClient(current_app.config, username, password).check_login()
        except AuthError:
            LOGINS.labels("failure").inc()
            _audit(username, "login", False)
            flash("Invalid username or password.", "error")
            return render_template("login.html"), 401
        except MailError:
            LOGINS.labels("error").inc()
            log.exception("login_backend_error")
            flash("Mail server unavailable, please retry later.", "error")
            return render_template("login.html"), 503
        LOGINS.labels("success").inc()
        store_credentials(username, password)
        g.username = username
        _audit(username, "login", True)
        return redirect(_safe_next(request.args.get("next")))
    return render_template("login.html")


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    from flask import session
    _audit(g.username, "logout", True)
    session.clear()
    return redirect(url_for("auth.login"))


# =========================================================================== mailbox
@mail_bp.route("/")
def index():
    return redirect(url_for("mail.folder", name="inbox"))


@mail_bp.route("/mail/<name>")
@login_required
def folder(name: str):
    if name not in FOLDERS:
        abort(404)
    query = request.args.get("q", "").strip()[:200] or None
    try:
        messages = _client().list_messages(name, query=query)
    except MailError:
        log.exception("list_failed")
        flash("Could not load messages.", "error")
        messages = []
    return render_template("folder.html", folder=name, messages=messages, q=query or "")


@mail_bp.route("/mail/<name>/<uid>")
@login_required
def read(name: str, uid: str):
    if name not in FOLDERS or not uid.isdigit():
        abort(404)
    try:
        msg = _client().get_message(name, uid)
    except MailError:
        abort(404)
    safe_html = sanitize_html(msg.html) if msg.html else None
    return render_template("read.html", folder=name, msg=msg, safe_html=safe_html)


@mail_bp.route("/mail/<name>/<uid>/attachment/<int:index>")
@login_required
def attachment(name: str, uid: str, index: int):
    if name not in FOLDERS or not uid.isdigit():
        abort(404)
    try:
        filename, ctype, data = _client().get_attachment(name, uid, index)
    except MailError:
        abort(404)
    return send_file(io.BytesIO(data), mimetype="application/octet-stream",
                     as_attachment=True, download_name=secure_filename(filename) or "attachment")


@mail_bp.route("/mail/<name>/<uid>/delete", methods=["POST"])
@login_required
def delete(name: str, uid: str):
    if name not in FOLDERS or not uid.isdigit():
        abort(404)
    try:
        _client().delete_message(name, uid)
        _audit(g.username, "delete", True, uid=uid)
        flash("Message deleted.", "info")
    except MailError:
        flash("Could not delete message.", "error")
    return redirect(url_for("mail.folder", name=name))


@mail_bp.route("/compose", methods=["GET", "POST"])
@login_required
def compose():
    if request.method == "POST":
        to = request.form.get("to", "").strip()
        subject = request.form.get("subject", "").strip()[:255]
        body = request.form.get("body", "")
        recipients = [r.strip() for r in to.split(",") if r.strip()]
        if not recipients or not all(EMAIL_RE.match(r) for r in recipients) \
                or len(recipients) > 20:
            flash("Please enter 1 to 20 valid email addresses, separated by commas.", "error")
            return render_template("compose.html", to=to, subject=subject, body=body), 400
        files = [(secure_filename(f.filename) or "attachment",
                  f.mimetype or "application/octet-stream", f.read())
                 for f in request.files.getlist("attachments") if f and f.filename]
        try:
            _client().send(", ".join(recipients), subject, body, files)
        except MailError:
            MAILS_SENT.labels("failure").inc()
            log.exception("send_failed")
            flash("Message could not be sent.", "error")
            return render_template("compose.html", to=to, subject=subject, body=body), 502
        MAILS_SENT.labels("success").inc()
        _audit(g.username, "send", True, recipients=len(recipients))
        flash("Message sent.", "info")
        return redirect(url_for("mail.folder", name="sent"))

    # Prefill for reply
    return render_template("compose.html", to=request.args.get("to", ""),
                           subject=request.args.get("subject", ""), body="")


# =========================================================================== contacts
@contacts_bp.route("/", methods=["GET", "POST"])
@login_required
def contacts():
    db = current_app.extensions["db"]
    if request.method == "POST":
        name = request.form.get("name", "").strip()[:255]
        email_addr = request.form.get("email", "").strip()[:255]
        if not name or not EMAIL_RE.match(email_addr):
            flash("Name and a valid email are required.", "error")
        else:
            db.add_contact(g.username, name, email_addr)
            flash("Contact saved.", "info")
        return redirect(url_for("contacts.contacts"))
    q = request.args.get("q", "").strip()[:100]
    found = db.search_contacts(g.username, q) if q else db.list_contacts(g.username)
    return render_template("contacts.html", contacts=found, q=q)


@contacts_bp.route("/<int:contact_id>/delete", methods=["POST"])
@login_required
def delete_contact(contact_id: int):
    current_app.extensions["db"].delete_contact(g.username, contact_id)
    return redirect(url_for("contacts.contacts"))


# =========================================================================== health
@health_bp.route("/healthz")
def live():
    """Liveness: the process answers."""
    return {"status": "ok"}


@health_bp.route("/readyz")
def ready():
    """Readiness: dependencies reachable (used by Docker healthcheck + blackbox probe)."""
    import socket
    checks = {}
    try:
        current_app.extensions["db"].ping()
        checks["database"] = "ok"
    except Exception:
        checks["database"] = "fail"
    for name, host, port in (("imap", current_app.config["IMAP_HOST"],
                              current_app.config["IMAP_PORT"]),
                             ("smtp", current_app.config["SMTP_HOST"],
                              current_app.config["SMTP_PORT"])):
        try:
            socket.create_connection((host, port), timeout=2).close()
            checks[name] = "ok"
        except OSError:
            checks[name] = "fail"
    ok = all(v == "ok" for v in checks.values())
    return {"status": "ok" if ok else "degraded", "checks": checks}, (200 if ok else 503)
