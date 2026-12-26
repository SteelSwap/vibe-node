#!/usr/bin/env bash
# tipmon-check.sh: the tip monitor (m7.0.7, m7.0.7b; vibe.tools.oracle.tipmon)
# on the devnet, through a sequence of phases. Since m7.0.7b the monitor
# follows every node's chain over N2N chain-sync and judges agreement by
# ancestry (TIPMON_NODES defaults to the n2n followers, docker-compose.yml). Run through infra/devnet/devnet-run (it
# exports PROJECT, PROFILE, DEVNET_LOG_DIR):
#
#   infra/devnet/devnet-run --purpose "tipmon control, stop vibe, freeze" --duration 2h20m \
#       -- infra/devnet/scripts/tipmon-check.sh control stop-vibe freeze
#   infra/devnet/devnet-run --purpose "tipmon partition" --duration 20m \
#       -- env PARTITION_SECONDS=25 infra/devnet/scripts/tipmon-check.sh partition
#
# Both in one hold, each on a fresh devnet: TIPMON_SUFFIX=<s> runs on the
# compose project $PROJECT-<s> and takes it down (volumes too) at the end, so
# a second invocation starts from a new genesis:
#
#   infra/devnet/devnet-run --purpose "tipmon partition, then control, stop vibe, freeze" \
#       --duration 2h40m -- sh -c 'TIPMON_SUFFIX=p infra/devnet/scripts/tipmon-check.sh partition; \
#           infra/devnet/scripts/tipmon-check.sh control stop-vibe freeze'
#
# It brings up the two Haskell nodes and vibe-uv-standin (vibe-node as a
# keyless relay), starts the `tipmon` service, waits WARMUP_SECONDS, then runs
# the phases in the order given while the one monitor follows throughout:
#
#   control     CONTROL_SECONDS (default 7200) of normal running
#   partition   haskell-node-2 leaves the default compose network for
#               PARTITION_SECONDS (180), then RECOVER_SECONDS (300) after it
#               rejoins. An approximation of the m7.0.12 netem partition. The
#               monitor keeps following it over its own tipmon-haskell-node-2
#               network, so it sees both sides' forks as they grow
#   stop-vibe   docker stop of vibe-uv-standin, then AFTER_SECONDS (300)
#   freeze      docker pause of both Haskell nodes (no block can be forged),
#               for the genesis' ChainWatchdog stall timeout plus
#               FREEZE_MARGIN_SECONDS (120); then unpause. A chain frozen for
#               longer than the forecast horizon never forges again
#               (ChainWatchdog.hs:4-9), so freeze must be the last phase
#
# Results, in $DEVNET_LOG_DIR/$PROJECT.tipmon/: samples.jsonl and summary.json
# (the whole run), events.json (phase boundaries, epoch seconds),
# horizon.json, phase-<name>.summary.json (`tipmon replay` over each phase) and
# acceptance.json (the m7.0.7b acceptance checks of the phases that ran).
# While the run lasts, samples.jsonl and summary.json are copied out of the
# monitor every SNAPSHOT_SECONDS (60) and events.tsv gets each phase boundary
# as it happens. If the run is cut short, devnet-run's teardown ends it, and it
# still leaves its data up to the last copy.
set -euo pipefail

