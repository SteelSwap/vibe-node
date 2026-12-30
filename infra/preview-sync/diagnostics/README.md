# Preview-sync diagnostics (June 2026 praos-nonce investigation)

One-off scripts from the June 2026 investigation into why vibe-node's own
Praos nonce evolution diverged from Haskell on preview (VNODE-420, the
2026-06-03 `VRFKeyBadProof` rejection, and the candidate-nonce freeze after
the epoch 1255→1256 boundary). They are committed for transparency: they
show how the divergence was hunted, including dead ends. **They are not part
of the node and are not maintained.**

All scripts assume they run **inside the preview-sync vibe-node container**.
The image does not copy `infra/`, so pipe the script in on stdin. Both read a
nonce cache file the pre-M7.6.9d node wrote (`praos_state.cache.json`), given
as the first argument; the node writes no such file since the M7.6.9d ChainDB
cutover (the nonces are the `ChainDepState` of the LedgerDB's ledger state), so
they only read a cache left in an old database. For example:

```bash
docker compose -f infra/preview-sync/docker-compose.preview-sync.yml \
  exec -T vibe-node /app/.venv/bin/python - /data/praos_state.cache.json \
  < infra/preview-sync/diagnostics/diagnose_live.py
```

| Script | What it checks |
|---|---|
| `diagnose_live.py` | Dumps a persisted praos cache and its freeze-boundary slot, to see whether `candidate_nonce` stopped tracking `evolving_nonce`. |

`diagnose_inspect_tvar.py`, `diagnose_praos_divergence.py` and
`simulate_praos.py` were deleted at M7.2.7b: they could only read the
pre-M7.2.7 vibe-node block store, which the node no longer has (the git
history keeps them). `diagnose_freeze.py` was deleted at M7.3.14b with the
full-chain nonce fold it probed: a Mithril boot now starts from the ledger
snapshot's header state.

## Known caveats

- Several scripts hard-code epoch numbers and slots (for example the
  freeze-boundary slot `114272640`) from the June 2026 preview chain.
