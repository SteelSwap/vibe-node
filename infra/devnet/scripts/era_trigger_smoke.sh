#!/usr/bin/env bash
# era_trigger_smoke.sh: the two Haskell nodes cross one epoch trigger
# (M7.3.12, M7.3.15, M7.8.13; init_env.py --era-trigger). By default the
# devnet starts in Babbage and forks into Conway at epoch 2
# (TestConwayHardForkAtEpoch: 2, every earlier era at 0). No vibe-node takes
# part: the result is a Haskell-only control, labelled "run": "haskell-control".
#
# Run only through infra/devnet/devnet-run (it exports PROJECT, PROFILE and
# DEVNET_LOG_DIR and holds the devnet lock):
#
#   infra/devnet/devnet-run --profile conway --purpose 'era trigger smoke' \
#       --duration 15m -- infra/devnet/scripts/era_trigger_smoke.sh
#
# Checks, all answered by the Haskell nodes:
#  1. start_era: devnet.json names the era init_env.py staged, and a tip in
#     an epoch before the trigger reports that era (cardano-cli query tip);
#  2. crossed: both nodes later report Conway at an epoch >= the trigger;
#  3. growing: both agree on one tip hash at least AFTER_BLOCKS blocks past
#     the last pre-fork tip seen;
#  4. ledger_pv: the Conway ledger's protocol version is the genesis one
#     (10.0): the epoch trigger does not change it (the PV rule in
#     init_env.py's docstring);
#  5. header_pv: every header from Origin to the tip carries the profile's
#     header PV (11.6 for conway) in both eras, read over N2N by
#     scripts/probe_header_pv.py;
#  6. header_eras: those headers carry both era indices (5 Babbage, 6
#     Conway) for the default Babbage start;
#  7. no_invalid_block: neither node's log has an InvalidBlock or
#     HeaderProtVerTooHigh trace.
#
# Knobs: DEVNET_INIT_ARGS (default --era-trigger conway=2), AFTER_BLOCKS
# (default 10), TIMEOUT (seconds, default 600).
# Output: $DEVNET_LOG_DIR/$PROJECT.era-trigger.json.
set -euo pipefail

: "${PROJECT:?run through infra/devnet/devnet-run}" "${PROFILE:?}" "${DEVNET_LOG_DIR:?}"
export DEVNET_INIT_ARGS="${DEVNET_INIT_ARGS:---era-trigger conway=2}"
AFTER_BLOCKS="${AFTER_BLOCKS:-10}"
TIMEOUT="${TIMEOUT:-600}"
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")
RESULT="$DEVNET_LOG_DIR/$PROJECT.era-trigger.json"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

"${C[@]}" build devnet-init
"${C[@]}" up -d haskell-node-1 haskell-node-2
meta="$("${C[@]}" run --rm --no-deps --entrypoint cat probe /env/devnet.json)"
echo "environment: $meta"
magic="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["testnet_magic"])' "$meta")"

cli() { local node=$1; shift; "${C[@]}" exec -T "$node" cardano-cli "$@" --testnet-magic "$magic" --socket-path /data/node.socket; }

# Poll both tips every 2 s; append one JSON line per sample to tips.jsonl and
# stop once the condition of check 3 holds (or at the timeout).
: >"$work/tips.jsonl"
deadline=$((SECONDS + TIMEOUT))
while [ $SECONDS -lt $deadline ]; do
    t1="$(cli haskell-node-1 query tip 2>/dev/null | tr -d '\n' || true)"
    t2="$(cli haskell-node-2 query tip 2>/dev/null | tr -d '\n' || true)"
    printf '{"t": %s, "n1": %s, "n2": %s}\n' "$SECONDS" "${t1:-null}" "${t2:-null}" >>"$work/tips.jsonl"
    if python3 - "$meta" "$work/tips.jsonl" "$AFTER_BLOCKS" <<'EOF'
