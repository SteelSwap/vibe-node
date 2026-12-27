"""Block forging loop -- VRF leader election and block production.

Runs as an OS thread (not async). Uses threading.Event for slot timing
and block arrival notification. Acquires RWLock on ChainDB and
NodeKernel for thread-safe access to shared state.

Haskell references:
    - Ouroboros.Consensus.NodeKernel.Forge (forge, getBlockContext,
      mkCurrentBlockContext; getIsLeaderProof is vibe.cardano.node.forge)
    - Ouroboros.Consensus.Cardano.Node (blockForgingShelleyBased: the HotKey and
      the Praos BlockForging, vibe.cardano.consensus.shelley.node_praos)
    - Ouroboros.Consensus.Shelley.Ledger.Forge (forgeShelleyBlock)
    - Ouroboros.Consensus.Node.Tracers (TraceForgeEvent, vibe.cardano.forge.trace)
    - The Haskell forge thread blocks on blockProcessed TMVar.

Spec references:
    - Ouroboros Praos paper, Section 4 -- protocol execution
"""

from __future__ import annotations

import asyncio
import logging
import math
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from fractions import Fraction
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import ByronBlockNotSupported, CardanoEra
from vibe.cardano.consensus.praos_state import tick_praos_state
from vibe.cardano.consensus.protocol.praos import PraosLedgerView
from vibe.cardano.forge.api import BlockContext, TraceBlockFromFuture, TraceSlotIsImmutable
from vibe.cardano.forge.block_context import mk_current_block_context
from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    Anchor,
    AnchoredFragment,
    AnchorOrGenesis,
)
from vibe.cardano.network.block import HeaderFields, Point
from vibe.cardano.storage.immutable_db.api import get_tip_anchor

from .config import NodeConfig
from .exit import is_storage_failure
from .kernel import NoHeldLedgerView

__all__ = ["current_chain", "forge_era", "forge_loop", "get_block_context", "leader_sigma"]

logger = logging.getLogger(__name__)

#: The predecessor hash the ChainDB records for the first block of a chain
#: (``chaindb._ZERO_HASH``): genesis.
_GENESIS_PREDECESSOR = b"\x00" * 32

#: The ``TraceLabelCreds`` label of every forge event: the hard fork record's
#: ``forgeLabel`` (``hardForkBlockForging (const "Cardano")``,
#: ouroboros-consensus-cardano Cardano/Node.hs:996), which the Cardano node's
#: ``forge`` traces with (NodeKernel/Forge.hs:72-76). The Conway record's own
#: label (``"Shelley_Conway"``) is ignored there.
_HFC_FORGE_LABEL = "Cardano"


@dataclass(frozen=True, slots=True)
class _InterimTickedLedgerState:
    """``fbCurrentTickedLedgerState`` until the forker lands (FORGE-1): its tip and era.

    ``tip_point`` is ``bcPrevPoint``, the tip of the ledger state at
    ``bcPrevPoint`` (``withReadOnlyForkerAtPoint chainDB (SpecificPoint
    bcPrevPoint)``, NodeKernel/Forge.hs:91-100), which ``forgeShelleyBlock``
    reads for the header's ``prevHash`` (Shelley/Ledger/Forge.hs:81-86).
    ``era`` is the era of that ticked ledger state, which the hard fork
    dispatch forges in (``hardForkForgeBlock``,
    HardFork/Combinator/Forging.hs:313-326); interim: :func:`forge_era` (m7.8.8a).
    """

    tip_point: Any
    era: CardanoEra


class _EntryHeader:
    """A ChainDB fragment entry as the header ``mkCurrentBlockContext`` reads.

    ``HasHeader`` (``getHeaderFields``) from the entry's slot, block number and
    hash, and ``headerIsEBB`` (Block/Abstract.hs:173): ``Nothing`` for every
    Shelley-based era (Shelley/Ledger/Block.hs:226). A Byron-era entry (hard
    fork era tag 0) raises :class:`ByronBlockNotSupported`, as every Byron
    header does in vibe-node (DEFER-LOW, the same restriction as
    :func:`vibe.cardano.forge.block_context.header_is_ebb`).
    """

    __slots__ = ("_entry",)

    def __init__(self, entry: Any) -> None:
        self._entry = entry

    def get_header_fields(self) -> HeaderFields:
        e = self._entry
        return HeaderFields(slot=e.slot, block_no=e.block_number, hash=e.block_hash)

    def header_is_ebb(self) -> int | None:
        hdr = self._entry.header_cbor
        if isinstance(hdr, list) and hdr and hdr[0] == CardanoEra.BYRON:
            raise ByronBlockNotSupported("header (headerIsEBB)")
        return None


