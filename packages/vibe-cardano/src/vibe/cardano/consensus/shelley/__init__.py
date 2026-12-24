"""vibe.cardano.consensus.shelley — the Shelley-based block as consensus sees it.

Mirrors ``Ouroboros.Consensus.Shelley.*`` (ouroboros-consensus-cardano):

* :mod:`~vibe.cardano.consensus.shelley.block`: ``ShelleyBlock``,
  ``ShelleyHeader``, ``blockMatchesHeader``, the Praos header view, the
  tiebreaker view and the Praos envelope checks;
* :mod:`~vibe.cardano.consensus.shelley.integrity`: ``verifyBlockIntegrity``
  and ``verifyHeaderIntegrity``;
* :mod:`~vibe.cardano.consensus.shelley.snapshot_codec`: the ``state`` and
  ``tables`` files of an 11.2.4 LedgerDB snapshot (plan module 4.19).

This ``__init__`` re-exports nothing (contract-layering guard, rework plan §2.2).
"""
