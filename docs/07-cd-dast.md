# 07 — Continuous deployment, DAST with OWASP ZAP, security in Grafana

## The complete chain

```mermaid
flowchart LR
  subgraph GH["GitHub-hosted runners"]
    T[tests · SAST · SCA<br/>secrets · image scan] --> G[[Security gate]] --> P[publish<br/>ghcr.io/…:sha-xxxx]
  end
  subgraph WSL["Your machine (self-hosted runner, label webmail-test)"]
    P --> D[deploy.sh<br/>pull · compose up · smoke test]
    D -->|smoke test fails| RB1[↩ rollback to last good]
    D --> Z[dast.sh<br/>ZAP authenticated full scan<br/>through Nginx/TLS]
    Z --> DG[[DAST gate<br/>same policy]]
    DG -->|passed| PR[✅ promote:<br/>last-good-image]
    DG -->|blocked| RB2[↩ rollback to last good]
    DG --> PG[(Pushgateway)] --> PROM[(Prometheus)] --> GR[Grafana<br/>Security posture]
  end
```

| Piece | File | What it does |
|---|---|---|
| Deploy | `deploy/scripts/deploy.sh` | Pulls the image by its **commit tag**, `docker compose up --wait`, smoke test (login page through Nginx, readiness = DB + IMAP + SMTP, running version = expected version). **Automatic rollback** to the last good image on failure |
| DAST | `deploy/scripts/dast.sh` | Logs in like a browser (CSRF token + Referer), hands the session cookie to ZAP, then runs a **ZAP full scan** (spider + active scan) against `https://nginx` from inside the `monitoring` network |
| DAST gate | `security/gate.py --require zap.json` | Same `policy.yml`, category `dast`: High → block (rollback), Medium → warn |
| Metrics | `deploy/scripts/push-metrics.sh` | Pushes gate results, DAST results and the deployment (version + time) to the Pushgateway |
| Dashboard | `webmail-security.json` | **Security posture**: gate and DAST status, blocking/accepted findings, exceptions, findings by tool and over time, live attack signals (failed logins, 429, 421, CSRF) |
| Annotations | all dashboards | A vertical marker **"Deployed sha-xxxx"** on every graph: performance changes line up with releases |

### Releases and rollback
`~/.webmail-secops/last-good-image` = the last image that passed **smoke test + DAST**. A new image is deployed as a *candidate*. It only becomes "last good" once ZAP's results pass the gate. Otherwise the previous good image is redeployed automatically and the run turns red, so a failed release never stays online.

### Security of the self-hosted runner (talking point)
A self-hosted runner executes workflow code **on your machine**. On a public repository, anyone could open a PR that tries to run code on it. Mitigations:
1. `deploy` and `dast` run **only** for `push` on `main`. Pull Requests never reach the self-hosted runner.
2. `main` is protected (Step 6), so nothing lands there without the gate.
3. Fork PRs need **your approval** before any workflow runs (repository setting below).
4. Secrets (`SECRET_KEY`, `POSTGRES_PASSWORD`) live in the GitHub **environment `test`**, restricted to the `main` branch.
5. The runner has no inbound port; it connects out to GitHub.

---

## 👉 Your turn

### 1. Copy the files on a branch
```bash
cd ~/webmail-secops && git checkout main && git pull
git checkout -b step7-cd-dast
unzip -o /mnt/c/Users/belta/Downloads/step7.zip -d ~/webmail-secops
git status
```

### 2. Update the monitoring stack (Pushgateway + Security dashboard)
```bash
cd ~/webmail-secops/deploy/observability
docker compose up -d                 # starts the new pushgateway
docker compose restart prometheus    # reloads prometheus.yml (new scrape job)
sleep 10 && curl -s localhost:9091/-/ready && echo
```
Prints `OK`. In Grafana: **Dashboards → Webmail → Webmail – Security posture** (empty until the first pipeline run).

### 3. GitHub settings (once)

**a) Environment `test` with the secrets.** Print your current values (they must match the existing database):
```bash
grep -E '^(SECRET_KEY|POSTGRES_PASSWORD)=' ~/webmail-secops/deploy/webmail/.env
```
GitHub → **Settings** → **Environments** → **New environment** → name `test` → **Configure environment**:
- **Deployment branches and tags** → *Selected branches and tags* → **Add deployment branch or tag rule** → `main`
- **Environment secrets** → **Add environment secret**: `SECRET_KEY` = the value printed above, then `POSTGRES_PASSWORD` = the value printed above

