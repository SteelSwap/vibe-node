#!/usr/bin/env bash
# killcycle_step.sh: destructive. scripts/killcycle.sh (the M7.2.6 kill cycles,
# or with MODE=power-loss the M7.0.14 power-loss cycles) as a battery step.
# killcycle.sh is driven by the step's env exactly as on its own (SERVICE,
# MODE, SEED, CYCLES, MIN_S, MAX_S, RESTART_TIMEOUT_S, ...: its header,
# "Settings"); this adapter adds what the battery runner needs:
#
#   * the battery's pinned compose files: KILLCYCLE_COMPOSE_FILE is set to
#     COMPOSE_FILE, so killcycle creates the service with the battery's
#     overrides instead of its own -f list (in power-loss mode it adds the
#     chaos override itself; in process-kill mode it drops it);
#   * the service back: killcycle's exit trap removes the container it drove
#     (docker rm -f). When the service ran before the step (RESTORE=auto, the
#     default), it is brought up again afterwards (docker compose up -d
#     --no-deps, the battery's files) so a later step still finds it.
#     RESTORE=1 always brings it up, RESTORE=0 never. Not after a TERM or INT:
#     the runner KILLs the step 10 s after its TERM, too soon for killcycle's
#     exit trap and an `up` both, so a stopped step leaves the service down
#     (the summary says so: restore_skipped);
#   * $DEVNET_LOG_DIR/summary.json from killcycle's report.json:
#     pass when killcycle exits 0 and report.json says ok, and, with
#     MAX_UNLINKED set (the M7.2.6c parent_of re-check: MAX_UNLINKED=0), when
#     every cycle's checker counted at most that many unlinked adoptions.
#     Anything else fails, with the report's counts and first failures in the
#     summary and the report's path beside them. A missing report fails too.
#     A report with 0 cycles run is void, whatever else it says: no node was
#     cut, so there is no result (a container that could not start, say);
#   * a power-loss preflight: the chaos override runs the relays under the
#     AppArmor profile vibe-devnet-lazyfs (infra/devnet/chaos/README.md,
#     "Privileges"), installed by hand on each devnet host. Without it runc
#     cannot start the relay ("unable to apply apparmor profile") and no cycle
#     runs, so the step is void before it starts when AppArmor is active
#     (APPARMOR_SYS, default /sys/kernel/security/apparmor, exists) and the
#     profile file APPARMOR_DIR/APPARMOR_PROFILE (default
#     /etc/apparmor.d/vibe-devnet-lazyfs) is not installed. The loaded-profile
#     list and aa-status need root; the installed file is what boot loads.
#
# killcycle.sh itself builds its images, runs devnet-init (which keeps the
# battery's env) and `up -d --no-deps` of both Haskell nodes, a no-op on the
# running nodes when the files agree. It drives the project $PROJECT, so the
# battery's COMPOSE_PROJECT_NAME must be the same (it is, unless overridden).
# Needles on the driven service count nothing: its container is gone by the
# time the runner reads the logs (unless restored, and then only the new
# container's). Its log tail is $PROJECT.killcycle/vibe.log (power-loss:
# $PROJECT.powerloss-$SERVICE/$SERVICE.log) under this step's directory.
#
# KILLCYCLE (default scripts/killcycle.sh) is the script run; the tests point
# it at a stand-in.
. "$(dirname "$0")/lib.sh"
ROOT="$(cd "$(dirname "$0")/../../../.." && pwd)"
: "${PROJECT:?run as a battery step}"
export SERVICE="${SERVICE:-vibe-relay}" MODE="${MODE:-process-kill}"
KILLCYCLE="${KILLCYCLE:-$ROOT/infra/devnet/scripts/killcycle.sh}"
RESTORE="${RESTORE:-auto}"
case "$RESTORE" in auto | 0 | 1) ;; *) finish fail "RESTORE must be auto, 0 or 1, not '$RESTORE'" ;; esac
if [ -n "${MAX_UNLINKED:-}" ]; then
    case "$MAX_UNLINKED" in *[!0-9]*) finish fail "MAX_UNLINKED must be a count, not '$MAX_UNLINKED'" ;; esac
fi
[ "${COMPOSE_PROJECT_NAME:-$PROJECT}" = "$PROJECT" ] \
    || finish fail "killcycle drives project $PROJECT, the battery runs ${COMPOSE_PROJECT_NAME}"
# The profiles the service needs, for the before/after checks and the restore.
case "$MODE:$SERVICE" in
    *:vibe-relay) PROF=(--profile vibe-relay) ;;
    process-kill:vibe-uv-standin) PROF=(--profile vibe-relay --profile standin) ;;
    power-loss:haskell-relay) PROF=(--profile vibe-relay --profile chaos) ;;
    *) finish fail "SERVICE=$SERVICE is not one killcycle.sh may drive in $MODE mode" ;;
esac
if [ "$MODE" = power-loss ] && [ -d "${APPARMOR_SYS:-/sys/kernel/security/apparmor}" ]; then
    profile="${APPARMOR_DIR:-/etc/apparmor.d}/${APPARMOR_PROFILE:-vibe-devnet-lazyfs}"
    [ -f "$profile" ] || finish void "power-loss needs the AppArmor profile $profile, which this host has not installed (infra/devnet/chaos/README.md, Privileges)"
fi
up_now() { [ -n "$(docker compose "${PROF[@]}" ps -q --status running "$SERVICE" 2>/dev/null)" ]; }

