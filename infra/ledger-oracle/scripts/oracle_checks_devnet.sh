#!/usr/bin/env bash
# oracle_checks_devnet.sh: the ledger oracle's frozen-vector --check modes and
# its oracle-marked conformance tests, on the devnet host (m7.0.11c's
# cross-architecture check). Run it only through the devnet lock, in the long
# slot (it builds this commit's test image):
#
#   infra/devnet/devnet-run --slot long --purpose 'M7.0.11c cross-arch oracle check' \
#       --duration 2h -- infra/ledger-oracle/scripts/oracle_checks_devnet.sh
#
# Each step runs in the devnet-tests image of the shipped commit (its venv:
# infra/devnet/Dockerfile.vibe-node), from the shipped tree, mounted at the
# same path it has on the host, with vibe.tools taken from that tree. The
# oracle client starts its containers with `docker run -v PATH:PATH`, so a
# path means the same thing to the step and to the daemon; the step reaches
# the daemon through its socket and the host's own docker client, mounted
# read-only. No network.
#
# The image is $VIBE_LEDGER_ORACLE_IMAGE (default vibe-node/ledger-oracle:11.2.4-e7,
# which build_e7_native.sh tags); the client refuses it unless it is pinned
# (vibe.tools.oracle.ledger.PINNED_IMAGES). Every --check compares the
# oracle's answers with the frozen ones byte for byte and writes nothing; a
# difference is a finding, never a reason to refreeze.
#
# BBODY_FREEZE=1 (M7.4.6) then freezes vibe.tools.conformance.bbody_cases with
# that image, runs its --check twice, and prints the frozen directory as a
# base64 tar between "=== BBODY-TAR-BEGIN" and "=== BBODY-TAR-END".
#
# HFPV11_FREEZE=1 (M7.4.23) freezes vibe.tools.oracle.hardfork_pv11_vectors (the
# tick of each boundary's ``before`` snapshot) with that image, runs its --check,
# and prints the case directories and meta.json as a base64 tar between
# "=== HFPV11-TAR-BEGIN" and "=== HFPV11-TAR-END".
#
# RP_FREEZE=1 (M7.3.0a, VNODE-637) freezes vibe.tools.oracle.real_point_vectors
# (the RealPoint codec and LedgerDB snapshot envelope ops, first in the e4 image)
# with that image, runs its --check, and prints golden/real_point.oracle.jsonl and
# its meta.json as a base64 tar between "=== RP-TAR-BEGIN" and "=== RP-TAR-END".
#
# LOE_FREEZE=1 (M7.0.16c, VNODE-807) freezes vibe.tools.oracle.chaindb_loe_vectors
# (the LoE chain-selection scenarios; the LoE session ops are first in the e8
# image, which is pinned for amd64 only) with that image, runs its --check, and
# prints loe-scenarios.jsonl and loe-scenarios.meta.json as a base64 tar between
# "=== LOE-TAR-BEGIN" and "=== LOE-TAR-END". LOE_DRY="ID ..." (scenario ids, or
# id prefixes ending in /, such as loe/) runs just those scenarios, prints their
# rows and any failed session, and writes nothing (allowed unpinned). Both
# refuse (exit 2) on an image without the LoE ops (chaindb_loe_vectors --probe;
# the default e7 image lacks them). Once loe-scenarios.jsonl is committed the
# checks include its --check on an image with the ops; on one without (the
# default e7) that step and the oracle test that re-asks the LoE rows are
# reported as skipped, not failed.
#
# GT_FREEZE=1 (M7.0.16c, VNODE-807) freezes vibe.tools.oracle.genesis_traces
# (every Genesis family and csj-governor) with the pinned genesis-traces image
# (genesis_traces.DEFAULT_IMAGE; it is not $VIBE_LEDGER_ORACLE_IMAGE), runs its
# --check, and prints the frozen .jsonl and .meta.json files of
# tests/conformance/vectors/genesis as a base64 tar between "=== GT-TAR-BEGIN"
# and "=== GT-TAR-END". The writer refuses any family whose data differs from
# its first freeze (genesis_traces.FIRST_FREEZE_FILES), and that step fails.
#
# EDGE_N2N_FREEZE=1 (M7.0.8c, VNODE-488) asks the decode-edge probes' GenTx bytes
# over node-to-node (vibe.tools.oracle.decode_edge_vectors --freeze-n2n, the
# oracle's gentx kind) with that image, runs its --check-n2n, and prints
# n2n-answers.jsonl.gz and n2n-answers.meta.json as a base64 tar between
# "=== EDGE-N2N-TAR-BEGIN" and "=== EDGE-N2N-TAR-END". The frozen N2C answers
# are not touched. SKIP_CHECKS=1 runs it alone.
#
# BM_FREEZE=1 (M7.4.1, VNODE-445) freezes vibe.tools.oracle.blocks_made_decode_vectors
# (the BlocksMade decode pins, through the encode op's value_cbor) with that
# image, runs its --check, and prints blocks_made_decode.oracle.jsonl and its
# meta as a base64 tar between "=== BM-TAR-BEGIN" and "=== BM-TAR-END".
#
# ALLOW_UNPINNED=1 lets an image that is not pinned answer the --check modes and
# the tests (VIBE_LEDGER_ORACLE_ALLOW_UNPINNED=1): a cross-architecture reading
# of a build that cannot be pinned yet. Nothing can be frozen then (the client's
# require_freezable), and BBODY_FREEZE is refused. BBODY_PREVIEW=1 prints
# Haskell's apply_block answer on M7.4.6's block-path tail cases
# (utxo_order_cases.BLOCK_TAIL_CASES, on bbody_cases' chain) (one JSON line
# each, "=== BBODY-PREVIEW" first) without freezing anything.
#
# ONLY="step ..." runs just the named steps.
#
# The oracle containers are started by the host's daemon, so every path a
# step hands the oracle must exist on the host: the tree is mounted at its
# own path, and TMPDIR points into it (.oracle-tmp, removed at the end).
#
# Each step's output goes to $DEVNET_LOG_DIR/$PROJECT-oracle-checks/<step>.txt
# and to the console; the run exits 1 if any step failed.
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"

