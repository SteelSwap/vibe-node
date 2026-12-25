# 2026-12-20 — Picking the vibes back up: state of the node after six months

**Previous entry:** [2026-06-02 — First accepted forge](2026-06-02-first-accepted-forge.md)

The last active stretch ended on **2026-06-13**, when the preview container was stopped. This entry covers what happened after the first accepted forge (June 3–13), what a six-month gap did to the project, and the cleanup that put all outstanding work on GitHub.

## Timeline

```mermaid
timeline
    title June 2026 → December 2026
    2026-06-02 : First vibe-node block accepted on preview (slot 113745455)
               : KES expandHashWith fix (d7a3ff4), Phase 2B kernel surface (1d59b63)
    2026-06-03 : Forge at slot 113854885 rejected - VRFKeyBadProof (VNODE-420)
    2026-06-05 : Era-aware nonce bootstrap reproduces Koios epoch-1254 nonce
               : Candidate nonce freezes after 1255→1256 - legacy oracle switched back on
    2026-06-08 : Epoch-1322 divergence diagnostics, PV11 bump, nonce-poisoning guards
    2026-06-10 : Mithril-anchor replay runs (211k blocks, 70 boundaries) but stake over-counted ~470×
    2026-06-10..13 : 14 blocks forged on replay-derived stake 0.1685% (true 0.0344%) - none reach the relay
    2026-06-13 : Preview container stopped
    2026-07-18 : Mainnet forks to PV11 (van Rossem)
    2026-08-30 : Our KES/opcert expires (periods 875..936)
    2026-12-14 : cardano-node 11.2.4 - N2C V23 only
    2026-12-20 : Six-month state review, cleanup, everything pushed
```

## What happened after the first accepted forge

**June 3 — a rejection.** The very next forge was rejected with `VRFKeyBadProof`. Root cause (VNODE-420): the "deterministic" nonce bootstrap committed in `1d59b63` stopped walking at era 7, and its cache went stale. The June 2 acceptance had been carried by the hand-seeded `praos_state.json` oracle.

**June 5 — era-aware bootstrap, then a rollback.** Haskell derives the per-block nonce contribution differently by protocol:

- TPraos eras (Shelley–Alonzo) use the raw Blake2b of the VRF output;
- Praos eras (Babbage, Conway) use `vrf_nonce_value`.

With that split, our bootstrap reproduced Koios' epoch-1254 nonce `25f66abf…` exactly. But the live node's *candidate* nonce then froze after the 1255→1256 boundary and stayed wrong for 63 epochs. The oracle was switched back on behind an explicit, loud env flag (`VIBE_USE_LEGACY_PRAOS_ORACLE`).

**June 8 — hunting the divergence.** We wrote per-block diagnostic walkers (now committed under `infra/preview-sync/diagnostics/`) and fixed three nonce-poisoning vectors in ChainDB:

- LedgerSeq was extended with the *arriving* block's parameters instead of the *selected candidate's*;
- a missing VRF output silently advanced the tip with an un-evolved nonce;
- a block could be passed as its own predecessor.

LedgerSeq also stopped ticking once per intermediate epoch; Haskell's `tickChainDepState` rotates exactly once. Separately, the PV11 (van Rossem) protocol-version bump landed.

**June 10 — replay.** Replaying from the Mithril anchor (slot 108,418,651) to tip works mechanically: 211,547 blocks and 70 epoch boundaries in about 109 s. But per-credential stake came out about 470× too large, with a 100× jump at epoch 1270→1271. The leading hypothesis is that our tx hash comes from *re-encoding* the transaction body, so it does not match the hash later transactions use to spend those outputs. Consumes then miss silently while creates accumulate.

**June 10–13 — forging on the wrong stake.** The node forged **14 blocks**, none of which reached the Haskell relay. The six-month review found why most likely: every leader check used the replay-derived stake of **0.1685%** instead of the true **0.0344%**. Fourteen leader slots is what 0.1685% predicts. At the true stake we expect about 3.7, and 14 or more has a probability near 3×10⁻⁵. Those blocks were very likely invalid (`VRFLeaderValueTooBig`). A chain-selection race also purged several of them locally.

## What six months changed

