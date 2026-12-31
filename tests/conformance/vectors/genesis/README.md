# Genesis vectors (M7.0.16)

Haskell's own answers for the Ouroboros Genesis components of cardano-node
11.2.4, frozen from the `genesis-traces` image
(`infra/ledger-oracle/genesis-traces/`, `infra/ledger-oracle/README.md`
"Genesis traces"). The writer is `python -m vibe.tools.oracle.genesis_traces`.
The consumer is `tests/conformance/genesis/test_genesis_traces_vectors.py`;
the Genesis library lanes add their own replays of the same files.

**Status: frozen**, except `csj-governor` (M7.0.16c), which comes with the
image rebuild that added its subcommand. Every other family is frozen from
the pinned image (`genesis_traces.PINNED_IMAGES`, the `image_id` in each
meta). The consumer reads the files directly: a missing file fails, it does
not skip. Until `csj-governor` is frozen, its checks here and its replay are
marked `pending_evidence` on its meta path, so they fail as soon as the file
lands without the marks being removed.

## Files

Each family is one `<family>.jsonl` file with a `<family>.meta.json` beside
it. The meta names the image ID, the linked package versions, the hashes of
every Haskell source involved, the generation rule, the replay test and the
SHA-256 of each file. The peer simulator writes one file per scenario key.

A rebuilt image re-freezes every family, and the families frozen before
`csj-governor` must come out byte for byte the same: their data files'
SHA-256 at that first freeze are `genesis_traces.FIRST_FREEZE_FILES` (from
image `FIRST_FREEZE_IMAGE`). The writer refuses to write a family whose data
differs, a meta from a later image records `"data_unchanged_since":
<FIRST_FREEZE_IMAGE>`, and the consumer checks every data file against the
table offline.

| File | Subcommand | Haskell code that answers | Inputs |
| --- | --- | --- | --- |
| `config.jsonl` | `config` | `mkGenesisConfig` (`Node/Genesis.hs`) after cardano-node's own `FromJSON GenesisConfigFlags` (`Orphans.hs:49-59`, copied verbatim) and the `ConsensusMode`/`LowLevelGenesisOptions` steps of `POM.hs` (:398, :410, :835, :839, :957-963) | `config_cases()` |
| `leaky-bucket-gen.jsonl` | `leaky-bucket gen 801000000 200 60` | `LeakyBucket.evalAgainstBucket` in IOSim, the test's `modelActions` | drawn by `prop_random`'s generator |
| `leaky-bucket-run.jsonl` | `leaky-bucket run` | the same | `leaky_bucket_cases()` |
| `gsm-gen.jsonl` | `gsm gen 801100000 300 30` | `GSM.realGsmEntryPoints` in IOSim, with the GSM test's `GsmView`, model and `perform` | drawn by the GSM test's generator |
| `gsm-run.jsonl` | `gsm run` | the same | `gsm_cases()` |
| `gdd-static.jsonl` | `gdd static 801200000 150 50` | `sharedCandidatePrefix`, `densityDisconnect` (`Genesis/Governor.hs`) | drawn by `prop_densityDisconnectStatic`'s generator |
| `gdd-run.jsonl` | `gdd run` | the same | `gdd_cases()` |
| `outbound-state.jsonl` | `outbound-state` | `readAssociationMode`, `outboundConnectionsState` (cardano-diffusion `Governor/Types.hs`) | `outbound_cases()` |
| `fetch-genesis.jsonl` | `fetch-genesis` | `fetchDecisionsGenesisM` (`BlockFetch/Decision/Genesis.hs`) in IOSim | `fetch_genesis_cases()` |
| `peer-sim-keys.jsonl` | `peer-sim list` | the Genesis `TestSuite`'s keys | |
| `peer-sim_KK.jsonl` | `peer-sim run KK SEED 10` | the scenario's `ConformanceTest` through `runGenesisTest` | drawn by the scenario's generator |
| `csj-governor.jsonl` | `csj-governor` | the ChainSync jumping hooks (`mkJumping`, `registerClient`, `unregisterClient`, `rotateDynamo`, `MiniProtocol/ChainSync/Client/Jumping.hs`) over `newChainSyncClientHandleCollection` in IOSim, driven at the hook level, each call in the client's transaction shape | `csj_governor_cases()` (`vibe.tools.oracle.csj_governor_cases`) |