def _entry_anchor(entry: Any) -> Anchor:
    return Anchor(slot=entry.slot, hash=entry.block_hash, block_no=entry.block_number)


def _predecessor_anchor(chain_db: Any, entry: Any) -> AnchorOrGenesis | None:
    """The anchor before ``entry``, the oldest block of the fragment: genesis, the
    ImmutableDB tip, or a VolatileDB block; ``None`` if it is in neither store.
    """
    pred = entry.predecessor_hash
    if pred == _GENESIS_PREDECESSOR:
        return ANCHOR_GENESIS
    # The ImmutableDB tip as an anchor, with its own block number
    # (ImmutableDB.getTipAnchor, ImmutableDB/API.hs:612-615).
    imm_anchor = get_tip_anchor(chain_db.immutable_db)
    if isinstance(imm_anchor, Anchor) and pred == imm_anchor.hash:
        return imm_anchor
    info = chain_db.volatile_db.get_block_info()(pred)
    if info is None:
        return None
    return Anchor(slot=info.slot_no, hash=pred, block_no=info.block_no)


def current_chain(chain_db: Any) -> AnchoredFragment[Any]:
    """``ChainDB.getCurrentChain`` as far as ``mkCurrentBlockContext`` reads it.

    Haskell's current chain is the selected chain's newest ``k`` headers,
    anchored at the ImmutableDB tip or ``k`` blocks back
    (ChainDB/API.hs:207-240). The ChainDB the node runs keeps a list of fragment
    entries (``fragment_tvar``) with no anchor, and a ``set_immutable_tip``
    entry for the ImmutableDB tip itself. This adapter gives the same answer
    to ``mkCurrentBlockContext``, which reads only the chain's head and the
    point before it (Forge.hs:212-261), so it returns ``AF.anchorNewest 1`` of
    the current chain:

    * no entries: ``Empty`` at the ChainDB tip (the ImmutableDB tip), or
      ``Empty AnchorGenesis`` when there is none;
    * the newest entry is the ImmutableDB tip: ``Empty`` at it, since Haskell's
      current chain never holds the ImmutableDB tip as a header;
    * two or more entries: the newest, anchored at the one before it;
    * one entry: anchored at its predecessor, read from the ImmutableDB tip or
      the VolatileDB (genesis for block 0). If the predecessor is in neither,
      the entry itself is taken as the anchor, so a forge in its slot traces
      ``TraceSlotIsImmutable`` and makes no block rather than guess a predecessor.

    ``None`` (no ChainDB) is the empty chain at genesis.

    Haskell: ``ChainDB.getCurrentChain`` (ChainDB/API.hs:207-240), read by
    ``getBlockContext`` (Forge.hs:166-182); ``AF.anchorNewest``.
    """
    if chain_db is None:
        return AnchoredFragment(ANCHOR_GENESIS)
    entries, _index = chain_db.fragment_tvar.value
    if not entries:
        tip = chain_db.tip_tvar.value
        if tip is None:
            return AnchoredFragment(ANCHOR_GENESIS)
        return AnchoredFragment(
            Anchor(slot=tip.slot, hash=tip.block_hash, block_no=tip.block_number)
        )
    head = entries[-1]
    imm_anchor = get_tip_anchor(chain_db.immutable_db)
    if isinstance(imm_anchor, Anchor) and head.block_hash == imm_anchor.hash:
        return AnchoredFragment(_entry_anchor(head))
    if len(entries) >= 2:
        return AnchoredFragment(_entry_anchor(entries[-2]), (_EntryHeader(head),))
    anchor = _predecessor_anchor(chain_db, head)
    if anchor is None:
        logger.warning(
            "Forge.Loop.UnknownAnchor: the predecessor %s of the only fragment block is "
            "in neither the ImmutableDB nor the VolatileDB",
            head.predecessor_hash.hex()[:16],
        )
        return AnchoredFragment(_entry_anchor(head))
    return AnchoredFragment(anchor, (_EntryHeader(head),))