IMAGE="${VIBE_LEDGER_ORACLE_IMAGE:-vibe-node/ledger-oracle:11.2.4-e7}"
UNPINNED="${ALLOW_UNPINNED:-0}"
if [ "$UNPINNED" = 1 ] && { [ "${BBODY_FREEZE:-0}" = 1 ] || [ "${HFPV11_FREEZE:-0}" = 1 ] \
    || [ "${RP_FREEZE:-0}" = 1 ] || [ "${LOE_FREEZE:-0}" = 1 ] || [ "${GT_FREEZE:-0}" = 1 ] \
    || [ "${EDGE_N2N_FREEZE:-0}" = 1 ] || [ "${BM_FREEZE:-0}" = 1 ]; }; then
    echo "oracle_checks: BBODY_FREEZE, HFPV11_FREEZE, RP_FREEZE, LOE_FREEZE, GT_FREEZE, EDGE_N2N_FREEZE and BM_FREEZE need a pinned image; ALLOW_UNPINNED=1 is set" >&2
    exit 2
fi
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")
"${C[@]}" --profile tests build devnet-tests
TESTS_IMAGE="vibe-devnet-tests:${VIBE_DEVNET_IMAGE_TAG:-local}"

dockerbin="$(readlink -f "$(command -v docker)")"
sock="$(docker context inspect --format '{{.Endpoints.docker.Host}}')"
sock="${sock#unix://}"
[ -S "$sock" ] || { echo "oracle_checks: no docker socket at $sock" >&2; exit 2; }
out="$DEVNET_LOG_DIR/$PROJECT-oracle-checks"
mkdir -p "$out" "$PWD/.oracle-tmp"
trap 'rm -rf "$PWD/.oracle-tmp"' EXIT
echo "oracle_checks: oracle image $IMAGE = $(docker image inspect --format '{{.Id}}' "$IMAGE")"

