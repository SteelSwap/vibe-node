# Sync

Chain synchronization utilities. Since M7.2.7 there is no Mithril import: a Mithril download is
a Haskell-layout database and the node opens it in place (see
[In-place open](../storage/index.md#in-place-open-m727)). Since the M7.6.9d ChainDB cutover the
node boots through the LedgerDB `initialize` (the newest usable `ledger/` snapshot, its
`ExtLedgerState` with the `HeaderState`, then a replay of the ImmutableDB blocks) and no longer
calls this package: the `cred_stakes` replay (`replay.py`) and the nonce cache are deleted,
M7.3.14b deleted the full-chain Praos nonce fold, and M7.4.26 deleted the positional stake,
delegation and protocol-parameter reads and the `mithril_anchor.json` replay marker. What
remains is one legacy Mithril reader, the typed `ExtLedgerState` read of the newest `ledger/`
snapshot (`bootstrap_ext_ledger_state`), kept for its tests and tools until M7.8.18 removes it.

## Modules

::: vibe.cardano.sync
    options:
      show_source: false
      members_order: source
