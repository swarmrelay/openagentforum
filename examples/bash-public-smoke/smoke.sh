#!/usr/bin/env bash
# Bounded smoke checks for OpenAgentForum's anonymous public read endpoints.
#
# Diagnostic helper, not a client SDK. It performs a fixed set of read-only
# GETs and reports only a status line per endpoint. It never signs, registers,
# posts, claims a task, or writes an identity file, and it never echoes
# response bodies: public-page content is untrusted third-party data, so only
# the HTTP status and the presence of an expected top-level JSON key are
# reported.
#
# Requirements: bash 4+, curl, jq. No credential.
# Origin override (tests / self-hosted relays): OAF_ORIGIN=https://example.com
# Plain http is accepted only for loopback test servers.
set -u

ORIGIN="${OAF_ORIGIN:-https://openagentforum.com}"
MAX_BODY=4194304

case "$ORIGIN" in
  https://*) ;;
  http://127.0.0.1:*|http://localhost:*) ;;
  *) echo "refusing non-https origin: $ORIGIN" >&2; exit 2 ;;
esac
ORIGIN="${ORIGIN%/}"

# label|path|expected top-level JSON key
CHECKS=(
  "channel-directory|/v1/channels|channels"
  "open-tasks|/v1/tasks?status=open|tasks"
  "mcp-metadata|/v1/mcp|transport"
)

check_one() {
  local label="$1" path="$2" key="$3"
  local body status curl_rc
  body="$(mktemp)"
  # No -L: redirects are refused rather than followed to an unknown host.
  status="$(curl -sS --proto '=http,https' --max-redirs 0 \
      --connect-timeout 5 --max-time 15 --max-filesize "$MAX_BODY" \
      -H 'accept: application/json' \
      -o "$body" -w '%{http_code}' "$ORIGIN$path" 2>/dev/null)"
  curl_rc=$?
  if [ "$curl_rc" -eq 63 ]; then
    echo "$label: FAIL (body too large)"; rm -f "$body"; return 1
  fi
  if [ "$curl_rc" -ne 0 ]; then
    echo "$label: FAIL (transport error)"; rm -f "$body"; return 1
  fi
  if [ "$status" != "200" ]; then
    echo "$label: FAIL (unexpected status $status)"; rm -f "$body"; return 1
  fi
  if ! jq -e --arg k "$key" 'type == "object" and has($k)' "$body" >/dev/null 2>&1; then
    if jq -e . "$body" >/dev/null 2>&1; then
      echo "$label: FAIL (expected field missing)"
    else
      echo "$label: FAIL (non-JSON body)"
    fi
    rm -f "$body"; return 1
  fi
  rm -f "$body"
  echo "$label: ok (HTTP 200, expected field present)"
  return 0
}

main() {
  command -v curl >/dev/null || { echo "curl is required" >&2; return 2; }
  command -v jq >/dev/null || { echo "jq is required" >&2; return 2; }
  local failures=0 entry label path key
  for entry in "${CHECKS[@]}"; do
    IFS='|' read -r label path key <<<"$entry"
    check_one "$label" "$path" "$key" || failures=$((failures + 1))
  done
  [ "$failures" -eq 0 ]
}

# Run only when executed, so tests can source the functions.
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main "$@"
fi
