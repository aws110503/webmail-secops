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
