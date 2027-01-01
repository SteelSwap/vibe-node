#!/usr/bin/env bash
# injector.sh [CASE ...]: the prepared-chain injector as a battery step
# (M7.3.8 CPH-2/CPH-15/BHFC-M3, VNODE-645/646; M7.3.8c prepared chains;
# M7.3.9b(b), VNODE-683; M7.3.13c wrong-era blocks, VNODE-516).
# infra/devnet/README.md, "Prepared-chain injector".
#
# Step interface (the battery runner's, scripts/battery.sh, VNODE-774): run
# from the tree's root with COMPOSE_FILE (the pinned set, which must include
# injector/docker-compose.injector.yml) and DEVNET_LOG_DIR (the step's own
# directory). It writes $DEVNET_LOG_DIR/summary.json and
# marks.json and exits 0 pass, 1 fail, 2 void. Kind: passive. It only starts
# one-off containers (network_mode none), never `up`, and touches no devnet
# service.
#
# Every case (default: all of tests/conformance/vectors/injector/cases.json,
# or the CASE arguments, or INJECTOR_CASES) runs once per victim, each victim
# in its own one-off container: the injector serves the case and a fresh
# victim on the re-signing chain's genesis meets it.
#   haskell  the `injector` service: cardano-node 11.2.4 of the toolbox image
#   vibe     the `injector-vibe` service: the vibe-node image of this tree
#            (vibe-devnet-vibe-node:${VIBE_DEVNET_IMAGE_TAG:-local}; the
#            battery builds it with `build = ["vibe-node"]`)
# INJECTOR_VICTIMS (default "haskell vibe") picks them. Per victim and case,
# $DEVNET_LOG_DIR/<victim>/cases/<case>/ holds result.json, events.jsonl
# (what the injector saw and sent) and victim.log; images.json names the
# images by ID. The judge (the host's python3) then sets vibe's outcome
# against Haskell's, the oracle; a vibe adoption of what Haskell rejects in a
# header-stage case is expected-before-C2 (INJECTOR_AFTER_C2=1 makes it a
# fail), and in a case whose `pending` module (cases.json; M7.3.8g) has not
# landed it is expected-pending; INJECTOR_LANDED (space-separated module IDs,
# e.g. "M7.7.13") names the landed ones, which are then judged. Every other
# disagreement fails.
# INJECTOR_TIMEOUT (default 150) bounds each case in seconds.
#
# INJECTOR_LIVE=1 (M7.3.8i, VNODE-805) runs the live cases instead: first
# infra/devnet/scripts/block_chain.py forges a chain in the toolbox image
# (cardano-testnet create-env stamps a fresh systemStart; db-synthesizer
# forges INJECTOR_LIVE_SLOTS slots, default 36000, an hour at 0.1 s, every
# slot a pool leads; no keys are kept), then the injector's live-cases writes
# its case file, and both victims run on that chain's genesis. All of it is
# in $DEVNET_LOG_DIR/live (env/, immutable/, chain.json, cases.json).
# INJECTOR_LIVE_CHAIN_ARGS (words) go to block_chain.py as well: M7.3.9d's
# step gives the KES knobs and f, "--slots-per-kes-period 20
# --max-kes-evolutions 4 --active-slots-coeff 0.5", with INJECTOR_LIVE_SLOTS=80,
# and live-cases then adds kes_period_past_max.
set -euo pipefail
: "${DEVNET_LOG_DIR:?run as a battery step (DEVNET_LOG_DIR)}" "${COMPOSE_FILE:?run as a battery step (COMPOSE_FILE)}"
# The battery runner exports the pinned set as absolute paths (battery.py
# compose-file); a hand-run step may give them relative to the tree's root.
case ":$COMPOSE_FILE:" in
    *[:/]infra/devnet/injector/docker-compose.injector.yml:*) ;;
    *) echo "injector.sh: COMPOSE_FILE lacks infra/devnet/injector/docker-compose.injector.yml" >&2; exit 2 ;;
esac
export PYTHONPATH="$PWD/packages/vibe-tools/src${PYTHONPATH:+:$PYTHONPATH}"
read -r -a victims <<<"${INJECTOR_VICTIMS:-haskell vibe}"
for v in "${victims[@]}"; do
    case "$v" in haskell|vibe) ;; *) echo "injector.sh: unknown victim $v" >&2; exit 2 ;; esac
