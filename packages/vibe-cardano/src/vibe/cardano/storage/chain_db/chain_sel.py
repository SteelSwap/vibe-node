"""Chain selection: add a block to the ChainDB and adopt the best valid chain through it.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.ChainSel``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/ChainSel.hs,
``CS`` below), ouroboros-consensus 5.5.0.0 (88ae3dbc). Plan module 6.6 (m7.6.6a):
the generic part, no Cardano code (the Cardano instantiation is 6.6b).

Ported, in Haskell order: ``initialChainSelection`` (CS:115-290),
``addBlockAsync`` (CS:292-300), ``triggerChainSelectionAsync``
(CS:333-340), ``chainSelSync`` (CS:342-485: the ``ChainSelReprocessLoEBlocks``
arm CS:377-418 and the ``ChainSelAddBlock`` arm CS:419-485),
``olderThanImmTip`` (CS:572-586), ``chainSelectionForBlock`` (CS:618-705),
``constructPreferableCandidates`` (CS:707-882) with its ``sanitizeLoEFrag``
(CS:795-806) and ``trimToLoE`` (CS:808-850), ``switchTo`` (CS:884-1028),
``getKnownHeaderThroughCache`` (CS:1030-1041), ``ChainSelEnv`` and
``mkChainSelEnv`` (CS:1044-1105), ``chainSelection`` (CS:1115-1265),
``validateCandidate`` (CS:1267-1370), ``isPipelineable`` (CS:1381-1394),
``ignoreInvalid``, ``ignoreInvalidSuc`` and ``compareChainDiffs``
(CS:1401-1443).

The Limit on Eagerness (M7.6.10, Genesis mode: docs/development/genesis-mode.md)
is ported whole: ``cdbLoE`` is read once per candidate construction, every
candidate is trimmed to the LoE **before** the preference filter, initial
chain selection keeps at most ``k`` blocks past the ImmutableDB tip when the
LoE is enabled, and ``ChainSelReprocessLoEBlocks`` reprocesses the blocks the
LoE postponed. With ``LoEDisabled`` (the default, and the running node's value
until module 19d wires Genesis mode) every path is the identity and chain
selection behaves exactly as before.

Not ported (NEW, plan §7.2): Peras (``ChainSelAddPerasCert``, the weight
snapshot: it is empty in 11.2.4, so a fragment's weight is its length and the
weight boost of a select view is 0).

Python shape (storage gap entries "ChainSel runs one block at a time under
``chain_sel_lock``" and "ChainDB and LedgerDB publish state through one
immutable snapshot swap, not STM"):

* the STM transactions over ``cdbChain``, ``cdbTentativeHeader`` and
  ``cdbFollowers`` are sections under ``FollowerEnv.lock``; the other TVars
  are :class:`~vibe.cardano.storage.chain_db.chain_sel_types.Var` s;
* :func:`chain_sel_sync` holds the L0 ``chain_sel_lock`` (``v2/locks.py``),
  so chain selection runs one block at a time. ``copyToImmutableDB`` and
  garbage collection do not take it (neither in Haskell nor here): they run
  concurrently with chain selection, on their own threads
  (``background.launch_bg_tasks``);
* the functions that may enact a punishment are ``async``
  (``InvalidBlockPunishment.enact`` is); everything else they call (the
  VolatileDB, the LedgerDB, the followers) is synchronous;
* ``switchTo``'s transaction is the LedgerDB's ``PublishTxn`` inside one
  section under ``FollowerEnv.lock`` (the ``cdbChain`` lock): ``cdbChain``
  is read in that section, the forker's sequence is staged in the
  transaction, and its ``on_commit`` action writes ``cdbChain``, clears the
  tentative header and switches the followers right after the swap
  (decision C3). A concurrent ``copyToImmutableDB`` (which writes
  ``cdbChain`` under the same lock) therefore lands wholly before the read
  or wholly after the publish, as with Haskell's one STM transaction.
"""

# Haskell counterpart: Ouroboros.Consensus.Storage.ChainDB.Impl.ChainSel. An
# implementation module, not a plan §2.2 contract, so no ``__haskell_api__`` marker.

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cmp_to_key
from typing import Any, Protocol

from vibe.cardano.consensus.block.real_point import (
    RealPoint,
    block_real_point,
    header_real_point,
    real_point_to_point,
)
from vibe.cardano.consensus.block.supports_diffusion_pipelining import (
    BlockSupportsDiffusionPipelining,
    update_tentative_header_state,
)
from vibe.cardano.consensus.protocol.abstract import (
    SecurityParam,
    ShouldSwitch,
    ShouldSwitchOutcome,
)
from vibe.cardano.consensus.util.anchored_fragment import (
    compare_anchored_fragments,
    prefer_anchored_candidate,
)
from vibe.cardano.network.anchored_fragment import AnchoredFragment, AnchorOrGenesis
from vibe.cardano.network.block import (
    ChainHash,
    Origin,
    Point,
    PointOrOrigin,
    point_hash,
)
from vibe.cardano.network.blockfetch.consensus_interface import (
    ChainSelStarvation,
    Fingerprint,
    WithFingerprint,
)
from vibe.cardano.storage.chain_db import block_cache as BlockCacheM
from vibe.cardano.storage.chain_db import chain_diff as Diff
from vibe.cardano.storage.chain_db import paths as Paths
from vibe.cardano.storage.chain_db.api import (
    LOE_DISABLED,
    AddBlockPromise,
    ChainSelectionPromise,
    InvalidBlockPunishment,
    Invalidity,
    LoE,
    LoEDisabled,
    LoEEnabled,
    SuccesfullyAddedBlock,
)
from vibe.cardano.storage.chain_db.block_cache import BlockCache
from vibe.cardano.storage.chain_db.chain_diff import ChainDiff
from vibe.cardano.storage.chain_db.chain_sel_types import (
    PIPELINING_NOT_TRACED,
    AddBlockTraceEvent,
    AddBlockValidation,
    AddedBlockToVolatileDB,
    AddedToCurrentChain,
    ChainSelAddBlock,
    ChainSelectionLoEDebug,
    ChainSelMessage,
    ChainSelQueue,
    ChainSelReprocessLoEBlocks,
    ChainVar,
    ChangingSelection,
    FallingEdgeWith,
    IgnoreBlockAlreadyInVolatileDB,
    IgnoreBlockOlderThanImmTip,
    IgnoreInvalidBlock,
    InitChainSelValidation,
    InternalChain,
    InvalidBlock,
    InvalidBlockInfo,
    InvalidBlocks,
    OutdatedTentativeHeader,
    PipeliningEvent,
    RisingEdge,
    SelectionChangedInfo,
    SetTentativeHeader,
    StoreButDontChange,
    SwitchedToAFork,
    TrapTentativeHeader,
    TryAddToCurrentChain,
    TrySwitchToAFork,
    UpdateLedgerDbTraceEvent,
    ValidCandidate,
    Var,
    WeightedSelectView,
    add_block_to_add,
    add_reprocess_loe_blocks,
)
from vibe.cardano.storage.chain_db.follower import ChainType
from vibe.cardano.storage.chain_db.follower_impl import FollowerEnv, FollowerHandle
from vibe.cardano.storage.chain_db.query import get_current_chain, get_tip_point
from vibe.cardano.storage.immutable_db.api import BlockComponent, get_tip_anchor
from vibe.cardano.storage.ledger_db.api import (
    AnnLedgerError,
    ValidateExceededRollBack,
    ValidateLedgerError,
    ValidateSuccessful,
)
from vibe.cardano.storage.ledger_db.v2.locks import LockLevel, ordered
from vibe.cardano.storage.volatile_db.api import get_is_member, get_known_block_component
from vibe.core.resource_registry import MaskedLock

