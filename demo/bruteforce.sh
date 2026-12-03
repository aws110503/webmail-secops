#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Simulated password-guessing attack against YOUR OWN test webmail (Step 9 demo).
#
#   demo/bruteforce.sh             # 20 wrong passwords, one by one  -> BruteForceSuspected
#   demo/bruteforce.sh 80 burst    # 80 attempts in parallel         -> + LoginRateLimitTriggered (Nginx 429)
#
# Only for the local test environment (https://localhost, test account alice).
# ---------------------------------------------------------------------------
set -euo pipefail
N="${1:-20}"
MODE="${2:-slow}"
BASE="${BASE:-https://localhost}"
USER_NAME="${USER_NAME:-alice}"
JAR="$(mktemp)"; trap 'rm -f "$JAR"' EXIT

attempt() {
  local jar token
  jar="$(mktemp)"
  token=$(curl -sk -c "$jar" "$BASE/login" | sed -n 's/.*name="csrf_token" value="\([^"]*\)".*/\1/p' | head -1)
  curl -sk -b "$jar" -o /dev/null -w '%{http_code}\n' -X POST "$BASE/login" \
    -H "Referer: $BASE/login" \
    --data-urlencode "csrf_token=$token" --data-urlencode "username=$USER_NAME" \
    --data-urlencode "password=wrong-$RANDOM"
  rm -f "$jar"
}
export -f attempt; export BASE USER_NAME

echo "==> $N failed logins for '$USER_NAME' ($MODE) against $BASE"
if [[ "$MODE" == "burst" ]]; then
  seq "$N" | xargs -P 20 -I{} bash -c attempt > "$JAR"
else
  for _ in $(seq "$N"); do attempt >> "$JAR"; sleep 0.5; done
fi
echo "==> HTTP status codes returned:"
sort "$JAR" | uniq -c | awk '{printf "    %s x %s\n", $2, $1}'
echo "    401 = wrong password (counted by the app), 429 = blocked by the Nginx rate limit"
