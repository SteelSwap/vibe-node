"""ChainDB queries over the environment.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Query``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Query.hs,
cited below as ``Query.hs``). Plan module 6.7, parts a and b (m7.6.7a,
m7.6.7b). Each function takes the
:class:`~vibe.cardano.storage.chain_db.types.ChainDbEnv`, as Haskell's take
``ChainDbEnv``; the ``ChainDB`` record (:mod:`.impl`) wraps them in
``getEnv``, which raises ``ClosedDBError`` once the database is closed.

Effects: Haskell's ``STM`` reads are plain functions. ``cdbChain`` is a
``vibe.core.stm`` ``TVar`` (m7.6.9c): the queries that read only it
(:func:`get_current_chain`, :func:`get_current_chain_with_time`,
:func:`get_tip_point`) and :func:`get_max_slot_no` take an optional
``vibe.core.stm`` transaction and then read it inside that transaction, so
a caller's ``STM`` block (the block-fetch decision loop's) is invalidated by,
and wakes at, the next chain switch. Without one, a read of ``cdbChain``
alone is lock-free (``ChainVar.read``: one committed value), so
``get_current_chain`` may run inside the LedgerDB's publish section (it is
the LedgerDB's ``GetVolatileSuffix``, ``mkLedgerDbGetVolatileSuffix``) and
takes no ChainDB lock; a read of several TVars takes the ``cdbChain`` lock
for one consistent snapshot. Its ``m`` actions are plain functions too: the
ImmutableDB, VolatileDB and LedgerDB are synchronous (decision C2), so the
async wrappers belong to the record. :func:`wait_for_immutable_block`, the
one query that waits, is a coroutine.

Not here: the Peras queries and ``getTimeResolutionContext`` (NEW in this
pin; 11.2.4 runs no Peras, plan §7.2).
"""

# Haskell counterpart: Ouroboros.Consensus.Storage.ChainDB.Impl.Query. An
# implementation module, not a plan §2.2 contract, so no ``__haskell_api__`` marker.

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.anchored_fragment import AnchoredFragment
from vibe.cardano.network.block import (
    MaxSlotNo,
    Origin,
    PointOrOrigin,
    max_slot_no_from_with_origin,
)
from vibe.cardano.network.blockfetch.consensus_interface import (
    ChainSelStarvation,
    WithFingerprint,
)
from vibe.cardano.storage.chain_db.api import ChainDbMissingBlock
from vibe.cardano.storage.chain_db.chain_sel_types import (
    get_max_slot_no_chain_sel_queue,
    member_chain_sel_queue,
)
from vibe.cardano.storage.chain_db.follower_impl import (
    get_any_block_component,
    get_any_known_block_component,
)
from vibe.cardano.storage.chain_db.types import ChainDbEnv
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    BlockComponentSpec,
    SeekBlockError,
)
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
from vibe.core import stm

