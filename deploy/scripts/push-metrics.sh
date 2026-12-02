#!/usr/bin/env bash
# Push pipeline results to the Prometheus Pushgateway (-> Grafana "Security posture").
#   push-metrics.sh <job> <file.prom>     e.g. push-metrics.sh security_gate security-metrics.prom
#   push-metrics.sh deployment <image>    records a deployment (version + timestamp)
set -euo pipefail
PGW="${PUSHGATEWAY_URL:-http://localhost:9091}"
JOB="${1:?job}"; ARG="${2:?file or image}"

if [[ "$JOB" == "deployment" ]]; then
  printf '# TYPE webmail_deployment_timestamp_seconds gauge\nwebmail_deployment_timestamp_seconds{version="%s"} %s\n' \
    "${ARG##*:}" "$(date +%s)" | curl -sf --data-binary @- "$PGW/metrics/job/deployment" \
    || { echo "::warning::Pushgateway not reachable at $PGW (is the observability stack up?)"; exit 0; }
else
  [[ -s "$ARG" ]] || { echo "::warning::$ARG is empty or missing, nothing pushed"; exit 0; }
  curl -sf --data-binary @"$ARG" "$PGW/metrics/job/$JOB" \
    || { echo "::warning::Pushgateway not reachable at $PGW (is the observability stack up?)"; exit 0; }
fi
echo "pushed $JOB metrics to $PGW"
