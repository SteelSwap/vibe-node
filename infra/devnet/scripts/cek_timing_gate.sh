#!/usr/bin/env bash
# cek_timing_gate.sh: module m7.5.6's timing gate, the CEK machine timed on the
# devnet host. Run it only through the devnet lock, alone on the host (it is a
# CPU timing measurement):
#
#   infra/devnet/devnet-run --exclusive --purpose "m7.5.6 CEK timing gate" --duration 25m \
#       -- infra/devnet/scripts/cek_timing_gate.sh
#
# It builds the vibe-node image of the shipped commit, then runs the uplc
# fork's benchmarks/cek_max_budget.py inside it (the uplc package the node
# itself imports, from the vendor/uplc pin), in one container with no network.
# The benchmark first checks each workload's remaining budget against the
# Haskell plutus 1.71.0.0 `uplc` goldens of the fork
# (tests/golden/max_budget.golden.json), then prints a Markdown table of the
# median, p99 and maximum wall time per evaluation. No node takes part.
#
# Scope: phase 2 only (script evaluation at a whole transaction's budget).
# The rework plan's gate is 250 ms p99 for a whole worst-case applyTx
# (docs/development/rework-plan.md, "The timing gate"; the 1 s soft timeout of
# Ouroboros/Consensus/Mempool/API.hs:273-297), so a pass here is necessary,
# not sufficient.
#
# The container is named $PROJECT-cek, so the devnet-run teardown sweep
# removes it whatever happens. Settings (environment): REPS (default 100).
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}"
REPS="${REPS:-100}"
IMAGE="vibe-devnet-vibe-node:${VIBE_DEVNET_IMAGE_TAG:-local}"

docker compose -f infra/devnet/docker-compose.yml --profile vibe build vibe-node
# Run the image by ID, so the table belongs to the image named here.
image_id="$(docker image inspect --format '{{.Id}}' "$IMAGE")"
echo "cek_timing_gate: image $IMAGE id $image_id"
echo "cek_timing_gate: revision $(docker image inspect --format \
    '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image_id")"

docker run --rm --name "$PROJECT-cek" --network none \
    --entrypoint /app/.venv/bin/python "$image_id" -c '
import hashlib, importlib.metadata, pathlib
root = pathlib.Path("/app/vendor/uplc")
for rel in ("benchmarks/cek_max_budget.py", "tests/oracle/max_budget_cases.py",
            "tests/golden/max_budget.golden.json"):
    print("cek_timing_gate: sha256", hashlib.sha256((root / rel).read_bytes()).hexdigest(), rel)
print("cek_timing_gate: uplc", importlib.metadata.version("uplc"))
'

docker run --rm --name "$PROJECT-cek" --network none \
    --entrypoint /app/.venv/bin/python "$image_id" \
    /app/vendor/uplc/benchmarks/cek_max_budget.py --reps "$REPS"
echo "cek_timing_gate: done"
