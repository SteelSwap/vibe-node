"""vibe.cardano.sync — boot-time state derived from a Mithril-restored database.

There is no import step: the node opens the Mithril ``db/`` directory in
place (:mod:`vibe.cardano.storage.immutable_db`). What is left:

- :mod:`.mithril` — the ledger-snapshot reads: the snapshot's ``ExtLedgerState``
  and replayed ``HeaderState`` (M7.3.14b), stake, delegation, protocol parameters.
- :mod:`.replay` — the ``cred_stakes`` replay from the Mithril anchor.
"""

from .mithril import ensure_mithril_anchor

__all__ = [
    "ensure_mithril_anchor",
]
