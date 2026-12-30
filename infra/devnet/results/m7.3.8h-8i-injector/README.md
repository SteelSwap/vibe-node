# Injector header and live cases: Haskell's answers, and vibe at M7.7.13's head (M7.3.8h, M7.3.8i)

The five cases M7.3.8h (VNODE-804) and M7.3.8i (VNODE-805) add to the
injector (`infra/devnet/README.md`, "Prepared-chain injector"), each run
against a fresh Haskell 11.2.4 victim and then a fresh vibe-node victim on
the first devnet host, on 2026-12-30. All four runs are
`vibe-node/haskell-oracle:11.2.4`
(`sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38`)
for Haskell.

| Directory | Battery | Injector commit | vibe victim | Judged | Result |
|---|---|---|---|---|---|
| `record-header` | `injector-m738h.toml` | `cc8f532c` | built from that commit (main's receive path) | default | 3 expected-pending |
| `record-live` | `injector-live.toml` | `d2905dd1` | built from that commit (main's receive path) | default | 2 expected-pending |
| `m7713-header` | `injector-m738h.toml` | `6655b409` | M7.7.13's head `73bc1465` (`sha256:7ea95b98f171`) | `--landed M7.7.13 --after-c2` | **3 pass** |
| `m7713-live` | `injector-live.toml` | `6655b409` | M7.7.13's head `73bc1465` (`sha256:7ea95b98f171`) | `--landed M7.7.13 --after-c2` | **2 pass** |

Every case is pending M7.7.13 (VNODE-574, the ChainSync client's checks), so
on main's receive path vibe's answer is expected-pending, and with M7.7.13
landed it is judged. The `m7713-*` runs used vibe's image at `73bc1465`
through `VIBE_DEVNET_IMAGE_TAG` (no build), the M7.7.13 pre-check, with the
injector and judge from the merge of M7.3.8h into M7.3.8i. Each
`summary.json` and `marks.json` here is the judge
(`vibe.tools.devnet.injector judge`) of this PR's head over the recorded
`result.json` files, so a dropped connection is compared on every case and
`aligned_valid_flags_dup`'s needle equivalence applies (neither changes these
five verdicts). `runs.json` lists each run's project, commits, images, judge
arguments and counts; `cases/<victim>/<case>.json` is each victim's
`result.json`.

## Haskell 11.2.4's answers

| Case | What is served | Haskell (both runs agree) |
|---|---|---|
| `kes_sig_bitflip` | block 5 with one bit of its full-length KES signature flipped | `InvalidKesSignatureOCERT`; the connection is dropped; the tip stays at block 4 |
| `leader_value_too_big` | a correct header and VRF proof by a kept pool for a slot it does not lead | `VRFLeaderValueTooBig`; dropped; tip at block 4 |
| `known_invalid_header` | block 5 that BBODY rejects (`WrongBlockBodySizeBBODY`), then a header on top of it | `InvalidBlock` (ChainSync's known-invalid check); dropped; tip at block 4 |
| `far_future_header` | a header 120 s ahead of the wall clock, on a chain forged at the step's start | `FarFutureHeaderException`; dropped; the tip is the target's parent |
| `near_future_header` | a header 1 s ahead, inside the 2 s clock skew | waits for the slot, then adopts it: fetched 4 ms after the onset, no rejection |

## vibe at M7.7.13's head

vibe gives Haskell's verdict, rejection class, connection outcome and tip on
all five (`m7713-*`, 5 pass). On the far-future header it raises
`FarFutureHeaderException`, drops the peer and stays on the parent. On the
near-future header it waits for the onset (fetched 11 ms after it) and adopts
it. On main's receive path (`record-*`), vibe has no ChainSync header
checks. It fetches the three header-case blocks, rejects each in ChainDB
(`ExtValidationErrorHeader` or `ExtValidationErrorLedger`) and stays at
block 4, but keeps the peer Haskell drops. It adopts the far-future header and
fetches the near-future one about 1 s before its slot. That is M7.7.13's gap,
which those runs record as expected-pending.

## Reproduce

```
infra/devnet/devnet-run --purpose "M7.3.8h injector" --duration 1h --exclusive \
    -- env COMPOSE_PROFILES=vibe infra/devnet/scripts/battery.sh infra/devnet/batteries/injector-m738h.toml
infra/devnet/devnet-run --purpose "M7.3.8i injector" --duration 1h --exclusive \
    -- env COMPOSE_PROFILES=vibe infra/devnet/scripts/battery.sh infra/devnet/batteries/injector-live.toml
```

For a judged run against a vibe commit, set `INJECTOR_LANDED=M7.7.13
INJECTOR_AFTER_C2=1`, or use `infra/devnet/batteries/injector-m7713.toml`
(M7.7.13's acceptance: every frozen case but `rs_block_size`, then the live
cases).