| Area | Change | Impact on us |
|---|---|---|
| Protocol | Mainnet forked to **PV11** on 2026-07-18; **PV12 (Dijkstra)** is feature-complete in cardano-node 11.3.0, released 2026-12-20 | New era decoder, CIP-0203 header field, ledger snapshot format v2 |
| N2C | cardano-node 11.2.4 speaks **only V23**; `GetStakeDistribution`/`GetPoolDistr` replaced by `…2` variants | We offer V16–V20, so acceptance criterion 4 currently fails |
| Upstream | Vendored submodules are 290–1,769 commits behind | Gap analysis and code references are stale |
| Challenge | Pool is now **$20k**; **one submission per person**; another entry failed on a single malformed-witness transaction | Any single disagreement with Haskell ends our run. See [The Challenge](../../about/challenge.md). |
| Infra | The previous preview deployment was offline; KES/opcert expired 2026-08-30 | Redeploy needed: new KES key and opcert (counter 2) |

## Cleanup done today

All work since March now sits on one branch, `m6.10-stake-recompute`, pushed with a PR:

- **Security:** `infra/preview-sync/keys/.gitignore` now ignores everything. Three old key files that slipped through in `4bb9d21` are untracked. The leaked KES key is *not* the current hot key, and its opcert expired long ago.
- **June work committed** as themed commits, each listing its known problems. That includes four places where the review says we **diverge from Haskell**:
    - the sigma denominator;
    - the rewards double-count fix;
    - the cross-epoch forge nonce;
    - the missing forge interlock.
- **Regression fixed:** Mithril import was no longer idempotent, because a re-import ignored the DB tip. That matters for power-loss recovery.
- **Root test suite repaired.** It had been uncollectable since June, which hid fixtures that did not match the Haskell ImmutableDB on-disk format. Root 2,599 passed and packages 2,600 passed, 0 failures in either.
- **Lint:** `ruff check` and `ruff format` are clean (101 findings and 67 files fixed mechanically).
- **Docs:** this entry, the verbatim challenge, and a **Haskell Fidelity Mandate** in `CLAUDE.md`.
- **History rewrite (approved by Elder Millenial).** The three leaked key files were removed from git history with `git filter-repo`. The rewrite was scoped to the 15 commits after `2834512`; `main` and every earlier commit kept their hashes. That changed the hashes of the June and December commits:

    | Before | After | Commit |
    |---|---|---|
    | `fb5a913` | `4bb9d21` | track delegation certificates |
    | `4ce31b8` | `c707803` | forge loop stake default to 0 |
    | `e3faa5a` | `9ef72fd` | N2N peer sharing |
    | `480429b` | `d7a3ff4` | KES `expandHashWith` fix |
    | `476bff3` | `1d59b63` | Phase 2B kernel surface |

    A first, unscoped attempt would also have rewritten `main`, because GitHub's signed merge commits lose their signatures under filter-repo. It was caught before anything was pushed and rolled back from a full backup bundle.


## Lessons

- **"Fixed" is not "verified".** The June 2 commit message claimed the oracle was retired; one day later it was back. Every claim now needs a Haskell-side check, not just a passing unit test.
- **Oracles hide bugs.** The `praos_state.json` and `stake_oracle.json` crutches let a block be accepted while the underlying derivation was wrong, which delayed finding the replay and nonce bugs.
- **Forge only on verified state.** We should not forge when our stake or nonce disagrees with Haskell's. `NodeKernel.is_forge_ready` exists but nothing checks it.
- **Structure matters as much as rules.** Many June bugs (nonce poisoning, rollback anchors, chain-selection races) came from a ChainDB/LedgerDB design that only approximates Haskell's. That is the motivation for the next step.

## What's next

1. **Redeploy the preview deployment.** Run a Haskell 11.2.4 preview relay plus vibe-node, sync-only. No forging until stake and nonce match Haskell. *Done 2026-12-20; see [Preview Deployment](../../reference/preview-deployment.md) for the setup and the sync stalls it exposed.*
2. **Haskell-fidelity review.** A subsystem-by-subsystem structural comparison against the *current* Haskell node (storage, chain selection, ledger state, consensus, networking, N2C), producing a remediation plan that mirrors Haskell's structures.
3. **Then** the stake and nonce fixes, N2C V23, PV12, and the 10-day soak, with the one-shot submission in mind.