def get_block_context(
    chain_db: Any, current_slot: int
) -> BlockContext | TraceSlotIsImmutable | TraceBlockFromFuture:
    """``mkCurrentBlockContext currentSlot <$> ChainDB.getCurrentChain chainDB``.

    The caller traces a ``TraceSlotIsImmutable`` or ``TraceBlockFromFuture``
    result and forges nothing in the slot (``exitEarly``).

    Haskell: ``getBlockContext`` (Forge.hs:166-182).
    """
    return mk_current_block_context(current_slot, current_chain(chain_db))


#: The eras in ``CardanoEras`` order whose trigger fields ``CardanoHardForkTriggers`` has.
_TRIGGER_ERAS = (
    ("shelley", CardanoEra.SHELLEY),
    ("allegra", CardanoEra.ALLEGRA),
    ("mary", CardanoEra.MARY),
    ("alonzo", CardanoEra.ALONZO),
    ("babbage", CardanoEra.BABBAGE),
    ("conway", CardanoEra.CONWAY),
)


def forge_era(chain_db: Any, params: Any, slot: int, epoch_length: int) -> CardanoEra | None:
    """The era of the block forged in ``slot``: interim, NOT Haskell's shape.

    Haskell forges in the era of the ledger state at ``bcPrevPoint`` ticked to
    the slot (``hardForkForgeBlock`` reads it from the ``TickedHardForkLedgerState``,
    HardFork/Combinator/Forging.hs:313-326); m7.8.15's forge port does exactly
    that. This loop holds no ticked ledger state, so it reads:

    * the era tag of the newest fragment entry (``header_cbor = [era, tag24]``):
      eras change only at epoch boundaries and the loop forges only in its
      tip's epoch (the FORGE-6 epoch gates), so the tip's era is the slot's;
    * with no tagged entry (an empty chain), the era at genesis: every era
      whose ``CardanoHardForkTriggers`` entry is ``AtEpoch 0`` is entered at
      the start (``TestXHardForkAtEpoch 0``, the devnet configuration). The
      result is that era if the walk reached Conway or the slot is in epoch 0
      of a Shelley-based era; otherwise ``None`` (the era needs the hard fork
      history, m7.8.15) and the caller forges nothing.

    A Byron era is ``None`` too: Byron forging is DEFER-LOW (the Cardano
    forging has no Byron record, ``OptSkip``).
    """
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        CardanoTriggerHardForkAtEpoch,
    )

    era: CardanoEra | None = None
    if chain_db is not None:
        entries, _index = chain_db.fragment_tvar.value
        for entry in reversed(entries):
            hdr = entry.header_cbor
            if isinstance(hdr, list) and hdr:
                era = CardanoEra(int(hdr[0]))
                break
    if era is None:
        triggers = params.cardano_hard_fork_triggers
        era = CardanoEra.BYRON
        for name, nxt in _TRIGGER_ERAS:
            if getattr(triggers, name) != CardanoTriggerHardForkAtEpoch(0):
                break
            era = nxt
        if era is not CardanoEra.CONWAY and not (
            era is not CardanoEra.BYRON and slot < epoch_length
        ):
            return None
    return None if era is CardanoEra.BYRON else era


def leader_sigma(ledger_view: PraosLedgerView, pool_id: bytes) -> Fraction:
    """The pool's relative stake in the view: ``maybe 0 individualPoolStake``.

    What ``meetsLeaderThreshold`` compares against (Praos.hs:558-561), an exact
    ``Rational``; for logs and checks only.
    """
    entry = ledger_view.plv_pool_distr.un_pool_distr.get(pool_id)
    return entry.individual_pool_stake if entry is not None else Fraction(0)


