# Sync

Chain synchronization utilities. Since M7.2.7 there is no Mithril import: a Mithril download is
a Haskell-layout database and the node opens it in place (see
[In-place open](../storage/index.md#in-place-open-m727)). Since the M7.6.9d ChainDB cutover the
node boots through the LedgerDB `initialize` (the newest usable `ledger/` snapshot, then a replay
of the ImmutableDB blocks) and no longer calls this package: the `cred_stakes` replay
(`replay.py`) and the nonce cache are deleted. What remains are two legacy Mithril readers,
the Praos nonce bootstrap over one `stream_all` pass and the typed `ExtLedgerState` read of
the newest `ledger/` snapshot (`bootstrap_ext_ledger_state`), kept for their tests and tools
until M7.3.14 removes them. M7.4.26 deleted the positional stake, delegation and
protocol-parameter reads and the `mithril_anchor.json` replay marker.

## Modules

::: vibe.cardano.sync
    options:
      show_source: false
      members_order: source