n=0
py() {  # py NAME ARG...: /app/.venv/bin/python ARG... in the test image, from this tree
    local name=$1
    shift
    n=$((n + 1))
    docker run --rm --name "$PROJECT-oc-$n" --network none \
        --user "$(id -u):$(id -g)" --group-add "$(stat -c %g "$sock")" \
        -v "$dockerbin:/usr/local/bin/docker:ro" -v "$sock:/var/run/docker.sock" \
        -v "$PWD:$PWD" -w "$PWD" -e HOME=/tmp -e TMPDIR="$PWD/.oracle-tmp" \
        -e PYTHONDONTWRITEBYTECODE=1 \
        -e PYTHONPATH="$PWD/packages/vibe-tools/src" -e VIBE_LEDGER_ORACLE_IMAGE="$IMAGE" \
        -e VIBE_LEDGER_ORACLE_ALLOW_UNPINNED="$UNPINNED" \
        --entrypoint /app/.venv/bin/python "$TESTS_IMAGE" "$@"
}
# loe_ops: 0 when $IMAGE has the LoE session ops (e8), 3 when it lacks them
# (chaindb_loe_vectors --probe); anything else is the probe failing.
loe_ops_rc=
loe_ops() {
    if [ -z "$loe_ops_rc" ]; then
        loe_ops_rc=0
        py loe-probe -m vibe.tools.oracle.chaindb_loe_vectors --probe || loe_ops_rc=$?
    fi
    return "$loe_ops_rc"
}
if [ "${LOE_FREEZE:-0}" = 1 ] || [ -n "${LOE_DRY:-}" ]; then
    rc=0
    loe_ops || rc=$?
    if [ "$rc" != 0 ]; then
        echo "oracle_checks: LOE_FREEZE and LOE_DRY need an image with the LoE session ops" \
             "(e8, pinned for amd64 only); $IMAGE lacks them (probe exit $rc)." \
             "Set VIBE_LEDGER_ORACLE_IMAGE=vibe-node/ledger-oracle:11.2.4-e8" >&2
        exit 2
    fi
fi

failed=()
step() {  # step NAME ARG...: py, logged; a failure is recorded, not fatal
    local name=$1 start=$SECONDS rc=0
    if [ -n "${ONLY:-}" ] && [[ " $ONLY " != *" $name "* ]]; then
        return 0
    fi
    echo "=== step $name"
    py "$@" 2>&1 | tee "$out/$name.txt" || rc=$?
    echo "=== step $name: exit $rc after $((SECONDS - start)) s"
    [ "$rc" = 0 ] || failed+=("$name")
}

