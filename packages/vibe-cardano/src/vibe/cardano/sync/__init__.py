"""vibe.cardano.sync — boot-time state derived from a Mithril-restored database.

There is no import step: the node opens the Mithril ``db/`` directory in
place (:mod:`vibe.cardano.storage.immutable_db`). What is left:

- :mod:`.mithril` — the Praos nonce bootstrap over the ImmutableDB stream and
  the ledger-snapshot reads (stake, delegation, protocol parameters).
- :mod:`.replay` — the ``cred_stakes`` replay from the Mithril anchor.
"""

from .mithril import bootstrap_praos_nonce, ensure_mithril_anchor

__all__ = [
    "bootstrap_praos_nonce",
    "ensure_mithril_anchor",
]
