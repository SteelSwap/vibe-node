"""ChainDB — coordinator for ImmutableDB, VolatileDB, and LedgerDB.

The ChainDB is the top-level storage component that receives blocks from
block-fetch or chain-sync and routes them to the appropriate sub-stores:

- **VolatileDB** — receives all new blocks (recent, may be on a fork)
- **ImmutableDB** — receives finalized blocks once the chain grows past k
- **LedgerDB** — updated after each block (UTxO set mutations)

ChainDB maintains an in-memory **chain fragment** (the last k headers of the
selected chain) used by chain-sync followers to serve headers to peers.
When chain selection switches to a fork, all followers are notified
atomically (before returning from add_block), ensuring no peer sees
orphaned blocks without a rollback first.

Haskell reference:
    Ouroboros.Consensus.Storage.ChainDB.API
    Ouroboros.Consensus.Storage.ChainDB.Impl
    Ouroboros.Consensus.Storage.ChainDB.Impl.ChainSel

Key invariants maintained:
    1. The immutable tip never rolls back.
    2. All blocks in the volatile DB have blockNo > immutable tip blockNo.
    3. The selected chain tip is always the block with the highest blockNo
       among chains reachable from the immutable tip.
    4. After advancing the immutable tip, the VolatileDB files whose blocks
       all have a slot below the new immutable tip's slot are
       garbage-collected (whole files, as Haskell's ``garbageCollect``).
    5. Fork switches notify all followers before the chain fragment is
       visible to other coroutines (no await between notification and update).

The VolatileDB is the Haskell-format store of
:mod:`vibe.cardano.storage.volatile_db` (``blocks-N.dat``, no block bytes in
RAM). Every read goes through its public API: ``get_block_info`` and
``filter_by_predecessor`` snapshots, ``get_block_component``,
``garbage_collect`` and ``get_max_slot_no``. ``put_block`` writes the block
to disk before chain selection runs (ChainSel.hs:450-457). The VRF value the
tiebreak and the nonce use is read back from the stored header
(:func:`header_vrf_output`), not kept in RAM.

Every change of the selected chain can be traced, one event per change, as
Haskell's ``TraceAddBlockEvent`` ``AddedToCurrentChain`` / ``SwitchedToAFork``
(:class:`AddedToCurrentChain`, :class:`SwitchedToAFork`; the ChainDB's
``add_block_tracer``). The node logs them only when ``VIBE_TRACE_ADD_BLOCK=1``
(:func:`log_add_block_event`); the devnet kill-cycle harness reads them.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.hardfork.cardano.eras import (
    CardanoEra,
    UnknownBlockTag,
    UnsupportedEra,
    era_of_block_tag,
)
from vibe.cardano.consensus.shelley.select_view_bridge import (
    BlockChainOrderView,
    chain_order_view_of_raw_header,
    compare_block_views,
    prefer_block_view,
)
from vibe.cardano.network.block import GENESIS_HASH, NO_MAX_SLOT_NO, BlockHash, ChainHash, Origin
from vibe.cardano.node.chain_db_trace import ADD_BLOCK_TRACE_ENV
from vibe.cardano.node.exit import is_storage_failure as _is_storage_failure
from vibe.cardano.serialization.block import decode_block_header_raw

from .cardano_disk import CardanoNestedCtxt, decode_cardano_disk_block
from .immutable_db.api import (
    BlockComponent,
    EmptySlot,
    ImmutableDB,
    IteratorExhausted,
    NewerThanTip,
    StreamFromInclusive,
    StreamToInclusive,
    WrongHash,
    has_block,
    tuple_component,
)
from .ledger import LedgerDB
from .ledger_seq import LedgerSeq, compute_retention_window
from .volatile_db.api import BlockInfo, VolatileDB

__all__ = [
    "ADD_BLOCK_TRACE_ENV",
    "AddedToCurrentChain",
    "BlockToAdd",
    "ChainDB",
    "ChainSelectionError",
    "ChainSelectionResult",
    "FragmentEntry",
    "RangeBlockGone",
    "SwitchedToAFork",
    "TraceAddBlockEvent",
    "TracePoint",
    "header_chain_order_view",
    "header_vrf_output",
    "log_add_block_event",
    "render_add_block_event",
]

logger = logging.getLogger(__name__)

_ZERO_HASH = b"\x00" * 32
"""The predecessor this module uses for the first block (callers pass it so);
the VolatileDB's ``BlockInfo`` says ``GENESIS_HASH``."""


def _prev_bytes(info: BlockInfo) -> bytes:
    """``info``'s predecessor as this module's raw hash (zeros for genesis)."""
    prev = info.prev_hash
    return prev.hash if isinstance(prev, BlockHash) else _ZERO_HASH


def _chain_hash(block_hash: bytes) -> ChainHash:
    """The ``ChainHash`` the VolatileDB's successor index is keyed by."""
    return GENESIS_HASH if block_hash == _ZERO_HASH else BlockHash(block_hash)


def _immutable_tip(immutable_db: Any) -> Any:
    """The ImmutableDB tip, a :class:`~.immutable_db.api.Tip`, or ``None``
    for an empty ImmutableDB.

    Haskell: ``ImmutableDB.getTip`` (ImmutableDB/API.hs:467-470).
    """
    tip = immutable_db.get_tip()
    return None if isinstance(tip, Origin) else tip


def _stored_header_era(ctxt: object) -> CardanoEra | None:
    """The Shelley-based era of a stored header's nested context; ``None`` for
    Byron, an unknown or unsupported tag, or a context that is not Cardano's.
    """
    if not isinstance(ctxt, CardanoNestedCtxt):
        return None
    try:
        era, _is_ebb = era_of_block_tag(ctxt.disk_tag)
    except UnknownBlockTag, UnsupportedEra:
        return None
    return None if era is CardanoEra.BYRON else era


def header_vrf_output(ctxt: object, raw_header: bytes) -> bytes | None:
    """The VRF output the nonce path uses, from a stored header.

    It is the value the block-fetch path passes to ``add_block`` as
    ``vrf_output``: the first element of the header body's ``vrf_result``
    (Babbage, Conway) or ``nonce_vrf`` (Shelley to Alonzo) certificate, read
    with the same header decoder
    (:func:`vibe.cardano.serialization.block.decode_block_header_raw`).
    ``None`` for a Byron header, a context that is not Cardano's, or a header
    that does not decode.

    Chain selection does not compare these bytes: its tiebreak reads the
    ``SelectView`` of the header (:func:`header_chain_order_view`).
    """
    era = _stored_header_era(ctxt)
    if era is None:
        return None
    try:
        return decode_block_header_raw(raw_header, era).vrf_output
    except ValueError, NotImplementedError:
        return None


def header_chain_order_view(ctxt: object, raw_header: bytes) -> BlockChainOrderView | None:
    """The chain-order view (``SelectView`` and era) of a stored header.

    Haskell: ChainSel reads ``selectView`` from the headers it gets from the
    VolatileDB, and the tiebreaker view is a function of the header,
    ``tiebreakerView``
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Protocol.hs:32-41,
    ``ptvTieBreakVRF = pTieBreakVRFValue shdr``), not from ``BlockInfo``.
    ``None`` where :func:`header_vrf_output` is ``None`` (Byron has no Praos
    tiebreaker, so a tie with it keeps the current chain).
    """
    era = _stored_header_era(ctxt)
    if era is None:
        return None
    return chain_order_view_of_raw_header(raw_header, era)


_GET_VRF_VIEW = tuple_component(BlockComponent.GET_NESTED_CTXT, BlockComponent.GET_RAW_HEADER)
"""``(,) <$> GetNestedCtxt <*> GetRawHeader``: what :func:`header_vrf_output` and
:func:`header_chain_order_view` need, in one VolatileDB lookup."""


class ChainSelectionError(Exception):
    """Raised when chain selection encounters an unrecoverable error."""


@dataclass(frozen=True, slots=True)
class _ChainTip:
    """Internal representation of the current chain tip."""

    slot: int
    block_hash: bytes
    block_number: int
    vrf_output: bytes = b""  # The header's VRF output (nonce path); not the tiebreak


@dataclass(frozen=True, slots=True)
class FragmentEntry:
    """A block in the in-memory chain fragment.

    Stored in the chain fragment for chain-sync serving. Contains the
    header CBOR so followers can serve headers without re-parsing blocks.

    Haskell ref: entries in the AnchoredFragment stored in cdbChain.
    """

    slot: int
    block_hash: bytes
    block_number: int
    predecessor_hash: bytes
    header_cbor: Any  # Wrapped header: [era_tag, CBORTag(24, bytes)]


@dataclass(frozen=True)
class ChainSelectionResult:
    """Result of adding a block to ChainDB.

    Haskell ref: AddBlockResult + ChainDiff information.
    """

    adopted: bool
    """True if the block became part of the new selected chain tip."""

    new_tip: tuple[int, bytes, int] | None = None
    """(slot, hash, block_number) of the new tip, or None if empty."""

    rollback_depth: int = 0
    """Number of blocks rolled back (0 = simple extension)."""

    removed_hashes: set[bytes] = field(default_factory=set)
    """Block hashes that were orphaned by this fork switch."""

    intersection_hash: bytes | None = None
    """Hash of the fork point (common ancestor), or None if no rollback."""


@dataclass(frozen=True, slots=True)
class TracePoint:
    """A block of the selected chain in a trace event: its point and number."""

    slot: int
    block_hash: bytes
    block_number: int


@dataclass(frozen=True, slots=True)
class AddedToCurrentChain:
    """The selected chain was extended (no rollback).

    ``headers`` are the blocks that became part of the selected chain, oldest
    first (one for a plain extension, more when a block filled a gap);
    ``new_tip`` is the last of them. ``prev_hash`` is the predecessor of the
    first of them: the block the new blocks were added after (all zeros for
    the first block of the chain).

    Haskell: ``AddedToCurrentChain`` (ChainDB/Impl/Types.hs:945-952), traced by
    ``switchTo`` when ``getRollback chainDiff == 0`` (ChainSel.hs:967-976);
    the node's JSON rendering carries ``newtip`` and the added ``headers``
    (ouroboros-consensus/tracing/Ouroboros/Consensus/Tracing/ChainDB.hs:700-722).
    """

    new_tip: TracePoint
    headers: tuple[TracePoint, ...]
    prev_hash: bytes


@dataclass(frozen=True, slots=True)
class SwitchedToAFork:
    """The selected chain switched to a fork: ``rollback`` blocks after
    ``intersection`` left it, ``headers`` (oldest first) joined it;
    ``prev_hash`` is the predecessor of the first of them.

    Haskell: ``SwitchedToAFork`` (ChainDB/Impl/Types.hs:953-962), traced by
    ``switchTo`` when the rollback is not 0 (ChainSel.hs:967-976).
    """

    new_tip: TracePoint
    headers: tuple[TracePoint, ...]
    prev_hash: bytes
    rollback: int
    intersection: TracePoint | None


