"""The node run shell: ``cardano-node run`` down to the node's threads.

The shell follows ``Ouroboros.Consensus.Node`` (cited as ``Node.hs``,
vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs) and cardano-node's
top level (vendor/cardano-node/cardano-node/src/Cardano/Node/Run.hs and
Handlers/TopLevel.hs, cited as ``Run.hs`` and ``TopLevel.hs``)::

    run_node(config)                                    Run.hs runNode
      run_shell(db_path, magic, ChainDbArgs(), open)   Node.hs runWith
        install_sig_term_handler()                      TopLevel.hs installSigTermHandler
        std_with_checked_db(db_path, magic, body)       Node.hs:825-848 stdWithCheckedDB
          check_db_marker -> with_lock_db -> run_with_checked_db
          body(last_shutdown_was_clean, continue_with_clean_chain_db):
            args.ensure_validate_all() if unclean       Node.hs:516-522 maybeValidateAll
            open(args) -> chain_db, start_threads       Node.hs:531-545 openChainDB
            continue_with_clean_chain_db(chain_db,      Node.hs:547 continueWithCleanChainDB
              threads until an exception)                Node.hs:483 withRegistry

The node's long-running threads (receive, serve, forge) are linked threads of
a :mod:`vibe.core.resource_registry` registry owned by the main thread, which
only waits. An exception in any of them is re-raised in the main thread as
``ExceptionInLinkedThread``, so the process exits with status 1, as
``forkLinkedThread`` threads end a Haskell node. ``SIGTERM`` raises
``SystemExit(0)`` and ``SIGINT`` ``KeyboardInterrupt`` in the main thread.
Either way the shell stops the threads, closes the ChainDB, and then
``run_with_checked_db`` writes the ``clean`` marker unless the exception
means database corruption. From the moment the main thread leaves its wait,
signals and failures of stopping threads cannot replace that first
exception, as GHC's masking ensures in Haskell (``_ShutdownMask``).

Each section below has one owner in the M7 rework (plan §3, ``VC/node/run.py``
row); ``_legacy_open_chain_db_and_ledger`` is the seam other modules replace.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import threading
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any, NoReturn

from vibe.cardano.consensus.slot_arithmetic import (
    SlotConfig,
    slot_to_wall_clock,
    wall_clock_to_slot,
)
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.immutable_db.types import ValidationPolicy
from vibe.cardano.storage.volatile_db.types import BlockValidationPolicy
from vibe.core.resource_registry import ResourceRegistry, with_registry
from vibe.core.rwlock import RWLock

from .config import NodeConfig
from .db_lock import with_lock_db
from .db_marker import check_db_marker
from .db_root_fs import DbRootFS
from .exit import is_storage_failure
from .forge_loop import forge_loop
from .inbound_server import (
    run_n2c_server as _run_n2c_server,
)
from .inbound_server import (
    run_n2n_server as _run_n2n_server,
)
from .peer_manager import PeerManager
from .recovery import LastShutDownWasClean, run_with_checked_db

__all__ = [
    "BlockValidationPolicy",
    "ChainDbArgs",
    "NodeThreads",
    "PeerManager",
    "SlotClock",
    "ValidationPolicy",
    "install_sig_term_handler",
    "run_node",
    "run_shell",
    "std_with_checked_db",
]

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# ChainDB arguments: the validation policies an unclean shutdown switches on
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChainDbArgs:
    """The ChainDB arguments the run shell sets: the two validation policies.

    Defaults are Haskell's: ``immValidationPolicy = ValidateMostRecentChunk``
    (.../Storage/ImmutableDB/Impl.hs:178) and ``volValidationPolicy =
    NoValidation`` (.../Storage/VolatileDB/Impl.hs:188). The ChainDB port
    (M7.6.9) replaces this with its full ``ChainDbArgs``; the ImmutableDB and
    VolatileDB ports honour the policies when they open.

    Haskell: ``ChainDbArgs`` (.../Storage/ChainDB/Impl/Args.hs), the
    ``cdbImmDbArgs``/``cdbVolDbArgs`` policy fields.
    """

    imm_validation_policy: ValidationPolicy = ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK
    vol_validation_policy: BlockValidationPolicy = BlockValidationPolicy.NO_VALIDATION

    def ensure_validate_all(self) -> ChainDbArgs:
        """Validate every chunk and every volatile block.

        Haskell: ``ensureValidateAll`` (.../Storage/ChainDB/Impl/Args.hs:162-175).
        """
        return replace(
            self,
            imm_validation_policy=ValidationPolicy.VALIDATE_ALL_CHUNKS,
            vol_validation_policy=BlockValidationPolicy.VALIDATE_ALL,
        )


# ---------------------------------------------------------------------------
# Legacy ChainDB and ledger open: one seam, replaced piece by piece
# ---------------------------------------------------------------------------


def _legacy_open_chain_db_and_ledger(config: NodeConfig, chain_db_args: ChainDbArgs) -> dict:
    """Open the legacy ChainDB, ledger, nonce and stake state; return the components.

    This is the pre-rework start-up, moved here unchanged so that each owner
    replaces its own part instead of editing the shell. It has no Haskell
    counterpart as a unit; Haskell's ``openChainDB`` (Node.hs:850-894) plus
    ``initNodeKernel`` replace it. Which module deletes what:

    * storage construction (``ChainDB``, ``initial_chain_selection``): the
      ChainDB cutover (M7.6.9) with ``ChainDB.open_db``. The ImmutableDB
      (M7.2.7, opened in place on ``<db>/immutable``, a Mithril download
      included; there is no import step) and the VolatileDB (M7.2.6) are
      already the Haskell-format ports;
    * the Praos nonce cache, the Mithril boot's snapshot ``HeaderState`` and
      its header replay (M7.3.14b, ``consensus.ledger.header_replay``) and the
      volatile replay: the ChainDB/LedgerDB system (M7.6.9). The env-gated
      legacy nonce oracle branch is gone (RUN-14, M7.8.18a);
    * the Arrow ledger snapshot restore, the Mithril stake, delegation and
      protocol-parameter seeding and the ``replay_cred_stakes`` pass: the
      LedgerDB and ledger systems (M7.6.x, M7.3.16);
    * ``NodeKernel`` construction: M7.8.18.

    ``chain_db_args`` carries the validation policies, and both stores open
    with them: ``ValidateAllChunks`` and ``ValidateAll`` after an unclean
    stop (Haskell's ``ensureValidateAll``, .../Storage/ChainDB/Impl/Args.hs:
    162-175), each with ``nodeCheckIntegrity`` as the block predicate (see
    :func:`_open_immutable_db` and :func:`_open_volatile_db`).
    """
    logger.info(
        "ChainDB arguments: ImmutableDB %s, VolatileDB %s",
        chain_db_args.imm_validation_policy.value,
        chain_db_args.vol_validation_policy.value,
    )
    components = asyncio.run(_legacy_async_init(config, chain_db_args))
    _legacy_replay_cred_stakes(
        config, components["chain_db"], components["node_kernel"], components["ledger_db"]
    )
    components["chain_db_args"] = chain_db_args
    return components


def _open_volatile_db(
    volatile_dir: Path,
    slots_per_kes_period: int,
    validation_policy: BlockValidationPolicy = BlockValidationPolicy.NO_VALIDATION,
    byron_block_config: Any = None,
) -> Any:
    """Open the VolatileDB in ``volatile_dir`` with Haskell's arguments.

    1000 blocks per file (``defaultArgs``, VolatileDB/Impl.hs:179-189),
    ``nodeCheckIntegrity`` as ``volCheckIntegrity`` (ChainDB/Impl/Args.hs:
    211,219; its Byron entry is ``byron_block_config``,
    :func:`node_byron_block_config`) and ``validation_policy`` as the run
    shell chose it:
    ``ValidateAll`` after an unclean stop (``ensureValidateAll``, Args.hs:
    162-175), which checks every block with the integrity check and
    truncates a file at the first block that fails it (Parser.hs
    ``parseBlockFile``, ``BlockCorruptedErr``), else ``NoValidation``. Names
    without a file id, such as the pre-cutover ``<hash>.block`` files, are
    ignored and traced (State.hs:303-343 ``mkOpenState``,
    ``InvalidFileNames``); a torn last block is truncated and traced.

    Haskell: ``VolatileDB.openDB`` (VolatileDB/Impl.hs:200-239) with the
    ``cdbVolDbArgs`` of ``openChainDB`` (Node.hs:850-894).
    """
    from vibe.cardano.storage.fs.io import io_has_fs
    from vibe.cardano.storage.volatile_db.cardano_codec import (
        CardanoVolatileCodec,
        cardano_check_integrity,
    )
    from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs, open_db
    from vibe.cardano.storage.volatile_db.types import InvalidFileNames, Truncate

    def trace(ev: object) -> None:
        if isinstance(ev, InvalidFileNames):
            names = [p.fs_path_to_list[-1] for p in ev.paths if p.fs_path_to_list]
            logger.warning(
                "VolatileDB: ignoring %d files without a file id in %s "
                "(pre-cutover <hash>.block files are never read; their blocks "
                "are fetched again). First: %s",
                len(names),
                volatile_dir,
                ", ".join(names[:3]),
            )
        elif isinstance(ev, Truncate):
            logger.warning(
                "VolatileDB: truncated %s at offset %d (%s)", ev.path, ev.offset, ev.error
            )

    integrity = cardano_check_integrity(slots_per_kes_period, byron_block_config)
    checked = 0

    def check_integrity(blk: Any) -> bool:
        nonlocal checked
        checked += 1
        return integrity(blk)

    started = time.monotonic()
    db = open_db(
        VolatileDbArgs(
            check_integrity=check_integrity,
            codec=CardanoVolatileCodec(),
            has_fs=io_has_fs(MountPoint(str(volatile_dir))),
            tracer=trace,
            # The VolatileDB port's own enum (run.py re-exports it), mapped by
            # value as before m7.2.6b deleted run.py's duplicate of it.
            validation_policy=BlockValidationPolicy(validation_policy.value),
        )
    )
    if validation_policy is BlockValidationPolicy.VALIDATE_ALL:
        logger.info(
            "VolatileDB: ValidateAll checked %d blocks in %.2f s",
            checked,
            time.monotonic() - started,
        )
    return db


def node_byron_block_config(config: NodeConfig) -> Any:
    """The Byron entry of the node's ``StorageConfig``, as the integrity check reads it.

    Haskell builds it once from the Byron genesis: ``protocolInfoCardano``
    runs ``protocolInfoByron`` on ``byronGenesis`` (ouroboros-consensus-cardano
    Cardano/Node.hs:568-601), which takes ``compactedGenesisConfig =
    compactGenesisConfig genesisConfig`` (Byron/Node.hs:255; compacting empties
    ``gdAvvmDistr`` only, Byron/Ledger/Config.hs:105-112), builds
    ``blockConfig = mkByronConfig compactedGenesisConfig pVer sVer``
    (Byron/Node.hs:257, 276-286) and stores ``topLevelConfigStorage =
    ByronStorageConfig blockConfig`` (Byron/Node.hs:236), which
    ``CardanoStorageConfig`` takes as its Byron entry (Cardano/Node.hs:866-867).
    Byron's ``nodeCheckIntegrity = verifyBlockIntegrity . getByronBlockConfig``
    (Byron/Node.hs:333) then reads two projections of it
    (Byron/Ledger/Config.hs:59-66): ``byronProtocolMagicId``, the genesis's
    ``gdProtocolMagicId`` (``configProtocolMagicId``), and
    ``byronEpochSlots = configEpochSlots``, ``kEpochSlots gdK`` = ``10 * k``
    (cardano-ledger Cardano/Chain/Genesis/Config.hs:91-113,
    Cardano/Chain/ProtocolConstants.hs:44-45);
    :func:`vibe.cardano.consensus.byron.integrity.byron_block_config` takes
    exactly those two from the parsed genesis.

    ``None`` for a config built without the genesis files (tests), whose
    stores hold no Byron blocks.
    """
    from vibe.cardano.consensus.byron.integrity import byron_block_config

    if config.cardano_protocol_params is None:
        return None
    return byron_block_config(config.cardano_protocol_params.byron_protocol_params.byron_genesis)


def node_immutable_db_chunk_info(config: NodeConfig) -> Any:
    """The ImmutableDB's chunk info for ``config``: ``nodeImmutableDbChunkInfo``.

    The hard-fork combinator takes the first era's
    (HardFork/Combinator/Node/InitStorage.hs:21-28), Byron's
    ``simpleChunkInfo . kEpochSlots . gdK`` (ouroboros-consensus-cardano
    Byron/Node.hs:313-319): chunks of the Byron genesis's ``10 * k`` slots,
    with room for an EBB. A config built without the genesis files (tests)
    has no Byron genesis; it gets Shelley's ``simpleChunkInfo . EpochSize .
    (* 10) . maxRollbacks`` (Shelley/Node/Common.hs:101-111), the same number
    on every Cardano network.
    """
    from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info, simple_chunk_info

    if config.cardano_protocol_params is not None:
        genesis = config.cardano_protocol_params.byron_protocol_params.byron_genesis
        return simple_chunk_info(genesis.epoch_slots)
    return cardano_chunk_info(config.security_param)


def _open_immutable_db(
    immutable_dir: Path,
    chunk_info: Any,
    validation_policy: ValidationPolicy,
    slots_per_kes_period: int,
    byron_block_config: Any = None,
) -> Any:
    """Open the ImmutableDB **in place** in ``immutable_dir``, the
    ``immutable/`` directory of the database (for a Mithril-restored
    database, the chunk files exactly as ``mithril-client cardano-db
    download`` left them; nothing is copied or converted).

    The arguments are Haskell's for a Cardano node: ``chunk_info`` from
    :func:`node_immutable_db_chunk_info`, the Cardano disk codec (Byron
    blocks decode with the codec config ``run_node`` registers),
    ``nodeCheckIntegrity`` as ``immCheckIntegrity``
    (:func:`~vibe.cardano.storage.volatile_db.cardano_codec.cardano_check_integrity`,
    the same predicate the VolatileDB gets, its Byron entry
    ``byron_block_config`` from :func:`node_byron_block_config`),
    ``validation_policy`` as the run shell chose it (``ValidateAllChunks``
    after an unclean stop, else ``ValidateMostRecentChunk``) and the default
    index cache. Validation keeps a block whose CRC-32 matches its secondary
    entry without calling the integrity check; a block with no entry or
    another CRC is kept when the check passes and truncates the chunk when
    it fails (``checkEntries``, ImmutableDB/Impl/Parser.hs:118-150), Byron
    blocks as the Shelley-based eras' (an EBB always passes,
    Byron/Ledger/Integrity.hs:58-68). Any exception from the open
    propagates, as ``openDB`` raises it.

    Haskell: ``ImmutableDB.openDB`` (ImmutableDB/Impl.hs:239-251) with the
    ``cdbImmDbArgs`` of ``openChainDB`` (Node.hs:869-879:
    ``nodeImmutableDbChunkInfo``, ``nodeCheckIntegrity``) on the
    ``immutable`` mount point (ChainDB/Impl/Args.hs:201,211,214).
    """
    from vibe.cardano.storage.fs.io import io_has_fs
    from vibe.cardano.storage.immutable_db.cardano_codec import CardanoImmutableCodec
    from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs, open_db
    from vibe.cardano.storage.immutable_db.types import (
        ChunkFileDoesntFit,
        ChunkValidationEvent,
        InvalidChunkFile,
        InvalidPrimaryIndex,
        InvalidSecondaryIndex,
        MissingChunkFile,
        MissingPrimaryIndex,
        MissingSecondaryIndex,
        NoValidLastLocation,
        ValidatedLastLocation,
    )
    from vibe.cardano.storage.volatile_db.cardano_codec import cardano_check_integrity

    if (immutable_dir / "chunks").is_dir():
        # A pre-M7.2.7 vibe-layout store (immutable/{chunks,primary,secondary}/).
        # Haskell's ImmutableDB only looks at NNNNN.{chunk,primary,secondary}
        # names (dbFilesOnDisk, ImmutableDB/Impl/Util.hs:83-93) and would open such a
        # directory as empty; refusing it instead keeps a stale database from
        # silently resyncing from genesis next to the old store.
        raise RuntimeError(
            f"{immutable_dir} holds a pre-M7.2.7 vibe-node block store "
            "(immutable/chunks/), which the node no longer reads. Make a "
            "Haskell-layout database from the Mithril download instead "
            "(infra/preview-sync/scripts/migrate-mithril-db.sh; "
            "docs/how-it-works/storage.md, 'Upgrading a Database From an "
            "Older vibe-node')"
        )

    def trace(ev: object) -> None:
        if isinstance(ev, ValidatedLastLocation):
            logger.info("ImmutableDB: validated up to chunk %d, tip %s", ev.chunk, ev.tip)
        elif isinstance(ev, NoValidLastLocation):
            logger.info("ImmutableDB: no valid block in %s; opening empty", immutable_dir)
        elif isinstance(ev, ChunkFileDoesntFit):
            logger.warning(
                "ImmutableDB: chunk does not fit its predecessor (expected %s, got %s)",
                ev.expected,
                ev.actual,
            )
        elif isinstance(ev, ChunkValidationEvent) and isinstance(
            ev.event,
            InvalidChunkFile
            | MissingChunkFile
            | MissingPrimaryIndex
            | MissingSecondaryIndex
            | InvalidPrimaryIndex
            | InvalidSecondaryIndex,
        ):
            logger.warning("ImmutableDB: %s", ev.event)

    return open_db(
        ImmutableDbArgs(
            has_fs=io_has_fs(MountPoint(str(immutable_dir))),
            chunk_info=chunk_info,
            check_integrity=cardano_check_integrity(slots_per_kes_period, byron_block_config),
            codec_config=CardanoImmutableCodec(),
            tracer=trace,
            validation_policy=validation_policy,
        )
    )


def _immutable_tip_header(immutable_db: Any) -> Any:
    """The decoded header of the ImmutableDB's tip block, or ``None`` when
    the ImmutableDB is empty or the header does not decode (a Byron block).

    The header is read from the tip's point (``GET_HEADER``: the bytes at the
    secondary entry's header offset, decoded by the Cardano disk codec), as
    Haskell's ``getBlockComponent`` reads it.
    """
    from vibe.cardano.binary.decoding import DecoderError
    from vibe.cardano.consensus.block.real_point import RealPoint
    from vibe.cardano.network.block import Origin
    from vibe.cardano.storage.immutable_db.api import BlockComponent

    tip = immutable_db.get_tip()
    if isinstance(tip, Origin):
        return None
    try:
        hdr = immutable_db.get_block_component(
            BlockComponent.GET_HEADER, RealPoint(tip.slot_no, tip.hash)
        )
    except (DecoderError, NotImplementedError, ValueError) as exc:
        logger.warning("ImmutableDB tip header %s does not decode (%s)", tip.hash.hex()[:16], exc)
        return None
    return hdr if hasattr(hdr, "prev_hash") else None


async def _restore_selected_chain(chain_db: Any, immutable_db: Any) -> int:
    """Initial chain selection, and the ImmutableDB tip as the chain tip when
    no volatile block extends it. Returns the number of restored blocks.

    ``initial_chain_selection`` rebuilds the selected chain from the
    VolatileDB files. With no candidate, the selection is the empty fragment
    anchored at the ImmutableDB tip (``curChain = Empty (AF.castAnchor i)``,
    ChainSel.hs:166-169), so the tip is the ImmutableDB's, with the block
    number the ImmutableDB keeps in its tip (``ImmutableDB.getTipAnchor``,
    ChainSel.hs:161; ImmutableDB/API.hs:612-615). The ChainDB ignores blocks
    at or below it and copies the next block number to the ImmutableDB. This
    is also the first start on a Mithril-restored database (its
    ``volatile/`` is empty or absent).

    Haskell: ``openDBInternal`` (ChainDB/Impl.hs:196-222: ``LedgerDB.openDB``
    then ``initialChainSelection``), ``initialChainSelection``
    (ChainSel.hs:130-180).
    """
    from vibe.cardano.network.block import Origin

    restored = await chain_db.initial_chain_selection()
    tip = immutable_db.get_tip()
    if restored == 0 and not isinstance(tip, Origin):
        chain_db.set_immutable_tip(tip.slot_no, tip.hash, block_number=tip.block_no)
    return restored


#: The suffix ``_reconcile_praos_cache`` renames a nonce cache to when the
#: cache does not belong to the restored chain.
STALE_PRAOS_CACHE_SUFFIX = ".stale"


async def _reconcile_praos_cache(
    chain_db: Any,
    immutable_db: Any,
    cache_path: Path,
    restored: int,
    *,
    can_rebuild: bool,
) -> None:
    """Make ``praos_state.cache.json`` describe the restored chain's tip, or
    set it aside.

    The cache is the nonce state after the last block the ChainDB adopted,
    written after that block's ``put_block``. It names no block, but its
    ``lab_nonce`` is the predecessor hash of the last block it applied
    (``praosStateLabNonce = prevHashToNonce (hvPrevHash b)``,
    ouroboros-consensus-protocol Praos.hs:505-516 ``reupdateChainDepState``).
    The restored chain is the ImmutableDB tip when ``restored`` is 0, else
    the chain fragment and its anchor.

    * ``lab_nonce`` is the tip's predecessor: the cache is at the tip; kept.
    * It is the predecessor of an earlier block of the restored chain: the
      process died after a block's write and before the cache write
      (``chainSelSync`` writes first, ChainSel.hs:450-457). The later blocks
      are applied to it, with the VRF output from their stored headers as
      ``ChainDB._process_block`` applies them, and the cache is rewritten.
    * Otherwise (the cache is ahead of the ImmutableDB tip on a pre-cutover
      database whose volatile blocks the VolatileDB ignores, or on a fork the
      restart did not select): with ``can_rebuild`` (the database is
      Mithril-restored, so the boot rebuilds the nonce from its ledger
      snapshot and the ImmutableDB headers after it) it is renamed to
      ``<name>.stale``; without, it is kept and an error is logged, as no
      other source exists.

    ``lab_nonce`` identifies a block by its predecessor, so a cache written
    at a sibling of a block on the restored chain is taken for that block.

    Haskell keeps no such file: the nonces are part of the ledger states the
    LedgerDB restores from a snapshot and the ImmutableDB
    (LedgerDB/API.hs:532-550 ``initialize``, :664-678
    ``replayStartingWith``), and ``initialChainSelection`` applies the
    VolatileDB blocks on top. The cache and this check go with the LedgerDB
    V2 port (M7.6.x).

    The cache is the legacy ``consensus.praos_state.PraosState``, the same
    state the live ChainDB path applies blocks to (``LedgerSeq.extend``), so a
    catch-up here computes what an uninterrupted run would have. It stays the
    legacy PraosState until the S3a post-C2 wiring module moves the ChainDB to
    ``consensus.protocol.praos.PraosState`` (see M7.3.3 remaining); that
    module moves the cache and this check together.
    """
    from vibe.cardano.consensus.praos_state import NEUTRAL, PraosState
    from vibe.cardano.network.block import BlockHash
    from vibe.cardano.storage.chaindb import header_vrf_output
    from vibe.cardano.storage.immutable_db.api import BlockComponent, tuple_component
    from vibe.cardano.storage.ledger_seq import LedgerSeq

    if not cache_path.exists():
        return
    try:
        cached = PraosState.load(cache_path, accept_v4=not can_rebuild)
    except Exception:
        return  # the cache load at boot reports and discards it
    if cached is None:
        return

    def lab_of(prev_hash: bytes) -> bytes:
        return NEUTRAL if prev_hash == NEUTRAL else prev_hash

    def prev_of_header(hdr: Any) -> bytes:
        return hdr.prev_hash.hash if isinstance(hdr.prev_hash, BlockHash) else NEUTRAL

    # The restored chain, oldest first, as (slot, hash, predecessor), and the
    # predecessor of its anchor when known.
    chain: list[tuple[int, bytes, bytes]] = []
    anchor: tuple[bytes, bytes] | None = None  # (anchor hash, its predecessor)
    imm_hdr = _immutable_tip_header(immutable_db)
    if restored == 0:
        if imm_hdr is not None:
            chain.append((imm_hdr.slot, imm_hdr.hash, prev_of_header(imm_hdr)))
    else:
        chain = [(e.slot, e.block_hash, e.predecessor_hash) for e in chain_db.get_current_chain()]
        anchor_hash = chain[0][2] if chain else None
        info = chain_db.volatile_db.get_block_info()(anchor_hash) if anchor_hash else None
        if info is not None:
            prev = info.prev_hash
            anchor = (anchor_hash, prev.hash if isinstance(prev, BlockHash) else NEUTRAL)
        elif imm_hdr is not None and anchor_hash == imm_hdr.hash:
            anchor = (anchor_hash, prev_of_header(imm_hdr))

    # The cache's block: its index in ``chain`` (-1 for the anchor) and hash.
    at: int | None = None
    at_hash = b""
    for i in range(len(chain) - 1, -1, -1):
        if lab_of(chain[i][2]) == cached.lab_nonce:
            at, at_hash = i, chain[i][1]
            break
    if at is None and anchor is not None and lab_of(anchor[1]) == cached.lab_nonce:
        at, at_hash = -1, anchor[0]

    if at is not None and at == len(chain) - 1:
        return  # the cache is at the restored tip

    missing = chain[at + 1 :] if at is not None else []
    vrf_view = tuple_component(BlockComponent.GET_NESTED_CTXT, BlockComponent.GET_RAW_HEADER)
    vrfs: list[bytes | None] = []
    for _, block_hash, _ in missing:
        got = chain_db.volatile_db.get_block_component(vrf_view, block_hash)
        vrfs.append(header_vrf_output(*got) if got is not None else None)
    if at is not None and all(vrfs):
        seq = LedgerSeq(cached, at_hash, max_rollback=len(missing) + 1)
        for (slot, block_hash, prev), vrf in zip(missing, vrfs, strict=True):
            seq = seq.extend(slot=slot, block_hash=block_hash, prev_hash=prev, vrf_output=vrf)
        tmp_path = cache_path.with_name(cache_path.name + ".tmp")
        seq.tip_state().save(tmp_path)
        tmp_path.replace(cache_path)
        logger.warning(
            "%s was %d block(s) behind the restored tip (stopped between a "
            "block's write and the cache write); applied them from the VolatileDB",
            cache_path.name,
            len(missing),
        )
        return

    if can_rebuild:
        stale = cache_path.with_name(cache_path.name + STALE_PRAOS_CACHE_SUFFIX)
        cache_path.replace(stale)
        logger.warning(
            "%s does not match the restored chain (tip %s); moved it to %s so "
            "the nonce is rebuilt from the ledger snapshot and the ImmutableDB "
            "blocks after it",
            cache_path.name,
            chain[-1][1].hex()[:16] if chain else "none",
            stale.name,
        )
    else:
        logger.error(
            "%s does not match the restored chain (tip %s) and the database is "
            "not Mithril-restored, so the nonce cannot be rebuilt; using it as it is",
            cache_path.name,
            chain[-1][1].hex()[:16] if chain else "none",
        )


def _is_mithril_restored_db(db_path: Path) -> bool:
    """Whether ``db_path`` holds a Haskell ledger snapshot, an entry of
    ``ledger/`` (``ChainDB/Impl/Args.hs:225``) whose name parses as a
    snapshot (``<slot>`` or ``<slot>_<suffix>``: ``snapshotFromPath``,
    LedgerDB/Snapshots.hs:305-315), as a Mithril-restored database does. The
    legacy boot seeds the nonce, stake, delegation and protocol parameters
    from it (what the removed ``VIBE_MITHRIL_SNAPSHOT_PATH`` used to switch
    on); a database vibe-node created itself has none, and an empty
    ``ledger/`` does not count.

    TODO(chaindb-ledgerdb: delete with the legacy bootstraps): once the
    LedgerDB writes its own snapshots to ``<db>/ledger/`` (S6, M7.6.9 /
    M7.4.26), a database synced from genesis passes this test too; the
    bootstraps it gates are deleted then, and this function with them.
    """
    ledger = db_path / "ledger"
    if not ledger.is_dir():
        return False
    for entry in ledger.iterdir():
        prefix = entry.name.split("_", 1)[0]
        if prefix.isascii() and prefix.isdigit():
            return True
    return False


async def _legacy_async_init(config: NodeConfig, chain_db_args: ChainDbArgs | None = None) -> dict:
    """Async initialisation: storage, ledger restore and the legacy bootstraps.

    ``chain_db_args`` carries the validation policies (``ChainDbArgs()`` when
    omitted); the ImmutableDB and the VolatileDB open with them (see
    :func:`_legacy_open_chain_db_and_ledger`).
    Returns a dict of initialised components for the threading phase.
    """
    import os

    from vibe.cardano.storage.chaindb import ADD_BLOCK_TRACE_ENV, ChainDB, log_add_block_event
    from vibe.cardano.storage.ledger import LedgerDB

    from .kernel import NodeKernel

    logger.info(
        "Starting vibe-node (magic=%d, %s:%d, producer=%s, %d peers)",
        config.network_magic,
        config.host,
        config.port,
        config.is_block_producer,
        len(config.peers),
    )

    # --- Storage ---
    db_path = config.db_path
    db_path.mkdir(parents=True, exist_ok=True)
    mithril_db = _is_mithril_restored_db(db_path)
    if chain_db_args is None:
        chain_db_args = ChainDbArgs()

    # Create shared locks
    chaindb_lock = RWLock()
    kernel_lock = RWLock()

    # The ImmutableDB, opened in place (M7.2.7): <db>/immutable is the
    # Haskell node's (or the Mithril download's) directory as it is.
    # One Byron BlockConfig for both stores: openChainDB passes
    # nodeCheckIntegrity (configStorage cfg) as immCheckIntegrity and
    # volCheckIntegrity (Node.hs:869-879).
    byron_block_config = node_byron_block_config(config)
    immutable_db = _open_immutable_db(
        db_path / "immutable",
        node_immutable_db_chunk_info(config),
        chain_db_args.imm_validation_policy,
        config.slots_per_kes_period,
        byron_block_config,
    )
    if mithril_db:
        # TODO(chaindb-ledgerdb: delete with replay.py): the replay anchor,
        # the ImmutableDB tip of the first boot, written only if absent.
        from vibe.cardano.sync.mithril import MITHRIL_ANCHOR_FILENAME, ensure_mithril_anchor

        ensure_mithril_anchor(db_path / MITHRIL_ANCHOR_FILENAME, immutable_db, config.epoch_length)
    volatile_db = _open_volatile_db(
        db_path / "volatile",
        config.slots_per_kes_period,
        chain_db_args.vol_validation_policy,
        byron_block_config,
    )
    ledger_db = LedgerDB(
        k=config.security_param,
        snapshot_dir=db_path / "ledger-snapshots",
    )
    chain_db = ChainDB(
        immutable_db=immutable_db,
        volatile_db=volatile_db,
        ledger_db=ledger_db,
        k=config.security_param,
        lock=chaindb_lock,
        db_path=db_path,
        # One log line per change of the selected chain, for the devnet
        # kill-cycle harness (infra/devnet/scripts/killcycle.sh). Haskell
        # prints these traces by default (Notice); vibe keeps them behind a
        # flag so a bulk sync does not log every block.
        add_block_tracer=(
            log_add_block_event if os.environ.get(ADD_BLOCK_TRACE_ENV) == "1" else None
        ),
    )

    # --- Initial chain selection (recover from previous run) ---
    # Haskell ref: openDB → initialChainSelection
    restored = await _restore_selected_chain(chain_db, immutable_db)
    from vibe.cardano.consensus.praos_state import PraosState as _PraosState

    await _reconcile_praos_cache(
        chain_db,
        immutable_db,
        db_path / _PraosState.PERSIST_FILENAME,
        restored,
        can_rebuild=mithril_db,
    )

    # Mithril-restored database (M7.3.14b): the newest usable ledger snapshot,
    # with the ImmutableDB headers after it re-applied to its HeaderState (the
    # Praos nonces), and its ExtLedgerState for the ledger view (M7.3.11b);
    # then the stake, delegation and protocol-parameter seeding from ledger/.
    # On every startup, so the forge loop has them after restarts.
    _mithril_praos_state = None
    _mithril_protocol_params = None
    _mithril_ext_ledger_state: Any = None
    _mithril_delegations = None
    if mithril_db:
        from vibe.cardano.consensus.ledger.header_replay import legacy_praos_state_of
        from vibe.cardano.sync.mithril import bootstrap_ext_ledger_state

        try:
            _snapshot_boot = bootstrap_ext_ledger_state(
                db_path, immutable_db, config.cardano_protocol_params
            )
            # Inside the try: a snapshot whose chain-dependent state is not
            # Conway's raises NonConwayHeaderInReplay here, and closes the ChainDB.
            # (None only from the in-place boot tests' stub.)
            if _snapshot_boot is not None:
                _mithril_praos_state = legacy_praos_state_of(
                    _snapshot_boot.header_state,
                    epoch_length=config.epoch_length,
                    security_param=config.security_param,
                    active_slot_coeff=config.active_slot_coeff,
                    randomness_stabilisation_window=(
                        _snapshot_boot.randomness_stabilisation_window
                    ),
                )
                _mithril_ext_ledger_state = _snapshot_boot.ext_ledger_state
        except BaseException:
            # Fail closed: no usable ledger snapshot (NoUsableLedgerSnapshot,
            # naming each snapshot tried, newest first, and why; Haskell would
            # replay from genesis, LedgerDB/API.hs:590-606, which vibe-node
            # cannot, so the node stops: Elder's decision of 2026-12-26), the
            # snapshot's point is not in the ImmutableDB
            # (replayStartingWith, LedgerDB/API.hs:687-692), a non-Conway header
            # or chain-dependent state, a missing or unreadable snapshot file
            # (Haskell's FsError), or an ImmutableDB failure (ChainDB rethrows those).
            chain_db.close()
            raise

        try:
            if config.protocol_params:
                from vibe.cardano.sync.mithril import bootstrap_protocol_params

                _mithril_protocol_params = bootstrap_protocol_params(
                    snapshot_dir=db_path,
                    genesis_params=config.protocol_params,
                )

            from vibe.cardano.sync.mithril import bootstrap_delegation_state

            _mithril_delegations = bootstrap_delegation_state(
                snapshot_dir=db_path,
            )
        except Exception as exc:
            # Reads of the ledger/ snapshot only; the ImmutableDB is not used.
            logger.warning("Mithril ledger-snapshot bootstrap failed: %s", exc)

    tip = await chain_db.get_tip()
    _db_empty = tip is None
    # Ledger restore
    snapshot_dir = db_path / "ledger-snapshots"
    if snapshot_dir.exists():
        snapshots = sorted(snapshot_dir.glob("*.arrow"), reverse=True)
        if snapshots:
            try:
                from vibe.cardano.storage.ledger import SnapshotHandle

                handle = SnapshotHandle(
                    snapshot_id="restore",
                    metadata={"path": str(snapshots[0])},
                )
                await ledger_db.restore(handle)
                logger.info("Ledger restored from snapshot (%d UTxOs)", ledger_db.utxo_count)
            except Exception as exc:
                logger.warning("Snapshot restore failed: %s", exc)

    if tip is not None:
        logger.info("ChainDB loaded: tip at slot %d", tip[0])
    else:
        logger.info("ChainDB loaded: empty (starting from genesis)")

    # --- NodeKernel ---
    node_kernel = NodeKernel(chain_db=chain_db, lock=kernel_lock)
    # The initial nonce is the Shelley genesis hash: genesisHashToPraosNonce
    # (Protocol/Shelley.hs:99-100). praos_state refuses anything but 32 bytes.
    nonce_seed = config.shelley_genesis_hash
    chain_db.init_praos_state(
        nonce_seed,
        config.epoch_length,
        config.security_param,
        config.active_slot_coeff,
    )
    # No nonce oracle file (RUN-14, removed in M7.8.18a). Haskell's
    # chain-dependent PraosState comes only from LedgerDB.initialize: a disk
    # snapshot or genesis, then an ImmutableDB replay (ouroboros-consensus
    # Storage/LedgerDB/API.hs:532-653 at 88ae3dbc). checkIsLeader takes
    # eta0 from praosStateEpochNonce of that state (Protocol/Praos.hs:426).
    # The computed cache below is vibe's own; the Mithril boot above reads the
    # snapshot's HeaderState and replays the ImmutableDB headers after it
    # (M7.3.14b). M7.6.9 replaces both with the LedgerDB.
    from vibe.cardano.consensus.praos_state import PraosState

    # Try to restore the deterministic cache (praos_state.cache.json). This is
    # written by ChainDB after every block — a node that was cleanly running
    # B-2 code before a restart can short-circuit the ImmutableDB replay by
    # picking up where it left off. If the file is missing or older than the
    # current PERSIST_VERSION, fall through to the ledger-snapshot state.
    _cache_path = db_path / PraosState.PERSIST_FILENAME
    if _cache_path.exists():
        try:
            # A v4 cache is kept unless the database is Mithril-restored
            # (PERSIST_VERSION 5: only those descend from the deleted nonce fold).
            _cached_praos = PraosState.load(_cache_path, accept_v4=not mithril_db)
            if _cached_praos is None:
                # Older version — discard and re-bootstrap.
                logger.warning(
                    "Discarding stale %s (older PERSIST_VERSION); will "
                    "re-bootstrap from the ledger snapshot",
                    PraosState.PERSIST_FILENAME,
                )
                try:
                    _cache_path.unlink()
                except OSError:
                    pass
            else:
                # Freshness guard: a cache whose ``current_epoch`` is more
                # than 1 epoch behind the ChainDB / ImmutableDB tip epoch
                # is treated as stale and discarded. This stops a forgotten
                # cache from silently re-anchoring across restarts after
                # the node was offline for multiple epochs.
                #
                # We derive the reference tip epoch from the ImmutableDB
                # tip's slot (a stable, on-disk source) rather than the
                # wall clock. ``cached_epoch + 1 < tip_epoch`` allows a
                # 1-epoch lag, which is normal during catch-up — we only
                # reject caches that are genuinely behind.
                _tip_epoch_ref: int | None = None
                _imm_tip = immutable_db.get_tip()
                _imm_tip_slot = getattr(_imm_tip, "slot_no", None)
                if _imm_tip_slot is not None and config.epoch_length > 0:
                    _tip_epoch_ref = _imm_tip_slot // config.epoch_length

                if _tip_epoch_ref is not None and _cached_praos.current_epoch + 1 < _tip_epoch_ref:
                    logger.warning(
                        "Discarding stale %s: cache epoch=%d is more than "
                        "1 epoch behind ImmutableDB tip epoch=%d "
                        "(immutable_tip_slot=%d, epoch_length=%d); will "
                        "re-bootstrap from the ledger snapshot",
                        PraosState.PERSIST_FILENAME,
                        _cached_praos.current_epoch,
                        _tip_epoch_ref,
                        _imm_tip_slot,
                        config.epoch_length,
                    )
                    try:
                        _cache_path.unlink()
                    except OSError:
                        pass
                else:
                    chain_db._ledger_seq._anchor_state = _cached_praos
                    chain_db._ledger_seq._checkpoints.clear()
                    # Publish full state alongside bytes so candidate/evolving
                    # nonces are visible to downstream consumers.
                    chain_db.praos_state_tvar._write(_cached_praos)
                    chain_db.praos_nonce_tvar._write(_cached_praos.epoch_nonce)
                    logger.info(
                        "Praos nonce restored: epoch_nonce=%s "
                        "(loaded from %s, epoch=%d, window=%s)",
                        _cached_praos.epoch_nonce.hex(),
                        PraosState.PERSIST_FILENAME,
                        _cached_praos.current_epoch,
                        _cached_praos.randomness_stabilisation_window,
                    )
                    _mithril_praos_state = None  # the cache wins over the snapshot state
        except ValueError as exc:
            # Structural corruption — discard and re-bootstrap.
            logger.warning(
                "Discarding corrupt %s (%s); will re-bootstrap from the ledger snapshot",
                PraosState.PERSIST_FILENAME,
                exc,
            )
            try:
                _cache_path.unlink()
            except OSError:
                pass
        except Exception as exc:
            logger.warning("Failed to restore praos state: %s", exc)

    # The ledger snapshot's nonces at the ImmutableDB tip (and no saved state): install them.
    if _mithril_praos_state is not None:
        chain_db._ledger_seq._anchor_state = _mithril_praos_state
        chain_db._ledger_seq._checkpoints.clear()
        # Publish full state alongside bytes so candidate/evolving
        # nonces are visible to downstream consumers.
        chain_db.praos_state_tvar._write(_mithril_praos_state)
        chain_db.praos_nonce_tvar._write(_mithril_praos_state.epoch_nonce)
        logger.info(
            "Praos nonce from the ledger snapshot: epoch_nonce=%s "
            "(header state replayed to the ImmutableDB tip, epoch=%d, window=%s)",
            _mithril_praos_state.epoch_nonce.hex(),
            _mithril_praos_state.current_epoch,
            _mithril_praos_state.randomness_stabilisation_window,
        )
        # Replay volatile chain fragment through ledger_seq to evolve nonce
        # through each block's VRF output. Without this, restarts skip the
        # per-block nonce updates from epochs between the Mithril snapshot
        # and the current tip, causing the forge loop to use the wrong nonce.
        fragment = getattr(chain_db, "_chain_fragment", None) or []
        logger.info("Nonce replay: fragment has %d entries", len(fragment))
        if fragment:
            from vibe.cardano.consensus.hardfork.cardano.eras import era_of_block_tag
            from vibe.cardano.serialization.block import decode_block_header_raw

            replayed = 0
            skipped_no_cbor = 0
            skipped_no_vrf = 0
            skipped_error = 0
            first_error = None
            from vibe.cardano.storage.immutable_db.api import BlockComponent

            for entry in fragment:
                block_cbor = chain_db.volatile_db.get_block_component(
                    BlockComponent.GET_RAW_BLOCK, entry.block_hash
                )
                if block_cbor is None:
                    skipped_no_cbor += 1
                    continue
                try:
                    # Extract VRF output from block using the existing decoder
                    from vibe.cardano.serialization import legacy_cbor

                    outer = legacy_cbor.loads(block_cbor)
                    era_tag = outer[0]
                    block_data = outer[1].value if hasattr(outer[1], "value") else outer[1]
                    try:
                        era, _is_ebb = era_of_block_tag(era_tag)
                        hdr = decode_block_header_raw(block_data, era)
                        vrf_output = getattr(hdr, "vrf_output", None) or getattr(
                            hdr, "vrf_result", None
                        )
                        if isinstance(vrf_output, (list, tuple)):
                            vrf_output = vrf_output[1] if len(vrf_output) >= 2 else None
                    except NotImplementedError, ValueError, Exception:
                        # Fallback: manual CBOR extraction
                        block_inner = (
                            legacy_cbor.loads(block_data)
                            if isinstance(block_data, bytes)
                            else block_data
                        )
                        header_data = block_inner[0]
                        if isinstance(header_data, bytes):
                            header_data = legacy_cbor.loads(header_data)
                        header_body = (
                            header_data[0]
                            if isinstance(header_data, (list, tuple))
                            else header_data
                        )
                        # VRF result is at index 5 in Conway header body:
                        # [block_no, slot, prev_hash, issuer_vkey, vrf_vkey, vrf_result, ...]
                        vrf_result = (
                            header_body[5]
                            if isinstance(header_body, (list, tuple)) and len(header_body) > 5
                            else None
                        )
                        vrf_output = None
                        if isinstance(vrf_result, (list, tuple)) and len(vrf_result) >= 2:
                            vrf_out = vrf_result[1]
                            if isinstance(vrf_out, bytes):
                                vrf_output = vrf_out
                    if vrf_output and isinstance(vrf_output, bytes):
                        chain_db._ledger_seq = chain_db._ledger_seq.extend(
                            slot=entry.slot,
                            block_hash=entry.block_hash,
                            prev_hash=entry.predecessor_hash,
                            vrf_output=vrf_output,
                        )
                        replayed += 1
                    else:
                        skipped_no_vrf += 1
                except Exception as exc:
                    skipped_error += 1
                    if first_error is None:
                        first_error = f"slot {entry.slot}: {exc}"
            logger.info(
                "Nonce replay: %d replayed, %d no_cbor, %d no_vrf, %d errors%s",
                replayed,
                skipped_no_cbor,
                skipped_no_vrf,
                skipped_error,
                f" (first error: {first_error})" if first_error else "",
            )
            if replayed:
                _replay_tip_state = chain_db._ledger_seq.tip_state()
                # Publish full state alongside bytes so candidate/evolving
                # nonces are visible to downstream consumers.
                chain_db.praos_state_tvar._write(_replay_tip_state)
                chain_db.praos_nonce_tvar._write(_replay_tip_state.epoch_nonce)
                logger.info(
                    "Nonce replayed through %d volatile blocks, epoch_nonce=%s",
                    replayed,
                    chain_db._ledger_seq.tip_state().epoch_nonce.hex()[:16],
                )
    node_kernel.init_nonce(chain_db=chain_db)
    if _mithril_delegations:
        # Seed the full delegation state so SNAP rotation works.
        deleg_map, rewards_map, pool_ids, cred_stakes, pool_params = _mithril_delegations
        for cred, pool in deleg_map.items():
            node_kernel._delegation_state.delegations[cred] = pool
        for pid, params in pool_params.items():
            # Phase 2B / VNODE-416: seed real PoolParams so the boundary hook's
            # mark_pool_distr can read vrf_keyhash (an empty dict would give
            # an empty VRF key hash in the next epoch's PoolDistr).
            if pid not in node_kernel._delegation_state.pools:
                node_kernel._delegation_state.pools[pid] = params
        node_kernel._cred_stakes = cred_stakes
        logger.info(
            "Delegation state from Mithril: %d delegations, %d rewards, %d pools, %d cred_stakes, %d pool_params",
            len(deleg_map),
            len(rewards_map),
            len(pool_ids),
            len(cred_stakes),
            len(pool_params),
        )

    # The ledger view's source (M7.3.11b): the Mithril snapshot's ExtLedgerState,
    # whose nesPd is the exact leader-check stake (getLedgerView). An empty DB
    # with no snapshot starts from ``pInfoInitLedger`` (M7.3.16): the genesis
    # ExtLedgerState ``protocolInfoCardano`` built at start-up, which the
    # LedgerDB starts from on an empty database (``initialize`` falling back to
    # ``initFromGenesis``, LedgerDB/API.hs:532-658; that path is plan module 6.4's).
    # Its nesPd is the genesis staking, so the node leads from slot 0 as the
    # Haskell nodes do.
    if _mithril_ext_ledger_state is not None and config.cardano_protocol_params is not None:
        from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config

        node_kernel.set_ext_ledger_state(
            cardano_ledger_config(config.cardano_protocol_params), _mithril_ext_ledger_state
        )
    elif _db_empty and config.protocol_info is not None:
        pinfo = config.protocol_info
        node_kernel.set_ext_ledger_state(pinfo.pinfo_config.ledger, pinfo.pinfo_init_ledger)
        # Interim (M7.3.16b, Elder-approved): the epoch-boundary hook's input
        # starts from the genesis stake, as the ledger's SNAP does. A failure
        # leaves the copy unseeded: sigma 0 from epoch 2, as before M7.3.16b.
        try:
            seed_legacy_stake_copy_from_genesis(node_kernel, pinfo.pinfo_init_ledger)
        except Exception as exc:
            logger.error("Genesis seed of the legacy stake copy failed: %s", exc)
    _final_params = (
        _mithril_protocol_params if _mithril_protocol_params else config.protocol_params
    )
    if _final_params and _mithril_ext_ledger_state is not None:
        # LIVE-8: the protocol version is the ledger's, ``cppProtocolVersion`` of
        # ``getPParams`` of the snapshot's NewEpochState (cardano-ledger
        # Conway/PParams.hs:670; Shelley/Ledger/Query.hs:370-371), not the
        # positional parse's or the genesis'.
        from vibe.cardano.consensus.shelley.ledger import get_pparams

        _pv = get_pparams(
            _mithril_ext_ledger_state.ledger_state.current.current_state.shelley_ledger_state
        ).cpp_protocol_version
        _final_params = {
            **_final_params,
            "protocolVersion": {"major": _pv.major, "minor": _pv.minor},
        }
    if _final_params:
        node_kernel.init_protocol_params(_final_params)
        logger.info(
            "Protocol params: maxBlockSize=%s, protocolVersion=%s",
            _final_params.get("maxBlockBodySize"),
            _final_params.get("protocolVersion"),
        )

    # --- Slot clock ---
    slot_config = SlotConfig(
        system_start=config.system_start,
        slot_length=config.slot_length,
        epoch_length=config.epoch_length,
    )
    slot_clock = SlotClock(slot_config)
    logger.info("Current slot: %d", slot_clock.current_slot())

    return {
        "config": config,
        "chain_db": chain_db,
        "node_kernel": node_kernel,
        "slot_config": slot_config,
        "slot_clock": slot_clock,
        "ledger_db": ledger_db,
    }


@dataclass(frozen=True, slots=True)
class _LegacyPoolParams:
    """A pool's parameters as the legacy stake copy's reader takes them (interim, M7.3.16b).

    ``consensus/snap.mark_pool_distr`` reads exactly these five fields of a
    ``DelegationState.pools`` value; the copy's other writers hold pycardano
    ``PoolParams`` there, which only ``vibe.cardano.core_types`` and the legacy
    modules may import. Deleted with :func:`seed_legacy_stake_copy_from_genesis`.

    Haskell: the ``StakePoolParams`` fields ``sppVrf``, ``sppPledge``, ``sppCost``,
    ``sppMargin`` and ``sppOwners`` (cardano-ledger-core State/StakePool.hs:461-473).
    """

    vrf_keyhash: bytes
    pledge: int
    cost: int
    margin: Fraction
    pool_owners: tuple[bytes, ...]


def seed_legacy_stake_copy_from_genesis(node_kernel: Any, ext: Any) -> bool:
    """Seed the kernel's legacy stake copy from the genesis ``ExtLedgerState`` (interim).

    INTERIM (M7.3.16b, VNODE-746, Elder-approved 2026-12-26): deleted when the
    ledger's own epoch boundary (M7.4.23a, M7.4.15b) runs on applied blocks and
    the M7.4.25 / M7.6.9 cutover lands (owner m7.6.9 / S6 with m7.4.23a / S4b;
    gate C2). Recorded in ``docs/specs/gaps/consensus.md`` ("an empty-DB start
    seeds the legacy stake copy from pInfoInitLedger") and the milestones
    S1/S3/S5 held-off table.

    On an empty database the kernel holds ``pInfoInitLedger`` (M7.3.16), whose
    ``nesPd`` gives the leader-check stake of epochs 0 and 1. From epoch 2 the
    kernel's ledger view reads the pool distribution the epoch-boundary hook
    (``NodeKernel.rotate_snapshots``) builds from the legacy copy
    (``_cred_stakes``, ``_delegation_state``), which nothing else seeds on an
    empty-DB start, so every pool's sigma was 0. This writes into the copy what
    Haskell's SNAP reads at the next boundary (``snapTransition``: the mark is
    ``snapShotFromInstantStake instantStake dState pState``, and NEWEPOCH installs
    its ``calculatePoolDistr`` as ``nesPd`` one boundary later):

    * ``_cred_stakes``: per credential, the instant stake (``instantStakeCredentialsL``)
      plus the account balance of a registered credential, the sum
      ``resolveActiveInstantStakeCredentials`` makes for a delegating account;
    * ``_delegation_state.rewards``: every registered account with its balance
      (the copy's registration index), ``delegations`` the accounts' pool
      delegations, ``pools`` / ``future_pools`` / ``retiring`` the ``PState``'s,
      each pool's ``stakePoolStateToStakePoolParams`` fields kept as
      :class:`_LegacyPoolParams`, the fields the copy's reader
      (``consensus/snap.mark_pool_distr``) takes.

    The copy keeps only 28-byte credential hashes (``credential_hash``), as its
    other writers do, and no pointer stake (``instantStakeCredentialsL`` only; the
    copy's live path counts none either, Conway's rule). The copy has no reward accounting, so from the third
    epoch after genesis its stake lacks the rewards the ledger credits at each
    boundary (held off with the copy itself; ``docs/specs/gaps/consensus.md``), and
    the forge does not lead on it (below).

    A no-op (``False``) when the copy is already seeded (a Mithril bootstrap or a
    replay wrote it) or the state is in Byron (no Shelley stake).

    M7.3.16c (Elder's decision of 2026-12-26): the forge never leads on the
    copy's pool distribution (``NodeKernel.leader_stake_unproven`` passes only the
    held state's two epochs), because the copy is not provably the ledger's even
    in epoch 2 (no genesis UTxO in the Arrow LedgerDB, the boundary hook after the
    new epoch's first block, no reward accounting). So this seed no longer feeds
    any leader decision; it still makes the copy's view of epoch 2 the genesis
    stake. The gate and this seed are deleted together at C2.

    Haskell: Cardano.Ledger.Shelley.Rules.Snap.snapTransition
    (vendor/cardano-ledger eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Snap.hs:77-102);
    Cardano.Ledger.State.SnapShots.snapShotFromInstantStake (SnapShots.hs:619-631);
    Cardano.Ledger.State.Stake.resolveActiveInstantStakeCredentials (Stake.hs:220-246);
    Cardano.Ledger.State.StakePool.stakePoolStateToStakePoolParams (StakePool.hs:310-328);
    Ouroboros.Consensus.Cardano.Node.protocolInfoCardano's ``pInfoInitLedger``.

    Returns:
        ``True`` when the copy was seeded.
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.ledger.core.credential import credential_hash

    hfs = ext.ledger_state
    if hfs.era == CardanoEra.BYRON:
        return False
    ds = node_kernel._delegation_state
    if node_kernel._cred_stakes or ds.delegations or ds.pools or ds.rewards:
        logger.info("Legacy stake copy already seeded; the genesis seed is skipped")
        return False
    ls = hfs.current.current_state.shelley_ledger_state.nes_es.es_l_state
    cert_state = ls.ls_cert_state

    def pool_params(vrf: Any, pledge: Any, cost: Any, margin: Any, owners: Any) -> Any:
        # stakePoolStateToStakePoolParams's fields, as the copy's reader takes them.
        return _LegacyPoolParams(
            vrf_keyhash=bytes(vrf),
            pledge=pledge.un_coin,
            cost=cost.un_coin,
            margin=margin.unbound_rational(),
            pool_owners=tuple(sorted(bytes(o) for o in owners)),
        )

    # Built aside and published at the end, so a failure leaves the copy unseeded.
    cred_stakes: dict[bytes, int] = {}
    for cred, coin in ls.ls_utxo_state.utxos_instant_stake.instant_stake_credentials.items():
        h = credential_hash(cred)
        cred_stakes[h] = cred_stakes.get(h, 0) + coin.un_compact_coin
    rewards: dict[bytes, int] = {}
    delegations: dict[bytes, bytes] = {}
    for cred, acct in cert_state.dstate.ds_accounts.accounts_map.items():
        h = credential_hash(cred)
        balance = acct.balance.un_compact_coin
        rewards[h] = balance
        if balance:
            cred_stakes[h] = cred_stakes.get(h, 0) + balance
        if acct.stake_pool_delegation is not None:
            delegations[h] = bytes(acct.stake_pool_delegation)
    pstate = cert_state.pstate
    pools = {
        bytes(pool): pool_params(
            sps.sps_vrf, sps.sps_pledge, sps.sps_cost, sps.sps_margin, sps.sps_owners
        )
        for pool, sps in pstate.ps_stake_pools.items()
    }
    future_pools = {
        bytes(pool): pool_params(
            spp.spp_vrf, spp.spp_pledge, spp.spp_cost, spp.spp_margin, spp.spp_owners
        )
        for pool, spp in pstate.ps_future_stake_pool_params.items()
    }
    retiring = {bytes(pool): int(epoch) for pool, epoch in pstate.ps_retiring.items()}
    ds.rewards.update(rewards)
    ds.delegations.update(delegations)
    ds.pools.update(pools)
    ds.future_pools.update(future_pools)
    ds.retiring.update(retiring)
    node_kernel._cred_stakes = cred_stakes
    logger.info(
        "Legacy stake copy seeded from the genesis ledger state (interim, M7.3.16b): "
        "%d cred_stakes, %d accounts, %d delegations, %d pools",
        len(cred_stakes),
        len(ds.rewards),
        len(ds.delegations),
        len(ds.pools),
    )
    return True


def _legacy_replay_cred_stakes(
    config: NodeConfig, chain_db: Any, node_kernel: Any, ledger_db: Any
) -> None:
    """The VNODE-416 ``cred_stakes`` replay, unchanged; part of the legacy seam."""
    # Phase 1.5 (VNODE-416 Phase 2B): foreground Tier 1 cred_stakes
    # replay. MUST complete before chain_db's selection runner or any
    # peer/forge thread starts -- those become additional writers and
    # would violate the single-writer invariant on
    # _cred_stakes / _delegation_state / _snapshots.
    #
    # On a fresh data dir with a Mithril snapshot, this replays from
    # the Mithril anchor slot to the current immutable tip and rebuilds
    # LedgerDB via bulk_load_from_replay (one pa.table, not per-block
    # concat).
    #
    # On a hot restart (replay_complete=True in the checkpoint file),
    # this is a near no-op.
    # Anchor strategy (VNODE-416 Step 0): replay walks from the Mithril
    # anchor slot (the snapshot's tip at import time) forward to the
    # current immutable DB tip. Walking 0..tip on top of Mithril-seeded
    # _cred_stakes would double-count every output landed before the
    # snapshot, so we MUST start from the recorded anchor. The marker file
    # was written by the removed copy-and-convert import on a fresh boot; on subsequent
    # boots it persists and tells us where Mithril stopped sealing.
    # Since M7.2.7 it is written at the first boot from the ImmutableDB tip
    # (ensure_mithril_anchor; TODO(chaindb-ledgerdb: delete with replay.py)).
    #
    # If the marker is missing (no Mithril import on this data dir), we
    # fall back to anchor == tip — replay becomes a no-op and we trust
    # the inline path's per-block UTxO mutation to advance _cred_stakes.
    # That fallback is the documented genesis/non-Mithril path.
    replay_succeeded = False
    try:
        from vibe.cardano.sync.mithril import read_mithril_anchor
        from vibe.cardano.sync.replay import replay_cred_stakes

        immutable_db = chain_db.immutable_db
        tip_slot = getattr(immutable_db.get_tip(), "slot_no", 0)
        anchor_marker = (
            read_mithril_anchor(config.db_path / "mithril_anchor.json")
            if config.db_path is not None
            else None
        )
        anchor_slot = anchor_marker["anchor_slot"] if anchor_marker else tip_slot
        if config.db_path is not None and tip_slot > 0 and anchor_slot < tip_slot:
            checkpoint_path = config.db_path / "replay.checkpoint.json"
            asyncio.run(
                replay_cred_stakes(
                    immutable_db=immutable_db,
                    node_kernel=node_kernel,
                    ledger_db=ledger_db,
                    anchor_slot=anchor_slot,
                    tip_slot=tip_slot,
                    epoch_length=config.epoch_length,
                    checkpoint_path=checkpoint_path,
                )
            )
        replay_succeeded = True
    except Exception as exc:
        logger.warning(
            "Phase 2B replay failed: %s -- "
            "forge interlock will remain gated (replay_complete=False).",
            exc,
        )
    if replay_succeeded:
        node_kernel._replay_complete = True
        logger.info(
            "Phase 2B replay_complete=True; forge interlock now depends "
            "only on 2 epoch boundaries crossing since bootstrap.",
        )
    else:
        logger.error(
            "Phase 2B replay did NOT complete; forge interlock remains "
            "engaged. Forge will NOT arm until replay succeeds on a "
            "subsequent boot.",
        )


# ---------------------------------------------------------------------------
# SlotClock (still used by receive/serve threads for slot queries)
# ---------------------------------------------------------------------------


class SlotClock:
    """Slot clock for wall-clock to slot conversion.

    The forge thread uses its own slot timing via threading.Event.
    This class is retained for the receive/serve threads' slot queries.
    """

    __slots__ = ("_config", "_stopped")

    def __init__(self, config: SlotConfig) -> None:
        self._config = config
        self._stopped = False

    @property
    def slot_config(self) -> SlotConfig:
        return self._config

    def current_slot(self) -> int:
        now = datetime.now(UTC)
        return wall_clock_to_slot(now, self._config)

    async def wait_for_slot(self, target_slot: int) -> int:
        target_time = slot_to_wall_clock(target_slot, self._config)
        now = datetime.now(UTC)
        delay = (target_time - now).total_seconds()
        if delay > 0 and not self._stopped:
            await asyncio.sleep(delay)
        return target_slot

    async def wait_for_next_slot(self) -> int:
        current = self.current_slot()
        return await self.wait_for_slot(current + 1)

    def stop(self) -> None:
        self._stopped = True


# ---------------------------------------------------------------------------
# Periodic ledger snapshots
# ---------------------------------------------------------------------------


async def _snapshot_loop(
    ledger_db: Any,
    slot_clock: Any,
    interval_slots: int,
    shutdown_event: asyncio.Event,
) -> None:
    """Periodically snapshot the ledger for crash recovery.

    The stand-in for Haskell's ``snapshotRunner`` (Storage/ChainDB/Impl/
    Background.hs:365-394), a linked thread of the ChainDB's registry that
    catches nothing: a storage failure (:func:`is_storage_failure`) is
    re-raised, and ends the node through the linked task the receive thread
    forks this loop as. Other errors are still logged until the LedgerDB
    cutover deletes this loop (M7.6.9).
    """
    interval_secs = interval_slots * getattr(
        getattr(slot_clock, "slot_config", None), "slot_length", 1.0
    )
    last_slot = 0
    while not shutdown_event.is_set():
        try:
            await asyncio.sleep(interval_secs)
        except asyncio.CancelledError:
            return
        if shutdown_event.is_set():
            return
        current = (
            slot_clock.current_slot() if callable(getattr(slot_clock, "current_slot", None)) else 0
        )
        if current - last_slot >= interval_slots:
            try:
                await ledger_db.snapshot()
                last_slot = current
                utxo_count = getattr(ledger_db, "utxo_count", 0)
                logger.info("Ledger snapshot at slot %d (%d UTxOs)", current, utxo_count)
            except Exception as exc:
                if is_storage_failure(exc):
                    raise
                logger.warning("Snapshot failed: %s", exc)


# ---------------------------------------------------------------------------
# Thread 2: RECEIVE — block reception from peers
# ---------------------------------------------------------------------------


def _cancel_remaining_tasks(loop: asyncio.AbstractEventLoop) -> None:
    """Cancel the loop's remaining tasks and wait for them, before it closes.

    As ``asyncio.run`` does on exit. A linked task still pending when its loop
    closed could no longer be cancelled when the registry closes (the loop
    refuses the callback). A task that fails while it stops is logged by
    ``NodeThreads.fork_linked_task`` once ``shutdown`` is set.
    """
    pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
    if not pending:
        return
    for task in pending:
        task.cancel()
    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))


def _run_receive_thread(
    config: NodeConfig,
    chain_db: Any,
    node_kernel: Any,
    block_received_event: threading.Event,
    shutdown_event: threading.Event,
    slot_clock: Any,
    ledger_db: Any,
    peer_tip_tvar: Any = None,
    fork_linked_task: Callable[
        [asyncio.AbstractEventLoop, str, Coroutine[Any, Any, None]], asyncio.Task[None]
    ]
    | None = None,
) -> None:
    """Thread 2: block reception (peer_manager + outbound connections).

    Creates its own asyncio event loop. Runs peer_manager which
    connects to Haskell peers, runs chain-sync clients, and
    block-fetch clients. Sets block_received_event when a new
    block is adopted.

    ``fork_linked_task`` (``NodeThreads.fork_linked_task``) forks the
    stand-ins for the ChainDB's background runners, the block processors and
    the snapshot loop, as linked tasks of the node's registry, as Haskell's
    ``launchBgTasks`` forks the runners with ``forkLinkedThread``
    (Storage/ChainDB/Impl/Background.hs:107-143). Without it they are plain
    tasks.
    """
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def fork(label: str, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        if fork_linked_task is None:
            return loop.create_task(coro, name=label)
        return fork_linked_task(loop, label, coro)

    # Phase 2B: expose this loop on node_kernel so the forge thread
    # can ``loop.call_soon_threadsafe`` post-adoption apply onto the
    # same asyncio loop where peer-block apply already runs. This
    # preserves the single-writer invariant and chain-order journal
    # appends.
    node_kernel._receive_loop = loop

    async def _main() -> None:
        # Asyncio shutdown event for this thread's tasks
        async_shutdown = asyncio.Event()

        # Watch the threading.Event and bridge to asyncio
        async def _watch_shutdown():
            while not shutdown_event.is_set():
                await asyncio.sleep(0.1)
            async_shutdown.set()

        asyncio.create_task(_watch_shutdown(), name="shutdown-watcher")

        peer_manager = PeerManager(
            config,
            chain_db=chain_db,
            node_kernel=node_kernel,
            block_received_event=block_received_event,
            fork_linked_task=fork,
        )
        if peer_tip_tvar is not None:
            peer_manager.peer_tip_block_no_tvar = peer_tip_tvar

        # Build intersection points from loaded chain fragment.
        # Haskell ref: chainSyncClient → findIntersection → mkOffsets → AF.selectPoints
        # Uses Fibonacci-spaced offsets: [0, 1, 2, 3, 5, 8, 13, 21, ... min(k, len)]
        from vibe.cardano.network.chainsync import Point

        fragment, _frag_idx = chain_db.fragment_tvar.value
        if fragment:
            k = config.security_param
            max_offset = len(fragment)

            # Fibonacci-spaced offsets from tip (offset 0 = tip)
            def _fib_offsets(k_val: int, max_off: int) -> list[int]:
                limit = min(k_val, max_off)
                offsets = [0]
                a, b = 1, 2
                while a < limit:
                    offsets.append(a)
                    a, b = b, a + b
                if limit not in offsets:
                    offsets.append(limit)
                return offsets

            offsets = _fib_offsets(k, max_offset)
            points = []
            for off in offsets:
                idx = max_offset - 1 - off
                if 0 <= idx < len(fragment):
                    entry = fragment[idx]
                    points.append(Point(slot=entry.slot, hash=entry.block_hash))

            if points:
                peer_manager.set_known_points(points)
                logger.info(
                    "Resuming chain-sync from %d known points (tip: slot %d, block #%d)",
                    len(points),
                    fragment[-1].slot,
                    fragment[-1].block_number,
                )

        for peer_addr in config.peers:
            peer_manager.add_peer(peer_addr)

        await peer_manager.start()

        # Snapshot loop runs on receive thread (needs slot_clock); the label
        # is snapshotRunner's (Background.hs:128-130).
        snapshot_interval = getattr(config, "snapshot_interval_slots", 2000)
        fork(
            "ChainDB.snapshotRunner",
            _snapshot_loop(ledger_db, slot_clock, snapshot_interval, async_shutdown),
        )

        # Wait for shutdown
        await async_shutdown.wait()
        await peer_manager.stop()

    try:
        loop.run_until_complete(_main())
    except Exception as exc:
        # A linked thread: the registry re-raises this in the main thread
        # and the node exits (forkLinkedThread).
        logger.error("Receive thread error: %s", exc, exc_info=True)
        raise
    finally:
        _cancel_remaining_tasks(loop)
        loop.close()
        logger.info("Receive thread stopped")


# ---------------------------------------------------------------------------
# Thread 3: SERVE — block serving to peers
# ---------------------------------------------------------------------------


def _run_serve_thread(
    config: NodeConfig,
    chain_db: Any,
    node_kernel: Any,
    mempool: Any,
    shutdown_event: threading.Event,
) -> None:
    """Thread 3: block serving (inbound N2N + N2C servers).

    Creates its own asyncio event loop. Runs the TCP listener for
    inbound peer connections and the Unix socket for local clients.
    """
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    async def _main() -> None:
        async_shutdown = asyncio.Event()

        async def _watch_shutdown():
            while not shutdown_event.is_set():
                await asyncio.sleep(0.1)
            async_shutdown.set()

        asyncio.create_task(_watch_shutdown(), name="shutdown-watcher")

        tasks: list[asyncio.Task[None]] = []

        # N2N TCP server
        tasks.append(
            asyncio.create_task(
                _run_n2n_server(
                    config.host,
                    config.port,
                    config.network_magic,
                    node_kernel,
                    mempool,
                    async_shutdown,
                    chain_db=chain_db,
                    peer_sharing=config.peer_sharing,
                ),
                name="n2n-server",
            )
        )

        # N2C Unix socket server (if configured). No top_level_config yet: the
        # legacy ChainDB has no read-only forker, so local state-query fails
        # closed. The ChainDB cutover (M7.6.9) passes pInfoConfig and the M7
        # ChainDB here (mkNodeToClientApps nodeKernelArgs nodeKernel,
        # Ouroboros/Consensus/Node.hs:713-717).
        if config.socket_path is not None:
            tasks.append(
                asyncio.create_task(
                    _run_n2c_server(
                        config.socket_path,
                        config.network_magic,
                        chain_db,
                        mempool,
                        async_shutdown,
                    ),
                    name="n2c-server",
                )
            )

        # Wait for shutdown
        await async_shutdown.wait()

        for task in tasks:
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError, Exception:
                    pass

    try:
        loop.run_until_complete(_main())
    except Exception as exc:
        # A linked thread, as above.
        logger.error("Serve thread error: %s", exc, exc_info=True)
        raise
    finally:
        loop.close()
        logger.info("Serve thread stopped")


def _preimport_modules() -> None:
    """Force-import all modules used by worker threads.

    Python's import lock causes deadlocks when multiple threads
    try to import the same module simultaneously at startup.
    Pre-importing resolves all lazy imports on the main thread.
    """
    import vibe.cardano.consensus.protocol.leader  # noqa: F401
    import vibe.cardano.crypto.kes  # noqa: F401
    import vibe.cardano.crypto.vrf  # noqa: F401
    import vibe.cardano.forge.block  # noqa: F401
    import vibe.cardano.network.blockfetch.codec  # noqa: F401
    import vibe.cardano.network.blockfetch_protocol  # noqa: F401
    import vibe.cardano.network.chainsync  # noqa: F401
    import vibe.cardano.network.chainsync_protocol  # noqa: F401
    import vibe.cardano.network.handshake_protocol  # noqa: F401
    import vibe.cardano.network.keepalive_protocol  # noqa: F401
    import vibe.cardano.serialization.block  # noqa: F401
    import vibe.core.multiplexer  # noqa: F401

    try:
        import vibe.core.protocols.runner  # noqa: F401
    except ImportError:
        pass
    import vibe.cardano.serialization.legacy_cbor  # noqa: F401
    import vibe.core.stm  # noqa: F401


# ---------------------------------------------------------------------------
# Run shell
# ---------------------------------------------------------------------------

_ORDERLY_STOP_GRACE_S = 1.0
"""Seconds the shell waits for threads to stop on the shutdown event before
the registry cancels them (vibe-only: Haskell threads only get cancelled; the
registry's own cancel wait is ``THREAD_CANCEL_GRACE_S``)."""


class _ShutdownMask:
    """Python's stand-in for GHC's masking of the node's exit path.

    In GHC the exception that ends the node propagates through ``catch``
    handlers (``bracket`` releases, ``onExceptionIf`` in Recovery.hs:157-160,
    the top-level ``catches`` in TopLevel.hs:135-160), and every handler runs
    with asynchronous exceptions masked. The ``throwTo`` of a later ``SIGTERM``
    or ``SIGINT`` (TopLevel.hs:101-105, GHC's ``install_interrupt_handler``)
    therefore waits and is never delivered: the first exception decides the
    clean marker and the exit status, and the ChainDB close finishes.

    CPython cannot mask, and its signal handlers run in the main thread
    whichever thread the kernel picked, so ``pthread_sigmask`` on the main
    thread would not hold them back. Instead the handlers check this flag:
    once set, a signal is logged and dropped, and its handler is reset to the
    default action, so a second one kills the process (``CatchOnce`` for
    ``SIGTERM``; GHC's RTS also ends the process on a second ``^C``). The flag
    is set by the handlers themselves before they raise, and by the shell as
    soon as the main thread leaves its wait, and it stays set until exit.
    """

    def __init__(self) -> None:
        self.masked = False


_SHUTDOWN_MASK = _ShutdownMask()


def install_sig_term_handler() -> None:
    """Make ``SIGTERM`` raise ``SystemExit(0)`` in the main thread, once.

    cardano-node's handler throws ``ExitSuccess`` to the main thread (during
    start-up an internal exception that its top level also turns into
    ``ExitSuccess``) and is installed ``CatchOnce``: a second ``SIGTERM``
    gets the default action and kills the process. ``ExitSuccess`` is not a
    corruption, so the clean marker is written. While the node is already
    ending the signal is dropped (:class:`_ShutdownMask`).

    Haskell: ``installSigTermHandler``/``throwSigTerm``
    (TopLevel.hs:100-121), installed at Run.hs:188 and Run.hs:462.
    """

    def handler(signum: int, frame: object) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        if _SHUTDOWN_MASK.masked:
            logger.warning("Received SIGTERM while the node is already ending: ignored")
            return
        _SHUTDOWN_MASK.masked = True
        logger.info("Received SIGTERM: shutting down")
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, handler)


def _install_sig_int_handler() -> None:
    """``SIGINT`` raises ``KeyboardInterrupt`` (GHC's ``UserInterrupt``), unless masked.

    The same as Python's default handler except while the node is ending
    (:class:`_ShutdownMask`). Haskell: GHC's ``install_interrupt_handler``
    (``GHC.TopHandler``), which throws ``UserInterrupt`` to the main thread.
    """

    def handler(signum: int, frame: object) -> None:
        if _SHUTDOWN_MASK.masked:
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            logger.warning("Received SIGINT while the node is already ending: ignored")
            return
        _SHUTDOWN_MASK.masked = True
        signal.default_int_handler(signum, frame)

    signal.signal(signal.SIGINT, handler)


def std_with_checked_db[A](
    db_path: Path | str,
    network_magic: int,
    body: Callable[[LastShutDownWasClean, Callable[[Any, Callable[[], A]], A]], A],
) -> A:
    """Check the marker, take the lock, then run ``body`` under the clean marker.

    The marker is checked first, before ``lock`` is created, because a
    directory with no marker must be empty. ``db_path`` is the database root
    (Haskell passes ``immutableDbPath``, the root when all DBs share one path).

    Haskell: ``stdWithCheckedDB`` (Node.hs:822-848).
    """
    mount_point = MountPoint(str(db_path))
    has_fs = DbRootFS(mount_point)
    error = check_db_marker(has_fs, mount_point, network_magic)
    if error is not None:
        raise error
    with with_lock_db(mount_point):
        return run_with_checked_db(has_fs, body)


@dataclass
class NodeThreads:
    """What ``start_threads`` gets: the registry and the shutdown event.

    ``fork_linked_thread`` forks on the registry (``forkLinkedThread``) and
    remembers when the thread ends, so that the shell can wait for threads
    that stop on ``shutdown`` before the registry cancels the rest.

    Once ``shutdown`` is set the node is already ending, and a thread that
    fails while it stops is logged instead of linked: in Haskell the threads
    are only cancelled at that point, and the link ignores their
    ``AsyncCancelled``, so the exception that ended the node decides the
    exit status and the clean marker.
    """

    registry: ResourceRegistry
    shutdown: threading.Event = field(default_factory=threading.Event)
    _stopped: list[threading.Event] = field(default_factory=list)

    def fork_linked_thread(self, label: str, body: Callable[[], object]) -> None:
        stopped = threading.Event()

        def run() -> object:
            try:
                return body()
            except Exception as exc:
                if not self.shutdown.is_set():
                    raise
                logger.warning(
                    "Thread %r failed while stopping (not linked: the node is already ending): %r",
                    label,
                    exc,
                )
                return None
            finally:
                stopped.set()

        self.registry.fork_linked_thread(label, run)
        self._stopped.append(stopped)

    def fork_linked_task(
        self,
        loop: asyncio.AbstractEventLoop,
        label: str,
        coro: Coroutine[Any, Any, None],
    ) -> asyncio.Task[None]:
        """Fork ``coro`` on ``loop`` as a linked task of the registry.

        The asyncio twin of :meth:`fork_linked_thread`, with the same rule:
        once ``shutdown`` is set, an exception is logged and not linked.
        Cancellation is not a failure (the registry ignores a cancelled task).
        Call it from a thread the registry forked, or from its loop.

        Haskell: ``forkLinkedThread`` (resource-registry, ``RR:1431-1449``),
        here through the vibe-only ``ResourceRegistry.fork_linked_task``.
        """

        async def run() -> None:
            try:
                await coro
            except Exception as exc:
                if not self.shutdown.is_set():
                    raise
                logger.warning(
                    "Task %r failed while stopping (not linked: the node is already ending): %r",
                    label,
                    exc,
                )

        body = run()
        try:
            return self.registry.fork_linked_task(loop, label, body)
        except BaseException:
            body.close()
            coro.close()
            raise

    def stop(self, grace: float) -> None:
        """Set ``shutdown`` and wait up to ``grace`` seconds for the threads to end."""
        self.shutdown.set()
        deadline = time.monotonic() + grace
        for stopped in self._stopped:
            stopped.wait(max(0.0, deadline - time.monotonic()))


_FOREVER = threading.Event()

_MAIN_WAIT_SLICE_S = 0.5
"""How long the main thread's wait for the node's end blocks at a time (vibe-only).

CPython runs a Python signal handler only in the main thread, at its next
bytecode. When the kernel delivers a process-directed ``SIGTERM`` to another
thread while the main thread is parked in an ``Event.wait()`` without a
timeout (a ``pthread_cond_wait`` in CPython 3.14 on macOS), nothing wakes the
main thread and the handler never runs: the stub node hung on ``SIGTERM``
once in 150 loaded runs, and a probe that blocks ``SIGTERM`` in the main
thread hangs every time. A bounded wait returns, and the handler runs, at most
this much later. GHC's RTS turns a signal into a ``throwTo`` to the main
thread whichever OS thread received it (TopLevel.hs:101-105), so Haskell has
no such wait. Linked failures and cancels wake the main thread directly
(``vibe.core.resource_registry``'s ``SIGUSR2``) and are not delayed by it.
"""


def _close_chain_db(chain_db: Any) -> None:
    """Stop ChainSel and close the ChainDB; log an error instead of raising it.

    The exception that ended the node still decides the clean marker: Haskell
    decides it before the ChainDB is closed (``createMarkerOnCleanShutdown``
    runs inside ``withRegistry``, Node.hs:483, 547), so a close error cannot
    change it there either.
    """
    for step in (chain_db.stop_chain_sel_runner, chain_db.close):
        try:
            step()
        except Exception:
            logger.exception("ChainDB %s failed while the node was ending", step.__name__)


def _run_threads_until_exception(
    chain_db: Any, start_threads: Callable[[NodeThreads], None]
) -> NoReturn:
    """Run the node's threads until an exception ends the node; close the ChainDB.

    The main thread owns the registry and blocks; it leaves only by an
    exception (a signal, or a linked thread's failure). From then on signals
    are masked (:class:`_ShutdownMask`). The threads are stopped and
    cancelled, and the ChainDB is closed, before that first exception reaches
    ``run_with_checked_db``, so the clean marker is written only after the
    close (Haskell writes it first and closes the ChainDB when the registry
    closes). An error
    while stopping or closing is logged and the first exception is raised.

    Haskell: ``withRegistry`` around the node in ``runWith`` (Node.hs:483) and
    ``llrnRunDataDiffusion``, which runs until an exception.
    """
    first: BaseException | None = None
    try:
        with with_registry() as registry:
            threads = NodeThreads(registry)
            try:
                start_threads(threads)
                while True:
                    _FOREVER.wait(_MAIN_WAIT_SLICE_S)  # a signal is handled within one slice
            except BaseException as exc:
                _SHUTDOWN_MASK.masked = True
                first = exc
                threads.stop(_ORDERLY_STOP_GRACE_S)
                raise
    except BaseException as exc:
        _SHUTDOWN_MASK.masked = True
        if first is None:
            first = exc
        elif exc is not first:
            logger.error(
                "Ignoring %r raised while stopping the node threads; the node ends with %r",
                exc,
                first,
            )
    _close_chain_db(chain_db)
    assert first is not None  # the wait above never returns
    raise first


def run_shell[DB](
    db_path: Path | str,
    network_magic: int,
    chain_db_args: ChainDbArgs,
    open_chain_db: Callable[[ChainDbArgs], tuple[DB, Callable[[NodeThreads], None]]],
) -> NoReturn:
    """Run a node: checked DB, ChainDB opened with the right policies, threads.

    ``open_chain_db`` opens the ChainDB (validating everything when the last
    shutdown was unclean) and returns it with the function that starts the
    node's threads. Never returns: the node ends with an exception.

    Haskell: ``runWith`` (Node.hs:467-547) inside ``stdWithCheckedDB``; the
    ``SIGTERM`` handler is installed again here, as cardano-node does before
    it starts the node (``SigTermDuringRuntime``, Run.hs:462).
    """
    install_sig_term_handler()
    _install_sig_int_handler()

    def body(
        last_shutdown_was_clean: LastShutDownWasClean,
        continue_with_clean_chain_db: Callable[[DB, Callable[[], NoReturn]], NoReturn],
    ) -> NoReturn:
        # maybeValidateAll (Node.hs:516-522)
        args = (
            chain_db_args if last_shutdown_was_clean.value else chain_db_args.ensure_validate_all()
        )
        chain_db, start_threads = open_chain_db(args)
        return continue_with_clean_chain_db(
            chain_db, lambda: _run_threads_until_exception(chain_db, start_threads)
        )

    std_with_checked_db(db_path, network_magic, body)
    raise AssertionError("the node ended without an exception")  # pragma: no cover


def _open_node(
    config: NodeConfig, chain_db_args: ChainDbArgs
) -> tuple[Any, Callable[[NodeThreads], None]]:
    components = _legacy_open_chain_db_and_ledger(config, chain_db_args)

    def start_threads(threads: NodeThreads) -> None:
        _start_node_threads(config, components, threads)

    return components["chain_db"], start_threads


def _start_node_threads(config: NodeConfig, components: dict, threads: NodeThreads) -> None:
    """Fork the node's threads as linked threads of the registry.

    Haskell forks them with ``forkLinkedThread`` in ``initNodeKernel``
    (vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
    ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel.hs:229-570)
    and the diffusion layer.
    """
    chain_db = components["chain_db"]
    node_kernel = components["node_kernel"]
    slot_config = components["slot_config"]
    slot_clock = components["slot_clock"]
    ledger_db = components["ledger_db"]
    block_received = threading.Event()
    shutdown = threads.shutdown

    # Shared TVar: best known peer tip block number.
    # Written by peer_manager (receive thread); the forge loop reads it only
    # for its initial peer-sync wait (FORGE-6 gate 1, interim).
    from vibe.core.stm import TVar

    peer_tip_tvar = TVar(0)

    # Mempool: openMempool in initNodeKernel (NodeKernel.hs:499-506), which
    # forks forkSyncStateOnTipPointChange as a linked watcher of the node's
    # registry (Ouroboros/Consensus/Mempool/Init.hs:54-86). It fails closed
    # until M7.8.9 (vibe.cardano.mempool.node_ledger).
    from vibe.cardano.mempool.node_ledger import open_node_mempool

    mempool, _mempool_ledger = open_node_mempool(threads.registry, config.protocol_params)

    # ChainSel: Haskell's addBlockRunner is a linked thread of the ChainDB's
    # registry (Storage/ChainDB/Impl/Background.hs:107-143). The legacy block
    # processors and the snapshot loop that stand in for the runners are
    # linked tasks of threads.registry (the receive thread forks them, M7.2.8b),
    # and a storage failure in them ends the node. Only the legacy ChainSel
    # runner thread below is still the ChainDB's own unlinked thread: its
    # per-block errors go back to the add_block caller, and the ChainDB cutover
    # (M7.6.9) forks the real addBlockRunner on threads.registry. It must run
    # before anything adds a block.
    chain_db.start_chain_sel_runner()

    threads.fork_linked_thread(
        "vibe-receive",
        lambda: _run_receive_thread(
            config,
            chain_db,
            node_kernel,
            block_received,
            shutdown,
            slot_clock,
            ledger_db,
            peer_tip_tvar,
            threads.fork_linked_task,
        ),
    )
    threads.fork_linked_thread(
        "vibe-serve",
        lambda: _run_serve_thread(config, chain_db, node_kernel, mempool, shutdown),
    )
    if config.is_block_producer:
        threads.fork_linked_thread(
            "vibe-forge",
            lambda: forge_loop(
                config=config,
                slot_config=slot_config,
                shutdown_event=shutdown,
                block_received_event=block_received,
                chain_db=chain_db,
                node_kernel=node_kernel,
                mempool=mempool,
                peer_tip_tvar=peer_tip_tvar,
            ),
        )
    logger.info(
        "Node started: receive, serve%s and chainsel threads",
        ", forge" if config.is_block_producer else "",
    )


def run_node(config: NodeConfig) -> NoReturn:
    """Top-level node entry point (``python -m vibe.cardano.node``).

    Ends only by an exception: ``SystemExit(0)`` after ``SIGTERM``,
    ``KeyboardInterrupt`` after ``SIGINT``, ``ExceptionInLinkedThread``
    (exit status 1) when a node thread crashes, or the start-up error
    (``DbMarkerError``, ``DbLocked``, ...).

    Haskell: ``Cardano.Node.Run.runNode`` (Run.hs:184-) down to
    ``Ouroboros.Consensus.Node.run``. Like ``runNode`` (Run.hs:188), the
    ``SIGTERM`` handler is installed first; ``__main__`` installs it before
    it reads the configuration, which ``runNode`` does after this point.
    The metrics endpoint and the resource tracer start before the shell, as
    ``initTraceDispatcher`` starts them before ``handleSimpleNode``
    (Run.hs:248-269), from ``config.trace_config``.
    """
    install_sig_term_handler()
    # Every thread the node starts (receive, serve, chain selection, the storage
    # and ledger writers, asyncio's executors) gets a stack deep enough for
    # legacy_cbor.dumps, whose Indefinite* encoders recurse on the C stack: the 8 MB
    # Linux default holds about 3,800 indefinite levels, fewer than nested Plutus
    # Data in one transaction can reach. Set before any thread starts.
    from vibe.cardano.serialization import legacy_cbor

    legacy_cbor.configure_thread_stack_size()
    # Pre-import all modules to avoid import deadlocks in the threads.
    _preimport_modules()
    # CodecConfig ByronBlock from the Byron genesis (mkByronCodecConfig:
    # configEpochSlots, Byron/Ledger/Config.hs:72-81), once, before anything
    # decodes a block: the HFC codecs and the storage adapter's Byron decoders.
    if config.cardano_protocol_params is not None:
        from vibe.cardano.consensus.byron.serialisation import (
            ByronCodecConfig,
            register_byron_codecs,
        )
        from vibe.cardano.storage.cardano_disk import register_byron_codec_config

        genesis = config.cardano_protocol_params.byron_protocol_params.byron_genesis
        byron_cfg = ByronCodecConfig(genesis.epoch_slots)
        register_byron_codecs(byron_cfg)
        register_byron_codec_config(byron_cfg)
    # initTraceDispatcher (Run.hs:248-257), after the protocol and before the
    # node opens anything: the PrometheusSimple endpoint when the root
    # namespace names one (kickoffPrometheusSimple, Tracing/API.hs:105,174-182),
    # then the resource tracer (API.hs:107-109). Both are linked threads of a
    # registry the main thread owns around the whole run, as Haskell links
    # them to its main thread (Tracers/Resources.hs:25-26): a failure in
    # either ends the node, during the ChainDB open too.
    from vibe.cardano.node.metrics import start_prometheus_simple
    from vibe.cardano.node.resources import (
        DEFAULT_RESOURCE_FREQUENCY_MS,
        metrics_tracer,
        start_resource_tracer,
    )
    from vibe.cardano.node.trace_config import NO_TRACE_CONFIG

    trace_config = config.trace_config or NO_TRACE_CONFIG
    with with_registry() as trace_registry:
        if trace_config.prometheus_simple is not None:
            start_prometheus_simple(
                trace_registry,
                trace_config.prometheus_simple,
                trace_config.metrics_prefix or "",
            )
        frequency = trace_config.resource_frequency
        start_resource_tracer(
            trace_registry,
            metrics_tracer,
            DEFAULT_RESOURCE_FREQUENCY_MS if frequency is None else frequency,
        )
        run_shell(
            config.db_path,
            config.network_magic,
            ChainDbArgs(),
            lambda chain_db_args: _open_node(config, chain_db_args),
        )
