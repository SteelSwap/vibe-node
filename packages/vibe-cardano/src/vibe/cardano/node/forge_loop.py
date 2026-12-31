"""Block forging loop -- VRF leader election and block production.

Runs as an OS thread (not async). The thread runs ``forge`` once for each
change of the node's known slot (``knownSlotWatcher btime``, since M7.3.17b:
the hard fork ``BlockchainTime``, never the wall clock directly). Every read
of the chain is a ChainDB query (``getCurrentChain``,
``withReadOnlyForkerAtPoint``, ``getTipPoint``, ``getCurrentLedger``), and
the forged block goes to the ChainDB through ``addBlockAsync``.

Haskell references:
    - Ouroboros.Consensus.NodeKernel (forkBlockForging: knownSlotWatcher btime)
    - Ouroboros.Consensus.BlockchainTime.API (knownSlotWatcher)
    - Ouroboros.Consensus.NodeKernel.Forge (forge, getBlockContext,
      getLedgerView, getTickedChainDepState, addBlockToChainDB;
      getIsLeaderProof is vibe.cardano.node.forge)
    - Ouroboros.Consensus.Cardano.Node (blockForgingShelleyBased: the HotKey and
      the Praos BlockForging, vibe.cardano.consensus.shelley.node_praos)
    - Ouroboros.Consensus.Shelley.Ledger.Forge (forgeShelleyBlock)
    - Ouroboros.Consensus.Node.Tracers (TraceForgeEvent, vibe.cardano.forge.trace)

Spec references:
    - Ouroboros Praos paper, Section 4 -- protocol execution
"""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.protocol.praos import PraosLedgerView
from vibe.cardano.forge.api import BlockContext, TraceBlockFromFuture, TraceSlotIsImmutable
from vibe.cardano.forge.block_context import mk_current_block_context
from vibe.cardano.network.block import Point

from .config import NodeConfig
from .exit import is_storage_failure

__all__ = [
    "add_block_to_chain_db",
    "forge_loop",
    "get_block_context",
    "get_ledger_view",
    "get_ticked_chain_dep_state",
    "leader_sigma",
    "tip_and_slot_epochs",
]

logger = logging.getLogger(__name__)

#: The ``TraceLabelCreds`` label of every forge event: the hard fork record's
#: ``forgeLabel`` (``hardForkBlockForging (const "Cardano")``,
#: ouroboros-consensus-cardano Cardano/Node.hs:996), which the Cardano node's
#: ``forge`` traces with (NodeKernel/Forge.hs:72-76). The Conway record's own
#: label (``"Shelley_Conway"``) is ignored there.
_HFC_FORGE_LABEL = "Cardano"


@dataclass(frozen=True, slots=True)
class _InterimTickedLedgerState:
    """``fbCurrentTickedLedgerState`` as far as the era adapter reads it: its tip and era.

    ``tip_point`` is ``bcPrevPoint``, the tip of the ledger state the forker at
    ``bcPrevPoint`` gives (``withReadOnlyForkerAtPoint chainDB (SpecificPoint
    bcPrevPoint)`` in ``forge``, NodeKernel/Forge.hs:61-100), which ``forgeShelleyBlock``
    reads for the header's ``prevHash`` (Shelley/Ledger/Forge.hs:81-86).
    ``era`` is the era of that ledger state: Haskell forges in the era of the
    state ticked to the slot (``hardForkForgeBlock``,
    HardFork/Combinator/Forging.hs:313-326); the two differ only across an era
    boundary, which the forecast does not cross yet (plan module 3.18), so the
    loop never gets this far there. The full ticked ledger state
    (``getTickedLedgerState``, NodeKernel/Forge.hs:415-426) is M7.8.15's.
    """

    tip_point: Any
    era: CardanoEra


def get_block_context(
    chain_db: Any, current_slot: int
) -> BlockContext | TraceSlotIsImmutable | TraceBlockFromFuture:
    """``mkCurrentBlockContext currentSlot <$> ChainDB.getCurrentChain chainDB``.

    The caller traces a ``TraceSlotIsImmutable`` or ``TraceBlockFromFuture``
    result and forges nothing in the slot (``exitEarly``).

    Haskell: ``getBlockContext`` (Forge.hs:166-182).
    """
    return mk_current_block_context(current_slot, chain_db.get_current_chain())