__all__ = [
    "ChainSelConfig",
    "ChainSelDb",
    "ChainSelEnv",
    "FullyValid",
    "ValidPrefix",
    "add_block_async",
    "chain_sel_sync",
    "chain_selection",
    "chain_selection_for_block",
    "compare_chain_diffs",
    "construct_preferable_candidates",
    "get_known_header_through_cache",
    "ignore_invalid",
    "ignore_invalid_suc",
    "initial_chain_selection",
    "is_pipelineable",
    "mk_chain_sel_env",
    "older_than_imm_tip",
    "sanitize_loe_frag",
    "switch_to",
    "trigger_chain_selection_async",
    "trim_to_loe",
    "validate_candidate",
]


# ---------------------------------------------------------------------------
# What chain selection needs from the block type and the ChainDB
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChainSelConfig:
    """The block-type dictionaries chain selection uses (``TopLevelConfig blk`` and the classes).

    Attributes:
        k: ``maxRollbacks (configSecurityParam cfg)``.
        block_config: ``configBlock cfg``.
        select_view: ``selectView bcfg hdr`` (``BlockSupportsProtocol``,
            SupportsProtocol.hs:53-62), with ``bcfg`` passed first.
        compare_select_views: ``compare`` on select views (for sorting:
            ``compareAnchoredFragments``), ``-1``/``0``/``1``.
        prefer_candidate: ``preferCandidate (projectChainOrderConfig ...)``
            on two select views (``ChainOrder``, Abstract.hs).
        header_to_is_ebb: ``headerToIsEBB`` (``GetHeader``).
        get_header: ``getHeader`` of a block.
        pipelining: the ``BlockSupportsDiffusionPipelining`` dictionary.
        mk_header_with_time: ``mkHeaderWithTime lcfg (ledgerState st)`` with
            ``st`` the ``ExtLedgerState`` the forker or LedgerDB returns.
        slot_to_epoch: ``History.slotToEpoch'`` run against
            ``hardForkSummary lcfg (ledgerState st)``: ``(epoch, slot in epoch)``.
        inspect_ledger: ``inspectLedger cfg (ledgerState old) (ledgerState new)``;
            the default reports nothing (``InspectLedger``'s default).
    """

    k: int
    block_config: Any
    select_view: Callable[[Any, Any], Any]
    compare_select_views: Callable[[Any, Any], int]
    prefer_candidate: Callable[[Any, Any], ShouldSwitchOutcome[Any]]
    header_to_is_ebb: Callable[[Any], bool]
    get_header: Callable[[Any], Any]
    pipelining: BlockSupportsDiffusionPipelining[Any, Any, Any]
    mk_header_with_time: Callable[[Any, Any], Any]
    slot_to_epoch: Callable[[Any, int], tuple[int, int]]
    inspect_ledger: Callable[[Any, Any], Sequence[Any]] = lambda _old, _new: ()

    def sv(self, hdr: Any) -> Any:
        """``selectView bcfg`` partially applied."""
        return self.select_view(self.block_config, hdr)


class ChainSelDb(Protocol):
    """The ``ChainDbEnv`` fields (``CDB {..}``) chain selection reads.

    ``cdb_chain`` carries ``cdbTentativeHeader`` and ``cdbFollowers`` too, in
    its :class:`FollowerEnv`; ``security_param`` is ``configSecurityParam
    cdbTopLevelConfig`` (``Query.getCurrentChain`` reads it).
    :class:`~vibe.cardano.storage.chain_db.types.ChainDbEnv` is the one
    record that satisfies it.

    Haskell: ``data ChainDbEnv m blk = CDB {..}`` (Types.hs:295-410).
    """

    cdb_immutable_db: Any
    cdb_volatile_db: Any
    cdb_ledger_db: Any
    cdb_chain: ChainVar[Any]
    cdb_tentative_state: Var[Any]
    cdb_invalid: Var[WithFingerprint[InvalidBlocks]]
    cdb_top_level_config: ChainSelConfig
    cdb_tracer: Callable[[Any], None]
    cdb_chain_sel_queue: ChainSelQueue
    cdb_chain_sel_starvation: Var[ChainSelStarvation]
    cdb_chain_sel_lock: threading.Lock
    cdb_loe: Callable[[], LoE[AnchoredFragment[Any]]]
    security_param: SecurityParam


# ---------------------------------------------------------------------------
# Helpers (CS:1401-1443)
# ---------------------------------------------------------------------------


def ignore_invalid[A](
    invalid: InvalidBlocks, getter: Callable[[bytes], A | None]
) -> Callable[[bytes], A | None]:
    """``getter``, answering ``None`` for a block known to be invalid.

    Haskell: ``ignoreInvalid`` (CS:1401-1409).
    """

    def get(h: bytes) -> A | None:
        if h in invalid:
            return None
        return getter(h)

    return get


def ignore_invalid_suc(
    invalid: InvalidBlocks, succs_of: Callable[[ChainHash], frozenset[bytes]]
) -> Callable[[ChainHash], frozenset[bytes]]:
    """``succsOf`` without the successors known to be invalid.

    Haskell: ``ignoreInvalidSuc`` (CS:1413-1420).
    """

    def succs(h: ChainHash) -> frozenset[bytes]:
        return frozenset(s for s in succs_of(h) if s not in invalid)

    return succs


def compare_chain_diffs(
    cfg: ChainSelConfig, cur_chain: AnchoredFragment[Any], d1: ChainDiff[Any], d2: ChainDiff[Any]
) -> int:
    """Compare two candidates by the chains they give on top of ``cur_chain``.

    Haskell: ``compareChainDiffs`` (CS:1425-1443): ``compareAnchoredFragments
    bcfg weights `on` (fromMaybe (error ...) . Diff.apply curChain)``.
    """

    def mk_cand(d: ChainDiff[Any]) -> AnchoredFragment[Any]:
        c = Diff.apply(cur_chain, d)
        if c is None:
            raise RuntimeError("compareChainDiffs: precondition violated")
        return c

    return compare_anchored_fragments(cfg.sv, cfg.compare_select_views, mk_cand(d1), mk_cand(d2))


