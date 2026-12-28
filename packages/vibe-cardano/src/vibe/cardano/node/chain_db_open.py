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

Library only: ``node/run.py`` does not call it yet. The 6.9d cutover calls it
from the boot (``runWith``) with the node's resource registry, ``maybeValidateAll``
of ``stdWithCheckedDB``'s answer, and closes it with ``closeDB`` at shutdown.

Deviations: ``protocol_info_cardano`` leaves ``configStorage`` unset, so the
storage config is an explicit argument (:func:`cardano_storage_config` builds
it from the protocol parameters); the LoE and ``delaySnapshotsOnceCaughtUp``
customisations of ``runWith`` (ND:541-545) are the GSM's (not here).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.cardano.consensus.hardfork.combinator.init_storage import CardanoStorageConfig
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

__all__ = [
    "NodeStorageConfig",
    "cardano_storage_config",
    "genesis_ledger",
    "hard_fork_check_integrity",
    "maybe_validate_all",
    "open_chain_db",
    "open_chain_db_internal",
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
        integrity: The Shelley-based eras' ``ShelleyStorageConfig`` part
            ``nodeCheckIntegrity`` reads (``slotsPerKESPeriod``).
    """

    chunk_info: Any
    integrity: CardanoStorageConfig


def cardano_storage_config(params: Any) -> NodeStorageConfig:
    """``CardanoStorageConfig`` of the Cardano protocol parameters (Cardano/Node.hs:866-876).

    The chunk size is the Byron genesis's ``kEpochSlots`` (``10 * k``) and
    ``slotsPerKESPeriod`` the Shelley genesis's (``sgSlotsPerKESPeriod``, the
    same for every Shelley-based era, Node.hs:630, :1014).
    """
    from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info

    byron = params.byron_protocol_params.byron_genesis
    sg = params.cardano_ledger_transition_config.shelley_genesis
    return NodeStorageConfig(
        chunk_info=simple_chunk_info(byron.epoch_slots),
        integrity=CardanoStorageConfig(slots_per_kes_period=sg.sg_slots_per_kes_period),
    )


def hard_fork_check_integrity(cfg: CardanoStorageConfig) -> Callable[[Any], bool]:
    """``nodeCheckIntegrity (configStorage cfg)`` of the hard fork block: dispatch on the era.

    A Shelley-based era's check is ``verifyBlockIntegrity
    (shelleyStorageConfigSlotsPerKESPeriod cfg)`` (Shelley/Node/Common.hs:113-114,
    Shelley/Ledger/Integrity.hs:15-22): the header's KES signature, then
    ``blockMatchesHeader``, on the decoded era block. Both stores are opened
    with it (``immCheckIntegrity``, ``volCheckIntegrity``, Args.hs:206-217).

    Haskell: ``nodeCheckIntegrity`` of ``NodeInitStorage (HardForkBlock xs)``
    (HardFork/Combinator/Node/InitStorage.hs:32-41).

    Raises (from the returned check):
        ByronBlockNotSupported: a Byron block (``verifyBlockIntegrity .
            getByronBlockConfig``, Byron/Node.hs:333; M7.3.8 / M7.4.27).
        UnsupportedEra: a Dijkstra block.
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import (
        ByronBlockNotSupported,
        CardanoEra,
        era_of_index,
    )
    from vibe.cardano.consensus.shelley.integrity import verify_block_integrity

    spkp = cfg.slots_per_kes_period

    def check(blk: Any) -> bool:
        if era_of_index(blk.era_index) == CardanoEra.BYRON:
            raise ByronBlockNotSupported(
                "nodeCheckIntegrity of a Byron block (Byron/Node.hs:333) is not ported"
            )
        return verify_block_integrity(spkp, blk.block)

    return check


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
        check_integrity=hard_fork_check_integrity(storage.integrity),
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
