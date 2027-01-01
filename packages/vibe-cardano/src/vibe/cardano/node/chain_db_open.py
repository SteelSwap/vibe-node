"""``openChainDB``: the node's ChainDB, opened from its ``TopLevelConfig`` and database directory.

Haskell: ``Ouroboros.Consensus.Node`` (``ND`` =
vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs,
ouroboros-consensus 5.5.0.0, 88ae3dbc):

* ``openChainDB`` (ND:850-883): ``completeChainDbArgs`` over the node's
  chunk info and integrity check (``nodeImmutableDbChunkInfo`` /
  ``nodeCheckIntegrity`` of ``configStorage cfg``), then ``customiseArgs``,
  then ``ChainDB.openDB``;
* ``stdMkChainDbHasFS`` (ND:1035-1040): ``rootPath </> relPath`` for each
  ``RelativeMountPoint``;
* ``updateChainDbDefaults`` (ND:1154-1164) over ``ChainDB.defaultArgs``
  (``llrnChainDbArgsDefaults``, ND:1111) and ``maybeValidateAll``
  (ND:516-522), the two places ``ensureValidateAll`` is applied;
* ``instance NodeInitStorage (HardForkBlock xs)``'s ``nodeCheckIntegrity``
  (HardFork/Combinator/Node/InitStorage.hs:32-41) and
  ``nodeImmutableDbChunkInfo`` (:21-28) for the Cardano block, the storage
  config ``CardanoStorageConfig`` (ouroboros-consensus-cardano
  ``Ouroboros/Consensus/Cardano/Node.hs:866-876``).

What it opens (m7.6.9c), every piece the one 6.9d's boot will use:

* the block type: :class:`~vibe.cardano.consensus.miniprotocol.blockfetch.client_interface.HardForkBlock`,
  stored by :class:`~vibe.cardano.storage.volatile_db.hard_fork_codec.HardForkImmutableCodec`
  and :class:`~vibe.cardano.storage.volatile_db.hard_fork_codec.HardForkVolatileCodec`
  (``configCodec cfg``), followers serving headers through
  :func:`~vibe.cardano.storage.volatile_db.hard_fork_codec.unnest_header`;
* the chain selection config: ``cardano_chain_sel_config`` of the
  ``TopLevelConfig`` (``cdbsTopLevelConfig``);
* the LedgerDB: V2 in memory (``LedgerDbBackendArgs``), ``configLedgerDb`` =
  ``k`` and the Cardano ``ExtLedgerApplyBlock``, snapshots through
  :func:`~vibe.cardano.consensus.ledger.snapshot.cardano_snapshot_codec`;
* the genesis ``ExtLedgerState`` of ``protocolInfoCardano`` (``pInfoInitLedger``),
  split into its state and its ``ValuesMK`` tables for ``lgrGenesis``.

The node's boot (``node/run.py`` ``_open_node``, ``runWith``) calls it since
M7.6.9d, with the node's resource registry, ``maybeValidateAll`` of
``stdWithCheckedDB``'s answer and :func:`delay_snapshots_once_caught_up`; the
registry closes it (``closeDB`` is allocated there by ``openDBInternal``).

Deviations: ``protocol_info_cardano`` leaves ``configStorage`` unset, so the
storage config is an explicit argument (:func:`cardano_storage_config` builds
it from the protocol parameters); the LoE customisation of ``runWith``
(ND:467-481), ``setLoEinChainDbArgs`` (bound at line 512 of that file,
applied at line 541), is Genesis mode's (not ported).
"""

from __future__ import annotations

import dataclasses
import functools
import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.cardano.consensus.hardfork.combinator.init_storage import (
    CardanoStorageConfig,
    node_check_integrity,
)
from vibe.cardano.storage.chain_db.args import (
    ChainDbArgs,
    IncompleteChainDbArgs,
    RelativeMountPoint,
    complete_chain_db_args,
    default_args,
    ensure_validate_all,
    update_query_batch_size,
    update_snapshot_policy_args,
    update_tracer,
)
from vibe.cardano.storage.chain_db.impl import ChainDbRecord, Internal, open_db_internal

