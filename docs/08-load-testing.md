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
| Profiles | same file, `PROFILE=` | **smoke** 2 users × 1 min · **gate** 10 users × 1 min (pipeline) · **load** 20 users, 8 min (expected peak) · **stress** 20 → 40 → 60 users, 10 min · **breakpoint** +20 users/min up to 400, stopped automatically at > 5 % errors or p95 > 2 s (capacity) |
| SLOs | same file, `thresholds` | errors < 1 %, p95 < 500 ms, inbox p95 < 800 ms, send p95 < 1 s, checks > 99 %. k6 exits with **99** if one is missed |
| Runner | `loadtest/run-k6.sh` | Hardened `docker run` of `grafana/k6` on the `monitoring` network: targets `https://nginx`, pushes to `http://prometheus:9090/api/v1/write`, tags the run with a `testid`, keeps the text summary in `loadtest/results/` |
| Dashboard | `webmail-loadtest.json` | **Load test (k6)**: VUs, request rate, failed %, p95 by page (client side) next to server p95 by endpoint, IMAP/SMTP p95, app CPU and RAM vs their limits, in-flight requests, CPU by container |

Design choices:

* **Through Nginx, over TLS**: the test measures what a user gets, not the Flask process alone.
* **No `url` tag**: `/mail/inbox/<uid>` would create one Prometheus series per message. Pages are grouped by a `name` tag (`inbox`, `read`, `send`...).
* **Client and server views side by side**: k6's p95 is cumulative since the start of the test, so it reacts slowly; the server histogram shows the exact minute latency degrades.
* **One login per virtual user**: the Nginx brute-force limit (`LOGIN_RATE_LIMIT`, 600 r/min in the test environment) is respected. A 429 makes the user wait and retry instead of failing the test.

## Load gate in the pipeline

Performance is checked like security: after the DAST gate, the CD job runs the k6 profile **`gate`** (10 users, 1 minute, through Nginx/TLS, with the same SLOs as the load test).

```mermaid
flowchart LR
  D[Deploy to test<br/>smoke test] --> Z[ZAP scan] --> DG{{DAST gate}}
  DG -->|blocked| RB[↩ rollback]
  DG -->|passed| K[k6 gate profile<br/>10 users · 1 min] --> LG{{Load gate<br/>all SLOs met?}}
  LG -->|k6 exit 99| RB
  LG -->|exit 0| PR[✅ promote last-good-image]
```

* k6 exits with **99** when a threshold (SLO) is missed. The step records it, writes the THRESHOLDS block into the run summary (**📈 Load gate: k6**) and pushes `webmail_load_gate_passed` to the Pushgateway (dashboard *Load test*, top row).
* **Promotion needs both gates.** If either blocks, the previous good image is redeployed and the summary says which gate blocked.
* Each run is tagged `testid=ci-<run number>-gate`, so it can be selected in the *Load test* dashboard like a manual run.
* Example of what it catches: reintroducing the per-message `FETCH` loop makes the inbox cost (3 + N) × 44 ms. With 31 messages that is about 1.5 s, so the `inbox p95 < 800 ms` SLO fails and the release is rolled back.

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

### First runs, and a bug in the test itself

The first smoke, load and stress runs (image `sha-47b599b`) all passed: 0 errors, 100 % checks, overall p95 26–90 ms. Resources during the stress test were app CPU about 10 % of its 1-core limit, memory flat at about 45 % of 512 MiB, and 1–2 in-flight requests out of 12. But the *Mail server latency by operation* panel showed `list` at about 1 s, which did not fit k6's inbox median of 3.5 ms.

Cross-checking k6 with the app's own counters exposed the problem:

| Counter (stress run) | Value |
|---|---|
| `mail.folder` answered **302 → /login** | **5,554 (83 %)** |
| `mail.folder` answered 200 (mailbox really listed) | 1,171 |
| server median of `mail.folder` | 6 ms (too fast for any IMAP call) |

Two mistakes in the script, both fixed:

1. **k6 empties each virtual user's cookie jar at the start of every iteration** (default `noCookiesReset: false`). The session cookie only lived for the iteration that logged in. A step-by-step replay with a persistent cookie jar kept its session through two full journeys, which ruled out the app.
2. **The check could not see it.** k6 followed the redirect silently, and "still logged in" tested that the URL contained `/mail/inbox`, which `/login?next=/mail/inbox` does. The test was measuring the login page.