TraceAddBlockEvent = AddedToCurrentChain | SwitchedToAFork
"""The ``TraceAddBlockEvent`` constructors this ChainDB traces."""

# The switch lives next to the node's formatter (node/chain_db_trace.py); this
# legacy ChainDB renders the same line for the tests and tools that still use it.

_add_block_logger = logging.getLogger(__name__ + ".trace")


def _point_json(p: TracePoint) -> list[Any]:
    return [p.slot, p.block_hash.hex(), p.block_number]


def render_add_block_event(ev: TraceAddBlockEvent) -> str:
    """One log message per event: ``TraceAddBlockEvent.<kind> <json>``.

    The JSON object has ``kind``, ``newtip`` (``[slot, hash hex, block
    number]``), ``headers`` (a list of those, oldest first), ``prev`` (the
    hash the first header follows, hex), ``rollback`` and ``intersection`` (a
    point, or ``null``). ``vibe.tools.devnet.killcycle``
    parses it.
    """
    if isinstance(ev, SwitchedToAFork):
        kind, rollback = "SwitchedToAFork", ev.rollback
        intersection = _point_json(ev.intersection) if ev.intersection is not None else None
    else:
        kind, rollback, intersection = "AddedToCurrentChain", 0, None
    body = {
        "kind": kind,
        "newtip": _point_json(ev.new_tip),
        "headers": [_point_json(h) for h in ev.headers],
        "prev": ev.prev_hash.hex(),
        "rollback": rollback,
        "intersection": intersection,
    }
    return f"TraceAddBlockEvent.{kind} {json.dumps(body, separators=(',', ':'))}"


def log_add_block_event(ev: TraceAddBlockEvent) -> None:
    """The node's ``add_block_tracer`` with ``VIBE_TRACE_ADD_BLOCK=1``: log
    the event at INFO (Haskell traces both constructors at ``Notice``,
    Tracing/ChainDB.hs:913-922), on the ``vibe.cardano.storage.chaindb.trace``
    logger.
    """
    _add_block_logger.info("%s", render_add_block_event(ev))


@dataclass
class BlockToAdd:
    """Queue entry for the chain selection runner.

    Holds all parameters for add_block plus signaling fields for the
    caller to wait on the result.

    Haskell ref: BlockToAdd in ChainDB.Impl.Types
    """

    slot: int
    block_hash: bytes
    predecessor_hash: bytes
    block_number: int
    cbor_bytes: bytes
    header_cbor: Any = None
    vrf_output: bytes | None = None
    result: ChainSelectionResult | None = field(default=None, init=False)
    error: Exception | None = field(default=None, init=False)
    done: threading.Event = field(default_factory=threading.Event, init=False)


class RangeBlockGone(Exception):
    """A block of a block-fetch range is gone when the stream reaches it.

    Haskell: ``IteratorBlockGCed`` (Storage/ChainDB/API.hs), on which the
    block-fetch server throws ``BlockGCed`` (MiniProtocol/BlockFetch/
    Server.hs:144-146) and the connection ends.

    M7.7.7e interim, deleted with the legacy server (M7.7.12).
    """


