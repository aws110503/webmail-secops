# 06 — Security gate, risk management, hardened image, protected main branch

## What changes

```mermaid
flowchart LR
  PR[Pull Request] --> CI{{tests · SAST · SCA · secrets · image}}
  CI --> G[["🚦 Security gate<br/>policy.yml + exceptions.yml"]]
  G -->|blocked| X[❌ merge button disabled<br/>findings commented on the PR]
  G -->|passed| M[✅ merge allowed]
  M --> MAIN[push to main] --> CI2{{same pipeline}} --> G2[[gate]] -->|passed| P[📦 publish the scanned image<br/>ghcr.io/…:sha-xxxxxxx]
```

| Piece | File | Role |
|---|---|---|
| Policy | `security/policy.yml` | Decision per **category × severity**: `block`, `block_if_fixable`, `warn`, `report` |
| Risk register | `security/exceptions.yml` | Time-limited, owned, justified acceptance of a blocking finding |
| Gate | `security/gate.py` | Applies the policy; writes the PR comment, the run summary, `gate-result.json` and Prometheus metrics |
| CI | `.github/workflows/ci.yml` | `gate` job (required check) + `publish` job (main only) |
| Image | `Dockerfile` | Distroless runtime (no shell, no pip, no package manager) |
| Repository | GitHub ruleset | `main` only changes through a PR with green **Tests** + **Security gate** |

## The policy

| Category (source) | Critical | High | Medium | Low / Info |
|---|---|---|---|---|
| **secrets** (Gitleaks) | block | block | block | block |
| **sast** (Semgrep, Bandit) | block | block | warn | report |
| **sca** (pip-audit, Trivy fs) | block | **block if a fix exists** | warn | report |
| **image** (Trivy image) | block | **block if a fix exists** | report | report |
| **misconfig** (Trivy fs) | block | block | warn | report |
| **dast** (ZAP, Step 7) | block | block | warn | report |
| missing report | **block**: a scanner that did not run is never "0 findings" | | | |

**Why "block if a fix exists" for dependencies and the image?** On the first run, the image had 54 High CVEs and **none** had a fix. Blocking on them would block every change forever, and the team would end up disabling the gate. Blocking only what *can* be fixed keeps the gate meaningful: an upgrade is available → do it now. Unfixable findings stay visible as warnings, and Critical ones still block unless someone formally accepts them.

### Risk acceptance (exceptions)
```yaml
exceptions:
  - id: EXC-2026-001
    match: "trivy-image:CVE-2026-99999:*"     # glob on "<tool>:<rule>:<location>"
    reason: Vulnerable function never called by the webmail; no Debian fix yet
    owner: aws110503
    created: 2026-12-01
    expires: 2027-01-15                        # max 90 days (policy)
```
The gate **ignores** an exception that is expired, longer than 90 days, or missing an owner or reason. It **reports** exceptions that no longer match anything (stale). So risk acceptance is explicit, reviewed in the PR (the file is versioned) and can't be forgotten.

## Hardened image: distroless

| | Before (`python:3.12-slim`) | After (`distroless/python3-debian13:nonroot`) |
|---|---|---|
| Shell, apt, pip, util-linux, ncurses, perl | yes | **no** |
| User | `app` (created by us) | `nonroot` (uid 65532, built in) |
| Trivy findings (first run) | 235: 54 High, 96 Medium, 85 Low; 0 fixable | *fill in from the new CI run* |

How it works: dependencies are installed by `pip install --target=/deps` in a `python:3.13-slim` builder, then only `/deps` and the app code are copied into the distroless image (same Python minor version, 3.13). `PYTHONPATH=/deps`, and Gunicorn runs as `python3 -m gunicorn`. Checked before shipping: the app runs with **only** `/deps` visible (`python -S`, no global packages), as a non-root user, with health, login, inbox and metrics working.

> Consequence: `docker compose exec app sh`, `id` or `touch` no longer work, because those programs don't exist in the image. That is the point. Use Python one-liners instead (see the checks below).