: "${PROJECT:?run through infra/devnet/devnet-run}" "${PROFILE:?}" "${DEVNET_LOG_DIR:?}"
WARMUP_SECONDS="${WARMUP_SECONDS:-120}"
CONTROL_SECONDS="${CONTROL_SECONDS:-7200}"
PARTITION_SECONDS="${PARTITION_SECONDS:-180}"
RECOVER_SECONDS="${RECOVER_SECONDS:-300}"
AFTER_SECONDS="${AFTER_SECONDS:-300}"
FREEZE_MARGIN_SECONDS="${FREEZE_MARGIN_SECONDS:-120}"
SNAPSHOT_SECONDS="${SNAPSHOT_SECONDS:-60}"
PROJECT="${PROJECT}${TIPMON_SUFFIX:+-$TIPMON_SUFFIX}"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")
OUT="$DEVNET_LOG_DIR/$PROJECT.tipmon"
mkdir -p "$OUT"
snapshot_pid=""
cleanup() {
    [ -z "$snapshot_pid" ] || kill "$snapshot_pid" 2>/dev/null || true
    if [ -n "${TIPMON_SUFFIX:-}" ]; then
        # A sub-project: devnet-run's teardown saves and removes only its own
        # $PROJECT, so this one keeps its node logs and goes down here, on
        # success and failure alike.
        "${C[@]}" --profile standin --profile monitor logs --no-color --timestamps >"$OUT/compose.log" 2>&1 || true
        "${C[@]}" --profile standin --profile monitor down -v --remove-orphans >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT
export PYTHONPATH="$PWD/packages/vibe-tools/src"
TM=(python3 -m vibe.tools.oracle.tipmon)
python3 -c 'import sys; assert sys.version_info >= (3, 10), sys.version'

[ $# -gt 0 ] || set -- control
for p in "$@"; do
    case "$p" in control|partition|stop-vibe|freeze) ;; *) echo "tipmon-check: unknown phase $p" >&2; exit 2 ;; esac
done

"${C[@]}" build devnet-init
"${C[@]}" run --rm -T devnet-init
"${C[@]}" up -d --no-deps haskell-node-1 haskell-node-2
"${C[@]}" build vibe-uv-standin
"${C[@]}" up -d --no-deps vibe-uv-standin

"${C[@]}" run --rm -T --no-deps --entrypoint python3 tipmon \
    -m vibe.tools.oracle.tipmon horizon --genesis /env/shelley-genesis.json >"$OUT/horizon.json"
stall="$(python3 -c 'import json,sys; print(int(json.load(open(sys.argv[1]))["stall_timeout_s"]) + 1)' "$OUT/horizon.json")"
echo "tipmon-check: horizon $(tr -d ' \n' <"$OUT/horizon.json")"

total="$WARMUP_SECONDS"
for p in "$@"; do
    case "$p" in
        control) total=$((total + CONTROL_SECONDS)) ;;
        partition) total=$((total + PARTITION_SECONDS + RECOVER_SECONDS)) ;;
        stop-vibe) total=$((total + AFTER_SECONDS)) ;;
        freeze) total=$((total + stall + FREEZE_MARGIN_SECONDS)) ;;
    esac
done
# A little slack so the monitor outlasts the last phase.
TIPMON_DURATION=$((total + 30)) "${C[@]}" up -d --no-deps tipmon
tipmon_cid="$("${C[@]}" ps -aq tipmon)"
NODES="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$tipmon_cid" | sed -n 's/^TIPMON_NODES=//p')"
export TIPMON_NODES="$NODES"

now() { date -u +%s.%N; }
: >"$OUT/events.tsv"
event() { printf '%s\t%s\n' "$1" "$(now)" >>"$OUT/events.tsv"; echo "tipmon-check: $1 at $(date -u +%H:%M:%S)"; }
snapshot() { docker cp "$tipmon_cid:/out/." "$OUT/" >/dev/null 2>&1 || true; }
(while sleep "$SNAPSHOT_SECONDS"; do snapshot; done) &
snapshot_pid=$!
cid() { "${C[@]}" ps -aq "$1"; }
net="${PROJECT}_default"

event start
sleep "$WARMUP_SECONDS"
for p in "$@"; do
    event "$p.start"
    case "$p" in
        control)
            sleep "$CONTROL_SECONDS" ;;
        partition)
            docker network disconnect "$net" "$(cid haskell-node-2)"
            event partition.disconnected
            sleep "$PARTITION_SECONDS"
            docker network connect --alias haskell-node-2 "$net" "$(cid haskell-node-2)"
            event partition.reconnected
            sleep "$RECOVER_SECONDS" ;;
        stop-vibe)
            docker stop "$(cid vibe-uv-standin)" >/dev/null
            event stop-vibe.stopped
            sleep "$AFTER_SECONDS" ;;
        freeze)
            docker pause "$(cid haskell-node-1)" "$(cid haskell-node-2)" >/dev/null
            event freeze.paused
            sleep "$((stall + FREEZE_MARGIN_SECONDS))"
            docker unpause "$(cid haskell-node-1)" "$(cid haskell-node-2)" >/dev/null
            event freeze.unpaused ;;
    esac
    event "$p.end"
