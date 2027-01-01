#!/usr/bin/env bash
# tx_load.sh: state-changing. A steady load of simple Conway payments on the
# battery's running devnet (scripts/tx_load.py, in the gov-runner service:
# docker compose run --rm -T --no-deps, the devnet-init image's python3 and
# cardano-cli 11.2.4, the env and both Haskell nodes' sockets read-only).
# Each target node gets its own chain of payments from its own genesis UTxO
# key, each spending the previous payment's change, submitted over
# node-to-client LocalTxSubmission at the set total rate for the set time.
#
# Settings (the step's env):
#   TX_LOAD_NODES=haskell-node-1   target services, comma-separated (the i-th
#                                  pays from utxo-keys/utxo<i>)
#   TX_LOAD_RATE=1                 payments a second, all targets together
#   TX_LOAD_DURATION=300           seconds
#   TX_LOAD_AMOUNT, TX_LOAD_FEE    lovelace (default 2 ada and 0.5 ada)
#   TX_LOAD_MIN_ACCEPTED=1         pass needs at least this many accepted ...
#   TX_LOAD_MAX_REJECTED=0         ... and at most this many rejected plus
#                                  errors (build, sign or transport failures).
#                                  An orphaned reject (its input was the change
#                                  of a payment a fork dropped from the mempool:
#                                  tx_load.py's docstring) is counted and shown,
#                                  not held against the step
#   TX_LOAD_DRY_RUN=1              print the command and settings, run nothing
#                                  (no docker; works outside a battery)
#
# Output: tx_load.log (one TXLOAD line per payment, then TXLOAD-SUMMARY) and
# summary.json with submitted, accepted, rejected, orphaned, errors, starved
# and confirmed counts. "Accepted" is MsgAcceptTx: into the node's mempool;
# confirmed (accepted payments in a block when the run ends) is information.
set -euo pipefail
NODES="${TX_LOAD_NODES:-haskell-node-1}"
RATE="${TX_LOAD_RATE:-1}"
DURATION="${TX_LOAD_DURATION:-300}"
MIN_ACCEPTED="${TX_LOAD_MIN_ACCEPTED:-1}"
MAX_REJECTED="${TX_LOAD_MAX_REJECTED:-0}"
CMD=(docker compose --profile governance run --rm -T --no-deps --entrypoint python3
    gov-runner /opt/gov/tx_load.py --nodes "$NODES" --rate "$RATE" --duration "$DURATION")
[ -z "${TX_LOAD_AMOUNT:-}" ] || CMD+=(--amount "$TX_LOAD_AMOUNT")
[ -z "${TX_LOAD_FEE:-}" ] || CMD+=(--fee "$TX_LOAD_FEE")
if [ "${TX_LOAD_DRY_RUN:-0}" = 1 ]; then
    echo "tx_load: nodes $NODES, rate $RATE/s, ${DURATION}s; pass: accepted >= $MIN_ACCEPTED, rejected + errors <= $MAX_REJECTED"
    echo "+ ${CMD[*]}"
    exit 0
fi
. "$(dirname "$0")/lib.sh"
for v in "$MIN_ACCEPTED" "$MAX_REJECTED"; do
    case "$v" in "" | *[!0-9]*) finish fail "TX_LOAD_MIN_ACCEPTED and TX_LOAD_MAX_REJECTED must be counts" ;; esac
done
IFS=, read -r -a targets <<<"$NODES"
for svc in "${targets[@]}"; do
    running "$svc" || finish void "target $svc is not running"
done

rc=0
"${CMD[@]}" >"$DEVNET_LOG_DIR/tx_load.log" 2>"$DEVNET_LOG_DIR/tx_load.err" || rc=$?
python3 - "$DEVNET_LOG_DIR/tx_load.log" "$rc" "$MIN_ACCEPTED" "$MAX_REJECTED" \
    >"$DEVNET_LOG_DIR/tx-load.json" <<'PY'
import json, sys

log, rc, lo, hi = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
summary = None
for line in open(log, errors="replace"):
    if line.startswith("TXLOAD-SUMMARY "):
        summary = json.loads(line[len("TXLOAD-SUMMARY "):])
doc = {"runner_exit": rc, "summary": summary, "problems": []}
if rc != 0:
    doc["problems"].append(f"tx_load.py exit {rc} (tx_load.err)")
if summary is None:
    doc["problems"].append("no TXLOAD-SUMMARY line")
else:
    if summary["accepted"] < lo:
        doc["problems"].append(f"{summary['accepted']} accepted, fewer than {lo}")
    bad = summary["rejected"] + summary["errors"]
    if bad > hi:
        doc["problems"].append(f"{summary['rejected']} rejected and {summary['errors']} errors, more than {hi}")
print(json.dumps(doc, sort_keys=True))
PY
why="$(python3 -c 'import json, sys; print("; ".join(json.load(open(sys.argv[1]))["problems"]))' \
    "$DEVNET_LOG_DIR/tx-load.json")"
counts="$(python3 -c 'import json, sys; s = json.load(open(sys.argv[1]))["summary"] or {}
print(", ".join(f"{k} {s.get(k)}" for k in ("submitted", "accepted", "rejected", "orphaned", "errors", "starved", "confirmed")))' \
    "$DEVNET_LOG_DIR/tx-load.json")"
[ -n "$why" ] || finish pass "tx load to $NODES: $counts" "$DEVNET_LOG_DIR/tx-load.json"
finish fail "tx load to $NODES: $why ($counts)" "$DEVNET_LOG_DIR/tx-load.json"
