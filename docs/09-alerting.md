# 09 — Alerting, anomaly detection and Discord notifications

## Goal

Dashboards only help when someone is looking at them. Alerting turns the signals from Steps 4–8 into **notifications that a human acts on**: the service is down, an SLO is being missed, someone is guessing passwords, a release was rolled back, or the monitoring itself has gone blind.

```mermaid
flowchart LR
  subgraph Signals
    APP[app /metrics] --> P
    BB[blackbox probes] --> P
    NODE[node-exporter / cAdvisor] --> P
    CI[pipeline -> Pushgateway] --> P
    NG[Nginx JSON logs] --> L
  end
  P[(Prometheus<br/>recording + alerting rules)] -->|alerts| AM
  L[(Loki ruler<br/>log-based rules)] -->|alerts| AM
  AM[Alertmanager<br/>group · route · inhibit · silence] -->|webhook| D[Discord channel]
  AM --> G[Grafana<br/>Alerting UI + Alerts dashboard]
  P --> G
```

| Piece | File | Role |
|---|---|---|
| Recording rules | `prometheus/rules/recording.yml` | Pre-computed SLIs (`webmail:http_errors5xx:ratio_rate5m`, `webmail:http_latency:p95_5m`…) and the anomaly-detection z-scores |
| Alerting rules | `prometheus/rules/alerts.yml` | 25 alerts in 6 groups (SLO, infra, security, pipeline, anomaly, meta), plus 2 helpers: Watchdog and LoadTestRunning |
| Log-based rules | `loki/rules/fake/security.yml` | Attacks that never reach the app: Nginx 429 (rate limit) and 421 (unknown host) |
| Rule unit tests | `prometheus/tests/alerts_test.yml` | `promtool test rules`: synthetic series in, expected alerts out. Run in CI |
| Alertmanager | `alertmanager/alertmanager.yml` | Grouping, routing by severity, inhibition rules, Discord receiver |
| Message layout | `alertmanager/templates/discord.tmpl` | Emoji by severity, summary, description, runbook link |
| Secret | `alertmanager/secrets/discord_webhook_url` | **Git-ignored**, written by `set-discord-webhook.sh`, detected by a custom Gitleaks rule if ever committed |
| Dashboard | **Webmail - Alerts** | What is firing, Watchdog, Discord delivery, z-scores. Every dashboard also shows firing alerts as red regions |
| CI job | **Monitoring config (promtool, amtool)** | `promtool check config`, `promtool test rules`, `amtool check-config`, `loki -verify-config` |

## Design choices