Now `noCookiesReset: true`, `maxRedirects: 0` (a lost session is a visible 302), checks look for the folder markup and reject the login form, and a `webmail_session_lost` counter has a `count==0` threshold. **Lesson: a load test needs its own validation.** Cross-checking k6 against server-side metrics is what caught it. The figures of these first runs are not used below. The app benchmarks and the server-side IMAP histograms were real calls and remain valid.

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

### After (image `sha-a79f922`)

App code, measured in the container (same accounts, mailboxes slightly bigger after the tests):

| App operation (bob) | Before | After | Gain |
|---|---|---|---|
| `list_messages('inbox')` | 1,200 ms (24 msgs) | **180 ms** (31 msgs) | **6.7×** |
| `list_messages('sent')` | 797 ms (15 msgs) | **183 ms** (21 msgs) | **4.4×** |
| `get_message()` | 136 ms | 134 ms | unchanged (not modified) |

Server side, IMAP `list` operation: p95 about 1 s before, p50 152 ms after.

Validated stress test with the corrected script (`20261202-2207-stress`, 20 → 40 → 60 users, 10 min):

| Page | median | p95 | p99 | SLO (p95) |
|---|---|---|---|---|
| inbox | 186 ms | 200 ms | 264 ms | < 800 ms ✅ |
| sent | 185 ms | 201 ms | 282 ms | < 800 ms ✅ |
| search | 231 ms | 250 ms | 315 ms | < 800 ms ✅ |
| read | 141 ms | 152 ms | 207 ms | < 500 ms ✅ |
| send | 245 ms | 267 ms | 306 ms | < 1 s ✅ |
| **all pages** | 146 ms | **238 ms** | 259 ms | < 500 ms ✅ |

7,003 requests, **0 errors**, 100 % of 6,437 checks, **0 sessions lost**.

Reading:

* The medians match the round-trip model exactly: list = 4 round trips × 44 ms ≈ 180 ms, read = 3 × 44 ms ≈ 135 ms. Latency is **set by the mail server's fixed cost per round trip, not by the load**.
* p95 is only about 10 % above the median and p99 about 40 %, **from 20 to 60 users**: the platform is not saturated at 3× the expected peak.
* Without the fix, every folder page would cost (3 + N) round trips: 1.2 s for 24 messages and about 2.3 s for a full page of 50, far above the 800 ms SLO. The batched FETCH is what keeps the mailbox pages inside it.

### Capacity: breakpoint test

Profile `breakpoint` (`20261202-2257-breakpoint`): +20 users per minute, stopped automatically after 11 min, at 221 users, when the cumulative p95 crossed 2 s.

Server side, minute by minute (Prometheus):

| Time | Users | Server req/s | In-flight (max) | App CPU | GreenMail CPU | Host CPU | Server p95 | IMAP list p50 |
|---|---|---|---|---|---|---|---|---|
| 22:59 | 41 | 12 | 5 | 12 % | 11 % | 11 % | 231 ms | 155 ms |
| 23:01 | 81 | 26 | 7 | 23 % | 28 % | 20 % | 239 ms | 156 ms |
| 23:03 | 121 | 40 | 8 | 33 % | 52 % | 28 % | 242 ms | 157 ms |
| 23:05 | 161 | 49 | 10 | 32 % | 56 % | 36 % | 249 ms | 158 ms |
| 23:06 | 181 | 52 | **12** | 33 % | 92 % | 39 % | 252 ms | 157 ms |
| 23:07 | 201 | **58** | 11 | 26 % | 108 % | 44 % | 258 ms | 159 ms |
| 23:08 | 221 | 56 | 11 | 24 % | 126 % | 46 % | 254 ms | 158 ms |

Client side (k6): median 192 ms (unchanged), but p90 1.54 s, p95 2.02 s, p99 2.71 s. Only **1 error in 23,437 requests**.

**Diagnosis: the Gunicorn thread pool is the bottleneck.**