import json, sys
meta = json.loads(sys.argv[1])
fork = min((n for e, n in meta["era_triggers"].items() if n > 0), default=0)
rows = [json.loads(line) for line in open(sys.argv[2])]
pre = [r["n1"]["block"] for r in rows if r["n1"] and "block" in r["n1"] and r["n1"].get("epoch", fork) < fork]
last = rows[-1]
a, b = last["n1"], last["n2"]
ok = (pre and a and b and a.get("era") == b.get("era") == "Conway"
      and a.get("hash") == b.get("hash") and a["block"] >= max(pre) + int(sys.argv[3]))
sys.exit(0 if ok else 1)
EOF
    then break; fi
    sleep 2
done

pparams="$(cli haskell-node-1 conway query protocol-parameters 2>/dev/null | tr -d '\n' || echo null)"
# Every header from Origin to the tip, so both eras' headers are read.
count="$(cli haskell-node-1 query tip 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("block", 20))' || echo 20)"
probe="$("${C[@]}" run --rm --no-deps probe /opt/devnet/probe_header_pv.py haskell-node-1 3001 "$magic" "$count" || echo '{"error": "probe failed"}')"
echo "header probe: $probe"
"${C[@]}" logs --no-color haskell-node-1 haskell-node-2 >"$work/nodes.log" 2>&1 || true
bad="$(grep -c -E 'InvalidBlock|HeaderProtVerTooHigh' "$work/nodes.log" || true)"

python3 - "$meta" "$work/tips.jsonl" "$AFTER_BLOCKS" "$pparams" "$probe" "$bad" "$RESULT" <<'EOF'
import json, sys
meta = json.loads(sys.argv[1])
rows = [json.loads(line) for line in open(sys.argv[2])]
after, pparams, probe, bad = int(sys.argv[3]), json.loads(sys.argv[4]), json.loads(sys.argv[5]), int(sys.argv[6])
fork_era, fork = min(((n, e) for e, n in meta["era_triggers"].items() if n > 0), default=(0, None))[::-1]
start = meta["start_era"].capitalize()

def tips(key):
    return [r[key] for r in rows if r[key]]

pre = [t for t in tips("n1") if "block" in t and t.get("epoch", fork) < fork]
post = {k: [t for t in tips(k) if t.get("era") == "Conway"] for k in ("n1", "n2")}
last = rows[-1] if rows else {}
a, b = last.get("n1") or {}, last.get("n2") or {}
pv = meta["expected_header_protocol_version"]
seen = probe.get("seen", {})
checks = {
    "start_era": bool(pre) and all(t.get("era") == start for t in pre),
    "crossed": all(post[k] and min(t["epoch"] for t in post[k]) >= fork for k in post),
    "growing": bool(pre) and a.get("hash") == b.get("hash") and a.get("era") == "Conway"
    and a.get("block", 0) >= max(t["block"] for t in pre) + after,
    "ledger_pv": isinstance(pparams, dict)
    and pparams.get("protocolVersion") == meta["genesis_protocol_version"],
    "header_pv": bool(seen) and all(k.endswith(f"pv={pv[0]}.{pv[1]}") for k in seen),
    # HFC N2N header era index: Babbage is 5, Conway 6 (CardanoEras order).
    "header_eras": {k.split()[0] for k in seen} == {"era=5", "era=6"} if start == "Babbage" else bool(seen),
    "no_invalid_block": bad == 0,
}
ok = all(checks.values())
result = {
    "run": "haskell-control",
    "profile": meta["profile"],
    "ok": ok,
    "checks": checks,
    "fork": {"era": fork_era, "epoch": fork, "slot": meta["era_fork_slots"].get(fork_era)},
    "last_pre_fork_tip": pre[-1] if pre else None,
    "first_conway_tip": {k: (v[0] if v else None) for k, v in post.items()},
    "final_tip": {"n1": a, "n2": b},
    "conway_protocol_version": pparams.get("protocolVersion") if isinstance(pparams, dict) else None,
    "header_probe": probe,
    "invalid_block_lines": bad,
    "samples": len(rows),
    "environment": meta,
}
with open(sys.argv[7], "w") as fh:
    json.dump(result, fh, indent=2)
print(json.dumps(result, indent=2))
sys.exit(0 if ok else 1)
EOF
