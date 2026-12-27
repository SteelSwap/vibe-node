#!/usr/bin/env bash
# hardfork_pv11.sh: the M7.0.12 devnet scenario (Plane VNODE-689). The two
# Haskell 11.2.4 nodes propose, vote on, ratify and enact a HardForkInitiation
# from protocol version (10, 0) to (11, 0) on the `conway` profile, and the
# ledger around both boundaries is stored for freezing (M7.4.23 and M7.4.17
# acceptance evidence). No vibe-node takes part: the result is a Haskell-only
# control, labelled "run": "haskell-control".
#
# Run only through infra/devnet/devnet-run (it exports PROJECT, PROFILE and
# DEVNET_LOG_DIR and holds the devnet lock):
#
#   infra/devnet/devnet-run --slot long --profile conway \
#       --purpose 'M7.0.12 PV10-11 HardForkInitiation' --duration 2h \
#       -- infra/devnet/scripts/hardfork_pv11.sh
#
# Every key is the run's own: the environment's generated keys (create-env:
# drep-keys/, pools-keys/, utxo-keys/, stake-delegators/ in the env volume)
# and the committee keys this script generates in haskell-node-1's data volume
# (/data/hf). None is copied out, and `down -v` removes both volumes.
#
# The environment (cardano-testnet create-env of 11.2.4, scripts/init_env.py),
# read from the recorded conway environments in tests/conformance/vectors:
#   * protocol version 10.0, so the Conway bootstrap phase (PV 9) is over and
#     the DRep thresholds are the parameters' own, not zero
#     (votingDRepThresholdInternal, cardano-ledger 8af7a3a9
#     eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs:525);
#   * three genesis DReps (conway-genesis initialDReps) with the three stake
#     delegators' stake delegated to them (delegs, DelegVote), and each
#     delegator's stake also delegated to one of the three pools
#     (shelley-genesis extraConfig stakeCredentials);
#   * thresholds (cardano-testnet/src/Testnet/Defaults.hs:163-199 of
#     cardano-node 11.2.4): dvtHardForkInitiation 1/2, pvtHardForkInitiation
#     1/2, dvtCommitteeNormal 1/2, pvtCommitteeNormal 1/2, committeeMinSize 0,
#     govActionLifetime 1 epoch, govActionDeposit 1 ADA;
#   * the genesis committee is `def`, no members and threshold 0
#     (Governance/Procedures.hs:626-627).
#
# What ratifies a HardForkInitiation (Rules/Ratify.hs, acceptedByEveryone
# :300-307):
#   * SPOs: VotingThreshold pvtHardForkInitiation (Internal.hs:409); a pool that
#     did not vote counts as No for a hard fork, also after bootstrap
#     (Ratify.hs:216-218), so the Yes stake must reach 1/2 of all pool stake;
#   * DReps: VotingThreshold dvtHardForkInitiation (Internal.hs:535); a DRep
#     that did not vote is in the denominator (Ratify.hs:273);
#   * committee: the committee's own threshold, as long as the active
#     committee is at least committeeMinSize (Internal.hs:462, :467-476); a
#     zero threshold passes without votes (Ratify.hs:132). The genesis
#     committee would therefore pass with no vote at all, so the scenario first
#     elects a three-member committee (UpdateCommittee, threshold 0.6) whose
#     members authorise hot keys and vote Yes: the hard fork is ratified on
#     real committee votes.
# UpdateCommittee with an elected committee (the genesis one is SJust)
# needs dvtCommitteeNormal and pvtCommitteeNormal (Internal.hs:400-405,
# :528-532) and admits no committee vote (Internal.hs:460). A hot key may be
# authorised while the UpdateCommittee proposal naming its cold key is
# pending (Rules/GovCert.hs:205), but every epoch boundary keeps only the
# authorisations of the committee it leaves in place (updateCommitteeState,
# Rules/Epoch.hs:350, :426-430: Map.intersection with the members, after
# enactment), so an authorisation made in epoch a is dropped at a's own
# boundary (the committee is enacted one boundary later). The keys are
# therefore authorised in epoch a+1: the proposal is still pending, and the
# boundary into a+2 enacts the committee before it intersects. At PV 10 the mempool rejects votes by
# unelected committee members (Rules/Mempool.hs:129-143,
# hardforkConwayDisallowUnelectedCommitteeFromVoting, Era.hs:261-262), so the
# committee votes only once it is enacted.
#
# Timeline, epoch a being the first with room for the setup:
#   a      UpdateCommittee proposal; DRep + SPO votes
#   a+1    (the pulser started at a's end ratifies it) hot-key authorisations;
#          the HF proposal is built
#   a+2    committee enacted (EPOCH, Rules/Epoch.hs:300-319); HF proposal and
#          DRep + SPO + committee votes, all as early in the epoch as possible
#   a+3    ratify boundary passed: the pulser started here (Epoch.hs:376) lists
#          the HF in nextRatifyState.enactedGovActions; still PV 10
#   a+4    enact boundary passed: EPOCH enacts it and runs HARDFORK
#          (Epoch.hs:371-375); both nodes must report protocol version 11.0
# Votes in the proposal's own epoch keep the boundaries fixed (a proposal
# expires after govActionLifetime = 1 epoch, Ratify.hs:358, but acceptance is
# checked first, :338-342).
#
# The epoch length is a create-env knob (DEVNET_INIT_ARGS, as run_f_one.sh
# uses it): 2000 slots of 0.1 s (200 s) by default, so a run takes about five
# epochs, under 20 minutes plus the image build. 4k/f stays 400 slots (k = 5,
# f = 0.05), inside every epoch.
#
# Then both nodes stop and scripts/hardfork_pv11_store.py (the devnet-init
# image, no network) stores the ledger with db-analyser --store-ledger at the
# early, before and after blocks of both boundaries and copies the ImmutableDB.
#
# Output: $DEVNET_LOG_DIR/$PROJECT.hf-pv11/ with result.json, facts.json,
# gov-state and protocol-parameter answers at each step, cli-help/ (the help
# text of every cardano-cli subcommand used, checked before any transaction),
# cli-commands.txt (every cardano-cli command line run), and from the store
# step env/, snapshot/, chain-db/ and chain.json, the layout
# vibe.tools.oracle.epoch_boundary_vectors adopts.
#
# Knobs: DEVNET_INIT_ARGS (default --epoch-length 2000), EXTRA_BLOCKS (blocks
# past the enacting boundary before the nodes stop, default 20; the ImmutableDB
# trails the tip by k = 5), SETUP_SLOTS (slots the setup needs left in its
# epoch, default half an epoch).
set -euo pipefail

