# 03 — Containerisation: Docker image, Nginx (HTTPS), Compose stack

## What we build

```mermaid
flowchart LR
  U[Browser] -- "HTTP :80 → 301" --> N
  U -- "HTTPS :443" --> N[nginx<br/>TLS · rate limit · JSON logs]
  N -- frontend net --> A[app<br/>Gunicorn · non-root · read-only FS]
  A -- "backend net (internal)" --> G[(GreenMail)]
  A -- "backend net (internal)" --> P[(PostgreSQL<br/>volume pgdata)]
  M{{monitoring net<br/>shared with Step 4}} -.- N
  M -.- A
```

| File | Purpose |
|---|---|
| `Dockerfile` | Multi-stage build: dependencies installed in a builder stage and copied into a clean `python:3.12-slim`. Runs as user `app`, has a built-in healthcheck, and no compilers in the final image |
| `.dockerignore` | Only `app/`, `wsgi.py`, `gunicorn.conf.py` and `requirements.txt` go into the image: no `.env`, `.git` or tests |
| `deploy/webmail/docker-compose.yml` | The 4-service stack |
| `deploy/webmail/.env.example` | Stack settings and secrets template (`.env` is git-ignored) |
| `deploy/webmail/nginx/templates/*.template` | Nginx config, rendered at start-up with `HTTPS_PORT` and `LOGIN_RATE_LIMIT` |
| `deploy/webmail/nginx/gen-cert.sh` | Self-signed TLS certificate for the test environment |

## Security hardening (talking points for the report)

| Layer | Measure |
|---|---|
| Image | Slim base, multi-stage, non-root `USER app`, source owned by root (the app can't modify its own code) |
| Container | `read_only: true` + `tmpfs /tmp`, `cap_drop: ALL`, `no-new-privileges`, CPU/RAM limits |
| Network | 3 segmented networks; DB and mail server on an **internal** network (no internet, not reachable from the host) |
| Secrets | Only in `.env` (git-ignored); Compose refuses to start if `SECRET_KEY` or `POSTGRES_PASSWORD` is missing |
| TLS | HTTPS only, HTTP → 301; TLS 1.2/1.3; HSTS; session cookie `Secure` |
| Edge | `/metrics` blocked from outside (404); `POST /login` rate-limited per IP (429); 11 MB body limit; `server_tokens off` |
| Proxy trust | The app trusts exactly **one** hop of `X-Forwarded-For`/`-Proto` (`TRUST_PROXY=true`), so client IPs in the audit logs are real and can't be spoofed with an extra header |
| Logs | Nginx JSON access logs (status, latency, upstream time, `request_id`); the app's JSON logs, rotated by Docker (3 × 10 MB) |

### Two bugs found while building this step (worth mentioning in the report)
1. **Startup race:** several Gunicorn workers created the tables at the same time on a fresh PostgreSQL (`UniqueViolation`). Fixed with a PostgreSQL advisory lock in `db.py`. In a forced test, the old code crashed in 20/20 trials and the new code in 0/20.
2. **CSRF over HTTPS:** Flask-WTF requires a same-origin `Referer` on HTTPS POSTs, but the app sent `Referrer-Policy: no-referrer`, so every form would have been rejected behind Nginx. Fixed with `same-origin`. Covered by a regression test.

---

## 👉 Your turn (in Ubuntu)

### 0. Stop the development containers from Step 2
Do this **before** copying the new files: the dev Compose project gets renamed to `webmail-dev`.
```bash
cd ~/webmail-secops
docker compose -f deploy/webmail/docker-compose.dev.yml down
```

### 1. Copy the Step 3 files into the repo
```bash
unzip -o /mnt/c/Users/belta/Downloads/step3.zip -d ~/webmail-secops
cd ~/webmail-secops
git status            # shows the new and modified files
```

### 2. Run the tests (dev mail server + DB)
```bash
docker compose -f deploy/webmail/docker-compose.dev.yml up -d
source .venv/bin/activate
set -a; source .env; set +a
pytest -q             # expected: 24 passed
docker compose -f deploy/webmail/docker-compose.dev.yml down
```

### 3. Configure the stack
```bash
cd deploy/webmail
cp .env.example .env
sed -i "s/^SECRET_KEY=.*/SECRET_KEY=$(python3 -c 'import secrets;print(secrets.token_hex(32))')/" .env
sed -i "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$(python3 -c 'import secrets;print(secrets.token_urlsafe(24))')/" .env
bash nginx/gen-cert.sh
```

### 4. Build and start
```bash
docker compose up -d --build
docker compose ps
```
After 20–30 s, all 4 services should be **running**, and `app`, `nginx`, `postgres` and `greenmail` should show **(healthy)**.

### 5. Verify

| Check | Command / action | Expected |
|---|---|---|
| HTTPS works | Open **https://localhost** in your browser (accept the self-signed certificate warning: *Advanced → Continue*) | Login page; log in as alice/alice123, send a mail |
| HTTP redirects | `curl -sI http://localhost \| head -3` | `301` with `Location: https://localhost:443/` |
| Metrics hidden | `curl -sk -o /dev/null -w '%{http_code}\n' https://localhost/metrics` | `404` |
| Metrics still reachable internally | `docker compose exec app python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8000/metrics').read()[:200])"` | Prometheus text |
| Brute-force limit | `for i in $(seq 1 10); do curl -sk -o /dev/null -w '%{http_code} ' -X POST https://localhost/login; done; echo` | `400 400 400 400 400 400 429 429 429 429` |
| Non-root | `docker compose exec app id` | `uid=...(app)` not `root` |
| Read-only FS | `docker compose exec app touch /app/hack` | `Read-only file system` |
| DB isolated | `nc -zv localhost 5432` | Connection refused (not published) |
| JSON logs | `docker compose logs nginx --tail 3` and `docker compose logs app --tail 3` | One JSON object per line |
| Resources | `docker stats --no-stream` | app limited to 512 MiB |

### 6. Commit
```bash
cd ~/webmail-secops
git add -A
git status            # make sure deploy/webmail/.env and nginx/certs are NOT listed
git commit -m "Step 3: Dockerfile, Nginx HTTPS reverse proxy, hardened Compose stack"
git push
```

### Useful commands
```bash
docker compose logs -f app          # follow app logs
docker compose restart app
docker compose down                 # stop (keeps the DB volume)
docker compose down -v              # stop AND delete the DB volume
```

### Troubleshooting

| Symptom | Fix |
|---|---|
| `SECRET_KEY must be set in deploy/webmail/.env` | You're not in `deploy/webmail`, or `.env` wasn't created (step 3) |
| `bind: address already in use` on 80/443 | Another program uses the port: set `HTTP_PORT=8080` and `HTTPS_PORT=8443` in `.env`, then open https://localhost:8443 |
| nginx keeps restarting: `cannot load certificate` | Run `bash nginx/gen-cert.sh` |
| Browser login says "Invalid or expired form" | Clear cookies for localhost (old cookie from the HTTP version on port 8000) |
| `app` unhealthy | `docker compose logs app`: usually the DB password changed while the old `pgdata` volume is still there → `docker compose down -v` then `up -d` |