def get_ledger_view(trace: Any, cfg: Any, current_slot: int, unticked: Any) -> Any | None:
    """The ledger view for ``current_slot``, forecast from the ledger state at ``bcPrevPoint``.

    ``forecastFor (ledgerViewForecastAt (configLedger cfg) (ledgerState unticked))
    currentSlot``: outside the forecast range it traces ``TraceNoLedgerView``
    with the ``OutsideForecastRange`` and exits early (``None``); otherwise it
    traces ``TraceLedgerView`` and gives the ``HardForkLedgerView``.

    Haskell: ``getLedgerView`` (Forge.hs:327-356), over the hard fork
    ``ledgerViewForecastAt``
    (:func:`vibe.cardano.consensus.hardfork.combinator.ledger.ledger_view_forecast_at`,
    HardFork/Combinator/Ledger.hs:475-620; per era Shelley/Ledger/SupportsProtocol.hs:100-127).
    """
    from vibe.cardano.consensus.forecast import OutsideForecastRange
    from vibe.cardano.consensus.hardfork.combinator.ledger import ledger_view_forecast_at
    from vibe.cardano.forge.trace import TraceLedgerView, TraceNoLedgerView

    try:
        view = ledger_view_forecast_at(cfg.ledger, unticked.ledger_state).forecast_for(
            current_slot
        )
    except OutsideForecastRange as err:
        trace(TraceNoLedgerView(current_slot, err))
        return None
    trace(TraceLedgerView(current_slot))
    return view


def get_ticked_chain_dep_state(
    cfg: Any, current_slot: int, unticked: Any, ledger_view: Any
) -> Any:
    """``tickChainDepState (configConsensus cfg) ledgerView currentSlot (headerStateChainDep
    (headerState unticked))``: the hard fork protocol's tick of the state at ``bcPrevPoint``.

    The epoch nonce the leader check reads is this ticked state's: across an
    epoch boundary the tick rotates the nonces (``tickChainDepState`` of
    Praos, Protocol/Praos.hs:442-468).

    Haskell: ``getTickedChainDepState`` (Forge.hs:358-375); the hard fork
    ``tick`` (HardFork/Combinator/Protocol.hs:198-240).
    """
    from vibe.cardano.consensus.hardfork.combinator.protocol import tick

    return tick(
        cfg.protocol,
        ledger_view,
        current_slot,
        unticked.header_state.header_state_chain_dep,
    )


async def _add_block_and_wait(chain_db: Any, blk: Any) -> Any:
    """``addBlockAsync chainDB noPunish newBlock``, then ``atomically (blockProcessed result)``."""
    from vibe.cardano.storage.chain_db.api import no_punishment

    promise = await chain_db.add_block_async(no_punishment(), blk)
    return await promise.block_processed()


def add_block_to_chain_db(
    trace: Any,
    chain_db: Any,
    loop: asyncio.AbstractEventLoop,
    current_slot: int,
    forged: Any,
) -> bool:
    """Add the forged block to the ChainDB and trace whether it was adopted.

    The block goes to ``addBlockAsync`` with ``noPunishment`` ("no way to
    punish yourself") as a ``HardForkBlock`` of its era with the era block's
    envelope, and the forge thread waits for ``blockProcessed``. Unless the
    result is ``SuccesfullyAddedBlock (blockPoint newBlock)``,
    ``getIsInvalidBlock`` of its hash decides: no reason traces
    ``TraceDidntAdoptBlock``, a reason ``TraceForgedInvalidBlock``, and the
    forge exits early (``False``). Otherwise ``TraceAdoptedBlock`` (``True``).
    On ``TraceForgedInvalidBlock`` Haskell also removes the block's
    transactions from the mempool (``removeTxsEvenIfValid``,
    NodeKernel/Forge.hs:298-310); that comes with forging from the mempool
    (MEMP-5): no mempool snapshot is forged from yet, so the block has none.

    ``loop`` is the forge thread's own event loop: the ChainSel queue and the
    promise variables are thread-safe and wake waiters on any loop
    (``ChainSelQueue``, ``PromiseVar``,
    :mod:`vibe.cardano.storage.chain_db.chain_sel_types`), and the forge thread
    blocks until ChainSel has processed the block, as Haskell's forge thread
    does (``uninterruptibleMask_``).

    Haskell: ``addBlockToChainDB`` (Forge.hs:274-323).
    """
    from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import HardForkBlock
    from vibe.cardano.forge.block import era_block_envelope
    from vibe.cardano.forge.trace import (
        TraceAdoptedBlock,
        TraceDidntAdoptBlock,
        TraceForgedInvalidBlock,
    )
    from vibe.cardano.storage.chain_db.api import SuccesfullyAddedBlock

    new_block = HardForkBlock(
        int(forged.era),
        forged.shelley_block,
        era_block_envelope(forged.era, forged.shelley_block),
    )
    fields = new_block.get_header_fields()
    result = loop.run_until_complete(_add_block_and_wait(chain_db, new_block))
    if result != SuccesfullyAddedBlock(Point(slot=fields.slot, hash=fields.hash)):
        reason = chain_db.get_is_invalid_block().forget_fingerprint(fields.hash)
        if reason is None:
            trace(TraceDidntAdoptBlock(current_slot, forged))
        else:
            trace(TraceForgedInvalidBlock(current_slot, forged, reason))
        return False
    trace(TraceAdoptedBlock(current_slot, forged, ()))
    return True


