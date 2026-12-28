"""The Cardano block's ``BlockSupportsHFLedgerQuery`` traverse answer (m7.8.13c).

Haskell, ouroboros-consensus 88ae3dbc (cardano-node 11.2.4):

* ``instance BlockSupportsHFLedgerQuery (CardanoEras c)``,
  ``answerCardanoQueryHF`` and ``shelleyCardanoFilter``
  (ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/QueryHF.hs:40-119,
  ``QHF`` below);
* ``ejectHardForkTxOut`` and ``eliminateCardanoTxOut`` of ``CardanoTxOut``
  (ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Ledger.hs:116-162,
  ``CL`` below).

``answerBlockQueryHFTraverse`` answers a Shelley-based era's query with
``answerShelleyTraversingQueries (ejectHardForkTxOut idx) (coerce .
ejectCanonicalTxIn idx) (queryLedgerGetTraversingFilter idx)``
(QHF:93-100; :func:`vibe.cardano.consensus.shelley.query_tables.answer_shelley_traversing_queries`).
Byron has no ``QFTraverseTables`` query (``case q of {}``, QHF:66, 115-119).

**The era of a table output.** Haskell's ``CardanoTxOut`` carries its era as
the constructor, and the V2 handle upgrades the whole table when the ledger
crosses an era (``upgradeTables`` in ``implDuplicateWithDiffs``,
LedgerDB/V2/InMemory.hs:131-152), so every value a forker reads is in the
forker's ledger era. vibe's values are the era-free MemPack bytes
(``CompactTxOut``; the upgrade keeps the bytes,
:mod:`vibe.cardano.storage.ledger_db.v2.in_memory`), so the era
``eliminateCardanoTxOut`` would find is the forker's ledger era, read once.
``ejectHardForkTxOut target`` translates a value forward to the query's era
(``Tails.extendWithTails``, the identity on the bytes) and, for a value
from a later era than the query's, is ``error "anachrony"`` (CL:149-162): a
traversing query of an era before the ledger's fails with
:class:`Anachrony` on the first output it keeps (``Data.Map.Strict`` forces
the ejected value as it is kept), and the connection ends. A query that keeps
nothing answers the empty ``UTxO``.

The predicate is the stored value's own era's (``eliminateCardanoTxOut (\\_ ->
shelleyQFTraverseTablesPredicate q)``, QHF:74-82), which does not depend on the
era.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.ledger.core.tx_out import CompactTxOut

__all__ = [
    "Anachrony",
    "answer_block_query_hf_traverse",
    "eject_hard_fork_tx_out",
    "query_ledger_get_traversing_filter",
]


class Anachrony(RuntimeError):
    """``error "anachrony"``: a table output of a later era than the query's.

    Haskell: ``ejectHardForkTxOut`` of ``CardanoTxOut`` (CL:149-162), via
    ``maybe (error "anachrony") id``; an ``ErrorCall`` that ends the
    LocalStateQuery server's thread, so the connection closes.
    """

    def __init__(self) -> None:
        """The text of Haskell's ``error`` call."""
        super().__init__("anachrony")


def eject_hard_fork_tx_out(
    target_era: int, orig_era: int
) -> Callable[[CompactTxOut], CompactTxOut]:
    """``ejectHardForkTxOut target`` of an output stored in ``orig_era``.

    Forward (``orig_era <= target_era``): the output itself (the Shelley-based
    ``TxOut`` translations keep vibe's compact bytes). Backward: raises
    :class:`Anachrony` when applied.

    Haskell: ``ejectHardForkTxOut`` (CL:149-162).
    """
    if orig_era > target_era:

        def anachrony(_out: CompactTxOut) -> CompactTxOut:
            raise Anachrony

        return anachrony
    return lambda out: out


def query_ledger_get_traversing_filter(
    era: int,
) -> Callable[[Any], Callable[[CompactTxOut], bool]]:
    """``queryLedgerGetTraversingFilter idx``: Byron has none; the Shelley-based eras ``shelleyCardanoFilter``.

    Haskell: QHF:102-112, ``byronCardanoFilter`` (QHF:115-119) and ``shelleyCardanoFilter`` (QHF:74-82).
    """
    from vibe.cardano.consensus.shelley.query_tables import shelley_qf_traverse_tables_predicate

    if era == CardanoEra.BYRON:
        raise TypeError(
            "ByronBlock has no QFTraverseTables query (byronCardanoFilter = \\case {})"
        )
    return shelley_qf_traverse_tables_predicate


def answer_block_query_hf_traverse(era: int, query: Any, forker: Any) -> Any:
    """``answerBlockQueryHFTraverse idx cfg q forker`` of the Cardano eras.

    ``era`` is the query's ``Index``; ``forker`` the read-only forker of the
    hard fork ledger (``roforkerGetLedgerState`` gives the ``ExtLedgerState``
    whose telescope names the stored outputs' era). The ``ExtLedgerCfg`` is
    not read by ``answerShelleyTraversingQueries``, so the caller's lazy
    per-era configs are never built.

    Haskell: ``answerBlockQueryHFTraverse`` (QHF:93-100) through
    ``answerCardanoQueryHF`` (QHF:40-72).
    """
    from vibe.cardano.consensus.shelley.query_tables import answer_shelley_traversing_queries

    if era == CardanoEra.BYRON:
        # (Fn $ \(Pair _ (FlipBlockQuery q')) -> case q' of {}) (QHF:66).
        raise TypeError(f"ByronBlock has no QFTraverseTables query: {query!r}")
    filt = query_ledger_get_traversing_filter(era)
    ledger_era = len(forker.roforker_get_ledger_state().ledger_state.past)
    return answer_shelley_traversing_queries(
        CardanoEra(era), eject_hard_fork_tx_out(era, ledger_era), filt, query, forker
    )