: "${PROJECT:?run through infra/devnet/devnet-run}" "${PROFILE:?}" "${DEVNET_LOG_DIR:?}"
[ "$PROFILE" = conway ] || { echo "hardfork_pv11: the scenario needs --profile conway (PV 10.0 genesis)" >&2; exit 2; }
export DEVNET_INIT_ARGS="${DEVNET_INIT_ARGS:---epoch-length 2000}"
EXTRA_BLOCKS="${EXTRA_BLOCKS:-20}"
HF_MAJOR=11 HF_MINOR=0
OUT="$DEVNET_LOG_DIR/$PROJECT.hf-pv11"
W=/data/hf # work directory inside haskell-node-1, on its data volume
STORE="$PROJECT-hf-store"
ANCHOR_SRV="$PROJECT-anchor" # serves the proposals' anchor file on the compose network
C=(docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT")
mkdir -p "$OUT/cli-help"
: >"$OUT/cli-commands.txt"

log() { echo "hardfork_pv11: $*"; }
die() {
    echo "hardfork_pv11: FAIL: $*" >&2
    python3 -c 'import json, sys
print(json.dumps({"run": "haskell-control", "ok": False, "reason": sys.argv[1]}, indent=2))' \
        "$*" >"$OUT/result.json"
    exit 1
}

# Always: keep the node logs, then take the project down with its volumes
# (the generated keys, the committee keys in /data/hf, both chains). The
# devnet-run teardown does the same again and sweeps vibe-devnet-*.
on_exit() {
    local rc=$?
    set +e
    docker rm -f "$STORE" "$ANCHOR_SRV" >/dev/null 2>&1
    "${C[@]}" logs --no-color --timestamps haskell-node-1 haskell-node-2 \
        >"$OUT/haskell-nodes.log" 2>&1
    "${C[@]}" --profile probe down -v --remove-orphans >/dev/null 2>&1
    [ -s "$OUT/result.json" ] || python3 -c 'import json, sys
print(json.dumps({"run": "haskell-control", "ok": False, "reason": "aborted (exit " + sys.argv[1] + ")"}, indent=2))' \
        "$rc" >"$OUT/result.json"
    log "exit $rc; results in $OUT"
    exit "$rc"
}
trap on_exit EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

# x NODE CMD...: CMD in NODE's container, with the node's socket and the
# network as cardano-testnet passes them to the CLI (CARDANO_NODE_SOCKET_PATH,
# CARDANO_NODE_NETWORK_ID: cardano-testnet/src/Testnet/Process/Run.hs:220-227).
x() {
    local node=$1
    shift
    "${C[@]}" exec -T -e CARDANO_NODE_SOCKET_PATH=/data/node.socket \
        -e CARDANO_NODE_NETWORK_ID="$MAGIC" "$node" "$@"
}
cli_on() {
    local node=$1
    shift
    printf '%s: cardano-cli %s\n' "$node" "$*" >>"$OUT/cli-commands.txt"
    x "$node" cardano-cli "$@"
}
cli() { cli_on haskell-node-1 "$@"; }
# get NODE FILE: a file of NODE's container on stdout.
get() { x "$1" cat "$2"; }
# jq-free JSON field access on the host: py EXPR JSON... (sys.argv[1:] parsed).
py() {
    local expr=$1
    shift
    python3 -c "import json, sys
a = [json.loads(s) for s in sys.argv[1:]]
print($expr)" "$@"
}

tip() { cli_on "${1:-haskell-node-1}" conway query tip; }
gov_state() {  # gov_state LABEL [NODE]: the answer, also saved as gov-state.LABEL.json
    local node=${2:-haskell-node-1} s
    s="$(cli_on "$node" conway query gov-state)"
    printf '%s\n' "$s" >"$OUT/gov-state.$1.$node.json"
    printf '%s' "$s"
}
pparams() {  # pparams LABEL [NODE]
    local node=${2:-haskell-node-1} s
    cli_on "$node" conway query protocol-parameters --out-file "$W/pp.json" >/dev/null
    s="$(get "$node" "$W/pp.json")"
    printf '%s\n' "$s" >"$OUT/protocol-parameters.$1.$node.json"
    printf '%s' "$s"
}
wait_epoch() {  # wait_epoch N: until haskell-node-1's tip is in epoch N or later
    local want=$1 t deadline=$((SECONDS + EPOCH_SECONDS * ($1 + 2) + 600))
    while :; do
        t="$(tip 2>/dev/null || echo '{}')"
        [ "$(py 'a[0].get("epoch", -1)' "$t")" -ge "$want" ] && break
        [ $SECONDS -lt $deadline ] || die "timed out waiting for epoch $want (tip $t)"
        sleep 2
    done
}

# ---------------------------------------------------------------------------
# Bring-up
# ---------------------------------------------------------------------------
"${C[@]}" build devnet-init
"${C[@]}" run --rm -T devnet-init
META="$("${C[@]}" --profile probe run --rm --no-deps --entrypoint cat probe /env/devnet.json)"
printf '%s\n' "$META" >"$OUT/devnet.json"
log "environment: $META"
MAGIC="$(py 'a[0]["testnet_magic"]' "$META")"
EPOCH_LENGTH="$(py 'a[0]["epoch_length"]' "$META")"
EPOCH_SECONDS="$(py 'int(a[0]["epoch_length"] * a[0]["slot_length"]) + 1' "$META")"
SETUP_SLOTS="${SETUP_SLOTS:-$((EPOCH_LENGTH / 2))}"
"${C[@]}" up -d haskell-node-1 haskell-node-2

log "waiting for both nodes' sockets"
deadline=$((SECONDS + 600))
until tip haskell-node-1 >/dev/null 2>&1 && tip haskell-node-2 >/dev/null 2>&1; do
    [ $SECONDS -lt $deadline ] || die "the nodes never answered query tip"
    sleep 3
done
x haskell-node-1 mkdir -p "$W"
x haskell-node-2 mkdir -p "$W"
CLI_VERSION="$(x haskell-node-1 cardano-cli --version | head -1)"
log "cli: $CLI_VERSION"
case "$CLI_VERSION" in "cardano-cli 11.7."*) ;; *) die "expected cardano-cli 11.7 (node 11.2.4), got $CLI_VERSION" ;; esac