def older_than_imm_tip(
    hdr: Any, imm_block_no: int | Origin, header_to_is_ebb: Callable[[Any], bool]
) -> bool:
    """Is ``hdr`` no newer than the immutable tip (block number ``imm_block_no``)?

    An EBB with the immutable tip's block number is not older: EBBs share the
    block number of their predecessor (CS:563-571).

    Haskell: ``olderThanImmTip`` (CS:572-586): ``NotOrigin bNo <= immBlockNo``,
    with ``Origin`` below every ``NotOrigin``.
    """
    if isinstance(imm_block_no, Origin):
        return False
    b_no = hdr.get_header_fields().block_no
    if b_no == imm_block_no and header_to_is_ebb(hdr):
        return False
    return b_no <= imm_block_no  # type: ignore[no-any-return]


def get_known_header_through_cache(volatile_db: Any, cache: dict[bytes, Any], h: bytes) -> Any:
    """The header of ``h``, from ``cache`` or else from the VolatileDB (then cached).

    The ``StateT`` map is the mutable ``cache``. A missing block raises
    ``MissingBlockError`` (``getKnownBlockComponent``).

    Haskell: ``getKnownHeaderThroughCache`` (CS:1030-1041).
    """
    hdr = cache.get(h)
    if hdr is not None:
        return hdr
    hdr = get_known_block_component(volatile_db, BlockComponent.GET_HEADER, h)
    cache[h] = hdr
    return hdr


def _header_hash(hdr: Any) -> bytes:
    return hdr.get_header_fields().hash  # type: ignore[no-any-return]


def _weighted_select_view(cfg: ChainSelConfig, frag: AnchoredFragment[Any]) -> Any:
    """``weightedSelectView bcfg weights`` with the empty snapshot; ``None`` for an empty fragment.

    Haskell: ``weightedSelectView`` (Peras/SelectView.hs:94-117) and
    ``withEmptyFragmentToMaybe`` (:122-125).
    """
    if frag.null():
        return None
    sv = cfg.sv(frag.head())
    return WeightedSelectView(sv.sv_block_no, 0, sv.sv_tiebreaker_view)


# ---------------------------------------------------------------------------
# Adding a block (CS:292-300, :419-485)
# ---------------------------------------------------------------------------


async def add_block_async(
    cdb: ChainSelDb, punish: InvalidBlockPunishment, blk: Any
) -> AddBlockPromise:
    """Queue ``blk`` for chain selection; the promise says when it is written and processed.

    Haskell: ``addBlockAsync`` (CS:292-300): ``addBlockToAdd (TraceAddBlockEvent
    >$< cdbTracer) cdbChainSelQueue``.
    """
    tracer = cdb.cdb_tracer
    return await add_block_to_add(
        lambda ev: tracer(AddBlockTraceEvent(ev)), cdb.cdb_chain_sel_queue, punish, blk
    )


async def trigger_chain_selection_async(cdb: ChainSelDb) -> ChainSelectionPromise:
    """Queue a reprocessing of the blocks the LoE postponed; the promise says when it ran.

    Haskell: ``triggerChainSelectionAsync`` (CS:333-340): ``addReprocessLoEBlocks
    (TraceAddBlockEvent >$< cdbTracer) cdbChainSelQueue``.
    """
    tracer = cdb.cdb_tracer
    return await add_reprocess_loe_blocks(
        lambda ev: tracer(AddBlockTraceEvent(ev)), cdb.cdb_chain_sel_queue
    )


async def chain_sel_sync(cdb: ChainSelDb, msg: ChainSelMessage) -> None:
    """Process one queued message: a block, or a reprocessing of LoE-postponed blocks.

    For a block, in Haskell order: a block older than the immutable tip is
    ignored (not written); a block already in the VolatileDB is ignored
    (written); a known invalid block is ignored (not written) and its sender
    punished (``BlockItself``); any other block is written to the
    VolatileDB, the written-to-disk promise is delivered, and chain selection
    runs for it. The processed promise then gets the new tip
    (``getTipPoint``). A ``ChainSelReprocessLoEBlocks`` runs
    :func:`_reprocess_loe_blocks`.

    Holds ``chain_sel_lock`` (L0) throughout.

    Haskell: ``chainSelSync`` (CS:342-485), the ``ChainSelReprocessLoEBlocks``
    arm (CS:377-418) and the ``ChainSelAddBlock`` arm (CS:419-485). The
    ``Electric`` wrapper (the chain-selection fuse) belongs to
    ``Background.addBlockRunner`` (plan module 6.7).
    """
    if isinstance(msg, ChainSelReprocessLoEBlocks):
        with ordered(LockLevel.L0_CHAIN_SEL, cdb.cdb_chain_sel_lock):
            await _reprocess_loe_blocks(cdb)
            msg.var_processed.put(None)
        return
    if not isinstance(msg, ChainSelAddBlock):
        raise TypeError(f"not a ChainSelMessage (ChainSelAddPerasCert is NEW, plan §7.2): {msg!r}")
    bta = msg.block_to_add
    b = bta.block_to_add
    cfg = cdb.cdb_top_level_config
    vol = cdb.cdb_volatile_db

    def add_block_tracer(ev: Any) -> None:
        cdb.cdb_tracer(AddBlockTraceEvent(ev))

    with ordered(LockLevel.L0_CHAIN_SEL, cdb.cdb_chain_sel_lock):
        with cdb.cdb_chain.lock:
            is_member = get_is_member(vol)
            invalid = cdb.cdb_invalid.read().forget_fingerprint
            cur_chain = get_current_chain(cdb)
        imm_block_no = cur_chain.anchor_block_no()
        hdr = cfg.get_header(b)
        pt = block_real_point(b)
        h = pt.hash
        if older_than_imm_tip(hdr, imm_block_no, cfg.header_to_is_ebb):
            add_block_tracer(IgnoreBlockOlderThanImmTip(pt))
            bta.var_block_written_to_disk.put(False)
        elif is_member(h):
            add_block_tracer(IgnoreBlockAlreadyInVolatileDB(pt))
            bta.var_block_written_to_disk.put(True)
        elif (info := invalid.get(h)) is not None:
            add_block_tracer(IgnoreInvalidBlock(pt, info.invalid_block_reason))
            bta.var_block_written_to_disk.put(False)
            # We wouldn't know the block is invalid if its prefix was invalid,
            # hence 'InvalidBlockPunishment.BlockItself' (CS:443-444).
            await bta.block_punish.enact(Invalidity.BlockItself)
        else:
            is_ebb = cfg.header_to_is_ebb(hdr)
            b_no = hdr.get_header_fields().block_no
            # ``encloseWith``: the rising edge, the write, the falling edge.
            add_block_tracer(AddedBlockToVolatileDB(pt, b_no, is_ebb, RisingEdge()))
            t0 = time.monotonic()
            vol.put_block(b)
            add_block_tracer(
                AddedBlockToVolatileDB(pt, b_no, is_ebb, FallingEdgeWith(time.monotonic() - t0))
            )
            bta.var_block_written_to_disk.put(True)
            await chain_selection_for_block(cdb, BlockCacheM.singleton(b), hdr, bta.block_punish)
        new_tip = get_tip_point(cdb)
        bta.var_block_processed.put(SuccesfullyAddedBlock(new_tip))


