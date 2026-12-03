#!/usr/bin/env bash
# Store the Discord webhook URL for Alertmanager, without it appearing on screen,
# in the shell history or in git (alertmanager/secrets/ is git-ignored).
#   deploy/observability/alertmanager/set-discord-webhook.sh
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)/secrets"
mkdir -p "$DIR"
read -r -s -p "Paste the Discord webhook URL (input hidden): " URL; echo
[[ "$URL" =~ ^https://(ptb\.|canary\.)?discord(app)?\.com/api/webhooks/[0-9]+/[A-Za-z0-9_-]+$ ]] \
  || { echo "That does not look like a Discord webhook URL"; exit 1; }
umask 022
printf '%s' "$URL" > "$DIR/discord_webhook_url"
# Alertmanager runs as "nobody" inside its container: the file must be world-readable.
# Acceptable on this single-user test VM; in production use a secret store instead.
chmod 644 "$DIR/discord_webhook_url"
echo "Saved to $DIR/discord_webhook_url (git-ignored). Alertmanager reads it at each notification."
