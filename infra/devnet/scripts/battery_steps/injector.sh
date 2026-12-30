#!/usr/bin/env bash
# injector.sh [CASE ...]: the crafted-header injector as a battery step
# (M7.3.8 CPH-2/CPH-15/BHFC-M3, VNODE-645/646; M7.3.9b(b), VNODE-683).
# infra/devnet/README.md, "Crafted-header injector".
#
# Step interface (the battery runner's, scripts/battery.sh, VNODE-774): run
# from the tree's root with COMPOSE_FILE (the pinned set, which must include
# injector/docker-compose.injector.yml) and DEVNET_LOG_DIR (the step's own
# directory). It writes $DEVNET_LOG_DIR/summary.json and
# marks.json and exits 0 pass, 1 fail, 2 void. Kind: passive. It only starts
# one one-off container (network_mode none), never `up`, and touches no
# devnet service.
#
# Every case (default: all of tests/conformance/vectors/injector/cases.json,
# or the CASE arguments, or INJECTOR_CASES) runs in that container: the
# injector serves the case and a fresh Haskell victim on the re-signing
# chain's genesis meets it. Per case, $DEVNET_LOG_DIR/cases/<case>/ holds
# result.json, events.jsonl (what the injector saw and sent) and victim.log
# (the victim's JSON trace); images.json names the toolbox image by ID.
# The judge (the host's python3) then reads them.
# INJECTOR_TIMEOUT (default 150) bounds each case in seconds.
set -euo pipefail
: "${DEVNET_LOG_DIR:?run as a battery step (DEVNET_LOG_DIR)}" "${COMPOSE_FILE:?run as a battery step (COMPOSE_FILE)}"
# The battery runner exports the pinned set as absolute paths (battery.py
# compose-file); a hand-run step may give them relative to the tree's root.
case ":$COMPOSE_FILE:" in
    *[:/]infra/devnet/injector/docker-compose.injector.yml:*) ;;
    *) echo "injector.sh: COMPOSE_FILE lacks infra/devnet/injector/docker-compose.injector.yml" >&2; exit 2 ;;
esac
export PYTHONPATH="$PWD/packages/vibe-tools/src${PYTHONPATH:+:$PYTHONPATH}"
mkdir -p "$DEVNET_LOG_DIR/cases"

cases=("$@")
[ ${#cases[@]} -gt 0 ] || read -r -a cases <<<"${INJECTOR_CASES:-}"
[ ${#cases[@]} -gt 0 ] || mapfile -t cases < <(python3 -m vibe.tools.devnet.injector list \
    --cases tests/conformance/vectors/injector/cases.json)

# The toolbox image the cases ran in, by ID (its tag moves with every long-run build).
docker image inspect --format '{"image": "vibe-devnet-init:11.2.4", "id": "{{.Id}}", "revision": "{{index .Config.Labels "org.opencontainers.image.revision"}}"}' \
    vibe-devnet-init:11.2.4 >"$DEVNET_LOG_DIR/images.json" || true

rc=0
docker compose --profile injector run --rm --no-deps -T \
    --user "$(id -u):$(id -g)" \
    -v "$DEVNET_LOG_DIR:/out" \
    injector run --cases /injector/cases.json --env /chain/env --out /out \
    --timeout "${INJECTOR_TIMEOUT:-150}" --only "${cases[@]}" \
    >"$DEVNET_LOG_DIR/run.log" 2>&1 || rc=$?
echo "injector run exit $rc" >>"$DEVNET_LOG_DIR/run.log"
exec python3 -m vibe.tools.devnet.injector judge --out "$DEVNET_LOG_DIR" --expect "${cases[@]}"
