# Preview-sync diagnostics (June 2026 praos-nonce investigation)

One-off scripts from the June 2026 investigation into why vibe-node's own
Praos nonce evolution diverged from Haskell on preview (VNODE-420, the
2026-06-03 `VRFKeyBadProof` rejection, and the candidate-nonce freeze after
the epoch 1255→1256 boundary). They are committed for transparency: they
show how the divergence was hunted, including dead ends. **They are not part
of the node and are not maintained.**

All scripts assume they run **inside the preview-sync vibe-node container**
(paths such as `/data/praos_state.cache.json`, `/data/immutable`,
`/mithril/db`). The image does not copy `infra/`, so pipe the script in on
stdin, for example:

```bash
docker compose -f infra/preview-sync/docker-compose.preview-sync.yml \
  exec -T vibe-node /app/.venv/bin/python - < infra/preview-sync/diagnostics/diagnose_live.py
```

| Script | What it checks |
|---|---|
| `diagnose_live.py` | Dumps the persisted praos cache and its freeze-boundary slot, to see whether `candidate_nonce` stopped tracking `evolving_nonce`. |
| `diagnose_freeze.py` | Replays `reupdate_praos_state` on the cached state across the stability-window boundary to test the freeze rule in isolation. |
| `diagnose_inspect_tvar.py` | Compares the ImmutableDB tip to the cached praos state, as a stand-in for inspecting the live `praos_state_tvar`. |
| `diagnose_praos_divergence.py` | Walks blocks of epoch 1322 from our ImmutableDB, printing per-block nonce state to find the first block where we diverge from the Haskell relay's snapshot. |
| `simulate_praos.py` | Offline run of the era-aware Mithril bootstrap (anchor ≈ epoch 1254) followed by a forward walk, recording `epoch_nonce` per boundary so it can be diffed against Koios. |

## Known caveats

- `simulate_praos.py` still ticks **once per intermediate epoch** when it
  crosses several empty epochs. `LedgerSeq` now ticks once per extend to
  match Haskell `tickChainDepState` (see
  `packages/vibe-cardano/tests/consensus/test_praos_long_walk.py`), so this
  script's multi-epoch-gap output is not authoritative.
- Several scripts hard-code epoch numbers and slots (for example the
  freeze-boundary slot `114272640`) from the June 2026 preview chain.