class ChainDB:
    """Coordinator for ImmutableDB, VolatileDB, and LedgerDB.

    Maintains an in-memory chain fragment (last k blocks of the selected
    chain), a follower registry for chain-sync serving, and coordinates
    chain selection with fork switch notification.

    Haskell reference:
        Ouroboros.Consensus.Storage.ChainDB.Impl.openDBInternal

    Args:
        immutable_db: The open ImmutableDB
            (:func:`vibe.cardano.storage.immutable_db.impl.open_db` with the
            Cardano codec), which the ChainDB closes.
        volatile_db: The open VolatileDB
            (:func:`vibe.cardano.storage.volatile_db.impl.open_db` with the
            Cardano codec), which the ChainDB closes.
        ledger_db: The LedgerDB.
        k: The security parameter.
        lock: The ChainDB read/write lock (a new ``RWLock`` if ``None``).
        db_path: The database root, the directory holding ``immutable/`` and
            ``volatile/``. The Praos state cache is written there; ``None``
            writes no cache.
        add_block_tracer: Receives a :data:`TraceAddBlockEvent` each time the
            selected chain changes (Haskell's ``cdbTracer`` for
            ``TraceAddBlockEvent``); ``None`` traces nothing and costs nothing.
    """

    def __init__(
        self,
        immutable_db: ImmutableDB[Any],
        volatile_db: VolatileDB[Any],
        ledger_db: LedgerDB,
        k: int = 2160,
        lock: Any = None,
        db_path: Path | None = None,
        add_block_tracer: Callable[[TraceAddBlockEvent], None] | None = None,
    ) -> None:
        self.immutable_db = immutable_db
        self._add_block_tracer = add_block_tracer
        self.volatile_db = volatile_db
        self.ledger_db = ledger_db
        self._k = k
        self._db_path = db_path

        # Thread-safety: RWLock for concurrent read/exclusive write.
        # If not provided, creates a default instance (transparent in
        # single-threaded mode).
        if lock is None:
            from vibe.core.rwlock import RWLock

            lock = RWLock()
        self._lock = lock

        # Current selected chain tip (None if DB is empty).
        self._tip: _ChainTip | None = None

        # The block number of the immutable tip (None if empty).
        self._immutable_tip_block_number: int | None = None

        # In-memory chain fragment: last k blocks of selected chain, oldest-first.
        # Haskell ref: cdbChain TVar (AnchoredFragment)
        self._chain_fragment: list[FragmentEntry] = []
        self._fragment_index: dict[bytes, int] = {}

        # Tip change notification — generation counter + per-follower events.
        # The generation counter increments on every tip change; followers
        # compare against their last-seen generation to detect changes
        # without the lost-wakeup race of a shared threading.Event.
        # Haskell ref: STM retry on TVar read handles this naturally.
        self._tip_generation: int = 0
        self._follower_events: dict[int, threading.Event] = {}
        self._async_follower_events: dict[int, tuple[Any, Any]] = {}  # fid → (asyncio.Event, loop)

        # STM TVars for cross-thread shared state.
        # Haskell ref: cdbChain :: TVar (AnchoredFragment)
        from vibe.core.stm import TVar

        self.tip_tvar: TVar = TVar(None)  # _ChainTip | None
        self.fragment_tvar: TVar = TVar(([], {}))  # (fragment_list, index_dict)

        # Follower registry: id → ChainFollower
        # Haskell ref: cdbFollowers TVar
        self._followers: dict[int, Any] = {}
        self._next_follower_id: int = 0
        self._followers_lock = threading.Lock()
        # M7.7.7d interim (NET-M1), deleted with the legacy server at M7.7.12:
        # stands in for the single STM transaction of ``switchTo``
        # (ouroboros-consensus 88ae3dbc, Storage/ChainDB/Impl/ChainSel.hs:908-957),
        # which writes ``cdbChain`` and runs ``fhSwitchFork`` on every follower
        # at once. ``_process_block`` holds it across the tip/fragment write and
        # the follower notification; ``ChainFollower`` holds it while it reads
        # its instruction (Follower.hs:418-442) or moves (``forward``,
        # Follower.hs:444-530). Lock order is always ``_follower_view_lock``
        # -> ``_followers_lock`` -> ``ChainFollower._lock``.
        self._follower_view_lock = threading.Lock()

        # LedgerSeq for atomic nonce tracking (None until init_praos_state called).
        # Haskell ref: cdbLedgerDB :: LedgerDB
        self._ledger_seq: LedgerSeq | None = None
        # ``praos_nonce_tvar`` continues to hold the epoch_nonce bytes for
        # legacy callers and the forge-loop "fast" read path. ``praos_state_tvar``
        # publishes the FULL PraosState (epoch_nonce + candidate_nonce +
        # evolving_nonce + bookkeeping fields) so consumers can observe per-block
        # candidate motion across the epoch boundary instead of seeing a frozen
        # per-epoch epoch_nonce. Both are written atomically (state first, then
        # bytes) so a reader using bytes-shape will never observe a state newer
        # than the legacy bytes.
        self.praos_nonce_tvar: TVar = TVar(None)  # epoch nonce bytes | None
        self.praos_state_tvar: TVar = TVar(None)  # PraosState | None

        # Lock serializing all _process_block calls. Acquired by both
        # the chain-sel runner (for received blocks) and the forge loop
        # (for inline-processed forged blocks).
        self._chain_sel_lock = threading.Lock()

        # Chain selection queue — serializes all add_block processing
        # through a single thread. Haskell ref: cdbChainSelQueue (TBQueue)
        import queue

        self._chain_sel_queue: queue.Queue[BlockToAdd | None] = queue.Queue()
        self._chain_sel_thread: threading.Thread | None = None

    # ------------------------------------------------------------------
    # Praos nonce state (LedgerSeq)
    # ------------------------------------------------------------------

    def init_praos_state(
        self,
        genesis_hash: bytes,
        epoch_length: int,
        security_param: int,
        active_slot_coeff: float,
    ) -> None:
        """Create the initial LedgerSeq and set the praos nonce TVar.

        Called during node startup after genesis parameters are known.
        Creates a genesis PraosState and wraps it in a LedgerSeq anchored
        at the genesis hash.

        Haskell ref: initialisation of cdbLedgerDB with genesis ledger state.
        """
        from vibe.cardano.consensus.praos_state import genesis_praos_state

        initial_state = genesis_praos_state(
            genesis_hash=genesis_hash,
            epoch_length=epoch_length,
            security_param=security_param,
            active_slot_coeff=active_slot_coeff,
        )
        # B-2 Step 5: size the LedgerSeq retention window at ``2 * k`` so a
        # warm boot followed by a fork-switch rollback can still find an
        # intersection checkpoint and recompute the nonce, even when the
        # fork extends back close to ``k`` blocks. Without this, rollback
        # recompute requires a Mithril re-sync (see chaindb._process_block
        # error log).
        retention = compute_retention_window(self._k)
        self._ledger_seq = LedgerSeq(
            anchor_state=initial_state,
            anchor_hash=genesis_hash,
            max_rollback=retention,
        )
        # Publish the FULL state first so any observer reading state via the
        # new TVar already sees a fully-formed PraosState before the legacy
        # bytes TVar is updated.
        self.praos_state_tvar._write(initial_state)
        self.praos_nonce_tvar._write(initial_state.epoch_nonce)
        logger.info(
            "ChainDB: praos state initialised "
            "(epoch_nonce=%s, epoch_length=%d, k=%d, retention=%d)",
            initial_state.epoch_nonce.hex(),
            epoch_length,
            security_param,
            retention,
        )

    def _walk_chain(
        self,
        intersection_hash: bytes,
        tip_hash: bytes,
    ) -> list[tuple[int, bytes, bytes, bytes | None]]:
        """Walk backward from tip to intersection, return blocks oldest-first.

        Each element is (slot, block_hash, prev_hash, vrf_output).
        Used during fork switches to collect blocks on the new chain
        for LedgerSeq replay.

        Haskell ref: Paths.computeReversePath — walks backward through
        VolatileDB predecessor links.
        """
        blocks: list[tuple[int, bytes, bytes, bytes | None]] = []
        info_of = self.volatile_db.get_block_info()
        h = tip_hash
        while h and h != intersection_hash:
            info = info_of(h)
            if info is None:
                break
            vrf_out = self._header_vrf_output(h) or None
            prev = _prev_bytes(info)
            blocks.append((info.slot_no, info.hash, prev, vrf_out))
            h = prev
        blocks.reverse()
        return blocks

    def _header_vrf_output(self, block_hash: bytes) -> bytes:
        """The VRF output of a stored block, from its header on disk
        (:func:`header_vrf_output`); ``b""`` if the block is not stored or has
        none. The nonce path's value; the tiebreak reads :meth:`_chain_order_view`.
        """
        got = self.volatile_db.get_block_component(_GET_VRF_VIEW, block_hash)
        if got is None:
            return b""
        ctxt, raw_header = got
        return header_vrf_output(ctxt, raw_header) or b""

    # ------------------------------------------------------------------
    # Initial chain selection (startup)
    # ------------------------------------------------------------------

    async def initial_chain_selection(self) -> int:
        """Reconstruct the selected chain from on-disk storage.

        Called during startup to recover state from a previous run.
        Walks the VolatileDB successor map from the ImmutableDB tip
        anchor to find the best chain, then builds the chain fragment.

        Haskell ref:
            ChainSel.initialChainSelection — reads ImmutableDB tip,
            constructs maximal candidates from VolatileDB, runs chain
            selection, stores result in cdbChain TVar.

        Returns:
            Number of blocks in the reconstructed chain fragment.
        """
        # Step 1: the VolatileDB rebuilt its index from its files when it was
        # opened (VolatileDB/Impl/State.hs:303-450 mkOpenState); nothing to
        # load. Haskell reads its successor index here
        # (ChainSel.hs:159-164: getTipAnchor, filterByPredecessor).
        if self.volatile_db.get_max_slot_no() == NO_MAX_SLOT_NO:
            logger.info("ChainDB: no volatile blocks to restore")
            return 0
        info_of = self.volatile_db.get_block_info()
        succ_of = self.volatile_db.filter_by_predecessor()

        # Step 2: Find the anchor: the ImmutableDB tip, or genesis when the
        # ImmutableDB is empty.
        # Haskell ref: ImmutableDB.getTipAnchor — anchor of the chain fragment
        # (ChainSel.hs:161), AnchorGenesis for an empty ImmutableDB.
        imm_tip = _immutable_tip(self.immutable_db)
        anchor_hash = imm_tip.hash if imm_tip is not None else _ZERO_HASH
        # The anchor's real block number (getTipAnchor, ImmutableDB/API.hs:612-615);
        # -1 for genesis.
        anchor_block_number = imm_tip.block_no if imm_tip is not None else -1

        # Step 3: Walk successor chains from anchor to find all maximal candidates
        # Haskell ref: Paths.maximalCandidates — DFS through successor map
        def _walk_longest_chain(start_hash: bytes) -> list[BlockInfo]:
            """Iterative walk from start_hash to find the longest chain.

            Uses iterative traversal instead of recursive DFS to avoid
            stack overflow on long chains (k can be 2160+ on mainnet).
            At each fork, picks the successor with the highest block number.
            Successors are visited in ascending hash order, the order of
            Haskell's ``Set (HeaderHash blk)``.

            Haskell ref: Paths.maximalCandidates — but simplified to
            pick the best successor at each step (greedy) rather than
            enumerating all candidates.
            """
            chain: list[BlockInfo] = []
            current = start_hash
            while True:
                successors = sorted(succ_of(_chain_hash(current)))
                if not successors:
                    break
                # Pick the best successor (highest block number, then slot)
                best_succ = None
                best_info = None
                for succ_hash in successors:
                    info = info_of(succ_hash)
                    if info is None:
                        continue
                    if best_info is None or (
                        info.block_no > best_info.block_no
                        or (
                            info.block_no == best_info.block_no
                            and info.slot_no > best_info.slot_no
                        )
                    ):
                        best_succ = succ_hash
                        best_info = info
                if best_info is None or best_succ is None:
                    break
                chain.append(best_info)
                current = best_succ
            return chain

        chain = _walk_longest_chain(anchor_hash)
        logger.info(
            "ChainDB: chain walk from anchor %s found %d blocks (successors at anchor: %d)",
            anchor_hash.hex()[:16],
            len(chain),
            len(succ_of(_chain_hash(anchor_hash))),
        )
        candidates = [chain] if chain else []

        if not candidates:
            logger.info("ChainDB: volatile blocks loaded but no chain extends from anchor")
            return 0

        # Step 4: Select the best candidate
        # Haskell ref: preferAnchoredCandidate — highest block number, VRF tiebreak
        best = max(
            candidates,
            key=lambda chain: (
                chain[-1].block_no,
                chain[-1].slot_no,
            ),
        )

        # Step 5: Build chain fragment (last k blocks, oldest-first)
        if len(best) > self._k:
            best = best[-self._k :]

        fragment: list[FragmentEntry] = []
        for info in best:
            fragment.append(
                FragmentEntry(
                    slot=info.slot_no,
                    block_hash=info.hash,
                    block_number=info.block_no,
                    predecessor_hash=_prev_bytes(info),
                    header_cbor=self._stored_wrapped_header(info.hash, info.slot_no),
                )
            )

        # Step 6: Store the chain fragment and update tip
        self._chain_fragment = fragment
        self._fragment_index = {e.block_hash: i for i, e in enumerate(fragment)}

        tip_entry = fragment[-1]
        # The restored tip carries its VRF output, read from its stored header,
        # so the first tiebreak after a restart compares against it.
        self._tip = _ChainTip(
            slot=tip_entry.slot,
            block_hash=tip_entry.block_hash,
            block_number=tip_entry.block_number,
            vrf_output=self._header_vrf_output(tip_entry.block_hash),
        )
        self._immutable_tip_block_number = anchor_block_number

        # Update STM TVars
        self.tip_tvar._write(self._tip)
        self.fragment_tvar._write((list(self._chain_fragment), dict(self._fragment_index)))
        self._notify_tip_changed()

        logger.info(
            "ChainDB: initial chain selection — %d blocks, tip at slot %d block #%d "
            "(from %d chained volatile blocks, anchor block #%d)",
            len(fragment),
            tip_entry.slot,
            tip_entry.block_number,
            len(chain),
            anchor_block_number if anchor_block_number >= 0 else 0,
            extra={
                "event": "chaindb.initial_selection",
                "fragment_length": len(fragment),
                "tip_slot": tip_entry.slot,
                "tip_block": tip_entry.block_number,
                "volatile_chained": len(chain),
            },
        )
        return len(fragment)

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def k(self) -> int:
        """Security parameter."""
        return self._k

    # ------------------------------------------------------------------
    # Chain fragment queries
    # ------------------------------------------------------------------

    def get_current_chain(self) -> list[FragmentEntry]:
        """Return the current chain fragment (last k blocks, oldest-first).

        Haskell ref: Query.getCurrentChain — reads cdbChain, trims to k.
        """
        return list(self._chain_fragment)

    def get_tip_as_tip(self) -> Any:
        """Return the current tip as a chainsync Tip object."""
        from vibe.cardano.network.chainsync import Point, Tip

        if self._tip:
            return Tip(
                point=Point(slot=self._tip.slot, hash=self._tip.block_hash),
                block_number=self._tip.block_number,
            )
        return Tip(point=Point(slot=0, hash=b"\x00" * 32), block_number=0)

    # ------------------------------------------------------------------
    # Follower management
    # ------------------------------------------------------------------

    def new_follower(self) -> Any:
        """Create a new chain-sync follower starting at Origin.

        Haskell ref: ChainDB.newFollower
        """
        from vibe.cardano.storage.chain_follower import ChainFollower

        with self._followers_lock:
            fid = self._next_follower_id
            self._next_follower_id += 1
            self._follower_events[fid] = threading.Event()
            follower = ChainFollower(fid, self)
            self._followers[fid] = follower
        return follower

    def close_follower(self, follower_id: int) -> None:
        """Remove a follower when the peer disconnects."""
        with self._followers_lock:
            self._followers.pop(follower_id, None)
            self._follower_events.pop(follower_id, None)
            self._async_follower_events.pop(follower_id, None)

    def _register_async_follower(
        self,
        follower_id: int,
        async_event: Any,
        loop: Any,
    ) -> None:
        """Register an asyncio.Event + event loop for instant cross-thread wake.

        Called by ChainFollower.instruction() on first await. The event loop
        is needed for call_soon_threadsafe from _notify_tip_changed.
        """
        with self._followers_lock:
            self._async_follower_events[follower_id] = (async_event, loop)

    def _notify_tip_changed(self) -> None:
        """Wake all follower events so each sees the new tip.

        Uses loop.call_soon_threadsafe to set asyncio.Events from any thread,
        matching Haskell's STM retry instant-wake pattern. Falls back to
        threading.Event for followers that haven't registered async events.
        """
        with self._followers_lock:
            async_items = list(self._async_follower_events.items())
            event_items = list(self._follower_events.values())

        # Async followers — instant wake via call_soon_threadsafe
        for fid, (async_evt, loop) in async_items:
            try:
                loop.call_soon_threadsafe(async_evt.set)
            except RuntimeError:
                # Loop closed — remove stale registration
                with self._followers_lock:
                    self._async_follower_events.pop(fid, None)

        # Legacy threading.Event followers (backward compat)
        for evt in event_items:
            evt.set()

    def _notify_fork_switch(
        self,
        removed_hashes: set[bytes],
        intersection_point: Any,
    ) -> None:
        """Notify all followers of a fork switch.

        Called inside add_block atomically (no await) with the chain
        fragment update.

        Haskell ref: switchTo in ChainSel.hs — notifies followers in
        same STM transaction as cdbChain update.
        """
        with self._followers_lock:
            followers = list(self._followers.values())
        for follower in followers:
            follower.notify_fork_switch(removed_hashes, intersection_point)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def _process_block(
        self,
        slot: int,
        block_hash: bytes,
        predecessor_hash: bytes,
        block_number: int,
        cbor_bytes: bytes,
        header_cbor: Any = None,
        vrf_output: bytes | None = None,
    ) -> ChainSelectionResult:
        """Process a single block through the storage pipeline (private).

        Only called by the chain selection runner thread. External callers
        must use add_block() or add_block_async().

        1. Ignore blocks at or below the immutable tip.
        2. Store in VolatileDB: ``put_block`` returns once the block is
           written to disk, before chain selection runs.
        3. Run chain selection — if this block produces a better chain,
           update the tip and chain fragment.
        4. If fork switch: notify followers before returning.
        5. Check whether the immutable tip should advance.

        Haskell reference:
            Ouroboros.Consensus.Storage.ChainDB.Impl.addBlockAsync
            Ouroboros.Consensus.Storage.ChainDB.Impl.ChainSel.chainSelSync
            (ChainSel.hs:450-457: ``VolatileDB.putBlock`` then
            ``chainSelectionForBlock``)
        """
        t_start = time.monotonic()

        # --- Ignore blocks at or below immutable tip ---
        if (
            self._immutable_tip_block_number is not None
            and block_number <= self._immutable_tip_block_number
        ):
            logger.debug(
                "ChainDB: ignoring block %s at blockNo %d (immutable tip at blockNo %d)",
                block_hash.hex()[:16],
                block_number,
                self._immutable_tip_block_number,
            )
            tip_tuple = (
                (self._tip.slot, self._tip.block_hash, self._tip.block_number)
                if self._tip
                else None
            )
            return ChainSelectionResult(adopted=False, new_tip=tip_tuple)

        # --- Store in VolatileDB ---
        # Haskell: ChainSel.hs:450-457 (chainSelSync): ``VolatileDB.putBlock``
        # writes the block synchronously, then ``chainSelectionForBlock``. The
        # runner thread (or the forge thread, for add_block_inline) blocks on
        # the write, as Haskell's addBlockRunner does; no event loop waits on
        # it (add_block_async hands the call to a worker thread).
        # ``cbor_bytes`` is the disk encoding ``[era_tag, block]``; the block's
        # own header is authoritative for its hash, slot, number and
        # predecessor, as in Haskell, where the ChainDB receives the block.
        blk = decode_cardano_disk_block(cbor_bytes)
        hdr = blk.header
        hdr_prev = hdr.prev_hash.hash if isinstance(hdr.prev_hash, BlockHash) else _ZERO_HASH
        if (hdr.hash, hdr.slot, hdr.block_no, hdr_prev) != (
            block_hash,
            slot,
            block_number,
            predecessor_hash,
        ):
            logger.warning(
                "ChainDB: add_block arguments disagree with the block's header "
                "(hash %s/%s slot %d/%d blockNo %d/%d); using the header",
                block_hash.hex()[:16],
                hdr.hash.hex()[:16],
                slot,
                hdr.slot,
                block_number,
                hdr.block_no,
            )
            block_hash, slot, block_number, predecessor_hash = (
                hdr.hash,
                hdr.slot,
                hdr.block_no,
                hdr_prev,
            )
        self.volatile_db.put_block(blk)

        t_volatile = time.monotonic()

        # --- Chain selection (out-of-order safe) ---
        # Haskell ref: chainSelectionForBlock in ChainSel.hs
        #   1. Store block (done above)
        #   2. Check if block is reachable from current chain
        #   3. Walk successor map forward from predecessor's ALL successors
        #      to find the best candidate tip
        #   4. Switch if candidate is preferred over current tip
        old_tip = self._tip

        # Check reachability first — if block is unreachable, store but don't change.
        # Skip for first block (old_tip is None) — any block can start the chain.
        if old_tip is not None and not self._is_reachable_from_chain(block_hash):
            await self._maybe_advance_immutable()
            tip_tuple = (
                (old_tip.slot, old_tip.block_hash, old_tip.block_number) if old_tip else None
            )
            return ChainSelectionResult(adopted=False, new_tip=tip_tuple)

        # Walk successors forward from this block's predecessor's ALL successors
        candidate_bn, candidate_hash = self._best_candidate_from(block_hash, old_tip)

        # Determine if the candidate chain is better than current tip
        new_vrf = vrf_output or b""
        # M7.3.5: preferCandidate (longer, then comparePraos with the era's flavor).
        should_switch = old_tip is None or prefer_block_view(
            old_tip.block_number,
            lambda: self._chain_order_view(old_tip.block_hash),
            candidate_bn,
            lambda: self._chain_order_view(candidate_hash),
        )
        if should_switch and old_tip is not None and candidate_bn == old_tip.block_number:
            logger.info(
                "ChainDB: Praos tiebreak — switching to block %s at blockNo %d",
                candidate_hash.hex()[:16],
                candidate_bn,
            )

        if not should_switch:
            await self._maybe_advance_immutable()
            tip_tuple = (
                (old_tip.slot, old_tip.block_hash, old_tip.block_number) if old_tip else None
            )
            return ChainSelectionResult(adopted=False, new_tip=tip_tuple)

        # Switch to the candidate chain
        info_of = self.volatile_db.get_block_info()
        ct_info = info_of(candidate_hash)
        if ct_info is None:
            raise KeyError(candidate_hash)
        # The tip's VRF output, from the stored header (the tip may have been
        # found by the DFS rather than be this block). Chain selection does
        # not compare it: the tiebreak reads the SelectView (M7.3.5).
        candidate_vrf = self._header_vrf_output(candidate_hash) or (
            new_vrf if candidate_hash == block_hash else b""
        )
        new_tip = _ChainTip(
            slot=ct_info.slot_no,
            block_hash=candidate_hash,
            block_number=candidate_bn,
            vrf_output=candidate_vrf,
        )

        rollback_depth = 0
        removed_hashes: set[bytes] = set()
        intersection_hash: bytes | None = None

        if old_tip is not None:
            # Compute diff — handles both fork switches and gap-fill extensions
            rollback_depth, removed_hashes, intersection_hash = self._compute_chain_diff(
                candidate_hash
            )
        # The intersection the orphaned followers go back to: the anchor of
        # the old suffix (``ipoint``, Follower.hs:562). They are told after the
        # fragment write, under the follower view lock, below.
        ipoint = None
        if rollback_depth > 0 and intersection_hash is not None:
            from vibe.cardano.network.chainsync import Point as _Point

            intersection_info = info_of(intersection_hash)
            if intersection_info:
                ipoint = _Point(slot=intersection_info.slot_no, hash=intersection_hash)

        # --- LedgerSeq nonce update BEFORE tip TVar ---
        # Must happen before tip_tvar._write() so the forge loop's
        # STM transaction never sees a new tip with a stale nonce.
        # Haskell does this atomically in a single STM transaction
        # (switchTo in ChainSel.hs); we approximate by ordering the
        # writes: nonce first, tip second.
        if self._ledger_seq is not None:
            if rollback_depth > 0 and intersection_hash is not None:
                rolled = self._ledger_seq.rollback_to_hash(intersection_hash)
                if rolled is not None:
                    new_blocks = self._walk_chain(intersection_hash, candidate_hash)
                    missing_vrf = [h for _, h, _, v in new_blocks if not v]
                    if missing_vrf:
                        # Fork-switch replay needs VRF outputs for every
                        # traversed block. Substituting zeros silently
                        # corrupts the candidate_nonce and bakes the
                        # corruption into praos_state.cache.json — Blake2b is
                        # one-way, so it cannot be undone. ABORT instead.
                        #
                        # Previously we logged ERROR and let the tip TVar
                        # advance with a stale (un-evolved) nonce. That is
                        # the silent poisoning vector — downstream consumers
                        # (forge loop / leader-eval) had no way to detect
                        # that the chain moved forward while the nonce
                        # stood still. Now we raise so the offending block
                        # is REFUSED and the tip stays where it was.
                        msg = (
                            "LedgerSeq fork switch ABORTED: "
                            f"{len(missing_vrf)}/{len(new_blocks)} blocks missing "
                            f"VRF output (first: {missing_vrf[0].hex()[:16]}). "
                            "Refusing to corrupt nonce with zero-VRF substitution. "
                            "A Mithril re-sync is required to recover."
                        )
                        logger.error(msg)
                        raise ValueError(msg)
                    else:
                        for blk_slot, blk_hash, blk_prev, blk_vrf in new_blocks:
                            rolled = rolled.extend(
                                slot=blk_slot,
                                block_hash=blk_hash,
                                prev_hash=blk_prev,
                                vrf_output=blk_vrf,
                            )
                        self._ledger_seq = rolled
                else:
                    # B-2 Step 5: rollback intersection lies outside the
                    # retained checkpoint window. With ``2k`` retention this
                    # should be exceedingly rare; surface a structured
                    # WARNING so operators can spot pathological forks
                    # without code changes.
                    logger.warning(
                        "LedgerSeq.RollbackOverflow: intersection=%s "
                        "rollback_depth=%d seq_len=%d retention=%d k=%d "
                        "tip=%s — fork exceeds retained checkpoint window.",
                        intersection_hash.hex()[:16],
                        rollback_depth,
                        self._ledger_seq.length(),
                        self._ledger_seq.retention_window,
                        self._k,
                        self._ledger_seq.tip_hash().hex()[:16],
                    )
                    logger.error(
                        "LedgerSeq: no checkpoint at intersection %s (seq len=%d) — "
                        "rollback exceeds checkpoint window; nonce CANNOT be "
                        "recomputed without a Mithril re-sync.",
                        intersection_hash.hex()[:16],
                        self._ledger_seq.length(),
                    )
            else:
                # CRITICAL: source slot/prev_hash/vrf from ``ct_info`` (the
                # selected candidate tip's BlockInfo), NOT from the incoming
                # block's parameters. When chain selection walked successors
                # forward (``_best_candidate_from``), ``candidate_hash`` may
                # differ from the just-arrived ``block_hash``; in that case
                # ``predecessor_hash``/``slot``/``vrf_output`` describe the
                # arriving block, not the chosen tip, and using them would
                # bake the wrong ``lab_nonce`` into PraosState — the silent
                # poisoning vector documented in DIAGNOSE B.
                cand_prev = _prev_bytes(ct_info)
                cand_slot = ct_info.slot_no
                cand_vrf_out = candidate_vrf
                if cand_vrf_out:
                    self._ledger_seq = self._ledger_seq.extend(
                        slot=cand_slot,
                        block_hash=candidate_hash,
                        prev_hash=cand_prev,
                        vrf_output=cand_vrf_out,
                    )
                else:
                    # Silently skipping extend() while still advancing the
                    # tip TVar (below) was the original poisoning vector:
                    # the nonce froze on what should have been an
                    # evolving block, but downstream consumers could not
                    # observe the freeze. Promote to hard failure so the
                    # block is refused and the tip stays put.
                    msg = (
                        f"LedgerSeq: candidate at slot {cand_slot} has no VRF output — "
                        "refusing to advance tip with un-evolved nonce. "
                        "Investigate decoder regression (peer_manager VRF "
                        "extraction) or malformed peer header."
                    )
                    logger.error(msg)
                    raise ValueError(msg)
            # Write FULL PraosState first, then bytes — readers using the
            # legacy bytes TVar must never observe a state newer than the
            # bytes. Both writes happen BEFORE tip_tvar._write() so the
            # forge loop's STM transaction never sees a new tip with a stale
            # nonce. Haskell does this atomically in a single STM transaction
            # (switchTo in ChainSel.hs); we approximate by ordering the
            # writes: state first, bytes second, tip last.
            _new_praos_state = self._ledger_seq.tip_state()
            self.praos_state_tvar._write(_new_praos_state)
            self.praos_nonce_tvar._write(_new_praos_state.epoch_nonce)
            # Persist praos state so restarts don't need to re-derive the nonce.
            # B-2 Step 4: filename is now praos_state.cache.json (v3 format with
            # ``source: 'computed'`` metadata). The legacy praos_state.json
            # oracle is no longer written or read by the boot path.
            # The cache lives at the database root (the parent of volatile/).
            # It is written to a temporary file and renamed over the old one,
            # so a kill mid-write leaves the previous state, never a torn
            # file. The write-ahead goes away with the LedgerDB V2 port
            # (M7.6.x).
            if self._db_path is not None:
                try:
                    import os

                    from vibe.cardano.consensus.praos_state import PraosState

                    cache_path = self._db_path / PraosState.PERSIST_FILENAME
                    tmp_path = cache_path.with_name(cache_path.name + ".tmp")
                    self._ledger_seq.tip_state().save(tmp_path)
                    os.replace(tmp_path, cache_path)
                except Exception:
                    pass  # best-effort persistence

        t_ledger = time.monotonic()

        # The tip, the fragment and the followers change together, as
        # ``switchTo`` writes ``cdbChain`` and runs ``fhSwitchFork`` in one
        # ``atomically`` (ChainSel.hs:908-957): first the chain (:932), then,
        # if the switch rolls back, every follower (:951-957). A follower
        # reading under the same lock sees the old chain with its old
        # position, or the new chain with its rollback (M7.7.7d).
        with self._follower_view_lock:
            self._tip = new_tip
            self.tip_tvar._write(new_tip)

            # Fast path: simple extension (no rollback, direct child of old tip,
            # fragment already at capacity, slot ordering maintained).
            use_fast_path = (
                old_tip is not None
                and rollback_depth == 0
                and candidate_hash == block_hash
                and _prev_bytes(ct_info) == old_tip.block_hash
                and self._chain_fragment
                and ct_info.slot_no >= self._chain_fragment[-1].slot
            )

            # The fragment's hashes before a rebuild (traced only): empty on the
            # fast path, which only appends.
            old_hashes: set[bytes] = set()
            if use_fast_path:
                entry = FragmentEntry(
                    slot=ct_info.slot_no,
                    block_hash=candidate_hash,
                    block_number=candidate_bn,
                    predecessor_hash=_prev_bytes(ct_info),
                    header_cbor=header_cbor,
                )
                if self._chain_fragment:
                    prev_bn = self._chain_fragment[-1].block_number
                    if candidate_bn != prev_bn + 1:
                        logger.warning(
                            "ChainDB.FastPathGap: prev_bn=%d candidate_bn=%d slot=%d",
                            prev_bn,
                            candidate_bn,
                            ct_info.slot_no,
                        )
                self._chain_fragment.append(entry)
                self._fragment_index[candidate_hash] = len(self._chain_fragment) - 1

                if len(self._chain_fragment) > self._k:
                    excess = len(self._chain_fragment) - self._k
                    for e in self._chain_fragment[:excess]:
                        self._fragment_index.pop(e.block_hash, None)
                    self._chain_fragment = self._chain_fragment[excess:]
                    self._fragment_index = {
                        e.block_hash: i for i, e in enumerate(self._chain_fragment)
                    }

                self.fragment_tvar._write((list(self._chain_fragment), dict(self._fragment_index)))
            else:
                header_map = {e.block_hash: e.header_cbor for e in self._chain_fragment}
                if self._add_block_tracer is not None:
                    old_hashes = set(header_map)
                header_map[block_hash] = header_cbor
                self._rebuild_fragment_from_tip(candidate_hash, header_map)
            if rollback_depth > 0 and ipoint is not None:
                self._notify_fork_switch(removed_hashes, ipoint)

        if self._add_block_tracer is not None:
            self._trace_selection_change(
                use_fast_path=bool(use_fast_path),
                old_hashes=old_hashes,
                rollback_depth=rollback_depth,
                intersection_hash=intersection_hash,
            )

        t_chainsel = time.monotonic()

        logger.debug(
            "ChainDB: new tip block %s at slot %d, blockNo %d (rollback=%d, fragment=%d)",
            candidate_hash.hex()[:16],
            ct_info.slot_no,
            candidate_bn,
            rollback_depth,
            len(self._chain_fragment),
        )

        # Haskell-matching ChainDB events for log correlation.
        # At tip: match Haskell's format exactly (full hash).
        # During sync: debug per-block, periodic info summaries.
        full_hash = candidate_hash.hex()
        if rollback_depth > 0:
            logger.info(
                "Switched to a fork, new tip: %s at slot %d",
                full_hash,
                ct_info.slot_no,
            )
        else:
            now = time.monotonic()
            self._block_count_since_log = getattr(self, "_block_count_since_log", 0) + 1
            last_log_time = getattr(self, "_last_progress_log", 0.0)
            elapsed = now - last_log_time if last_log_time > 0 else 0
            if elapsed >= 10.0 and self._block_count_since_log > 10:
                # Bulk sync — summarize
                bps = self._block_count_since_log / elapsed
                logger.info(
                    "Syncing, block_no=%d slot=%d (%.0f blocks/sec)",
                    candidate_bn,
                    ct_info.slot_no,
                    bps,
                )
                self._block_count_since_log = 0
                self._last_progress_log = now
            elif elapsed >= 10.0 or last_log_time == 0:
                # At tip — match Haskell format
                logger.info(
                    "Chain extended, new tip: %s at slot %d",
                    full_hash,
                    ct_info.slot_no,
                )
                self._block_count_since_log = 0
                self._last_progress_log = now
            else:
                logger.debug(
                    "Chain extended, new tip: %s at slot %d",
                    full_hash,
                    ct_info.slot_no,
                )

        self._tip_generation += 1
        self._notify_tip_changed()
        t_notify = time.monotonic()

        await self._maybe_advance_immutable()

        return ChainSelectionResult(
            adopted=True,
            new_tip=(ct_info.slot_no, candidate_hash, candidate_bn),
            rollback_depth=rollback_depth,
            removed_hashes=removed_hashes,
            intersection_hash=intersection_hash,
        )

    def _trace_selection_change(
        self,
        *,
        use_fast_path: bool,
        old_hashes: set[bytes],
        rollback_depth: int,
        intersection_hash: bytes | None,
    ) -> None:
        """Trace the change of the selected chain ``_process_block`` just made:
        ``AddedToCurrentChain`` without a rollback, ``SwitchedToAFork`` with
        one (ChainSel.hs:967-976 ``mkTraceEvent``). The added blocks are the
        new chain fragment after the intersection; with no intersection on
        the fragment, the fragment entries that were not on the old one.
        A failing tracer never fails chain selection.
        """
        tracer = self._add_block_tracer
        if tracer is None:
            return
        frag = self._chain_fragment
        if not frag:
            return
        if use_fast_path:
            added = frag[-1:]
        else:
            idx = (
                self._fragment_index.get(intersection_hash)
                if intersection_hash is not None
                else None
            )
            if idx is not None:
                added = frag[idx + 1 :]
            else:
                added = [e for e in frag if e.block_hash not in old_hashes]
        if not added:
            return
        headers = tuple(TracePoint(e.slot, e.block_hash, e.block_number) for e in added)
        prev_hash = added[0].predecessor_hash
        tip = frag[-1]
        new_tip = TracePoint(tip.slot, tip.block_hash, tip.block_number)
        ev: TraceAddBlockEvent
        if rollback_depth > 0:
            inter = None
            if intersection_hash is not None:
                info = self.volatile_db.get_block_info()(intersection_hash)
                if info is not None:
                    inter = TracePoint(info.slot_no, intersection_hash, info.block_no)
            ev = SwitchedToAFork(new_tip, headers, prev_hash, rollback_depth, inter)
        else:
            ev = AddedToCurrentChain(new_tip, headers, prev_hash)
        try:
            tracer(ev)
        except Exception:  # noqa: BLE001 - tracing must not break chain selection
            logger.exception("ChainDB: add_block_tracer failed")

    # ------------------------------------------------------------------
    # Chain selection runner (serialized on dedicated thread)
    # ------------------------------------------------------------------

    def start_chain_sel_runner(self) -> None:
        """Launch the chain selection background thread.

        Must be called before any add_block() calls. The thread runs
        a while-loop pulling BlockToAdd entries from the queue and
        processing them one at a time.

        Haskell ref: addBlockRunner in Background.hs
        """
        import asyncio as _asyncio

        def _runner() -> None:
            loop = _asyncio.new_event_loop()
            try:
                while True:
                    entry = self._chain_sel_queue.get()
                    if entry is None:
                        break  # Shutdown sentinel
                    try:
                        with self._chain_sel_lock:
                            result = loop.run_until_complete(
                                self._process_block(
                                    slot=entry.slot,
                                    block_hash=entry.block_hash,
                                    predecessor_hash=entry.predecessor_hash,
                                    block_number=entry.block_number,
                                    cbor_bytes=entry.cbor_bytes,
                                    header_cbor=entry.header_cbor,
                                    vrf_output=entry.vrf_output,
                                )
                            )
                        entry.result = result
                    except Exception as exc:
                        entry.error = exc
                    finally:
                        entry.done.set()
            finally:
                loop.close()

        self._chain_sel_thread = threading.Thread(
            target=_runner,
            daemon=True,
            name="vibe-chainsel",
        )
        self._chain_sel_thread.start()
        logger.info("Chain selection runner started (thread=%s)", self._chain_sel_thread.name)

    def stop_chain_sel_runner(self) -> None:
        """Stop the chain selection background thread."""
        if self._chain_sel_thread is not None:
            self._chain_sel_queue.put(None)
            self._chain_sel_thread.join(timeout=5)
            self._chain_sel_thread = None
            logger.info("Chain selection runner stopped")

    def add_block(
        self,
        slot: int,
        block_hash: bytes,
        predecessor_hash: bytes,
        block_number: int,
        cbor_bytes: bytes,
        header_cbor: Any = None,
        vrf_output: bytes | None = None,
    ) -> ChainSelectionResult:
        """Enqueue a block for chain selection and wait for the result.

        This is the public API. It is synchronous -- callers on async
        event loops should use add_block_async() instead.

        Haskell ref: addBlockAsync + atomically (blockProcessed promise)
        """
        entry = BlockToAdd(
            slot=slot,
            block_hash=block_hash,
            predecessor_hash=predecessor_hash,
            block_number=block_number,
            cbor_bytes=cbor_bytes,
            header_cbor=header_cbor,
            vrf_output=vrf_output,
        )
        self._chain_sel_queue.put(entry)
        entry.done.wait()
        if entry.error is not None:
            raise entry.error
        assert entry.result is not None
        return entry.result

    def add_block_inline(
        self,
        slot: int,
        block_hash: bytes,
        predecessor_hash: bytes,
        block_number: int,
        cbor_bytes: bytes,
        header_cbor: Any = None,
        vrf_output: bytes | None = None,
    ) -> ChainSelectionResult:
        """Process a block inline on the caller's thread (no queue hop).

        Used by the forge loop for self-forged blocks. Acquires
        _chain_sel_lock to serialize with the queue-based runner.
        Avoids the queue latency that causes missed slot checks.

        The caller MUST be on a thread that can block (not an asyncio
        event loop). The forge loop runs on the main OS thread, so
        this is safe.
        """
        import asyncio as _asyncio

        with self._chain_sel_lock:
            # Use a temporary event loop for the async _process_block.
            # This is cheap (~10us) and avoids sharing the runner's loop.
            loop = _asyncio.new_event_loop()
            try:
                return loop.run_until_complete(
                    self._process_block(
                        slot=slot,
                        block_hash=block_hash,
                        predecessor_hash=predecessor_hash,
                        block_number=block_number,
                        cbor_bytes=cbor_bytes,
                        header_cbor=header_cbor,
                        vrf_output=vrf_output,
                    )
                )
            finally:
                loop.close()

    async def add_block_async(
        self,
        **kwargs: Any,
    ) -> ChainSelectionResult:
        """Async wrapper for add_block, for callers on event loops.

        Uses asyncio.to_thread to avoid blocking the caller's event loop.
        """
        import asyncio as _asyncio

        return await _asyncio.to_thread(self.add_block, **kwargs)

    async def get_tip(self) -> tuple[int, bytes, int] | None:
        """Return the current chain tip as (slot, hash, block_number).

        Haskell reference: Ouroboros.Consensus.Storage.ChainDB.API.getTip
        """
        if self._tip is None:
            return None
        return (self._tip.slot, self._tip.block_hash, self._tip.block_number)

    async def get_block(self, block_hash: bytes, slot: int | None = None) -> bytes | None:
        """Look up a block by hash, searching volatile then immutable.

        The ImmutableDB is read by point (slot and hash) only, as in Haskell:
        it has no hash index. A block not in the VolatileDB is found there
        when its slot is known: given as ``slot``, or found on the chain
        fragment or as the ImmutableDB tip. Without one, ``None``.

        Haskell reference:
            Ouroboros.Consensus.Storage.ChainDB.API.getBlockComponent (a
            ``RealPoint``), ``getAnyBlockComponent`` (ChainDB/Impl/Query.hs):
            VolatileDB first, then ``ImmutableDB.getBlockComponent``.
        """
        result = self.volatile_db.get_block_component(BlockComponent.GET_RAW_BLOCK, block_hash)
        if result is not None:
            return result
        if slot is None:
            idx = self._fragment_index.get(block_hash)
            if idx is not None:
                slot = self._chain_fragment[idx].slot
            else:
                imm_tip = _immutable_tip(self.immutable_db)
                if imm_tip is not None and imm_tip.hash == block_hash:
                    slot = imm_tip.slot_no
        if slot is None:
            return None
        found = self.immutable_db.get_block_component(
            BlockComponent.GET_RAW_BLOCK, RealPoint(slot, block_hash)
        )
        return found if isinstance(found, bytes) else None

    async def get_blocks(
        self,
        point_from: Any,
        point_to: Any,
    ) -> list[bytes] | None:
        """All of :meth:`stream_blocks`' blocks in one list, or ``None``.

        For tests and small ranges only: the block-fetch server streams
        (:meth:`stream_blocks`), as Haskell's does one ``iteratorNext`` at a
        time, so a request for a long range never holds the range in memory.
        A block that goes missing while the list is read gives ``None``.
        """
        stream = await self.stream_blocks(point_from, point_to)
        if stream is None:
            return None
        blocks: list[bytes] = []
        try:
            async for cbor in stream:
                blocks.append(cbor)
        except RangeBlockGone:
            return None
        return blocks

    async def stream_blocks(
        self,
        point_from: Any,
        point_to: Any,
    ) -> AsyncIterator[bytes] | None:
        """An iterator over the blocks of the range ``[point_from, point_to]``
        for block-fetch, oldest first, or ``None`` (``MsgNoBlocks``) for an
        unknown range.

        The range is checked before the first block is read, as
        ``ChainDB.stream`` returns ``Left UnknownRange`` before the server
        sends ``MsgStartBatch`` (MiniProtocol/BlockFetch/Server.hs:120-131).
        Blocks are then read one at a time (``sendBlocks``, :133-146): only
        the VolatileDB part's hashes are held, never the blocks. A block that
        is gone when it is read raises :class:`RangeBlockGone`, where Haskell's
        iterator gives ``IteratorBlockGCed`` and the server throws
        ``BlockGCed``.

        Haskell: ``ChainDB.stream`` with ``StreamFromInclusive`` and
        ``StreamToInclusive`` (``newIterator``, ouroboros-consensus 88ae3dbc,
        Storage/ChainDB/Impl/Iterator.hs:254-450), as the block-fetch server
        opens it (``blockFetchServer'``, MiniProtocol/BlockFetch/Server.hs:87-146),
        across both databases:

        * an end at or below the ImmutableDB tip is streamed from the
          ImmutableDB (``streamFromImmutableDB``, :276-337, :357-377), both
          bounds checked by hash and slot (``MissingBlock`` otherwise);
        * else the path is walked back from the end through the VolatileDB
          (``computePath``, Paths.hs:148-212): complete if it reaches the
          start (``CompletelyInVolatileDB``), unknown if the end is not there
          (``NotInVolatileDB``, ``ForkTooOld``) or it reaches genesis
          (``InvalidIteratorRange``); if it leaves the VolatileDB first
          (``PartiallyInVolatileDB``) the start must be in the ImmutableDB and
          the path must rest on its tip, or pass through it, which is then
          the switchover (``streamFromBoth``, Iterator.hs:385-450).

        Every ``UnknownRange`` is ``None``. A VolatileDB block garbage-collected
        before it is read is read from the ImmutableDB (Iterator.hs:188-190);
        one in neither is ``None`` too, where Haskell's iterator gives
        ``IteratorBlockGCed`` and the server throws ``BlockGCed``.

        M7.7.7e interim (before: the walk stopped at the first block the
        VolatileDB did not have and served the rest, so a range starting in the
        ImmutableDB lost its first blocks), deleted with the legacy server
        (M7.7.12).
        """
        from vibe.cardano.network.chainsync import Point

        if not isinstance(point_from, Point) or not isinstance(point_to, Point):
            # A bound at genesis: Haskell's server throws NoGenesisBlock.
            return None
        if point_from.slot > point_to.slot:
            # validBounds (Iterator.hs:255-257): InvalidIteratorRange.
            return None
        imm_tip = _immutable_tip(self.immutable_db)
        if imm_tip is not None and point_to.slot <= imm_tip.slot_no:
            if not self._immutable_bounds_known(point_from, point_to):
                return None
            return self._stream_range(point_from, point_to, [])

        info_of = self.volatile_db.get_block_info()
        info = info_of(point_to.hash)
        if info is None or info.slot_no != point_to.slot:
            return None  # NotInVolatileDB: ForkTooOld
        path: list[BlockInfo] = []
        rests_on: bytes | None = None
        while True:
            path.append(info)
            if info.hash == point_from.hash and info.slot_no == point_from.slot:
                break  # CompletelyInVolatileDB
            prev = _prev_bytes(info)
            if prev == _ZERO_HASH:
                return None  # StoppedAtGenesis with an inclusive start
            nxt = info_of(prev)
            if nxt is None:
                rests_on = prev  # PartiallyInVolatileDB
                break
            info = nxt
        path.reverse()

        # The VolatileDB part as (hash, slot): the slot finds a block in the
        # ImmutableDB if it was copied there and garbage-collected since the
        # walk (the ImmutableDB is read by point; it has no hash index).
        blocks = [(i.hash, i.slot_no) for i in path]
        if rests_on is None:
            return self._stream_range(None, None, blocks)
        if imm_tip is None:
            return None  # streamFromBoth on an empty ImmutableDB: ForkTooOld
        hashes = [h for h, _ in blocks]
        if rests_on == imm_tip.hash:
            pass
        elif imm_tip.hash in hashes:
            blocks = blocks[hashes.index(imm_tip.hash) + 1 :]
        else:
            return None  # the path never fitted onto the tip: ForkTooOld
        imm_to = Point(slot=imm_tip.slot_no, hash=imm_tip.hash)
        if not self._immutable_bounds_known(point_from, imm_to):
            return None
        return self._stream_range(point_from, imm_to, blocks)

    def _immutable_bounds_known(self, point_from: Any, point_to: Any) -> bool:
        """Both bounds are stored in the ImmutableDB at their slots, or the
        range is ``MissingBlock`` (Storage/ImmutableDB/Impl/Iterator.hs:
        119-187, checked before the iterator is returned).

        M7.7.7e interim, deleted with the legacy server (M7.7.12).
        """
        imm = self.immutable_db
        return has_block(imm, RealPoint(point_from.slot, point_from.hash)) and has_block(
            imm, RealPoint(point_to.slot, point_to.hash)
        )

    async def _stream_range(
        self, imm_from: Any, imm_to: Any, volatile_blocks: list[tuple[bytes, int]]
    ) -> AsyncIterator[bytes]:
        """The ImmutableDB part ``[imm_from, imm_to]`` (none if ``imm_from``
        is ``None``), then the VolatileDB part, one block at a time.

        Haskell: ``streamFromImmutableDB`` / ``streamFromBoth`` and
        ``iteratorNext`` (Storage/ChainDB/Impl/Iterator.hs:357-450, 518-600),
        over ``ImmutableDB.stream`` (Storage/ImmutableDB/Impl/Iterator.hs:
        119-279). A VolatileDB block garbage-collected before it is read is
        read from the ImmutableDB (Iterator.hs:188-190, through
        :meth:`get_block`); one in neither raises :class:`RangeBlockGone`.

        M7.7.7e interim, deleted with the legacy server (M7.7.12).
        """
        if imm_from is not None:
            it = self.immutable_db.stream(
                BlockComponent.GET_RAW_BLOCK,
                StreamFromInclusive(RealPoint(imm_from.slot, imm_from.hash)),
                StreamToInclusive(RealPoint(imm_to.slot, imm_to.hash)),
            )
            if isinstance(it, EmptySlot | WrongHash | NewerThanTip):
                # Checked before the stream was returned; the ImmutableDB
                # only grows, so a bound cannot go missing since.
                raise RangeBlockGone(imm_from.hash)
            try:
                while not isinstance(step := it.next(), IteratorExhausted):
                    yield step.value
            finally:
                it.close()
        for h, slot in volatile_blocks:
            cbor = await self.get_block(h, slot)
            if cbor is None:
                raise RangeBlockGone(h)
            yield cbor

    # ------------------------------------------------------------------
    # Chain selection helpers (out-of-order safe)
    # ------------------------------------------------------------------

    # M7.3.5: the chain-order view of a stored block, for the two tiebreak sites.
    def _chain_order_view(self, block_hash: bytes) -> BlockChainOrderView | None:
        """The ``SelectView`` (and era) of a VolatileDB block's header, or ``None``.

        Only needed when two tips have the same block number. A tip that is
        only in the ImmutableDB never ties with a candidate: blocks at or
        below the immutable tip's block number are ignored.
        """
        got = self.volatile_db.get_block_component(_GET_VRF_VIEW, block_hash)
        if got is None:
            return None
        ctxt, raw_header = got
        return header_chain_order_view(ctxt, raw_header)

    def _best_candidate_from(
        self, start_hash: bytes, old_tip: _ChainTip | None = None
    ) -> tuple[int, bytes]:
        """Walk successor map forward to find the best reachable chain tip.

        Starts from start_hash's predecessor and evaluates ALL successor
        paths (not just paths through start_hash). This ensures sibling
        chains are considered when a gap-filling block arrives.

        Returns (block_number, tip_hash) of the best candidate.

        As Haskell's ChainSel does, the candidates preferred over our tip
        (``preferCandidate``) are tried first, and among them the greatest in
        the total ``Ord`` of ``SelectView`` wins; ``preferCandidate`` is not
        transitive, so the ``Ord`` maximum alone could pick a candidate that is
        not preferred while another one is.

        Haskell ref: Paths.maximalCandidates — evaluates all forward
        paths from the new block's predecessor's successors; ChainSel's
        chainSelectionForBlock filters them with preferAnchoredCandidate and
        sorts them with sortCandidates.

        Successors are visited in ascending hash order (Haskell's ``Set``).
        A block's chain-order view is read from its stored header only when
        a tiebreak needs it, once per call.
        """
        info_of = self.volatile_db.get_block_info()
        succ_of = self.volatile_db.filter_by_predecessor()
        info = info_of(start_hash)
        if info is None:
            return (0, start_hash)

        # Start from the predecessor's successors (all of them)
        pred_hash = _prev_bytes(info)
        roots = sorted(succ_of(_chain_hash(pred_hash))) or [start_hash]

        best_bn = 0
        best_hash = start_hash
        best_preferred: bool | None = None
        views: dict[bytes, BlockChainOrderView | None] = {}

        def view_of(h: bytes) -> Callable[[], BlockChainOrderView | None]:
            def get() -> BlockChainOrderView | None:
                if h not in views:
                    views[h] = self._chain_order_view(h)
                return views[h]

            return get

        # DFS from each root to find the longest path
        for root in roots:
            stack = [root]
            visited: set[bytes] = set()
            while stack:
                h = stack.pop()
                if h in visited:
                    continue
                visited.add(h)
                bi = info_of(h)
                if bi is None:
                    continue
                # M7.3.5: preferred over our tip first, then the SelectView Ord.
                preferred = old_tip is None or prefer_block_view(
                    old_tip.block_number,
                    view_of(old_tip.block_hash),
                    bi.block_no,
                    view_of(h),
                )
                if (
                    best_preferred is None
                    or (preferred and not best_preferred)
                    or (
                        preferred == best_preferred
                        and compare_block_views(
                            bi.block_no, view_of(h), best_bn, view_of(best_hash)
                        )
                        > 0
                    )
                ):
                    best_preferred = preferred
                    best_bn, best_hash = bi.block_no, bi.hash
                for succ in sorted(succ_of(BlockHash(h))):
                    stack.append(succ)

        return best_bn, best_hash

    def _is_reachable_from_chain(self, block_hash: bytes) -> bool:
        """Walk backward from block_hash through predecessor links.

        Returns True if we reach a block on the current chain fragment,
        the fragment's anchor (predecessor of oldest entry), or the
        immutable tip.

        Haskell ref: Paths.isReachable / computeReversePath
        """
        # Compute the anchor hash — predecessor of the oldest fragment entry
        anchor_hash: bytes | None = None
        if self._chain_fragment:
            anchor_hash = self._chain_fragment[0].predecessor_hash

        imm_tip = _immutable_tip(self.immutable_db)
        imm_tip_hash = imm_tip.hash if imm_tip is not None else None
        info_of = self.volatile_db.get_block_info()

        h = block_hash
        visited: set[bytes] = set()
        while h:
            if h in visited:
                return False  # cycle
            visited.add(h)
            # On current chain fragment?
            if h in self._fragment_index:
                return True
            # Is it the fragment anchor?
            if anchor_hash is not None and h == anchor_hash:
                return True
            # Is it the immutable tip?
            if imm_tip_hash is not None and h == imm_tip_hash:
                return True
            # Walk backward
            info = info_of(h)
            if info is None:
                return False
            h = _prev_bytes(info)
        return False

    # ------------------------------------------------------------------
    # Chain fragment management
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_header_from_block(block_cbor: bytes) -> list | None:
        """Extract wrapped header CBOR from a full block's CBOR bytes.

        Returns [era_index, CBORTag(24, header_bytes)] suitable for chain-sync
        serving, or None if extraction fails. The block's disk tag becomes the
        header's ``CardanoEras`` index through ``era_index_of_block_tag``
        (``decodeDiskHfcBlock`` tags vs the N2N header ``NS``).

        Haskell ref: getBlockHeader extracts the header from a SerializedBlock.
        """
        try:
            from vibe.cardano.consensus.hardfork.cardano.eras import era_index_of_block_tag
            from vibe.cardano.serialization import legacy_cbor

            decoded = legacy_cbor.loads(block_cbor)
            if hasattr(decoded, "tag"):
                era_tag = decoded.tag
                block_body = decoded.value
            elif isinstance(decoded, list) and isinstance(decoded[0], int):
                era_tag = decoded[0]
                block_body = decoded[1]
            else:
                era_tag = 0
                block_body = decoded
            hdr_arr = block_body[0] if isinstance(block_body, list) else block_body
            hdr_cbor = legacy_cbor.dumps(hdr_arr)
            era_index, _is_ebb = era_index_of_block_tag(era_tag)
            return [era_index, legacy_cbor.CBORTag(24, hdr_cbor)]
        except Exception:
            return None

    def _stored_wrapped_header(self, block_hash: bytes, slot: int) -> list | None:
        """The chain-sync header of a stored block, ``[era index, #6.24(header)]``,
        with the header's bytes as stored; ``None`` if neither database has it.

        Haskell: ``getBlockComponentFromHeader`` for ``GetNestedCtxt`` and
        ``GetRawHeader`` (ouroboros-consensus 88ae3dbc,
        Storage/ChainDB/Impl/Follower.hs:313-345), with the header read from
        disk as ``getAnyBlockComponent`` reads any component
        (Storage/ChainDB/Impl/Query.hs:576-626): the VolatileDB first; if it
        does not have the block, the ImmutableDB by ``RealPoint`` (its
        ``getBlockComponent``, ImmutableDB/Impl.hs:447-496, which answers a
        slot past its tip with ``NewerThanTip``); otherwise nothing. The caller raises
        ``ChainDbMissingBlock`` for ``None`` (``getAnyKnownBlockComponent``,
        Query.hs:558-574). The disk tag becomes the N2N index as in
        ``serialisedHeaderFromPair`` (Storage/Serialisation.hs:245-250;
        ouroboros-consensus-cardano Cardano/Node.hs:211-222):
        ``era_index_of_block_tag``.

        Byron: the legacy chain-sync wrapper has no Byron context, so a Byron
        header is wrapped as ``[0, #6.24(header)]`` (gap entry, M7.7.7d); the
        new server (``chainsync_server.py``) is correct.

        M7.7.7d interim (NET-M1), deleted with the legacy server at M7.7.12.
        """
        from vibe.cardano.consensus.hardfork.cardano.eras import era_index_of_block_tag
        from vibe.cardano.serialization import legacy_cbor

        got = self.volatile_db.get_block_component(_GET_VRF_VIEW, block_hash)
        if got is not None:
            ctxt, raw_header = got
            era_index, _is_ebb = era_index_of_block_tag(ctxt.disk_tag)
            return [era_index, legacy_cbor.CBORTag(24, bytes(raw_header))]
        # getBlockComponent by RealPoint (ImmutableDB/Impl.hs:447-496): the
        # ImmutableDB answers a slot past its tip with NewerThanTip, an empty
        # slot with EmptySlot and another block in it with WrongHash, all of
        # them Nothing here (eitherToMaybe, Query.hs:597-620).
        got = self.immutable_db.get_block_component(_GET_VRF_VIEW, RealPoint(slot, block_hash))
        if isinstance(got, EmptySlot | WrongHash | NewerThanTip):
            return None
        ctxt, raw_header = got
        era_index, _is_ebb = era_index_of_block_tag(ctxt.disk_tag)
        return [era_index, legacy_cbor.CBORTag(24, bytes(raw_header))]

    def _rebuild_fragment_from_tip(
        self,
        tip_hash: bytes,
        header_cbor_map: dict[bytes, Any],
    ) -> None:
        """Rebuild chain fragment by walking backward from tip.

        Haskell ref: cdbChain is an AnchoredFragment maintained
        incrementally, but we rebuild from VolatileDB predecessors.
        """
        fragment: list[FragmentEntry] = []
        info_of = self.volatile_db.get_block_info()
        h = tip_hash
        while h and (info := info_of(h)) is not None and len(fragment) < self._k:
            hdr = header_cbor_map.get(h)
            # A header not in the map (a block of the new fork) is read with
            # its stored bytes (``_stored_wrapped_header``). If that fails the
            # entry keeps no header and the follower reads it when it serves
            # the block, or raises ChainDbMissingBlock (M7.7.7d).
            if not hdr:
                hdr = self._stored_wrapped_header(h, info.slot_no)
                if hdr is None:
                    logger.warning(
                        "ChainDB.RebuildMissingHeader: bn=%d hash=%s",
                        info.block_no,
                        h.hex()[:16],
                    )
            fragment.append(
                FragmentEntry(
                    slot=info.slot_no,
                    block_hash=info.hash,
                    block_number=info.block_no,
                    predecessor_hash=_prev_bytes(info),
                    header_cbor=hdr,
                )
            )
            h = _prev_bytes(info)
        fragment.reverse()  # oldest first (predecessor chain order)
        # Diagnostic: check for block_no gaps in rebuilt fragment
        for i in range(1, len(fragment)):
            if fragment[i].block_number != fragment[i - 1].block_number + 1:
                logger.warning(
                    "ChainDB.FragmentGap: pos=%d prev_blk=%d next_blk=%d prev_slot=%d next_slot=%d prev_hash=%s next_hash=%s",
                    i,
                    fragment[i - 1].block_number,
                    fragment[i].block_number,
                    fragment[i - 1].slot,
                    fragment[i].slot,
                    fragment[i - 1].block_hash.hex()[:16],
                    fragment[i].block_hash.hex()[:16],
                )
        self._chain_fragment = fragment
        self._fragment_index = {e.block_hash: i for i, e in enumerate(fragment)}
        # Update STM TVar
        self.fragment_tvar._write((list(fragment), dict(self._fragment_index)))

    def _compute_chain_diff(
        self,
        new_block_hash: bytes,
    ) -> tuple[int, set[bytes], bytes | None]:
        """Compute rollback depth and removed hashes for a fork switch.

        Walks backward from the new block to find the intersection with
        the current chain fragment, then counts how many current-chain
        blocks are after the intersection (= rollback depth).

        Haskell ref: Paths.isReachable + computeReversePath
        """
        current_hashes = {e.block_hash for e in self._chain_fragment}

        # Walk new block backward to find intersection
        info_of = self.volatile_db.get_block_info()
        h = new_block_hash
        intersection: bytes | None = None
        while h and (info := info_of(h)) is not None:
            if h in current_hashes:
                intersection = h
                break
            h = _prev_bytes(info)

        if intersection is None:
            return (0, set(), None)

        # Count rollback: blocks on current chain after intersection
        removed: set[bytes] = set()
        idx = self._fragment_index.get(intersection)
        if idx is not None:
            for e in self._chain_fragment[idx + 1 :]:
                removed.add(e.block_hash)

        return (len(removed), removed, intersection)

    # ------------------------------------------------------------------
    # Immutable tip advancement
    # ------------------------------------------------------------------

    def _selected_chain_below_fragment(self, above_block_no: int) -> list[BlockInfo]:
        """The VolatileDB blocks of the selected chain older than the chain
        fragment and with a block number above ``above_block_no``, oldest
        first: the walk back through predecessors from the fragment's anchor
        (from the tip if the fragment does not end at it) until a block that
        is not stored or not above ``above_block_no``.

        The VolatileDB has no index by block number or slot (Haskell's has
        none either), so the blocks to copy to the ImmutableDB are found on
        the selected chain, which is where Haskell takes them from
        (Background.hs:171-205 ``copyToImmutableDB``: the oldest blocks of
        ``cdbChain``).
        """
        if self._tip is None:
            return []
        info_of = self.volatile_db.get_block_info()
        frag = self._chain_fragment
        if frag and frag[-1].block_hash == self._tip.block_hash:
            h = frag[0].predecessor_hash
        else:
            h = self._tip.block_hash
        out: list[BlockInfo] = []
        while (info := info_of(h)) is not None and info.block_no > above_block_no:
            out.append(info)
            h = _prev_bytes(info)
        out.reverse()
        return out

    async def advance_immutable(self, new_immutable_slot: int) -> int:
        """Explicitly advance the immutable tip to the given slot.

        Copies the selected chain's VolatileDB blocks with a slot at or
        below ``new_immutable_slot``, oldest first, then garbage-collects the
        VolatileDB below that slot.

        Haskell reference:
            Ouroboros.Consensus.Storage.ChainDB.Impl.copyToImmutableDB
            (Background.hs:171-205), garbageCollectBlocks (Background.hs:453-460)
        """
        info_of = self.volatile_db.get_block_info()
        chain: list[BlockInfo] = []
        h = self._tip.block_hash if self._tip is not None else None
        while h is not None and (info := info_of(h)) is not None:
            chain.append(info)
            h = _prev_bytes(info)
        to_promote = sorted(
            (info for info in chain if info.slot_no <= new_immutable_slot),
            key=lambda bi: bi.slot_no,
        )

        copied = 0
        for info in to_promote:
            cbor_bytes = self.volatile_db.get_block_component(
                BlockComponent.GET_RAW_BLOCK, info.hash
            )
            if cbor_bytes is None:
                continue
            try:
                self.immutable_db.append_block(decode_cardano_disk_block(cbor_bytes))
                copied += 1
                self._immutable_tip_block_number = info.block_no
            except Exception as exc:
                # copyToImmutableDB catches nothing: "This exception will make
                # sure that we shut down the node and that the next time we
                # start, validation will be enabled" (Background.hs:196-202).
                # The ported ImmutableDB raises FileSystemError for an I/O
                # failure and UnexpectedFailure once it has closed itself
                # (withOpenState, ImmutableDB/Impl/State.hs:228-280); both are
                # storage failures. Other errors keep the legacy skip
                # (STOR-IV-1, M7.6.7).
                if _is_storage_failure(exc):
                    raise
                logger.debug(
                    "ChainDB: skipped promoting block %s (slot %d)",
                    info.hash.hex()[:16],
                    info.slot_no,
                    exc_info=True,
                )

        self.volatile_db.garbage_collect(new_immutable_slot)
        logger.debug(
            "ChainDB: GC of volatile files below slot %d",
            new_immutable_slot,
        )
        return copied

    async def _maybe_advance_immutable(self) -> None:
        """Advance the immutable tip toward (tip - k).

        Called after every block addition. Promotes blocks in a bounded
        batch so the immutable tip catches up to the chain after large
        bootstrap gaps (e.g. fresh Mithril snapshot + long sync) without
        blocking the caller indefinitely.

        Haskell reference:
            Ouroboros.Consensus.Storage.ChainDB.Impl.copyToImmutableDB
            (Background.hs:171-205: copies the oldest blocks of the selected
            chain), then garbageCollectBlocks (Background.hs:453-460) at the
            new immutable tip's slot.
        """
        if self._tip is None:
            return

        imm_bn = self._immutable_tip_block_number
        if imm_bn is None:
            # The ImmutableDB tip is Origin: the first block to copy is the
            # selected chain's oldest (copyToImmutableDB copies the oldest
            # blocks of the chain, from the one after the ImmutableDB tip,
            # Background.hs:171-205), whatever its number: 0 on a chain from
            # genesis. Taking Origin as block 0 skipped a block 0, which the
            # VolatileDB GC below then deleted. The same rule as the
            # restart's anchor (chain[0].block_no - 1).
            oldest = self._selected_chain_below_fragment(-1)
            imm_bn = oldest[0].block_no - 1 if oldest else -1
        tip_bn = self._tip.block_number

        if tip_bn - imm_bn <= self._k:
            return

        # Promote at most this many blocks per call. Bounded to keep
        # add-block latency tolerable while still catching up faster
        # than new blocks arrive during sync (so the gap closes).
        max_per_call = 200
        promoted = 0
        last_promoted_slot: int | None = None
        below_fragment = iter(self._selected_chain_below_fragment(imm_bn))
        while promoted < max_per_call:
            if tip_bn - imm_bn <= self._k:
                break

            next_imm_bn = imm_bn + 1
            # The selected chain's block with the next block number.
            target_block = next(below_fragment, None)
            if target_block is None or target_block.block_no != next_imm_bn:
                break

            cbor_bytes = self.volatile_db.get_block_component(
                BlockComponent.GET_RAW_BLOCK, target_block.hash
            )
            if cbor_bytes is None:
                break
            try:
                # appendBlock (ImmutableDB/Impl.hs:498-623) of the decoded disk
                # block, the bytes the VolatileDB stored.
                self.immutable_db.append_block(decode_cardano_disk_block(cbor_bytes))
            except Exception as exc:
                # As in advance_immutable (Background.hs:196-202).
                if _is_storage_failure(exc):
                    raise
                logger.debug(
                    "ChainDB: skipped promoting block %s (slot %d)",
                    target_block.hash.hex()[:16],
                    target_block.slot_no,
                    exc_info=True,
                )
                break

            self._immutable_tip_block_number = target_block.block_no
            imm_bn = target_block.block_no
            last_promoted_slot = target_block.slot_no
            promoted += 1

        if promoted > 0 and last_promoted_slot is not None:
            # GC the volatile files whose blocks all lie below the new
            # immutable tip's slot, in one sweep (VolatileDB GC is strict:
            # the block at that slot stays, as Haskell's does).
            self.volatile_db.garbage_collect(last_promoted_slot)
            if promoted >= max_per_call:
                logger.info(
                    "ChainDB: immutable promotion catching up — "
                    "promoted %d blocks, imm_tip=#%d, tip=#%d (gap=%d)",
                    promoted,
                    imm_bn,
                    tip_bn,
                    tip_bn - imm_bn,
                )

    # ------------------------------------------------------------------
    # Misc
    # ------------------------------------------------------------------

    async def get_max_slot(self) -> int | None:
        """Return the maximum slot."""
        if self._tip is None:
            return None
        return self._tip.slot

    def close(self) -> None:
        """Close the ChainDB and its sub-stores."""
        self._closed = True
        self.volatile_db.close_db()
        self.immutable_db.close_db()

    @property
    def is_closed(self) -> bool:
        return getattr(self, "_closed", False)

    def set_immutable_tip(self, slot: int, block_hash: bytes, block_number: int) -> None:
        """Set the chain tip to the ImmutableDB tip (no volatile block extends it).

        Sets ``_tip`` and updates the tip TVar so that chain-sync can find an
        intersection point. ``slot``, ``block_hash`` and ``block_number`` are
        the ImmutableDB tip's (``ImmutableDB.get_tip()``), the anchor
        Haskell's ``ImmutableDB.getTipAnchor`` returns (ChainSel.hs:161,
        ImmutableDB/API.hs:612-615): a real block number, never an estimate.
        """
        padded_hash = block_hash[:32].ljust(32, b"\x00")

        self._tip = _ChainTip(
            slot=slot,
            block_hash=padded_hash,
            block_number=block_number,
        )
        self._immutable_tip_block_number = block_number
        self.tip_tvar._write(self._tip)

        # Add a single-entry chain fragment so chain-sync has an
        # intersection point at the immutable tip.
        entry = FragmentEntry(
            slot=slot,
            block_hash=padded_hash,
            block_number=block_number,
            predecessor_hash=b"\x00" * 32,  # unknown, but not needed for intersection
            header_cbor=b"",  # no header available from bulk import
        )
        self._chain_fragment = [entry]
        self._fragment_index = {padded_hash: 0}
        self.fragment_tvar._write(([entry], {padded_hash: 0}))

        logger.info(
            "Immutable tip set: slot=%d block_no=%d hash=%s",
            slot,
            block_number,
            padded_hash.hex()[:16],
        )

    def __repr__(self) -> str:
        tip_str = (
            f"slot={self._tip.slot}, blockNo={self._tip.block_number}" if self._tip else "empty"
        )
        return (
            f"ChainDB(tip=({tip_str}), "
            f"immutable_tip_blockNo={self._immutable_tip_block_number}, "
            f"k={self._k}, fragment={len(self._chain_fragment)})"
        )
