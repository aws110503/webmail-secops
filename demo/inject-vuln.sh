#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Step 10 demo: a developer ships a feature with a SQL injection; the pipeline
# blocks it; the fix goes through every gate and is deployed.
#
#   demo/inject-vuln.sh vulnerable   # branch + "contact search" feature built with an f-string SQL query
#   demo/inject-vuln.sh fix          # same branch: bound parameters + regression tests
#   demo/inject-vuln.sh cleanup      # back to main, delete the demo branches (to rehearse again)
#
# Runbook: docs/10-demo.md
# ---------------------------------------------------------------------------
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
MODE="${1:-}"
REPO_URL="$(git remote get-url origin | sed -E 's#(git@github.com:|https://github.com/)#https://github.com/#; s#\.git$##')"
PY="${PYTHON:-python3}"
[[ -x .venv/bin/python ]] && PY=.venv/bin/python

run_tests() {
  echo "==> Unit tests (what a developer runs before pushing)"
  "$PY" -m pytest -q tests/test_contact_search.py tests/test_mail.py 2>&1 | tail -3
}

case "$MODE" in
  vulnerable)
    [[ -z "$(git status --porcelain)" ]] || { echo "Working tree not clean: commit or stash first"; exit 1; }
    git checkout -q main && git pull -q
    BRANCH="demo/contact-search-$(date +%H%M)"
    git checkout -q -b "$BRANCH"
    echo "==> Branch $BRANCH: adding 'contact search' (VULNERABLE version)"
    "$PY" demo/demo_patch.py vulnerable
    run_tests
    echo "    -> the feature tests pass... and the code is still injectable. Let's see what the pipeline says."
    git add -A
    git commit -q -m "feat: search contacts by name or email"
    git push -q -u origin "$BRANCH"
    echo
    echo "==> Pushed. Open the pull request:"
    echo "    $REPO_URL/pull/new/$BRANCH"
    echo "    Expected: Security gate ❌ (Semgrep webmail-sqli-raw-sql-string-building, HIGH -> block),"
    echo "              PR comment listing the finding, merge button blocked by the ruleset."
    ;;
  fix)
    BRANCH="$(git branch --show-current)"
    [[ "$BRANCH" == demo/* ]] || { echo "Run this on the demo branch (current: $BRANCH)"; exit 1; }
    echo "==> Fixing the SQL injection on $BRANCH (bound parameters + regression tests)"
    "$PY" demo/demo_patch.py fixed
    run_tests
    git add -A
    if git diff --cached --quiet; then
      echo "==> Already fixed on this branch (nothing new to commit)."
    else
      git commit -q -m "fix: contact search uses bound parameters (SQL injection, CWE-89)"
    fi
    git push -q
    echo
    echo "==> Pushed. The same pull request re-runs: expect Security gate ✅ and Tests ✅."
    echo "    Merge it, then watch: Publish -> Deploy to test -> DAST (ZAP) + load gate (k6) -> Promote."
    ;;
  cleanup)
    git checkout -q main && git pull -q
    for b in $(git branch --list 'demo/*' --format '%(refname:short)'); do git branch -D "$b"; done
    for b in $(git branch -r --list 'origin/demo/*' --format '%(refname:short)'); do
      git push -q origin --delete "${b#origin/}" && echo "deleted remote ${b#origin/}"
    done
    echo "==> Clean. (If the fix was merged, the next 'vulnerable' run demonstrates a REGRESSION:"
    echo "    a refactoring that brings the f-string back. The pipeline must catch it all the same.)"
    ;;
  *)
    sed -n '2,12p' "$0"; exit 1 ;;
esac