# ---------------------------------------------------------------------------
# The CLI surface, checked against the binary's own help before any
# transaction: each subcommand's --help is saved and must name every flag the
# script passes it.
# ---------------------------------------------------------------------------
help_check() {  # help_check "SUB COMMAND" FLAG...
    local sub=$1 f out name
    shift
    name="$(printf '%s' "$sub" | tr ' ' '_')"
    # shellcheck disable=SC2086 # the subcommand words split on purpose
    out="$(x haskell-node-1 cardano-cli $sub --help 2>&1 || true)"
    printf '%s\n' "$out" >"$OUT/cli-help/$name.txt"
    for f in "$@"; do
        grep -qF -e "$f" <<<"$out" || die "cardano-cli $sub has no $f (help saved in cli-help/$name.txt)"
    done
}
help_check "conway query tip"
help_check "conway query gov-state"
help_check "conway query protocol-parameters" --out-file
help_check "conway query utxo" --address --out-file
help_check "conway query drep-stake-distribution" --all-dreps
help_check "conway query committee-state"
help_check "hash anchor-data" --file-text
help_check "conway governance committee key-gen-cold" \
    --cold-verification-key-file --cold-signing-key-file
help_check "conway governance committee key-gen-hot" --verification-key-file --signing-key-file
help_check "conway governance committee key-hash" --verification-key-file
help_check "conway governance committee create-hot-key-authorization-certificate" \
    --cold-verification-key-file --out-file