async def _reprocess_loe_blocks(cdb: ChainSelDb) -> None:
    """Select among the blocks the LoE postponed: every successor of the selection not on it.

    In one section (Haskell's one transaction): ``succsOf`` without the known
    invalid blocks, the VolatileDB's ``getBlockInfo`` (not filtered) and
    ``getCurrentChain``. ``loePoints`` are the immediate VolatileDB
    successors of the current chain's anchor and of every block on it, chain
    oldest first and each block's successors in ascending hash order
    (``Set.toList``), without the ones on the chain. Every candidate through
    each of them (:func:`construct_preferable_candidates`, so the LoE trim
    applies) goes to **one** :func:`chain_selection` "to avoid transient chain
    switches", with no punishment (``mkChainSelEnv ... Nothing``) and no
    trigger block (``switchTo cdb weights Nothing``).

    Haskell: the ``ChainSelReprocessLoEBlocks`` arm of ``chainSelSync``
    (CS:377-418); the caller delivers ``putTMVar varProcessed ()`` (CS:418).
    """
    vol = cdb.cdb_volatile_db
    with cdb.cdb_chain.lock:
        invalid = cdb.cdb_invalid.read().forget_fingerprint
        succs_of = ignore_invalid_suc(invalid, vol.filter_by_predecessor())
        lookup_block_info = vol.get_block_info()
        cur_chain = get_current_chain(cdb)
    chain_points: list[PointOrOrigin] = [cur_chain.anchor_point()]
    for hdr in cur_chain.to_oldest_first():
        f = hdr.get_header_fields()
        chain_points.append(Point(slot=f.slot, hash=f.hash))
    loe_points: list[RealPoint] = []
    for cur_chain_pt in chain_points:
        for loe_hash in sorted(succs_of(point_hash(cur_chain_pt))):
            bi = lookup_block_info(loe_hash)
            if bi is None:
                continue
            loe_pt = RealPoint(bi.slot_no, loe_hash)
            if not cur_chain.point_on_fragment(real_point_to_point(loe_pt)):
                loe_points.append(loe_pt)
    env = mk_chain_sel_env(cdb, BlockCacheM.empty(), cur_chain, None)
    chain_diffs = [
        cd for p in loe_points for cd in construct_preferable_candidates(cdb, cur_chain, {}, p)
    ]
    if chain_diffs:
        # On LoE reprocess Haskell does not log the reason for a switch (``void``).
        await chain_selection(env, chain_diffs, lambda d, r: switch_to(cdb, None, d, r))


# ---------------------------------------------------------------------------
# Chain selection for one block (CS:618-882)
# ---------------------------------------------------------------------------


async def chain_selection_for_block(
    cdb: ChainSelDb, block_cache: BlockCache[Any], hdr: Any, punish: InvalidBlockPunishment
) -> None:
    """Try to extend or switch the current chain with the block of ``hdr`` (stored already).

    Haskell: ``chainSelectionForBlock`` (CS:618-705).
    """
    cfg = cdb.cdb_top_level_config
    with cdb.cdb_chain.lock:
        invalid = cdb.cdb_invalid.read().forget_fingerprint
        cur_chain = get_current_chain(cdb)
    # ``assert (AF.length curChain <= k)`` (CS:643) holds by construction.
    imm_block_no = cur_chain.anchor_block_no()
    p = header_real_point(hdr)

    def add_block_tracer(ev: Any) -> None:
        cdb.cdb_tracer(AddBlockTraceEvent(ev))

    if older_than_imm_tip(hdr, imm_block_no, cfg.header_to_is_ebb):
        # The ImmutableDB moved on between storing the block and selecting.
        add_block_tracer(IgnoreBlockOlderThanImmTip(p))
        return
    info = invalid.get(_header_hash(hdr))
    if info is not None:
        add_block_tracer(IgnoreInvalidBlock(p, info.invalid_block_reason))
        await punish.enact(Invalidity.BlockItself)
        return
    chain_diffs = construct_preferable_candidates(cdb, cur_chain, {_header_hash(hdr): hdr}, p)
    env = mk_chain_sel_env(cdb, block_cache, cur_chain, (p, punish))
    if chain_diffs:
        res = await chain_selection(env, chain_diffs, lambda d, r: switch_to(cdb, p, d, r))
        if res is None:
            add_block_tracer(StoreButDontChange(p))
    else:
        add_block_tracer(StoreButDontChange(p))


