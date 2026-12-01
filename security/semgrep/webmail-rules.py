# Test cases for webmail-rules.yml  (run: semgrep --test security/semgrep)
# This file is never imported; it only feeds Semgrep's rule tests.
import ssl

import markupsafe
import requests
from flask import Flask, request, send_file
from sqlalchemy import text
from werkzeug.utils import secure_filename

app = Flask(__name__)


def sqli(conn, q):
    # ruleid: webmail-sqli-raw-sql-string-building
    conn.execute(text(f"SELECT * FROM contacts WHERE name LIKE '%{q}%'"))
    # ruleid: webmail-sqli-raw-sql-string-building
    conn.execute(text("SELECT * FROM contacts WHERE owner = '" + q + "'"))
    # ruleid: webmail-sqli-raw-sql-string-building
    conn.execute(text("SELECT * FROM contacts WHERE owner = '%s'" % q))
    # ok: webmail-sqli-raw-sql-string-building
    conn.execute(text("SELECT * FROM contacts WHERE owner = :o"), {"o": q})


def imap(conn, uid, q):
    # ruleid: webmail-imap-command-injection
    conn.uid("FETCH", f"{uid}", "(RFC822)")
    # ruleid: webmail-imap-command-injection
    conn.uid("SEARCH", None, 'TEXT "' + q + '"')
    # ok: webmail-imap-command-injection
    conn.uid("FETCH", uid, "(RFC822)")


def xss(body):
    # ruleid: webmail-markup-on-variable
    return markupsafe.Markup(body)


def xss_ok():
    # ok: webmail-markup-on-variable
    return markupsafe.Markup("<br>")


@app.route("/download")
def traversal():
    name = request.args.get("file")
    # ruleid: webmail-path-traversal-from-request
    return send_file("/data/attachments/" + name)


@app.route("/download-ok")
def traversal_ok():
    name = secure_filename(request.args.get("file"))
    # ok: webmail-path-traversal-from-request
    return send_file("/data/attachments/" + name)


class Config:
    # ruleid: webmail-hardcoded-secret-key
    SECRET_KEY = "super-secret-dev-key"
    # ruleid: webmail-csrf-protection-disabled
    WTF_CSRF_ENABLED = False


class TestConfig(Config):
    # ok: webmail-hardcoded-secret-key
    SECRET_KEY = "test-only"
    # ok: webmail-csrf-protection-disabled
    WTF_CSRF_ENABLED = False


def tls():
    # ruleid: webmail-tls-verification-disabled
    requests.get("https://example.com", verify=False)
    # ruleid: webmail-tls-verification-disabled
    ssl._create_unverified_context()


# ruleid: webmail-flask-debug-enabled
app.run(debug=True)