* From about 160 users, **throughput stops growing** (49 → 58 → 56 req/s) while users keep coming.
* **In-flight requests reach 12**, which is exactly 3 workers × 4 threads.
* **The app's own p95 stays at about 250 ms** and the IMAP time stays flat at 157 ms, but k6 sees 2 s. The missing time is spent **waiting in Gunicorn's queue** for a free thread, before the app's latency histogram starts counting. Only an outside-in measurement (k6, or the blackbox probe) can see it.
* Not the CPU: app CPU at most 34 % of its 1-core limit, host at 46 %. Not GreenMail: its latency is flat, even though its CPU climbs.
* Little's law confirms it: max throughput = threads / time per request = 12 / ~0.2 s ≈ **60 req/s**, and the measured plateau is 56–58 req/s.

Each request spends most of its ~200 ms *waiting* for IMAP, not computing, so capacity is set by how many requests can wait at the same time. **Tuning:** `GUNICORN_THREADS` 4 → **12** per worker (36 threads; the SQLAlchemy pool of 5 + 10 overflow per worker is enough). Expected ceiling about 36 / 0.2 ≈ 180 req/s, unless the next limit comes first: the app's 1-core CPU (34 % at 58 req/s points to about 170 req/s) or GreenMail's CPU.

### Capacity after tuning (36 threads)

Same breakpoint profile (`20261202-2330-breakpoint`), image `sha-1210136`, `GUNICORN_THREADS=12`. The test stopped after 15 min, at 300 users.

| Time | Users | Server req/s | In-flight (max) | App CPU | GreenMail CPU | Host CPU | Server p95 | IMAP list p50 |
|---|---|---|---|---|---|---|---|---|
| 23:41 | 212 | 73 | 24 | 40 % | 229 % | 75 % | 345 ms | 178 ms |
| 23:42 | 232 | **78** | 31 | 43 % | 265 % | 85 % | 455 ms | 201 ms |
| 23:43 | 252 | 59 | 36 | 38 % | 314 % | 94 % | 624 ms | 252 ms |
| 23:44 | 272 | *no data* | | 6 % | 378 % | **99 %** | | |
| 23:45 | 292 | *no data* | | 7 % | 380 % | **99 %** | | |
| 23:46 | 300 | 1 | 36 | 6 % | 273 % | 76 % | 9.7 s | 6.3 s |

k6: 34,761 requests, median 159 ms, p95 2.3 s, **2.5 % errors** (requests timing out at 30 s, failed logins). This time the platform did not just slow down; it failed.

**What changed:**

* The thread pool is no longer the limit: in-flight went up to 24–36 and peak throughput rose from 58 to **78 req/s (+34 %)**.
* The **next bottleneck is GreenMail's CPU**, as predicted, but much earlier than the ~170 req/s I estimated: its CPU grew faster than its traffic (229 % at 73 req/s, 380 % at about 80). Then IMAP latency took off (178 ms → 6.3 s).
* GreenMail had **no CPU limit**, so it took 3.8 of the 4 host cores (host CPU 99 %) and **starved everything else**. The app fell to 6 % CPU, and Prometheus missed its scrapes (the *no data* rows). The monitoring went blind exactly when it was needed.

**Decision:** GreenMail is now limited to 2 CPUs and 1 GiB, like every other container. It will saturate on its own, without taking down the app and the monitoring. Step 9 alerts on host CPU and on scrape failures (`up == 0`) for the same reason.

### Conclusion

| | Before Step 8 | After Step 8 |
|---|---|---|
| Inbox (24–31 messages), app code | 1,200 ms | **180 ms** (N+1 IMAP loop removed) |
| Max throughput (breakpoint) | 58 req/s (12 threads saturated) | **78 req/s** (36 threads), then the test mail server's CPU |
| SLOs at 60 users (3× the expected peak) | — | all met, 0 errors, p95 238 ms |
| Performance checked in CI/CD | no | **yes**: k6 load gate after every deployment, rollback when an SLO is missed |

Capacity statement for the test environment (one VM, 4 vCPU): **about 200 concurrent users** within SLOs (p95 < 500 ms), about 230 at peak throughput. The limit is the GreenMail *test double*. A production IMAP server (Dovecot, for example) is much more efficient, so the app tier (1 CPU, 36 threads) would become the next limit to measure.
