# 02 — The Webmail application

## What it does

| Feature | Route | Notes |
|---|---|---|
| Login / logout | `/login`, `/logout` | Authenticates against the IMAP server (no separate user DB) |
| Inbox, Sent | `/mail/inbox`, `/mail/sent` | Unread messages in bold |
| Search | `/mail/<folder>?q=` | IMAP `SEARCH TEXT`, UTF-8 |
| Read message | `/mail/<folder>/<uid>` | HTML bodies sanitised with **nh3** |
| Attachments | `/mail/<folder>/<uid>/attachment/<n>` | Always downloaded, never rendered inline |
| Compose / reply / send | `/compose` | Multiple recipients, attachments, copy saved to Sent |
| Delete | `POST /mail/<folder>/<uid>/delete` | |
| Contacts | `/contacts/` | Stored in PostgreSQL, scoped per user |
| Health | `/healthz` (liveness), `/readyz` (DB + IMAP + SMTP) | Used by Docker and blackbox_exporter |
| Metrics | `/metrics` | Prometheus format (blocked from the outside by Nginx in Step 3) |

## Code map

```
app/
├── __init__.py        create_app(): wiring, CSRF, error pages
├── config.py          all settings from environment variables
├── routes.py          blueprints: auth, mail, contacts, health
├── mail_client.py     IMAP/SMTP client (every call = 1 trace span + 1 latency metric)
├── db.py              SQLAlchemy models: Contact, AuditEvent
├── security.py        encrypted credentials in session, HTML sanitiser, security headers
├── observability.py   Prometheus metrics, JSON logs with trace_id, OpenTelemetry setup
├── templates/         Jinja2 (autoescaped)
└── static/style.css   no inline JS/CSS → strict Content-Security-Policy possible
gunicorn.conf.py       3 workers × 4 threads, Prometheus multiprocess mode
wsgi.py                entrypoint for Gunicorn
tests/                 pytest (unit + GreenMail integration)
```

## Security baseline (the "clean" version)

The app starts **clean**, so the pipeline is green on day 1. In the demo (Step 10) we break it on purpose and watch the pipeline catch it.

| Threat | Control in the code |
|---|---|
| Stored XSS via HTML email | `nh3` allow-list sanitiser, strips `<script>`, `on*=` handlers, `javascript:` URLs and remote images |
| XSS elsewhere | Jinja2 autoescape + strict CSP (`script-src 'self'`) |
| CSRF | Flask-WTF token on every POST |
| Password theft from the cookie | IMAP password encrypted with Fernet inside an HttpOnly, SameSite, Secure cookie |
| IMAP injection | message UIDs must be digits; search text passed as an IMAP literal, never concatenated |
| Path traversal | folder names come from an allow-list; attachment names go through `secure_filename` |
| IDOR on contacts | every query is filtered by owner |
| Open redirect after login | `next` must be a local path |
| SMTP header injection | recipients validated by regex (no CR/LF) |
| Clickjacking | `X-Frame-Options: DENY` and `frame-ancestors 'none'` |
| Hard-coded secrets | `SECRET_KEY` must come from the environment; the app refuses to start without it |

## Observability built in

**Metrics** (`/metrics`):

| Metric | Type | Used for |
|---|---|---|
| `webmail_http_requests_total{method,endpoint,status}` | counter | request rate, error rate (5xx) |
| `webmail_http_request_duration_seconds{method,endpoint}` | histogram | p50/p95/p99 latency, SLO, anomaly detection |
| `webmail_http_requests_in_progress` | gauge | saturation |
| `webmail_logins_total{result}` | counter | brute-force detection (failure spike) |
| `webmail_mails_sent_total{result}` | counter | business KPI, spam-burst detection |
| `webmail_mail_backend_duration_seconds{operation}` | histogram | is the mail server the bottleneck? |
| `webmail_mail_backend_errors_total{operation}` | counter | backend incidents |
| `webmail_app_info{version}` | gauge | annotate dashboards with deployed version |

The `endpoint` label is the route **name** (`mail.read`), never the raw URL. This keeps label cardinality bounded.

**Logs.** One JSON object per line on stdout. Each line carries `trace_id` and `span_id`, so in Grafana you can jump from a log line to its trace. Security events go to the logger `webmail.audit` (`login`, `logout`, `send`, `delete`, `csrf_rejected`) and to the `audit_events` table.

**Traces.** Enabled when `OTEL_EXPORTER_OTLP_ENDPOINT` is set (Step 4). Spans: HTTP request (Flask), SQL queries (SQLAlchemy), and `mail.login` / `mail.list` / `mail.fetch` / `mail.send`.

---

## 👉 Your turn: run it locally on the VM

```bash
cd webmail-secops

# 1. Start the mail server + database
docker compose -f deploy/webmail/docker-compose.dev.yml up -d

# 2. Python environment
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

# 3. Configuration
cp .env.example .env
sed -i "s/^SECRET_KEY=.*/SECRET_KEY=$(python -c 'import secrets;print(secrets.token_hex(32))')/" .env
set -a; source .env; set +a

# 4. Tests: the 2 GreenMail integration tests now run too (they were skipped before)
pytest -v

# 5. Run the app
export PROMETHEUS_MULTIPROC_DIR=/tmp/prom
gunicorn -c gunicorn.conf.py wsgi:app
```

Open `http://<vm-ip>:8000` and log in as **alice / alice123** (also bob/bob123, carol/carol123). Then:

1. Send a mail from alice to `bob@webmail.local` with an attachment.
2. Log out, log in as bob, read it, and download the attachment.
3. Open `http://<vm-ip>:8000/metrics` and find your login and the sent mail in the counters.
4. Look at the terminal: one JSON log line per request, and `audit` lines for login/send.

### ✅ Checkpoint

- [ ] `pytest -v`: **all passed** (with GreenMail running)
- [ ] Login, send, read, attachment and contacts all work in the browser
- [ ] `/metrics` shows `webmail_logins_total` and `webmail_mails_sent_total`

### Troubleshooting

| Symptom | Fix |
|---|---|
| `RuntimeError: SECRET_KEY environment variable is required` | You forgot `set -a; source .env; set +a` |
| Login says "Mail server unavailable" | `docker compose -f deploy/webmail/docker-compose.dev.yml ps`: GreenMail must be up, ports 3143/3025 |
| Login loops back to the login page | `SESSION_COOKIE_SECURE=false` is required over plain HTTP (it becomes `true` behind HTTPS in Step 3) |
| `psycopg.OperationalError` | PostgreSQL container not ready yet; wait 5 s and retry |
| `UniqueViolation ... pg_type_typname_nsp_index` at startup | Fixed in `app/db.py`: several workers raced to create the tables on a fresh DB; now serialised with a PostgreSQL advisory lock |

**Verification done before delivery:** unit tests (18) pass; the IMAP/SMTP client was tested end to end against a real IMAP server (login, bad password, send with attachment, UTF-8 search, Sent folder, delete); the full app was run under Gunicorn with 3 workers, CSRF on, and metrics aggregated across workers. GreenMail itself couldn't be pulled in my sandbox, so the 2 GreenMail tests will run for the first time on your VM.