# The hot key's flag of the authorisation certificate: either spelling.
if grep -qF -e --hot-verification-key-file "$OUT/cli-help/conway_governance_committee_create-hot-key-authorization-certificate.txt"; then
    HOT_FLAG=--hot-verification-key-file
elif grep -qF -e --hot-key-file "$OUT/cli-help/conway_governance_committee_create-hot-key-authorization-certificate.txt"; then
    HOT_FLAG=--hot-key-file
else
    die "create-hot-key-authorization-certificate names no hot verification key flag"
fi
help_check "conway governance action update-committee" --testnet --anchor-url \
    --anchor-data-hash --governance-action-deposit --deposit-return-stake-verification-key-file \
    --threshold --add-cc-cold-verification-key-file --epoch --out-file
help_check "conway governance action create-hardfork" --testnet --anchor-url \
    --anchor-data-hash --governance-action-deposit --deposit-return-stake-verification-key-file \
    --protocol-major-version --protocol-minor-version --out-file
help_check "conway governance vote create" --yes --governance-action-tx-id \
    --governance-action-index --drep-verification-key-file --cold-verification-key-file \
    --cc-hot-verification-key-file --out-file
help_check "conway address build" --payment-verification-key-file --testnet-magic
help_check "conway transaction build" --tx-in --change-address --certificate-file \
    --proposal-file --vote-file --witness-override --out-file
help_check "conway transaction sign" --tx-body-file --signing-key-file --out-file
help_check "conway transaction submit" --tx-file
help_check "conway transaction txid" --tx-file
log "cli surface: every subcommand and flag present (hot key flag $HOT_FLAG)"

# ---------------------------------------------------------------------------
# Transactions. Each pays from one genesis UTxO key (utxo-keys/utxoN, an
# enterprise address of the generated environment) and returns its change
# there; the next spends the largest UTxO left.
# ---------------------------------------------------------------------------
E=/env
# addr_of N: utxoN's address, from create-env's utxo.addr, else built from
# its verification key.
addr_of() {
    local s
    s="$(x haskell-node-1 sh -c "cat $E/utxo-keys/utxo$1/utxo.addr 2>/dev/null" | tr -d '[:space:]')"
    [ -n "$s" ] || s="$(cli conway address build \
        --payment-verification-key-file "$E/utxo-keys/utxo$1/utxo.vkey" \
        --testnet-magic "$MAGIC" | tr -d '[:space:]')"
    printf '%s' "$s"
}
largest_txin() {  # largest_txin ADDRESS
    cli conway query utxo --address "$1" --out-file "$W/utxo.json" >/dev/null
    py 'max(a[0], key=lambda k: a[0][k]["value"]["lovelace"])' "$(get haskell-node-1 "$W/utxo.json")"
}
txid_of() {  # txid_of TXFILE: the id, from JSON ({"txhash": ...}) or text output
    local s
    s="$(cli conway transaction txid --tx-file "$1")"
    case "$s" in "{"*) py 'a[0]["txhash"]' "$s" ;; *) printf '%s' "$s" | tr -d '[:space:]' ;; esac
}
# tx NAME PAYER(1|2) BUILD_ARGS... -- SKEY...: build, sign, submit; sets TXID.
# --witness-override is the number of signing keys (the build's fee estimate
# does not count vote and certificate witnesses by itself).
tx() {
    local name=$1 payer=$2 a=() k=() sk=() addr txin f
    shift 2
    while [ $# -gt 0 ] && [ "$1" != -- ]; do a+=("$1"); shift; done
    shift
    k=("$E/utxo-keys/utxo$payer/utxo.skey" "$@")
    addr="$(addr_of "$payer")"
    txin="$(largest_txin "$addr")"
    # Each step returns on failure: called as `if ! tx ...` (the hard-fork votes),
    # errexit is off inside, and a failed submit must not report success.
    [ -n "$txin" ] || return 1
    cli conway transaction build --tx-in "$txin" --change-address "$addr" "${a[@]}" \
        --witness-override "${#k[@]}" --out-file "$W/$name.body" >/dev/null || return 1
    for f in "${k[@]}"; do sk+=(--signing-key-file "$f"); done
    cli conway transaction sign --tx-body-file "$W/$name.body" "${sk[@]}" \
        --out-file "$W/$name.tx" >/dev/null || return 1
    TXID="$(txid_of "$W/$name.tx")" || return 1
    [ -n "$TXID" ] || return 1
    cli conway transaction submit --tx-file "$W/$name.tx" >/dev/null || return 1
    log "$name: submitted $TXID"
}
wait_tx() {  # wait_tx TXID PAYER: until the change output is in the UTxO
    local deadline=$((SECONDS + 300)) addr
    addr="$(addr_of "$2")"
    while :; do
        cli conway query utxo --address "$addr" --out-file "$W/utxo.json" >/dev/null
        [ "$(py "any(k.startswith(a[1] + '#') for k in a[0])" \
            "$(get haskell-node-1 "$W/utxo.json")" "\"$1\"")" = True ] && break
        [ $SECONDS -lt $deadline ] || die "transaction $1 never reached the chain"
        sleep 2
    done
}

# ---------------------------------------------------------------------------
# Starting point: protocol version 10.0 (after bootstrap), the thresholds and
# the governance bodies of the generated genesis.
# ---------------------------------------------------------------------------
PP0="$(pparams start)"
[ "$(py '"%d.%d" % (a[0]["protocolVersion"]["major"], a[0]["protocolVersion"]["minor"])' "$PP0")" = 10.0 ] \
    || die "the devnet does not start at protocol version 10.0"
py 'json.dumps({"dRepVotingThresholds": a[0]["dRepVotingThresholds"],
    "poolVotingThresholds": a[0]["poolVotingThresholds"],
    "committeeMinSize": a[0]["committeeMinSize"],
    "committeeMaxTermLength": a[0]["committeeMaxTermLength"],
    "govActionLifetime": a[0]["govActionLifetime"],
    "govActionDeposit": a[0]["govActionDeposit"]}, indent=2)' "$PP0" >"$OUT/thresholds.json"
