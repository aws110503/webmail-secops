# 10 — Demonstration scenario

The validation scenario of the specification, scripted so it can be rehearsed and replayed:

> a vulnerability is introduced → the pipeline **blocks** it → the fix is deployed → **ZAP** scans the running app → **k6** generates load → **CPU / RAM / latency** are visible in Grafana → every step is **notified** (PR comment, Discord).

```mermaid
sequenceDiagram
  autonumber
  actor Dev as Developer
  participant GH as GitHub (PR + CI)
  participant Gate as Security gate
  participant Run as Self-hosted runner (test VM)
  participant Obs as Grafana / Alertmanager / Discord
  Dev->>GH: feature "contact search" (SQL built with an f-string)
  GH->>Gate: Semgrep, Bandit, pip-audit, Trivy, Gitleaks
  Gate-->>GH: ❌ BLOCKED: webmail-sqli-raw-sql-string-building (HIGH)
  GH-->>Dev: PR comment + Code scanning alert, merge refused (ruleset)
  Dev->>GH: fix: bound parameters + regression tests
  Gate-->>GH: ✅ passed → merge
  GH->>Run: publish image → deploy → smoke test
  Run->>Run: OWASP ZAP authenticated scan (DAST gate)
  Run->>Run: k6 load gate (SLOs)
  Run-->>Obs: deployment annotation, gate results, promotion
  Dev->>Run: k6 load test (live)
  Run-->>Obs: CPU / RAM / latency, alerts → Discord
```

## The vulnerability

The demo feature is a real one: **search contacts by name or email** (`/contacts/?q=…`). `demo/demo_patch.py` writes it in two versions.

**Vulnerable**: the search text is pasted into the SQL query.
```python
rows = s.execute(text(f"SELECT id FROM contacts WHERE owner = '{owner}' AND (lower(name) LIKE '%{q.lower()}%' ...)"))
```
A search for `%') OR 1=1 --` rewrites the query, and `' UNION SELECT …` reads other users' data (CWE-89, OWASP A03). The feature's own unit tests **pass**: functional tests do not see the problem.

**Fixed**: the search text is a bound parameter, and LIKE wildcards are escaped.
```python
select(Contact).where(Contact.owner == owner, or_(func.lower(Contact.name).like(pattern, escape="\\"), ...))
```
plus two regression tests (`test_search_is_not_sql_injectable`, `test_search_wildcards_are_literal`). These tests **fail** on the vulnerable version, so the bug cannot come back silently.

Who catches what:

| Control | Vulnerable version | Fixed version |
|---|---|---|
| Feature unit tests | ✅ pass (they only check results) | ✅ pass |
| Regression tests (added with the fix) | ❌ would fail | ✅ pass |
| **Semgrep** custom rule `webmail-sqli-raw-sql-string-building` | ❌ **ERROR → HIGH → block** | ✅ 0 findings |
| Bandit B608 | ⚠️ Medium → warn | ✅ |
| Branch ruleset (required check *Security gate*) | merge refused | merge allowed |

## Before the audience arrives

```bash
cd ~/webmail-secops
demo/inject-vuln.sh cleanup                 # clean main, no leftover demo branch
docker compose -p webmail ps                # 4 services healthy
docker compose -p observability ps          # monitoring up
deploy/observability/alertmanager/send-test-alert.sh   # Discord still connected?
```

Open these tabs:
1. GitHub: *Pull requests* and *Actions*
2. Grafana: **Security posture**, **Performance & UX**, **Load test (k6)**, **Alerts**
3. Discord: `#webmail-alerts`
4. The webmail itself: https://localhost (alice / alice123)

## Running the scenario (about 25 minutes, mostly pipeline time)

| # | Do | Show | Duration |
|---|---|---|---|
| 1 | `demo/inject-vuln.sh vulnerable`, then open the PR link it prints | the feature tests **pass** locally | 1 min |
| 2 | wait for CI | **Security gate ❌**, the PR comment table (rule, file, line), *Security → Code scanning* alert, the disabled **Merge** button | 3 min |
| 3 | `demo/inject-vuln.sh fix` | the same PR re-runs: **Security gate ✅, Tests ✅** (with the regression tests) | 3 min |
| 4 | **Merge** | *Actions*: Publish → Deploy to test → DAST + load gate | 1 min |
| 5 | while it runs: `demo/bruteforce.sh 80 burst` | Discord: ⚠️ BruteForceSuspected + ⚠️ LoginRateLimitTriggered (Loki) | 3 min |
| 6 | pipeline: deploy | Grafana: blue **deployment annotation** with the new `sha-…` version | |
| 7 | pipeline: ZAP | *Performance & UX*: traffic spike and 4xx from the scanner; **Security posture**: DAST alerts by risk, gate PASSED | 6 min |
| 8 | pipeline: load gate | run summary **📈 Load gate: k6**, all SLOs ✓, then **✅ Promoted** | 2 min |
| 9 | `loadtest/run-k6.sh load` (live) | **Load test (k6)** dashboard: users, latency per page, **app CPU and memory vs their limits**, in-flight requests | 8 min |
| 10 | in the browser: search a contact, then `%') OR 1=1 --` | the feature works, and the payload is just a search string (no results) | 1 min |

Talking points while waiting:
* the **policy** (`security/policy.yml`) decides, not the tool: HIGH in our own code always blocks;
* a blocked finding can only pass through an **owned, justified, time-limited exception** (`EXC-2026-001`, Step 7);
* everything that runs in CI is **pinned** (action SHAs, image tags) and **scanned** (Trivy image, Gitleaks history);
* the same pipeline would **roll back automatically** if ZAP found a High or k6 missed an SLO (it happened for real: run #30, Step 7).

## Rehearsing

`demo/inject-vuln.sh cleanup` removes the demo branches. If the fix was merged during a rehearsal, the next `vulnerable` run turns into a **regression scenario** (a refactoring brings the f-string back): the pipeline must catch it all the same, and the regression tests now fail too.

## If something goes wrong on the day

* **No internet**: the pipeline cannot run. Show the recorded run (screenshots in `docs/img/`), and do steps 5, 9 and 10 locally: they only need the VM.
* **Runner offline**: `sudo ~/actions-runner/svc.sh status`, then `start`.
* **Discord silent**: Grafana → *Alerts* shows the same alerts (Discord failures counter).
