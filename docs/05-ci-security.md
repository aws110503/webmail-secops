# 05 — CI pipeline: tests, SAST, SCA, secret scanning, image scanning

## Pipeline

```mermaid
flowchart LR
  T{{"push · Pull Request → main<br/>nightly 03:23 · manual"}} --> A & B & C & D & E
  A[tests<br/>pytest + GreenMail]
  B[sast<br/>Semgrep + Bandit]
  C[sca<br/>pip-audit + Trivy fs]
  D[secrets<br/>Gitleaks · full history]
  E[image<br/>docker build + Trivy image]
  B & C & D & E --> S[summary<br/>security/findings.py]
  B & C & D & E -. SARIF .-> GH[(GitHub Security tab<br/>Code scanning)]
  S --> R[(artifact<br/>findings.json)]
```

All jobs run **in parallel** (about 3–5 minutes in total). Step 5 is **report mode**: only failing tests turn the run red. Step 6 adds the policy gate that blocks on findings.

| Job | Tool (pinned version) | What it finds | Output |
|---|---|---|---|
| tests | pytest + coverage, GreenMail service container | regressions, including the 2 security regression tests (CSRF over HTTPS, proxy trust) | JUnit XML, coverage table in the run summary |
| sast | **Semgrep 1.187.0**: packs `p/python`, `p/flask`, `p/owasp-top-ten` + **9 custom rules** | injection (SQL, IMAP), XSS (`\|safe`, `Markup`), path traversal, hard-coded secret key, CSRF disabled, debug mode, TLS verification off | SARIF + JSON |
| sast | **Bandit 1.9.4** | Python-specific issues (shell=True, pickle, weak crypto…) | SARIF + JSON |
| sca | **pip-audit 2.10.1** | vulnerable Python dependencies (PyPI / OSV advisories), including transitive ones | JSON |
| sca | **Trivy 0.72.0 fs** | vulnerable dependencies (with CVSS severity) + Dockerfile misconfigurations | SARIF + JSON |
| secrets | **Gitleaks 8.30.1** | API keys, tokens and passwords in **every commit ever made** (a secret that was later deleted is still leaked) | SARIF + JSON |
| image | **Trivy 0.72.0 image** | CVEs in the image's Debian packages and installed Python packages, plus secrets left in image layers | SARIF + JSON |
| summary | `security/findings.py` | normalises the 6 report formats onto one severity scale | Markdown table + `findings.json` |

