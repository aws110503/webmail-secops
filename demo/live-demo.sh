#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Presenter script for the live defence (about 25 minutes). It runs the demo
# commands in order and tells you what to show while the pipeline works.
#
#   demo/live-demo.sh check     # 30 minutes before: is everything ready?
#   demo/live-demo.sh           # the demo itself, step by step (Enter = next)
#
# Runbook and fallbacks: docs/10-demo.md and section 14 of the project report.
# ---------------------------------------------------------------------------
set -uo pipefail
cd "$(git rev-parse --show-toplevel)"
REPO_URL="$(git remote get-url origin | sed -E 's#(git@github.com:|https://github.com/)#https://github.com/#; s#\.git$##')"
B=$'\e[1m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; N=$'\e[0m'

say()   { printf '\n%s%s%s\n' "$B" "$*" "$N"; }
show()  { printf '   %s>%s %s\n' "$Y" "$N" "$*"; }
pause() { read -r -p "   [Enter] next step " _; }
ok()    { printf '   %sOK%s   %s\n' "$G" "$N" "$*"; }
ko()    { printf '   %sFAIL%s %s\n' "$R" "$N" "$*"; FAILED=1; }

check() {
  FAILED=0
  say "Pre-flight checks"
  for s in nginx app postgres greenmail; do
    st=$(docker compose -p webmail ps --format '{{.Service}} {{.Status}}' 2>/dev/null | awk -v s="$s" '$1==s')
    [[ "$st" == *healthy* ]] && ok "webmail/$s" || ko "webmail/$s not healthy: ${st:-missing}"
  done
  n=$(docker compose -p observability ps --status running -q 2>/dev/null | wc -l)
  (( n >= 10 )) && ok "observability: $n containers running" || ko "observability: only $n containers running"
  curl -sk -o /dev/null -w '%{http_code}' https://localhost/login | grep -q 200 && ok "https://localhost/login" || ko "login page not reachable"
  curl -s localhost:9093/-/ready | grep -qi ok && ok "Alertmanager ready" || ko "Alertmanager not ready"
  systemctl is-active --quiet 'actions.runner.*' 2>/dev/null && ok "GitHub runner service active" \
    || ko "runner service not active: sudo ~/actions-runner/svc.sh start"
  [[ -s deploy/observability/alertmanager/secrets/discord_webhook_url ]] && ok "Discord webhook configured" \
    || ko "no Discord webhook: deploy/observability/alertmanager/set-discord-webhook.sh"
  [[ -z "$(git status --porcelain)" ]] && ok "git tree clean" || ko "git tree not clean: commit or stash"
  today=$(date +%F)
  while read -r id exp; do
    if [[ "$exp" < "$today" ]]; then ko "$id expired on $exp: renew it or rebuild the image"
    else ok "$id valid until $exp"; fi
  done < <(awk '/^ *#/{next} /- id:/{id=$3} /expires:/{print id, $2}' security/exceptions.yml)
  git branch -r --list 'origin/demo/*' | grep -q . && ko "old demo branches: demo/inject-vuln.sh cleanup" || ok "no leftover demo branch"
  (( FAILED )) && { say "${R}Fix the FAIL lines before the demo.${N}"; exit 1; } || say "${G}Ready.${N}"
}

demo() {
  say "0:00  Architecture"
  show "Report, section 3: three blocks, one design."
  show "Say: every pipeline step leaves a signal; every signal can block or roll back a release."
  pause

  say "0:02  The application and its monitoring"
  show "Browser: https://localhost (alice / alice123): inbox, read a mail, contacts."
  show "Grafana: Performance & UX: availability, p95 per endpoint, blue deployment annotations."
  pause

  say "0:04  A developer ships a vulnerable feature (spec steps 1-3)"
  demo/inject-vuln.sh vulnerable
  show "Open the pull request link above and create the PR."
  show "Say: the feature's unit tests pass. Functional tests do not see SQL injection."
  pause

  say "0:05  Load on the platform (spec steps 9-10), while CI runs on GitHub"
  show "Start it in the SECOND terminal:   loadtest/run-k6.sh load"
  show "Grafana: Load test (k6) -> pick the newest Test run: users, p95 per page, app CPU and RAM vs limits."
  pause

  say "0:08  The pipeline blocks it (spec steps 4-6)"
  show "PR: Security gate red, bot comment: 2 Semgrep rules on app/db.py (community + our custom rule), HIGH."
  show "Security and quality -> Code scanning: the alert on the vulnerable line."
  show "Merge button greyed out: the ruleset requires the gate."
  show "Say: tools measure, the policy decides (security/policy.yml)."
  pause

  say "0:11  The fix"
  demo/inject-vuln.sh fix
  show "Say: bound parameters + 2 regression tests that fail on the vulnerable version."
  pause

  say "0:12  An attack, seen twice (before merging: DAST will log in from this address)"
  demo/bruteforce.sh 80 burst
  show "Discord within ~2 min: BruteForceSuspected (app metrics) + LoginRateLimitTriggered (Nginx logs, Loki)."
  show "Say: 85% of the attempts never reached the app; only the logs can see them."
  pause

  say "0:14  Merge and deploy (spec steps 7-8)"
  show "PR green -> Merge. Actions: Publish -> Deploy to test -> DAST + load gate."
  show "Second terminal: k6 summary, all thresholds met, exit code 0."
  open_url="$REPO_URL/actions"; show "$open_url"
  pause

  say "0:16  While ZAP attacks the new page"
  show "Grafana: Alerts (Watchdog ALIVE, z-scores), then Security posture (gate history, ZAP alerts by risk)."
  show "Tell the stories with the report's figures: rollback run #30, PostgreSQL 19 stopped by the smoke test, overnight OpenSSL CVE."
  show "Performance & UX: ZAP's traffic spike, 4xx answers, 0 5xx."
  pause

  say "0:22  Result"
  show "Run summary: DAST gate PASSED (no SQL injection on /contacts/), Load gate all SLOs, Promoted sha-..."
  show "Grafana: the new blue deployment annotation."
  docker compose -p webmail ps --format 'table {{.Service}}\t{{.Image}}\t{{.Status}}'
  pause

  say "0:24  Proof in the running app"
  show "Contacts: search a name (works), then paste:   %') OR 1=1 --   (no results, no error)."
  show "Say: with the vulnerable version this exact text listed every contact in the database."
  say "${G}End of the demo. Afterwards: demo/inject-vuln.sh cleanup${N}"
}

case "${1:-demo}" in
  check) check ;;
  demo)  demo ;;
  *) sed -n '2,10p' "$0"; exit 1 ;;
esac
