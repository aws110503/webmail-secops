# webmail-secops

Integrated DevSecOps + Observability platform around a simplified Webmail.

- **Security (shift-left):** SAST, SCA, secret scanning, image scan, policy gate, DAST, all in GitHub Actions.
- **Observability (shield-right):** metrics, logs, traces, synthetic checks, dashboards, anomaly alerts, with Prometheus, Loki, Tempo and Grafana.
- **One architecture:** security findings and runtime telemetry share the same dashboards and alerting path.

See [`docs/01-architecture.md`](docs/01-architecture.md).

## Roadmap

| Step | Content | Status |
|---|---|---|
| 1 | Architecture & repository layout | ✅ |
| 2 | Flask webmail + GreenMail + PostgreSQL, instrumented (metrics/logs/traces), tests | ✅ |
| 3 | Containerisation (Dockerfile, Nginx HTTPS, hardened compose stack) | ✅ |
| 4 | Observability stack (Prometheus, exporters, Alloy, Loki, Tempo, Grafana) | ✅ |
| 5 | CI: tests, SAST, SCA, secrets, image build & scan | ✅ |
| 6 | Security gate, risk exceptions, distroless image, publish to GHCR, branch protection | ✅ |
| 7 | CD to test (self-hosted runner), authenticated ZAP DAST, rollback, security dashboard | ✅ |
| 8 | k6 load tests + performance/UX dashboards ([docs](docs/08-load-testing.md)) | ✅ |
| 9 | Alerting, anomaly detection, Discord notifications ([docs](docs/09-alerting.md)) | ✅ |
| 10 | Demo scripts, final documentation, presentation ([demo](docs/10-demo.md)) | 🚧 |

## Prerequisites

- A GitHub account and an empty repository
- A Linux VM (4 vCPU / 8 GB RAM) with Docker Engine + Compose plugin
- A Discord or Slack webhook (for notifications)
