"""ChainDB queries over the environment (the ones that need no chain selection).

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Query``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Query.hs,
cited below as ``Query.hs``). Plan module 6.7, part a (m7.6.7a). Each
function takes the :class:`~vibe.cardano.storage.chain_db.types.ChainDbEnv`,
as Haskell's take ``ChainDbEnv``; the ``ChainDB`` record (6.7b) wraps them in
``getEnv``, which raises ``ClosedDBError`` once the database is closed.

Effects: Haskell's ``STM`` reads are plain functions that read one
consistent snapshot under ``ChainDbEnv.lock``. Its ``m`` actions are plain
functions too: the ImmutableDB, VolatileDB and LedgerDB are synchronous
(decision C2), so the async wrappers belong to the record.

Not here: ``getIsValid`` (it reads the LedgerDB's previously applied set and
chain selection's ``cdbInvalid``; plan modules 6.7b and 6.6),
``getHeaderStateHistory`` (plan module 6.3b's LedgerDB call),
``waitForImmutableBlock`` (6.7b), ``getChainSelStarvation`` (6.6) and the
Peras queries (NEW in this pin; 11.2.4 runs no Peras, plan §7.2).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.anchored_fragment import AnchoredFragment
from vibe.cardano.network.block import (
    NO_MAX_SLOT_NO,
    MaxSlotNo,
    Origin,
    PointOrOrigin,
    max_slot_no_from_with_origin,
)
from vibe.cardano.network.blockfetch.consensus_interface import WithFingerprint
from vibe.cardano.storage.chain_db.api import ChainDbMissingBlock
from vibe.cardano.storage.chain_db.follower_impl import (
    get_any_block_component,
    get_any_known_block_component,
)
from vibe.cardano.storage.chain_db.types import ChainDbEnv
from vibe.cardano.storage.immutable_db.api import BlockComponent, BlockComponentSpec
from vibe.cardano.storage.immutable_db.api import (
    get_known_block_component as imm_get_known_block_component,
)
from vibe.cardano.storage.ledger_db.api import (
    GetForkerError,
    PointNotOnChain,
    PointTooOld,
    Statistics,
    Target,
    get_tip_statistics,
    open_read_only_forker,
)
from vibe.cardano.storage.volatile_db.api import get_is_member

__all__ = [
    "alloc_in_registry_read_only_forker_at_point",
    "get_any_block_component",
    "get_any_known_block",
    "get_any_known_block_component",
    "get_block_component",
    "get_current_chain",
    "get_current_chain_with_time",
    "get_current_ledger",
    "get_immutable_ledger",
    "get_is_fetched",
    "get_is_invalid_block",
    "get_max_slot_no",
    "get_past_ledger",
    "get_statistics",
    "get_tip_block",
    "get_tip_header",
    "get_tip_point",
    "must_exist",
    "open_read_only_forker_at_point",
    "with_read_only_forker_at_point",
]


#: The constructors of ``GetForkerError`` (a type alias, so not an ``isinstance`` target).
_FORKER_ERRORS = (PointNotOnChain, PointTooOld)


# ---------------------------------------------------------------------------
# The current chain (Query.hs:126-185)
# ---------------------------------------------------------------------------


def _take_volatile_suffix[H](k: int, frag: AnchoredFragment[H]) -> AnchoredFragment[H]:
    """``takeVolatileSuffix`` with an empty Peras weight snapshot: ``anchorNewest k``.

    Haskell: ``Ouroboros.Consensus.Peras.Weight.takeVolatileSuffix``
    (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Peras/Weight.hs:361-377),
    its ``Map.null`` branch. The other branch (``takeLongestSuffix`` by
    weight) is unreachable: 11.2.4 adds no Peras certificate, so the
    snapshot ``getPerasWeightSnapshot`` returns is always empty.
    """
    return frag.anchor_newest(k)


def get_current_chain(cdb: ChainDbEnv[Any, Any]) -> AnchoredFragment[Any]:
    """The newest ``k`` headers of ``cdbChain``, anchored at the newest immutable block.

    ``cdbChain`` may be longer than ``k`` until its oldest blocks are copied
    to the ImmutableDB; this never is. It is shorter when the whole chain is,
    or after the VolatileDB lost blocks; then its anchor is the ImmutableDB
    tip, never anything older.

    Haskell: ``getCurrentChain`` (Query.hs:141-151) and ``getCurrentChainLike``
    (:170-185).
    """
    with cdb.lock:
        frag = cdb.chain.without_time
    return _take_volatile_suffix(cdb.security_param.max_rollbacks, frag)


def get_current_chain_with_time(cdb: ChainDbEnv[Any, Any]) -> AnchoredFragment[Any]:
    """``get_current_chain`` over the headers with their slot times (``icWithTime``).

    Haskell: ``getCurrentChainWithTime`` (Query.hs:153-165).
    """
    with cdb.lock:
        frag = cdb.chain.with_time
    return _take_volatile_suffix(cdb.security_param.max_rollbacks, frag)


# ---------------------------------------------------------------------------
# The tip (Query.hs:192-235)
# ---------------------------------------------------------------------------


def get_tip_point(cdb: ChainDbEnv[Any, Any]) -> PointOrOrigin:
    """The head point of ``cdbChain``: its newest header, or its anchor when empty.

    Haskell: ``getTipPoint`` (Query.hs:230-235).
    """
    with cdb.lock:
        return cdb.chain.without_time.head_point()


def get_tip_block(cdb: ChainDbEnv[Any, Any]) -> Any | None:
    """The block at :func:`get_tip_point`, or ``None`` at genesis; a missing block raises.

    Haskell: ``getTipBlock`` (Query.hs:192-204), ``getAnyKnownBlock``.
    """
    tip = get_tip_point(cdb)
    if isinstance(tip, Origin):
        return None
    return get_any_known_block(
        cdb.immutable_db, cdb.volatile_db, RealPoint(slot=tip.slot, hash=tip.hash)
    )


def get_tip_header(cdb: ChainDbEnv[Any, Any]) -> Any | None:
    """The newest header of ``cdbChain``; when the fragment is empty, the ImmutableDB tip's header.

    An empty fragment anchored after genesis means the VolatileDB holds
    nothing on the chain, so the tip is the ImmutableDB tip; its header is
    read from the ImmutableDB by the anchor's point (not "the block at the
    tip", which may have moved on since).

    Haskell: ``getTipHeader`` (Query.hs:206-228).
    """
    with cdb.lock:
        frag = cdb.chain.without_time
    if not frag.null():
        return frag.head()
    anchor_point = frag.anchor_point()
    if isinstance(anchor_point, Origin):
        return None
    return imm_get_known_block_component(
        cdb.immutable_db,
        BlockComponent.GET_HEADER,
        RealPoint(slot=anchor_point.slot, hash=anchor_point.hash),
    )


# ---------------------------------------------------------------------------
# Blocks (Query.hs:237-310)
# ---------------------------------------------------------------------------


def get_block_component(
    cdb: ChainDbEnv[Any, Any], component: BlockComponentSpec, point: RealPoint
) -> Any | None:
    """``component`` of the block at ``point``, from the VolatileDB or the ImmutableDB, or ``None``.

    Haskell: ``getBlockComponent`` (Query.hs:237-244) = ``getAnyBlockComponent``.
    """
    return get_any_block_component(cdb.immutable_db, cdb.volatile_db, component, point)


def _queue_member(cdb: ChainDbEnv[Any, Any]) -> Callable[[RealPoint], bool]:
    """``memberChainSelQueue``; an absent queue (before chain selection, 6.6) is empty."""
    queue = cdb.chain_sel_queue
    if queue is None:
        return lambda _pt: False
    return queue.member


def get_is_fetched(cdb: ChainDbEnv[Any, Any]) -> Callable[[PointOrOrigin], bool]:
    """Whether a block is in the VolatileDB or queued for chain selection (genesis: never).

    Haskell: ``getIsFetched`` (Query.hs:246-256).
    """
    with cdb.lock:
        check_queue = _queue_member(cdb)
        check_vol_db = get_is_member(cdb.volatile_db)

    def is_fetched(pt: PointOrOrigin) -> bool:
        if isinstance(pt, Origin):
            return False
        return check_queue(RealPoint(slot=pt.slot, hash=pt.hash)) or check_vol_db(pt.hash)

    return is_fetched


def get_is_invalid_block(cdb: ChainDbEnv[Any, Any]) -> WithFingerprint[Callable[[bytes], Any]]:
    """A lookup of ``cdbInvalid``'s reasons by hash, with its fingerprint.

    Haskell: ``getIsInvalidBlock`` (Query.hs:258-264),
    ``fmap (fmap (fmap invalidBlockReason) . flip Map.lookup)``.
    """
    with cdb.lock:
        invalid = cdb.invalid
    m = invalid.forget_fingerprint

    def lookup(h: bytes) -> Any | None:
        info = m.get(h)
        return None if info is None else info.invalid_block_reason

    return WithFingerprint(lookup, invalid.get_fingerprint)


def get_max_slot_no(cdb: ChainDbEnv[Any, Any]) -> MaxSlotNo:
    """The highest slot of the chain's head, the VolatileDB and the chain selection queue.

    All three are needed even with a full VolatileDB, which may have been
    damaged: with blocks 1-10 in the ImmutableDB and only 9' in the
    VolatileDB, the empty chain's anchor (10) is the maximum.

    Haskell: ``getMaxSlotNo`` (Query.hs:290-310).
    """
    with cdb.lock:
        cur_chain_max = max_slot_no_from_with_origin(cdb.chain.without_time.head_slot())
        vol_max = cdb.volatile_db.get_max_slot_no()
        queue = cdb.chain_sel_queue
        queued_max = NO_MAX_SLOT_NO if queue is None else queue.get_max_slot_no()
    return max(cur_chain_max, vol_max, queued_max)


# ---------------------------------------------------------------------------
# Ledger states and forkers (Query.hs:312-368)
# ---------------------------------------------------------------------------


def get_current_ledger(cdb: ChainDbEnv[Any, Any]) -> Any:
    """Haskell: ``getCurrentLedger = LedgerDB.getVolatileTip . cdbLedgerDB`` (Query.hs:312-314)."""
    return cdb.ledger_db.get_volatile_tip()


def get_immutable_ledger(cdb: ChainDbEnv[Any, Any]) -> Any:
    """Haskell: ``getImmutableLedger = LedgerDB.getImmutableTip . cdbLedgerDB`` (Query.hs:316-318)."""
    return cdb.ledger_db.get_immutable_tip()


def get_past_ledger(cdb: ChainDbEnv[Any, Any], point: PointOrOrigin) -> Any | None:
    """The ledger state at ``point``, ``None`` unless it is among the last ``k`` of the chain.

    Haskell: ``getPastLedger = LedgerDB.getPastLedgerState . cdbLedgerDB`` (Query.hs:320-329).
    """
    return cdb.ledger_db.get_past_ledger_state(point)


def open_read_only_forker_at_point(cdb: ChainDbEnv[Any, Any], target: Target) -> Any:
    """Haskell: ``openReadOnlyForkerAtPoint = LedgerDB.openReadOnlyForker . cdbLedgerDB`` (Query.hs:347-352)."""
    return open_read_only_forker(cdb.ledger_db, target)


def alloc_in_registry_read_only_forker_at_point(
    cdb: ChainDbEnv[Any, Any], target: Target, registry: Any
) -> GetForkerError | tuple[Any, Any]:
    """Open a read-only forker owned by ``registry``; on an error release the key and return it.

    Haskell: ``allocInRegistryReadOnlyForkerAtPoint`` (Query.hs:331-345).
    """

    def free(res: Any) -> None:
        if not isinstance(res, _FORKER_ERRORS):
            res.roforker_close()

    key, forker = registry.allocate(lambda _rid: open_read_only_forker_at_point(cdb, target), free)
    if isinstance(forker, _FORKER_ERRORS):
        registry.release(key)
        return forker
    return key, forker


@contextmanager
def with_read_only_forker_at_point(cdb: ChainDbEnv[Any, Any], target: Target) -> Iterator[Any]:
    """Open a read-only forker (or its error) for the block; close the forker after it.

    Haskell: ``withReadOnlyForkerAtPoint`` (Query.hs:354-365), a ``bracket``.
    """
    res = open_read_only_forker_at_point(cdb, target)
    try:
        yield res
    finally:
        if not isinstance(res, _FORKER_ERRORS):
            res.roforker_close()


def get_statistics(cdb: ChainDbEnv[Any, Any]) -> Statistics:
    """Haskell: ``getStatistics = LedgerDB.getTipStatistics . cdbLedgerDB`` (Query.hs:367-368)."""
    return get_tip_statistics(cdb.ledger_db)


# ---------------------------------------------------------------------------
# Low-level block lookups (Query.hs:536-626)
# ---------------------------------------------------------------------------


def get_any_known_block(immutable_db: Any, volatile_db: Any, point: RealPoint) -> Any:
    """The block at ``point``, which must exist (``ChainDbMissingBlock`` otherwise).

    Haskell: ``getAnyKnownBlock`` (Query.hs:542-553) = ``getAnyKnownBlockComponent GetBlock``.
    """
    return get_any_known_block_component(
        immutable_db, volatile_db, BlockComponent.GET_BLOCK, point
    )


def must_exist(point: RealPoint, b: Any | None) -> ChainDbMissingBlock | Any:
    """``Left (ChainDbMissingBlock p)`` for ``Nothing``, the value otherwise.

    Haskell: ``mustExist`` (Query.hs:624-626). The ``Either`` is the
    exception or the value; :func:`get_any_known_block_component` raises the
    exception.
    """
    if b is None:
        return ChainDbMissingBlock(point)
    return b