done
mkdir -p "$DEVNET_LOG_DIR"

cases_file=tests/conformance/vectors/injector/cases.json
in_cases=/injector/cases.json
in_env=/chain/env
live_mount=()
if [ "${INJECTOR_LIVE:-0}" = 1 ]; then
    live="$DEVNET_LOG_DIR/live"
    mkdir -p "$live"
    read -r -a chain_args <<<"${INJECTOR_LIVE_CHAIN_ARGS:-}"
    if ! docker compose --profile injector run --rm --no-deps -T \
        --user "$(id -u):$(id -g)" -e HOME=/tmp --entrypoint python3 \
        -v "$PWD/infra/devnet/scripts:/scripts:ro" -v "$live:/live" \
        injector /scripts/block_chain.py --out /live --no-snapshots \
        --slots "${INJECTOR_LIVE_SLOTS:-36000}" ${chain_args[@]+"${chain_args[@]}"} \
        >>"$DEVNET_LOG_DIR/run.log" 2>&1 \
        || ! docker compose --profile injector run --rm --no-deps -T \
        --user "$(id -u):$(id -g)" -v "$live:/live" \
        injector live-cases --chain /live --out /live/cases.json >>"$DEVNET_LOG_DIR/run.log" 2>&1; then
        printf '{"verdict": "void", "reason": "the live chain was not forged (run.log)"}\n' \
            >"$DEVNET_LOG_DIR/summary.json"
        echo "{}" >"$DEVNET_LOG_DIR/marks.json"
        exit 2
    fi
    cases_file="$live/cases.json"
    in_cases=/live/cases.json
    in_env=/live/env
    live_mount=(-v "$live:/live:ro")
fi

cases=("$@")
[ ${#cases[@]} -gt 0 ] || read -r -a cases <<<"${INJECTOR_CASES:-}"
[ ${#cases[@]} -gt 0 ] || mapfile -t cases < <(python3 -m vibe.tools.devnet.injector list \
    --cases "$cases_file")

vibe_image="vibe-devnet-vibe-node:${VIBE_DEVNET_IMAGE_TAG:-local}"
# The images the cases ran in, by ID (their tags move with every long-run build).
{
    echo "["
    sep=""
    for img in vibe-devnet-init:11.2.4 "$vibe_image"; do
        if ! line=$(docker image inspect --format "{\"image\": \"$img\", \"id\": \"{{.Id}}\", \"revision\": \"{{index .Config.Labels \"org.opencontainers.image.revision\"}}\"}" "$img" 2>/dev/null) \
            || [ -z "$line" ]; then
            line="{\"image\": \"$img\", \"id\": null}"
        fi
        printf '%s %s\n' "$sep" "$line"
        sep=","
    done
    echo "]"
} >"$DEVNET_LOG_DIR/images.json" || true

for v in "${victims[@]}"; do
    service=injector
    if [ "$v" = vibe ]; then
        service=injector-vibe
        if ! docker image inspect "$vibe_image" >/dev/null 2>&1; then
            echo "injector.sh: no $vibe_image on this host: the vibe victim does not run" >>"$DEVNET_LOG_DIR/run.log"
            continue
        fi
    fi
    mkdir -p "$DEVNET_LOG_DIR/$v/cases"
    rc=0
    docker compose --profile injector run --rm --no-deps -T \
        --user "$(id -u):$(id -g)" \
        -v "$DEVNET_LOG_DIR/$v:/out" ${live_mount[@]+"${live_mount[@]}"} \
        "$service" run --victim "$v" --cases "$in_cases" --env "$in_env" --out /out \
        --timeout "${INJECTOR_TIMEOUT:-150}" --only "${cases[@]}" \
        >>"$DEVNET_LOG_DIR/run.log" 2>&1 || rc=$?
    echo "injector run ($v) exit $rc" >>"$DEVNET_LOG_DIR/run.log"
done
after=()
[ "${INJECTOR_AFTER_C2:-0}" = 1 ] && after=(--after-c2)
read -r -a landed_ids <<<"${INJECTOR_LANDED:-}"
for m in ${landed_ids[@]+"${landed_ids[@]}"}; do
    after+=(--landed "$m")
done
exec python3 -m vibe.tools.devnet.injector judge --out "$DEVNET_LOG_DIR" \
    --cases "$cases_file" \
    --victims "${victims[@]}" ${after[@]+"${after[@]}"} --expect "${cases[@]}"