def construct_preferable_candidates(
    cdb: ChainSelDb,
    cur_chain: AnchoredFragment[Any],
    hdr_cache: dict[bytes, Any],
    p: RealPoint,
) -> list[tuple[ChainDiff[Any], Any]]:
    """The candidates through ``p`` that are preferable to ``cur_chain``, with the reasons.

    ``p`` extends the tip: every maximal chain of successors of ``p``
    (``Paths.maximalCandidates``), or ``p`` alone. Otherwise, if ``p``
    connects to ``cur_chain`` (``Paths.isReachable``): that fork extended with
    the successors of ``p`` (``extendWithSuccessors``), without the ones that
    roll back more than they add (``rollbackExceedsSuffix``). Otherwise none.

    The LoE fragment is read once (``cdbLoE``), sanitised to the current
    chain's anchor (:func:`sanitize_loe_frag`) and traced
    (``ChainSelectionLoEDebug``, without the times); every candidate is then
    trimmed to it (:func:`trim_to_loe`) **before** the preference filter, so a
    candidate preferable only untrimmed changes nothing. With ``LoEDisabled``
    the trim is the identity.

    Haskell: ``constructPreferableCandidates`` (CS:707-882); the LoE read and
    trace CS:730-733, the trim CS:772-776, the filter CS:777-782.
    """
    cfg = cdb.cdb_top_level_config
    vol = cdb.cdb_volatile_db
    with cdb.cdb_chain.lock:
        invalid = cdb.cdb_invalid.read().forget_fingerprint
        succs_of = ignore_invalid_suc(invalid, vol.filter_by_predecessor())
        lookup_block_info = ignore_invalid(invalid, vol.get_block_info())

    def add_block_tracer(ev: Any) -> None:
        cdb.cdb_tracer(AddBlockTraceEvent(ev))

    loe = cdb.cdb_loe()
    loe_frag: LoE[AnchoredFragment[Any]] = (
        loe
        if isinstance(loe, LoEDisabled)
        else LoEEnabled(sanitize_loe_frag(cur_chain, loe.value))
    )
    add_block_tracer(
        ChainSelectionLoEDebug(
            cur_chain,
            loe_frag
            if isinstance(loe_frag, LoEDisabled)
            else LoEEnabled(loe_frag.value.map_anchored_fragment(_hwt_header)),
        )
    )
    cache = dict(hdr_cache)
    p_info = lookup_block_info(p.hash)
    diffs: list[ChainDiff[Any]]
    if p_info is not None and p_info.prev_hash == cur_chain.head_hash():
        add_block_tracer(TryAddToCurrentChain(p))
        suffixes = Paths.maximal_candidates(succs_of, None, real_point_to_point(p))
        hash_lists = [[p.hash]] if not suffixes else [[p.hash, *s] for s in suffixes]
        cur_head = cur_chain.head_anchor()
        diffs = [
            Diff.extend(
                AnchoredFragment.from_oldest_first(
                    cur_head, [get_known_header_through_cache(vol, cache, h) for h in hs]
                )
            )
            for hs in hash_lists
        ]
    elif (
        diff := Paths.is_reachable(
            lookup_block_info, cur_chain, p, header_to_is_ebb=cfg.header_to_is_ebb
        )
    ) is not None:
        add_block_tracer(TrySwitchToAFork(p, diff))
        diffs = [
            _translate_to_headers(vol, cache, d)
            for d in Paths.extend_with_successors(succs_of, lookup_block_info, diff)
            if not Diff.rollback_exceeds_suffix(cur_chain, d)
        ]
    else:
        diffs = []
    # Trim the candidates to the LoE (at most k blocks past its tip, or within
    # it), then keep only those preferable to the current chain.
    fragments = [trim_to_loe(cfg.k, cur_chain, loe_frag, d) for d in diffs]
    out: list[tuple[ChainDiff[Any], Any]] = []
    for chain in fragments:
        r = prefer_anchored_candidate(cfg.sv, cfg.prefer_candidate, cur_chain, chain.get_suffix)
        if isinstance(r, ShouldSwitch):
            out.append((chain, r.reason))
    return out


def _hwt_header(h: Any) -> Any:
    """``hwtHeader``: the header of a ``HeaderWithTime`` (a bare header is its own)."""
    return getattr(h, "hwt_header", h)


def sanitize_loe_frag(cur_chain: AnchoredFragment[Any], loe_frag0: AnchoredFragment[Any]) -> Any:
    """The LoE fragment's suffix after the immutable tip (``cur_chain``'s anchor).

    If the LoE fragment does not contain that point it does not intersect the
    current chain (it can, for a while): the conservative answer is the empty
    fragment at the immutable tip. A fragment anchored at genesis therefore
    becomes the empty fragment at the immutable tip once that tip is past
    genesis, unless it reaches it.

    Haskell: ``sanitizeLoEFrag`` in ``constructPreferableCandidates`` (CS:795-806).
    """
    split = loe_frag0.split_after_point(cur_chain.anchor_point())
    if split is not None:
        return split[1]
    return AnchoredFragment.empty(cur_chain.anchor)


def trim_to_loe(
    k: int, cur_chain: AnchoredFragment[Any], loe: LoE[AnchoredFragment[Any]], diff: ChainDiff[Any]
) -> ChainDiff[Any]:
    """Trim a candidate (``diff`` on ``cur_chain``) to respect the LoE.

    The result is a prefix of the candidate; if it contains the LoE tip it
    has at most ``k`` blocks after it, otherwise it is within the LoE
    fragment. At the most recent intersection of the candidate and the LoE
    fragment (``AF.intersect``): when the LoE suffix is empty (the candidate
    contains the LoE tip) the candidate keeps its prefix and the ``k`` oldest
    blocks of its suffix (``AF.takeOldest k``); otherwise only the prefix it
    shares with the LoE fragment. The result is re-expressed as a diff on
    ``cur_chain`` (``Diff.diff``).

    PRECONDITIONS (Haskell's ``error``s, which take the node down; here
    ``RuntimeError``): ``diff`` applies to ``cur_chain``, and the LoE
    fragment intersects it (:func:`sanitize_loe_frag` makes it so).

    Haskell: ``trimToLoE`` in ``constructPreferableCandidates`` (CS:808-850).
    """
    if isinstance(loe, LoEDisabled):
        return diff
    cand = Diff.apply(cur_chain, diff)
    if cand is None:
        raise RuntimeError(
            "trimToLoE: precondition 1 violated: the given 'ChainDiff' must apply on top of "
            "the current chain"
        )
    found = cand.intersect(loe.value)
    if found is None:
        raise RuntimeError(
            "trimToLoE: precondition 2 violated: the LoE fragment must intersect with the "
            "current selection"
        )
    cand_prefix, _loe_prefix, cand_suffix, loe_suffix = found
    if loe_suffix.null():
        trimmed = cand_prefix.join(cand_suffix.take_oldest(k))
        assert trimmed is not None  # ``fromJust``: the suffix starts at the prefix's head
    else:
        trimmed = cand_prefix
    return Diff.diff(cur_chain, trimmed)


def _translate_to_headers(vol: Any, cache: dict[bytes, Any], d: ChainDiff[Any]) -> ChainDiff[Any]:
    """``Diff.mapM (getKnownHeaderThroughCache cdbVolatileDB . headerFieldHash)`` (CS:862-871)."""
    suffix = d.get_suffix
    hdrs = [
        get_known_header_through_cache(vol, cache, f.get_header_fields().hash)
        for f in suffix.to_oldest_first()
    ]
    return ChainDiff(d.get_rollback, AnchoredFragment.from_oldest_first(suffix.anchor, hdrs))


# ---------------------------------------------------------------------------
# The chain-selection environment (CS:1044-1105)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChainSelEnv:
    """What :func:`chain_selection` and :func:`validate_candidate` work with.

    ``var_tentative_header`` is the :class:`FollowerEnv` holding
    ``cdbTentativeHeader`` (``tentative_header``, written under its lock);
    ``get_tentative_followers`` reads ``cdbFollowers`` there.

    Haskell: ``data ChainSelEnv m blk`` (CS:1044-1073).
    """

    lgr_db: Any
    validation_tracer: Callable[[Any], None]
    pipelining_tracer: Callable[[Any], None]
    cfg: ChainSelConfig
    var_invalid: Var[WithFingerprint[InvalidBlocks]]
    var_tentative_state: Var[Any]
    var_tentative_header: FollowerEnv[Any, Any]
    get_tentative_followers: Callable[[], list[FollowerHandle]]
    block_cache: BlockCache[Any]
    cur_chain: AnchoredFragment[Any]
    punish: tuple[RealPoint, InvalidBlockPunishment] | None