def leader_sigma(ledger_view: PraosLedgerView, pool_id: bytes) -> Fraction:
    """The pool's relative stake in the view: ``maybe 0 individualPoolStake``.

    What ``meetsLeaderThreshold`` compares against (Praos.hs:558-561), an exact
    ``Rational``; for logs and checks only.
    """
    entry = ledger_view.plv_pool_distr.un_pool_distr.get(pool_id)
    return entry.individual_pool_stake if entry is not None else Fraction(0)


def tip_and_slot_epochs(
    cfg: Any, chain_db: Any, tip_slot: int, slot: int
) -> tuple[int, int] | None:
    """The epochs of the tip's slot and of ``slot``, from the current ledger's ``EpochInfo``.

    ``epochInfoLedger (configLedger cfg) (ledgerState <$> getCurrentLedger)``
    (HardFork/Combinator/State.hs:161-168): the hard fork summary of the
    ChainDB's current ledger state, so the epochs are per era (Byron epochs
    of 21600 slots on preprod and mainnet, Shelley ones after), never one
    era's ``slot // epochLength``. ``None`` when either slot is past that
    summary's horizon (``PastHorizonException``, HardFork/History/Qry.hs:456):
    the ledger read here may be older or newer than the one the
    ``BlockchainTime`` cached its summary from, and a rollback can shorten the
    horizon; the caller skips the slot rather than guessing.

    Only the FORGE-6 gates 3 and 4 read it (interim, until M7.8.15); module
    level so that tests can replace it.
    """
    from vibe.cardano.consensus.hardfork.combinator.state import epoch_info_ledger
    from vibe.cardano.consensus.hardfork.history import PastHorizonException

    ei = epoch_info_ledger(cfg.ledger, chain_db.get_current_ledger().ledger_state)
    try:
        return ei.epoch_info_epoch(tip_slot), ei.epoch_info_epoch(slot)
    except PastHorizonException:
        return None


_STOPPED = object()


class _WatcherStopped(Exception):
    """The forge thread's watcher saw the node's shutdown event (vibe-only)."""


def _run_watcher_until(watcher: Any, shutdown_event: threading.Event) -> None:
    """``runWatcher`` of ``watcher`` in this thread, until ``shutdown_event`` is set.

    The one port of ``runWatcher`` (Util/STM.hs:124-151) with its
    ``blockUntilChanged`` (STM.hs:47-56), ``vibe.core.resource_registry``'s,
    run on ``watcher`` wrapped so that it can stop: with ``wInitial =
    Nothing`` the first value the reader gives is notified at once, then each
    value whose fingerprint differs from the last one notified, every read
    waiting as GHC's ``atomically`` does. The vibe-only ``shutdown_event``
    check in the wrapped reader gives a value whose fingerprint differs from
    every other, and its notification ends the thread, so the thread returns
    when the node stops its threads (:meth:`vibe.cardano.node.run.NodeThreads.stop`
    wakes blocked transactions); Haskell's thread is only cancelled.
    """
    from vibe.core.resource_registry import Watcher
    from vibe.core.resource_registry import _run_watcher as run_watcher

    def reader(tx: Any) -> Any:
        return _STOPPED if shutdown_event.is_set() else watcher.w_reader(tx)

    def fingerprint(a: Any) -> Any:
        return _STOPPED if a is _STOPPED else watcher.w_fingerprint(a)

    def notify(a: Any) -> None:
        if a is _STOPPED:
            raise _WatcherStopped
        watcher.w_notify(a)

    try:
        run_watcher(Watcher(fingerprint, watcher.w_initial, notify, reader))
    except _WatcherStopped:
        return


