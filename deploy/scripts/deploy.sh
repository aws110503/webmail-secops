#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Deploy a webmail image to the test environment (Docker Compose project "webmail"),
# smoke-test it, and roll back automatically to the last good image on failure.
#
#   deploy/scripts/deploy.sh ghcr.io/<owner>/webmail-secops:sha-abc1234
#
# Required env : SECRET_KEY, POSTGRES_PASSWORD (GitHub environment "test" secrets)
# Optional env : STATE_DIR (default ~/.webmail-secops), HTTPS_PORT, LOGIN_RATE_LIMIT,
#                OTEL_EXPORTER_OTLP_ENDPOINT, SERVER_NAMES ...  (passed to compose)
# State files  : $STATE_DIR/last-good-image   image that passed smoke test + DAST
#                $STATE_DIR/candidate-image   image deployed, waiting for DAST
# ---------------------------------------------------------------------------
set -euo pipefail

IMAGE="${1:?usage: deploy.sh <image>}"
STATE_DIR="${STATE_DIR:-$HOME/.webmail-secops}"
COMPOSE_DIR="$(cd "$(dirname "$0")/../webmail" && pwd)"
export CERTS_DIR="${CERTS_DIR:-$STATE_DIR/certs}"
HTTPS_PORT="${HTTPS_PORT:-443}"
if [[ "$HTTPS_PORT" == "443" ]]; then BASE="https://localhost"; else BASE="https://localhost:${HTTPS_PORT}"; fi
: "${SECRET_KEY:?SECRET_KEY is not set}" "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD is not set}"

mkdir -p "$STATE_DIR"
CERT_DIR="$CERTS_DIR" bash "$COMPOSE_DIR/nginx/gen-cert.sh"   # no-op if it already exists

# nginx renders its templates at start only: a new hash forces compose to recreate it
NGINX_CONFIG_HASH="$(cat "$COMPOSE_DIR"/nginx/templates/* | sha256sum | cut -c1-12)"
export NGINX_CONFIG_HASH

compose() { docker compose -p webmail --project-directory "$COMPOSE_DIR" -f "$COMPOSE_DIR/docker-compose.yml" "$@"; }

up() {  # $1 = image
  export WEBMAIL_IMAGE="$1" APP_VERSION="${1##*:}"
  echo "==> Deploying $WEBMAIL_IMAGE"
  compose pull --quiet app
  compose up -d --no-build --remove-orphans --wait --wait-timeout 180
}

smoke_test() {
  local code
  for _ in $(seq 1 20); do
    code=$(curl -sk -o /dev/null -w '%{http_code}' "$BASE/login" || true)
    [[ "$code" == "200" ]] && break
    sleep 3
  done
  echo "    login page        : HTTP $code"
  [[ "$code" == "200" ]] || return 1
  # the running nginx config is the one in the repo (method allow-list, Step 7.1)
  code=$(curl -sk -o /dev/null -w '%{http_code}' -X OPTIONS "$BASE/login" || true)
  echo "    OPTIONS blocked   : HTTP $code (nginx config ${NGINX_CONFIG_HASH})"
  [[ "$code" == "405" ]] || return 1
  # readiness = app + PostgreSQL + IMAP + SMTP, checked from inside the container
  compose exec -T app python3 -c "import urllib.request,sys,json; r=urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=5); print('    readiness         :', json.load(r)['status']); sys.exit(0 if r.status==200 else 1)" || return 1
  local running
  running=$(compose exec -T app python3 -c "import os; print(os.environ.get('APP_VERSION'))")
  echo "    running version   : $running"
  [[ "$running" == "${IMAGE##*:}" ]] || return 1
}

rollback() {
  local last
  last=$(cat "$STATE_DIR/last-good-image" 2>/dev/null || true)
  if [[ -n "$last" && "$last" != "$IMAGE" ]]; then
    echo "::error::Smoke test failed for $IMAGE. Rolling back to $last"
    up "$last" && smoke_test || echo "::error::Rollback ALSO failed: manual action needed"
  else
    echo "::error::Smoke test failed and no previous good image to roll back to"
  fi
}

if up "$IMAGE" && smoke_test; then
  echo "$IMAGE" > "$STATE_DIR/candidate-image"
  [[ -s "$STATE_DIR/last-good-image" ]] || echo "$IMAGE" > "$STATE_DIR/last-good-image"   # first deployment
  echo "==> $IMAGE deployed and healthy (waiting for DAST before promotion)"
else
  compose ps || true
  compose logs --tail 40 app || true
  rollback
  exit 1
fi
