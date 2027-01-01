# Injector acceptance of M7.7.13: every case against Haskell, vibe at main (VNODE-574)

M7.7.13's devnet acceptance: the chain-sync client's header and timing
checks, judged on the injector (`infra/devnet/README.md`, "Prepared-chain
injector") with nothing excused. One battery,
`batteries/injector-m7713.toml`, ran on the first devnet host on 2027-01-01
from a clean tree at main `7a31ed759e3c`, after #360 (M7.7.13), #359 and #362
had merged. Each case runs against a fresh Haskell 11.2.4 victim and then a
fresh vibe-node victim, each in its own one-off container with no network.

| Directory | Step | Cases | Judged | Result |
|---|---|---|---|---|
| `header` | `injector-m7713` | every case of `tests/conformance/vectors/injector/cases.json` (39) | `--landed M7.7.13 --after-c2` | **39 pass** |
| `live` | `injector-m7713-live` | `far_future_header`, `near_future_header` (M7.3.8i) | `--landed M7.7.13 --after-c2` | **2 pass** |

Both steps: 0 tip-only, 0 expected-before-C2, 0 expected-pending, 0 void,
0 fail, which is the battery's acceptance bar. With M7.7.13 landed and the
C2 excuse off, a case passes only when vibe's verdict, tip, rejection class
(the constructors each victim's log names) and connection outcome (kept or
dropped) are Haskell's.

## Images

| Role | Image | ID |
|---|---|---|
| vibe victim | `vibe-devnet-vibe-node`, built from `7a31ed759e3c` by the battery | `sha256:bd5d4b5d55f66dde9bbb14378f1abb681e10afa6d2366eff84def02329ded769` |
| Haskell victim and oracle | `vibe-node/haskell-oracle:11.2.4` (pinned) | `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38` |
| toolbox (injector, chain tools) | `vibe-devnet-init:11.2.4`, built from `7a31ed759e3c` | `sha256:8d32a661825c9345da9778652f0b967a9ee31d845fa79b5511513bbc6886b436` |

This toolbox build's `cardano-node` tree is byte-identical to the earlier
pinned toolbox `a7d8d3ec3bde`'s (all 44 files under `/opt/cardano-node`), so
the injector served the same Haskell binaries as the earlier injector
records. Each step's `images.json` is the run's own record.

## What each victim did

Both victims agree on every case. Haskell's answer is the expected one in
`cases.json`, and vibe gives the same verdict, tip, connection outcome and
constructor:

| Cases | Both victims |
|---|---|
| `control`, `rs_pv_minor`, `rs_ocert_n1`, `dup_rollback_reserve` | adopt block 5, keep the peer |
| `fork_switch_depth3`, `tie_vrf_switch_lower`, `tie_same_slot_higher_issue_no` | switch to the served fork, keep the peer |
| `fork_shorter_depth3`, `tie_vrf_keep_lower`, `tie_same_slot_lower_issue_no`, `tie_outside_window_keep_first`, `tie_outside_window_keep_first_rev` | keep their chain, keep the peer |
| `dup_header_repeat` | `UnexpectedBlockNo` on the repeated header; the peer is kept; tip at block 5 |
| `fork_beyond_k` | `NoMoreIntersection`; the peer is kept; tip at block 7 |
| `rs_block_no`, `rs_slot_parent`, `rs_prev_hash` | `UnexpectedBlockNo`, `UnexpectedSlotNo`, `UnexpectedPrevHash`; dropped; tip at block 4 |
| `rs_block_size`, `rs_header_size` | `BlockSizeTooLarge`, `HeaderSizeTooLarge` (the Praos envelope checks, before any fetch); dropped |
| `kes_sig_bitflip`, `rs_ocert_unsigned`, `rs_ocert_period`, `rs_ocert_n2`, `ocert_counter_minus1`, `rs_issuer_unregistered` | `InvalidKesSignatureOCERT`, `InvalidSignatureOCERT`, `KESBeforeStartOCERT`, `CounterOverIncrementedOCERT`, `CounterTooSmallOCERT`, `NoCounterForKeyHashOCERT`; dropped |
| `leader_value_too_big`, `rs_slot_stale_vrf`, `rs_vrf_output_foreign`, `rs_vrf_key_unregistered`, `rs_vrf_vk_other` | `VRFLeaderValueTooBig`, `VRFKeyBadProof` (two), `VRFKeyWrongVRFKey` (two); dropped |
| `known_invalid_header` | `InvalidBlock` over `WrongBlockBodySizeBBODY` (the known-invalid check); dropped |
| `wrong_era_header` | `HardForkEnvelopeErrWrongEra`; dropped |
| `body_swap`, `rs_body_hash`, `wrong_era_block` | `BlockFetchProtocolFailureInvalidBody`; dropped |
| `kes_sig_truncated`, `aligned_valid_flags_dup` | decode failures (`DeserialiseFailure`; GHC's `replicate` text, which vibe's `alignedValidFlags: Seq.replicate` stands for, as `NEEDLE_EQUIVALENTS` records); dropped |
| `foreign_tx_ledger`, `rs_body_size` | `LedgersFailure`, `WrongBlockBodySizeBBODY`; the peer is kept; tip at block 4 |
| `far_future_header` | `FarFutureHeaderException`; dropped; the tip is the target's parent |
| `near_future_header` | waits for the slot, then adopts it; the peer is kept |

The two live cases replay a chain Haskell forges when the step starts, and
each victim's run picks its own target block from the wall clock, so the two
victims end on different block numbers. Each is judged against its own
target.

Before M7.7.13 (`../m7.3.8c-injector/`, `../m7.3.8h-8i-injector/record-*`),
vibe on main's receive path validated no header in the ChainSync client. It
kept peers Haskell drops and fetched or adopted headers Haskell rejects, and
those records judge those answers expected-before-C2 or expected-pending. The
pre-check at M7.7.13's branch head (`../m7.3.8h-8i-injector/m7713-*`) passed
the five M7.3.8h and M7.3.8i cases. This run is every case at main.

## Files

`runs.json` lists each step's project (session label elided), commit, images,
judge arguments, counts and cases. `<step>/summary.json` and
`<step>/marks.json` are the run's own judge output. `<step>/images.json`
records both images by ID. `<step>/cases/<victim>/<case>.json` is each
victim's `result.json`. The victims' logs and event streams are not kept.
`packages/vibe-tools/tests/devnet/test_injector.py`
(`test_the_m7713_acceptance_record_rejudged`) re-judges these records under
the current judge.

## Reproduce

```
infra/devnet/devnet-run --purpose "M7.7.13 acceptance" --duration 2h --exclusive \
    -- env COMPOSE_PROFILES=vibe infra/devnet/scripts/battery.sh infra/devnet/batteries/injector-m7713.toml
```