V=tests/conformance/vectors/block
D=$V/devnet-conway-chain
T=$V/devnet-conway-tx-chain
if [ "${SKIP_CHECKS:-0}" != 1 ]; then
    step block-vectors -m vibe.tools.oracle.block_vectors --check
    step block-vectors-tx-chain -m vibe.tools.oracle.block_vectors --chain devnet-conway-tx-chain --check
    step replay-devnet -m vibe.tools.oracle.replay_vectors --snapshot $D/snapshot/0_db-analyser \
        --immutable $D/immutable --config $D/env/configuration.yaml --end-slot 1812 \
        --end-snapshot $D/snapshot/1812_db-analyser --nes-every 1 --out $V/devnet-replay --check
    step replay-tx-chain -m vibe.tools.oracle.replay_vectors --snapshot $T/snapshot/95_db-analyser \
        --immutable $T/immutable --config $T/env/configuration.yaml --end-slot 1462 \
        --end-snapshot $T/snapshot/1462_db-analyser --nes-every 1 --out $V/tx-chain-replay --check
    step scripts-needed-haskell -m vibe.tools.conformance.scripts_needed_haskell cases --check
    step scripts-needed-cases -m vibe.tools.conformance.scripts_needed_cases --check
    step utxo-order -m vibe.tools.conformance.utxo_order_cases --check
    step chaindb-vectors -m vibe.tools.oracle.chaindb_vectors --check
    # The LoE vectors need the e8 ops: on an image without them (the default
    # e7) their --check and the live test that re-asks them are skipped, not
    # failed (the test itself fails on amd64 when the ops are missing).
    loe_rc=0 loe_deselect=()
    if [ -f tests/conformance/vectors/chaindb/loe-scenarios.jsonl ] \
        && { [ -z "${ONLY:-}" ] || [[ " $ONLY " == *" chaindb-loe-vectors "* ]] \
             || [[ " $ONLY " == *" oracle-tests "* ]]; }; then
        loe_ops || loe_rc=$?
        if [ "$loe_rc" = 3 ]; then
            loe_deselect=(--deselect
                tests/conformance/differential/chainsel/test_chainsel_oracle_live.py::test_frozen_loe_outcomes_match_the_oracle)
        fi
        if [ -z "${ONLY:-}" ] || [[ " $ONLY " == *" chaindb-loe-vectors "* ]]; then
            case "$loe_rc" in
                0) step chaindb-loe-vectors -m vibe.tools.oracle.chaindb_loe_vectors --check ;;
                3) echo "=== step chaindb-loe-vectors: skipped: $IMAGE lacks the LoE ops (needs e8)" ;;
                *) echo "=== step chaindb-loe-vectors: the LoE ops probe failed (exit $loe_rc)"
                   failed+=(chaindb-loe-vectors) ;;
            esac
        fi
    fi
    # (consensus/test_block_integrity_oracle.py reads vendor/ouroboros-consensus's
    # golden blocks, which devnet-run does not ship.)
    [ "${#loe_deselect[@]}" = 0 ] \
        || echo "oracle_checks: oracle-tests: test_frozen_loe_outcomes_match_the_oracle skipped: $IMAGE lacks the LoE ops (needs e8)"
    step oracle-tests -m pytest -p no:cacheprovider -o timeout=1800 -ra -m oracle \
        "${loe_deselect[@]}" \
        tests/conformance/differential/block/test_e7_ops_oracle_live.py \
        tests/conformance/differential/block/test_block_oracle_live.py \
        tests/conformance/differential/chainsel/test_chainsel_oracle_live.py \
        tests/conformance/differential/tx/test_tx_oracle.py \
        tests/conformance/test_ledger_oracle_state.py \
        tests/conformance/test_utxos_oracle.py \
        tests/conformance/test_tick_oracle.py \
        tests/conformance/test_reward_info_oracle.py \
        tests/conformance/test_hardfork_oracle.py \
        tests/conformance/test_govcert_oracle.py \
        tests/conformance/test_epoch_boundary_oracle.py \
        tests/conformance/test_deleg_pool_oracle.py \
        tests/conformance/consensus/test_envelope_oracle.py \
        tests/conformance/consensus/test_hfc_summary_vectors.py
fi

if [ "${BBODY_PREVIEW:-0}" = 1 ]; then
    echo "=== BBODY-PREVIEW"
    step bbody-preview -c '
import hashlib, json, sys
from vibe.tools.conformance import bbody_cases as bc
from vibe.tools.conformance import utxo_order_cases as uoc
from vibe.tools.conformance.blockdiff import BlockCase
from vibe.tools.oracle.block_vectors import verdict_of
from vibe.tools.oracle.ledger import SubprocessLedgerOracle
blocks = bc.chain()
cfg = str((bc.CHAIN / "env/configuration.yaml").resolve())
with SubprocessLedgerOracle(image=sys.argv[1], mounts=[str(bc.CHAIN.resolve())]) as o:
    sid = o.load_snapshot(str((bc.CHAIN / "snapshot" / bc.START_SNAPSHOT).resolve()), cfg)
    ok = o.apply_block_detailed(sid, blocks[1].raw, "validate")
    assert ok["accepted"]
    for kind in uoc.BLOCK_TAIL_CASES:
        raw = uoc.block_tail_case(kind, blocks[2])
        a = o.apply_block_detailed(str(ok["state"]), raw, "validate")
        c = BlockCase(kind + "/2", kind, 2, 1, "validate", hashlib.sha256(raw).hexdigest(), verdict_of(a))
        print(json.dumps({"image_id": o.image_id, **c.to_json()}, sort_keys=True))
' "$IMAGE"
fi

