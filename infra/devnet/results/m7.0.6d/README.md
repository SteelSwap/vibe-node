# M7.0.6d stall-rate soak (Plane VNODE-809)

How often the Haskell-only devnet halts for good, measured on the `conway`
profile and on the candidate P2 (k = 10, f = 0.1), and the halt rule checked
by pausing both producers. Every run went through `infra/devnet/devnet-run`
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
kept logs of two earlier halts. The compact event files and the per-segment
records stay in the run's private log directory. Nothing here names the host,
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

## Not done here

The VNODE-806 baseline re-measure on `conway-k10` is a separate follow-up of
the ops lane.