log "thresholds: $(tr -d '\n ' <"$OUT/thresholds.json")"
DEPOSIT="$(py 'a[0]["govActionDeposit"]' "$PP0")"
cli conway query drep-stake-distribution --all-dreps >"$OUT/drep-stake-distribution.start.json" || true
gov_state start >/dev/null

# The deposit returns to stake delegator 1's account, registered in genesis
# (a proposal's return account must be registered after bootstrap,
# Rules/Gov.hs:504-508).
RETURN_VK="$E/stake-delegators/delegator1/staking.vkey"
# cardano-cli 11.7's `transaction build` downloads every proposal's anchor and
# checks its hash ("Hash of the file is not valid" otherwise). As cardano-testnet's
# own governance tests do (Testnet/Process/Cli/DRep.hs:383-398, serveFilesWhile),
# the anchor is served from inside the run: a python3 http.server in the
# devnet-init image on the compose network, with no other network.
ANCHOR_TEXT='vibe-node M7.0.12: devnet hard fork from protocol version 10.0 to 11.0'
mkdir -p "$OUT/anchor"
printf '%s\n' "$ANCHOR_TEXT" >"$OUT/anchor/anchor.txt"
docker run -d --rm --name "$ANCHOR_SRV" --network "${PROJECT}_default" \
    -v "$OUT/anchor:/srv:ro" --entrypoint python3 vibe-devnet-init:11.2.4 \
    -m http.server 8000 --bind 0.0.0.0 --directory /srv >/dev/null
x haskell-node-1 sh -c "printf '%s\n' '$ANCHOR_TEXT' >$W/anchor.txt"
ANCHOR_URL="http://$ANCHOR_SRV:8000/anchor.txt"
ANCHOR_HASH="$(cli hash anchor-data --file-text "$W/anchor.txt" | tr -d '[:space:]')"
ANCHOR=(--anchor-url "$ANCHOR_URL" --anchor-data-hash "$ANCHOR_HASH")

DREP_VOTERS=() SPO_VOTERS=() DREP_SKEYS=() SPO_SKEYS=()
for i in 1 2 3; do
    DREP_VOTERS+=("$E/drep-keys/drep$i/drep.vkey")
    DREP_SKEYS+=("$E/drep-keys/drep$i/drep.skey")
    SPO_VOTERS+=("$E/pools-keys/pool$i/cold.vkey")
    SPO_SKEYS+=("$E/pools-keys/pool$i/cold.skey")
