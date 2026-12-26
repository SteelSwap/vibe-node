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

`diagnose_inspect_tvar.py`, `diagnose_praos_divergence.py` and
`simulate_praos.py` were deleted at M7.2.7b: they could only read the
pre-M7.2.7 vibe-node block store, which the node no longer has (the git
history keeps them). `diagnose_freeze.py` was deleted at M7.3.14b with the
full-chain nonce fold it probed: a Mithril boot now starts from the ledger
snapshot's header state.

## Known caveats

- Several scripts hard-code epoch numbers and slots (for example the
  freeze-boundary slot `114272640`) from the June 2026 preview chain.
