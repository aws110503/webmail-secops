#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Run the k6 load test in Docker and stream its metrics to Prometheus.
#
#   loadtest/run-k6.sh            # smoke: 2 users, 1 minute
#   loadtest/run-k6.sh gate       # pipeline load gate: 10 users, 1 minute
#   loadtest/run-k6.sh load       # 20 users, ~8 minutes
#   loadtest/run-k6.sh stress     # up to 60 users, ~10 minutes
#   loadtest/run-k6.sh breakpoint # +20 users/min up to 400, stops when the platform breaks
#
# k6 runs on the "monitoring" network: it reaches the webmail through Nginx
# (https://nginx) and pushes metrics to Prometheus' remote-write receiver.
# Every run gets a "testid" label, selectable in the Grafana "Load test" dashboard.
# Exit code: 0 = all thresholds (SLOs) met, 99 = at least one threshold missed.
# ---------------------------------------------------------------------------
set -euo pipefail

PROFILE="${1:-smoke}"
HERE="$(cd "$(dirname "$0")" && pwd)"
K6_IMAGE="${K6_IMAGE:-grafana/k6:1.8.0}"
BASE_URL="${BASE_URL:-https://nginx}"
TESTID="${TESTID:-$(date +%Y%m%d-%H%M)-$PROFILE}"
OUT="$HERE/results"
mkdir -p "$OUT"

docker network inspect monitoring > /dev/null 2>&1 \
  || { echo "Network 'monitoring' not found: start the webmail and observability stacks first"; exit 2; }

QUIET=()
[[ -t 1 ]] || QUIET=(--quiet)          # no progress bar in CI logs
echo "==> k6 profile=$PROFILE testid=$TESTID target=$BASE_URL"
set +e
docker run --rm -i --network monitoring \
  --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
  --user "$(id -u):$(id -g)" \
  -v "$HERE/k6:/scripts:ro" \
  -e BASE_URL="$BASE_URL" -e PROFILE="$PROFILE" \
  -e K6_PROMETHEUS_RW_SERVER_URL=http://prometheus:9090/api/v1/write \
  -e K6_PROMETHEUS_RW_TREND_STATS="p(95),p(99),avg,max" \
  -e K6_PROMETHEUS_RW_PUSH_INTERVAL=5s \
  -e K6_NO_USAGE_REPORT=true \
  "$K6_IMAGE" run "${QUIET[@]}" --tag testid="$TESTID" -o experimental-prometheus-rw /scripts/webmail.js \
  2>&1 | tee "$OUT/$TESTID.txt"
rc=${PIPESTATUS[0]}
set -e

case "$rc" in
  0)  echo "==> All thresholds met. Summary saved to loadtest/results/$TESTID.txt" ;;
  99) echo "==> Thresholds MISSED (see the ✗ lines above). Summary: loadtest/results/$TESTID.txt" ;;
  *)  echo "==> k6 failed (exit code $rc)" ;;
esac
exit "$rc"