before=0
up_now && before=1
if [ "$MODE" = power-loss ]; then
    report="$DEVNET_LOG_DIR/$PROJECT.powerloss-$SERVICE/report.json"
else
    report="$DEVNET_LOG_DIR/$PROJECT.killcycle/report.json"
fi
echo "killcycle_step: $MODE of $SERVICE (running before: $before), report $report"

# killcycle runs in the foreground: a TERM to the step's process group (the
# step's timeout, the battery stopped) reaches it too, its exit trap writes the
# partial report, and this script, which only notes the signal (a trapped
# signal is reset in the child, so killcycle's own TERM trap still works), goes
# straight on to the summary: no restore, which the runner's 10 s grace before
# its KILL has no room for.
stopped=""
trap 'stopped=TERM' TERM
trap 'stopped=INT' INT
rc=0
KILLCYCLE_COMPOSE_FILE="$COMPOSE_FILE" bash "$KILLCYCLE" || rc=$?
echo "killcycle_step: killcycle.sh exit $rc"

restored=null
skipped=0
if [ "$RESTORE" = 1 ] || { [ "$RESTORE" = auto ] && [ "$before" = 1 ]; }; then
    [ -z "$stopped" ] || skipped=1
fi
if [ "$skipped" = 1 ]; then
    echo "killcycle_step: stopped by SIG$stopped: no restore of $SERVICE"
elif [ "$RESTORE" = 1 ] || { [ "$RESTORE" = auto ] && [ "$before" = 1 ]; }; then
    restored=false
    if docker compose "${PROF[@]}" up -d --no-deps "$SERVICE" && up_now; then
        restored=true
    fi
    echo "killcycle_step: restore of $SERVICE: $restored"
fi

python3 - "$report" "$rc" "$restored" "${MAX_UNLINKED:-}" "$MODE" "$SERVICE" "$stopped" "$skipped" \
    >"$DEVNET_LOG_DIR/killcycle-step.json" <<'PY'
import json, sys
from pathlib import Path

report_path, rc, restored, max_unlinked, mode, service, stopped, skipped = sys.argv[1:9]
rc = int(rc)
doc = {"report": report_path, "killcycle_exit": rc, "mode": mode, "service": service,
       "restored": json.loads(restored), "restore_skipped": skipped == "1"}
problems = []
try:
    rep = json.loads(Path(report_path).read_text())
except (OSError, ValueError) as exc:
    rep = None
    problems.append(f"no readable report.json ({type(exc).__name__})")
if isinstance(rep, dict):
    doc.update(ok=rep.get("ok"), seed=rep.get("seed"), counts=rep.get("counts"),
               failures=(rep.get("failures") or [])[:10],
               failure_count=len(rep.get("failures") or []))
    if rep.get("ok") is not True:
        problems.append(f"report.json is not ok ({doc['failure_count']} failures)")
    counts = rep.get("counts") or {}
    # No node was cut: void, not a result (a relay that never started, say).
    doc["void"] = counts.get("cycles_run") == 0
    doc["cycles_planned"] = counts.get("cycles_planned")
if rc != 0:
    problems.append(f"killcycle.sh exit {rc}")
if stopped:
    problems.append(f"stopped by SIG{stopped} (the step's timeout, or the battery stopped)")
if max_unlinked:
    # The M7.2.6c checker's count of adoptions whose predecessor no store holds
    # (killcheck.py, result["trace"]["unlinked"]), per cycle.
    counts = []
    cycles = Path(report_path).parent / "cycles.jsonl"
    try:
        for line in cycles.read_text().splitlines():
            c = json.loads(line)
            n = (((c.get("check") or {}).get("details") or {}).get("trace") or {}).get("unlinked")
            if isinstance(n, int):
                counts.append(n)
    except (OSError, ValueError):
        pass
    doc["unlinked"] = {"limit": int(max_unlinked), "cycles_counted": len(counts),
                       "max": max(counts) if counts else None,
                       "last": counts[-1] if counts else None}
    if not counts:
        problems.append("no cycle recorded an unlinked count (a checker older than M7.2.6c?)")
    elif max(counts) > int(max_unlinked):
        problems.append(f"unlinked reached {max(counts)} (limit {max_unlinked})")
if doc["restored"] is False:
    problems.append(f"{service} was not running again after the restore")
doc["problems"] = problems
print(json.dumps(doc, sort_keys=True))
PY

why="$(python3 -c 'import json, sys; print("; ".join(json.load(open(sys.argv[1]))["problems"]))' \
    "$DEVNET_LOG_DIR/killcycle-step.json")"
void="$(python3 -c 'import json, sys; d = json.load(open(sys.argv[1])); print(d.get("cycles_planned") if d.get("void") else "")' \
    "$DEVNET_LOG_DIR/killcycle-step.json")"
if [ -n "$void" ]; then
    finish void "killcycle $MODE of $SERVICE ran 0 of $void cycles${why:+: $why}" \
        "$DEVNET_LOG_DIR/killcycle-step.json"
fi
if [ -z "$why" ]; then
    finish pass "killcycle $MODE of $SERVICE: report ok${MAX_UNLINKED:+, unlinked <= $MAX_UNLINKED}" \
        "$DEVNET_LOG_DIR/killcycle-step.json"
fi
finish fail "killcycle $MODE of $SERVICE: $why" "$DEVNET_LOG_DIR/killcycle-step.json"
