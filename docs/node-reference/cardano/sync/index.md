# Sync

Chain synchronization utilities. Since M7.2.7 there is no Mithril import: a Mithril download is
a Haskell-layout database and the node opens it in place (see
[In-place open](../storage/index.md#in-place-open-m727)). Since the M7.6.9d ChainDB cutover the
node boots through the LedgerDB `initialize` (the newest usable `ledger/` snapshot, then a replay
of the ImmutableDB blocks) and no longer calls this package: the `cred_stakes` replay
(`replay.py`) and the nonce cache are deleted. What remains are the legacy Mithril readers
(the Praos nonce bootstrap over one `stream_all` pass, the stake, delegation and
protocol-parameter reads from `ledger/`, and the `mithril_anchor.json` marker), kept for their
tests and tools until their owners remove them (M7.3.14, M7.4.26, M7.6.4).

## Modules

::: vibe.cardano.sync
    options:
      show_source: false
      members_order: source