For the families with inputs (`run`, `config`, `outbound-state`,
`fetch-genesis`, `csj-governor`), a line is `{"case": <input>, "haskell": <answer>}`. For the
families the exporter draws (`*-gen`, `gdd-static`, `peer-sim_*`), a line is
the exporter's own record, inputs included.

## JSON forms

| Value | Form |
| --- | --- |
| `Rational` | `[numerator, denominator]` in Haskell's normal form |
| `DiffTime`, `NominalDiffTime`, monotonic `Time` | integer picoseconds (a `Time` counts from the start of the simulation) |
| TestBlock | `{"hash": [fork numbers, oldest first], "slot": n, "valid": bool}`; the block number is the path's length |
| point | `"origin"` or `{"slot", "hash"}` |
| anchor | `"genesis"` or `{"slot", "hash", "block_no"}` |
| fragment | `{"anchor": anchor, "blocks": [block, ...]}`, oldest first |
| peer | Haskell's `show` (`Amara`, `HonestPeer 1`, `AdversarialPeer 2`) or the input's own name |
| constructor | Haskell's `show` of the value (`PreSyncing`, `ModelCaughtUp (Time 3s)`, `Unrestricted`) |

`csj-governor` writes blocks, points and fragments in its own forms (hex
hashes, below); the forms above are the other families'.

## Fields per family

**config.** `case`: `{"id", "config": <top level of a flat config file>}`.
`haskell`: `{"id", "consensus_mode", "flags": null | {enable_csj,
enable_loe_and_gdd, enable_lop, block_fetch_grace_period, bucket_capacity,
bucket_rate, csj_jump_size, gdd_rate_limit}, "genesis_config":
{block_fetch_grace_period, lop: null | {capacity, rate}, csj: null |
{jump_size}, loe_and_gdd: null | {gdd_rate_limit}, historicity_cutoff: null |
ps, show}}`, or `{"id", "error"}` when the parser rejects the file. `flags` is
null in Praos mode (POM.hs:957-963).

