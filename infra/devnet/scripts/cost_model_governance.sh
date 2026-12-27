#!/usr/bin/env bash
# cost_model_governance.sh: a cost-model ParameterChange through Conway governance on
# the live devnet (m7.5.8 PLU-9, VNODE-571 held row). Run it only through the devnet lock:
#
#   infra/devnet/devnet-run --purpose "m7.5.8 cost-model governance" --duration 40m \
#       -- infra/devnet/scripts/cost_model_governance.sh | tee <console log>
#
# Brings up the two Haskell nodes (conway profile, PV 10.0), then runs
# scripts/cost_model_governance.py in the gov-runner service against haskell-node-1's
# socket: the PV 11 hard fork, the "before" scripts, the costModels ParameterChange and
# the "after" scripts. vibe-node takes no part. Every result is a "GOVREC {...}" line on
# the console; freeze them with
#
#   python infra/devnet/scripts/freeze_cost_model_governance.py --log <console log>
#
# DEVNET_INIT_ARGS defaults to --active-slots-coeff 0.5: with two of the three pools
# forging, a gap of 3k/f slots (which halts the chain for good) is least likely there
# (README "Profiles").
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}"
export DEVNET_INIT_ARGS="${DEVNET_INIT_ARGS:---active-slots-coeff 0.5}"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")

"${C[@]}" build -q devnet-init
"${C[@]}" up -d haskell-node-1 haskell-node-2
for img in "${HASKELL_IMAGE:-vibe-node/haskell-oracle:11.2.4}" vibe-devnet-init:11.2.4; do
    echo "GOVIMG $img $(docker image inspect -f '{{.Id}}' "$img")"
done
rc=0
"${C[@]}" --profile governance run --rm -T gov-runner || rc=$?
echo "cost_model_governance: runner exit $rc"
exit "$rc"