done
# vote_files PREFIX TXID: DRep and SPO Yes votes on TXID#0 (and, with
# CC=1, the committee's), file names in VOTE_ARGS.
vote_files() {
    local prefix=$1 id=$2 i
    VOTE_ARGS=()
    for i in 1 2 3; do
        cli conway governance vote create --yes --governance-action-tx-id "$id" \
            --governance-action-index 0 --drep-verification-key-file "${DREP_VOTERS[i - 1]}" \
            --out-file "$W/$prefix.drep$i.vote" >/dev/null
        cli conway governance vote create --yes --governance-action-tx-id "$id" \
            --governance-action-index 0 --cold-verification-key-file "${SPO_VOTERS[i - 1]}" \
            --out-file "$W/$prefix.spo$i.vote" >/dev/null
        VOTE_ARGS+=(--vote-file "$W/$prefix.drep$i.vote" --vote-file "$W/$prefix.spo$i.vote")
        if [ "${CC:-0}" = 1 ]; then
            cli conway governance vote create --yes --governance-action-tx-id "$id" \
                --governance-action-index 0 --cc-hot-verification-key-file "$W/cc$i-hot.vkey" \
                --out-file "$W/$prefix.cc$i.vote" >/dev/null
            VOTE_ARGS+=(--vote-file "$W/$prefix.cc$i.vote")
        fi
    done
}
# votes_on LABEL TXID: the dRep, stakePool and committee vote counts of the
# proposal TXID#0 in gov-state's proposals, as "d s c".
votes_on() {
    py '" ".join(str(len(p.get(k) or {})) for p in a[0]["proposals"]
        if a[1] in json.dumps(p.get("actionId", p))
        for k in ("dRepVotes", "stakePoolVotes", "committeeVotes"))' \
        "$(gov_state "$1")" "\"$2\""
}

# ---------------------------------------------------------------------------
# Epoch a: elect a committee
# ---------------------------------------------------------------------------
T="$(tip)"
if [ "$(py 'a[0]["slotsToEpochEnd"]' "$T")" -lt "$SETUP_SLOTS" ]; then
    log "too little of epoch $(py 'a[0]["epoch"]' "$T") left; waiting for the next"
    wait_epoch $(($(py 'a[0]["epoch"]' "$T") + 1))
    T="$(tip)"
fi
A="$(py 'a[0]["epoch"]' "$T")"
P=$((A + 2))
log "committee epoch a = $A; hard-fork proposal epoch p = $P; ratify boundary $((P + 1)), enact boundary $((P + 2))"

CC_KEYS=() CC_HASHES=()
for i in 1 2 3; do
    cli conway governance committee key-gen-cold --cold-verification-key-file "$W/cc$i-cold.vkey" \
        --cold-signing-key-file "$W/cc$i-cold.skey" >/dev/null
    cli conway governance committee key-gen-hot --verification-key-file "$W/cc$i-hot.vkey" \
        --signing-key-file "$W/cc$i-hot.skey" >/dev/null
    CC_HASHES+=("$(cli conway governance committee key-hash --verification-key-file "$W/cc$i-cold.vkey" | tr -d '[:space:]')")
    CC_KEYS+=(--add-cc-cold-verification-key-file "$W/cc$i-cold.vkey" --epoch $((A + 100)))
done
cli conway governance action update-committee --testnet "${ANCHOR[@]}" \
    --governance-action-deposit "$DEPOSIT" --deposit-return-stake-verification-key-file "$RETURN_VK" \
    --threshold 0.6 "${CC_KEYS[@]}" --out-file "$W/uc.action" >/dev/null
tx uc 1 --proposal-file "$W/uc.action" --
UC_ID="$TXID"
wait_tx "$UC_ID" 1

CC=0 vote_files uc "$UC_ID"
tx uc-votes 2 "${VOTE_ARGS[@]}" -- "${DREP_SKEYS[@]}" "${SPO_SKEYS[@]}"
UC_VOTES_ID="$TXID"
wait_tx "$UC_VOTES_ID" 2
[ "$(votes_on "uc-voted" "$UC_ID")" = "3 3 0" ] \
    || die "UpdateCommittee $UC_ID does not hold 3 DRep and 3 SPO votes: $(votes_on uc-voted "$UC_ID")"
[ "$(py 'a[0]["epoch"]' "$(tip)")" = "$A" ] \
    || die "the committee setup spilled out of epoch $A; raise the epoch length (DEVNET_INIT_ARGS)"

# Epoch a+1: authorise the hot keys (the proposal is still pending), build
# the hard-fork proposal now, submit it at a+2's start.
wait_epoch $((A + 1))
AUTH=()
for i in 1 2 3; do
    cli conway governance committee create-hot-key-authorization-certificate \
        --cold-verification-key-file "$W/cc$i-cold.vkey" "$HOT_FLAG" "$W/cc$i-hot.vkey" \
        --out-file "$W/cc$i-auth.cert" >/dev/null
    AUTH+=(--certificate-file "$W/cc$i-auth.cert")
