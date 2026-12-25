#!/usr/bin/env bash
# n2n_limits_devnet.sh: the N2N driver-limits differential (module m7.7.3,
# VNODE-452). Runs n2n_limits_probe.py against haskell-node-1 and vibe-node on
# the devnet's compose network, from the devnet-init image (the `probe`
# service). vibe-node runs as the keyless relay (compose profile vibe-relay:
# no key flag, no key mount), so it never forges. Run it only through the
# devnet lock:
#
#   infra/devnet/devnet-run --purpose "m7.7.3 N2N driver-limits differential" \
#       --duration 30m -- infra/ledger-oracle/scripts/n2n_limits_devnet.sh
#
# Results land in $DEVNET_LOG_DIR/$PROJECT-n2n-limits/{haskell,vibe}.json.
# Copy both into tests/conformance/vectors/network/n2n_limits/ and run
#
#   uv run pytest tests/conformance/test_n2n_limits_differential.py
#
# HOLD_S (default 60) is how long each silent case waits.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"
HOLD_S="${HOLD_S:-60}"
WARMUP_S="${WARMUP_S:-90}"

C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT" --profile vibe-relay --profile probe)
out="$DEVNET_LOG_DIR/$PROJECT-n2n-limits"
mkdir -p "$out"

"${C[@]}" build -q devnet-init vibe-relay
"${C[@]}" run --rm -T devnet-init
MAGIC="$("${C[@]}" run --rm --no-deps --entrypoint cat probe /env/devnet.json \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["testnet_magic"])')"
"${C[@]}" up -d --no-deps haskell-node-1 haskell-node-2 vibe-relay
# devnet-run saves the logs and tears the project down.
echo "n2n_limits_devnet: waiting ${WARMUP_S}s for the nodes to listen"
sleep "$WARMUP_S"

for target in haskell-node-1:haskell vibe-relay:vibe; do
    host="${target%%:*}" label="${target##*:}"
    "${C[@]}" run --rm -T --no-deps --user "$(id -u):$(id -g)" \
        -v "$PWD/infra/ledger-oracle/scripts:/scripts:ro" -v "$out:/out" \
        probe /scripts/n2n_limits_probe.py --target "$host:3001" --magic "$MAGIC" \
        --label "$label" --hold "$HOLD_S" --out "/out/$label.json"
done

echo "n2n_limits_devnet: results in $out"
ls -la "$out"
