#!/usr/bin/env bash
# stall_soak.sh: the M7.0.6d (VNODE-809) stall-rate soak of the Haskell-only
# devnet. Run it through infra/devnet/devnet-run (it exports PROJECT, PROFILE
# and DEVNET_LOG_DIR); hold the long slot for at most 3 h a run:
#
#   infra/devnet/devnet-run --purpose "stall soak" --duration 3h \
#       -- env SOAK_SECONDS=10500 infra/devnet/scripts/stall_soak.sh
#
# The named profile P2 (k = 10, f = 0.1) is devnet-run's --profile conway-k10;
# any other candidate is a measurement parameter, never a committed profile:
#
#   ... -- env SOAK_SECONDS=10500 DEVNET_INIT_ARGS='--security-param 20 --active-slots-coeff 0.2' \
#       infra/devnet/scripts/stall_soak.sh
#
# The deterministic check of the halt rule (both producers docker-paused right
# after a shared block at slot t, unpaused at t+D; D <= L recovers unless no
# slot of t+D..t+L has a leader, D > L halts), one fresh devnet per D:
#
#   ... --duration 1h -- env STALL_ARGS='--pause 150,150,150,320,320,320' \
#       infra/devnet/scripts/stall_soak.sh
#
# Only haskell-node-1 and haskell-node-2 run (pools 1 and 2, two thirds of
# the stake); pool 3 stays offline, as in every battery. Each devnet is a
# compose sub-project $PROJECT-s<n> with its own fresh environment: after a
# halt the soak records it, stops that devnet and starts the next, so a hold
# keeps measuring (the teardown of devnet-run removes the sub-projects with
# the run's own). The driver is vibe.tools.devnet.stall (the host's python3,
# 3.10 or later, standard library only). Output, under
# $DEVNET_LOG_DIR/$PROJECT.stall/:
#   segments.jsonl          one line per devnet: devnet.json, outcome (halt,
#                           deadline, producer_exited; or the pause trial),
#                           and its analysis (coverage, leaders, gaps, stalls,
#                           the halt record)
#   events-s<n>.jsonl.gz    every read trace of both producers, compact
#                           (Forge.Loop, AddedToCurrentChain/SwitchedToAFork,
#                           CurrentSlotUnknown); the raw logs are deleted
#   samples.jsonl           every 30 s: host CPU busy fraction, load, each
#                           producer's tip and last checked slot
#   summary.json            rates with 95 % intervals against the model
# Settings (environment): SOAK_SECONDS (default 3600), DEVNET_INIT_ARGS (the
# init_env.py knobs), STALL_ARGS (extra driver options, e.g. --pause).
set -euo pipefail

: "${PROJECT:?run through infra/devnet/devnet-run}" "${PROFILE:?}" "${DEVNET_LOG_DIR:?}"
SOAK_SECONDS="${SOAK_SECONDS:-3600}"
OUT="$DEVNET_LOG_DIR/$PROJECT.stall"
mkdir -p "$OUT"
export PYTHONPATH="$PWD/packages/vibe-tools/src"
python3 -c 'import sys; assert sys.version_info >= (3, 10), sys.version'
docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT" build devnet-init
echo "stall: profile $PROFILE, init args '${DEVNET_INIT_ARGS:-}', ${SOAK_SECONDS}s, driver args '${STALL_ARGS:-}'"
# shellcheck disable=SC2086  # STALL_ARGS is a list of options
exec python3 -m vibe.tools.devnet.stall soak \
    --compose-file infra/devnet/docker-compose.yml --project "$PROJECT" --profile "$PROFILE" \
    --init-args "${DEVNET_INIT_ARGS:-}" --out "$OUT" --duration "$SOAK_SECONDS" ${STALL_ARGS:-}