done

docker wait "$tipmon_cid" >/dev/null || true
kill "$snapshot_pid" 2>/dev/null || true
wait "$snapshot_pid" 2>/dev/null || true
snapshot_pid=""
docker cp "$tipmon_cid:/out/." "$OUT/"
docker cp "$tipmon_cid:/env/shelley-genesis.json" "$OUT/shelley-genesis.json"
docker logs "$tipmon_cid" >"$OUT/tipmon.log" 2>&1 || true
docker logs --tail 3000 "$(cid vibe-uv-standin)" >"$OUT/vibe-uv-standin.log" 2>&1 || true
"${C[@]}" ps -a >"$OUT/compose-ps.txt"

python3 - "$OUT/events.tsv" "$OUT/events.json" <<'EOF'
import json, sys
rows = (line.split("\t") for line in open(sys.argv[1]).read().splitlines() if line)
json.dump({k: float(v) for k, v in rows}, open(sys.argv[2], "w"), indent=2)
EOF

for p in "$@"; do
    read -r since until < <(python3 -c 'import json,sys; e=json.load(open(sys.argv[1])); print(e[sys.argv[2]+".start"], e[sys.argv[2]+".end"])' "$OUT/events.json" "$p")
    "${TM[@]}" replay --samples "$OUT/samples.jsonl" --genesis "$OUT/shelley-genesis.json" \
        --since "$since" --until "$until" --out "$OUT/phase-$p.summary.json" >/dev/null || true
    python3 - "$OUT/phase-$p.summary.json" "$p" <<'EOF' || echo "tipmon-check: phase $p: no summary"
import json, sys
s = json.load(open(sys.argv[1]))
c = s["classes"]
print(f"tipmon-check: phase {sys.argv[2]}: verdict ({s.get('verdict_rule')}) {json.dumps(s['verdict'])}")
for k, t in c.items():
    print(f"  {k} (strict): {t['agreed']}/{t['rounds']} agreed, max slot distance {t['max_slot_distance']}, failures {t['failures']}")
for k, t in ((s.get("window") or {}).get("classes") or {}).items():
    print(f"  {k} (window): {t['agreed']}/{t['rounds']} agreed, not started {t['not_started']}, max depth {t['max_depth']}, unconfirmed {t['unconfirmed']}, failures {t['failures']}")
print(f"  watchdog trips: {[(t['node'], t['elapsed_s']) for t in s['watchdog']['trips']]}")
EOF
done
# The m7.0.7b acceptance (VNODE-643), per phase that ran:
#   control    no false divergence: every control round that did not agree
#              is `diverged` with a proof of two chains (evidence same_slot
#              or fork: a real fork, e.g. a slot battle), none is unproven
#              (evidence unknown) or another failure kind, and no fork span
#              lasts more than SHORT_FORK_SECONDS (30). `strict` says whether
#              every control round agreed (question 6 for Elder: is a slot
#              battle caught by a round acceptable in the control?). The
#              followed heads show the block bursts the window held (rounds
#              whose head advanced more than one block);
#   short-fork (reported with control and partition) the forks the monitor
#              received (two headers at one block number) and whether any
#              round reported one as proven divergence; null when no fork
#              happened (a slot battle cannot be forced on the devnet);
#   partition  diverged control rounds while haskell-node-2 was cut off, and
#              whether every control round agreed in the second half of the
#              recovery (a partition longer than k blocks a side cannot heal);
#   stop-vibe  vibe agreed in some round before the stop (else the check
#              proves nothing), and from 10 s after the stop no vibe round
#              agreed and the vibe failures are unreachable or timeout;
#   freeze     the watchdog tripped.
window() {  # NAME FROM-EVENT TO-EVENT: replay a sub-window of a phase
    local range
    range="$(python3 -c '
import json, sys
e = json.load(open(sys.argv[1])); a, b, name = sys.argv[2], sys.argv[3], sys.argv[4]
if a in e and b in e:
    print((e[a] + e[b]) / 2 if name == "partition-heal" else e[a] + 10, e[b])
' "$OUT/events.json" "$2" "$3" "$1")"
    [ -n "$range" ] || return 0
    read -r since until <<<"$range"
    "${TM[@]}" replay --samples "$OUT/samples.jsonl" --genesis "$OUT/shelley-genesis.json" \
        --since "$since" --until "$until" --out "$OUT/window-$1.summary.json" >/dev/null || true
}
window partition-heal partition.reconnected partition.end
window stop-vibe-before start stop-vibe.stopped
window stop-vibe-after stop-vibe.stopped stop-vibe.end
SHORT_FORK_SECONDS="${SHORT_FORK_SECONDS:-30}" python3 - "$OUT" "$@" <<'EOF' || echo "tipmon-check: no acceptance summary"
import json, os, sys
from pathlib import Path
out, phases = Path(sys.argv[1]), sys.argv[2:]
short_fork_s = float(os.environ["SHORT_FORK_SECONDS"])
def load(name):
    p = out / name
    return json.loads(p.read_text()) if p.exists() else None
