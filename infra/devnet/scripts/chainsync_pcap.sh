#!/usr/bin/env bash
# chainsync_pcap.sh: the m7.7.8 (VNODE-496) MsgFindIntersect differential with
# Haskell as the chain-sync client. Run through infra/devnet/devnet-run (it
# exports PROJECT, PROFILE and DEVNET_LOG_DIR), on the long slot:
#   infra/devnet/devnet-run --purpose "m7.7.8 chain-sync client pcap" --duration 20m \
#       -- infra/devnet/scripts/chainsync_pcap.sh
#
# Only the two Haskell 11.2.4 nodes run; vibe-node does not. Once
# haskell-node-1 is at block MIN_BLOCKS, haskell-node-2 is stopped, a tcpdump
# sidecar joins haskell-node-1's network namespace (the client's host, which
# the in-flight bounds of the vector test need) and records haskell-node-1's
# outbound N2N connections, and haskell-node-2 starts again. haskell-node-1's
# chain-sync client then redials it and finds the intersection on a fresh
# connection, the only one the capture holds. Both ends of a connection between
# two Haskell nodes use port 3001 (outbound sockets are bound to the listening
# address), so the extract tells the client by its address (--client-addr,
# never written out), and the connection is duplex, so it keeps only
# haskell-node-1's chain-sync client instance and the replies to it.
# tests/conformance/network_oracle/capture_chainsync_client.py extracts that
# connection's chain-sync messages (payload hex only) into
# $DEVNET_LOG_DIR/$PROJECT.pcap/chainsync_client_haskell.jsonl. That file is
# what gets committed, as
# tests/conformance/vectors/network/chainsync_client_haskell.jsonl, and
# tests/conformance/test_chainsync_client_devnet_vectors.py checks it.
#
# The raw pcap carries addresses: it never leaves the devnet host. This script
# deletes it as soon as the messages are extracted, and on any exit.
#
# The sidecar: container $PROJECT-pcap, image vibe-devnet-tcpdump:local (Debian
# with the tcpdump package), --rm, NET_RAW and NET_ADMIN only, and it joins
# only this project's haskell-node-1 container (devnet-run's teardown removes
# vibe-devnet-* containers).
set -euo pipefail
: "${PROJECT:?run through infra/devnet/devnet-run}" "${PROFILE:?}" "${DEVNET_LOG_DIR:?}"
MIN_BLOCKS="${MIN_BLOCKS:-40}"
TIMEOUT="${TIMEOUT:-600}"
OUT="$DEVNET_LOG_DIR/$PROJECT.pcap"
PCAP="$OUT/hs.pcap"
SIDECAR="$PROJECT-pcap"
IMAGE=vibe-devnet-tcpdump:local
mkdir -p "$OUT"
case "$PROJECT" in vibe-devnet-*) ;; *) echo "PROJECT must start with vibe-devnet-" >&2; exit 2 ;; esac

C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")
cleanup() {
    docker stop -t 2 "$SIDECAR" >/dev/null 2>&1 || true
    rm -f "$PCAP"
}
trap cleanup EXIT

"${C[@]}" build devnet-init
"${C[@]}" run --rm -T devnet-init
docker build -q -t "$IMAGE" - <<'EOF' >/dev/null
FROM debian:bookworm-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends tcpdump \
 && rm -rf /var/lib/apt/lists/*
EOF
"${C[@]}" up -d haskell-node-1 haskell-node-2
MAGIC="$("${C[@]}" --profile probe run --rm --no-deps --entrypoint cat probe /env/devnet.json \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["testnet_magic"])')"
K="$("${C[@]}" --profile probe run --rm --no-deps --entrypoint cat probe /env/shelley-genesis.json \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["securityParam"])')"

tip_block() {
    "${C[@]}" exec -T "$1" cardano-cli query tip --testnet-magic "$MAGIC" \
        --socket-path /data/node.socket 2>/dev/null \
        | python3 -c 'import json,sys; print(json.load(sys.stdin).get("block", 0))' 2>/dev/null || echo 0
}
echo "waiting for block >= $MIN_BLOCKS on haskell-node-1 (timeout ${TIMEOUT}s)"
deadline=$((SECONDS + TIMEOUT))
until [ "$(tip_block haskell-node-1)" -ge "$MIN_BLOCKS" ]; do
    [ $SECONDS -lt $deadline ] || { echo "timed out"; exit 1; }
    sleep 10
done
NODE_VERSION="$("${C[@]}" exec -T haskell-node-1 cardano-node --version | head -1)"

cid1="$("${C[@]}" ps -q haskell-node-1)"
case "$(docker inspect -f '{{.Name}}' "$cid1")" in
    /vibe-devnet-*) ;;
    *) echo "refusing to join a container outside this project" >&2; exit 2 ;;
esac
ip1="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$cid1" | awk '{print $1}')"
echo "stopping haskell-node-2"
"${C[@]}" stop haskell-node-2
sleep 5
# haskell-node-1's outbound connections to port 3001 only (the connections
# haskell-node-2 opens to haskell-node-1:3001 are left out).
docker run -d --rm --name "$SIDECAR" --network "container:$cid1" \
    --cap-add NET_RAW --cap-add NET_ADMIN -v "$OUT:/out" "$IMAGE" \
    tcpdump -Z root -i any -U -w /out/hs.pcap \
    "(src host $ip1 and dst port 3001) or (dst host $ip1 and src port 3001)" >/dev/null
sleep 3

echo "starting haskell-node-2: haskell-node-1's chain-sync client redials it"
"${C[@]}" start haskell-node-2
deadline=$((SECONDS + TIMEOUT))
until [ "$(tip_block haskell-node-2)" -gt 0 ]; do
    [ $SECONDS -lt $deadline ] || { echo "haskell-node-2 did not come back"; exit 1; }
    sleep 5
done
sleep "${SETTLE:-90}"
docker stop -t 2 "$SIDECAR" >/dev/null
sleep 1

python3 tests/conformance/network_oracle/capture_chainsync_client.py "$PCAP" \
    --server-port 3001 --client-addr "$ip1" --client haskell --k "$K" --node-version "$NODE_VERSION" \
    --out "$OUT/chainsync_client_haskell.jsonl"
rm -f "$PCAP"
ls "$OUT"
