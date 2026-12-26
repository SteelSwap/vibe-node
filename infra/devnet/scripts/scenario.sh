#!/usr/bin/env bash
# scenario.sh: the m7.0.12 devnet scenarios (Plane VNODE-468;
# vibe.tools.oracle.scenarios). Run only through infra/devnet/devnet-run (it
# exports PROJECT, PROFILE and DEVNET_LOG_DIR and holds the devnet lock):
#
#   # The Haskell control alone (no image build: fits the short slot)
#   infra/devnet/devnet-run --slot short --purpose "m7.0.12 relay-bridge control" \
#       --duration 15m -- infra/devnet/scripts/scenario.sh relay-bridge --seed 7 --subject haskell
#   # The control, then vibe, the same seed (builds the vibe image: long slot)
#   infra/devnet/devnet-run --purpose "m7.0.12 relay-bridge" --duration 40m \
#       -- infra/devnet/scripts/scenario.sh relay-bridge --seed 7
#   # Several scenarios in one hold, each on fresh devnets
#   infra/devnet/devnet-run --purpose "m7.0.12 scenarios" --duration 2h \
#       -- infra/devnet/scripts/scenario.sh --all --seed 7
#
# Every argument after the scenario name goes to
# `python3 -m vibe.tools.oracle.scenarios run` (--seed, --subject
# both|haskell|vibe, --duration, --warmup-blocks); `--all` runs every
# scenario in turn with the same arguments and exits non-zero if any scenario
# did not pass (a run failed, the control did not exercise its disruptions, or
# a vibe run has no such control beside it).
# `python3 -m vibe.tools.oracle.scenarios list` names the scenarios and
# `... plan NAME --seed N` prints a plan without docker.
#
# Each run writes report.json, and per subject samples.jsonl, summary.json and
# compose.log, under $DEVNET_LOG_DIR/$PROJECT.scenario-<name>-<seed>/, and
# prints one "SCENARIO-REPORT {...}" line: the compact report (no host
# details), which is what infra/devnet/results/m7.0.12/ records.
set -euo pipefail
: "${PROJECT:?run through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE/../../.."
export PYTHONPATH="$PWD/packages/vibe-tools/src"
export PYTHONDONTWRITEBYTECODE=1
python3 -c 'import sys; assert sys.version_info >= (3, 10), sys.version'
SC=(python3 -m vibe.tools.oracle.scenarios)

[ $# -gt 0 ] || { "${SC[@]}" list; exit 2; }
if [ "$1" = "--all" ]; then
    shift
    status=0
    for name in $("${SC[@]}" list | awk '{print $1}'); do
        "${SC[@]}" run "$name" "$@" || status=1
    done
    exit "$status"
fi
exec "${SC[@]}" run "$@"