**b) Fork PRs need approval.** **Settings** → **Actions** → **General** → *Approval for running fork pull request workflows from contributors* → **Require approval for all external contributors** → **Save**.

### 4. Install the self-hosted runner (on WSL)
GitHub → **Settings** → **Actions** → **Runners** → **New self-hosted runner** → **Linux**, **x64**. GitHub shows two blocks of commands (*Download* and *Configure*) with a one-time token. In Ubuntu:
```bash
mkdir -p ~/actions-runner && cd ~/actions-runner
# paste the "Download" commands from GitHub (curl ... tar xzf ...)
# paste the "Configure" command (./config.sh --url ... --token ...), then answer:
#   runner group      -> Enter (Default)
#   runner name       -> wsl-webmail
#   additional labels -> webmail-test        <== important
#   work folder       -> Enter (_work)
sudo ./svc.sh install && sudo ./svc.sh start      # runs as a background service
sudo ./svc.sh status | head -5
```
On GitHub, **Settings → Actions → Runners** shows **wsl-webmail · Idle** with labels `self-hosted, Linux, X64, webmail-test`.

### 5. Push, PR, merge
```bash
cd ~/webmail-secops
git add -A
git commit -m "Step 7: CD to test (self-hosted), authenticated ZAP DAST, rollback, security dashboard"
git push -u origin step7-cd-dast
```
Open the PR → wait for **Security gate** ✅ → **Merge**. On `main` the pipeline now runs:
`… → gate → publish → Deploy to test → DAST (OWASP ZAP)`. The ZAP job takes about **10–20 minutes**.

### 6. Verify
| Check | Where | Expected |
|---|---|---|
| Deployment | Actions run → **Deploy to test** → Summary | `🚀 Deployed to test` + image `sha-xxxxxxx` |
| Version running | `docker compose -p webmail exec app python3 -c "import os;print(os.environ['APP_VERSION'])"` | the same `sha-xxxxxxx` |
| ZAP report | Run → **Artifacts** → `dast-report` → open `zap.html` | Alerts grouped by risk |
| DAST gate | Run Summary → `🕷️ DAST: OWASP ZAP` | PASSED (or the High alerts that blocked it) |
| Promotion | `cat ~/.webmail-secops/last-good-image` | the new image |
| Grafana | **Security posture** | Gate + DAST status, findings by tool, last deployment |
| Annotation | **Performance & UX**, Last 6 hours | Vertical marker "Deployed sha-xxxxxxx" |
| Attack traffic | Security posture → *Rejected host names / CSRF*, Performance → 4xx | ZAP's attacks are visible as they happened |

> From now on the **pipeline** deploys the webmail. To inspect it manually use `docker compose -p webmail ps` / `docker compose -p webmail logs app` from any folder. Avoid `docker compose up` from your own clone, which would replace the pipeline's deployment with a local build.

### Troubleshooting
| Symptom | Fix |
|---|---|
| Deploy job stays *Queued* | Runner offline (`sudo ~/actions-runner/svc.sh status`) or label `webmail-test` missing |
| `SECRET_KEY is not set` | Environment `test` secrets missing, or a typo in their names |
| App unhealthy / DB auth errors after deploy | `POSTGRES_PASSWORD` secret differs from the one the `pgdata` volume was created with: use the value from your `.env` |
| `permission denied ... docker.sock` | The runner user isn't in the `docker` group: `sudo usermod -aG docker $USER`, then `sudo ./svc.sh stop && sudo ./svc.sh start` |
| `DAST login failed (HTTP 429)` | Rate limit: the job uses `600r/m` unless the environment variable `LOGIN_RATE_LIMIT` says otherwise |
| `DAST login failed (HTTP 421)` | Host name not allowed: keep `nginx` and `localhost` in `SERVER_NAMES` |
| ZAP job takes > 30 min | Normal on first run (image download ~1 GB); later runs reuse it |
| Security dashboard empty | Pushgateway not running (step 2) or no pipeline run on `main` yet |

## 7.1 Triage of the first DAST scan

