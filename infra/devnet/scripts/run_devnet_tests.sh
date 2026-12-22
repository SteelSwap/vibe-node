#!/usr/bin/env bash
# run_devnet_tests.sh: run tests/integration/devnet against the devnet's
# Haskell nodes. Run through infra/devnet/devnet-run, e.g.
#   infra/devnet/devnet-run --purpose "devnet tests" --duration 40m \
#       -- infra/devnet/scripts/run_devnet_tests.sh
#
# The chain-sync gate test reads 1,000 headers, so the environment is generated
# with --active-slots-coeff 0.2 (cardano-testnet's default is 0.05) to reach
# that height in minutes; every other parameter is the profile's.
# Extra arguments go to pytest.
set -euo pipefail
: "${PROJECT:?run through infra/devnet/devnet-run}"
export DEVNET_INIT_ARGS="${DEVNET_INIT_ARGS:---active-slots-coeff 0.2}"
MIN_BLOCKS="${MIN_BLOCKS:-1010}"
TIMEOUT="${TIMEOUT:-2400}"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")

"${C[@]}" build devnet-init
"${C[@]}" --profile tests build devnet-tests
"${C[@]}" up -d haskell-node-1 haskell-node-2

echo "waiting for block >= $MIN_BLOCKS on haskell-node-1 (timeout ${TIMEOUT}s)"
deadline=$((SECONDS + TIMEOUT))
while :; do
    block="$("${C[@]}" exec -T haskell-node-1 cardano-cli query tip --testnet-magic "${DEVNET_MAGIC:-42}" \
        --socket-path /data/node.socket 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("block", 0))' 2>/dev/null || echo 0)"
    [ "$block" -ge "$MIN_BLOCKS" ] && break
    [ $SECONDS -lt $deadline ] || { echo "timed out at block $block"; exit 1; }
    sleep 10
done
echo "tip block $block"

"${C[@]}" --profile tests run --rm devnet-tests tests/integration/devnet -p no:cacheprovider -ra --require-oracles "$@" \
    | tee "$DEVNET_LOG_DIR/$PROJECT.pytest.txt"
