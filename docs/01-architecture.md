# 01 — Technical Architecture

> Integrated platform for application security, user-experience monitoring and performance supervision of a Webmail application.

## 1. Design principles

1. **One chain, not two projects.** Security findings and runtime telemetry land in the **same** observability backend (Prometheus + Loki + Grafana). A vulnerability found in CI and a latency spike in production show up on the same dashboards and use the same alerting path.
2. **Shift-left + shield-right.** Static checks (SAST, SCA, secrets, image scan) run on every commit/PR. Dynamic checks (DAST, load tests) and continuous monitoring run against the deployed app.
3. **Policy as code.** Blocking rules live in versioned files (`security/policy.yml`, `security/exceptions.yml`) and are enforced by a small gate script. Nobody decides by hand.
4. **Everything reproducible.** The whole runtime stack is one `docker compose up` on a single VM. The whole security chain is one GitHub Actions workflow.
5. **Open-source only.** No paid licences are required.

## 2. Overview

```mermaid
flowchart LR
  subgraph DEV["① Development & source code (GitHub)"]
    DEVX[Developer] -->|commit / PR / push main| GH[(GitHub repo)]
    GH --> GHA{{GitHub Actions}}
    GHA --> T[Unit tests<br/>pytest]
    GHA --> SAST[SAST<br/>Semgrep + Bandit]
    GHA --> SCA[SCA<br/>pip-audit + Trivy fs]
    GHA --> SEC[Secrets<br/>Gitleaks]
    GHA --> IMG[Build image +<br/>Trivy image scan]
    T & SAST & SCA & SEC & IMG --> GATE[[Security gate<br/>policy.yml]]
    GATE -->|pass| CD[Deploy job<br/>self-hosted runner]
    GATE -->|fail| BLOCK[❌ PR blocked<br/>report + notification]
  end

  subgraph RUN["② Webmail – test/production VM (Docker Compose)"]
    CD --> NGINX[Nginx<br/>reverse proxy]
    NGINX --> APP[Flask Webmail<br/>Gunicorn]
    APP --> MAIL[(GreenMail<br/>IMAP/SMTP)]
    APP --> DB[(PostgreSQL<br/>sessions / contacts)]
    ZAP[OWASP ZAP<br/>DAST] -.attacks.-> NGINX
    K6[k6<br/>load generator] -.load.-> NGINX
  end

  subgraph OBS["③ Analysis, visualisation & alerting"]
    PROM[(Prometheus)]
    LOKI[(Loki)]
    TEMPO[(Tempo)]
    ALLOY[Grafana Alloy<br/>collector]
    AM[Alertmanager]
    GRAF[Grafana<br/>dashboards]
    PROM --> AM --> NOTIF[📣 Notifications<br/>Discord/Slack/Email]
    PROM & LOKI & TEMPO --> GRAF
  end

  APP -- /metrics --> PROM
  APP -- OTLP traces --> ALLOY --> TEMPO
  APP & NGINX -- logs --> ALLOY --> LOKI
  NODE[node_exporter] --> PROM
  CADV[cAdvisor] --> PROM
  BBX[blackbox_exporter<br/>synthetic checks] --> PROM
  K6 -- remote write --> PROM
  GATE -- findings metrics --> PGW[Pushgateway] --> PROM
  ZAP -- findings metrics --> PGW
  GATE -- failure --> NOTIF
```

## 3. The three blocks

### Block ① — Development & source code management

| Stage | Tool | Trigger | Output |
|---|---|---|---|
| Source control | GitHub, protected `main`, required status checks | — | PRs can't merge if the gate fails |
| Unit / integration tests | `pytest` + coverage | PR, push | JUnit XML, coverage report |
| SAST | **Semgrep** (OWASP Top 10 + custom Flask rules) + **Bandit** (Python-specific) | PR, push | SARIF → GitHub Code Scanning + JSON for gate |
| SCA | **pip-audit** (PyPI advisory DB) + **Trivy fs** (OS + language deps, licences) | PR, push, nightly | JSON / SARIF |
| Secret scanning | **Gitleaks** (full history on push to main, diff on PR) | PR, push | SARIF |
| Containerisation | Docker multi-stage build, non-root user, pushed to **GHCR** | push main | Signed, tagged image (`sha-<commit>`) |
| Image scan | **Trivy image** | after build | JSON / SARIF |
| Security gate | `security/gate.py` reads every report and applies `policy.yml` | after scans | pass/fail + Markdown summary + metrics |
| Deployment | `docker compose pull && up -d` on the VM, through a **self-hosted runner** | gate passed, `main` only | New version live |
| DAST | **OWASP ZAP** baseline (PR) / full + authenticated scan (main) | after deploy | HTML + JSON report, findings → gate |
| Load test | **k6** scenarios (login, inbox, read, send) | after DAST, or manual | Metrics in Prometheus |

