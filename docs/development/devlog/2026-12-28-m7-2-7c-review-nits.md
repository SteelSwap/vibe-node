# 2026-12-28 — The integrity check answers only for decoder errors (M7.2.7c, VNODE-480)

**Previous entry:** [2026-12-28 — The whole UTxO, a chunk at a time, off the event loop](2026-12-28-m7-8-13c-lsq-traverse-worker.md)

The reviews of the ImmutableDB cutover (M7.2.7b) left four small items in the milestones
"Held off" table. Each was to be fixed at the next edit of its file. This module makes those
edits. It changes no verdict on any Haskell-written block.

## `node_check_integrity` catches only the decoder's errors

`consensus/hardfork/combinator/init_storage.py` `node_check_integrity` is the Cardano
`nodeCheckIntegrity` (HardFork/Combinator/Node/InitStorage.hs:31-41). Both stores call it
under `ValidateAll` / `ValidateAllChunks`. It had two loose ends:

* **The catch was too wide.** It turned any exception from the strict era decode or from
  `mk_shelley_block` into `False`, except `AlignedValidFlagsError`. So a bug in a decoder
  would have looked like a corrupt block and silently truncated the store. Now only a
  `DecoderError` answers `False`. That is the decoder's own failure, Haskell's `DecoderError`
  or `DeserialiseFailure`. Any other exception propagates. `AlignedValidFlagsError` still
  propagates as before, because Haskell's block value is bottom there.
* **One decode sat outside the `try`.** For a disk block that does not start with the
  `82 <tag>` envelope Haskell writes, the envelope is read with `decode_full`. A
  `DecoderError` there would have stopped the store's open instead of truncating at the block.
  That decode is now inside the guard and answers `False`, like a rejected era block.

```mermaid
flowchart TD
    B[disk block] --> E{"82 tag &le; 8?"}
    E -- yes --> T[era from the tag]
    E -- no --> D["decode_full envelope"]
    D -- DecoderError --> F[False]
    D -- ok --> T
    T --> S["strict era decode"]
    S -- DecoderError --> F
    S -- "other exception" --> X[propagates]
    S -- ok --> M[mk_shelley_block] --> V[verifyBlockIntegrity]
```

Since VNODE-763 the disk codec already decodes Shelley-based blocks with the same strict
decoder. A probe made 6,000 random byte changes to the 774 Haskell-written preview volatile
blocks. The codec refused 825 of them with `DecoderErrorDeserialiseFailure`, and every one
it accepted also passed the check's strict decode. So the narrower catch changes nothing on
real data. It matters only for bugs and for envelopes Haskell never writes.

## Text and test leftovers

* `storage/immutable_db/impl.py`: the `ImmutableDbArgs` docstring said the fail-closed
  `integrity_unavailable` was the default "until M7.3.8". It now says that default is for
  library tests, and that the node has passed `nodeCheckIntegrity` since M7.2.7b.
* `node/exit.py`: `is_storage_failure` justified its plain-`OSError` clause by "the legacy
  ImmutableDB". The ported stores go through `HasFS` and raise `FsError`. What still does raw
  file I/O is the legacy code next to them, for example the Praos nonce cache.
* `tests/node/test_topology.py`: the dead `delenv` of `VIBE_MITHRIL_SNAPSHOT_PATH` is gone.
  Nothing reads that variable any more.

## Checks

| Check | Result |
|---|---|
| An envelope with era tag 9 (`98 02 09 ...`, rejected by the envelope decoder) | `False`; on main the `DecoderError` escapes |
| A planted `DecoderError` from the strict decoder / a planted `IndexError` | `False` / the `IndexError` propagates; on main both are `False` |
| The VolatileDB, chunked-bignum, validation-corpus, Byron node-integrity and topology tests | pass |
