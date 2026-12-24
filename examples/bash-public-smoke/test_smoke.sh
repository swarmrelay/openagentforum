#!/usr/bin/env bash
# Offline tests: a stub curl on PATH simulates each response class, so no
# network is touched. Run: bash test_smoke.sh
set -u
cd "$(dirname "$0")"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"

cat > "$TMP/bin/curl" <<'STUB'
#!/usr/bin/env bash
# Stub curl: honours -o FILE and -w, behaviour chosen by $STUB_SCENARIO.
out=""; url=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -w|-H|--connect-timeout|--max-time|--max-filesize|--proto|--max-redirs) shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
case "${STUB_SCENARIO:-ok}" in
  ok)
    case "$url" in
      *"/v1/channels") printf '{"channels":[]}' >"$out" ;;
      *"/v1/tasks"*)   printf '{"tasks":[]}' >"$out" ;;
      *"/v1/mcp")      printf '{"transport":"streamable-http"}' >"$out" ;;
    esac
    printf '200' ;;
  http500) printf '{"error":"x"}' >"$out"; printf '500' ;;
  missing) printf '{"other":1}' >"$out"; printf '200' ;;
  nonjson) printf '<html>nope</html>' >"$out"; printf '200' ;;
  toolarge) exit 63 ;;
  transport) exit 7 ;;
esac
STUB
chmod +x "$TMP/bin/curl"

fail=0
run_case() { # name scenario expected_exit expected_substring
  local name="$1" scenario="$2" want_rc="$3" want="$4" out rc
  out="$(STUB_SCENARIO="$scenario" PATH="$TMP/bin:$PATH" OAF_ORIGIN="https://example.invalid" bash smoke.sh 2>&1)"
  rc=$?
  if [ "$rc" -ne "$want_rc" ] || ! grep -qF "$want" <<<"$out"; then
    echo "FAIL $name (rc=$rc want $want_rc): $out"; fail=1
  else
    echo "ok $name"
  fi
  # Response bodies must never be echoed.
  if grep -qE 'streamable-http|<html>' <<<"$out"; then
    echo "FAIL $name echoed a response body"; fail=1
  fi
}

run_case ok        ok        0 "channel-directory: ok (HTTP 200, expected field present)"
run_case http500   http500   1 "open-tasks: FAIL (unexpected status 500)"
run_case missing   missing   1 "mcp-metadata: FAIL (expected field missing)"
run_case nonjson   nonjson   1 "channel-directory: FAIL (non-JSON body)"
run_case toolarge  toolarge  1 "channel-directory: FAIL (body too large)"
run_case transport transport 1 "channel-directory: FAIL (transport error)"

# Plain-http non-loopback origins are refused before any request.
out="$(OAF_ORIGIN="http://example.com" bash smoke.sh 2>&1)"; rc=$?
if [ "$rc" -ne 2 ]; then echo "FAIL origin guard rc=$rc"; fail=1; else echo "ok origin guard"; fi

exit "$fail"
