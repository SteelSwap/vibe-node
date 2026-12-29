#!/usr/bin/env bash
# battery.sh MANIFEST: run one battery (a TOML manifest of ordered steps) on
# one devnet, inside one devnet-run slot (long if anything must be built):
#
#   infra/devnet/devnet-run --purpose "battery smoke" --duration 1h \
#       -- infra/devnet/scripts/battery.sh infra/devnet/batteries/smoke.toml
#
# The runner is vibe.tools.devnet.battery (standard library, the host's own
# python3, 3.11 or later). It checks the manifest (exit 2 on any problem,
# before any docker call), exports the manifest's pinned compose files as
# COMPOSE_FILE, builds devnet-init and [battery].build (long slot only),
# generates the env, starts [battery].up, checks every step's `requires`
# against /env, runs the steps (groups concurrently) and writes the records
# under $DEVNET_LOG_DIR/$PROJECT.battery-<name>/. Exit: 0 every step passed,
# 1 any fail or error, 2 no fail but some void. The manifest, the step
# interface, the env guard, voiding and the volume wipe are described in
# infra/devnet/README.md, "Battery runner".
#
# CHECK_ONLY=1 checks the manifest and prints the step plan, without docker.
# PYTHON is the interpreter. By default it is the first of python3, python3.14 ...
# python3.11 (on PATH or in ~/.local/bin, where uv puts its managed Pythons)
# that has tomllib, because a host's system python3 may be older than 3.11.
# When the host's own python3 is older, every step gets a `python3` that is
# PYTHON first on its PATH, so the drivers (`#!/usr/bin/env python3`, and
# `python3 ...` in their scripts) run on the same 3.11+ interpreter.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
cd "$ROOT"
manifest="${1:?usage: battery.sh MANIFEST}"
export PYTHONPATH="$ROOT/packages/vibe-tools/src${PYTHONPATH:+:$PYTHONPATH}"
if [ -z "${PYTHON:-}" ]; then
    for py in python3 python3.14 python3.13 python3.12 python3.11 \
        "$HOME/.local/bin/python3.14" "$HOME/.local/bin/python3.13" \
        "$HOME/.local/bin/python3.12" "$HOME/.local/bin/python3.11"; do
        if "$py" -c 'import tomllib' >/dev/null 2>&1; then
            PYTHON="$py"
            break
        fi
    done
    : "${PYTHON:?battery.sh: no python3.11 or later with tomllib (set PYTHON)}"
fi
B=("$PYTHON" -m vibe.tools.devnet.battery)

"${B[@]}" check --manifest "$manifest" --root "$ROOT"
[ "${CHECK_ONLY:-0}" != 1 ] || exit 0
: "${PROJECT:?run through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"
export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-$PROJECT}"
COMPOSE_FILE="$("${B[@]}" compose-file --manifest "$manifest" --root "$ROOT")"
export COMPOSE_FILE
if ! python3 -c 'import tomllib' >/dev/null 2>&1; then
    shim="$DEVNET_LOG_DIR/$PROJECT.battery-python"
    mkdir -p "$shim"
    ln -sf "$(command -v "$PYTHON")" "$shim/python3"
    export PATH="$shim:$PATH"
fi
name="$("$PYTHON" -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["battery"]["name"])' "$manifest")"
exec "${B[@]}" run --manifest "$manifest" --root "$ROOT" --out "$DEVNET_LOG_DIR/$PROJECT.battery-$name"
