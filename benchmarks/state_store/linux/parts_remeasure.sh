#!/usr/bin/env bash
# parts_remeasure.sh: the uncached-disk re-measure's failing series again, with the parts
# of each tip flush, boundary and maintain() timed (M7.4.4 follow-up, VNODE-602).
#
# uncached_remeasure.sh found, on the devnet host's own disk, the commit gate failing
# with a reap pending (p99 up to 24.1 s) and maintain() taking 2.4-48.5 s, but not
# which part of either takes the time. This runs the same probes on the same trees and
# stores (082dd749's probes, 952571da's packages, the 44M-UTxO stores at 2.6M and 5.2M
# accounts) with benchmarks/state_store/linux/parts.py wrapped around each probe: it
# times StateStore.flush, its _reap and _collect_groups, every _wal_checkpoint (mode,
# frames), maintain(), the page drops and the pulser build, in the probe's process. No
# node code changes; the one edit to the fetched quiet_rerun.py puts parts.py in front
# of the probe in the container's command (checked to apply exactly once).
#
# Quiet: quiet_rerun's rule with --max-load 1 (a run starts only once the host's 1-minute
# load is at most 1), and each row records the host's load at its start and end. Each
# case runs once after sync(2) and, at 5.2M accounts, once without (parts.json).
#
# Through the devnet lock, long slot and --exclusive (it builds the benchmark image):
#
#   infra/devnet/devnet-run --exclusive --purpose "M7.4.4 parts of maintain() and the reap (VNODE-602)" \
#       --duration 2h -- benchmarks/state_store/linux/parts_remeasure.sh
#
# Results: $DEVNET_LOG_DIR/$PROJECT-parts/results/linux_quiet_rerun_parts_*.json
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"

here=$(cd "$(dirname "$0")" && pwd)
py="${VIBE_BENCH_PYTHON:-$HOME/.local/bin/python3.14}"
[ -x "$py" ] || { echo "parts_remeasure: no Python 3.14 at $py" >&2; exit 1; }
out="$DEVNET_LOG_DIR/$PROJECT-parts"
work="$out/work"
mkdir -p "$work"
harness_rev=082dd7497dc44c114408d9fabd6c322ec68ef38f
code_rev=952571da5e2726a8e14cce7c51af5b0848c46f4c
fetch() {  # $1: owner/repo, $2: commit, $3: directory
    rm -rf "$3"
    mkdir -p "$3"
    curl -sfL "https://codeload.github.com/$1/tar.gz/$2" | tar -xz -C "$3" --strip-components=1
}
fetch SteelSwap/vibe-node "$harness_rev" "$work/harness"
fetch SteelSwap/vibe-node "$code_rev" "$work/code"
# The store generator's two submodules, as uncached_remeasure.sh fetches them.
fetch IntersectMBO/cardano-ledger 8af7a3a915a28ddfb091948dadc90b5609376a07 "$work/harness/vendor/cardano-ledger"
fetch IntersectMBO/ouroboros-consensus 88ae3dbc203891130b77247d9efd0f5606da1533 \
    "$work/harness/vendor/ouroboros-consensus"
for sub in cardano-ledger ouroboros-consensus; do
    rm -rf "$work/code/vendor/$sub"
    cp -a "$work/harness/vendor/$sub" "$work/code/vendor/$sub"
done
h="$work/harness"
lin="$h/benchmarks/state_store/linux"
q="$lin/quiet_rerun.py"
cp "$here/parts.py" "$lin/parts.py"
"$py" - "$q" <<'PY'
import sys
p = sys.argv[1]
s = open(p).read()
old = 'IMAGE, "python", *args]'
assert s.count(old) == 1, "quiet_rerun.py: the container command is not where parts_remeasure expects it"
open(p, "w").write(s.replace(old, 'IMAGE, "python", "/probe/benchmarks/state_store/linux/parts.py", *args]'))
PY
code="${code_rev:0:8} (head of #208), probes of ${harness_rev:0:8} with parts.py; shipped by ${VIBE_DEVNET_REVISION:-unknown}"
base=python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76
had_base=0
docker image inspect "$base" >/dev/null 2>&1 && had_base=1

finish() {
    "$py" "$q" clean || true
    [ "$had_base" = 1 ] || docker image rm "$base" >/dev/null 2>&1 || true
    mkdir -p "$out/results"
    cp "$h"/benchmarks/state_store/results/linux_quiet_rerun_parts_*.json "$out/results/" 2>/dev/null || true
    rm -rf "$work/context" "$work/harness" "$work/code"
    return 0
}
trap finish EXIT

stamp() { date -u +%FT%TZ; }
sync_mode() { printf '{"sync": %s}\n' "$1" >"$lin/parts.json"; }
run() {  # $1: series, $2: accounts, $3: cases, $4: sync (true|false), $5: name
    sync_mode "$4"
    echo "== $(stamp) $5"
    "$py" "$q" run --out "$work" --series "$1" --accounts "$2" --cases "$3" --reps 1 \
        --max-load 1 --tree "head:$work/code" --code "$code" --name "$5"
}

echo "== $(stamp) gen"
"$py" "$q" gen --out "$work"
run gate 2600000,5200000 reap true parts_gate_reap_sync
run gate 5200000 reap false parts_gate_reap_nosync
run maint 2600000,5200000 cold,warm true parts_maint_sync
run maint 5200000 cold false parts_maint_nosync
echo "== $(stamp) done"