def mk_chain_sel_env(
    cdb: ChainSelDb,
    block_cache: BlockCache[Any],
    cur_chain: AnchoredFragment[Any],
    punish: tuple[RealPoint, InvalidBlockPunishment] | None,
) -> ChainSelEnv:
    """Haskell: ``mkChainSelEnv`` (CS:1075-1105)."""
    fenv = cdb.cdb_chain.env
    tracer = cdb.cdb_tracer

    def tentative_followers() -> list[FollowerHandle]:
        return [f for f in fenv.followers.values() if f.chain_type is ChainType.TentativeChain]

    return ChainSelEnv(
        lgr_db=cdb.cdb_ledger_db,
        validation_tracer=lambda ev: tracer(AddBlockTraceEvent(AddBlockValidation(ev))),
        pipelining_tracer=lambda ev: tracer(AddBlockTraceEvent(PipeliningEvent(ev))),
        cfg=cdb.cdb_top_level_config,
        var_invalid=cdb.cdb_invalid,
        var_tentative_state=cdb.cdb_tentative_state,
        var_tentative_header=fenv,
        get_tentative_followers=tentative_followers,
        block_cache=block_cache,
        cur_chain=cur_chain,
        punish=punish,
    )


# ---------------------------------------------------------------------------
# chainSelection and validateCandidate (CS:1115-1370)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FullyValid:
    """Haskell: constructor ``FullyValid (ChainDiff (Header blk))`` of ``ValidationResult`` (CS:1268-1269)."""

    diff: ChainDiff[Any]


@dataclass(frozen=True, slots=True)
class ValidPrefix:
    """The valid prefix of a candidate with an invalid block (maybe empty, maybe not preferable).

    Haskell: constructor ``ValidPrefix (ChainDiff (Header blk))`` of ``ValidationResult`` (CS:1270-1273).
    """

    diff: ChainDiff[Any]


type ValidationResult = FullyValid | ValidPrefix

#: ``ChainDiff (Header blk) -> ReasonForSwitch' blk -> SuccessForkerAction``.
type OnSuccess = Callable[[ChainDiff[Any], Any], Callable[[Any], None]]


async def chain_selection(
    env: ChainSelEnv,
    chain_diffs: Sequence[tuple[ChainDiff[Any], Any]],
    on_success: OnSuccess,
) -> tuple[ChainDiff[Any], Any] | None:
    """Validate the candidates best first; adopt (``on_success``) the first fully valid one.

    A candidate with an invalid block is cut to its valid prefix, every other
    candidate is cut before its first known-invalid block, the ones no longer
    preferable are dropped, and the rest are sorted again. ``None`` when no
    candidate survives (or the best one has an empty suffix).

    PRECONDITION: every candidate is preferable to, and applies to,
    ``env.cur_chain`` (Haskell's ``assert``s, compiled out of release builds).

    Haskell: ``chainSelection`` (CS:1115-1265).
    """
    cfg = env.cfg
    cur_chain = env.cur_chain

    def sort_candidates(
        cands: list[tuple[ChainDiff[Any], Any]],
    ) -> list[tuple[ChainDiff[Any], Any]]:
        # ``sortBy (flip (compareChainDiffs ...) `on` fst)``: stable, best first.
        key = cmp_to_key(lambda a, b: compare_chain_diffs(cfg, cur_chain, b[0], a[0]))
        return sorted(cands, key=key)

    def truncate_rejected_blocks(
        cands: list[tuple[ChainDiff[Any], Any]],
    ) -> list[tuple[ChainDiff[Any], Any]]:
        """Haskell: ``truncateRejectedBlocks`` (CS:1234-1247)."""
        invalid = env.var_invalid.read().forget_fingerprint
        out: list[tuple[ChainDiff[Any], Any]] = []
        for d, _r in cands:
            chain = Diff.take_while_oldest(lambda h: _header_hash(h) not in invalid, d)
            r = prefer_anchored_candidate(
                cfg.sv, cfg.prefer_candidate, cur_chain, chain.get_suffix
            )
            if isinstance(r, ShouldSwitch):
                out.append((chain, r.reason))
        return out

    candidates = sort_candidates(list(chain_diffs))
    while candidates:
        (candidate, reason), candidates0 = candidates[0], candidates[1:]
        ne_headers = candidate.get_suffix.to_oldest_first()
        if not ne_headers:
            return None
        m_tentative = _set_tentative_header(env, candidate)
        res = await validate_candidate(env, candidate, ne_headers, on_success(candidate, reason))
        if isinstance(res, FullyValid):
            return candidate, reason
        candidate1 = res.diff
        if m_tentative is not None:
            _clear_tentative_header(env, *m_tentative)
        candidates1 = truncate_rejected_blocks(candidates0)
        new_reason = prefer_anchored_candidate(
            cfg.sv, cfg.prefer_candidate, cur_chain, candidate1.get_suffix
        )
        if isinstance(new_reason, ShouldSwitch):
            candidates2 = [(candidate1, new_reason.reason), *candidates1]
        else:
            candidates2 = candidates1
        candidates = sort_candidates(candidates2)
    return None


def _set_tentative_header(env: ChainSelEnv, candidate: ChainDiff[Any]) -> tuple[Any, Any] | None:
    """Set the tentative header when the candidate is pipelineable.

    Haskell: ``setTentativeHeader`` in ``chainSelection`` (CS:1193-1212). The
    ``yield`` after it (so ChainSync servers can announce the header) is the
    GIL's switch interval here.
    """
    res = is_pipelineable(env.cfg, env.var_tentative_state.read(), candidate)
    if res is not None:
        tentative_header, _st = res
        env.pipelining_tracer(SetTentativeHeader(tentative_header, RisingEdge()))
        t0 = time.monotonic()
        env.var_tentative_header.write_tentative_header(tentative_header)
        env.pipelining_tracer(
            SetTentativeHeader(tentative_header, FallingEdgeWith(time.monotonic() - t0))
        )
    return res


def _clear_tentative_header(env: ChainSelEnv, tentative_header: Any, tentative_st: Any) -> None:
    """A trap header: clear it, keep its state, roll the tentative followers back over it.

    Haskell: ``clearTentativeHeader`` in ``chainSelection`` (CS:1216-1226).
    """
    fenv = env.var_tentative_header
    with fenv.lock:
        fenv.write_tentative_header(None)
        env.var_tentative_state.write(tentative_st)
        old_suffix = AnchoredFragment.from_oldest_first(
            env.cur_chain.head_anchor(), [tentative_header]
        )
        for fh in env.get_tentative_followers():
            fh.switch_fork(old_suffix)
    env.pipelining_tracer(TrapTentativeHeader(tentative_header))


