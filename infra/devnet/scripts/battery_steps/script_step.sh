#!/usr/bin/env bash
# script_step.sh SCRIPT [ARGS...]: a stand-alone devnet script as a battery
# step (the kind is the manifest's: what the script does decides it). It runs
# infra/devnet/scripts/SCRIPT with ARGS from the tree's root, with this step's
# DEVNET_LOG_DIR, so the script's own outputs ($PROJECT.<name>/...) land in the
# step's directory, and writes summary.json from its exit code: 0 pass, any
# other fail. The detail names every report.json the script left under the
# step's directory (with its "ok" when it has one) and, with REPORT_PREFIX set
# (e.g. "SCENARIO-REPORT " for scenario.sh), the JSON of every console line that
# starts with it. The console is script.log beside summary.json.
#
# For scripts that bring up their own devnets (scenario.sh: sub-projects
# <PROJECT>-<suffix>, torn down by the script and swept by devnet-run), not for
# scripts that `up` the battery's running services. killcycle.sh has its own
# adapter, killcycle_step.sh.
#
# The battery's create-env parameters (its init_args, which the runner puts in
# DEVNET_INIT_ARGS for every step) are not passed on: the script's own devnets
# get the compose default, as when the script runs on its own, so its results
# compare with earlier runs of it. SCRIPT_INIT_ARGS in the step's env sets
# DEVNET_INIT_ARGS for the script instead (SCRIPT_INIT_ARGS= sets it empty).
# script-step.json records what the script got.
. "$(dirname "$0")/lib.sh"
ROOT="$(cd "$(dirname "$0")/../../../.." && pwd)"
script="${1:?usage: script_step.sh SCRIPT [ARGS...]}"
shift
case "$script" in
    */* | .* | "") finish fail "SCRIPT must be a file name under infra/devnet/scripts/, not '$script'" ;;
esac
path="$ROOT/infra/devnet/scripts/$script"
[ -x "$path" ] || finish fail "infra/devnet/scripts/$script is not an executable script"
if [ -n "${SCRIPT_INIT_ARGS+set}" ]; then
    export DEVNET_INIT_ARGS="$SCRIPT_INIT_ARGS"
else
    unset DEVNET_INIT_ARGS
fi

stopped=""
trap 'stopped=TERM' TERM
trap 'stopped=INT' INT
rc=0
"$path" "$@" 2>&1 | tee "$DEVNET_LOG_DIR/script.log" || rc=$?
echo "script_step: $script exit $rc${stopped:+ (SIG$stopped)}"

python3 - "$DEVNET_LOG_DIR" "$script" "$rc" "${REPORT_PREFIX:-}" "$*" \
    >"$DEVNET_LOG_DIR/script-step.json" <<'PY'
import json, os, sys
from pathlib import Path

d, script, rc, prefix, args = sys.argv[1:6]
doc = {"script": script, "args": args, "exit": int(rc), "reports": {}, "report_lines": [],
       "devnet_init_args": os.environ.get("DEVNET_INIT_ARGS")}
for p in sorted(Path(d).glob("*/report.json")):
    try:
        rep = json.loads(p.read_text())
    except (OSError, ValueError):
        rep = None
    doc["reports"][str(p.relative_to(d))] = rep.get("ok") if isinstance(rep, dict) else "unreadable"
if prefix:
    for line in (Path(d) / "script.log").read_text(errors="replace").splitlines():
        if line.startswith(prefix):
            try:
                doc["report_lines"].append(json.loads(line[len(prefix):]))
            except ValueError:
                doc["report_lines"].append({"unparsed": line[len(prefix):][:2000]})
print(json.dumps(doc, sort_keys=True))
PY

[ -z "$stopped" ] || finish fail "$script stopped by SIG$stopped (exit $rc)" "$DEVNET_LOG_DIR/script-step.json"
[ "$rc" = 0 ] && finish pass "$script $* exited 0" "$DEVNET_LOG_DIR/script-step.json"
finish fail "$script $* exited $rc" "$DEVNET_LOG_DIR/script-step.json"