from .gsm import HasBeenCaughtUp, await_has_been_caught_up

__all__ = [
    "NodeStorageConfig",
    "cardano_storage_config",
    "delay_snapshots_once_caught_up",
    "genesis_ledger",
    "maybe_validate_all",
    "open_chain_db",
    "open_chain_db_internal",
    "split_gen",
    "std_mk_chain_db_has_fs",
    "update_chain_db_defaults",
]


# ---------------------------------------------------------------------------
# The storage config: chunk info and integrity check (NodeInitStorage)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NodeStorageConfig:
    """What ``openChainDB`` reads from ``configStorage cfg``.

    Attributes:
        chunk_info: ``nodeImmutableDbChunkInfo``: the HFC takes the first
            era's (InitStorage.hs:21-28), Byron's ``simpleChunkInfo .
            kEpochSlots`` of its genesis ``k`` (Byron/Node.hs:313-319).
        integrity: The parts of ``CardanoStorageConfig`` ``nodeCheckIntegrity``
            reads: Byron's ``BlockConfig`` and the Shelley-based eras'
            ``slotsPerKESPeriod``.
    """

    chunk_info: Any
    integrity: CardanoStorageConfig


def cardano_storage_config(params: Any) -> NodeStorageConfig:
    """``CardanoStorageConfig`` of the Cardano protocol parameters (Cardano/Node.hs:866-876).

    The Byron entry is ``ByronStorageConfig blockConfig`` of
    ``protocolInfoByron``: ``mkByronConfig compactedGenesisConfig pVer sVer``
    (Byron/Node.hs:216-236, 255-257, 276-286; compacting, ``compactGenesisConfig``,
    empties ``gdAvvmDistr`` only, Byron/Ledger/Config.hs:105-112), of which Byron's
    ``nodeCheckIntegrity = verifyBlockIntegrity . getByronBlockConfig``
    (Byron/Node.hs:333) reads two projections, ``byronProtocolMagicId`` and
    ``byronEpochSlots`` (Byron/Ledger/Config.hs:59-66): ``byronProtocolMagicId``
    (``gdProtocolMagicId``) and ``byronEpochSlots = configEpochSlots`` =
    ``kEpochSlots gdK`` = ``10 * k`` (cardano-ledger
    Cardano/Chain/Genesis/Config.hs:91-113, Cardano/Chain/ProtocolConstants.hs:44-45);
    :func:`vibe.cardano.consensus.byron.integrity.byron_block_config` takes
    exactly those two. Every Shelley-based era's entry holds
    ``slotsPerKESPeriod``, the Shelley genesis's ``sgSlotsPerKESPeriod``, the same
    for every era: ``praosParams`` sets it and ``slotToPeriod`` asserts TPraos's
    equal (Cardano/Node.hs:627-630, 1012-1014).

    The chunk info is the first era's, ``nodeImmutableDbChunkInfo``
    (HardFork/Combinator/Node/InitStorage.hs:21-28): Byron's ``simpleChunkInfo
    . kEpochSlots . gdK`` (Byron/Node.hs:313-319), chunks of the Byron
    genesis's ``10 * k`` slots with room for an EBB. This is the node's one
    chunk-info computation.
    """
    from vibe.cardano.consensus.byron.integrity import byron_block_config
    from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info

    byron = params.byron_protocol_params.byron_genesis
    sg = params.cardano_ledger_transition_config.shelley_genesis
    return NodeStorageConfig(
        chunk_info=simple_chunk_info(byron.epoch_slots),
        integrity=CardanoStorageConfig(
            slots_per_kes_period=sg.sg_slots_per_kes_period,
            byron=byron_block_config(byron),
        ),
    )


# ---------------------------------------------------------------------------
# stdMkChainDbHasFS, the defaults and the validation override
# ---------------------------------------------------------------------------


