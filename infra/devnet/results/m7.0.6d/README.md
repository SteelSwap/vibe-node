# M7.0.6d stall-rate soak (Plane VNODE-809)

How often the Haskell-only devnet halts for good, measured on the `conway`
profile and on the candidate P2 (k = 10, f = 0.1), and the halt rule checked
by pausing both producers. Every soak run went through `infra/devnet/devnet-run`
on the devnet host at commit `d48239d3` (branch
`m7.0.6d-devnet-stall-rate`), driven by `scripts/stall_soak.sh`
(`vibe.tools.devnet.stall`), 2026-12-30. Only `haskell-node-1` and
`haskell-node-2` ran (pools 1 and 2, a third of the stake each; pool 3
offline, as in every battery). The Haskell image is the pinned toolbox,
`vibe-node/haskell-oracle:11.2.4`,
`sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38`.
The P2 holds ran before the named profile existed, as `--profile conway`
with `DEVNET_INIT_ARGS='--security-param 10 --active-slots-coeff 0.1'`;
`conway-k10` generates the same environment (the test
`test_p2_is_the_measured_candidate`, `packages/vibe-tools/tests/devnet/test_init_env_profiles.py`).

The files are the driver's combined summaries (`summary.json` of each hold,
merged per profile): `conway-combined.json`, `p2-combined.json`,
`pause-combined.json`, and `step0-kept-logs.json`, the same analysis over the
kept logs of two earlier halts. The P2 smoke at the reviewed head adds
`p2-smoke-summary.json` and `conway-start-summary.json` (its section
below). The compact event files and the per-segment records stay in the run's private log directory. Nothing here names the host,
a path or an address.

## The halt rule, at the pins

A Shelley-based ledger forecasts its view from its tip slot t up to slot
t + L, L = 3k/f, the stability window (`ledgerViewForecastAt`,
ouroboros-consensus-cardano `Shelley/Ledger/SupportsProtocol.hs:100-127`:
`maxFor = addSlots swindow (succWithOrigin at)` is an exclusive bound). For a
later slot the forge loop gets `OutsideForecastRange`, traces
`TraceNoLedgerView` and skips the slot (`getLedgerView`,
ouroboros-consensus-diffusion `NodeKernel/Forge.hs:327-356`). So if no
producer leads a slot in (t, t + L], nobody can ever forge again: the chain
halts. With two producers of relative stake 1/3, a slot has a leader with
probability p = 1 - (1 - f)^(2/3) (φ per producer, `checkLeaderNatValue`'s
1 - (1 - f)^σ), and the halt rate is about p·(1 - p)^L per slot.

## Results

| | `conway` (k = 5, f = 0.05) | P2 `conway-k10` (k = 10, f = 0.1) |
|---|---|---|
| L = 3k/f, 4k/f, epoch | 300, 400, 500 slots (50 s) | 300, 400, 500 slots (50 s) |
| holds, devnet hours | 2, 5.66 h | 2, 5.66 h |
| blocks (orphans) | 7,034 (61) | 13,958 (263) |
| leader slot probability p, model | 0.03362 | 0.06783 |
| p measured (95 % interval) | 0.03452 (0.03374 to 0.03532) | 0.06851 (0.06742 to 0.06961) |
| (1 - p)^L | 3.5e-5 | 7.1e-10 |
| halt rate, model | 4.2e-2 / h (one per 24 h) | 1.7e-6 / h (one per 66 years) |
| halt rate from the measured p (95 %) | 3.29e-2 / h (2.62e-2 to 4.10e-2) | 1.40e-6 / h (9.95e-7 to 1.95e-6) |
| halts seen (exact Poisson 95 %) | 0 (0 to 0.65 / h) | 0 (0 to 0.65 / h) |
| leader gaps of 100+ slots, seen vs model at measured p | 207 vs 209.6 | 13 vs 11.6 |
| leader gaps of 200+ slots | 7 vs 6.2 | 0 vs 0.01 |
| leader gaps of 250+ slots | 2 vs 1.1 | 0 vs 0.0003 |
| slots no producer checked | 0 | 0 |

