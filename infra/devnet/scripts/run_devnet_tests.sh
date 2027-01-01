#!/usr/bin/env bash
# run_devnet_tests.sh: run tests/integration/devnet against the devnet's
# Haskell nodes. Run through infra/devnet/devnet-run, e.g.
#   infra/devnet/devnet-run --purpose "devnet tests" --duration 40m \
#       -- infra/devnet/scripts/run_devnet_tests.sh
#
# The chain-sync gate test reads 1,000 headers, so by default the environment
# is generated with --active-slots-coeff 0.2 (cardano-testnet's default is 0.05)
# to reach that height in minutes; every other parameter is the profile's.
# DEVNET_INIT_ARGS replaces that default (e.g. '--active-slots-coeff 0.5' for a
# bring-up of about 5 minutes); MIN_BLOCKS sets the height to wait for.
#
# While it waits, every 10 s it records haskell-node-1's own answers to
# `query tip`, `query protocol-state` (CBOR) and `query era-history` into the
# dump volume (scripts/sample_haskell_queries.sh), which the tests read at
# /dump next to the generated environment at /env.
# Extra arguments go to pytest. test_leader_f_one_live.py needs an
# activeSlotsCoeff = 1 genesis and vibe-node as pool 3, so it is left to
# scripts/run_f_one.sh. test_power_loss.py (m7.0.14) runs on the operator's
# machine and starts its own devnet-run runs (killcycle.sh MODE=power-loss),
# so it is left out too: inside the compose network it would only skip, and
# --require-oracles fails a skip. test_chain_order_devnet.py (M7.3.5) reads the
# frozen M7.3.8c injector run under infra/devnet/results/, which the
# devnet-tests image does not hold (it copies tests/, not infra/), and drives
# nothing on this devnet, so it is left out as well; it runs with the default
# test paths everywhere else.
# test_forge_kes_period_live.py (M7.8.15a) is left out for the same reason
# until a driver runs it: it reads the logs of a dedicated run with a short
# slotsPerKESPeriod (VIBE_DEVNET_KES_*), which no script makes yet (the lane
# devnet-checks row of milestones.md).
set -euo pipefail
: "${PROJECT:?run through infra/devnet/devnet-run}"
export DEVNET_INIT_ARGS="${DEVNET_INIT_ARGS:---active-slots-coeff 0.2}"
MIN_BLOCKS="${MIN_BLOCKS:-1010}"
TIMEOUT="${TIMEOUT:-2400}"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")

"${C[@]}" build devnet-init
"${C[@]}" --profile tests build devnet-tests
"${C[@]}" up -d haskell-node-1 haskell-node-2

# One sample of Haskell's answers (never fatal: the tests judge coverage).
samples=0
sample() {
    samples=$((samples + 1))
    "${C[@]}" exec -T -e N="$(printf '%04d' "$samples")" -e MAGIC="${DEVNET_MAGIC:-42}" \
        haskell-node-1 sh -s <infra/devnet/scripts/sample_haskell_queries.sh >/dev/null 2>&1 || true
}

echo "waiting for block >= $MIN_BLOCKS on haskell-node-1 (timeout ${TIMEOUT}s)"
deadline=$((SECONDS + TIMEOUT))
while :; do
    block="$("${C[@]}" exec -T haskell-node-1 cardano-cli query tip --testnet-magic "${DEVNET_MAGIC:-42}" \
        --socket-path /data/node.socket 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("block", 0))' 2>/dev/null || echo 0)"
    [ "$block" -gt 0 ] && sample
    [ "$block" -ge "$MIN_BLOCKS" ] && break
    [ $SECONDS -lt $deadline ] || { echo "timed out at block $block"; exit 1; }
    sleep 10
done
sample
echo "tip block $block; $samples query samples in the dump volume"

"${C[@]}" --profile tests run --rm devnet-tests tests/integration/devnet \
    --ignore=tests/integration/devnet/test_leader_f_one_live.py \
    --ignore=tests/integration/devnet/test_power_loss.py \
    --ignore=tests/integration/devnet/test_forge_kes_period_live.py \
    --ignore=tests/integration/devnet/test_chain_order_devnet.py -p no:cacheprovider -ra --require-oracles "$@" \
    | tee "$DEVNET_LOG_DIR/$PROJECT.pytest.txt"