def forge_loop(
    config: NodeConfig,
    btime: Any,
    shutdown_event: threading.Event,
    block_received_event: threading.Event,
    chain_db: Any,
    mempool: Any = None,
    peer_tip_tvar: Any = None,
) -> None:
    """Slot-by-slot leadership check and block forging.

    Runs as a regular OS thread function (NOT async). ``forge`` runs once
    per change of the known current slot of ``btime`` (the node's hard fork
    ``BlockchainTime``): ``knownSlotWatcher btime`` (BlockchainTime/API.hs:57-77)
    as ``forkBlockForging`` runs it (NodeKernel.hs:539-564). While the slot
    is unknown (the ledger tip is past the safe zone of the wall clock, as
    while syncing) nothing runs and nothing is traced; a slot skipped under
    load is not checked; a block arriving mid-slot does not run ``forge``
    again.

    The start-up is ``blockForgingShelleyBased`` (ouroboros-consensus-cardano
    Cardano/Node.hs:1009-1040): ``hotKey <- instantiatePraosCredentials
    maxKESEvo`` and the Praos ``BlockForging`` of ``praosSharedBlockForging``
    (Shelley/Node/Praos.hs:59-92). Each slot runs ``forge`` (ouroboros-
    consensus-diffusion NodeKernel/Forge.hs:72-149) in its trace order:
    ``TraceStartLeadershipCheck``, ``getBlockContext``, ``TraceBlockContext``,
    the read-only forker at ``bcPrevPoint`` (``TraceNoLedgerState`` /
    ``TraceLedgerState``), ``getLedgerView`` (``TraceNoLedgerView`` /
    ``TraceLedgerView``), ``getTickedChainDepState``, ``getIsLeaderProof``
    (:func:`vibe.cardano.node.forge.get_is_leader_proof`), ``forgeBlock``,
    ``TraceForgedBlock`` and ``addBlockToChainDB`` (``TraceAdoptedBlock`` /
    ``TraceDidntAdoptBlock`` / ``TraceForgedInvalidBlock``). An expired KES
    key is traced (``TraceForgeStateUpdateError``) and the loop keeps running,
    as Haskell's does. ``finalize`` runs once when the thread ends
    (``forkLinkedWatcherAllocate ... finalize``, NodeKernel.hs:539-570).

    The ledger view, the stake and the epoch nonce come only from the ledger
    state the forker at ``bcPrevPoint`` gives: the hard fork forecast of its
    ledger state and the hard fork tick of its ``headerStateChainDep``
    (``config.protocol_info.pinfo_config`` is the ``TopLevelConfig``).

    Interim until the full port (M7.8.15, VNODE-579): the era record of
    ``praos_block_forging`` instead of the hard fork one, so the leader check
    is :data:`vibe.cardano.node.forge.HardForkLeaderCheck`; FORGE-6 gates 1, 3
    and 4 (3 and 4 read the epochs from :func:`tip_and_slot_epochs`); no
    mempool (MEMP-5); the watcher runs in this thread
    (:func:`_run_watcher_until`), not in a ``forkLinkedWatcherAllocate``
    thread of its own.
    """
    if config.pool_keys is None:
        return
    pinfo = config.protocol_info
    params = config.cardano_protocol_params
    if pinfo is None or params is None:
        raise ValueError(
            "forge_loop forges from protocolInfoCardano: NodeConfig needs protocol_info "
            "and cardano_protocol_params"
        )
    cfg = pinfo.pinfo_config

    from vibe.cardano.consensus.blockchain_time import known_slot_watcher
    from vibe.cardano.consensus.ledger.extended import TopLevelConfig
    from vibe.cardano.consensus.protocol.praos import PraosConfig, PraosParams
    from vibe.cardano.consensus.protocol.praos_common import (
        PraosCanBeLeader,
        PraosCredentialsUnsound,
        instantiate_praos_credentials,
    )
    from vibe.cardano.consensus.shelley.node_praos import praos_block_forging
    from vibe.cardano.forge import block as forge_block_module
    from vibe.cardano.forge.api import ForgeBlockArgs
    from vibe.cardano.forge.trace import (
        TraceBlockContext,
        TraceForgedBlock,
        TraceLedgerState,
        TraceNoLedgerState,
        TraceStartLeadershipCheck,
        trace_forge_event,
    )
    from vibe.cardano.ledger.core.base_types import PositiveUnitInterval, mk_active_slot_coeff
    from vibe.cardano.ledger.core.keys import VKey
    from vibe.cardano.node.protocol.shelley import ShelleyLeaderCredentials
    from vibe.cardano.storage.ledger_db.api import PointNotOnChain, PointTooOld, SpecificPoint

    from .forge import HardForkLeaderCheck, get_is_leader_proof

    pool_keys = config.pool_keys

    # praosLeaderF: the genesis activeSlotsCoeff as a PositiveUnitInterval
    # (mkActiveSlotCoeff, BaseTypes.hs:742-756). Read by praosCheckCanForge's
    # config only (praosSlotsPerKESPeriod); the leader check reads the hard
    # fork consensus config's (HardForkLeaderCheck).
    f_bounded = PositiveUnitInterval.bound_rational(Fraction(str(config.active_slot_coeff)))
    if f_bounded is None:
        raise ValueError(f"activeSlotsCoeff {config.active_slot_coeff} is not in (0, 1]")
    leader_f = mk_active_slot_coeff(f_bounded)

    # The era's Praos config praosCheckCanForge reads (praosSlotsPerKESPeriod,
    # Cardano/Node.hs:627-641), for the era record of praos_block_forging.
    praos_params = PraosParams(
        praos_slots_per_kes_period=config.slots_per_kes_period,
        praos_leader_f=leader_f,
        praos_security_param=config.security_param,  # type: ignore[arg-type]
        praos_max_kes_evo=config.max_kes_evolutions,
        praos_max_major_pv=None,  # type: ignore[arg-type]
        praos_randomness_stabilisation_window=0,
    )
    top_level_config = TopLevelConfig(
        protocol=PraosConfig(praos_params=praos_params, praos_epoch_info=None),  # type: ignore[arg-type]
        ledger=None,
        block=None,
        codec=None,
        storage=None,
        checkpoints=None,
    )
    hard_fork_leader_check = HardForkLeaderCheck(cfg.protocol)

    # mkPraosLeaderCredentials (cardano-node Protocol/Shelley.hs:271-288), read
    # and checked at start-up by read_leader_credentials; nothing is generated
    # or signed here. instantiatePraosCredentials maxKESEvo (Cardano/Node.hs:
    # 1019-1025; Praos/Common.hs:310-326): the HotKey starts at the opcert's KES
    # period, evolution 0, and is evolved by updateForgeState slot by slot.
    credentials = ShelleyLeaderCredentials(
        can_be_leader=PraosCanBeLeader(
            praos_can_be_leader_cold_ver_key=VKey(pool_keys.cold_vk),
            praos_can_be_leader_sign_key_vrf=pool_keys.vrf_sk,
            praos_can_be_leader_credentials_source=PraosCredentialsUnsound(
                pool_keys.ocert, pool_keys.kes_sk
            ),
        ),
        label="Shelley",
    )
    hot_key = instantiate_praos_credentials(
        config.max_kes_evolutions,
        credentials.can_be_leader.praos_can_be_leader_credentials_source,
    )

    def _interim_forge_shelley_block(hot_key: Any, can_be_leader: Any, args: Any) -> Any:
        # forgeShelleyBlock hotKey canBeLeader (Shelley/Ledger/Forge.hs:41-86,
        # m7.8.8a) in the era of the ledger state, as the hard fork dispatch
        # forges (hardForkForgeBlock, HardFork/Combinator/Forging.hs:313-326),
        # through the interim adapter block.forge_block: it signs through the
        # HotKey that updateForgeState evolved. The ledger state's tip is
        # bcPrevPoint (Shelley/Ledger/Forge.hs:81-86). The header's protocol
        # version is the block config's shelleyProtocolVersion, the node's
        # cardanoProtocolVersion (Cardano/Node.hs:627-641).
        ticked = args.fb_current_ticked_ledger_state
        return forge_block_module.forge_block(
            slot=args.fb_current_slot_no,
            is_leader=args.fb_is_leader,
            block_context=BlockContext(args.fb_current_block_no, ticked.tip_point),
            mempool_txs=list(args.fb_txs),
            hot_key=hot_key,
            can_be_leader=can_be_leader,
            protocol_version=params.cardano_protocol_version,
            era=ticked.era,
            shelley_genesis=params.cardano_ledger_transition_config.shelley_genesis,
        )

    block_forging = praos_block_forging(
        praos_params, hot_key, credentials, _interim_forge_shelley_block
    )

    def trace(ev: Any) -> None:
        # TraceLabelCreds (forgeLabel blockForging) (Forge.hs:72-76). The label
        # Haskell traces is the hard fork record's, "Cardano"
        # (hardForkBlockForging (const "Cardano"), Cardano/Node.hs:996).
        trace_forge_event(logger, _HFC_FORGE_LABEL, ev)

    def forge_state_info_tracer(info: Any) -> None:
        # contramap (TraceLabelCreds (forgeLabel blockForging)) forgeStateInfoTracer
        # (Forge.hs:391-394): the HotKey's KESInfo, as a debug line.
        logger.debug(
            "%s",
            info,
            extra={"event": "ForgeStateInfo", "creds": _HFC_FORGE_LABEL},
        )

    logger.info(
        "Forge loop started (%s, KES end period %d)",
        block_forging.forge_label,
        hot_key.get_info().kes_end_period,
        extra={
            "event": "forge.started",
            "vrf_vk": pool_keys.vrf_vk.hex()[:16],
            "kes_vk": pool_keys.ocert.vk_hot.hex()[:16],
            "kes_info": hot_key.get_info(),
        },
    )

    def forge(slot: int) -> None:
        # forge (NodeKernel/Forge.hs:61-149) for one known slot; each early
        # ``return`` is its ``exitEarly`` (withEarlyExit_).
        trace(TraceStartLeadershipCheck(slot))

        # getBlockContext (Forge.hs:81, 166-182): which block to build on. A
        # tip in this slot gives a sibling of it; an immutable slot or a tip
        # from the future traces and forges nothing (exitEarly).
        block_context = get_block_context(chain_db, slot)
        if not isinstance(block_context, BlockContext):
            trace(block_context)
            return
        prev_point = block_context.bc_prev_point
        trace(TraceBlockContext(slot, block_context.bc_block_no, prev_point))

        # NOT in Haskell (FORGE-6 gates 3 and 4, kept on purpose until
        # M7.8.15's forge port, VNODE-579, deletes them): skip a slot in a
        # later epoch than the ChainDB's tip. The epochs are the hard fork
        # EpochInfo's of the current ledger (M7.3.17b), not slot // epochLength.
        tip = chain_db.get_tip_point()
        if isinstance(tip, Point):
            epochs = tip_and_slot_epochs(cfg, chain_db, tip.slot, slot)
            if epochs is None:
                logger.debug("Forge.Loop.EpochPastHorizon: slot=%d tip_slot=%d", slot, tip.slot)
                return
            tip_epoch, forge_epoch = epochs
            if forge_epoch > tip_epoch + 1:
                logger.debug(
                    "Forge.Loop.EpochBoundarySkip: slot=%d forge_epoch=%d tip_epoch=%d",
                    slot,
                    forge_epoch,
                    tip_epoch,
                )
                return
            if forge_epoch == tip_epoch + 1:
                logger.debug(
                    "Forge.Loop.EpochBoundaryWait: slot=%d forge_epoch=%d tip_epoch=%d",
                    slot,
                    forge_epoch,
                    tip_epoch,
                )
                return

        # The forker at bcPrevPoint (Forge.hs:84-140): if the chain switched
        # away from bcPrevPoint since getBlockContext, no ledger state:
        # TraceNoLedgerState, exitEarly.
        with chain_db.with_read_only_forker_at_point(SpecificPoint(prev_point)) as forker:
            if isinstance(forker, (PointNotOnChain, PointTooOld)):
                trace(TraceNoLedgerState(slot, prev_point))
                return
            unticked = forker.roforker_get_ledger_state()
        trace(TraceLedgerState(slot, prev_point))

        try:
            ledger_view = get_ledger_view(trace, cfg, slot, unticked)
            if ledger_view is None:
                return
            ticked = get_ticked_chain_dep_state(cfg, slot, unticked, ledger_view)

            # getIsLeaderProof (Forge.hs:102-109, 377-413): updateForgeState
            # evolves the HotKey to the slot's KES period, then checkIsLeader
            # and praosCheckCanForge; any other outcome is traced and exits.
            is_leader = get_is_leader_proof(
                trace,
                forge_state_info_tracer,
                block_forging,
                top_level_config,
                slot,
                ticked,
                protocol=hard_fork_leader_check,
            )
        except NotImplementedError as exc:
            # Interim, not Haskell: a forecast or leader check this port does
            # not have yet (the cross-era forecast past a known era end and
            # the TPraos forecast, M7.3.18; a Byron state's
            # ByronBlockNotSupported, DEFER-LOW). Haskell forecasts across
            # eras here (HardFork/Combinator/Ledger.hs:475-620); vibe logs the
            # error and forges nothing in the slot, with no trace event. Any
            # other exception (a storage failure among them) still ends the
            # linked forge thread.
            logger.error("No leadership check at slot %d (not ported): %s", slot, exc)
            return
        if is_leader is None:
            return

        # No peer-tip check: Haskell's forge never reads a peer's tip; a block
        # forged on a shorter chain simply loses chain selection. FORGE-6
        # gate 5 (skip when an unvalidated peer tip was ahead) is deleted.

        try:
            # forgeBlock blockForging fbArgs (Forge.hs:119-140). The ticked
            # ledger state is the adapter's: its tip, bcPrevPoint, and the
            # ledger state's era. No mempool snapshot yet (MEMP-5).
            forged = block_forging.forge_block(
                ForgeBlockArgs(
                    fb_config=top_level_config,
                    fb_current_block_no=block_context.bc_block_no,
                    fb_current_slot_no=slot,
                    fb_current_ticked_ledger_state=_InterimTickedLedgerState(
                        prev_point, unticked.ledger_state.era
                    ),
                    fb_txs=(),
                    fb_is_leader=is_leader,
                )
            )
            trace(TraceForgedBlock(slot, prev_point, forged))
            # addBlockToChainDB (Forge.hs:146, 274-323).
            add_block_to_chain_db(trace, chain_db, loop, slot, forged)
        except Exception as exc:
            # A ChainDB failure ends the node (the forge thread is linked;
            # Storage/ChainDB/Impl/Background.hs:684-719). Other errors of
            # the interim era adapter are logged, as before (M7.8.15).
            if is_storage_failure(exc):
                raise
            logger.error("Failed to forge block at slot %d: %s", slot, exc)

    # The forge thread's own event loop, for addBlockAsync and blockProcessed.
    loop = asyncio.new_event_loop()
    try:
        # ---------------------------------------------------------------
        # Wait for initial peer sync before forging
        # ---------------------------------------------------------------
        # NOT in Haskell (FORGE-6 gate 1, kept as a recorded interim
        # deviation): forkBlockForging (NodeKernel.hs:539-564) runs forge on
        # knownSlotWatcher for every slot, which waits only for the wall clock.
        # Haskell does not fork at startup because its connection manager
        # reuses a peer's inbound duplex connection for the outbound peer, so
        # it syncs as soon as any peer connects. vibe-node syncs only over its
        # own outbound connections; without this gate it forged alone for more
        # than k slots on the 2026-12-24 f = 1 devnet run and could never
        # rejoin Haskell's chain. Remove it once duplex reuse lands (NET-15a,
        # VNODE-644). Gap entry: docs/specs/gaps/block_production.md ("the
        # forge loop skips slots that Haskell's forge loop checks").
        if peer_tip_tvar is not None:
            logger.info("Forge loop waiting for initial peer sync...")
            while not shutdown_event.is_set():
                peer_bn = peer_tip_tvar.value
                head_bn = chain_db.get_current_chain().head_block_no()
                our_bn = head_bn if isinstance(head_bn, int) else 0
                if peer_bn > 0 and our_bn >= peer_bn:
                    logger.info(
                        "Forge loop: synced with peers (our_bn=%d peer_bn=%d), starting",
                        our_bn,
                        peer_bn,
                    )
                    break
                # Check every 200ms; block-fetch brings us up to speed
                block_received_event.wait(timeout=0.2)
                block_received_event.clear()

        # ---------------------------------------------------------------
        # forkBlockForging: knownSlotWatcher btime $ \currentSlot ->
        # withEarlyExit_ $ forge ... currentSlot (NodeKernel.hs:545-560)
        # ---------------------------------------------------------------
        _run_watcher_until(known_slot_watcher(btime, forge), shutdown_event)
    finally:
        loop.close()
        # forkLinkedWatcherAllocate ... finalize (NodeKernel.hs:539-570).
        block_forging.finalize()
