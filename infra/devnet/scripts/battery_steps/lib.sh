# shellcheck shell=bash
# lib.sh: shared helpers of the battery step drivers (infra/devnet/README.md,
# "Battery runner"). A driver sources it, writes $DEVNET_LOG_DIR/summary.json
# through finish and exits 0 pass, 1 fail, 2 void. Plain `docker compose`:
# the runner exports COMPOSE_FILE and COMPOSE_PROJECT_NAME.
set -euo pipefail
: "${DEVNET_LOG_DIR:?run as a battery step (battery.sh)}" "${COMPOSE_FILE:?}"

# finish VERDICT REASON [EXTRA-JSON-FILE]: write summary.json and exit.
finish() {
    python3 - "$1" "$2" "${3:-}" >"$DEVNET_LOG_DIR/summary.json" <<'PY'
import json, sys
verdict, reason, extra = sys.argv[1:4]
doc = {}
if extra:
    try:
        with open(extra) as fh:
            doc["detail"] = json.load(fh)
    except (OSError, ValueError) as exc:
        doc["detail_error"] = str(exc)
doc.update(verdict=verdict, reason=reason)
print(json.dumps(doc, sort_keys=True))
PY
    case "$1" in pass) exit 0 ;; fail) exit 1 ;; *) exit 2 ;; esac
}

# The running env's testnet magic, read from /env like every other script.
magic() {
    docker compose run --rm -T --no-deps --entrypoint cat probe /env/devnet.json \
        | python3 -c 'import json, sys; print(json.load(sys.stdin)["testnet_magic"])'
}

# running SERVICE: the service has a running container.
running() { [ -n "$(docker compose ps -q --status running "$1" 2>/dev/null)" ]; }