def std_mk_chain_db_has_fs(root: Path | str) -> Callable[[RelativeMountPoint], Any]:
    """``SomeHasFS $ ioHasFS $ MountPoint $ rootPath </> relPath`` (ND:1035-1040).

    The node passes it for both file systems (``immutableDbPath`` and
    ``nonImmutableDbPath`` of ``NodeDatabasePaths``, which are one directory
    unless the immutable part is split off).
    """
    from vibe.cardano.storage.fs.api import MountPoint
    from vibe.cardano.storage.fs.io import io_has_fs

    def mk(rel: RelativeMountPoint) -> Any:
        return io_has_fs(MountPoint(str(Path(root) / rel.path)))

    return mk


def update_chain_db_defaults(
    def_args: IncompleteChainDbArgs,
    *,
    tracer: Callable[[object], None],
    validate_override: bool = False,
    snapshot_policy_args: Any = None,
    query_batch_size: Any = None,
) -> IncompleteChainDbArgs:
    """``updateChainDbDefaults`` (ND:1154-1164) of the ``StdRunNodeArgs`` fields.

    ``updateSnapshotPolicyArgs srnSnapshotPolicyArgs . updateQueryBatchSize
    srnQueryBatchSize . updateTracer srnTraceChainDB . (if
    srnChainDbValidateOverride then ensureValidateAll else id)``. A
    ``None`` snapshot policy or batch size keeps the LedgerDB's default.
    """
    args = ensure_validate_all(def_args) if validate_override else def_args
    args = update_tracer(tracer, args)
    if query_batch_size is not None:
        args = update_query_batch_size(query_batch_size, args)
    if snapshot_policy_args is not None:
        args = update_snapshot_policy_args(snapshot_policy_args, args)
    return args


def maybe_validate_all(last_shutdown_was_clean: bool) -> Callable[[ChainDbArgs], ChainDbArgs]:
    """``maybeValidateAll`` (ND:516-522): ``ensureValidateAll`` after an unclean shutdown.

    The answer is ``stdWithCheckedDB``'s (the clean-shutdown marker); the
    result is one of ``openChainDB``'s ``customiseArgs``.
    """
    if last_shutdown_was_clean:
        return lambda args: args
    return ensure_validate_all


def delay_snapshots_once_caught_up(
    has_been_caught_up: HasBeenCaughtUp,
) -> Callable[[ChainDbArgs], ChainDbArgs]:
    """``delaySnapshotsOnceCaughtUp`` (ND:896-907): ``cdbsDelaySnapshots`` waits for the GSM.

    ``cdbsDelaySnapshots = atomically $ GSM.awaitHasBeenCaughtUp
    hasBeenCaughtUp`` (Args.hs:96, :137-138): the snapshot runner writes a
    requested snapshot at once until the node has been caught up, and waits
    out the randomised delay from then on. Until the kernel records the
    GSM's initial state (NodeKernel.hs:488-496,
    :func:`~vibe.cardano.node.kernel_gsm.init_gsm_state`) the runner blocks
    in that ``retry`` (``closeDB`` still cancels it); the GSM thread records
    every later state (``writeGsmState``, NodeKernel.hs:318-323). Before
    M7.7.17b writes the trusted-state signal the GSM reaches ``CaughtUp``
    only from a young marker, so snapshots are delayed only then (gap entry
    "The GSM cannot reach CaughtUp before the trusted-state signal",
    docs/specs/gaps/consensus.md).
    """
    from vibe.core import stm

    def delay() -> bool:
        return stm.atomically(
            lambda tx: await_has_been_caught_up(tx, has_been_caught_up),
            max_retries=stm.BLOCKING,
        )

    def customise(args: ChainDbArgs) -> ChainDbArgs:
        return dataclasses.replace(
            args, specific=dataclasses.replace(args.specific, delay_snapshots=delay)
        )

    return customise


