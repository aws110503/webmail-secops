#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Authenticated OWASP ZAP full scan of the deployed webmail.
#
#   deploy/scripts/dast.sh [output_dir]        (default: reports-dast)
#
# 1. logs in as a GreenMail test user with curl (CSRF token + Referer, like a browser)
# 2. gives the session cookie to ZAP (ZAP_AUTH_HEADER*), so the spider and the active
#    scanner reach the authenticated pages (inbox, read, compose, contacts...)
# 3. ZAP runs inside the "monitoring" Docker network and attacks https://nginx,
#    i.e. through TLS + Nginx exactly like a real client; its traffic also shows up
#    in the Grafana dashboards and in Loki
#
# Env: ZAP_IMAGE, DAST_USER / DAST_PASSWORD (test accounts), HTTPS_PORT, ZAP_TARGET_HOST
# ---------------------------------------------------------------------------
set -euo pipefail

OUT="${1:-reports-dast}"
ZAP_IMAGE="${ZAP_IMAGE:-ghcr.io/zaproxy/zaproxy:2.17.0}"
DAST_USER="${DAST_USER:-alice}"
DAST_PASSWORD="${DAST_PASSWORD:-alice123}"
HTTPS_PORT="${HTTPS_PORT:-443}"
HOST="${ZAP_TARGET_HOST:-nginx}"          # must be listed in SERVER_NAMES
# No explicit ":443": browsers and curl omit the default port in the Host header, and
# the CSRF check (Flask-WTF, HTTPS) requires Referer and Host to match exactly,
# port included. "https://localhost:443" vs Host "localhost" -> HTTP 400.
if [[ "$HTTPS_PORT" == "443" ]]; then BASE="https://localhost"; else BASE="https://localhost:${HTTPS_PORT}"; fi

mkdir -p "$OUT"
chmod 777 "$OUT"                          # the ZAP container runs as user "zap"
JAR="$(mktemp)"; trap 'rm -f "$JAR"' EXIT

echo "==> Logging in as $DAST_USER"
TOKEN=$(curl -sk -c "$JAR" "$BASE/login" | grep -oP 'name="csrf_token" value="\K[^"]+' | head -1)
CODE=$(curl -sk -b "$JAR" -c "$JAR" -o /dev/null -w '%{http_code}' -H "Referer: $BASE/login" \
  --data-urlencode "csrf_token=$TOKEN" --data-urlencode "username=$DAST_USER" \
  --data-urlencode "password=$DAST_PASSWORD" "$BASE/login")
SESSION=$(awk '$6 == "session" {print $7}' "$JAR" | tail -1)
if [[ "$CODE" != "302" || -z "$SESSION" ]]; then
  echo "::error::DAST login failed (HTTP $CODE). Is the stack up and LOGIN_RATE_LIMIT high enough?"
  exit 3
fi

echo "==> ZAP full scan of https://$HOST (authenticated, this takes a few minutes)"
set +e
docker run --rm --network monitoring \
  -v "$(cd "$OUT" && pwd):/zap/wrk:rw" \
  -e ZAP_AUTH_HEADER=Cookie \
  -e ZAP_AUTH_HEADER_VALUE="session=$SESSION" \
  -e ZAP_AUTH_HEADER_SITE="$HOST" \
  "$ZAP_IMAGE" zap-full-scan.py \
    -t "https://$HOST/mail/inbox" \
    -m 2 -T 20 -I \
    -J zap.json -r zap.html -w zap.md
rc=$?
set -e
# 0 = clean, 1 = alerts at FAIL level, 2 = warnings: all mean "the scan ran".
# The security gate (not ZAP) decides what blocks. 3 = ZAP itself failed.
if [[ $rc -ge 3 || ! -s "$OUT/zap.json" ]]; then
  echo "::error::ZAP did not complete (exit code $rc)"
  exit 3
fi
echo "==> ZAP finished (exit code $rc), report in $OUT/zap.json"