async def validate_candidate(
    env: ChainSelEnv,
    chain_diff: ChainDiff[Any],
    ne_headers: Sequence[Any],
    on_success: Callable[[Any], None],
) -> ValidationResult:
    """Validate a candidate with ``LedgerDB.validateFork``; record and punish an invalid block.

    On a ledger error the diff is cut back to the last valid point, the
    invalid block is added to ``cdbInvalid`` (fingerprint + 1), and the
    sender of the block being added is punished: ``BlockItself`` if the
    invalid block is that block, else ``BlockPrefix``, when the invalid block
    is older than it, or in the same slot and not its valid predecessor
    (an EBB and its successor share a slot).

    Haskell: ``validateCandidate`` (CS:1292-1370).
    """
    res = env.lgr_db.validate_fork(
        lambda ev: env.validation_tracer(UpdateLedgerDbTraceEvent(ev)),
        env.block_cache,
        chain_diff.get_rollback,
        list(ne_headers),
        on_success,
    )
    if isinstance(res, ValidateExceededRollBack):
        # Impossible: ChainSel never rolls back past the immutable tip.
        raise RuntimeError("found candidate requiring rolling back past the immutable tip")
    if isinstance(res, ValidateLedgerError):
        ann: AnnLedgerError = res.error
        last_valid = ann.ann_ledger_base_ref
        pt = ann.ann_ledger_err_ref
        e = ann.ann_ledger_err
        chain_diff1 = Diff.truncate(last_valid, chain_diff)
        env.validation_tracer(InvalidBlock(e, pt))
        _add_invalid_block(env.var_invalid, e, pt)
        env.validation_tracer(ValidCandidate(chain_diff1.get_suffix))
        if env.punish is not None:
            added_pt, punishment = env.punish
            invalidity = Invalidity.BlockItself if added_pt == pt else Invalidity.BlockPrefix
            if pt.slot < added_pt.slot or (
                pt.slot == added_pt.slot and last_valid != real_point_to_point(added_pt)
            ):
                await punishment.enact(invalidity)
        return ValidPrefix(chain_diff1)
    assert isinstance(res, ValidateSuccessful), res
    env.validation_tracer(ValidCandidate(chain_diff.get_suffix))
    return FullyValid(chain_diff)


def _add_invalid_block(
    var_invalid: Var[WithFingerprint[InvalidBlocks]], e: Any, pt: RealPoint
) -> None:
    """Haskell: ``addInvalidBlock`` in ``validateCandidate`` (CS:1365-1370).

    ``cdbInvalid`` is a ``Var``, not a ``vibe.core.stm`` ``TVar``, so its
    write wakes no transaction blocked in ``retry``. The chain-sync clients'
    ``rejectInvalidBlocks`` watchers wait on its fingerprint in one
    (``invalidBlockRejector``, ChainSync/Client.hs:2103-2163), as Haskell's
    ``modifyTVar cdbInvalid`` wakes them, so the change wakes them here
    (``vibe.core.stm.wake_retrying``) instead of at their 1 s re-check.
    """
    from vibe.core.stm import wake_retrying

    def add(w: WithFingerprint[InvalidBlocks]) -> WithFingerprint[InvalidBlocks]:
        invalid = dict(w.forget_fingerprint)
        invalid[pt.hash] = InvalidBlockInfo(e, pt.slot)
        return WithFingerprint(invalid, Fingerprint(w.get_fingerprint + 1))

    var_invalid.modify(add)
    wake_retrying()


def is_pipelineable(cfg: ChainSelConfig, st: Any, diff: ChainDiff[Any]) -> tuple[Any, Any] | None:
    """The header and new state if ``diff`` adds exactly one header at the tip that may be pipelined.

    Haskell: ``isPipelineable`` (CS:1381-1394).
    """
    suffix = diff.get_suffix
    if suffix.length() != 1:
        return None
    hdr = suffix.head()
    st1 = update_tentative_header_state(cfg.pipelining, cfg.block_config, hdr, st)
    if st1 is None or diff.get_rollback != 0:
        return None
    return hdr, st1


# ---------------------------------------------------------------------------
# switchTo (CS:884-1028)
# ---------------------------------------------------------------------------


def switch_to(
    cdb: ChainSelDb, trigger_pt: RealPoint | None, chain_diff: ChainDiff[Any], reason: Any
) -> Callable[[Any], None]:
    """The forker action that adopts ``chain_diff``: new ``cdbChain``, LedgerDB commit, followers.

    One transaction (``PublishTxn``) inside one section under the
    ``cdbChain`` lock: ``cdbChain`` is read there, the forker's states are
    staged in the transaction and, on commit, ``cdbChain`` becomes
    ``Diff.apply`` of the internal chain read (not ``getCurrentChain``), in
    one ``vibe.core.stm`` commit of its ``TVar`` (``ChainVar.write``, m7.6.9c:
    an ``STM`` reader of the chain, such as the block-fetch decision loop, is
    woken by the switch itself), the
    tentative header is cleared and, when the diff rolls back, every
    follower switches fork with the rolled-back suffix of the old chain.
    Then the orphaned ledger states are closed and ``AddedToCurrentChain``
    (no rollback) or ``SwitchedToAFork`` is traced, and
    ``OutdatedTentativeHeader`` if a tentative header was set.

    The read and the write are in one section because ``copyToImmutableDB``
    writes ``cdbChain`` from its own thread (``removeFromChain``): a copy
    between them would be undone by the write, leaving copied headers in
    ``cdbChain`` and its anchor behind the ImmutableDB tip. Lock order:
    the ``cdbChain`` lock, then the LedgerDB's L2 publish lock; nothing that
    holds L2 takes the ``cdbChain`` lock (``getCurrentChain``, the
    LedgerDB's volatile suffix, is lock-free).

    Haskell: ``switchTo`` (CS:884-1028), its one ``atomically`` (CS:907-958,
    "Not Query.getCurrentChain!").
    """
    cfg = cdb.cdb_top_level_config

    def add_block_tracer(ev: Any) -> None:
        cdb.cdb_tracer(AddBlockTraceEvent(ev))

    def action(forker: Any) -> None:
        add_block_tracer(ChangingSelection(Diff.get_tip(chain_diff)))
        ldb = cdb.cdb_ledger_db
        cvar = cdb.cdb_chain
        fenv = cvar.env
        out: dict[str, Any] = {}
        with fenv.lock, ldb.publish_txn() as txn:
            ic = cvar.read()
            cur_chain = ic.ic_without_time
            cur_ledger = ldb.get_volatile_tip()
            new_ledger = forker.forker_get_ledger_state()
            new_chain = Diff.apply(cur_chain, chain_diff)
            if new_chain is None:
                raise RuntimeError("chainDiff doesn't fit onto current chain")
            diff_with_time = Diff.map(lambda h: cfg.mk_header_with_time(new_ledger, h), chain_diff)
            new_chain_with_time = Diff.apply(ic.ic_with_time, diff_with_time)
            if new_chain_with_time is None:
                raise RuntimeError("chainDiff failed for HeaderWithTime")
            close_orphaned_states = forker.forker_commit(txn)
            events = cfg.inspect_ledger(cur_ledger, new_ledger)

            def publish() -> None:
                with fenv.lock:
                    cvar.write(InternalChain(new_chain, new_chain_with_time))
                    out["prev_tentative"] = fenv.tentative_header
                    fenv.write_tentative_header(None)
                    if chain_diff.get_rollback > 0:
                        old_suffix = cur_chain.anchor_newest(chain_diff.get_rollback)
                        for fh in list(fenv.followers.values()):
                            fh.switch_fork(old_suffix)

            txn.on_commit(publish)
        close_orphaned_states()
        mk_trace_event = AddedToCurrentChain if chain_diff.get_rollback == 0 else SwitchedToAFork
        info = _mk_selection_changed_info(cfg, trigger_pt, cur_chain, chain_diff, new_ledger)
        add_block_tracer(mk_trace_event(events, info, cur_chain, new_chain, reason))
        prev = out.get("prev_tentative")
        if prev is not None:
            add_block_tracer(PipeliningEvent(OutdatedTentativeHeader(prev)))

    return action


