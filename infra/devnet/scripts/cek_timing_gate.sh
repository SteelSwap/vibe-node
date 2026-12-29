#!/usr/bin/env bash
# cek_timing_gate.sh: the CEK (phase-2) share of module m7.5.6's timing gate,
# timed on the devnet host. Run it only through the devnet lock, alone on the
# host (it is a CPU timing measurement):
#
#   infra/devnet/devnet-run --exclusive --purpose "m7.5.6 CEK timing gate" --duration 40m \
#       -- infra/devnet/scripts/cek_timing_gate.sh
#
# 1. Builds the vibe-node image of the shipped commit and generates the
#    devnet's own environment (devnet-init, PROFILE), so the budget, the
#    PlutusV3 cost model and the protocol version are the devnet's.
# 2. Records the Haskell side: builds the plutus 1.71.0.0 oracle image
#    (infra/plutus-oracle, base image by digest, uplc binary by SHA-256) under
#    a tag of this run, and runs the uplc fork's record_max_budget.py through
#    cek_timing_gate.py: the largest iteration count of each workload whose
#    Haskell budget fits the devnet's maxTxExUnits, and Haskell's budgets.
#    The golden is printed between "BEGIN golden" and "END golden".
# 3. Times the vibe side (cek_timing_gate.py time): each workload through the
#    node's own phase-2 path at the devnet's protocol version and at 11.
#
# Exit status: that of cek_timing_gate.py time (0 pass; 1 a p99 over 250 ms;
# 2 a budget differs from Haskell's or an evaluation failed; 3 the golden
# does not cover the devnet budget; 4 the installed uplc is not the pin's).
#
# Scope: the CEK share only. The rework plan's gate is 250 ms p99 for a whole
# worst-case applyTx, phase 1 and phase 2 (docs/development/rework-plan.md,
# "The timing gate"), a quarter of the 1 s mempool soft timeout: the default
# set by cardano-node 20629111 cardano-node/src/Cardano/Node/Configuration/
# POM.hs:943-946, with the semantics of MempoolTimeoutConfig in
# ouroboros-consensus 88ae3dbc Ouroboros/Consensus/Mempool/API.hs:272-300. A
# pass here is necessary, not sufficient.
#
# Everything this run creates is named $PROJECT-* or belongs to its compose
# project: the containers, the work volume and the oracle image tag. The trap
# removes the volume and the oracle tag, and the oracle's base image if this
# run pulled it; the devnet-run teardown sweeps the rest.
# Settings (environment): REPS (default 100).
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}"
REPS="${REPS:-100}"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")
IMAGE="vibe-devnet-vibe-node:${VIBE_DEVNET_IMAGE_TAG:-local}"
ORACLE_TAG="$PROJECT-plutus-oracle:run"
ORACLE_BASE="$(sed -n 's/^FROM --platform=linux\/amd64 \([^ ]*\).*/\1/p' infra/plutus-oracle/Dockerfile)"
WORK="$PROJECT-cek-work"
GATE="$PWD/infra/devnet/scripts/cek_timing_gate.py"
base_was_here=0
docker image inspect "$ORACLE_BASE" >/dev/null 2>&1 && base_was_here=1

cleanup() {
    docker volume rm -f "$WORK" >/dev/null 2>&1 || true
    docker image rm "$ORACLE_TAG" >/dev/null 2>&1 || true
    if [ "$base_was_here" = 0 ]; then
        docker image rm "$ORACLE_BASE" >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

"${C[@]}" build devnet-init
"${C[@]}" --profile vibe build vibe-node
"${C[@]}" run --rm -T devnet-init  # -T as hardfork_pv11.sh: without it the first run stopped, "the input device is not a TTY"
# Run the images by ID, so the results belong to the images named here.
image_id="$(docker image inspect --format '{{.Id}}' "$IMAGE")"
echo "cek_timing_gate: image $IMAGE id $image_id"
echo "cek_timing_gate: revision $(docker image inspect --format \
    '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image_id")"

docker build --platform linux/amd64 -t "$ORACLE_TAG" infra/plutus-oracle
oracle_id="$(docker image inspect --format '{{.Id}}' "$ORACLE_TAG")"
echo "cek_timing_gate: oracle image id $oracle_id (base $ORACLE_BASE)"
echo "cek_timing_gate: oracle $(grep -o 'checksum=sha256:[0-9a-f]*' infra/plutus-oracle/Dockerfile) uplc-x86_64-linux-ghc96 1.71.0.0"

docker volume create --label "com.docker.compose.project=$PROJECT" "$WORK" >/dev/null
vibe() {
    docker run --rm --name "$PROJECT-cek" --network none \
        -v "${PROJECT}_env:/env:ro" -v "$WORK:/w" -v "$GATE:/gate/cek_timing_gate.py:ro" \
        --entrypoint /app/.venv/bin/python "$image_id" "$@"
}
oracle() {
    docker run --rm --name "$PROJECT-oracle" --network none --user 0:0 -v "$WORK:/w" \
        --entrypoint sh "$oracle_id" /w/cases/run_deep_terms.sh /w/cases
}
record() { vibe /gate/cek_timing_gate.py --golden /w/golden.json record "$@"; }

record probe /w/cases
oracle
record fit /w/cases
oracle
record record /w/cases --oracle-image "$oracle_id"
echo "cek_timing_gate: BEGIN golden"
vibe -c 'import sys; sys.stdout.write(open("/w/golden.json").read())'
echo "cek_timing_gate: END golden"

rc=0
vibe /gate/cek_timing_gate.py --golden /w/golden.json time --reps "$REPS" || rc=$?
echo "cek_timing_gate: exit $rc"
exit "$rc"