### Design decisions (for the report)
- **Two tools per area.** Semgrep and Bandit overlap on purpose: Semgrep does cross-file taint and custom rules, Bandit covers Python idioms. pip-audit and Trivy cross-check dependencies (pip-audit uses PyPI's advisory feed; Trivy adds CVSS severities).
- **Custom rules are tested.** `semgrep --test security/semgrep` runs first in CI. Every rule has cases that must fire (`# ruleid:`) and cases that must not (`# ok:`), so an edited rule can't silently stop working.
- **Supply-chain hygiene.** Only GitHub-owned actions (`actions/*`, `github/codeql-action`); scanners are installed at exact PyPI versions or run from exact image tags. In March 2026, attackers force-pushed most version tags of the third-party `trivy-action` to credential-stealing code; pinned tools avoid that whole class of attack. Dependabot (`.github/dependabot.yml`) proposes updates as PRs, which then go through this same pipeline.
- **Least privilege.** `permissions: contents: read` by default; only scan jobs get `security-events: write` (to upload SARIF). Checkout uses `persist-credentials: false`.
- **Test settings out of production code.** `TestConfig` (fixed key, CSRF off) moved from `app/config.py` to `tests/config.py`. The scanners now report 0 findings on `app/` without any `# nosec` suppression.
- **Fail closed on skipped tests.** In CI, `REQUIRE_GREENMAIL=1` makes the integration tests *fail* if the mail server is missing, instead of quietly skipping.
- **Nightly run.** New CVEs are published every day; the nightly run finds them even when nobody pushes code.

### Severity normalisation (`security/findings.py`)
| Source | Mapping |
|---|---|
| Semgrep | ERROR → High (Critical if the rule declares HIGH impact + HIGH confidence), WARNING → Medium, INFO → Low |
| Bandit | its own HIGH / MEDIUM / LOW |
| pip-audit | no severity in its output → **High** (conservative); Trivy gives the CVSS severity for the same package |
| Trivy | CVSS-based CRITICAL / HIGH / MEDIUM / LOW; misconfigurations only if `FAIL` |
| Gitleaks | always **Critical**: a leaked secret must be revoked, not just deleted |

---

## 👉 Your turn (in Ubuntu)

### 1. Copy the Step 5 files
```bash
unzip -o /mnt/c/Users/belta/Downloads/step5.zip -d ~/webmail-secops
cd ~/webmail-secops && git status
```

### 2. Run the tests locally first (TestConfig moved to `tests/config.py`)
```bash
docker compose -f deploy/webmail/docker-compose.dev.yml up -d
source .venv/bin/activate && set -a && source .env && set +a
sleep 10 && REQUIRE_GREENMAIL=1 pytest -q          # expected: 26 passed
docker compose -f deploy/webmail/docker-compose.dev.yml down
```

### 3. Push: this triggers the pipeline
```bash
git add -A
git commit -m "Step 5: CI pipeline - tests, SAST, SCA, secret scanning, image scanning"
git push
```

### 4. Watch it run
1. GitHub → your repo → **Actions** tab → the run named after your commit.
2. You'll see 6 jobs. Wait for them to finish (about 3–5 minutes).
3. Click the run → scroll down to the **Summary**: you'll find the coverage table and the **🔐 Security scan summary** table.
4. **Security** tab → **Code scanning**: one alert per finding, grouped by tool (semgrep, bandit, trivy-fs, trivy-image, gitleaks).

### 5. Expected first results
- **tests**: green, 26 passed.
- **bandit, gitleaks, pip-audit**: 0 findings (verified locally for Bandit and pip-audit).
- **Semgrep community packs**: probably 0–3 findings; these packs couldn't be run in my sandbox.
- **trivy-image**: almost certainly **some CVEs in the Debian base image** (`python:3.12-slim`), many without a fix yet. That's normal, and exactly what Step 6's risk policy is for (block what's fixable and serious, track the rest with an expiry date).

Send me a screenshot of the **Security scan summary** table, and the Actions run page if any job is red.

### Troubleshooting
| Symptom | Fix |
|---|---|
| `Resource not accessible by integration` on *Upload SARIF* | The repo is private: code scanning needs a public repo (or GitHub Advanced Security). The scan itself still ran; reports are in the artifacts |
| tests: `GreenMail is required ... but not reachable` | The service container failed to start: re-run the job (**Re-run failed jobs**) |
| Semgrep: `Failed to download configuration` | Temporary semgrep.dev outage: re-run the job |
| Dependabot opens many PRs | Expected over time; merge them only when CI is green |

---

## 5.1 First run: triage and fixes

The first pipeline run (CI #1) produced **263 findings**. Triage:

| Tool | Findings | Analysis | Action |
|---|---|---|---|
| bandit, pip-audit, trivy-fs, gitleaks | 0 | Application code, dependencies and git history are clean | — |
| semgrep | 28 Medium | **All in configuration files**, none in the application code | **Fixed** (below): 28 → 0 |
| trivy-image | 235 (0 Critical, 54 High, 96 Medium, 85 Low) | All in Debian packages of `python:3.12-slim` (util-linux, ncurses, openssl, perl, zstd…) plus the `pip` shipped in the image; **no fix available** for any of them | Step 6: risk policy (block only what's fixable or critical) + minimal base image to shrink the attack surface |

### The 28 Semgrep findings and their fixes
| Rule | # | Risk | Fix |
|---|---|---|---|
| `github-actions-mutable-action-tag` | 24 | `uses: actions/checkout@v6` follows a **tag**, and tags can be moved (the 2026 trivy-action attack moved 76 tags to malware) | Every action is pinned to a **full commit SHA** (`@d23441a4… # v6.1.0`), resolved with `git ls-remote`. Dependabot updates SHA pins and keeps the version comment |
| `nginx…request-host-used` | 3 | The client-controlled `Host` header was used in the redirect and forwarded to the app (Host-header injection, cache poisoning, password-reset poisoning) | Nginx now **accepts only the host names in `SERVER_NAMES`** and rejects everything else with `421`; the redirect uses the fixed `PUBLIC_HOSTNAME`. The one remaining use (forwarding `Host` for the CSRF check) is safe because of the allow-list and carries a documented `# nosemgrep` |
| `dependabot-missing-cooldown` | 1 | A malicious release would be proposed to us the day it's published | `cooldown: default-days: 7`: new releases are proposed only after 7 days, enough for most compromised packages to be detected and yanked |

Also changed:
- CI runs on **push to `main`** and on **Pull Requests**, not on every branch push. Each Dependabot update was running twice before.
- `demo/traffic.sh` prints the HTTP code of failed logins (`429` = Nginx rate limit, `421` = host not allowed…).
- The *Scrape targets* table on the Infrastructure dashboard shows Target / Status / Address first.

### Lesson for the report
Security tools also find issues in the **delivery chain itself** (CI workflow, reverse-proxy config, dependency bot), not only in application code. A finding is fixed (preferred), mitigated (allow-list + documented suppression), or accepted with an expiry date (Step 6). It is never ignored without a written reason.