**leaky-bucket.** `case`/record: `{"id", "config": {capacity, rate,
throw_on_empty}, "actions": [{"tag": "Wait", "delay"} | {"tag": "Fill",
"tokens"} | {"tag": "SetPaused", "paused"} | {"tag": "SetConfigWait",
"config", "delay"}]}`. Answer: `steps` (after each action, the run of the
actions so far: `{"state": {level, time, paused, generation}}` or
`{"exception": "EmptyBucket"}`), `final`, `on_empty` (every time the
`onEmpty` action fired), `model` (`modelActions`) and `model_agrees`
(`prop_random`'s comparison). `steps` and `final` come from `prop_random`'s
own runs (the test's `mkConfig` and `applyActions`); `on_empty` comes from
one more run whose `onEmpty` first records the clock, so that its extra
transaction never decides a recorded state.

**gsm.** `case`/record: `{"id", "upstream_peer_bound": null | peer,
"initial_judgement": "TooOld" | "YoungEnough", "haa_satisfied": [[peer, ...],
...], "actions": [{"tag": "Disconnect" | "StartIdling", "peer"} | {"tag":
"ExtendSelection", "slots"} | {"tag": "ModifyCandidate" | "NewCandidate",
"peer", "blocks"} | {"tag": "ReadGsmState" | "ReadMarker"} | {"tag":
"TimePasses", "tenths"}]}`. `haa_satisfied` lists the peer sets for which the
Honest Availability Assumption holds. Answer: `initial_model`, `steps`
(`action`, `result`, `sut_gsm_state`, `sut_marker`, `clock`, `model`),
`precondition_failed_at` (null, or the index of the first action whose
precondition fails; the run stops there), `final_sut_gsm_state`,
`final_model`, `gsm_died` (null or the exception) and `events` (`[time,
show of the event]`, the GSM's `TraceGsmEvent`s and the test's
begin/end markers). The answer also echoes the inputs `upstream_peer_bound`,
`initial_judgement` and `haa_satisfied` (the last in the exporter's
`allPeerSets` order, not the input's). A `gsm-gen` record is that answer with
`id`: it has no `actions` key, and the drawn actions are the `steps`'
`action`s (no drawn run stops at a precondition).

**gdd.** `case`: `{"id", "k", "genesis_window", "cur_chain": fragment,
"candidates": [{"peer", "fragment"}], "states": [{"peer", "latest_slot": null
| "origin" | slot, "idling"}]}` (a peer without a state has sent no header).
Answer: `loe_fragment`, `suffixes`, `disconnect` (the losing peers, in
Haskell's order) and `density_bounds` (`{peer, bounds:
{clipped_fragment, offers_more_than_k, lower_bound, upper_bound,
has_block_after, latest_slot, idling}}`). Fragments carry each header's
`rel_time` (picoseconds; `densityDisconnect` does not read it).
A `gdd-static` record has the case keys except `states` plus the answer
and `property_holds`: the exporter builds each candidate's state as
`prop_densityDisconnectStatic`'s `mkState` does (`DensityDisconnect.hs:234-240` at the pin:
latest slot the suffix's head slot, not idling), so it writes none.

**outbound-state.** `case`: `{"id", "use_ledger_peers", "peer_sharing",
"bootstrap_peers": null | n, "consensus_mode", "min_big_ledger_peers",
"local_roots": [{hot, warm, peers: [{addr, trustable}]}], "established",
"active_big_ledger", "established_bootstrap", "active_bootstrap"}`. Answer:
`association_mode`, `outbound_state`, `trustable_local_roots`,
`local_roots_kept` (after `fromGroups`' structure invariant).

**fetch-genesis.** `case`: the fetch-decision vectors' case form
(`tests/conformance/vectors/network/fetch-decision/`, M7.7.10: `blocks` rows,
`current`, `fetched`, `fetched_max_slot`, `peers`, `policy`) plus
`policy.grace_period` (ps), `now` (ps), `starvation` (`"ongoing"` or
`{"ended_at": ps}`) and `peers_order` (`{current: null | peer, all: [peer],
start: ps}`). It has no `mode` (the Genesis decision has none) and its
`comparison` is always `"praos"`: the exporter runs the node's Praos chain
comparison. Answer: `decisions` (`{peer, decision}` in the order the
function returns them; a decision is `{"decline", "args"}` or
`{"fragments"}`), `peers_order_written`, `demoted_dynamos`, `trace`.

**peer-sim.** `peer-sim-keys.jsonl`: `{"key", "name", "test_count",
"max_size"}` per scenario. `peer-sim_KK.jsonl`: `{"key", "name", "case",
"seed", "size", "genesis_test": {k, genesis_window, lop, csj_jump_size,
slot_length, block_tree, schedule, ...}, "selected_chain", "tip_block",
"discarded": false, "peer_results": [{peer, exception: null | {constructor,
show}}], "only_expected_exceptions", "verdict", "property_holds", "events",
"trace_sha256"}`. `verdict` is QuickCheck's on the one case: `holds`,
`discarded` (the property's `==>` failed, as in `Uniform.hs:119`; not a
failure) or `fails`; `property_holds` is `verdict == "holds"`. A draw the
scenario's generator discards (QuickCheck's `discard`, as in
`LongRangeAttack.hs:73-82` and `DensityDisconnect.hs:571-578`) is the line
`{"key", "name", "case", "seed", "size", "discarded": true}` and nothing
else. `name` is the tasty path, top-level group first.
`events` is the exporter's summary of the `StateView`'s `svTrace`: the CSJ
events (`{"event": "Csj", "peer", "csj": show of the TraceEventCsj}`) and the
chain-sync and block-fetch client terminations (`{"event":
"ChainSyncClientTermination" | "BlockFetchClientTermination", "peer",
"reason"}`). The exporter would also summarise the GDD disconnections, the
dynamo rotations and each scheduler tick's CSJ roles, but those never reach
`svTrace`: only the node's connection threads trace into it
(`PeerSimulator/Run.hs:530-536` at the pin), while the GDD watcher and the
BlockFetch logic trace to `lrTracer` (:484-505) and the scheduler to the
test's own tracer (:646-669). So the frozen records have no
`GDDDisconnected`, `RotatedDynamo` or `NewTick` events and no per-tick CSJ
roles; the full trace is kept only as `trace_sha256`. `constructor` is one of `EmptyBucket`,
`DensityTooLow`, `CandidateTooSparse`, `ExceededTimeLimit`, `AsyncCancelled`
(the exceptions the test accepts) or `unexpected`.

**csj-governor.** `case`: `{"id", "jump_size", "blocks": [[hash, slot,
block_no], ...], "ops": [op, ...]}`. A hash is hex: the TestHash path's fork
numbers, oldest first, as 8 big-endian bytes each; `block_no` is the path's
length (`Test/Util/TestBlock.hs:218-233`). A fragment is `{"anchor": null |
[slot, hash, block_no], "blocks": [hash, ...]}`, a point `null`
(`GenesisPoint`) or `[slot, hash]`, a slot `null` (`Origin`) or an int. An op
is one call into `Jumping.hs`: `{"op": "register", "peer", "gsm":
"PreSyncing" | "Syncing" | "CaughtUp"}`, `{"op": "unregister", "peer"}`,
`{"op": "set_candidate", "peer", "fragment"}`, `{"op": "next_instruction",
"peer"}`, `{"op": "roll_forward", "peer", "point"}`, `{"op":
"roll_backward", "peer", "slot"}`, `{"op": "await_reply", "peer"}`, `{"op":
"jump_result", "peer", "accepted", "kind": "JumpTo" | "JumpToGoodPoint",
"fragment"}` or `{"op": "rotate_dynamo", "peer"}`. A peer is the input's own
name. The exporter (`GenesisTraces/Csj.hs`) runs a case in one IOSim run
with one handle collection and drives `Jumping.hs` at its hook level: each op
is one invocation of one entry point or hook, in the transaction shape the
ChainSync client gives it. `register` is `acquireContext`'s transaction
(`Client.hs:441-457`: `makeContext`, `registerClient`), then its event is
traced and the hooks are made with `mkJumping`. `unregister` is
`releaseContext` (:459-461). `set_candidate` is `jgUpdateJumpInfo`, the
candidate and `csLatestSlot` in one transaction (:1153-1156); its jump info
has the fragment as `jTheirFragment` (`Jumping.hs` reads nothing else of
it). `next_instruction` is `jgNextInstruction` under `timeout 1`: a jumper
with no jump takes the read-only `Left` path (`Jumping.hs:446-448`), traces
`BlockedOnJump` and blocks; the timeout aborts the retrying transaction, so
the call commits nothing and the result is `null`. The other ops are the
`jgOnRollForward`, `jgOnRollBackward`, `jgOnAwaitReply` and
`jgProcessJumpResult` hooks and `rotateDynamo`. Some sequences are not ones
the client makes (hooks on a peer whose `jgNextInstruction` is still
blocked; `JumpTo` and `JumpToGoodPoint` results sent to a dynamo or a
disengaged peer), but every answer is `Jumping.hs`'s own from the state the
earlier calls left. The exporter fails on a case whose blocks are not a
TestBlock tree with rising slots, whose fragments do not chain or whose ops
name an unregistered peer. `haskell`: `{"id", "steps"}`, one step per op:
`{"result": instruction | null, "trace": [event, ...], "seq": [peer, ...],
"states": {peer: state}, "next_jumps": {peer: jump | null}, "jump_infos":
{peer: jump | null}, "candidates": {peer: fragment}, "latest_slots": {peer:
null | "origin" | slot}}`. `seq` is the handle sequence's order. A `jump` is
a jump info's whole `jTheirFragment` in the fragment form above (anchor and
every block: `Jumping.hs` reads whole fragments, :688-710, :1001,
:1006-1010); it is never `null`, so `null` in a `Maybe` slot is always
`Nothing`, also beside a jump info whose fragment is empty and anchored at
genesis (case 16). `next_jumps` has the jumpers only; `latest_slots` is
`csLatestSlot` (`null` is `SNothing`). An instruction is `"RunNormally"`,
`"Restart"`, `{"JumpTo": jump}` or `{"JumpToGoodPoint": jump}`. An event is
`"BlockedOnJump"`, `"InitializedAsDynamo"`, `{"BecomingObjector": peer |
null}`, `{"NoLongerDynamo": [peer | null, reason]}`, `{"NoLongerObjector":
[peer | null, reason]}`, `{"SentJumpInstruction": point}` or
`{"RotatedDynamo": [old, new]}`, a reason being `show`
(`BecauseCsjDisengage`, `BecauseCsjDisconnect`). A state is `{"tag":
"Dynamo", "init": "Started" | {"Starting": jump}, "last_jump_slot": slot}`,
`{"tag": "Objector", "init": "Starting" | "Started", "good": jump, "bad":
point}`, `{"tag": "Disengaged", "init": "Disengaging" | "DisengagedDone"}`
or `{"tag": "Jumper", "state": {"tag": "Happy", "init": "FreshJumper" |
"StartedJumper", "last": jump | null} | {"tag": "LookingForIntersection",
"good": jump, "bad": jump} | {"tag": "FoundIntersection", "init", "good":
jump, "bad": point}}`. The scripts avoid `Jumping.hs`'s `error` calls;
`csj_governor_cases.COVERAGE` lists the cases that reach each branch of
`Jumping.hs`, and the replay test checks it.

## The lane replays

Each Genesis library lane replays its families row by row through its own
library code (frozen 2026-12-30, M7.0.16; the wave-1 replays first read their
own paths, and the freezing PR pointed each one here). Every row is compared
on every computed answer field.

| Lane | Replay | Family here | Rows | Result |
| --- | --- | --- | --- | --- |
| M7.3.19a config | `tests/conformance/genesis/test_genesis_config_vectors.py` | `config` | 41 | agree on every field; the 8 refusal texts differ (aeson's messages are not ported): one strict xfail per refused row, owned by `m7.2.10c-aeson-error-texts` |
| M7.3.19b GSM | `tests/conformance/genesis/test_gsm_vectors.py` | `gsm-run`, `gsm-gen` | 7 + 300 | agree (2239 steps, 5779 events) |
| M7.3.20a GDD | `tests/conformance/consensus/test_gdd_vectors.py` | `gdd-run`, `gdd-static` | 15 + 150 | agree |
| M7.7.14a leaky bucket | `tests/conformance/consensus/test_leaky_bucket_vectors.py` | `leaky-bucket-run`, `leaky-bucket-gen` | 15 + 200 | agree |
| M7.7.16a Genesis fetch decision | `tests/conformance/network/test_fetch_decision_genesis_vectors.py` | `fetch-genesis` | 200 | agree |
| M7.7.17a trusted-state rule | `tests/conformance/genesis/test_outbound_connections_state_vectors.py` | `outbound-state` | 1200 | agree (`local_roots_kept` is compared as the input groups, which `fromGroups` leaves unchanged on every row; the test asserts it) |
| M7.7.15a CSJ governor | `tests/conformance/network/test_csj_governor_vectors.py` | `csj-governor` | 17 | agree (frozen from the M7.0.16c build `11.2.4-m7016c`): the replay runs every script through `chainsync_jumping` with `mk_jumping`'s hooks and compares every step; no script reaches `Jumping.hs`'s `error` calls, and the scripts reach every branch `COVERAGE` lists. `peer-sim` carries the CSJ events (not the roles) for the whole-client checks of M7.7.15b; the same file checks that each of its 1396 CSJ events is a `chainsync_jumping` event and is written back as Haskell's `show` |
| M7.6.10 LoE in ChainSel | `tests/conformance/differential/chainsel/test_chainsel_loe_differential.py` | none: `../chaindb/loe-scenarios.jsonl` | 1520 | agree: T3 is M7.0.16c (VNODE-807), not this image. The ledger oracle's e8 image gives its ChainDB session an LoE mode (`chaindb_open` with `loe`: a `cdbsLoE` TVar, `openDBInternal` without background threads and a forked runner) and the ops `chaindb_set_loe`, `chaindb_trigger_reprocess` and `chaindb_restart` (copy to the ImmutableDB, then close and reopen; `chaindb_reopen` does not copy); `vibe.tools.oracle.chaindb_loe_vectors --freeze` froze the file with the amd64 e8 pin (there is no arm64 e8 pin), and vibe's sink gives Haskell's tip, invalid set and LoE debug events after every operation. Coverage gaps: VNODE-812 (M7.0.16d) |

`peer-sim` (210 records, all `holds`) is checked by the consumer only: its
keys, seeds, sizes, verdicts and event kinds. Its whole-node comparison is
T7 (M7.7.15b and later).