def forge_loop(
    config: NodeConfig,
    slot_config: Any,
    shutdown_event: threading.Event,
    block_received_event: threading.Event,
    chain_db: Any = None,
    node_kernel: Any = None,
    mempool: Any = None,
    peer_tip_tvar: Any = None,
) -> None:
    """Slot-by-slot leadership check and block forging.

    Runs as a regular OS thread function (NOT async). Wakes on either
    the next slot boundary or when a new block arrives from a peer.

    The start-up is ``blockForgingShelleyBased`` (ouroboros-consensus-cardano
    Cardano/Node.hs:1009-1040): ``hotKey <- instantiatePraosCredentials
    maxKESEvo`` and the Praos ``BlockForging`` of ``praosSharedBlockForging``
    (Shelley/Node/Praos.hs:59-92). Each slot runs ``forge`` (ouroboros-
    consensus-diffusion NodeKernel/Forge.hs:72-149) in its trace order:
    ``TraceStartLeadershipCheck``, ``getBlockContext``, ``TraceBlockContext``,
    ``getLedgerView`` (``TraceNoLedgerView`` / ``TraceLedgerView``),
    ``getIsLeaderProof`` (:func:`vibe.cardano.node.forge.get_is_leader_proof`),
    ``forgeBlock``, ``TraceForgedBlock`` and ``addBlockToChainDB``
    (``TraceAdoptedBlock`` / ``TraceDidntAdoptBlock``). An expired KES key is
    traced (``TraceForgeStateUpdateError``) and the loop keeps running, as
    Haskell's does. ``finalize`` runs once when the thread ends
    (``forkLinkedWatcherAllocate ... finalize``, NodeKernel.hs:539-570).

    The ledger view is ``NodeKernel.ledger_view(slot)``, forecast from the one
    ``ExtLedgerState`` the kernel holds (M7.3.11b); the leader check reads its
    pool's sigma from that view's ``plvPoolDistr`` and from nothing else. When that
    pool distribution is not the held state's (``NodeKernel.leader_stake_unproven``,
    M7.3.16c: the legacy copy is never provably ``nesPd``) the slot is not ours: a
    deliberate, liveness-only divergence until C2.

    Interim until the full port (M7.8.15, VNODE-579): no forker at
    ``bcPrevPoint`` (FORGE-1), so no ``TraceNoLedgerState``/``TraceLedgerState``
    and the ticked chain-dependent state's epoch nonce is the interim view of
    :mod:`vibe.cardano.node.forge`; FORGE-6 gates 1, 3 and 4; no mempool
    (MEMP-5); the forged block is adopted unvalidated (FORGE-4).
    """
    if config.pool_keys is None:
        return

    from vibe.cardano.consensus.forecast import OutsideForecastRange
    from vibe.cardano.consensus.ledger.extended import TopLevelConfig
    from vibe.cardano.consensus.protocol.praos import PraosConfig, PraosParams
    from vibe.cardano.consensus.protocol.praos_common import (
        PraosCanBeLeader,
        PraosCredentialsUnsound,
        instantiate_praos_credentials,
    )
    from vibe.cardano.consensus.shelley.node_praos import praos_block_forging
    from vibe.cardano.consensus.slot_arithmetic import (
        slot_to_wall_clock,
        wall_clock_to_slot,
    )
    from vibe.cardano.forge import block as forge_block_module
    from vibe.cardano.forge.api import ForgeBlockArgs
    from vibe.cardano.forge.trace import (
        TraceAdoptedBlock,
        TraceBlockContext,
        TraceDidntAdoptBlock,
        TraceForgedBlock,
        TraceLedgerView,
        TraceNoLedgerView,
        TraceStartLeadershipCheck,
        trace_forge_event,
    )
    from vibe.cardano.ledger.core.base_types import (
        NEUTRAL_NONCE,
        Nonce,
        PositiveUnitInterval,
        mk_active_slot_coeff,
    )
    from vibe.cardano.ledger.core.keys import VKey
    from vibe.cardano.network.block import ORIGIN
    from vibe.cardano.node.protocol.shelley import ShelleyLeaderCredentials
    from vibe.cardano.serialization import legacy_cbor

    from .forge import (
        FAIL_CLOSED_LEADER_PROTOCOL,
        INTERIM_PRAOS_LEADER_PROTOCOL,
        InterimTickedLeaderView,
        get_is_leader_proof,
    )

    pool_keys = config.pool_keys

    # The epoch nonce comes only from the kernel's chain-dependent state, and the
    # ledger view (the stake) only from the kernel's ledger state; there is no
    # stand-in value to forge with.
    if node_kernel is None:
        raise ValueError(
            "forge_loop needs the node kernel: it holds the epoch nonce and the ledger view"
        )
    epoch_nonce = node_kernel.epoch_nonce.value

    # praosLeaderF: the genesis activeSlotsCoeff as a PositiveUnitInterval
    # (mkActiveSlotCoeff, BaseTypes.hs:742-756). Interim: the config holds a
    # float, read back through its shortest decimal form (0.05 -> 1/20); plan
    # module 3.7 reads the genesis value exactly.
    f_bounded = PositiveUnitInterval.bound_rational(Fraction(str(config.active_slot_coeff)))
    if f_bounded is None:
        raise ValueError(f"activeSlotsCoeff {config.active_slot_coeff} is not in (0, 1]")
    leader_f = mk_active_slot_coeff(f_bounded)

    # The Praos consensus config the forge reads: praosCheckCanForge reads
    # praosSlotsPerKESPeriod, the interim checkIsLeader praosLeaderF
    # (Cardano/Node.hs:627-641). The rest is not read on this path.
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
        # m7.8.8a) in the era of the ticked ledger state, as the hard fork
        # dispatch forges (hardForkForgeBlock, HardFork/Combinator/Forging.hs:
        # 313-326), through the interim adapter block.forge_block: it signs
        # through the HotKey that updateForgeState evolved. The ticked ledger
        # state's tip is bcPrevPoint (Shelley/Ledger/Forge.hs:81-86). The header's
        # protocol version is the block config's shelleyProtocolVersion, the
        # node's cardanoProtocolVersion (Cardano/Node.hs:627-641); the loop has
        # checked that the config has CardanoProtocolParams.
        params = config.cardano_protocol_params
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

    blocks_forged = 0
    last_checked_slot = -1  # Track last slot we checked to avoid duplicates
    fail_closed_epoch: int | None = None  # the epoch of the last forge.FailClosed warning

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
        if peer_tip_tvar is not None and chain_db is not None:
            logger.info("Forge loop waiting for initial peer sync...")
            while not shutdown_event.is_set():
                peer_bn = peer_tip_tvar.value
                our_tip = chain_db.tip_tvar.value
                our_bn = our_tip.block_number if our_tip is not None else 0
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

        # TraceNoLedgerView bound: Shelley's ledgerViewForecastAt forecasts only
        # slots below maxFor = swindow + succWithOrigin(tip slot)
        # (ouroboros-consensus-cardano src/shelley/Ouroboros/Consensus/Shelley/
        # Ledger/SupportsProtocol.hs:76-77 at 88ae3dbc), with swindow =
        # ceiling(3k / f) (computeStabilityWindow,
        # cardano-ledger Shelley/StabilityWindow.hs:18-21).
        stability_window = math.ceil(
            3 * config.security_param / Fraction(str(config.active_slot_coeff))
        )

        # ---------------------------------------------------------------
        # Main forge loop — runs until shutdown
        # ---------------------------------------------------------------

        while not shutdown_event.is_set():
            # Wait for next slot OR new block arrival (whichever first).
            # This is the key difference from the async version: we wake
            # immediately when a block arrives, eliminating one-slot lag.
            next_slot = wall_clock_to_slot(datetime.now(UTC), slot_config) + 1
            next_slot_time = slot_to_wall_clock(next_slot, slot_config)
            timeout = max(0.0, (next_slot_time - datetime.now(UTC)).total_seconds())

            block_received_event.wait(timeout=timeout)
            block_received_event.clear()

            if shutdown_event.is_set():
                return

            slot = wall_clock_to_slot(datetime.now(UTC), slot_config)

            # Skip if we already checked this slot — prevents forging
            # duplicate blocks when block_received_event wakes us mid-slot.
            # Haskell's forge loop only checks each slot once.
            if slot <= last_checked_slot:
                continue
            last_checked_slot = slot

            trace(TraceStartLeadershipCheck(slot))

            # getBlockContext (Forge.hs:81, 166-182): which block to build on. A
            # tip in this slot gives a sibling of it; an immutable slot or a tip
            # from the future traces and forges nothing (exitEarly).
            block_context = get_block_context(chain_db, slot)
            if not isinstance(block_context, BlockContext):
                trace(block_context)
                continue
            prev_point = block_context.bc_prev_point
            trace(TraceBlockContext(slot, block_context.bc_block_no, prev_point))

            # --- Read shared state via TVar.value (no STM overhead) ---
            # These are read-only, non-transactional reads. The chain
            # selection thread serializes all writes, so the values are
            # always internally consistent. Direct .value reads avoid
            # the 7 lock acquisitions of a full STM transaction.
            tip_snap = chain_db.tip_tvar.value if chain_db is not None else None
            # getLedgerView (Forge.hs:327-356): the ledger view is forecast from
            # the ledger state at bcPrevPoint (the forker, Forge.hs:91-100),
            # whose tip slot is bcPrevPoint's; outside the range it traces
            # TraceNoLedgerView with the OutsideForecastRange and exits early.
            at = prev_point.slot if isinstance(prev_point, Point) else ORIGIN
            max_for = stability_window + (
                prev_point.slot + 1 if isinstance(prev_point, Point) else 0
            )
            if slot >= max_for:
                trace(TraceNoLedgerView(slot, OutsideForecastRange(at, max_for, slot)))
                continue
            # The view itself (Forge.hs:97, 325-352): forecast from the one ledger
            # state the kernel holds (M7.3.11b), whose plvPoolDistr is the ledger's
            # nesPd. No view (NoHeldLedgerView is vibe's interim exit, decision
            # D-I2): TraceNoLedgerView, forge nothing (exitEarly).
            try:
                ledger_view = node_kernel.ledger_view(slot)
            except (OutsideForecastRange, NoHeldLedgerView) as err:
                trace(TraceNoLedgerView(slot, err))
                continue
            trace(TraceLedgerView(slot))
            # NOT in Haskell (M7.3.16c, deliberate, Elder's decision of 2026-12-26):
            # the forge fails closed. Haskell's checkIsLeader reads nesPd from the
            # ledger state at bcPrevPoint; vibe's view comes from the legacy stake
            # copy from the second epoch after the held state, which is never
            # provably nesPd, so such a slot is treated as not ours: checkShouldForge runs
            # with a checkIsLeader that says Nothing (updateForgeState still evolves
            # the KES key; the slot traces TraceNodeNotLeader). So vibe never forges
            # a block Haskell rejects for VRFLeaderValueTooBig; it only forges in
            # fewer slots. One warning per epoch names the reason. Deleted at C2
            # with the genesis seed (docs/specs/gaps/consensus.md, "the forge fails
            # closed when its leader-check stake is not the ledger's").
            leader_protocol = INTERIM_PRAOS_LEADER_PROTOCOL
            unproven = node_kernel.leader_stake_unproven(slot)
            if unproven is not None:
                leader_protocol = FAIL_CLOSED_LEADER_PROTOCOL
                if unproven.epoch != fail_closed_epoch:
                    fail_closed_epoch = unproven.epoch
                    logger.warning(
                        "Forge fails closed from slot %d (epoch %d): %s",
                        slot,
                        unproven.epoch,
                        unproven.reason,
                        extra={
                            "event": "forge.FailClosed",
                            "slot": slot,
                            "epoch": unproven.epoch,
                            "reason": unproven.reason,
                        },
                    )
            if tip_snap is not None:
                # NOT in Haskell (FORGE-6 gates 3 and 4, kept on purpose): Haskell
                # ticks the chain-dependent state across the boundary. This loop
                # does not (its nonce is the tip epoch's), so forging past the
                # boundary could make an invalid block. M7.8.15's forge port (VNODE-579) deletes this.
                # Epoch boundary guard: if the forge slot is in a newer epoch
                # than the tip AND the nonce hasn't been updated yet, the
                # epoch boundary block is still queued. Skip this slot.
                # But if tip_epoch matches forge_epoch (nonce was updated
                # by a block in this epoch), proceed — don't lose the slot.
                tip_epoch = tip_snap.slot // config.epoch_length
                forge_epoch = slot // config.epoch_length
                if forge_epoch > tip_epoch + 1:
                    # More than 1 epoch behind — definitely stale
                    logger.debug(
                        "Forge.Loop.EpochBoundarySkip: slot=%d forge_epoch=%d tip_epoch=%d",
                        slot,
                        forge_epoch,
                        tip_epoch,
                    )
                    continue
                if forge_epoch == tip_epoch + 1:
                    # Exactly 1 epoch ahead — the boundary block may not
                    # have been processed yet. Only skip if no block from
                    # the new epoch exists on our chain (tip is still in
                    # the old epoch).
                    logger.debug(
                        "Forge.Loop.EpochBoundaryWait: slot=%d forge_epoch=%d tip_epoch=%d",
                        slot,
                        forge_epoch,
                        tip_epoch,
                    )
                    continue

            # Prefer the full PraosState TVar so the forge loop can pick the
            # nonce across an epoch boundary (below). Falling back to the bytes
            # TVar preserves behavior for callers that don't wire praos_state_tvar.
            epoch_nonce = chain_db.praos_nonce_tvar.value if chain_db is not None else epoch_nonce
            if chain_db is not None:
                praos_state_snap = getattr(chain_db, "praos_state_tvar", None)
                if praos_state_snap is not None:
                    ps = praos_state_snap.value
                    if ps is not None:
                        forge_epoch_for_nonce = slot // ps.epoch_length
                        if forge_epoch_for_nonce > ps.current_epoch:
                            # FORGE-2: unreachable while gates 3 and 4 hold
                            # and the published state is in the tip's epoch.
                            # The slot is in a later epoch than the published
                            # state. tickChainDepState on a new epoch
                            # (Praos.hs:447-462 at 88ae3dbc) sets
                            # praosStateEpochNonce = praosStateCandidateNonce
                            # ⭒ praosStateLastEpochBlockNonce, once however
                            # many epochs it crosses; tick_praos_state is that
                            # rule, and raises on a nonce that is not 32 bytes.
                            # Still interim: the state is the published one,
                            # not the ChainDepState at bcPrevPoint (M7.8.15).
                            epoch_nonce = tick_praos_state(ps, forge_epoch_for_nonce).epoch_nonce
                        else:
                            epoch_nonce = ps.epoch_nonce

            # The ticked chain-dependent state (getTickedChainDepState,
            # Forge.hs:358-375): TickedPraosState carries the slot's ledger view
            # (tickChainDepState, Praos.hs:442-450), the one read above; checkIsLeader
            # reads our pool's sigma from its plvPoolDistr (Praos.hs:408-430,
            # 541-561). Interim until M7.8.15: the epoch nonce comes from the nonce
            # TVars (raw bytes; empty bytes are NeutralNonce), not from ticking the
            # ChainDepState at bcPrevPoint.
            ticked = InterimTickedLeaderView(
                epoch_nonce=Nonce(epoch_nonce) if epoch_nonce else NEUTRAL_NONCE,
                ledger_view=ledger_view,
            )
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
                protocol=leader_protocol,
            )
            if is_leader is None:
                continue

            # No peer-tip check: Haskell's forge never reads a peer's tip; a block
            # forged on a shorter chain simply loses chain selection. FORGE-6
            # gate 5 (skip when an unvalidated peer tip was ahead) is deleted.

            try:
                # forgeShelleyBlock's inputs (m7.8.8a): the block config comes from
                # the node's CardanoProtocolParams, and the era is the ledger's
                # (interim: forge_era). No CardanoProtocolParams (a config built by
                # hand) raises here, logged below: nothing is forged.
                params = config.cardano_protocol_params
                if params is None:
                    raise ValueError("no CardanoProtocolParams: the forge has no block config")
                era = forge_era(chain_db, params, slot, config.epoch_length)
                if era is None:
                    logger.warning(
                        "Forge.Loop.NoForgeEra: slot=%d: the era at the slot is not known "
                        "without the hard fork history (m7.8.15), or is Byron",
                        slot,
                    )
                    continue
                # forgeBlock blockForging fbArgs (Forge.hs:119-140). The ticked
                # ledger state is interim (no forker, FORGE-1): only its tip,
                # bcPrevPoint, and its era. No mempool snapshot yet (MEMP-5).
                forged = block_forging.forge_block(
                    ForgeBlockArgs(
                        fb_config=top_level_config,
                        fb_current_block_no=block_context.bc_block_no,
                        fb_current_slot_no=slot,
                        fb_current_ticked_ledger_state=_InterimTickedLedgerState(prev_point, era),
                        fb_txs=(),
                        fb_is_leader=is_leader,
                    )
                )
                trace(TraceForgedBlock(slot, prev_point, forged))

                blocks_forged += 1
                forged_predecessor = (
                    prev_point.hash if isinstance(prev_point, Point) else _GENESIS_PREDECESSOR
                )

                # --- Store forged block (addBlockToChainDB, Forge.hs:288-323) ---
                if chain_db is not None:
                    result = chain_db.add_block_inline(
                        slot=forged.block.slot,
                        block_hash=forged.block.block_hash,
                        predecessor_hash=forged_predecessor,
                        block_number=forged.block.block_number,
                        cbor_bytes=forged.cbor,
                        header_cbor=[
                            int(forged.era),
                            legacy_cbor.CBORTag(24, forged.block.header_cbor),
                        ],
                        vrf_output=is_leader.praos_is_leader_vrf_res.output,
                    )

                    if not result.adopted:
                        trace(TraceDidntAdoptBlock(slot, forged))
                        continue

                    # VNODE-416 Phase 2B: marshal post-adoption ledger /
                    # opcert / journal bookkeeping onto the receive-thread
                    # asyncio loop where ``apply_adopted_block`` runs for
                    # peer blocks.  The forge thread blocks on a
                    # threading.Event until the deferred apply finishes so
                    # the next slot's leader check sees the post-apply
                    # snapshot.  Without this, _cred_stakes / _opcert_counters
                    # / _stake_journal would silently miss our own blocks.
                    receive_loop = getattr(node_kernel, "_receive_loop", None)
                    if receive_loop is not None:
                        apply_done = threading.Event()
                        apply_error: list[BaseException] = []

                        def _schedule_apply(
                            loop=receive_loop,
                            forged_hash=forged.block.block_hash,
                            forged_slot=forged.block.slot,
                            forged_cbor=forged.cbor,
                            epoch_length=config.epoch_length,
                            rollback_depth=result.rollback_depth,
                        ) -> None:
                            from vibe.cardano.serialization import legacy_cbor

                            async def _deferred_apply() -> None:
                                from .ledger_updater import (
                                    SharedEpochCursor,
                                    apply_adopted_block,
                                )

                                # Decode our own block body once.  Re-decoding
                                # here mirrors the peer path and keeps the
                                # apply helper signature-stable.
                                try:
                                    decoded_self = legacy_cbor.loads(forged_cbor)
                                    if (
                                        isinstance(decoded_self, list)
                                        and len(decoded_self) >= 2
                                        and isinstance(decoded_self[0], int)
                                    ):
                                        body_arr = decoded_self[1]
                                    elif hasattr(decoded_self, "tag"):
                                        body_arr = decoded_self.value
                                    else:
                                        body_arr = None
                                except Exception:
                                    body_arr = None

                                # The forge thread does not maintain a
                                # SharedEpochCursor of its own; reuse the
                                # receive thread's cursor so a forged block
                                # crossing an epoch boundary does not
                                # double-fire the rotation.  Fall back to a
                                # fresh cursor if unavailable.
                                cursor = getattr(
                                    node_kernel,
                                    "_forge_epoch_cursor",
                                    None,
                                )
                                if cursor is None:
                                    cursor = SharedEpochCursor()
                                    node_kernel._forge_epoch_cursor = cursor

                                await apply_adopted_block(
                                    node_kernel=node_kernel,
                                    ledger_db=(
                                        chain_db.ledger_db if chain_db is not None else None
                                    ),
                                    block_body=body_arr,
                                    slot=forged_slot,
                                    epoch_cursor=cursor,
                                    epoch_length=epoch_length,
                                    body=None,
                                    track_certs=True,
                                    near_tip=True,
                                    # Adopting a sibling forged in the tip's slot
                                    # (the EQ branch of mkCurrentBlockContext) is
                                    # a fork switch: unwind the rolled-back tip
                                    # first, as ChainSel's validateCandidate /
                                    # switchTo roll the LedgerDB back by
                                    # getRollback chainDiff (ChainDB/Impl/
                                    # ChainSel.hs:903-958, 1303-1309) and as the
                                    # peer path does with result.rollback_depth.
                                    rollback_depth=rollback_depth,
                                    path_label="forge_self",
                                    require_block_on_chain_hash=forged_hash,
                                )

                            async def _runner() -> None:
                                try:
                                    await _deferred_apply()
                                except BaseException as exc:  # noqa: BLE001
                                    apply_error.append(exc)
                                finally:
                                    apply_done.set()

                            asyncio.ensure_future(_runner(), loop=loop)

                        receive_loop.call_soon_threadsafe(_schedule_apply)
                        # Block the forge thread until the deferred apply
                        # finishes.  Bound the wait so a stuck receive loop
                        # cannot wedge forging entirely.
                        if not apply_done.wait(timeout=5.0):
                            logger.warning(
                                "Self-forged apply at slot %d did not complete "
                                "within 5s; continuing without barrier",
                                forged.block.slot,
                            )
                        elif apply_error:
                            logger.error(
                                "Self-forged apply at slot %d raised: %s",
                                forged.block.slot,
                                apply_error[0],
                            )

                    trace(TraceAdoptedBlock(slot, forged, ()))
            except Exception as exc:
                # Haskell stores the forged block through addBlockAsync, and a
                # failed ChainDB runner ends the node through its link
                # (NodeKernel/Forge.hs:279-300; Storage/ChainDB/Impl/
                # Background.hs:684-719). vibe stores it on this thread
                # (add_block_inline), a linked thread, so a storage failure is
                # let out here with the same result. Other errors are logged, as
                # before.
                if is_storage_failure(exc):
                    raise
                logger.error("Failed to forge block at slot %d: %s", slot, exc)
    finally:
        # forkLinkedWatcherAllocate ... finalize (NodeKernel.hs:539-570).
        block_forging.finalize()
