#!/usr/bin/env bash
# v3_reject_battery.sh: the live PlutusV3 reject battery of M7.5.9b (VNODE-564).
# Run it only through the devnet lock:
#
#   infra/devnet/devnet-run --purpose "m7.5.9b live V3 reject battery" \
#       --duration 40m -- infra/devnet/scripts/v3_reject_battery.sh
#
# It brings up the two Haskell nodes (conway profile, protocol version 10.0),
# then runs scripts/v3_reject_battery.py in one network-less container of the
# devnet-init image, with haskell-node-1's data volume (its socket) and the
# generated environment mounted read-only. No vibe-node runs: the Haskell
# node's answers are the oracle. The records are the console's `V3REJ {...}`
# lines (no key material); nothing is written on the host. Freeze them with
#
#   python -m vibe.tools.oracle.v3_reject_vectors --console <saved console> \
#       --commit <the shipped commit>
#
# (packages/vibe-tools/src/vibe/tools/oracle/v3_reject_vectors.py). The image IDs
# and the shipped commit (VIBE_DEVNET_REVISION, which devnet-run exports) come from
# the console itself; the freeze refuses a --commit that is not that commit.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"
: "${VIBE_DEVNET_REVISION:?run me through infra/devnet/devnet-run (it exports the shipped commit)}"

C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")
"${C[@]}" build -q devnet-init
"${C[@]}" up -d haskell-node-1 haskell-node-2
for img in vibe-devnet-init:11.2.4 "${HASKELL_IMAGE:-vibe-node/haskell-oracle:11.2.4}"; do
    echo "V3REJ {\"rec\": \"image\", \"name\": \"$img\", \"id\": \"$(docker image inspect -f '{{.Id}}' "$img")\"}"
done

rc=0
docker run --rm --name "$PROJECT-v3rej" --network none -e HOME=/tmp -e VIBE_DEVNET_REVISION \
    -v "${PROJECT}_env:/env:ro" -v "${PROJECT}_node1:/node1:ro" \
    -v "$PWD/infra/devnet/scripts:/scripts:ro" -v "$PWD/infra/ledger-oracle/scripts:/oracle:ro" \
    vibe-devnet-init:11.2.4 python3 /scripts/v3_reject_battery.py || rc=$?
echo "v3_reject_battery: exit $rc"
exit "$rc"