### Block ② — Webmail in the test/production environment

| Component | Role | Telemetry exposed |
|---|---|---|
| **Nginx** | TLS termination, reverse proxy, security headers, rate limiting | JSON access logs (status, latency, upstream time) |
| **Flask Webmail** (Gunicorn) | Login, inbox, read, compose/send, search, contacts, attachments | `/metrics` (RED metrics: rate, errors, duration per route; business metrics: logins OK/KO, mails sent), OpenTelemetry traces, structured JSON logs |
| **GreenMail** | Lightweight IMAP/SMTP server with pre-created test users | — |
| **PostgreSQL** | Contacts, user preferences, audit log | via postgres_exporter (optional) |

The webmail is deliberately simple, and that is a feature: we control every line. We can plant realistic vulnerabilities (SQLi in search, stored XSS in mail body rendering, path traversal in attachments, hard-coded secret, vulnerable dependency) and instrument each request end-to-end.

### Block ③ — Analysis, visualisation & alerting

| Need | Tool | Why |
|---|---|---|
| Infrastructure metrics (CPU, RAM, disk, net) | **node_exporter** (host) + **cAdvisor** (per container) | Standard and lightweight |
| Application metrics | **Prometheus** scraping `/metrics` | Pull model, PromQL for SLOs and anomaly rules |
| Availability / UX from the outside | **blackbox_exporter** (HTTP probes on `/login`, TLS expiry) | Synthetic monitoring = what the user sees |
| Logs | **Grafana Alloy** → **Loki** | Alloy is Grafana's current unified collector (it replaces Promtail and can also receive OTLP) |
| Traces | OpenTelemetry SDK → Alloy → **Tempo** | Follow one request through Nginx → Flask → IMAP/SMTP → DB |
| Security findings over time | `gate.py` / ZAP → **Pushgateway** → Prometheus | Puts security on the same dashboards as performance: the core integration point |
| Load-test results | k6 → Prometheus remote-write | Compare latency under load against CPU/RAM in one view |
| Dashboards | **Grafana** (provisioned as code) | 4 dashboards: *Security posture*, *Availability & SLO*, *Performance & UX*, *Infrastructure* |
| Anomaly detection | Prometheus recording + alert rules (z-score on latency/error rate, sudden 4xx/5xx bursts, login-failure spikes) | No extra ML stack. Explainable and easy to demonstrate |
| Alerting | **Alertmanager** → Discord/Slack webhook or email | Same channel for security-gate failures and runtime incidents |

## 4. Security policy (risk-based blocking)

Defined in `security/policy.yml` and enforced by `security/gate.py`:

| Finding source | Critical | High | Medium | Low/Info |
|---|---|---|---|---|
| Secrets (Gitleaks) | ❌ block | ❌ block | ❌ block | ❌ block |
| SAST (Semgrep/Bandit) | ❌ block | ❌ block | ⚠️ warn | ℹ️ report |
| SCA (pip-audit/Trivy) | ❌ block | ❌ block *if a fix exists* | ⚠️ warn | ℹ️ report |
| Container image (Trivy) | ❌ block | ⚠️ warn | ℹ️ report | ℹ️ report |
| DAST (ZAP) | ❌ block promotion / rollback | ❌ block promotion | ⚠️ warn | ℹ️ report |

**Risk acceptance.** A finding can be accepted temporarily in `security/exceptions.yml` with an ID, a justification, an owner and an **expiry date**. Expired exceptions block again automatically. Every gate run publishes counts by severity/tool/status, so the *Security posture* dashboard shows the trend over time.

## 5. Pipeline triggers