__all__ = [
    "alloc_in_registry_read_only_forker_at_point",
    "get_any_block_component",
    "get_any_known_block",
    "get_any_known_block_component",
    "get_block_component",
    "get_current_chain",
    "get_current_chain_and_header_state_history",
    "get_current_chain_with_time",
    "get_chain_sel_starvation",
    "get_current_ledger",
    "get_header_state_history",
    "get_immutable_ledger",
    "get_is_fetched",
    "get_is_invalid_block",
    "get_is_valid",
    "get_max_slot_no",
    "get_past_ledger",
    "get_statistics",
    "get_tip_block",
    "get_tip_header",
    "get_tip_point",
    "must_exist",
    "open_read_only_forker_at_point",
    "wait_for_immutable_block",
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


def _read_chain(cdb: ChainDbEnv[Any, Any], tx: stm.Transaction | None) -> Any:
    """``readTVar cdbChain``: in ``tx`` when one is given, else the committed value."""
    cvar = cdb.cdb_chain
    return cvar.read() if tx is None else cvar.read_stm(tx)


def get_current_chain(
    cdb: ChainDbEnv[Any, Any], tx: stm.Transaction | None = None
) -> AnchoredFragment[Any]:
    """The newest ``k`` headers of ``cdbChain``, anchored at the newest immutable block.

    ``cdbChain`` may be longer than ``k`` until its oldest blocks are copied
    to the ImmutableDB; this never is. It is shorter when the whole chain is,
    or after the VolatileDB lost blocks; then its anchor is the ImmutableDB
    tip, never anything older.

    Lock-free: it is the LedgerDB's volatile-suffix criterion, read inside
    the LedgerDB's publish section (:func:`.impl.mk_ledger_db_get_volatile_suffix`).
    With ``tx`` it reads ``cdbChain`` in that ``vibe.core.stm`` transaction.

    Haskell: ``getCurrentChain`` (Query.hs:141-151) and ``getCurrentChainLike``
    (:170-185).
    """
    frag = _read_chain(cdb, tx).ic_without_time
    return _take_volatile_suffix(cdb.security_param.max_rollbacks, frag)


def get_current_chain_with_time(
    cdb: ChainDbEnv[Any, Any], tx: stm.Transaction | None = None
) -> AnchoredFragment[Any]:
    """``get_current_chain`` over the headers with their slot times (``icWithTime``).

    Haskell: ``getCurrentChainWithTime`` (Query.hs:153-165).
    """
    frag = _read_chain(cdb, tx).ic_with_time
    return _take_volatile_suffix(cdb.security_param.max_rollbacks, frag)


# ---------------------------------------------------------------------------
# The tip (Query.hs:192-235)
# ---------------------------------------------------------------------------


def get_tip_point(cdb: ChainDbEnv[Any, Any], tx: stm.Transaction | None = None) -> PointOrOrigin:
    """The head point of ``cdbChain``: its newest header, or its anchor when empty.

    Haskell: ``getTipPoint`` (Query.hs:230-235).
    """
    return _read_chain(cdb, tx).ic_without_time.head_point()  # type: ignore[no-any-return]


def get_tip_block(cdb: ChainDbEnv[Any, Any]) -> Any | None:
    """The block at :func:`get_tip_point`, or ``None`` at genesis; a missing block raises.

    Haskell: ``getTipBlock`` (Query.hs:192-204), ``getAnyKnownBlock``.
    """
    tip = get_tip_point(cdb)
    if isinstance(tip, Origin):
        return None
    return get_any_known_block(
        cdb.cdb_immutable_db, cdb.cdb_volatile_db, RealPoint(slot=tip.slot, hash=tip.hash)
    )


def get_tip_header(cdb: ChainDbEnv[Any, Any]) -> Any | None:
    """The newest header of ``cdbChain``; when the fragment is empty, the ImmutableDB tip's header.

    An empty fragment anchored after genesis means the VolatileDB holds
    nothing on the chain, so the tip is the ImmutableDB tip; its header is
    read from the ImmutableDB by the anchor's point (not "the block at the
    tip", which may have moved on since).

    Haskell: ``getTipHeader`` (Query.hs:206-228).
    """
    frag = cdb.cdb_chain.read().ic_without_time
    if not frag.null():
        return frag.head()
    anchor_point = frag.anchor_point()
    if isinstance(anchor_point, Origin):
        return None
    return imm_get_known_block_component(
        cdb.cdb_immutable_db,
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
    return get_any_block_component(cdb.cdb_immutable_db, cdb.cdb_volatile_db, component, point)


def get_is_fetched(cdb: ChainDbEnv[Any, Any]) -> Callable[[PointOrOrigin], bool]:
    """Whether a block is in the VolatileDB or queued for chain selection (genesis: never).

    Haskell: ``getIsFetched`` (Query.hs:246-256).
    """
    with cdb.cdb_chain.lock:
        check_queue = member_chain_sel_queue(cdb.cdb_chain_sel_queue)
        check_vol_db = get_is_member(cdb.cdb_volatile_db)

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
    invalid = cdb.cdb_invalid.read()
    m = invalid.forget_fingerprint

    def lookup(h: bytes) -> Any | None:
        info = m.get(h)
        return None if info is None else info.invalid_block_reason

    return WithFingerprint(lookup, invalid.get_fingerprint)


def get_chain_sel_starvation(cdb: ChainDbEnv[Any, Any]) -> ChainSelStarvation:
    """Haskell: ``getChainSelStarvation CDB{..} = readTVar cdbChainSelStarvation`` (Query.hs:266-271)."""
    return cdb.cdb_chain_sel_starvation.read()


def get_is_valid(cdb: ChainDbEnv[Any, Any]) -> Callable[[RealPoint], bool | None]:
    """Known validity: ``False`` for an invalid hash, ``True`` for a previously applied point, else ``None``.

    A block cannot be both invalid and previously applied, so the order of
    the two checks does not matter, nor whether the two published sets are
    read in one step (each read is one reference).

    Haskell: ``getIsValid`` (Query.hs:273-288).
    """
    prev_applied = cdb.cdb_ledger_db.get_prev_applied()
    invalid = cdb.cdb_invalid.read().forget_fingerprint

    def is_valid(pt: RealPoint) -> bool | None:
        if pt.hash in invalid:
            return False
        if pt in prev_applied:
            return True
        return None

    return is_valid


def get_max_slot_no(cdb: ChainDbEnv[Any, Any], tx: stm.Transaction | None = None) -> MaxSlotNo:
    """The highest slot of the chain's head, the VolatileDB and the chain selection queue.

    All three are needed even with a full VolatileDB, which may have been
    damaged: with blocks 1-10 in the ImmutableDB and only 9' in the
    VolatileDB, the empty chain's anchor (10) is the maximum.

    With ``tx``, ``cdbChain`` is read in that ``vibe.core.stm`` transaction
    (the VolatileDB and the queue are not ``TVar`` s).

    Haskell: ``getMaxSlotNo`` (Query.hs:290-310).
    """
    with cdb.cdb_chain.lock:
        cur_chain_max = max_slot_no_from_with_origin(
            _read_chain(cdb, tx).ic_without_time.head_slot()
        )
        vol_max = cdb.cdb_volatile_db.get_max_slot_no()
        queued_max = get_max_slot_no_chain_sel_queue(cdb.cdb_chain_sel_queue)
    return max(cur_chain_max, vol_max, queued_max)


# ---------------------------------------------------------------------------
# Ledger states and forkers (Query.hs:312-368)
# ---------------------------------------------------------------------------


def get_current_ledger(cdb: ChainDbEnv[Any, Any]) -> Any:
    """Haskell: ``getCurrentLedger = LedgerDB.getVolatileTip . cdbLedgerDB`` (Query.hs:312-314)."""
    return cdb.cdb_ledger_db.get_volatile_tip()


def get_immutable_ledger(cdb: ChainDbEnv[Any, Any]) -> Any:
    """Haskell: ``getImmutableLedger = LedgerDB.getImmutableTip . cdbLedgerDB`` (Query.hs:316-318)."""
    return cdb.cdb_ledger_db.get_immutable_tip()


def get_past_ledger(cdb: ChainDbEnv[Any, Any], point: PointOrOrigin) -> Any | None:
    """The ledger state at ``point``, ``None`` unless it is among the last ``k`` of the chain.

    Haskell: ``getPastLedger = LedgerDB.getPastLedgerState . cdbLedgerDB`` (Query.hs:320-329).
    """
    return cdb.cdb_ledger_db.get_past_ledger_state(point)


def get_header_state_history(cdb: ChainDbEnv[Any, Any]) -> Any:
    """Haskell: ``getHeaderStateHistory = LedgerDB.getHeaderStateHistory . cdbLedgerDB`` (Query.hs:187-190)."""
    return cdb.cdb_ledger_db.get_header_state_history()


def get_current_chain_and_header_state_history(cdb: ChainDbEnv[Any, Any]) -> tuple[Any, Any]:
    """``getCurrentChain`` and ``getHeaderStateHistory`` of one selection, as one ``atomically`` reads them.

    The chain-sync client's ``findIntersection`` reads the two in one
    transaction (ouroboros-consensus
    ``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client.hs:1050-1056``),
    so the fragment it offers and the header states it validates from are
    always of the same selection. ``switchTo`` commits the LedgerDB and
    writes ``cdbChain`` inside the ``cdbChain`` lock (``FollowerEnv.lock``,
    :func:`~vibe.cardano.storage.chain_db.chain_sel.switch_to`), so both
    reads taken under that lock see one selection; the LedgerDB's volatile
    suffix has the length of ``getCurrentChain``
    (:func:`~vibe.cardano.storage.chain_db.impl.mk_ledger_db_get_volatile_suffix`).
    Only the references are read under the lock; the history is built from
    the sequence read there, after it is released
    (:meth:`~vibe.cardano.storage.ledger_db.v2.impl.V2LedgerDB.header_state_history_reader`).

    vibe-only: Haskell has no such ChainDB function; its pair is the
    caller's own ``atomically $ (,) <$> getCurrentChain <*> getHeaderStateHistory``.
    """
    with cdb.cdb_chain.lock:
        frag = get_current_chain(cdb)
        build = cdb.cdb_ledger_db.header_state_history_reader()
    return frag, build()


def open_read_only_forker_at_point(cdb: ChainDbEnv[Any, Any], target: Target) -> Any:
    """Haskell: ``openReadOnlyForkerAtPoint = LedgerDB.openReadOnlyForker . cdbLedgerDB`` (Query.hs:347-352)."""
    return open_read_only_forker(cdb.cdb_ledger_db, target)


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
    return get_tip_statistics(cdb.cdb_ledger_db)


# ---------------------------------------------------------------------------
# waitForImmutableBlock (Query.hs:488-534)
# ---------------------------------------------------------------------------


async def wait_for_immutable_block(cdb: ChainDbEnv[Any, Any], target: RealPoint) -> RealPoint:
    """Wait until the ImmutableDB tip's slot reaches ``target``'s, then the block there or next.

    Waits while the ImmutableDB tip is ``Origin`` or older than
    ``target.slot``; then returns the point of the block at
    ``target``'s slot or, if that slot is empty, of the next occupied one
    (``getBlockAtOrAfterPoint``). Haskell's ``Either`` is never ``Left``:
    a ``SeekBlockError`` there is its ``error "Impossible: ..."``, raised
    here as an ``AssertionError`` with the same text.

    Python shape: the ImmutableDB has no STM tip to ``retry`` on, so the
    wait is ``ChainVar.wait_async`` on ``cdbChain``: every ChainDB append is
    followed by ``removeFromChain``'s ``cdbChain`` write, and the wait
    re-checks every second, so an appender outside the ChainDB is seen too.

    Haskell: ``waitForImmutableBlock`` (Query.hs:488-534).
    """
    imm = cdb.cdb_immutable_db

    def ready(_ic: Any) -> bool | None:
        tip = imm.get_tip()
        if isinstance(tip, Origin):
            return None  # ``Origin -> retry``
        return True if tip.slot_no >= target.slot else None

    await cdb.cdb_chain.wait_async(ready)
    res = imm.get_block_at_or_after_point(target)
    if isinstance(res, SeekBlockError):
        raise AssertionError(
            f"Impossible: waitForImmutableBlock called on {target!r} returned {res!r}."
            " The ImmutableDB could have been concurrently truncated."
        )
    return res  # type: ignore[no-any-return]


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