Each producer checked every slot (`StartLeadershipCheck` coverage 1.0), so
no gap came from a starved node, and each producer's measured φ agrees with
the model (`conway` 0.01764 and 0.01718 against 0.01695; P2 0.03462 and
0.03517 against 0.03451). The gap counts follow the model at every length on
both profiles. Five and a half hours cannot show the `conway` halt rate
itself (one in 24 h), so the rate is the one fitted from the measured p,
which the observed gaps confirm out to 250 slots. P2 keeps the horizon at
300 slots and the epoch at 50 s, and moves the halt rate down by a factor of
about 24,000. Its costs: twice the blocks, more orphans (two leaders in one
slot or in adjacent slots are more frequent at f = 0.1), and another
ImmutableDB chunk size (Byron's 10k slots: 100 instead of 50).

## The pause check (`conway`)

`STALL_ARGS='--pause 150,150,150,320,320,320'`: six fresh devnets; on each,
both producers are `docker pause`d right after a shared block at slot t and
unpaused at t + D. D = 150 (≤ L) recovered all three times; D = 320 (> L)
halted all three times, with the tips equal and frozen. In each halt both
producers traced `NoLedgerView` once per slot from the unpause slot up to the
HFC horizon B (the first epoch boundary after t + L), 68, 440 and 79 lines,
then `CurrentSlotUnknown` every 60 s.

## Two earlier halts (kept logs, `step0-kept-logs.json`)

The same analysis over the kept compose logs of two past `conway` runs:
M7.0.7b's first attempt (2026-12-28, tip slot 8745, block 262) and the
block-268 halt of 2026-12-30 (tip slot 8618). Both are the rule above: the
producers' tips equal, 300 checks each in (t, t + L] and no leader among them,
and `NoLedgerView` from t + L + 1 to B - 1 on both producers, 454 and 81
lines, exactly the predicted maximum. The M7.0.7 partition run of 2026-12-23
shows the per-side form: each side halted on its own chain.

## P2 smoke at the reviewed head (2026-12-31)

Three runs through `infra/devnet/devnet-run` at commit `10288666`, the
reviewed head of this branch, on the first devnet host, one after the other.
No image was pulled or built from the network: the only build was
`devnet-init`, whose package layer came from the cache and whose script layer
took this commit's `init_env.py`. The Haskell image is the pinned toolbox
above. The driver's summaries are `p2-smoke-summary.json` and
`conway-start-summary.json`, copied as written.

**P2, 30 minutes.** `--profile conway-k10`, `stall_soak.sh` with
`SOAK_SECONDS=1800 STALL_ARGS=--keep-raw`. As in the soak, only
`haskell-node-1` and `haskell-node-2` ran, both forging.

- **Genesis.** `devnet.json` reads `profile` `conway-k10`, `security_param`
  10, `byron_security_param` 10, `active_slots_coeff` 0.1, `epoch_length`
  500, `slot_length` 0.1. The generated files agree: Shelley `securityParam`
  10, `activeSlotsCoeff` 0.1, `epochLength` 500, `slotLength` 0.1; Byron
  `protocolConsts.k` 10.
- **The nodes' own startup traces.** Each node's `Node configuration:` line
  (`Cardano/Node/Run.hs:206`) names the hashes it checked the genesis files
  against. Both nodes logged the same values:
  - `npcByronGenesisFileHash` `6296286efe66c669a81bcb0770938283190ebe3c1d456b12e1a3ef8fda75d2c0`
  - `npcShelleyGenesisFileHash` `fd58da44db948d0990177f84ea23c1684d946a5e7f7fb8fb73d41975be3c831e`
  - `npcAlonzoGenesisFileHash` `d9cb5f26ffb1f9d9cd16bb2921bb959ac405ded4dd338f11b21032378531a5bc`
  - `npcConwayGenesisFileHash` `03226748f837129026795bd1161dad415a04eab8e603f6a0af17b618eeb18c4f`

  The Shelley, Alonzo and Conway values equal Blake2b-256 of the files'
  bytes. The Byron value is not the hash of the file's bytes, which is right:
  that hash is taken over the canonical JSON rendering. Both nodes started
  and forged, so they accepted all four hashes; a mismatch stops the node.
- **k from the node itself.** Each node's
  `ChainDB.LedgerEvent.Snapshot.ImplausibleSnapshotPolicy` trace
  (`ConfiguredSnapshotPolicy`) reads `"securityParam":10` and
  `"slotLengthSeconds":0.1`.
- **ImmutableDB chunk size.** At tip slot 3056 the ImmutableDB held 30 chunk
  files (`00000` to `00029`). That is the 100-slot chunk (10k) that k = 10
  implies.
- **Forging.** The run lasted 1,785.7 s, 17,859 slots. Both producers
  checked every slot (`StartLeadershipCheck` coverage 1.0, 17,859 checks each),
  and each check started a median 1 ms after its slot began (12 ms at most).
  - The two nodes forged 652 and 583 blocks.
  - The chain had 1,214 blocks (tip block 1213 at slot 17853) and 21 orphans.
  - The leader slot rate was **p = 0.06798** (95 % 0.06438 to 0.07176),
    against the model's 0.06783.
  - φ per node was 0.03651 and 0.03264, against the model's 0.03451.
  - Leader gaps of 50 or more slots: 26, against 36.1 predicted (the 95 %
    interval of the count is 17.0 to 38.1). No gap reached 100 slots; the
    longest was 86.
- **Epochs.** Both nodes' leadership checks reached a slot that is a multiple
  of 500 for 36 epochs, 0 to 35. On each node the time from one such slot to
  the next was 49.996 s at least, 50.000 s on average and 50.001 s at most.
  `cardano-cli query tip` reported each new epoch at `slot div 500`: epoch 2
  at slot 1000, epoch 6 at slot 3004.
- **Trouble.** No halt and no stall. Neither node traced `NoLedgerView` or
  `CurrentSlotUnknown`. No trace had severity Error or above. The two
  connection-reset lines on node 1 came at the segment's end, when the driver
  stopped node 2.

**`conway` start check, 5 minutes.** `--profile conway`, the same driver
with `SOAK_SECONDS=300`. This checks that `conway` still starts as before.

- `devnet.json` reads `security_param` 5, `byron_security_param` 5,
  `active_slots_coeff` 0.05. Shelley `securityParam` is 5 and Byron
  `protocolConsts.k` is 5.
- Both nodes traced `"securityParam":5`. The ImmutableDB held 12 chunk files
  at tip slot 700, the 50-slot chunk.
- The run covered 2,888 slots, with coverage 1.0 on both producers. The chain
  had 97 blocks (tip block 96 at slot 2857) and 0 orphans.
- p = 0.03359 (95 % 0.02761 to 0.04080), against the model's 0.03362.
- No `NoLedgerView` and no `CurrentSlotUnknown`.

**Smoke battery on `conway`.** `infra/devnet/batteries/smoke.toml`, run in
the short slot. The long slot would have built the vibe-node image, and this
smoke had to run without network builds. So `vibe-follows` was void
("building vibe-relay needs the long slot"), and this run does not cover that
step. Every other step had the outcome the manifest asks for:

- pass: `chain-at-20`, `tip-node-1`, `tip-node-2`, `start-tipmon`,
  `tip-beside-start`, `fresh-node-2`, `agree-after-wipe` (one tip at block 30
  or later), `stop-node-2` and `tip-node-1-after`;
- void: `restart-tipmon` and `wants-f-one` ("env mismatch: f wants 1, /env
  has 0.05"), and `tip-node-2-after` (voided by `stop-node-2`);
- fail: `deliberate-fail`.

The battery's exit was 1, from the deliberate fail.

## Not done here

The VNODE-806 baseline re-measure on `conway-k10` is a separate follow-up of
the ops lane.