def split_gen(rng: random.Random) -> tuple[random.Random, random.Random]:
    """``splitGen``: two generators from one, the left reseeded from the parent's next 64 bits.

    Haskell's ``StdGen`` is SplitMix, whose ``splitGen`` (random
    ``System.Random.Internal``) gives two independent streams. Python's
    ``random.Random`` has no split, so the left half is ``Random(64 bits
    drawn from rng)`` and the right half is ``rng`` itself, advanced by that
    draw. Deterministic for a seeded ``rng``; the streams differ from
    SplitMix's, which only the jitter timing they drive can show (gap entry,
    docs/specs/gaps/storage.md, "No splitGen in Python").
    """
    left = random.Random(rng.getrandbits(64))
    return left, rng


# ---------------------------------------------------------------------------
# The genesis ledger state
# ---------------------------------------------------------------------------


def genesis_ledger(init_ledger: Any) -> Callable[[], tuple[Any, Mapping[Any, Any]]]:
    """``lgrGenesis = pure initLedger`` (Args.hs:224), as the LedgerDB takes it.

    ``init_ledger`` is ``pInfoInitLedger``, an ``ExtLedgerState blk
    ValuesMK``: the V2 LedgerDB's genesis is the state without tables and
    its values, which ``initFromGenesis`` puts in a fresh tables handle
    (V2.hs:93-96).
    """
    from vibe.cardano.storage.ledger_db import ext_ledger as xl

    cur = init_ledger.ledger_state.current.current_state
    tables = getattr(cur, "shelley_ledger_tables", None)
    values = dict(xl.iter_values(tables))
    state = xl._forget_ledger_tables(init_ledger)

    def genesis() -> tuple[Any, Mapping[Any, Any]]:
        return state, values

    return genesis


# ---------------------------------------------------------------------------
# openChainDB
# ---------------------------------------------------------------------------


def _complete(
    registry: Any,
    cfg: Any,
    init_ledger: Any,
    mk_imm_fs: Callable[[RelativeMountPoint], Any],
    mk_vol_fs: Callable[[RelativeMountPoint], Any],
    storage: NodeStorageConfig,
    snapshot_delay_rng: Any,
    flavor_args: Any,
    def_args: IncompleteChainDbArgs,
) -> ChainDbArgs:
    """``completeChainDbArgs registry cfg initLedger (nodeImmutableDbChunkInfo ...) ...`` (ND:869-882)."""
    from vibe.cardano.consensus.hardfork.cardano.chain_sel import cardano_chain_sel_config
    from vibe.cardano.consensus.ledger.extended import ComputeLedgerEvents
    from vibe.cardano.consensus.ledger.snapshot import cardano_snapshot_codec
    from vibe.cardano.storage.ledger_db.api import config_ledger_db
    from vibe.cardano.storage.volatile_db.hard_fork_codec import (
        HardForkImmutableCodec,
        HardForkVolatileCodec,
    )

    # The LedgerDB's snapshot codec is the block type's
    # (``LedgerDbSerialiseConstraints``); vibe passes it as an argument.
    if "lgr_snapshot_codec" not in def_args.lgr_overrides:
        def_args = dataclasses.replace(
            def_args,
            lgr_overrides={
                **def_args.lgr_overrides,
                "lgr_snapshot_codec": cardano_snapshot_codec(),
            },
        )
    return complete_chain_db_args(
        registry=registry,
        top_level_config=cardano_chain_sel_config(cfg),
        init_ledger=genesis_ledger(init_ledger),
        chunk_info=storage.chunk_info,
        check_integrity=functools.partial(node_check_integrity, storage.integrity),
        mk_imm_fs=mk_imm_fs,
        mk_vol_fs=mk_vol_fs,
        snapshot_delay_rng=snapshot_delay_rng,
        flavor_args=flavor_args,
        def_args=def_args,
        imm_codec=HardForkImmutableCodec(),
        vol_codec=HardForkVolatileCodec(),
        # ``configLedgerDb cfg (ledgerDbCfgComputeLedgerEvents $ lgrConfig
        # (cdbLgrDbArgs defArgs))`` (Args.hs:221-224): ``k``, the extended
        # ledger's config and the defaults' ``OmitLedgerEvents``
        # (LedgerDB/Args.hs:73; vibe's incomplete arguments have no
        # ``lgrConfig`` to carry another value).
        lgr_config=config_ledger_db(cfg, ComputeLedgerEvents.OmitLedgerEvents),
    )


