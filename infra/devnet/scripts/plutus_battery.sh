#!/usr/bin/env bash
# plutus_battery.sh: the live Plutus battery (module 5.10, VNODE-571) against the
# devnet's two Haskell nodes. Run it only through infra/devnet/devnet-run (it
# exports PROJECT, PROFILE, DEVNET_LOG_DIR):
#
#   infra/devnet/devnet-run --purpose "5.10 Plutus devnet battery" --duration 30m \
#       --profile conway -- infra/devnet/scripts/plutus_battery.sh
#
# As smoke.sh: build devnet-init, start haskell-node-1 and haskell-node-2 and wait
# until they agree on a tip. Then one container of the devnet-init image, with no
# network, the run's env volume (read only) and haskell-node-1's data volume (its
# node.socket, read only), runs scripts/plutus_battery.py (phases $PHASES,
# default P0,P1). Every result is a "BATTERY <json>" line of the console; freeze
# them with
#
#   cd packages/vibe-cardano && uv run python -m tests.plutus.ledger.plutus_devnet freeze <console>
#
# (<console> in a scratch directory outside the repository: the raw console names
# the host.)
#
# vibe-node takes no part: the Haskell nodes are the oracle. Keys: create-env puts
# every key under the env volume's *-keys/ and stake-delegators/ directories; only
# cardano-cli reads them, nothing prints them, and the volumes (keys and chain
# databases) go with the run's compose project in the devnet-run teardown. The
# battery container is --rm and named $PROJECT-battery, so the teardown sweep
# removes it whatever happens.
set -euo pipefail

: "${PROJECT:?run through infra/devnet/devnet-run}" "${PROFILE:?}" "${DEVNET_LOG_DIR:?}"
PHASES="${PHASES:-P0,P1}"
MIN_BLOCKS="${MIN_BLOCKS:-5}"
TIMEOUT="${TIMEOUT:-600}"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")
BATTERY="$PROJECT-battery"

cleanup() {
    docker rm -f "$BATTERY" >/dev/null 2>&1 || true
}
trap cleanup EXIT

"${C[@]}" build devnet-init
init_id="$(docker image inspect -f '{{.Id}}' vibe-devnet-init:11.2.4)"
oracle_id="$(docker image inspect -f '{{.Id}}' "${HASKELL_IMAGE:-vibe-node/haskell-oracle:11.2.4}")"
printf 'BATTERY {"kind":"images","devnet_init_image_id":"%s","haskell_oracle_image_id":"%s","profile":"%s","revision":"%s"}\n' \
    "$init_id" "$oracle_id" "$PROFILE" "${VIBE_DEVNET_REVISION:-}"

"${C[@]}" up -d haskell-node-1 haskell-node-2
magic="$("${C[@]}" run --rm --no-deps --entrypoint cat probe /env/devnet.json \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["testnet_magic"])')"
# compact: one JSON line from stdin ("null" if it is not JSON), for a BATTERY record.
compact() { python3 -c 'import json,sys
try: print(json.dumps(json.loads(sys.stdin.read()), separators=(",", ":")))
except ValueError: print("null")'; }
cli() { local node=$1; shift; "${C[@]}" exec -T "$node" cardano-cli "$@" --testnet-magic "$magic" --socket-path /data/node.socket; }

echo "waiting for both nodes to agree on a tip with block >= $MIN_BLOCKS (timeout ${TIMEOUT}s)"
deadline=$((SECONDS + TIMEOUT))
agreed=0
while [ $SECONDS -lt $deadline ]; do
    tip1="$(cli haskell-node-1 query tip 2>/dev/null || true)"
    tip2="$(cli haskell-node-2 query tip 2>/dev/null || true)"
    if python3 - "$tip1" "$tip2" "$MIN_BLOCKS" <<'EOF'
import json, sys
try:
    a, b = json.loads(sys.argv[1]), json.loads(sys.argv[2])
except ValueError:
    sys.exit(1)
sys.exit(0 if a.get("hash") and a["hash"] == b.get("hash") and a.get("block", 0) >= int(sys.argv[3]) else 1)
EOF
    then agreed=1; break; fi
    sleep 2
done
printf 'BATTERY {"kind":"tips_agree","agreed":%s,"node1":%s,"node2":%s}\n' \
    "$([ "$agreed" = 1 ] && echo true || echo false)" "$(printf '%s' "$tip1" | compact)" \
    "$(printf '%s' "$tip2" | compact)"
[ "$agreed" = 1 ] || { echo "plutus_battery: the nodes never agreed on a tip" >&2; exit 1; }

docker run --rm --name "$BATTERY" --network none \
    -v "${PROJECT}_env:/env:ro" -v "${PROJECT}_node1:/node1:ro" \
    -v "$PWD/infra/devnet/scripts:/battery:ro" \
    -v "$PWD/infra/ledger-oracle/scripts:/oracle-scripts:ro" \
    -e PYTHONDONTWRITEBYTECODE=1 \
    "$init_id" \
    python3 /battery/plutus_battery.py --socket /node1/node.socket --env /env \
    --cases /battery/plutus_battery_cases.json --phases "$PHASES"

tip1="$(cli haskell-node-1 query tip 2>/dev/null | compact || echo null)"
tip2="$(cli haskell-node-2 query tip 2>/dev/null | compact || echo null)"
printf 'BATTERY {"kind":"final_tips","node1":%s,"node2":%s}\n' "$tip1" "$tip2"
