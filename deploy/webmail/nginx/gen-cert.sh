#!/usr/bin/env bash
# Generates a self-signed TLS certificate for the test environment.
# Usage: ./nginx/gen-cert.sh   (run from deploy/webmail)
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)/certs"
mkdir -p "$DIR"
if [[ -f "$DIR/webmail.crt" && "${1:-}" != "--force" ]]; then
  echo "Certificate already exists in $DIR (use --force to regenerate)"; exit 0
fi
openssl req -x509 -nodes -newkey rsa:2048 -days 365 \
  -keyout "$DIR/webmail.key" -out "$DIR/webmail.crt" \
  -subj "/CN=webmail.local/O=webmail-secops" \
  -addext "subjectAltName=DNS:localhost,DNS:webmail.local,DNS:nginx,IP:127.0.0.1"
chmod 644 "$DIR/webmail.crt" "$DIR/webmail.key"   # read by the nginx container user
echo "Certificate created in $DIR"
