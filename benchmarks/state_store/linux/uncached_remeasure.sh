#!/usr/bin/env bash
# uncached_remeasure.sh: the M7.4.4c quiet re-run's I/O-bound series again, on
# a disk not served from a cache below the container (M7.4.4, VNODE-602).
#
# The quiet re-run (benchmarks/state_store/results/linux_quiet_rerun_*.json)
# measured a random 4 KiB "cold" read p50 of about 18 us: its storage served
# dropped pages from a cache below the container, so the commit gate's and the
# WAL folds' figures held for that storage only. This repeats it, unchanged, on
# the devnet host, where the containers run on the host's own kernel and disk:
# posix_fadvise(DONTNEED) of a store file (boundary_probe._drop) drops its pages
# from the only page cache there is, so a cold read goes to the device.
#
# Unchanged means the same two trees: the probes of the results commit
# (082dd749, quiet_rerun.py and the probes it ran) and the node's packages of the
# code measured (952571da, the head of #208, mounted at /repo), each fetched as
# GitHub's archive of that commit, so only the storage differs from the figures
# being re-measured. (The benchmark image installs only cbor2 and pytest; the
# packages on main since import the pycardano and uplc forks and their crypto
# libraries, which it does not carry.)
#
# Through the devnet lock, long slot and --exclusive (it builds the benchmark image,
# and its numbers must be quiet):
#
#   infra/devnet/devnet-run --exclusive --purpose "M7.4.4 uncached-disk re-measure (VNODE-602)" \
#       --duration 4h -- benchmarks/state_store/linux/uncached_remeasure.sh
#
# Steps, all with quiet_rerun.py (its quiet rule, a fresh container and a
# fresh store copy per run, 6 GB cgroup, no swap):
#   1. gen: the 44M-UTxO stores at 2.6M and 5.2M accounts;
#   2. probe-io on each master store: 20,000 random 4 KiB reads of the dropped
#      file and 300 fdatasyncs, three repetitions (the storage's own figures);
#   3. the gate series (N = 1 and N = 10, cold and warm, three repetitions)
#      and the gate with a reap pending;
#   4. the maint series (the WAL folds: maintain() and a step with tip flushes);
#   5. probe-io again, then clean (the volume, the image, and the base image if
#      this run pulled it).
# Results: $DEVNET_LOG_DIR/$PROJECT-uncached/results/linux_quiet_rerun_uncached_*.json
# (quiet_rerun.py writes them into the harness tree; they are copied out).
set -euo pipefail
: "${PROJECT:?run me through infra/devnet/devnet-run}" "${DEVNET_LOG_DIR:?}"

py="${VIBE_BENCH_PYTHON:-$HOME/.local/bin/python3.14}"
[ -x "$py" ] || { echo "uncached_remeasure: no Python 3.14 at $py" >&2; exit 1; }
out="$DEVNET_LOG_DIR/$PROJECT-uncached"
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
# The store generator imports a helper of test_ledger_state_golden.py, whose module
# refuses to load without these two submodules (their goldens): both trees, at the
# commits 082dd749 records (952571da records the same).
fetch IntersectMBO/cardano-ledger 8af7a3a915a28ddfb091948dadc90b5609376a07 "$work/harness/vendor/cardano-ledger"
fetch IntersectMBO/ouroboros-consensus 88ae3dbc203891130b77247d9efd0f5606da1533 \
    "$work/harness/vendor/ouroboros-consensus"
for sub in cardano-ledger ouroboros-consensus; do
    rm -rf "$work/code/vendor/$sub"
    cp -a "$work/harness/vendor/$sub" "$work/code/vendor/$sub"
done
h="$work/harness"
q="$h/benchmarks/state_store/linux/quiet_rerun.py"
code="${code_rev:0:8} (head of #208), probes of ${harness_rev:0:8}; shipped by ${VIBE_DEVNET_REVISION:-unknown}"
base=python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76
had_base=0
docker image inspect "$base" >/dev/null 2>&1 && had_base=1

finish() {
    "$py" "$q" clean || true
    [ "$had_base" = 1 ] || docker image rm "$base" >/dev/null 2>&1 || true
    mkdir -p "$out/results"
    cp "$h"/benchmarks/state_store/results/linux_quiet_rerun_uncached_*.json "$out/results/" 2>/dev/null || true
    rm -rf "$work/context" "$work/harness" "$work/code"
    return 0
}
trap finish EXIT

stamp() { date -u +%FT%TZ; }
echo "== $(stamp) gen"
"$py" "$q" gen --out "$work"

probe_io() {  # $1: the label of this pass
    local rows=()
    for n in 2600000 5200000; do
        for rep in 1 2 3; do
            local row
            row=$(docker run --rm --memory=6g --memory-swap=6g \
                -e PYTHONPYCACHEPREFIX=/tmp/pycache -v vibe-quiet-vnode596:/data \
                -v "$h:/probe:ro" -v "$work/code:/repo:ro" vibe-quiet-linux:vnode596 \
                python /probe/benchmarks/state_store/linux/quiet_rerun.py probe-io "/data/s$n/master/ledger-state-maps.sqlite" 20000 | tail -1)
            rows+=("{\"accounts\": $n, \"rep\": $rep, \"pass\": \"$1\", \"host_loadavg\": [$(cut -d' ' -f1-3 /proc/loadavg | tr ' ' ',')], \"at\": \"$(stamp)\", \"row\": $row}")
        done
    done
    local IFS=,
    echo "${rows[*]}"
}
echo "== $(stamp) probe-io before"
io_before=$(probe_io before)
echo "== $(stamp) gate"
"$py" "$q" run --out "$work" --series gate --tree "head:$work/code" --code "$code" --name uncached_gate
echo "== $(stamp) gate, reap pending"
"$py" "$q" run --out "$work" --series gate --cases reap --tree "head:$work/code" --code "$code" \
    --name uncached_gate_reap
echo "== $(stamp) maint"
"$py" "$q" run --out "$work" --series maint --tree "head:$work/code" --code "$code" --name uncached_maint
echo "== $(stamp) probe-io after"
io_after=$(probe_io after)
mkdir -p "$out/results"
cat >"$out/results/linux_quiet_rerun_uncached_io.json" <<EOF
{"benchmark": "M7.4.4 uncached-disk re-measure: the storage under the runs (quiet_rerun.py probe-io)",
 "measured_in": "Linux container, 6 GB cgroup limit (no swap), Docker volume on the devnet host's own disk (no virtualisation layer between the container and the disk); a store file's pages dropped with posix_fadvise(DONTNEED) before 20,000 random 4 KiB preads, then 300 fdatasyncs of a 4 KiB write; before and after the series",
 "code": "$code",
 "units": "microseconds (reads), milliseconds (fdatasync); host_loadavg: 1/5/15 min",
 "rows": [$io_before,$io_after]}
EOF
echo "== $(stamp) done"
