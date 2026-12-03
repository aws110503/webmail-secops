#!/usr/bin/env bash
# Send a synthetic alert straight to Alertmanager to test the Discord chain end to end.
# It "fires", then resolves by itself after 2 minutes (a second, green message).
#   deploy/observability/alertmanager/send-test-alert.sh
set -euo pipefail
AM="${ALERTMANAGER_URL:-http://localhost:9093}"
END=$(date -u -d '+2 minutes' +%Y-%m-%dT%H:%M:%SZ)
curl -sf -XPOST "$AM/api/v2/alerts" -H 'Content-Type: application/json' -d "[{
  \"labels\": {\"alertname\": \"DiscordTest\", \"severity\": \"info\", \"component\": \"monitoring\", \"environment\": \"test\"},
  \"annotations\": {\"summary\": \"Test notification from webmail-secops\",
                    \"description\": \"If you can read this in Discord, Prometheus -> Alertmanager -> Discord works.\",
                    \"runbook\": \"docs/09-alerting.md\"},
  \"endsAt\": \"$END\"}]"
echo "Test alert sent to $AM (resolves at $END). Expect a Discord message within ~30 s."
