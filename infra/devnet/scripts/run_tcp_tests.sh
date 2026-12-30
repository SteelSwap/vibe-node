#!/usr/bin/env bash
# run_tcp_tests.sh: the lane for the `tcp`-marked tests (m7.0.15b), which no
# other run selects: pyproject's addopts deselect `tcp` (real localhost
# sockets, timing-sensitive under a loaded full suite), so CI never runs them.
# They need no Haskell node; they run in the devnet-tests image on the devnet
# host, alone in the short slot, where nothing else competes for the sockets:
#
#   infra/devnet/devnet-run --slot short --require-image-commit \
#       --purpose "tcp tests" --duration 10m -- infra/devnet/scripts/run_tcp_tests.sh
#
# --require-image-commit makes the short slot use the devnet-tests image a
# long run of the same commit built (the short slot never builds). Extra
# arguments go to pytest. The files are listed, not discovered: the image
# holds no vendor/ tree, so collecting every test path would fail in modules
# that read vendored goldens. test_evidence_gate.py
# (test_the_tcp_lane_runs_every_tcp_test) fails when a tcp-marked file is
# missing from this list.
#
# Haskell analogue: network-mux's Socket and Socket_buf variants of the mux
# properties (vendor/ouroboros-network/network-mux/test/Test/Mux.hs:109-110) run over
# real OS sockets in the Haskell test suite.
set -euo pipefail
: "${PROJECT:?run through infra/devnet/devnet-run}"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")

"${C[@]}" --profile tests run --rm devnet-tests -m tcp -p no:cacheprovider -ra \
    --timeout=120 \
    packages/vibe-cardano/tests/network/test_mux_transport.py \
    packages/vibe-tools/tests/devnet/test_injector.py \
    "$@" | tee "${DEVNET_LOG_DIR:-.}/$PROJECT.tcp-pytest.txt"
