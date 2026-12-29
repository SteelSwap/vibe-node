#!/usr/bin/env bash
# sync_measure.sh: state-changing (it starts the vibe service: list it in the
# step's `starts`). The M7.8.9 sync throughput and memory measurement
# (vibe.tools.devnet.sync_measure): vibe joins the running devnet on an empty
# volume and syncs from the Haskell nodes while a payment load flows (to the
# Haskell node, each payment's bytes mirrored to vibe's mempool), then follows
# them for a steady window. Run it after a step that grew the chain (tx_load.sh).
#
# Settings (the step's env):
#   MEASURE_VIBE=vibe-relay        the vibe service to start and measure
#   MEASURE_HASKELL=haskell-node-1 the node it is compared with
#   MEASURE_CATCHUP_TIMEOUT_S=3600 fail if vibe is not at the Haskell tip by then
#   MEASURE_STEADY_S=600           seconds measured after the catch-up
#   MEASURE_INTERVAL=1             tip poll (seconds); mempool every 5th poll
#   MEASURE_MEM_INTERVAL=2         memory sampler (seconds)
#   MEASURE_LOAD_RATE=2            mirrored payments a second (0: none)
#   MEASURE_KEY=3                  the load pays from utxo-keys/utxo<N>
#   MEASURE_MAX_LAG=2              blocks vibe may be behind at the end
#
# Output, in $DEVNET_LOG_DIR: tips.log (TIP lines), mem.jsonl (the m7.0.13
# sampler's rows for both nodes), load.log (LOAD lines, LOAD-SUMMARY),
# memsampler.log, measure.json (the numbers: blocks/s over the catch-up,
# epochs crossed, steady-window lag, memory per window, vibe's mempool) and
# summary.json. Pass: vibe caught up and is within MEASURE_MAX_LAG blocks of
# the Haskell tip at the end.
. "$(dirname "$0")/lib.sh"
VIBE="${MEASURE_VIBE:-vibe-relay}"
HASKELL="${MEASURE_HASKELL:-haskell-node-1}"
running "$HASKELL" || finish void "$HASKELL is not running"
running "$VIBE" && finish void "$VIBE already runs; the measurement starts it on its empty volume"
rc=0
python3 -m vibe.tools.devnet.sync_measure run --vibe "$VIBE" --haskell "$HASKELL" --out "$DEVNET_LOG_DIR" \
    --catchup-timeout "${MEASURE_CATCHUP_TIMEOUT_S:-3600}" --steady "${MEASURE_STEADY_S:-600}" \
    --interval "${MEASURE_INTERVAL:-1}" --mem-interval "${MEASURE_MEM_INTERVAL:-2}" \
    --load-rate "${MEASURE_LOAD_RATE:-2}" --key "${MEASURE_KEY:-3}" --max-lag "${MEASURE_MAX_LAG:-2}" \
    >"$DEVNET_LOG_DIR/measure.json" 2>"$DEVNET_LOG_DIR/measure.err" || rc=$?
v="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["verdict"])' "$DEVNET_LOG_DIR/measure.json" 2>/dev/null || echo fail)"
why="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["reason"])' "$DEVNET_LOG_DIR/measure.json" 2>/dev/null || echo "no measure.json (exit $rc; measure.err)")"
case "$v" in pass | fail) finish "$v" "$why" "$DEVNET_LOG_DIR/measure.json" ;; esac
finish fail "unexpected verdict $v: $why" "$DEVNET_LOG_DIR/measure.json"