def _default_flavor_args() -> Any:
    from vibe.cardano.storage.ledger_db import ext_ledger as xl
    from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs

    return InMemoryArgs(upgrade=xl.upgrade_tables)


def open_chain_db_internal(
    registry: Any,
    cfg: Any,
    init_ledger: Any,
    mk_imm_fs: Callable[[RelativeMountPoint], Any],
    mk_vol_fs: Callable[[RelativeMountPoint], Any],
    storage: NodeStorageConfig,
    *,
    snapshot_delay_rng: Any = None,
    flavor_args: Any = None,
    def_args: IncompleteChainDbArgs | None = None,
    customise: Callable[[ChainDbArgs], ChainDbArgs] = lambda a: a,
    launch_bg_tasks: bool = True,
) -> tuple[ChainDbRecord, ChainDbArgs, Internal]:
    """:func:`open_chain_db` that also returns ``Internal`` and can leave the background threads off.

    ``launch_bg_tasks=False`` is ``openDBInternal args False``
    (Impl.hs:141-148): the tests and the block differential run the
    chain-selection rounds themselves.
    """
    from vibe.cardano.storage.volatile_db.hard_fork_codec import unnest_header

    args = customise(
        _complete(
            registry,
            cfg,
            init_ledger,
            mk_imm_fs,
            mk_vol_fs,
            storage,
            snapshot_delay_rng,
            _default_flavor_args() if flavor_args is None else flavor_args,
            default_args() if def_args is None else def_args,
        )
    )
    chain_db, internal = open_db_internal(args, launch_bg_tasks, unnest=unnest_header)
    return chain_db, args, internal


def open_chain_db(
    registry: Any,
    cfg: Any,
    init_ledger: Any,
    mk_imm_fs: Callable[[RelativeMountPoint], Any],
    mk_vol_fs: Callable[[RelativeMountPoint], Any],
    storage: NodeStorageConfig,
    *,
    snapshot_delay_rng: Any = None,
    flavor_args: Any = None,
    def_args: IncompleteChainDbArgs | None = None,
    customise: Callable[[ChainDbArgs], ChainDbArgs] = lambda a: a,
) -> tuple[ChainDbRecord, ChainDbArgs]:
    """Open the node's ChainDB: ``openChainDB`` (ND:850-883).

    Args:
        registry: The node's ``ResourceRegistry``; the ChainDB registers its
            ``closeDB`` there (``cdbsRegistry``) and its background threads
            are linked to it.
        cfg: The ``TopLevelConfig`` (``pInfoConfig`` of
            ``protocol_info_cardano``).
        init_ledger: ``pInfoInitLedger``, the genesis ``ExtLedgerState``.
        mk_imm_fs: The immutable file system per mount point
            (:func:`std_mk_chain_db_has_fs` of the database path).
        mk_vol_fs: The volatile file system per mount point (``volatile``,
            ``ledger``, ``gsm``).
        storage: ``configStorage cfg`` (:func:`cardano_storage_config`).
        snapshot_delay_rng: ``cdbsSnapshotDelayRNG``.
        flavor_args: ``LedgerDbBackendArgs``; default: V2 in memory with the
            Cardano table upgrade.
        def_args: ``llrnChainDbArgsDefaults``; default ``ChainDB.defaultArgs``
            (pass :func:`update_chain_db_defaults` of it, as ``stdLowLevelRunNodeArgsIO``
            does).
        customise: ``customiseArgs`` (``maybeValidateAll`` among them).

    Returns:
        The ChainDB record and the complete arguments it was opened with
        (``(,args) <$> ChainDB.openDB args``).
    """
    chain_db, args, _internal = open_chain_db_internal(
        registry,
        cfg,
        init_ledger,
        mk_imm_fs,
        mk_vol_fs,
        storage,
        snapshot_delay_rng=snapshot_delay_rng,
        flavor_args=flavor_args,
        def_args=def_args,
        customise=customise,
        launch_bg_tasks=True,
    )
    return chain_db, args
