# M7.3.9's live cases re-judged on main, with M7.7.13 landed (M7.3.9g)

M7.3.9g (VNODE-683) re-judges M7.3.9's live header cases on the ChainSync
client of M7.7.13 (#360, VNODE-574), now that both are on main. Two records
cover every case:

- `../m7.7.13-injector/` (#367) covers the 39 cases of
  `tests/conformance/vectors/injector/cases.json`, the re-signed mutations of
  M7.3.9b among them, plus the two live cases of M7.3.8i.
- This record adds `kes_period_past_max` (KESAfterEndOCERT, M7.3.9d), which
  needs its own chain forged with short KES knobs, and the two live cases
  again.

One battery, `batteries/injector-live.toml`, ran on the devnet host on
2027-01-01 from a clean tree at main `8e25059442b7`, after #363 to #367 had
merged. It ran under `devnet-run --exclusive`, with
`INJECTOR_LANDED=M7.7.13`. Each case runs against a fresh Haskell 11.2.4
victim and then a fresh vibe-node victim, each in its own one-off container,
with no network and the injector as its only peer.

| Directory | Step | Cases | Judged | Result |
|---|---|---|---|---|
| `kes-after-end` | `injector-live-kes-after-end` | `kes_period_past_max` | `--landed M7.7.13 --after-c2` | **1 pass** |
| `live` | `injector-live` | `far_future_header`, `near_future_header` | `--landed M7.7.13` | **2 pass** |

Both steps had 0 tip-only, 0 expected-before-C2, 0 expected-pending, 0 void
and 0 fail. With M7.7.13 landed, a case passes only when vibe matches Haskell
on all four of these:

- the verdict;
- the tip;
- the rejection class, meaning the constructor each victim's log names;
- the connection outcome, kept or dropped.

The `live` step's environment names no `INJECTOR_AFTER_C2`, as in the
battery file, so it is judged without `--after-c2`. Its two cases have no
header-stage excuse to lift, and #367 judged the same two with `--after-c2`:
both pass.

## Images

| Role | Image | ID |
|---|---|---|
| vibe victim | `vibe-devnet-vibe-node:m7.3.9g`, built from `8e25059442b7` by the battery | `sha256:7a61797945ea9aeee3e12d8ae080c293902d3bee49a26829207310410662ac5b` |
| Haskell victim and oracle | `vibe-node/haskell-oracle:11.2.4` (pinned) | `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38` |
| toolbox (injector, chain tools) | `vibe-devnet-init:m7.3.9g`, built from `8e25059442b7` by the battery | `sha256:0bdec2cfac4a941592c45a54128f8d3596cd7437cf790274e1f6d1c0f9f51f07` |

The battery tagged both builds `:local` and with the commit. They also carry
named tags, `:m7.3.9g`, so that host cleanups keep them. Each step's
`images.json` in the run's log directory recorded the same IDs.

## KESAfterEndOCERT on the M7.7.13 client

The step forges its own chain when it starts: 20 slots per KES period,
4 evolutions, f = 0.5 and 80 slots (`live/devnet.json`; "The KES-end case
(M7.3.9d)" in `infra/devnet/README.md`). It then copies the chain's last
header into slot 80, the first slot of KES period 4, and leaves the
signatures stale (`live/kes_period_past_max.json`).

| | Haskell 11.2.4 | vibe at main `8e25059442b7` |
|---|---|---|
| Rejection | `ChainSync.Client.Exception`: `HeaderError (HeaderProtocolError (HardForkValidationErrFromEra ... KESAfterEndOCERT (KESPeriod 4) (KESPeriod 0) 4))` for the header at slot 80 | `ChainSync.Client.Exception`: `HeaderError(HeaderProtocolError(HardForkValidationErrFromEra CONWAY: KESAfterEndOCERT(current_period=4, ocert_start_period=0, max_kes_evolutions=4)))` for the same header |
| Where | the ChainSync client, on the header, before any fetch (`invalid_block_fetched` false) | the ChainSync client, on the header, before any fetch (`invalid_block_fetched` false) |
| Connection | dropped (`Net.Mux.Remote.ExceptionExit`, then `ConnectionHandler.Error` `ShutdownPeer`) | dropped (`connection ended: HeaderError`) |
| Tip | block 41, slot 68 (`f75ad492...`), the crafted block's parent | the same block |

The fields follow the constructor's order at the ouroboros-consensus pin
88ae3dbc: the current period, the opcert's start period, then the maximum
number of evolutions (Praos.hs:360-363, raised at Praos.hs:637).

In M7.3.9d's run (`../m7.3.9d-injector/`, 2026-12-31), vibe ran without
M7.7.13. It refused the block only in ChainDB, after fetching it, and kept
the peer: expected-pending on the connection alone. On main the ChainSync
client does what Haskell's does. It validates the header before the fetch
(`checkValid`, ChainSync/Client.hs:1914-1933 at the pin) and drops the peer
with the same constructor and fields. The verdict, tip, class and connection
now all agree.

## The live cases again

| Case | Both victims |
|---|---|
| `far_future_header` | `FarFutureHeaderException`; dropped; the tip is the target's parent |
| `near_future_header` | waits for the slot, fetches nothing early (`early_fetch` false), then adopts it; the peer is kept |

The recorded `far_future_header` was about 5 s ahead of the wall clock
(`lead_s` 4.996). That is well past the 2 s `defaultClockSkew`
(InFutureCheck.hs:206-207). `near_future_header` was about 1 s ahead, inside
it. Each victim's run picks its own target block from the wall clock, so the
two victims end on different block numbers. Each is judged against its own
target.

## Files

- `runs.json`: for each step, the project (session label elided), the commit,
  the images, the judge arguments, the counts and the cases.
- `<step>/summary.json` and `<step>/marks.json`: the run's own judge output.
- `<step>/cases/<victim>/<case>.json`: each victim's `result.json`.
- `<step>/live/chain.json`: the forged chain's listing.
- `kes-after-end/live/devnet.json`: its environment summary, with the KES
  knobs and f.
- `kes-after-end/live/kes_period_past_max.json`: the case row.
- `kes-after-end/{haskell,vibe}-kes-after-end.log`: the victims' log lines
  that name the constructor, with the container ID replaced by `<container>`.

The victims' full logs and event streams are not kept.
`packages/vibe-tools/tests/devnet/test_injector.py`
(`test_the_m739g_kes_end_record_rejudged`) re-judges the `kes-after-end`
records under the current judge.

## Reproduce

```
infra/devnet/devnet-run --purpose "M7.3.9g KESAfterEndOCERT re-judge" --duration 1h --exclusive \
    -- env COMPOSE_PROFILES=vibe INJECTOR_LANDED=M7.7.13 \
       infra/devnet/scripts/battery.sh infra/devnet/batteries/injector-live.toml
```