| Event | Jobs |
|---|---|
| Push on a feature branch | tests, SAST, SCA, secrets |
| Pull Request → `main` | above + image build/scan + gate (required check) + ZAP baseline on an ephemeral stack |
| Push / merge on `main` | full chain + deploy to VM + ZAP full scan + k6 smoke test |
| Nightly schedule | SCA + image rescan (new CVEs on unchanged code) |
| Manual (`workflow_dispatch`) | k6 load test with chosen profile (smoke / load / stress / spike) |

## 6. Deployment topology

A single Linux VM (Ubuntu 22.04/24.04, **4 vCPU / 8 GB RAM / 40 GB disk** recommended) runs:

- `docker compose` project **webmail**: nginx, app, greenmail, postgres
- `docker compose` project **observability**: prometheus, alertmanager, pushgateway, grafana, loki, tempo, alloy, node_exporter, cAdvisor, blackbox_exporter
- the **GitHub Actions self-hosted runner** (so deploy, DAST and k6 reach the app without exposing it publicly)

Both projects share a Docker network (`monitoring`) so collectors can reach the app.

## 7. Repository layout

```
webmail-secops/
├── .github/workflows/        # ci.yml, cd.yml, nightly.yml, loadtest.yml
├── app/                      # Flask webmail source
├── tests/                    # pytest
├── Dockerfile
├── requirements.txt
├── deploy/
│   ├── webmail/              # docker-compose.yml, nginx config
│   └── observability/        # prometheus/, alertmanager/, loki/, tempo/, alloy/, grafana/
├── security/
│   ├── policy.yml            # blocking thresholds
│   ├── exceptions.yml        # time-boxed risk acceptance
│   ├── gate.py               # decision engine
│   ├── semgrep/              # custom rules
│   └── zap/                  # ZAP rules & auth context
├── loadtest/k6/              # scenarios
├── demo/                     # scripts to replay the validation scenario
└── docs/                     # this documentation
```

## 8. Mapping to the requirements

| Functional need (cahier des charges) | Covered by |
|---|---|
| 1. Git integration | GitHub + Actions triggers + branch protection |
| 2. SAST | Semgrep + Bandit |
| 3. SCA | pip-audit + Trivy fs |
| 4. Secret scanning | Gitleaks |
| 5. DAST | OWASP ZAP |
| 6. Vulnerability & risk management | gate.py + exceptions.yml + GitHub Code Scanning + Security dashboard |
| 7. Automatic decision rules | policy.yml |
| 8. Infrastructure supervision | node_exporter, cAdvisor |
| 9. Application monitoring | Prometheus app metrics, OpenTelemetry traces, blackbox probes |
| 10. Log centralisation | Alloy + Loki |
| 11. Dashboards | Grafana (4 provisioned dashboards) |
| 12. Alerting & incidents | Alertmanager + anomaly rules + notifications |

| Validation scenario step | Where it happens |
|---|---|
| 1–3 Inject vuln, commit, auto-trigger | `demo/inject-vuln.sh`, GitHub Actions |
| 4–6 SAST, classify, report + block | Semgrep/Bandit → gate.py → PR check fails + notification |
| 7 Deploy to test | cd.yml on self-hosted runner |
| 8 DAST with ZAP | cd.yml `dast` job |
| 9 Load generation | k6 (`loadtest.yml`) |
| 10 CPU/RAM/latency in Grafana | *Performance & UX* + *Infrastructure* dashboards |

## 9. Alternatives considered

| Choice | Alternative | Why not (for this project) |
|---|---|---|
| GitHub Actions | GitLab CI self-hosted / Jenkins | More infrastructure to run; GitHub gives Code Scanning (SARIF) UI for free |
| Custom Flask webmail | Roundcube / SnappyMail | Harder to instrument (PHP traces), and vulnerabilities would be planted in third-party code |
| Docker Compose | Kubernetes | Too much operational overhead for one VM; the architecture maps 1:1 to K8s later |
| gate.py + exceptions | DefectDojo | DefectDojo is excellent but heavy (another DB + workers). Can be added as an extension |
| Prometheus rules for anomalies | ML (Prophet, etc.) | Rule-based z-scores are explainable and easy to demo; ML is optional |
| Loki | ELK | Loki is much lighter and native to Grafana |