First authenticated full scan (run #26, image `sha-8d329e5`): **DAST gate PASSED**. ZAP raised 0 High, 2 Medium, 3 Low and 8 Informational alert types. During the 20-minute attack the app answered a handful of requests with **500** (too few to move the *Error rate* stat panel, but ZAP caught them; see 90022).

| ZAP rule | Risk | Verdict | Action |
|---|---|---|---|
| 40025 Proxy Disclosure | Medium | True positive (low impact): `TRACE`/`OPTIONS` probes went through nginx to Gunicorn, so the two layers could be fingerprinted | nginx answers every method other than `GET`/`HEAD`/`POST` itself with **405** |
| 10055 CSP: Failure to Define Directive with No Fallback | Medium | True positive: `base-uri` has no `default-src` fallback | CSP adds `base-uri 'none'` and `object-src 'none'` |
| 90004 Cross-Origin-{Opener,Resource,Embedder}-Policy missing | Low | True positive (defence in depth) | Headers `COOP: same-origin`, `CORP: same-origin`, `COEP: require-corp` (every resource is self-hosted) |
| 90022 Application Error Disclosure on `/mail/inbox`, `/mail/inbox/<uid>` | Low | **True positive, a real bug.** Evidence `HTTP/1.1 500 INTERNAL SERVER ERROR`. App logs showed two causes under attack load: (1) `imaplib.IMAP4.abort: LOGOUT => socket error: EOF` when GreenMail had already closed the socket, (2) `AttributeError: 'int' object has no attribute 'decode'` when a FETCH answer had no literal (message deleted by ZAP between SEARCH and FETCH) | `mail_client.py`: LOGOUT is best effort, every `imaplib`/socket failure becomes `MailError` (404 or flash message, never 500), FETCH answers are parsed defensively. Regression tests in `tests/test_mail_client.py` |
| 10031 User Controllable HTML Element Attribute | Info | False positive: `/compose?subject=…&to=…` echoes values into `value="…"`, but Jinja2 auto-escapes them | None; covered by the Semgrep rule against `\|safe` |
| 10015 / 10049 cache directives | Info | Intended: dynamic pages send `Cache-Control: no-store`, `/static/` is cacheable for 1 h | None |
| 10104, 10111, 10112, 90027 | Info | Informational: ZAP identified the login form, the session cookie and the user-agent variations | None |

**Second scan (run #28).** 10055, 90004 and 90022 were gone. 40025 was still reported: the new nginx template was in the checkout, but nginx renders templates **only when its container starts**, and `docker compose up` does not notice a changed bind-mounted file. Fix: `deploy.sh` passes a hash of `nginx/templates` as `NGINX_CONFIG_HASH`, so compose recreates nginx whenever its config changes, and the smoke test now asserts `OPTIONS /login → 405`. Another lesson: test the *running* configuration, not the repository.

**Third scan (run #30): blocked, then rolled back automatically.** The new nginx config was live (`OPTIONS blocked: HTTP 405` in the smoke test), but ZAP raised a **High** alert, *40018 SQL Injection* on the `password` field of `POST /login`, with confidence Medium and no evidence string. The DAST gate blocked `sha-52cc07a` and the pipeline rolled back to `sha-44c67d1`: the rollback path working for real.

Triage showed a **false positive**: the password is never used in SQL. It only goes to the IMAP server (`imaplib` LOGIN), and the audit row written at login stores the username through SQLAlchemy bound parameters. ZAP's blind-injection heuristic compares responses, and under attack load `/login` legitimately answers 401 (bad credentials), 503 (IMAP connection dropped) or 429 (rate limit). Decision: risk-acceptance entry **EXC-2026-001** in `security/exceptions.yml`, scoped to rule 40018 **on this URL only**, valid 30 days. The same rule on any other URL still blocks (unit test `test_repository_exception_accepts_the_login_sqli_false_positive`). Exceptions for DAST rules are only checked for staleness by the DAST gate, because the CI gate has no ZAP report.

ZAP 40025 *Proxy Disclosure* is still reported even with `OPTIONS`/`TRACE` answered by nginx: ZAP also infers the proxy chain from other response differences. The exposed information (there is a reverse proxy in front of an application server) is part of the documented architecture and gives an attacker nothing actionable. It stays a Medium `warn`, visible in every summary, with no exception needed.

ZAP 90027 *Cookie Slack Detector* (Low in this scan): removing the session cookie changes the response (redirect to `/login`). That is the intended behaviour of an authenticated app, so it's a false positive, kept as `report`.

**Lesson:** a Low alert hid a real robustness bug. "Not blocking" never means "not worth reading".

Low and Info alerts are `report` in `security/policy.yml`, and Medium alerts are `warn`: none needed a risk-acceptance exception. Fixes are verified by the next pipeline run: the alert must disappear from the DAST summary and from the *DAST alerts by risk* panel.