done
tx cc-auth 1 "${AUTH[@]}" -- "$W/cc1-cold.skey" "$W/cc2-cold.skey" "$W/cc3-cold.skey"
AUTH_ID="$TXID"
wait_tx "$AUTH_ID" 1
[ "$(py 'a[0]["epoch"]' "$(tip)")" = "$((A + 1))" ] \
    || die "the hot-key authorisation spilled out of epoch $((A + 1)); raise the epoch length (DEVNET_INIT_ARGS)"
cli conway query committee-state >"$OUT/committee-state.authorised.json" || true
cli conway governance action create-hardfork --testnet "${ANCHOR[@]}" \
    --governance-action-deposit "$DEPOSIT" --deposit-return-stake-verification-key-file "$RETURN_VK" \
    --protocol-major-version "$HF_MAJOR" --protocol-minor-version "$HF_MINOR" \
    --out-file "$W/hf.action" >/dev/null

# ---------------------------------------------------------------------------
# Epoch p = a+2: committee enacted; propose and vote
# ---------------------------------------------------------------------------
wait_epoch "$P"
GS="$(gov_state committee-enacted)"
for h in "${CC_HASHES[@]}"; do
    [ "$(py 'a[1] in json.dumps(a[0]["committee"])' "$GS" "\"$h\"")" = True ] \
        || die "the committee was not enacted at epoch $P (cold key hash $h missing; gov-state.committee-enacted)"
done
log "committee enacted: $(py 'json.dumps(a[0]["committee"])' "$GS")"
cli conway query committee-state >"$OUT/committee-state.enacted.json"
[ "$(py 'sorted(m["status"] + "/" + m["hotCredsAuthStatus"]["tag"] for m in a[0]["committee"].values())' \
    "$(cat "$OUT/committee-state.enacted.json")")" \
    = "['Active/MemberAuthorized', 'Active/MemberAuthorized', 'Active/MemberAuthorized']" ] \
    || die "the committee's hot keys are not all authorised at epoch $P (committee-state.enacted.json)"
tx hf 1 --proposal-file "$W/hf.action" --
HF_ID="$TXID"
CC=1 vote_files hf "$HF_ID"
# The votes go in straight after the proposal (the mempool holds it); if the
# node refuses them that early, again once the proposal is on chain.
if ! tx hf-votes 2 "${VOTE_ARGS[@]}" -- "${DREP_SKEYS[@]}" "${SPO_SKEYS[@]}" \
    "$W/cc1-hot.skey" "$W/cc2-hot.skey" "$W/cc3-hot.skey"; then
    wait_tx "$HF_ID" 1
    tx hf-votes 2 "${VOTE_ARGS[@]}" -- "${DREP_SKEYS[@]}" "${SPO_SKEYS[@]}" \
        "$W/cc1-hot.skey" "$W/cc2-hot.skey" "$W/cc3-hot.skey"
fi
HF_VOTES_ID="$TXID"
wait_tx "$HF_ID" 1
wait_tx "$HF_VOTES_ID" 2
T="$(tip)"
VOTES_SEEN_SLOT="$(py 'a[0]["slot"]' "$T")"
[ "$(py 'a[0]["epoch"]' "$T")" = "$P" ] \
    || die "the hard-fork votes spilled out of epoch $P; raise the epoch length (DEVNET_INIT_ARGS)"
[ "$(votes_on hf-voted "$HF_ID")" = "3 3 3" ] \
    || die "HardForkInitiation $HF_ID does not hold 3 DRep, 3 SPO and 3 committee votes: $(votes_on hf-voted "$HF_ID")"
log "hard fork $HF_ID#0 proposed and voted (seen on chain by slot $VOTES_SEEN_SLOT)"

python3 - "$OUT/facts.json" <<EOF
import json, sys
json.dump({
    "committee_epoch": $A, "proposal_epoch": $P,
    "ratify_boundary_epoch": $((P + 1)), "enact_boundary_epoch": $((P + 2)),
    "update_committee_action": "$UC_ID#0", "hot_key_authorisation_tx": "$AUTH_ID",
    "update_committee_votes_tx": "$UC_VOTES_ID",
    "hard_fork_action": "$HF_ID#0", "hard_fork_votes_tx": "$HF_VOTES_ID",
    "hard_fork_votes_seen_by_slot": $VOTES_SEEN_SLOT,
    "protocol_version_from": [10, 0], "protocol_version_to": [$HF_MAJOR, $HF_MINOR],
    "committee_cold_key_hashes": "${CC_HASHES[*]}".split(),
    "committee_threshold": "0.6",
}, open(sys.argv[1], "w"), indent=2)
EOF

