#!/usr/bin/env bash
# submit_to_vibe.sh: state-changing. The M7.8.9 live differential: the same
# transactions over node-to-client LocalTxSubmission to vibe's socket and to a
# Haskell node's socket, compared verdict by verdict and reject by reject
# (scripts/submit_to_vibe.py check, in the tx-submit service: the devnet-init
# image's python3 and cardano-cli 11.2.4, the env and every node's socket
# read-only). It first waits until vibe's tip is the Haskell node's.
#
# Interface (stable; other lanes call this step):
#   SUBMIT_VIBE=vibe-relay        the vibe service whose socket gets the
#                                 transactions: vibe-relay, vibe-node or
#                                 vibe-uv-standin (it must run: start it in an
#                                 earlier step, e.g. start_service.sh)
#   SUBMIT_HASKELL=haskell-node-1 the Haskell node they are compared with
#   SUBMIT_KEY=3                  pay from the env's utxo-keys/utxo<N> (tx_load.sh
#                                 pays from 1 and 2: keep them apart)
#   SUBMIT_CASES=all              or a comma-separated subset of the cases in
#                                 submit_to_vibe.py's docstring
#   SUBMIT_RETRIES=5              sends of a rejection pair that raced a tip change
#   SUBMIT_SYNC_TIMEOUT_S=600     the wait for vibe to reach the Haskell tip
#   SUBMIT_DRY_RUN=1              print the command and settings, run nothing
#                                 (no docker; works outside a battery)
#
# Output, in $DEVNET_LOG_DIR: submit.log (SUBMIT-SYNC, one SUBMIT line per
# transaction with both answers, ApplyTxErr hex, both mempools' MsgAcquired
# slot, GetSizes and HasTx, then SUBMIT-SUMMARY), submit.err, submit.json (the
# SUBMIT-SUMMARY object: the verdict table, verdict_mismatches,
# mempool_mismatches, void_cases) and summary.json. The Haskell node is the
# oracle: a case where it gave no answer (a transport failure, its
# LocalTxMonitor failing) is void, whatever vibe did. Exit 1 fail: on a case
# Haskell answered, vibe's verdict, a rejection's bytes or vibe's mempool
# after the submission (GetSizes, HasTx) differs (a vibe transport failure
# included), or the transactions could not be built; else 2 void: a case is
# void, a service is not running, or vibe never reached the Haskell tip; else
# 0 pass.
set -euo pipefail
VIBE="${SUBMIT_VIBE:-vibe-relay}"
HASKELL="${SUBMIT_HASKELL:-haskell-node-1}"
KEY="${SUBMIT_KEY:-3}"
CASES="${SUBMIT_CASES:-all}"
RETRIES="${SUBMIT_RETRIES:-5}"
SYNC_TIMEOUT="${SUBMIT_SYNC_TIMEOUT_S:-600}"
CMD=(docker compose --profile submit run --rm -T --no-deps tx-submit /opt/submit/submit_to_vibe.py check
    --haskell "$HASKELL" --vibe "$VIBE" --key "$KEY" --cases "$CASES" --retries "$RETRIES"
    --sync-timeout "$SYNC_TIMEOUT")
if [ "${SUBMIT_DRY_RUN:-0}" = 1 ]; then
    echo "submit_to_vibe: $VIBE against $HASKELL, key utxo$KEY, cases $CASES"
    echo "+ ${CMD[*]}"
    exit 0
fi
. "$(dirname "$0")/lib.sh"
case "$VIBE" in vibe-relay | vibe-node | vibe-uv-standin) ;; *) finish void "SUBMIT_VIBE must be vibe-relay, vibe-node or vibe-uv-standin" ;; esac
case "$HASKELL" in haskell-node-1 | haskell-node-2) ;; *) finish void "SUBMIT_HASKELL must be haskell-node-1 or haskell-node-2" ;; esac
for svc in "$HASKELL" "$VIBE"; do
    running "$svc" || finish void "$svc is not running"
done

rc=0
"${CMD[@]}" >"$DEVNET_LOG_DIR/submit.log" 2>"$DEVNET_LOG_DIR/submit.err" || rc=$?
python3 - "$DEVNET_LOG_DIR/submit.log" "$rc" >"$DEVNET_LOG_DIR/submit.json" <<'PY'
import json, sys
summary = None
for line in open(sys.argv[1], errors="replace"):
    if line.startswith("SUBMIT-SUMMARY "):
        summary = json.loads(line[len("SUBMIT-SUMMARY "):])
if summary is None:
    summary = {"verdict": "fail", "reason": f"no SUBMIT-SUMMARY line (exit {sys.argv[2]}; submit.err)"}
summary["runner_exit"] = int(sys.argv[2])
print(json.dumps(summary, sort_keys=True))
PY
running "$VIBE" || finish fail "$VIBE stopped during the submissions" "$DEVNET_LOG_DIR/submit.json"
v="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["verdict"])' "$DEVNET_LOG_DIR/submit.json")"
why="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["reason"])' "$DEVNET_LOG_DIR/submit.json")"
case "$v" in pass | fail | void) finish "$v" "$why" "$DEVNET_LOG_DIR/submit.json" ;; esac
finish fail "unexpected verdict $v: $why" "$DEVNET_LOG_DIR/submit.json"
