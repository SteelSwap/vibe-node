#!/usr/bin/env bash
# chaindb_capture.sh: chains, forks and an ImmutableDB with transactions from
# two live Haskell 11.2.4 nodes (M7.0.11c, Plane VNODE-748). No vibe-node takes
# part: everything it records is Haskell's.
#
# Run only through infra/devnet/devnet-run (it exports PROJECT, PROFILE,
# HASKELL_IMAGE and DEVNET_LOG_DIR, checks that HASKELL_IMAGE is the pinned
# haskell-oracle build, and holds the devnet lock):
#
#   infra/devnet/devnet-run --slot long --profile conway \
#       --purpose 'M7.0.11c ChainDB capture' --duration 45m \
#       -- infra/devnet/scripts/chaindb_capture.sh
#
# What it does, on the `conway` profile (500-slot epochs of 0.1 s, f = 0.05,
# k = 5; pools 1 and 2 run, pool 3's slots stay empty):
#
#   1. haskell-node-1 and haskell-node-2 start on a fresh environment; once the
#      chain has WARMUP_BLOCKS blocks a transaction load starts against each
#      node (scripts/chaindb_capture.py load: node 1 spends genesis key utxo1,
#      node 2 utxo2), so the blocks carry transactions.
#   2. ROUNDS partitions: haskell-node-2 leaves the compose network for
#      PARTITION_SECONDS (each side keeps forging on its own chain, so the two
#      fork), then every node's selected chain is read over node-to-client
#      chain-sync (`snap`, label rN-split); node 2 rejoins, and the chains are
#      read every second until both nodes select the same tip (label
#      rN-healed: Haskell's own resolution of the fork); CONNECTED_SECONDS
#      pass before the next round.
#   3. The load stops; once both nodes agree and the chain has grown
#      FINAL_BLOCKS more blocks (every transaction-bearing block of the
#      rounds is then in the ImmutableDB), the chains are read (label final),
#      both nodes stop (SIGTERM, a clean ChainDB close), and their databases
#      (immutable/ and volatile/) are copied out; `store` stores the ledger
#      along node 1's ImmutableDB with db-analyser.
#
# Partitions are short (k = 5: a fork of at most k blocks on the losing side
# heals); a round whose split chains do not differ, or that never heals within
# HEAL_SECONDS, is recorded as such in facts.json, never retried.
#
# Output: $DEVNET_LOG_DIR/$PROJECT.chaindb-capture/ with facts.json (the
# rounds, times and tips; the node image ID and `cardano-node --version`),
# devnet.json, env/ (genesis and configuration files, no keys), blocks/
# (every block chain-sync served, by header hash), snaps/ (each node's chain
# at each label), db/node1 and db/node2 (the stopped nodes' ChainDBs), chain/
# (node 1's ImmutableDB and the db-analyser snapshots), load-*.jsonl and
# haskell-nodes.log; and, between "=== CAPTURE-TAR-BEGIN" and
# "=== CAPTURE-TAR-END" on the console, the directory without the log as a
# base64 tar.gz, which `python -m vibe.tools.oracle.chaindb_vectors --capture`
# adopts (the fork fixture, and the ImmutableDB as block_vectors' chain).
#
# Every key is the run's own (the environment's generated keys, in its env
# volume); none is copied out, and the exit trap takes the project down with
# `down -v`.
set -euo pipefail

: "${PROJECT:?run through infra/devnet/devnet-run}" "${PROFILE:?}" "${DEVNET_LOG_DIR:?}"
: "${HASKELL_IMAGE:?run through infra/devnet/devnet-run}"
# The partitions and the heal wait are sized for k = 5 and f = 0.05: any other
# profile (conway-k10 included) is refused here, and another k or f through
# DEVNET_INIT_ARGS after bring-up.
[ "$PROFILE" = conway ] || {
    echo "chaindb_capture: needs --profile conway (k = 5, f = 0.05), not $PROFILE" >&2
    exit 2
}
ROUNDS="${ROUNDS:-3}"
WARMUP_BLOCKS="${WARMUP_BLOCKS:-3}"
PARTITION_SECONDS="${PARTITION_SECONDS:-15}"
CONNECTED_SECONDS="${CONNECTED_SECONDS:-20}"
HEAL_SECONDS="${HEAL_SECONDS:-120}"
FINAL_BLOCKS="${FINAL_BLOCKS:-8}"
OUT="$DEVNET_LOG_DIR/$PROJECT.chaindb-capture"
CAP="$PROJECT-capture"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")
mkdir -p "$OUT"
log() { echo "chaindb_capture: $(date -u +%H:%M:%S) $*"; }
fail() { echo "chaindb_capture: FAIL: $*" >&2; exit 1; }