# ---------------------------------------------------------------------------
# p+1: ratified (the pulser started at the boundary lists it as enacted;
# gov-state's nextRatifyState finishes the pulser first, extractDRepPulsingState,
# Governance.hs:401)
# ---------------------------------------------------------------------------
wait_epoch $((P + 1))
for n in haskell-node-1 haskell-node-2; do
    GS="$(gov_state ratified "$n")"
    [ "$(py 'a[1] in json.dumps(a[0]["nextRatifyState"]["enactedGovActions"])' "$GS" "\"$HF_ID\"")" = True ] \
        || die "$n: the hard fork is not in nextRatifyState.enactedGovActions at epoch $((P + 1))"
    [ "$(py 'a[0]["currentPParams"]["protocolVersion"]["major"]' "$GS")" = 10 ] \
        || die "$n: the protocol version changed before the enacting boundary"
done
log "ratified at the boundary into epoch $((P + 1)); enactment at $((P + 2))"

# ---------------------------------------------------------------------------
# p+2: enacted, on both nodes
# ---------------------------------------------------------------------------
wait_epoch $((P + 2))
for n in haskell-node-1 haskell-node-2; do
    wait_until=$((SECONDS + 120))
    until [ "$(py 'a[0]["epoch"]' "$(tip "$n")")" -ge $((P + 2)) ]; do
        [ $SECONDS -lt $wait_until ] || die "$n never reached epoch $((P + 2))"
        sleep 2
    done
    PV="$(py '"%d.%d" % (a[0]["protocolVersion"]["major"], a[0]["protocolVersion"]["minor"])' "$(pparams enacted "$n")")"
    GS="$(gov_state enacted "$n")"
    GPV="$(py '"%d.%d" % (a[0]["currentPParams"]["protocolVersion"]["major"], a[0]["currentPParams"]["protocolVersion"]["minor"])' "$GS")"
    PREV="$(py 'a[0]["previousPParams"]["protocolVersion"]["major"]' "$GS")"
    [ "$PV" = "$HF_MAJOR.$HF_MINOR" ] && [ "$GPV" = "$HF_MAJOR.$HF_MINOR" ] && [ "$PREV" = 10 ] \
        || die "$n: protocol version after the enacting boundary is $PV (gov-state $GPV, previous major $PREV), not $HF_MAJOR.$HF_MINOR"
    log "$n: protocol version $PV at epoch $((P + 2))"
done

# Enough blocks past the boundary that its first block is in the ImmutableDB.
B0="$(py 'a[0]["block"]' "$(tip)")"
deadline=$((SECONDS + 900))
until [ "$(py 'a[0]["block"]' "$(tip)")" -ge $((B0 + EXTRA_BLOCKS)) ]; do
    [ $SECONDS -lt $deadline ] || die "the chain stopped after the hard fork (block $B0)"
    sleep 3
done
T1="$(tip haskell-node-1)" T2="$(tip haskell-node-2)"
log "tips: node 1 $(py 'a[0]["block"], a[0]["hash"]' "$T1"); node 2 $(py 'a[0]["block"], a[0]["hash"]' "$T2")"

# ---------------------------------------------------------------------------
# Store the ledger around both boundaries
# ---------------------------------------------------------------------------
CID="$("${C[@]}" ps -aq haskell-node-1)"
DATA_VOL="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' "$CID")"
ENV_VOL="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/env"}}{{.Name}}{{end}}{{end}}' "$CID")"
[ -n "$DATA_VOL" ] && [ -n "$ENV_VOL" ] || die "cannot find haskell-node-1's volumes"
"${C[@]}" stop -t 60 haskell-node-1 haskell-node-2
docker run --rm --network none --name "$STORE" -e HOME=/tmp \
    -v "$DATA_VOL:/vol:ro" -v "$ENV_VOL:/env:ro" -v "$PWD/infra/devnet/scripts:/scripts:ro" \
    -v "$OUT:/out" --entrypoint python3 vibe-devnet-init:11.2.4 \
    /scripts/hardfork_pv11_store.py --db /vol/db --env /env --out /out --facts /out/facts.json \
    --owner "$(id -u):$(id -g)" \
    | tee "$OUT/store.txt" || die "storing the ledger snapshots failed (store.txt)"

python3 - "$OUT" <<'EOF'
import json, sys
from pathlib import Path
out = Path(sys.argv[1])
chain = json.loads((out / "chain.json").read_text())
result = {
    "run": "haskell-control",
    "ok": True,
    "facts": json.loads((out / "facts.json").read_text()),
    "snapshots": chain["cases"],
}
(out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result, indent=2))
EOF
log "PASS: PV 10.0 -> $HF_MAJOR.$HF_MINOR enacted on both nodes; ledgers stored in $OUT"
