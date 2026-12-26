# Sync

Chain synchronization utilities. Since M7.2.7 there is no Mithril import: a Mithril download is
a Haskell-layout database and the node opens it in place (see
[In-place open](../storage/index.md#in-place-open-m727)). What remains here are the legacy
bootstraps the node runs on a Mithril-restored database until their owners replace them: the
ledger-snapshot read (`bootstrap_ext_ledger_state`: the newest usable snapshot's `ExtLedgerState`
and its `HeaderState` replayed over the ImmutableDB headers after it, M7.3.14b, which replaced
the full-chain nonce fold), the stake, delegation and protocol-parameter reads from `ledger/` (M7.4.26, M7.6.4), the replay
anchor (`mithril_anchor.json`, deleted with `replay.py`) and the replay itself (M7.6.9).

## Modules

::: vibe.cardano.sync
    options:
      show_source: false
      members_order: source