acc = {}
for p in phases:
    s = load(f"phase-{p}.summary.json")
    if s is None:
        acc[p] = {"ok": False, "why": "no phase summary"}
        continue
    ctl = s["classes"].get("control", {})
    vib = s["classes"].get("vibe", {})
    moves = {n: d.get("head_moves") for n, d in s["nodes"].items()}
    forks = s.get("forks", {"count": 0, "listed": []})
    proven = sum(n for k, n in ctl.get("diverged_evidence", {}).items() if k != "unknown")
    if p in ("control", "partition"):
        acc[f"short-fork/{p}"] = {
            "ok": None if forks["count"] == 0 else proven > 0,
            "forks_received": forks["count"],
            "proven_diverged_rounds": proven,
            "forks": forks["listed"][:20],
        }
    if p == "control":
        rounds = ctl.get("rounds", 0)
        failures = ctl.get("failures", {})
        evidence = ctl.get("diverged_evidence", {})
        spans = s.get("spans", {}).get("control", [])
        longest = max((sp["duration_s"] for sp in spans), default=0.0)
        false_div = evidence.get("unknown", 0) + sum(
            n for k, n in failures.items() if k != "diverged"
        )
        ok = rounds > 0 and false_div == 0 and longest <= short_fork_s
        bursts = sum((m or {}).get("advance_multi", 0) for m in moves.values())
        acc[p] = {"ok": ok, "strict": rounds > 0 and ctl["agreed"] == rounds,
                  "false_divergence_rounds": false_div, "longest_span_s": longest,
                  "control": ctl, "bursts": bursts, "head_moves": moves, "vibe": vib}
    elif p == "partition":
        heal = load("window-partition-heal.summary.json")
        hc = heal["classes"]["control"] if heal else {}
        diverged = ctl.get("failures", {}).get("diverged", 0)
        healed = bool(hc) and hc["rounds"] > 0 and hc["agreed"] == hc["rounds"]
        acc[p] = {"ok": diverged > 0, "diverged_rounds": diverged, "healed": healed,
                  "control": ctl, "heal_window": hc}
    elif p == "stop-vibe":
        before = load("window-stop-vibe-before.summary.json")
        vb = before["classes"]["vibe"] if before else {}
        w = load("window-stop-vibe-after.summary.json")
        v = w["classes"]["vibe"] if w else {}
        kinds = set(v.get("failures", {}))
        agreed_before = vb.get("agreed", 0) > 0
        ok = (agreed_before and bool(v) and v["rounds"] > 0 and v["agreed"] == 0
              and kinds <= {"unreachable", "timeout"})
        acc[p] = {"ok": ok, "vibe_agreed_before_stop": agreed_before,
                  "vibe_before_stop": vb, "vibe_after_stop": v}
    elif p == "freeze":
        acc[p] = {"ok": s["watchdog"]["trip_count"] > 0, "trips": s["watchdog"]["trips"]}
(out / "acceptance.json").write_text(json.dumps(acc, indent=2, sort_keys=True) + "\n")
for p, a in acc.items():
    verdict = "not observed" if a["ok"] is None else ("ok" if a["ok"] else "NOT ok")
    print(f"tipmon-check: acceptance {p}: {verdict}")
EOF
echo "tipmon-check: results in $OUT"