on_exit() {
    local rc=$?
    set +e
    "${C[@]}" logs --no-color --timestamps haskell-node-1 haskell-node-2 \
        >"$OUT/haskell-nodes.log" 2>&1
    # The helper runs as root (the nodes' sockets are root's): hand its output back.
    docker exec "$CAP" chown -R "$(id -u):$(id -g)" /out >/dev/null 2>&1
    docker rm -f "$CAP" >/dev/null 2>&1
    "${C[@]}" down -v --remove-orphans >/dev/null 2>&1
    log "exit $rc; results in $OUT"
    exit "$rc"
}
trap on_exit EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

x() {  # x NODE CMD...: CMD in NODE's container, with its socket and network id
    local node=$1
    shift
    "${C[@]}" exec -T -e CARDANO_NODE_SOCKET_PATH=/data/node.socket \
        -e CARDANO_NODE_NETWORK_ID="$MAGIC" "$node" "$@"
}
py() {  # py EXPR JSON...: EXPR over the parsed JSON arguments a[0], a[1], ...
    local expr=$1
    shift
    python3 -c "import json, sys
a = [json.loads(s) for s in sys.argv[1:]]
print($expr)" "$@"
}
tip() { x "$1" cardano-cli conway query tip; }
cap() { docker exec "$CAP" python3 /infra/devnet/scripts/chaindb_capture.py "$@"; }
snap() { cap snap --label "$1" --nodes n1=/n1/node.socket,n2=/n2/node.socket --magic "$MAGIC" --out /out; }
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
EVENTS="$OUT/events.tsv"
: >"$EVENTS"
event() { printf '%s\t%s\n' "$(now)" "$*" >>"$EVENTS"; log "$*"; }

# ---------------------------------------------------------------------------
# Bring-up
# ---------------------------------------------------------------------------
"${C[@]}" build devnet-init
"${C[@]}" run --rm -T devnet-init
META="$("${C[@]}" --profile probe run --rm --no-deps --entrypoint cat probe /env/devnet.json)"
printf '%s\n' "$META" >"$OUT/devnet.json"
MAGIC="$(py 'a[0]["testnet_magic"]' "$META")"
[ "$(py 'a[0]["security_param"]' "$META")" = 5 ] || fail "expected k = 5 ($META)"
[ "$(py 'a[0]["active_slots_coeff"]' "$META")" = 0.05 ] || fail "expected f = 0.05 ($META)"
"${C[@]}" up -d haskell-node-1 haskell-node-2
event up
deadline=$((SECONDS + 600))
until tip haskell-node-1 >/dev/null 2>&1 && tip haskell-node-2 >/dev/null 2>&1; do
    [ $SECONDS -lt $deadline ] || fail "the nodes never answered query tip"
    sleep 2
done
NODE_VERSION="$(x haskell-node-1 cardano-node --version)"
NODE_IMAGE_ID="$(docker image inspect -f '{{.Id}}' "$HASKELL_IMAGE")"
INIT_IMAGE_ID="$(docker image inspect -f '{{.Id}}' vibe-devnet-init:11.2.4)"
# devnet-init (create-env, db-analyser) must be built FROM the pinned base: the
# base's layers a prefix of its own.
base_layers="$(docker image inspect -f '{{range .RootFS.Layers}}{{.}} {{end}}' "$HASKELL_IMAGE")"
init_layers="$(docker image inspect -f '{{range .RootFS.Layers}}{{.}} {{end}}' vibe-devnet-init:11.2.4)"
FROM_BASE=false
[ "${init_layers#"$base_layers"}" = "$init_layers" ] || FROM_BASE=true
CID1="$("${C[@]}" ps -aq haskell-node-1)" CID2="$("${C[@]}" ps -aq haskell-node-2)"
vol() { docker inspect -f "{{range .Mounts}}{{if eq .Destination \"$2\"}}{{.Name}}{{end}}{{end}}" "$1"; }
VOL1="$(vol "$CID1" /data)" VOL2="$(vol "$CID2" /data)" ENV_VOL="$(vol "$CID1" /env)"
[ -n "$VOL1" ] && [ -n "$VOL2" ] && [ -n "$ENV_VOL" ] || fail "cannot find the nodes' volumes"
# The helper: devnet-init (python3 and the 11.2.4 binaries), no network, both
# nodes' data volumes read-only (their sockets), the environment read-only.
docker run -d --name "$CAP" --network none -e HOME=/tmp \
    -v "$VOL1:/n1:ro" -v "$VOL2:/n2:ro" -v "$ENV_VOL:/env:ro" \
    -v "$PWD/infra:/infra:ro" -v "$OUT:/out" \
    --entrypoint sleep vibe-devnet-init:11.2.4 infinity >/dev/null
net="${PROJECT}_default"

