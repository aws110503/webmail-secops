#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Light, realistic traffic for the dashboards: users log in, browse, read,
# search, send mails, and occasionally mistype their password.
#
#   ./demo/traffic.sh                 # 2 minutes against https://localhost
#   ./demo/traffic.sh 300             # 5 minutes
#   BASE=http://localhost:8000 ./demo/traffic.sh 60
#
# (Heavy load testing with k6 comes in Step 8.)
# ---------------------------------------------------------------------------
set -uo pipefail
DURATION="${1:-120}"
BASE="${BASE:-https://localhost}"
USERS=("${USERS[@]:-alice:alice123 bob:bob123 carol:carol123}")
read -r -a USERS <<< "${USERS[*]}"
CURL=(curl -sk -o /dev/null -w '%{http_code}' --max-time 10 -H "Referer: ${BASE}/login")
JAR_DIR="$(mktemp -d)"; trap 'rm -rf "$JAR_DIR"' EXIT

csrf() {  # $1 = cookie jar, $2 = path  -> prints the CSRF token of that page
  curl -sk --max-time 10 -b "$1" -c "$1" "${BASE}$2" | grep -oP 'name="csrf_token" value="\K[^"]+' | head -1
}

login() {  # $1 jar, $2 user, $3 password -> HTTP status
  local t; t="$(csrf "$1" /login)"
  "${CURL[@]}" -b "$1" -c "$1" --data-urlencode "csrf_token=$t" \
    --data-urlencode "username=$2" --data-urlencode "password=$3" "${BASE}/login"
}

end=$((SECONDS + DURATION)); n=0
echo "Generating traffic on $BASE for ${DURATION}s (Ctrl+C to stop)..."
while (( SECONDS < end )); do
  pair="${USERS[RANDOM % ${#USERS[@]}]}"; user="${pair%%:*}"; pass="${pair#*:}"
  jar="$JAR_DIR/$user"; : > "$jar"

  if (( RANDOM % 6 == 0 )); then            # ~1 in 6: wrong password
    login "$jar" "$user" "wrong-$RANDOM" > /dev/null
  fi
  code="$(login "$jar" "$user" "$pass")"
  if [[ "$code" != "302" ]]; then
    case "$code" in
      429) echo "  $user: rate-limited by Nginx (429). Raise LOGIN_RATE_LIMIT in deploy/webmail/.env for traffic tests" ;;
      401) echo "  $user: wrong credentials (401)" ;;
      421) echo "  $user: host name not allowed by Nginx (421). Check SERVER_NAMES in deploy/webmail/.env" ;;
      503) echo "  $user: mail server unavailable (503)" ;;
      *)   echo "  $user: login failed (HTTP $code)" ;;
    esac
    sleep 1; continue
  fi

  "${CURL[@]}" -b "$jar" "${BASE}/mail/inbox" > /dev/null
  "${CURL[@]}" -b "$jar" "${BASE}/mail/sent" > /dev/null
  "${CURL[@]}" -b "$jar" "${BASE}/mail/inbox?q=report" > /dev/null
  "${CURL[@]}" -b "$jar" "${BASE}/contacts/" > /dev/null

  if (( RANDOM % 3 == 0 )); then            # ~1 in 3: send a mail to another user
    to="${USERS[RANDOM % ${#USERS[@]}]%%:*}@webmail.local"
    t="$(csrf "$jar" /compose)"
    "${CURL[@]}" -b "$jar" -c "$jar" --data-urlencode "csrf_token=$t" --data-urlencode "to=$to" \
      --data-urlencode "subject=Weekly report $RANDOM" \
      --data-urlencode "body=Hello, here is the report. Sent by traffic.sh" "${BASE}/compose" > /dev/null
  fi
  if (( RANDOM % 10 == 0 )); then           # ~1 in 10: a page that does not exist
    "${CURL[@]}" -b "$jar" "${BASE}/mail/trash" > /dev/null
  fi

  t="$(csrf "$jar" /mail/inbox)"
  "${CURL[@]}" -b "$jar" -c "$jar" --data-urlencode "csrf_token=$t" "${BASE}/logout" > /dev/null
  n=$((n + 1)); (( n % 10 == 0 )) && echo "  $n user sessions..."
  sleep "0.$((RANDOM % 9 + 1))"
done
echo "Done: $n user sessions."