## Supply chain: what gets deployed is what was scanned
The `image` job saves the built image as an artifact. The `publish` job runs **only on `main` and only if the gate passed**, and pushes **that same image** (not a rebuild) to `ghcr.io/<owner>/webmail-secops:sha-<commit>` and `:main`. Step 7 deploys it by tag.

---

## 👉 Your turn

From now on, work like a team: **branch → Pull Request → gate → merge**.

### 1. Copy the files onto a new branch
```bash
cd ~/webmail-secops
git checkout main && git pull
git checkout -b step6-security-gate
unzip -o /mnt/c/Users/belta/Downloads/step6.zip -d ~/webmail-secops
git status
```

### 2. Local checks
```bash
source .venv/bin/activate
pip install -r requirements-dev.txt          # adds PyYAML for the gate
docker compose -f deploy/webmail/docker-compose.dev.yml up -d && sleep 10
set -a && source .env && set +a && REQUIRE_GREENMAIL=1 pytest -q      # expected: 39 passed
docker compose -f deploy/webmail/docker-compose.dev.yml down
```
Your local virtualenv still uses Ubuntu's Python 3.12; that's fine for the tests. The image uses 3.13.

### 3. Rebuild the running webmail with the distroless image
```bash
cd ~/webmail-secops/deploy/webmail
docker compose up -d --build
sleep 20 && docker compose ps app                 # (healthy)
docker image ls webmail:local                     # compare the size with before
docker compose exec app python3 -c "import os; print('uid', os.getuid())"          # uid 65532
docker compose exec app python3 -c "open('/app/x','w')" 2>&1 | tail -1             # Read-only file system
docker compose exec app sh 2>&1 | tail -1                                           # no shell in the image
curl -sk -o /dev/null -w 'login page: %{http_code}\n' https://localhost/login
```

### 4. Push the branch and open a Pull Request
```bash
cd ~/webmail-secops
git add -A
git commit -m "Step 6: security gate (policy + exceptions), distroless image, publish scanned image"
git push -u origin step6-security-gate
```
On GitHub, click **Compare & pull request** → **Create pull request**. Wait for the checks (about 4 minutes). The bot posts the **🚦 Security gate** comment on the PR.

### 5. Protect `main` (once)
GitHub → **Settings** → **Rules** → **Rulesets** → **New ruleset** → **New branch ruleset**:
- Name: `protect-main` · Enforcement status: **Active**
- Target branches → **Add target** → **Include default branch**
- Tick **Restrict deletions** and **Block force pushes**
- Tick **Require a pull request before merging** (required approvals: 0, since you work alone)
- Tick **Require status checks to pass** → **Add checks** → type and select **`Security gate`** and **`Tests (unit + integration)`**
- **Create**

The checks only appear in the list after they've run once, which is why you open the PR first.

### 6. Merge
When the gate is green, click **Merge pull request** on the PR. The push to `main` runs the pipeline again, and this time the **publish** job pushes the image. You'll see it under your repo → **Packages**.

### 7. Then: Dependabot's PRs
Open each Dependabot PR. Since `ci.yml` changed, Dependabot rebases them. The gate decides:
- **python-deps**, **actions**, **compose-images**: merge if green.
- **python 3.12-slim → 3.15-slim**: **close** it. The Dockerfile no longer uses that image (builder = `python:3.13-slim`, runtime = distroless); Dependabot will now track the new images.

### Send me
1. the **🚦 Security gate** comment on your PR
2. the new **trivy-image** line of the findings summary (before/after number for the report)
3. the output of step 3

### Troubleshooting
| Symptom | Fix |
|---|---|
| Gate blocked on `trivy-image` with *Fix available: yes* | A base-image package has a fix: re-run the workflow later (new distroless build) or bump the package. That's the gate doing its job |
| App container `unhealthy` after the rebuild | `docker compose logs app`. If you see `ModuleNotFoundError`, send me the log |
| PR comment step shows a warning | Normal on Dependabot PRs (read-only token); the gate result is still in the run summary |
| `Security gate` not in the ruleset's check list | Run the PR pipeline once, then add it |
