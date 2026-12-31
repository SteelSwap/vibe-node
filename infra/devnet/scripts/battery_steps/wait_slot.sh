#!/usr/bin/env bash
# wait_slot.sh: passive. Waits until the devnet's wall-clock slot reaches
# WAIT_SLOT, from the devnet's systemStart and slotLength (/env/devnet.json,
# read through the probe service, as live_fetch.sh reads it).
#
# Why (M7.7.12c): live_fetch.sh judges LIVE-1 only on requests made at least
# 1000 + LIVE_FETCH_MARGIN_SLOTS slots behind the wall-clock slot (bulk sync:
# praosFetchMode's maxSlotsBehind is 1000). A vibe-relay started from an empty
# database bulk-syncs the slots up to WAIT_SLOT - 1000 - margin, so run this
# step before the step that starts vibe-relay, with WAIT_SLOT well above
# 1000 + LIVE_FETCH_MARGIN_SLOTS: the slots past that are the ones judged.
#
# Settings: WAIT_SLOT (required, a positive integer), WAIT_SLOT_MAX_S (default
# 14400: void at once when the wait would be longer, so a wrong setting does
# not hold the slot until the runner's timeout). RELAY_COMPOSE_FILE, when set,
# is used for the docker compose call, as in the other M7.7.12c steps.
# Output: devnet.json, wait_slot.json ({"wait_slot", "waited_s", "slot"}).
# Exit 0 pass, 2 void.
. "$(dirname "$0")/lib.sh"
export COMPOSE_FILE="${RELAY_COMPOSE_FILE:-$COMPOSE_FILE}"
out="$DEVNET_LOG_DIR"

case "${WAIT_SLOT:-}" in
    '' | *[!0-9]* | 0) finish void "WAIT_SLOT must be a positive integer (got '${WAIT_SLOT:-}')" ;;
esac
docker compose run --rm -T --no-deps --entrypoint cat probe /env/devnet.json \
    >"$out/devnet.json" 2>"$out/probe.err" \
    || finish void "cannot read /env/devnet.json (probe.err)"
# The seconds left until WAIT_SLOT starts (0 when it has), from the clock.
left="$(python3 - "$out/devnet.json" "$WAIT_SLOT" <<'EOF'
import json, sys, time
from datetime import datetime
env = json.load(open(sys.argv[1]))
start = datetime.fromisoformat(env["system_start"].replace("Z", "+00:00")).timestamp()
print(max(0.0, start + int(sys.argv[2]) * float(env["slot_length"]) - time.time()))
EOF
)" || finish void "no system_start or slot_length in /env/devnet.json"

if python3 -c 'import sys; sys.exit(float(sys.argv[1]) <= float(sys.argv[2]))' \
    "$left" "${WAIT_SLOT_MAX_S:-14400}"; then
    finish void "slot $WAIT_SLOT is ${left} s away, over WAIT_SLOT_MAX_S (${WAIT_SLOT_MAX_S:-14400} s)"
fi
sleep "$left"
slot="$(python3 - "$out/devnet.json" <<'EOF'
import json, sys, time
from datetime import datetime
env = json.load(open(sys.argv[1]))
start = datetime.fromisoformat(env["system_start"].replace("Z", "+00:00")).timestamp()
print(int((time.time() - start) // float(env["slot_length"])))
EOF
)"
printf '{"wait_slot": %s, "waited_s": %s, "slot": %s}\n' "$WAIT_SLOT" "$left" "$slot" >"$out/wait_slot.json"
finish pass "wall-clock slot $slot reached (WAIT_SLOT $WAIT_SLOT, waited ${left} s)" "$out/wait_slot.json"
