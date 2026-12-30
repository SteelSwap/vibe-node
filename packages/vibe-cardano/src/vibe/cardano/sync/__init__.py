"""vibe.cardano.sync — boot-time state derived from a Mithril-restored database.

There is no import step: the node opens the Mithril ``db/`` directory in
place (:mod:`vibe.cardano.storage.immutable_db`). What is left:

- :mod:`.mithril` — the typed ``ExtLedgerState`` read of the Mithril ledger
  snapshot, kept for its tests and tools until M7.8.18 removes it. M7.3.14b
  deleted the full-chain Praos nonce fold (the boot's nonces come with the
  LedgerDB snapshot's ``HeaderState``); M7.4.26 deleted the positional stake,
  delegation and protocol-parameter reads and the replay anchor marker.

The ``cred_stakes`` replay from the Mithril anchor (``replay``) was deleted at
the M7.6.9d ChainDB cutover: the LedgerDB replays from its snapshot to the
ImmutableDB tip, as Haskell's ``initialize`` does.
"""

from .mithril import bootstrap_ext_ledger_state

__all__ = [
    "bootstrap_ext_ledger_state",
]
