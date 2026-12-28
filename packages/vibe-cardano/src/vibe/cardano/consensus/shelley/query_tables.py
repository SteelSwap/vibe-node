"""The Shelley ``BlockQuery`` answers that traverse the ledger tables (m7.8.13c).

Haskell, ouroboros-consensus 88ae3dbc (cardano-node 11.2.4), ``S`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Query.hs,
the section "Instances to implement BlockSupportsHFLedgerQuery":

* ``shelleyQFTraverseTablesPredicate`` (S:1053-1076):
  :func:`shelley_qf_traverse_tables_predicate`;
* ``answerShelleyTraversingQueries`` (S:1078-1139):
  :func:`answer_shelley_traversing_queries`.

The two ``QFTraverseTables`` constructors, ``GetUTxOByAddress`` and
``GetUTxOWhole`` (and ``GetCBOR`` of either), read the whole UTxO table
through the read-only forker, one ``roforkerRangeReadTables`` chunk at a time
(at most ``QueryBatchSize`` entries, 100 000 by default, LedgerDB/Args.hs:109-115),
starting from ``NoPreviousQuery`` and continuing from ``PreviousQueryWasUpTo k``
with the last key of each chunk until a chunk comes back empty. Each chunk is
filtered by the query's predicate and its outputs ejected to the query's era
(``Map.mapMaybeWithKey`` of ``Data.Map.Strict``, S:62, so an ejection runs as
its entry is kept), then unioned into the accumulator (``Map.union``; the
chunks' keys are disjoint).

The loop runs in whatever thread calls it. In the node that is the worker the
LocalStateQuery server forks for a traversing query
(:mod:`vibe.cardano.consensus.miniprotocol.local_state_query.server`).

``ejectCanonicalTxIn`` is the identity here: vibe's table keys are the ledger's
``TxIn`` (Haskell's ``CardanoTxIn`` wraps a ``BigEndianTxIn``, a newtype over
``SL.TxIn`` whose ``Ord`` only decides the chunk boundaries, and
``ejectCanonicalTxIn`` unwraps it, ouroboros-consensus-cardano
Ouroboros/Consensus/Cardano/Ledger.hs:69-96). The result map is written in
``Ord TxIn`` order by its encoder whatever the reading order.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.ledger.query import QueryFootprint
from vibe.cardano.consensus.shelley.network_protocol_version import ShelleyNodeToClientVersion
from vibe.cardano.consensus.shelley.query import (
    GetCBOR,
    GetUTxOByAddress,
    GetUTxOWhole,
    ShelleyBlockQuery,
)
from vibe.cardano.consensus.shelley.query_result import encode_shelley_result
from vibe.cardano.core_types import TxIn
from vibe.cardano.ledger.core.address import serialise_addr
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.core.tx_out import CompactTxOut
from vibe.cardano.storage.ledger_db.api import (
    NoPreviousQuery,
    PreviousQueryWasUpTo,
    RangeQueryPrevious,
)

__all__ = [
    "TraversingFilter",
    "answer_shelley_traversing_queries",
    "max_bound_version",
    "shelley_qf_traverse_tables_predicate",
]

type TraversingFilter = Callable[[ShelleyBlockQuery], Callable[[CompactTxOut], bool]]
"""``forall result'. BlockQuery (ShelleyBlock proto era) QFTraverseTables result' -> TxOut blk -> Bool``."""


def shelley_qf_traverse_tables_predicate(
    query: ShelleyBlockQuery,
) -> Callable[[CompactTxOut], bool]:
    """Which table outputs a traversing query keeps.

    ``GetUTxOByAddress addrs``: the output's address is one of ``addrs``.
    Haskell compares a decoded address (``Left addr``, the ``AddrHash28``
    forms) with the ``Addr`` set and a compact one (``Right cAddr``) with
    ``Set.map compactAddr addrs``, where ``compactAddr`` is ``serialiseAddr``
    (cardano-ledger Address.hs). Both come down to the output's serialised
    address (:meth:`CompactTxOut.compact_addr`, rebuilt for the
    ``AddrHash28`` forms) against the queried addresses re-serialised; the
    stored bytes of a compact address are compared as stored, as
    ``Right cAddr`` is. ``GetUTxOWhole``: every output. ``GetCBOR q``: ``q``'s.

    Haskell: ``shelleyQFTraverseTablesPredicate`` (S:1053-1076).
    """
    match query:
        case GetUTxOByAddress(addresses=addrs):
            compact_addr_set = frozenset(serialise_addr(a) for a in addrs)

            def check_addr(out: CompactTxOut) -> bool:
                return out.compact_addr() in compact_addr_set

            return check_addr
        case GetUTxOWhole():
            return lambda _out: True
        case GetCBOR(query=inner):
            return shelley_qf_traverse_tables_predicate(inner)
    raise TypeError(f"not a QFTraverseTables Shelley BlockQuery: {query!r}")


def answer_shelley_traversing_queries(
    era: CardanoEra,
    eject_tx_out: Callable[[CompactTxOut], CompactTxOut],
    filt: TraversingFilter,
    query: ShelleyBlockQuery,
    forker: Any,
) -> UTxO | bytes:
    """Answer a ``QFTraverseTables`` query of ``era`` by range-reading the forker's tables.

    ``eject_tx_out`` is the hard fork block's ``ejectHardForkTxOut idx`` and
    ``filt`` its ``queryLedgerGetTraversingFilter idx``
    (:mod:`vibe.cardano.consensus.hardfork.cardano.query_hf`). ``forker`` is a
    read-only forker (``roforker_range_read_tables``). ``GetCBOR q`` is the
    bytes of ``encodeShelleyResult maxBound q`` of ``q``'s answer
    (``mkSerialised``, ouroboros-network api/lib/Ouroboros/Network/Block.hs:470-471).
    The ``ExtLedgerCfg`` Haskell passes is not read by any case, so it is not
    a parameter.

    Haskell: ``answerShelleyTraversingQueries`` (S:1078-1139).
    """
    if query.footprint is not QueryFootprint.QFTraverseTables:
        raise TypeError(f"not a QFTraverseTables Shelley BlockQuery: {query!r}")
    match query:
        case GetUTxOByAddress() | GetUTxOWhole():
            return _loop(eject_tx_out, filt(query), forker)
        case GetCBOR(query=inner):
            # mkSerialised (encodeShelleyResult maxBound q') <$> ... (S:1104-1110).
            result = answer_shelley_traversing_queries(era, eject_tx_out, filt, inner, forker)
            return encode_shelley_result(max_bound_version(), era, inner, result)
    raise TypeError(f"not a QFTraverseTables Shelley BlockQuery: {query!r}")


def max_bound_version() -> ShelleyNodeToClientVersion:
    """``maxBound :: ShelleyNodeToClientVersion`` (``deriving Bounded``, NetworkProtocolVersion.hs:16-20)."""
    return max(ShelleyNodeToClientVersion, key=lambda v: v.value)


def _loop(
    eject_tx_out: Callable[[CompactTxOut], CompactTxOut],
    query_predicate: Callable[[CompactTxOut], bool],
    forker: Any,
) -> UTxO:
    """``loop queryPredicate NoPreviousQuery emptyUtxo`` (S:1130-1139).

    ``(extValues, k) <- roforkerRangeReadTables forker prev``; ``Nothing``
    (an empty chunk) returns the accumulator, ``Just k'`` continues from
    ``PreviousQueryWasUpTo k'`` with ``combUtxo acc (partial queryPredicate
    extValues)``.
    """
    acc: dict[TxIn, CompactTxOut] = {}
    prev: RangeQueryPrevious = NoPreviousQuery()
    while True:
        values, k = forker.roforker_range_read_tables(prev)
        if k is None:
            return UTxO(acc)
        # partial (S:1116-1128): Map.mapKeys ejTxIn $ Map.mapMaybeWithKey ...
        for tx_in, out in values.items():
            if query_predicate(out):
                acc[tx_in] = eject_tx_out(out)
        prev = PreviousQueryWasUpTo(k)
