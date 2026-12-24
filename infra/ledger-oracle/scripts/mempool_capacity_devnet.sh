#!/usr/bin/env bash
# mempool_capacity_devnet.sh: the mempool capacity a live cardano-node 11.2.4
# reports on the devnet, next to the protocol parameters it computes it from
# (module m7.8.3, VNODE-657). Run it only through the devnet lock:
#
#   infra/devnet/devnet-run --purpose "m7.8.3a mempool capacity" --slot short \
#       --duration 15m -- infra/ledger-oracle/scripts/mempool_capacity_devnet.sh
#
# It brings up the two Haskell block producers of the profile, waits until
# haskell-node-1 has adopted a block (so its ledger tip is in Conway and
# `query protocol-parameters` answers), then records, from that one node:
#   tx_mempool_info      `conway query tx-mempool info` (LocalTxMonitor
#                        MsgGetSizes: capacityInBytes, sizeInBytes, numberOfTxs)
#   protocol_parameters  `conway query protocol-parameters`
#   tip                  `query tip`
# into $DEVNET_LOG_DIR/$PROJECT-mempool-capacity/capacity_devnet.json. Copy that
# file to tests/conformance/vectors/mempool/capacity_devnet.json; the test
# test_capacity.py::test_capacity_in_bytes_matches_devnet_node compares it with
# vibe's computeMempoolCapacity (it skips while the file is absent).
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${PROFILE:?}" "${DEVNET_LOG_DIR:?}"
TIMEOUT="${TIMEOUT:-600}"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")
out="$DEVNET_LOG_DIR/$PROJECT-mempool-capacity"
mkdir -p "$out"

"${C[@]}" up -d haskell-node-1 haskell-node-2
meta="$("${C[@]}" run --rm --no-deps --entrypoint cat probe /env/devnet.json)"
magic="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["testnet_magic"])' "$meta")"
cli() { "${C[@]}" exec -T haskell-node-1 cardano-cli "$@" --testnet-magic "$magic" --socket-path /data/node.socket; }

deadline=$((SECONDS + TIMEOUT))
while [ $SECONDS -lt $deadline ]; do
    tip="$(cli query tip 2>/dev/null || true)"
    if python3 -c 'import json,sys; t=json.loads(sys.argv[1]); sys.exit(0 if t.get("block",0)>=1 and t.get("era")=="Conway" else 1)' "$tip" 2>/dev/null; then
        break
    fi
    sleep 2
done
info="$(cli conway query tx-mempool info)"
pparams="$(cli conway query protocol-parameters)"
tip="$(cli query tip)"
python3 - "$info" "$pparams" "$tip" "$PROFILE" "$out/capacity_devnet.json" <<'EOF'
import json, sys
info, pparams, tip, profile, path = sys.argv[1:]
doc = {
    "meta": {
        "script": "infra/ledger-oracle/scripts/mempool_capacity_devnet.sh",
        "profile": profile,
        "node": "haskell-node-1",
        "override": None,
    },
    "tx_mempool_info": json.loads(info),
    "protocol_parameters": json.loads(pparams),
    "tip": json.loads(tip),
}
with open(path, "w") as f:
    json.dump(doc, f, indent=2)
    f.write("\n")
print(f"mempool_capacity_devnet: wrote {path}")
EOF