def _mk_selection_changed_info(
    cfg: ChainSelConfig,
    trigger_pt: RealPoint | None,
    old_chain: AnchoredFragment[Any],
    diff: ChainDiff[Any],
    new_tip: Any,
) -> SelectionChangedInfo:
    """Haskell: ``mkSelectionChangedInfo`` in ``switchTo`` (CS:985-1024)."""
    old_suffix = old_chain.anchor_newest(diff.get_rollback)
    new_suffix = diff.get_suffix
    if new_suffix.null():
        raise RuntimeError("cannot have switched via a diff with an empty suffix")
    tip_hdr = new_suffix.head()
    epoch, slot_in_epoch = cfg.slot_to_epoch(new_tip, tip_hdr.get_header_fields().slot)
    return SelectionChangedInfo(
        new_tip_point=header_real_point(tip_hdr),
        new_tip_epoch=epoch,
        new_tip_slot_in_epoch=slot_in_epoch,
        new_tip_trigger=trigger_pt,
        new_suffix_select_view=_weighted_select_view(cfg, new_suffix),
        old_suffix_select_view=_weighted_select_view(cfg, old_suffix),
    )


# ---------------------------------------------------------------------------
# initialChainSelection (CS:115-290)
# ---------------------------------------------------------------------------


async def initial_chain_selection(
    immutable_db: Any,
    volatile_db: Any,
    lgr_db: Any,
    tracer: Callable[[Any], None],
    cfg: ChainSelConfig,
    var_invalid: Var[WithFingerprint[InvalidBlocks]],
    loe: LoE[Any] = LOE_DISABLED,
) -> AnchoredFragment[Any]:
    """The best valid chain of VolatileDB blocks from the ImmutableDB tip, on opening.

    Every maximal chain of successors of the ImmutableDB tip that is
    preferable to the empty chain at that tip is a candidate;
    :func:`chain_selection` validates them with a fresh environment (no
    punishment, no tentative followers, pipelining not traced) and commits
    the LedgerDB forker of the chosen one. Returns its suffix, or the empty
    fragment at the ImmutableDB tip.

    ``loe`` is only the shape of the LoE at opening (Haskell's ``void
    initialLoE``, a ``LoE ()``): with ``LoEEnabled`` each candidate keeps at
    most ``k`` blocks after the ImmutableDB tip (``Paths.maximalCandidates
    succsOf (Just k)``), so a restart cannot select a longer VolatileDB chain
    the LoE had held back. With ``LoEDisabled`` there is no limit.

    ``tracer`` takes ``TraceInitChainSelEvent`` s.

    Haskell: ``initialChainSelection`` (CS:115-266); the limit CS:199-210.
    """
    with_invalid = var_invalid.read().forget_fingerprint
    i: AnchorOrGenesis = get_tip_anchor(immutable_db)
    succs_of = ignore_invalid_suc(with_invalid, volatile_db.filter_by_predecessor())
    cache: dict[bytes, Any] = {}
    chains = [
        AnchoredFragment.from_oldest_first(
            i, [get_known_header_through_cache(volatile_db, cache, h) for h in hashes]
        )
        for hashes in Paths.maximal_candidates(
            succs_of, None if isinstance(loe, LoEDisabled) else cfg.k, _anchor_to_point(i)
        )
    ]
    cur_chain: AnchoredFragment[Any] = AnchoredFragment.empty(i)
    candidates: list[tuple[ChainDiff[Any], Any]] = []
    for chain in chains:
        r = prefer_anchored_candidate(cfg.sv, cfg.prefer_candidate, cur_chain, chain)
        if isinstance(r, ShouldSwitch):
            candidates.append((Diff.extend(chain), r.reason))
    if not candidates:
        return cur_chain
    env = ChainSelEnv(
        lgr_db=lgr_db,
        validation_tracer=lambda ev: tracer(InitChainSelValidation(ev)),
        pipelining_tracer=PIPELINING_NOT_TRACED,
        cfg=cfg,
        var_invalid=var_invalid,
        var_tentative_state=Var(cfg.pipelining.initial_tentative_header_state()),
        var_tentative_header=_NoFollowers(),  # type: ignore[arg-type]
        get_tentative_followers=list,
        block_cache=BlockCacheM.empty(),
        cur_chain=cur_chain,
        punish=None,
    )

    def commit(_d: ChainDiff[Any], _r: Any) -> Callable[[Any], None]:
        def action(forker: Any) -> None:
            # ``join . atomically . forkerCommit``: commit, then the cleanup.
            with lgr_db.publish_txn() as txn:
                cleanup = forker.forker_commit(txn)
            cleanup()

        return action

    res = await chain_selection(env, candidates, commit)
    return cur_chain if res is None else res[0].get_suffix


class _NoFollowers:
    """The fresh ``varTentativeHeader`` of initial chain selection (CS:247-249): nobody follows it."""

    __slots__ = ("lock", "tentative_header")

    def __init__(self) -> None:
        self.lock = MaskedLock(reentrant=True)
        self.tentative_header: Any = None

    def write_tentative_header(self, hdr: Any) -> None:
        self.tentative_header = hdr


def _anchor_to_point(a: AnchorOrGenesis) -> PointOrOrigin:
    from vibe.cardano.network.anchored_fragment import anchor_to_point

    return anchor_to_point(a)