deadline=$((SECONDS + 300))
until [ "$(py 'a[0].get("block", -1)' "$(tip haskell-node-1)")" -ge "$WARMUP_BLOCKS" ]; do
    [ $SECONDS -lt $deadline ] || fail "no $WARMUP_BLOCKS blocks after 300 s"
    sleep 1
done
for n in 1 2; do
    docker exec -d "$CAP" python3 /infra/devnet/scripts/chaindb_capture.py load \
        --node "n$n" --socket "/n$n/node.socket" --payer "$n" --magic "$MAGIC" \
        --stop /out/stop-load --out /out
done
event load.start
sleep "$CONNECTED_SECONDS"
snap warm >/dev/null

# ---------------------------------------------------------------------------
# Partition rounds
# ---------------------------------------------------------------------------
ROUND_FACTS=()
for r in $(seq 1 "$ROUNDS"); do
    docker network disconnect "$net" "$CID2"
    event "r$r.disconnected"
    sleep "$PARTITION_SECONDS"
    split="$(snap "r$r-split")"
    event "r$r.split $split"
    docker network connect --alias haskell-node-2 "$net" "$CID2"
    event "r$r.reconnected"
    healed=null
    deadline=$((SECONDS + HEAL_SECONDS))
    while [ $SECONDS -lt $deadline ]; do
        s="$(snap "r$r-heal")" || { sleep 1; continue; }
        if [ "$(py 'a[0]["n1"] == a[0]["n2"] and a[0]["n1"] is not None' "$s")" = True ]; then
            docker exec "$CAP" cp "/out/snaps/r$r-heal.json" "/out/snaps/r$r-healed.json"
            healed="$s"
            break
        fi
        sleep 1
    done
    docker exec "$CAP" rm -f "/out/snaps/r$r-heal.json"
    event "r$r.healed $healed"
    ROUND_FACTS+=("{\"round\": $r, \"split\": $split, \"healed\": $healed}")
    sleep "$CONNECTED_SECONDS"
done

# ---------------------------------------------------------------------------
# Final chain, stop, store
# ---------------------------------------------------------------------------
docker exec "$CAP" touch /out/stop-load
event load.stop
B0="$(py 'a[0]["block"]' "$(tip haskell-node-1)")"
deadline=$((SECONDS + 600))
while :; do
    s="$(snap final)"
    if [ "$(py 'a[0]["n1"] == a[0]["n2"] and a[0]["n1"][2] >= a[1] + a[2]' "$s" "$B0" "$FINAL_BLOCKS")" = True ]; then
        break
    fi
    [ $SECONDS -lt $deadline ] || fail "the nodes never agreed $FINAL_BLOCKS blocks after block $B0 ($s)"
    sleep 2
done
event "final $s"
"${C[@]}" stop -t 60 haskell-node-1 haskell-node-2
event stopped
docker exec "$CAP" sh -c 'set -e; for n in 1 2; do mkdir -p /out/db/node$n;
    cp -a /n$n/db/immutable /n$n/db/volatile /out/db/node$n/; done'
docker exec "$CAP" sh -c 'mkdir -p /out/env; for f in configuration.yaml byron-genesis.json shelley-genesis.json \
    alonzo-genesis.json conway-genesis.json; do cp /env/$f /out/env/$f; done'
cap store --db /out/db/node1 --out /out | tee "$OUT/store.txt"

python3 - "$OUT/facts.json" "$NODE_VERSION" "$NODE_IMAGE_ID" "$INIT_IMAGE_ID" \
    "$HASKELL_IMAGE" "$(printf '%s\n' "${ROUND_FACTS[@]}" | paste -sd, -)" \
    "$PARTITION_SECONDS" "$CONNECTED_SECONDS" "$FROM_BASE" <<'EOF'
import json, sys
out, version, node_iid, init_iid, image, rounds, part, conn, from_base = sys.argv[1:10]
json.dump({
    "script": "infra/devnet/scripts/chaindb_capture.sh",
    "node_image": image,
    "node_image_id": node_iid,
    "node_version": version,
    "devnet_init_build": init_iid,
    "devnet_init_built_from_node_image": from_base == "true",
    "partition_seconds": int(part),
    "connected_seconds": int(conn),
    "rounds": json.loads("[" + rounds + "]"),
}, open(out, "w"), indent=2)
EOF
docker exec "$CAP" sh -c 'rm -f /out/stop-load; chmod -R a+rX /out'
docker exec "$CAP" chown -R "$(id -u):$(id -g)" /out
event finished
echo "=== CAPTURE-TAR-BEGIN"
tar -C "$OUT" -czf - --exclude haskell-nodes.log . | base64
echo "=== CAPTURE-TAR-END"
log "PASS: $ROUNDS rounds captured in $OUT"
