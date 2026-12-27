"""Ouroboros.Consensus.Block.Forging -- the block-forging interface, and the forge's block context.

Contract module (M7 rework plan §2.2, S8b row). It holds:

* the ``BlockForging`` record and its result types
  (``Ouroboros.Consensus.Block.Forging``): implemented for the Praos eras by
  m7.8.8a (``praosSharedBlockForging`` in :mod:`vibe.cardano.forge.block`, the
  hard fork record in
  :mod:`vibe.cardano.consensus.hardfork.combinator.forging`) and driven once
  per slot by the forge (m7.8.15);
* ``BlockContext`` and ``mkCurrentBlockContext``
  (``Ouroboros.Consensus.NodeKernel.Forge``), implemented by m7.8.5a in
  :mod:`vibe.cardano.forge.block_context`;
* the ``forgeShelleyBlock`` entry point
  (``Ouroboros.Consensus.Shelley.Ledger.Forge``), implemented by m7.8.8a.

Haskell sources (ouroboros-consensus 5.5.0.0, cardano-node 11.2.4):

* ``Forging.hs`` = vendor/ouroboros-consensus/ouroboros-consensus/src/
  ouroboros-consensus/Ouroboros/Consensus/Block/Forging.hs;
* ``Forge.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
  ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel/Forge.hs;
* ``Tracers.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
  ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/Tracers.hs;
* ``Shelley/Ledger/Forge.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/
  src/shelley/Ouroboros/Consensus/Shelley/Ledger/Forge.hs.

**Type parameters.** The type families ``CannotForge blk``,
``ForgeStateInfo blk`` and ``ForgeStateUpdateError blk``, and the protocol's
``CanBeLeader``, ``IsLeader`` and ``Ticked (ChainDepState p)`` are PEP 695
type parameters. For Praos they are m7.3.0a's types
(``vibe.cardano.consensus.protocol.praos``: ``PraosCanBeLeader``,
``PraosIsLeader``, ``TickedPraosState``; ``hotkey``: ``KESInfo``,
``KESEvolutionError``). ``Point``, ``Header``, ``AnchoredFragment``,
``TopLevelConfig``, the ticked ledger state and the block are other
contracts' types and are ``Any`` here until those contracts merge.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

__haskell_api__ = "Ouroboros.Consensus.Block.Forging"

__all__ = [
    "BlockContext",
    "BlockForging",
    "CannotForge",
    "ForgeBlockArgs",
    "ForgeStateUpdateError",
    "ForgeStateUpdateFailed",
    "ForgeStateUpdateInfo",
    "ForgeStateUpdateSuppressed",
    "ForgeStateUpdated",
    "MkBlockForging",
    "NotLeader",
    "ShouldForge",
    "ShouldForgeOutcome",
    "TraceBlockFromFuture",
    "TraceSlotIsImmutable",
    "UpdateFailed",
    "UpdateInfo",
    "Updated",
    "block_context_from_prev_header",
    "check_should_forge",
    "forge_shelley_block",
    "forge_state_update_info_from_update_info",
    "mk_current_block_context",
]


# ---------------------------------------------------------------------------
# Forge state updates
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ForgeStateUpdated[ForgeStateInfo]:
    """``updateForgeState`` succeeded (the state may be unchanged); ``info`` is traced.

    For Praos ``info`` is the HotKey's ``KESInfo``.

    Haskell: constructor ``ForgeStateUpdated (ForgeStateInfo blk)`` (Forging.hs:58-60).
    """

    info: ForgeStateInfo


@dataclass(frozen=True, slots=True)
class ForgeStateUpdateFailed[ForgeStateUpdateErrorT]:
    """``updateForgeState`` failed (e.g. the KES key could not be evolved).

    The node keeps running and does not forge in this slot.

    Haskell: constructor ``ForgeStateUpdateFailed (ForgeStateUpdateError blk)`` (Forging.hs:61).
    """

    error: ForgeStateUpdateErrorT


@dataclass(frozen=True, slots=True)
class ForgeStateUpdateSuppressed:
    """Forging was suppressed for an artificial reason (tests); never in production.

    Haskell: constructor ``ForgeStateUpdateSuppressed`` (Forging.hs:62-65).
    """


#: ``data ForgeStateUpdateInfo blk`` (Forging.hs:55-65).
type ForgeStateUpdateInfo = (
    ForgeStateUpdated[Any] | ForgeStateUpdateFailed[Any] | ForgeStateUpdateSuppressed
)


@dataclass(frozen=True, slots=True)
class Updated[U]:
    """``Updated updated``: the update succeeded (it may have changed nothing).

    Haskell: ``data UpdateInfo updated failed`` (Forging.hs:215-220).
    """

    updated: U


@dataclass(frozen=True, slots=True)
class UpdateFailed[F]:
    """``UpdateFailed failed`` (Forging.hs:219)."""

    failed: F


#: ``data UpdateInfo updated failed = Updated updated | UpdateFailed failed`` (Forging.hs:216-220).
type UpdateInfo = Updated[Any] | UpdateFailed[Any]


def forge_state_update_info_from_update_info(info: UpdateInfo) -> ForgeStateUpdateInfo:
    """``forgeStateUpdateInfoFromUpdateInfo``: embed ``UpdateInfo`` (Forging.hs:222-228)."""
    if isinstance(info, Updated):
        return ForgeStateUpdated(info.updated)
    return ForgeStateUpdateFailed(info.failed)


# ---------------------------------------------------------------------------
# ShouldForge
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ForgeStateUpdateError[E]:
    """Updating the forge state failed, so the leadership check was skipped.

    Haskell: constructor ``ForgeStateUpdateError (ForgeStateUpdateError blk)`` (Forging.hs:145-150).
    """

    error: E


@dataclass(frozen=True, slots=True)
class CannotForge[C]:
    """Leader in this slot, but cannot forge (e.g. the KES key is not valid in this slot).

    Haskell: constructor ``CannotForge (CannotForge blk)`` (Forging.hs:151-157).
    """

    reason: C


@dataclass(frozen=True, slots=True)
class NotLeader:
    """Not the leader in this slot (Forging.hs:158-159)."""


@dataclass(frozen=True, slots=True)
class ShouldForge[IsLeader]:
    """Leader in this slot and able to forge; ``is_leader`` is the proof (VRF output).

    Haskell: constructor ``ShouldForge (IsLeader (BlockProtocol blk))`` (Forging.hs:160-161).
    """

    is_leader: IsLeader


#: ``data ShouldForge blk`` (Forging.hs:144-161). Python cannot reuse the
#: constructor name ``ShouldForge`` for the sum type, so the type is
#: ``ShouldForgeOutcome``.
type ShouldForgeOutcome = (
    ForgeStateUpdateError[Any] | CannotForge[Any] | NotLeader | ShouldForge[Any]
)


# ---------------------------------------------------------------------------
# ForgeBlockArgs, BlockForging
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ForgeBlockArgs[TopLevelConfig, TickedLedgerState, ValidatedGenTx, IsLeader]:
    """The arguments of ``forge_block``.

    * ``fb_txs``: the mempool prefix that fits a valid block; consistent with
      ``fb_current_ticked_ledger_state`` and with each other, in order. All
      of them go into the block.
    * ``fb_current_ticked_ledger_state``: the ledger ticked to
      ``fb_current_slot_no`` (no tables, ``EmptyMK``).

    The Peras field ``fbPerasCert`` (Forging.hs:242) is NEW (plan §7.2) and
    absent; the Haskell forge always sets it to ``Nothing`` (Forge.hs:126).

    Precondition: ``BlockForging.check_can_forge`` returned ``None``.

    Haskell: ``data ForgeBlockArgs blk`` (Forging.hs:234-267).
    """

    fb_config: TopLevelConfig
    fb_current_block_no: int
    fb_current_slot_no: int
    fb_current_ticked_ledger_state: TickedLedgerState
    fb_txs: tuple[ValidatedGenTx, ...]
    fb_is_leader: IsLeader


class BlockForging[
    TopLevelConfig,
    CanBeLeader,
    TickedChainDepState,
    IsLeader,
    ForgeStateInfo,
    CannotForgeT,
    Blk,
](Protocol):
    """Stateful wrapper around block production, one per set of credentials.

    Do not capture the consensus or ledger config in an implementation:
    under the HFC it may hold the wrong ``EpochInfo``; use the config passed in.

    Haskell: ``data BlockForging m blk`` (Forging.hs:81-134). Members follow
    the record's field order.
    """

    @property
    def forge_label(self) -> str:
        """``forgeLabel``: identifies this record in traces (Forging.hs:87-91)."""
        ...

    @property
    def can_be_leader(self) -> CanBeLeader:
        """``canBeLeader``: proof that the node can be a leader (Forging.hs:92-97).

        For Praos: the opcert, cold verification key and VRF signing key.
        """
        ...

    def update_forge_state(
        self, cfg: TopLevelConfig, slot: int, ticked_chain_dep_state: TickedChainDepState
    ) -> ForgeStateUpdateInfo:
        """``updateForgeState``: called each slot before ``check_can_forge``.

        For Praos this evolves the HotKey to the slot's KES period.

        Haskell: Forging.hs:98-111.
        """
        ...

    def check_can_forge(
        self,
        cfg: TopLevelConfig,
        slot: int,
        ticked_chain_dep_state: TickedChainDepState,
        is_leader: IsLeader,
        forge_state_info: ForgeStateInfo,
    ) -> CannotForgeT | None:
        """``checkCanForge``: after a successful leader check, whether we can forge.

        ``None`` is ``Right ()``; otherwise the ``CannotForge`` reason.

        Haskell: Forging.hs:112-124.
        """
        ...

    def forge_block(self, args: ForgeBlockArgs) -> Blk:
        """``forgeBlock``: forge a block (Forging.hs:125-126)."""
        ...

    def finalize(self) -> None:
        """``finalize``: release unmanaged resources (securely forget KES keys).

        Run once when the forging thread ends, cleanly or by exception.

        Haskell: Forging.hs:127-133.
        """
        ...


@dataclass(frozen=True, slots=True)
class MkBlockForging:
    """An action that allocates a ``BlockForging`` (and e.g. its KES HotKey).

    Whoever runs it must call ``finalize`` on the result when done.

    Haskell: ``newtype MkBlockForging m blk = MkBlockForging { mkBlockForging :: m (BlockForging m blk) }``
    (Forging.hs:136-142).
    """

    mk_block_forging: Callable[[], BlockForging]


def check_should_forge(
    block_forging: BlockForging,
    forge_state_info_tracer: Callable[[Any], None],
    cfg: Any,
    slot: int,
    ticked_chain_dep_state: Any,
    *,
    protocol: Any,
) -> ShouldForgeOutcome:
    """``checkShouldForge``: update the forge state, check leadership, check we can forge.

    The leadership check is the consensus protocol's ``checkIsLeader``
    (m7.3.0a ``consensus.protocol``), never the ``BlockForging`` record's:
    ``protocol`` is the ``ConsensusProtocol`` instance as an object, and
    ``cfg.protocol`` is ``configConsensus cfg``.

    Haskell: Forging.hs:163-209. Implemented by m7.8.15a in
    :mod:`vibe.cardano.forge.forging`, imported here lazily (contract-layering rule).
    """
    from vibe.cardano.forge.forging import check_should_forge as impl

    return impl(
        block_forging,
        forge_state_info_tracer,
        cfg,
        slot,
        ticked_chain_dep_state,
        protocol=protocol,
    )


# ---------------------------------------------------------------------------
# Block context (NodeKernel.Forge)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BlockContext:
    """Which block the forged block connects to.

    ``bc_prev_point`` is the point of the predecessor (``Point blk``, m7.7.0):
    the chain tip, or the tip's predecessor when the tip is already in the
    current slot.

    Haskell: ``data BlockContext blk = BlockContext { bcBlockNo, bcPrevPoint }``
    (Forge.hs:151-160).
    """

    bc_block_no: int
    bc_prev_point: Any


@dataclass(frozen=True, slots=True)
class TraceSlotIsImmutable:
    """Leadership check failed: the ImmutableDB tip is at or after the current slot.

    Haskell: ``TraceForgeEvent`` constructor ``TraceSlotIsImmutable SlotNo (Point blk) BlockNo``
    (Tracers.hs:296-313). The other ``TraceForgeEvent`` constructors, and the
    texts of all of them, are in :mod:`vibe.cardano.forge.trace` (m7.8.15a).
    """

    current_slot: int
    immutable_tip_point: Any
    immutable_tip_block_no: int


@dataclass(frozen=True, slots=True)
class TraceBlockFromFuture:
    """Leadership check failed: the chain tip is in a slot after the current slot.

    Haskell: ``TraceForgeEvent`` constructor ``TraceBlockFromFuture SlotNo SlotNo``
    (Tracers.hs:314-323).
    """

    current_slot: int
    tip_slot: int


def block_context_from_prev_header(header: Any) -> BlockContext:
    """``blockContextFromPrevHeader``: ``BlockContext (succ (blockNo hdr)) (headerPoint hdr)``.

    Haskell: Forge.hs:184-191. Implemented in :mod:`vibe.cardano.forge.block_context`
    (m7.8.5a), imported here lazily (contract-layering rule).
    """
    from vibe.cardano.forge.block_context import block_context_from_prev_header as impl

    return impl(header)


def mk_current_block_context(
    current_slot: int, chain: Any, *, blk: Any = None
) -> BlockContext | TraceSlotIsImmutable | TraceBlockFromFuture:
    """``mkCurrentBlockContext``: the block context for forging in ``current_slot``.

    ``chain`` is the ChainDB's current ``AnchoredFragment (Header blk)``,
    anchored at the ImmutableDB tip. Cases (Forge.hs:212-261): empty at
    genesis gives the first block number on genesis; empty at an anchor
    before the slot builds on the anchor, otherwise ``TraceSlotIsImmutable``;
    a tip before the slot builds on the tip; a tip after it is
    ``TraceBlockFromFuture``; a tip in the same slot gives a sibling (same
    block number, same predecessor) unless the tip is an EBB.

    ``blk`` stands for ``Proxy @blk`` (its ``expected_first_block_no()``);
    ``None`` means the Cardano hard fork block.

    Haskell: Forge.hs:193-261. Implemented in :mod:`vibe.cardano.forge.block_context`
    (m7.8.5a), imported here lazily (contract-layering rule).
    """
    from vibe.cardano.forge.block_context import mk_current_block_context as impl

    if blk is None:
        return impl(current_slot, chain)
    return impl(current_slot, chain, blk=blk)


# ---------------------------------------------------------------------------
# forgeShelleyBlock
# ---------------------------------------------------------------------------


def forge_shelley_block(
    hot_key: Any, can_be_leader: Any, args: ForgeBlockArgs, *, era: Any
) -> Any:
    """``forgeShelleyBlock``: a Shelley-family block from validated txs.

    The body is the era's block body over every transaction of
    ``args.fb_txs`` (their original bytes; no selection); its size uses the
    header's protocol version (``shelleyProtocolVersion`` from the block
    config, 11.6 for cardano-node 11.2.4); the header is built and KES-signed
    with ``hot_key`` (m7.3.0a HotKey) and the block is asserted to pass
    ``verifyBlockIntegrity`` (m7.3.0a ``consensus.shelley.integrity``).
    ``era`` (a ``CardanoEra``) is the type application ``@era`` of the
    era-polymorphic Haskell function; the hard fork dispatch passes the era
    of the ticked ledger state.

    Haskell: Shelley/Ledger/Forge.hs:41-86. Implemented by m7.8.8a in
    :mod:`vibe.cardano.forge.block` for the Praos eras (Babbage, Conway), imported
    here lazily (contract-layering rule); the TPraos eras raise
    ``NotImplementedError`` until m7.8.8b.
    """
    from vibe.cardano.forge.block import forge_shelley_block as impl

    return impl(hot_key, can_be_leader, args, era=era)
