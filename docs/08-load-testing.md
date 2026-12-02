# 08 — Load testing with k6, performance and UX dashboards

## Goal

Prove, with numbers, how the webmail behaves under load: what users experience
(response time, errors) **next to** what the platform consumes (CPU, RAM, mail
backend latency), on one Grafana dashboard.

```mermaid
flowchart LR
  K6[k6 in Docker<br/>virtual users] -->|HTTPS, CSRF, cookies| NG[Nginx] --> APP[Flask / Gunicorn] --> GM[GreenMail IMAP/SMTP]
  K6 -->|remote write<br/>k6_* metrics| PROM[(Prometheus)]
  APP -->|/metrics| PROM
  CAD[cAdvisor] -->|container CPU / RAM| PROM
  PROM --> GR[Grafana<br/>Webmail - Load test]
```

| Piece | File | What it does |
|---|---|---|
| Script | `loadtest/k6/webmail.js` | Realistic users: log in once (CSRF token + Referer like a browser), then loop: inbox → read a mail → search / sent / contacts / compose and send, with think time. 5 % log out and back in |
| Profiles | same file, `PROFILE=` | **smoke** 2 users × 1 min · **load** 20 users, 8 min (expected peak) · **stress** 20 → 40 → 60 users, 10 min (breaking point) |
| SLOs | same file, `thresholds` | errors < 1 %, p95 < 500 ms, inbox p95 < 800 ms, send p95 < 1 s, checks > 99 %. k6 exits with **99** if one is missed |
| Runner | `loadtest/run-k6.sh` | Hardened `docker run` of `grafana/k6` on the `monitoring` network: targets `https://nginx`, pushes to `http://prometheus:9090/api/v1/write`, tags the run with a `testid`, keeps the text summary in `loadtest/results/` |
| Dashboard | `webmail-loadtest.json` | **Load test (k6)**: VUs, request rate, failed %, p95 by page (client side) next to server p95 by endpoint, IMAP/SMTP p95, app CPU and RAM vs their limits, in-flight requests, CPU by container |

Design choices:

* **Through Nginx, over TLS**: the test measures what a user gets, not the Flask process alone.
* **No `url` tag**: `/mail/inbox/<uid>` would create one Prometheus series per message. Pages are grouped by a `name` tag (`inbox`, `read`, `send`...).
* **Client and server views side by side**: k6's p95 is cumulative since the start of the test, so it reacts slowly; the server histogram shows the exact minute latency degrades.
* **One login per virtual user**: the Nginx brute-force limit (`LOGIN_RATE_LIMIT`, 600 r/min in the test environment) is respected. A 429 makes the user wait and retry instead of failing the test.

## Run it

Prerequisites: the webmail (deployed by the pipeline) and the observability stack are running.

```bash
cd ~/webmail-secops
loadtest/run-k6.sh            # smoke, 1 minute
loadtest/run-k6.sh load       # ~8 minutes
loadtest/run-k6.sh stress     # ~10 minutes
```

Grafana → **Webmail - Load test (k6)** → pick the run in **Test run** (newest first).

## Results

### Baseline (image `sha-47b599b`)

| Profile | Users | Requests | Errors | p95 (all) | Checks | SLOs |
|---|---|---|---|---|---|---|
| smoke | 2 | 94 | 0 % | 168 ms | 100 % | ✅ |
| load | 20 | 6,171 | 0 % | 26 ms | 100 % | ✅ |
| stress | 20 → 60 | 15,032 | 0 % | 90 ms | 100 % | ✅ |

Resources during the stress test: app CPU about 10 % of its 1-core limit, memory flat at about 45 % of 512 MiB, 1–2 in-flight requests out of 12. **The platform is not resource-bound.** But the *Mail server latency by operation* panel showed `list` at about 1 s and `fetch` at about 150 ms, and *Server latency by endpoint* showed `mail.folder` peaking at about 900 ms.

### Diagnosis: a fixed cost per IMAP round trip, multiplied by an N+1 loop

Each IMAP step timed from inside the app container:

| IMAP command | Median |
|---|---|
| `NOOP` (one-line answer) | 0.5 ms |
| `LOGIN` | 0.4–3 ms |
| `SELECT`, `UID SEARCH`, `UID FETCH` (multi-line answers) | **≈ 44 ms each**, whatever the amount of work (5 or 24 messages, header or full message) |
| same, with client `TCP_QUICKACK` | 44 ms: the wait is on the server side |

A cost that does not depend on the work done is a per-round-trip wait in the test mail server (GreenMail writes multi-line answers in several TCP segments). It cannot be fixed in our code, but its impact can: `list_messages` sent **one `FETCH` per message**, the classic *N+1 queries* anti-pattern.

| App operation (bob) | Round trips | Before |
|---|---|---|
| `list_messages('inbox')`, 24 messages | connect + select + search + **24 × fetch** | **1,200 ms** |
| `list_messages('sent')`, 15 messages | connect + select + search + **15 × fetch** | **797 ms** |
| `get_message()` | connect + select + fetch | 136 ms |

### Fix

`list_messages` now fetches the whole page with **one** `UID FETCH 1,2,3,… (UID FLAGS BODY.PEEK[HEADER.FIELDS …])` and parses the batched answer (`_parse_header_fetch`). The number of round trips no longer grows with the folder size. That pays off on any IMAP server, because real servers have network latency too. Unit tests check that a page costs exactly one `FETCH`, and that FLAGS are parsed whether they come before or after the header literal.

The k6 script now also has thresholds for `sent` and `search` (p95 < 800 ms), so those pages appear in the summary.

### After

*(measured after deploying the fix through the pipeline)*