* **Alert on symptoms first, causes second.** Users feel `WebmailDown` (outside-in probe), errors and latency. Host CPU or memory alerts are warnings that explain them.
* **Every alert has a `for:` duration**, except events that are already over (OOM kill, gate blocked), so a 10-second blip pages nobody.
* **Three severities**: `critical` (act now: the service or a security control is failing), `warning` (act today), `info` (good to know). Critical alerts get a shorter `group_wait` (10 s) and a 1-hour reminder.
* **Grouping** by `alertname` + `severity`: 20 failing targets make one Discord message, not 20.
* **Inhibition removes duplicate noise:**
  * `WebmailDown` silences the other `component=app` alerts (if it's down, of course latency is bad);
  * `HighErrorRate` silences `ElevatedErrorRate`, and `BruteForceAttack` silences `BruteForceSuspected`;
  * `LoadTestRunning` (k6 is running) silences the anomaly alerts: a load test *is* a traffic anomaly, on purpose.
* **Watchdog / dead man's switch**: an alert that always fires. It is routed to a null receiver and shown as ALIVE on the Alerts dashboard. If it disappears, rule evaluation itself is broken.
* **The lessons of Step 8 became alerts**: `GunicornSaturated` (the thread pool queue the app cannot see), `HostHighCpu` and `TargetDown` (the breakpoint test starved Prometheus), `MailBackendSlow` (it preceded the collapse).

## Anomaly detection

Fixed thresholds miss changes that are big *relative to normal* but small in absolute terms. For traffic and latency, a recording rule computes a **z-score**: how many standard deviations the current 5-minute value is from its baseline.

```
z = (value - avg_over_time(value[1h] offset 15m)) / max(stddev_over_time(value[1h] offset 15m), floor)
```

* **Baseline = the hour that ended 15 minutes ago.** Without the offset, a sustained change becomes part of its own baseline within minutes and the z-score drops below 3 before the alert's `for: 5m` is over. For a step change with a 1-hour window and no offset, z falls under 3 about 6 minutes after the step; the unit test `Traffic jumping from 1 to 10 req/s` checks that the offset version fires.
* **The floor** (`clamp_min`) avoids dividing by zero on a perfectly flat baseline, which is common in a test environment.
* **Minimum level guard**: `TrafficAnomaly` also requires > 1 req/s, and `LatencyAnomaly` p95 > 300 ms, so tiny fluctuations at night are not "anomalies".
* With weeks of production history, `offset 1w` would also capture the weekly rhythm of real users.
* `DiskWillFillIn24h` uses another form of anomaly detection: a **linear forecast** (`predict_linear` over 6 h).

## Setup

1. **Create a Discord webhook**: in your server, *Server Settings → Integrations → Webhooks → New Webhook*, choose the channel (for example `#webmail-alerts`), then **Copy Webhook URL**.
2. **Store it** (input hidden, never written to the shell history or git):
   ```bash
   deploy/observability/alertmanager/set-discord-webhook.sh
   ```
3. **Start or update the stack**:
   ```bash
   cd deploy/observability && docker compose up -d && cd -
   ```
4. **Test the chain end to end**: `deploy/observability/alertmanager/send-test-alert.sh` sends a synthetic alert. One message arrives, then a green "resolved" message 2 minutes later.

## Alert catalogue and runbooks

### WebmailDown
*Critical.* The blackbox probe cannot load `https://nginx/login`.
`docker compose -p webmail ps`, then check nginx and app health. If a deployment just happened, look at the Deploy job log: the rollback should already have run.

### WebmailNotReady
*Critical.* `/readyz` fails: PostgreSQL, IMAP or SMTP is unreachable. `docker compose -p webmail ps` shows which dependency is unhealthy. The app logs say which check failed.

### HighErrorRate
*Critical above 5 %, warning (`ElevatedErrorRate`) above 1 %.* Loki: `{service="app"} | json | level="ERROR"`. Compare with the deployment annotations: a new release is the usual cause, and rolling back with `deploy.sh <last-good-image>` is the quickest fix.

### HighLatencyP95
*Warning.* Server p95 above the 500 ms SLO for 10 minutes. Look at *Mail server latency by operation* (IMAP?) and *In-flight requests* (saturation?) in the Load test dashboard.

### GunicornSaturated
*Warning.* 30+ of the 36 threads are busy. New requests are queueing: users see far more latency than the app reports (Step 8 breakpoint). Raise `GUNICORN_THREADS`, or find what makes requests slow (IMAP).

### MailBackendSlow
*Warning.* IMAP/SMTP p95 > 1 s, or mail errors. In Step 8, this came right before the collapse: check GreenMail's CPU (now capped at 2 cores).

### TLSCertificateExpiringSoon
*Warning.* Renew: `deploy/webmail/nginx/gen-cert.sh --force`, then `docker compose -p webmail restart nginx`. In production: automated renewal (ACME).

### HostHighCpu
*Warning.* The VM is above 90 % CPU. Infrastructure dashboard → *CPU by container*. During a load test, this is expected.

### HostMemoryLow
*Warning.* Less than 10 % of memory available. Check *Memory by container*. Containers without a memory limit are the usual suspects.

### DiskWillFillIn24h
*Warning.* `docker system df`, then `docker image prune`. Loki and Prometheus have retention limits (7 and 15 days).

### ContainerCpuThrottled
*Warning.* A container uses > 90 % of its CPU limit. Either the limit is too low or the container is overloaded.

### ContainerMemoryNearLimit
*Warning, critical when the container was OOM-killed (`ContainerOOMKilled`).* Raise the limit or look for a memory leak (memory growing steadily on the dashboard).

### BruteForceSuspected
*Warning above 10 failed logins in 5 minutes, critical (`BruteForceAttack`) above 50.* Find the sources: Loki `{service="nginx"} |= "/login" | json | status="200"`, grouped by `remote_addr`. Nginx already limits POST /login per IP; block persistent IPs at the firewall.

### LoginRateLimitTriggered
*Warning (log-based).* Nginx answered 429 more than 20 times in 5 minutes: someone is hitting the login form faster than `LOGIN_RATE_LIMIT`. The protection works; this alert tells you an attack is underway.

### HostHeaderScan
*Info (log-based).* Requests with an unknown Host header (421). Usually an Internet scanner. No action unless it is massive.

### RiskExceptionExpiringSoon
*Info.* A risk-acceptance entry in `security/exceptions.yml` expires within 7 days. Fix the finding, or renew the entry with a fresh justification.

### SecurityGateBlocked
*Warning.* The last pipeline run was blocked. Open the run summary on GitHub: the PR comment lists the blocking findings.

### ReleaseRolledBack
*Warning.* DAST or the k6 load gate blocked a candidate image, and the previous good release is running again. The run summary says which gate and why.

### TrafficAnomaly
*Warning.* Traffic is more than 3 standard deviations from its baseline. Check the request rate by endpoint and the Nginx logs: a crawler, an attack, or a broken client in a retry loop. Inhibited while k6 runs.

### LatencyAnomaly
*Warning.* Latency is drifting before reaching the SLO: an early warning. Same investigation as HighLatencyP95.

### TargetDown
*Warning.* Prometheus cannot scrape a target, so the dashboards and alerts that depend on it are blind. `AlertingRulesFailing`: Prometheus → Status → Rule health.

### DiscordNotificationsFailing
*Warning.* Alertmanager cannot post to Discord (revoked webhook, no internet). Run `set-discord-webhook.sh` again with a new URL. Alerts remain visible in Grafana → Alerting and at http://localhost:9093.

## Silencing an alert (planned maintenance)

http://localhost:9093 → **New Silence**, or Grafana → Alerting → Silences (Alertmanager data source). Always set an end time and a comment.

## Validation (3 December 2026)

**Static checks** (CI job *Monitoring config*, green on run #46): `promtool check config` (27 alerting + 8 recording rules), **8 promtool unit tests** passing, `amtool check-config`, `loki -verify-config`.

**End-to-end tests** on the test VM, each one checked in Discord and on the *Alerts* dashboard:

| # | Action | Expected | Observed |
|---|---|---|---|
| 1 | `send-test-alert.sh` (synthetic alert sent to the Alertmanager API) | message, then "resolved" | ℹ️ *DiscordTest* at 09:44, ✅ resolved at the next 5-minute group window. `alertmanager_notifications_total{integration="discord"}` 1, all 13 failure counters at 0 |
| 2 | `demo/bruteforce.sh 20`, 20 wrong passwords (401 × 20) | warning from the app metrics | ⚠️ **BruteForceSuspected** at 08:51 UTC, ✅ resolved once the failures left the 5-minute window |
| 3 | `demo/bruteforce.sh 80 burst`: 12 × 401, **68 × 429** | log-based alert for what Nginx blocked | ⚠️ **LoginRateLimitTriggered** (Loki ruler, *68 requests rate-limited*) at 08:52 UTC, ✅ resolved |
| 4 | `docker compose -p webmail stop greenmail` for 3 minutes | critical alert after `for: 2m` | 🚨 **WebmailNotReady** (critical route, 10 s group wait) at 09:55 UTC, ✅ resolved about 2 minutes after `start greenmail` |
| 5 | Same stop/start pasted in one go (a few seconds of downtime) | **no** alert | nothing sent: `for: 2m` absorbed the blip, as designed |

What test 3 shows: the Nginx rate limit blocked 85 % of the burst, so the app counted only 32 failures in 5 minutes, below the 50 needed for **BruteForceAttack**. The two alerts are complementary: the app metrics see the attempts that got through, and the Nginx logs see the ones that were blocked.

Throughout, the *Alerts* dashboard showed the Watchdog **ALIVE**, Discord failures at **0**, and every firing alert as a red region on all dashboards.
