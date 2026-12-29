"""vibe.cardano.sync — boot-time state derived from a Mithril-restored database.

There is no import step: the node opens the Mithril ``db/`` directory in
place (:mod:`vibe.cardano.storage.immutable_db`). What is left:

- :mod:`.mithril` — the ledger-snapshot reads (stake, delegation, protocol
  parameters, the snapshot's ``ExtLedgerState``) the legacy tools still use.
  The full-chain Praos nonce fold was deleted in M7.3.14b: the boot's nonces
  come with the LedgerDB snapshot's ``HeaderState``.

The ``cred_stakes`` replay from the Mithril anchor (``replay``) was deleted at
the M7.6.9d ChainDB cutover: the LedgerDB replays from its snapshot to the
ImmutableDB tip, as Haskell's ``initialize`` does.
"""

from .mithril import ensure_mithril_anchor

__all__ = [
    "ensure_mithril_anchor",
]
