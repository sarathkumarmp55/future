#!/usr/bin/env bash
# Plan 5 final review M10: run hr_api's relay contract test (test_relay_contract) against a real
# crenya push relay and its fake FCM server, both started here on localhost and stopped on exit.
#
#   future/mobile/tests/run_relay_contract.sh <relay checkout> [site]
#
#   <relay checkout>  the crenya-push-relay repo, with its .venv set up (its README, "Run locally")
#   [site]            a bench site with allow_tests (default futuretest.local)
#
# Ports: RELAY_PORT (default 8787) and FCM_PORT (default 8790). Fresh random site and seal keys are
# made for each run; the fake FCM's JSON-lines file (it holds raw device tokens) lives in a temporary
# folder that is deleted on exit. Exits non-zero if the test fails or was skipped.
set -euo pipefail

RELAY_DIR="${1:?usage: $0 <relay checkout> [site]}"
SITE="${2:-futuretest.local}"
RELAY_PORT="${RELAY_PORT:-8787}"
FCM_PORT="${FCM_PORT:-8790}"
BENCH_DIR="$(cd "$(dirname "$0")/../../../../.." && pwd)"
RELAY_DIR="$(cd "$RELAY_DIR" && pwd)"
PY="$RELAY_DIR/.venv/bin/python"
[ -x "$PY" ] || { echo "no $PY: set up the relay's .venv first (its README, Run locally)" >&2; exit 2; }

for port in "$RELAY_PORT" "$FCM_PORT"; do
	if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
		echo "port $port is in use" >&2
		exit 2
	fi
done

SCRATCH="$(mktemp -d)"
PIDS=()
cleanup() {
	for pid in "${PIDS[@]:-}"; do
		[ -n "$pid" ] && kill "$pid" 2>/dev/null || true
	done
	wait 2>/dev/null || true
	rm -rf "$SCRATCH"
}
trap cleanup EXIT

SITE_ID="contract.local"
SITE_KEY="$("$PY" -c 'import secrets; print(secrets.token_hex(32))')"
SEAL_KEY="$("$PY" -c 'import base64, secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())')"
JSONL="$SCRATCH/fake_fcm.jsonl"

(cd "$RELAY_DIR" && exec "$PY" tools/fake_fcm.py --port "$FCM_PORT" --out "$JSONL") \
	>"$SCRATCH/fake_fcm.log" 2>&1 &
PIDS+=($!)
(
	cd "$RELAY_DIR"
	FCM_AUTH=fake FCM_PROJECT_ID=crenya-dev \
	FCM_ENDPOINT="http://127.0.0.1:$FCM_PORT/v1/projects/{project}/messages:send" \
	RELAY_SITES_JSON="{\"$SITE_ID\": {\"keys\": [\"$SITE_KEY\"]}}" \
	RELAY_SEAL_KEYS_JSON="{\"k1\": \"$SEAL_KEY\"}" RELAY_SEAL_KID=k1 \
	exec .venv/bin/uvicorn relay.app:app --host 127.0.0.1 --port "$RELAY_PORT"
) >"$SCRATCH/relay.log" 2>&1 &
PIDS+=($!)

for _ in $(seq 1 50); do
	if curl -fsS "http://127.0.0.1:$RELAY_PORT/healthz" >/dev/null 2>&1 \
		&& (exec 3<>"/dev/tcp/127.0.0.1/$FCM_PORT") 2>/dev/null; then
		break
	fi
	sleep 0.2
done
curl -fsS "http://127.0.0.1:$RELAY_PORT/healthz" >/dev/null || {
	echo "the relay did not start:" >&2
	cat "$SCRATCH/relay.log" >&2
	exit 1
}

echo "relay $(git -C "$RELAY_DIR" rev-parse --short HEAD) on :$RELAY_PORT, fake FCM on :$FCM_PORT, site $SITE"
OUT="$SCRATCH/test.out"
set +e
(
	cd "$BENCH_DIR"
	HR_API_RELAY_CONTRACT_URL="http://127.0.0.1:$RELAY_PORT" \
	HR_API_RELAY_CONTRACT_SITE="$SITE_ID" \
	HR_API_RELAY_CONTRACT_KEY="$SITE_KEY" \
	HR_API_RELAY_CONTRACT_JSONL="$JSONL" \
	bench --site "$SITE" run-tests --app future --module future.mobile.tests.test_relay_contract
) 2>&1 | tee "$OUT"
status=${PIPESTATUS[0]}
set -e
if [ "$status" -ne 0 ] || ! grep -q "^OK" "$OUT" || grep -qi "skipped" "$OUT"; then
	echo "relay contract test FAILED (or was skipped)" >&2
	exit 1
fi
echo "relay contract test passed"