if [ "${BBODY_FREEZE:-0}" = 1 ]; then
    step bbody-freeze -m vibe.tools.conformance.bbody_cases --freeze --image "$IMAGE"
    step bbody-check-1 -m vibe.tools.conformance.bbody_cases --check --image "$IMAGE"
    step bbody-check-2 -m vibe.tools.conformance.bbody_cases --check --image "$IMAGE"
    echo "=== BBODY-TAR-BEGIN"
    tar -C "$V" -czf - bbody-cases | base64 -w 0
    echo
    echo "=== BBODY-TAR-END"
fi

if [ "${HFPV11_FREEZE:-0}" = 1 ]; then
    H=tests/conformance/vectors/ledger/hardfork-pv11
    step hfpv11-freeze -m vibe.tools.oracle.hardfork_pv11_vectors --freeze
    step hfpv11-check -m vibe.tools.oracle.hardfork_pv11_vectors --check
    echo "=== HFPV11-TAR-BEGIN"
    tar -C "$H" -czf - meta.json ratify-before enact-before | base64 -w 0
    echo
    echo "=== HFPV11-TAR-END"
fi

if [ "${RP_FREEZE:-0}" = 1 ]; then
    G=packages/vibe-cardano/tests/consensus/golden
    step rp-freeze -m vibe.tools.oracle.real_point_vectors
    step rp-check -m vibe.tools.oracle.real_point_vectors --check
    echo "=== RP-TAR-BEGIN"
    tar -C "$G" -czf - real_point.oracle.jsonl real_point.oracle.meta.json | base64 -w 0
    echo
    echo "=== RP-TAR-END"
fi

if [ "${EDGE_N2N_FREEZE:-0}" = 1 ]; then
    E=tests/conformance/vectors/oracle-decode/edges
    step edge-n2n-freeze -m vibe.tools.oracle.decode_edge_vectors --freeze-n2n
    step edge-n2n-check -m vibe.tools.oracle.decode_edge_vectors --check-n2n
    echo "=== EDGE-N2N-TAR-BEGIN"
    tar -C "$E" -czf - n2n-answers.jsonl.gz n2n-answers.meta.json | base64 -w 0
    echo
    echo "=== EDGE-N2N-TAR-END"
fi

if [ "${BM_FREEZE:-0}" = 1 ]; then
    G=packages/vibe-cardano/tests/ledger/golden
    step bm-freeze -m vibe.tools.oracle.blocks_made_decode_vectors
    step bm-check -m vibe.tools.oracle.blocks_made_decode_vectors --check
    echo "=== BM-TAR-BEGIN"
    tar -C "$G" -czf - blocks_made_decode.oracle.jsonl blocks_made_decode.oracle.meta.json | base64 -w 0
    echo
    echo "=== BM-TAR-END"
fi

if [ -n "${LOE_DRY:-}" ]; then
    # shellcheck disable=SC2086  # LOE_DRY is a list of scenario ids
    step chaindb-loe-dry -m vibe.tools.oracle.chaindb_loe_vectors --only $LOE_DRY
fi

if [ "${LOE_FREEZE:-0}" = 1 ]; then
    step chaindb-loe-freeze -m vibe.tools.oracle.chaindb_loe_vectors --freeze
    step chaindb-loe-check -m vibe.tools.oracle.chaindb_loe_vectors --check
    echo "=== LOE-TAR-BEGIN"
    tar -C tests/conformance/vectors/chaindb -czf - loe-scenarios.jsonl loe-scenarios.meta.json | base64 -w 0
    echo
    echo "=== LOE-TAR-END"
fi

if [ "${GT_FREEZE:-0}" = 1 ]; then
    GV=tests/conformance/vectors/genesis
    step genesis-freeze -m vibe.tools.oracle.genesis_traces
    step genesis-check -m vibe.tools.oracle.genesis_traces --check
    echo "=== GT-TAR-BEGIN"
    (cd "$GV" && tar -czf - ./*.jsonl ./*.meta.json) | base64 -w 0
    echo
    echo "=== GT-TAR-END"
fi

if [ ${#failed[@]} -gt 0 ]; then
    echo "oracle_checks: FAILED: ${failed[*]}"
    exit 1
fi
echo "oracle_checks: every step passed"
