"""Which block a forged block connects to: ``mkCurrentBlockContext`` and ``blockContextFromPrevHeader``.

Implementation module (plan module m7.8.5, part m7.8.5a). The result types
``BlockContext``, ``TraceSlotIsImmutable`` and ``TraceBlockFromFuture`` are
the contract's (:mod:`vibe.cardano.forge.api`), whose stubs call these
functions.

Haskell (ouroboros-consensus 88ae3dbc, 5.5.0.0; ``FORGE`` =
vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel/Forge.hs):

* ``blockContextFromPrevHeader`` (FORGE:184-191);
* ``mkCurrentBlockContext`` (FORGE:193-261), called by ``getBlockContext``
  (FORGE:162-182) on ``ChainDB.getCurrentChain``;
* its class methods: ``expectedFirstBlockNo`` of ``BasicEnvelopeValidation``
  (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
  Ouroboros/Consensus/HeaderValidation.hs:311-313; for the hard fork block the
  first era's, HardFork/Combinator/Block.hs:237-240, which for Cardano is
  Byron's ``BlockNo 0``, Byron/Ledger/HeaderValidation.hs:39) and
  ``headerIsEBB`` of ``GetHeader`` (Block/Abstract.hs:173).

Haskell passes the block type's class dictionaries implicitly (``RunNode
blk``). Here the header supplies ``headerIsEBB`` (:func:`header_is_ebb`) and
the ``blk`` argument supplies ``expectedFirstBlockNo``; it defaults to the
Cardano hard fork header, the only block type the node runs.
"""

from __future__ import annotations

from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import ByronBlockNotSupported, CardanoEra
from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
from vibe.cardano.consensus.shelley.block import ShelleyHeader
from vibe.cardano.forge.api import BlockContext, TraceBlockFromFuture, TraceSlotIsImmutable
from vibe.cardano.network.anchored_fragment import Anchor, AnchoredFragment, AnchorGenesis
from vibe.cardano.network.block import ORIGIN, HasHeader, Point

__all__ = [
    "block_context_from_prev_header",
    "header_is_ebb",
    "mk_current_block_context",
]


def header_is_ebb(hdr: Any) -> int | None:
    """``headerIsEBB``: the epoch if ``hdr`` is an epoch boundary block, else ``None``.

    * ``HardForkHeader``: the era header's answer, ``hcollapse . hcmap (K .
      headerIsEBB)`` (HardFork/Combinator/Block.hs:73-75). Byron's instance
      (Byron/Ledger/Block.hs:183-189) is DEFER-LOW like every Byron header in
      vibe-node, so a Byron-era header raises :class:`ByronBlockNotSupported`.
    * ``ShelleyHeader``: ``headerIsEBB = const Nothing``
      (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/
      Ouroboros/Consensus/Shelley/Ledger/Block.hs:226).
    * A header with a ``header_is_ebb`` method (the storage
      ``CardanoDiskHeader``, the ImmutableDB's ``HeaderWithEBB``) answers itself.

    Anything else has no ``GetHeader`` instance and raises :class:`TypeError`.

    Haskell: class method ``headerIsEBB :: Header blk -> Maybe EpochNo``
    (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
    Ouroboros/Consensus/Block/Abstract.hs:173).
    """
    if isinstance(hdr, HardForkHeader):
        if hdr.era_index == CardanoEra.BYRON:
            raise ByronBlockNotSupported("header (headerIsEBB)")
        return header_is_ebb(hdr.header)
    if isinstance(hdr, ShelleyHeader):
        return None
    method = getattr(hdr, "header_is_ebb", None)
    if method is None:
        raise TypeError(f"headerIsEBB: no GetHeader instance for {type(hdr).__name__}")
    return method()  # type: ignore[no-any-return]


def block_context_from_prev_header(hdr: HasHeader) -> BlockContext:
    """``BlockContext (succ (blockNo hdr)) (headerPoint hdr)``.

    An EBB has the same block number as its predecessor, so ``succ`` is also
    right when ``hdr`` is an EBB (FORGE:188-189).

    Haskell: ``blockContextFromPrevHeader`` (FORGE:184-191).
    """
    f = hdr.get_header_fields()
    return BlockContext(bc_block_no=f.block_no + 1, bc_prev_point=Point(slot=f.slot, hash=f.hash))


def mk_current_block_context(
    current_slot: int,
    chain: AnchoredFragment[Any],
    *,
    blk: Any = HardForkHeader,
) -> BlockContext | TraceSlotIsImmutable | TraceBlockFromFuture:
    """The block context for forging in ``current_slot`` on ``chain``.

    ``chain`` is ChainDB's current fragment, anchored at the ImmutableDB tip.
    Haskell's ``Left`` (a forge trace event: the forge exits early) is the
    returned ``TraceSlotIsImmutable`` or ``TraceBlockFromFuture``; ``Right``
    is the ``BlockContext``. The branches, in Haskell's order:

    1. ``Empty AnchorGenesis``: ``BlockContext (expectedFirstBlockNo) GenesisPoint``
       (FORGE:213-215), whatever the slot.
    2. ``Empty (Anchor s h b)``: if ``s < current_slot``, ``BlockContext (succ b)
       (BlockPoint s h)``; otherwise ``TraceSlotIsImmutable current_slot
       (BlockPoint s h) b`` (FORGE:216-220).
    3. ``c' :> hdr`` with ``blockSlot hdr < current_slot``:
       ``blockContextFromPrevHeader hdr`` (FORGE:221-225).
    4. ``blockSlot hdr > current_slot``: ``TraceBlockFromFuture current_slot
       (blockSlot hdr)`` (FORGE:226-250).
    5. ``blockSlot hdr == current_slot``: if ``hdr`` is an EBB,
       ``blockContextFromPrevHeader hdr``; otherwise a sibling of ``hdr``:
       ``BlockContext (blockNo hdr) (castPoint (AF.headPoint c'))``, the
       point before ``hdr`` (the anchor point, maybe genesis, when ``hdr`` is
       the only header) (FORGE:251-261).

    ``blk`` stands for ``Proxy @blk``: any object whose
    ``expected_first_block_no()`` is the block type's ``expectedFirstBlockNo``.

    Haskell: ``mkCurrentBlockContext`` (FORGE:193-261).
    """
    if chain.null():
        anchor = chain.anchor
        if isinstance(anchor, AnchorGenesis):
            return BlockContext(bc_block_no=blk.expected_first_block_no(), bc_prev_point=ORIGIN)
        assert isinstance(anchor, Anchor)
        p = Point(slot=anchor.slot, hash=anchor.hash)
        if anchor.slot < current_slot:
            return BlockContext(bc_block_no=anchor.block_no + 1, bc_prev_point=p)
        return TraceSlotIsImmutable(
            current_slot=current_slot,
            immutable_tip_point=p,
            immutable_tip_block_no=anchor.block_no,
        )

    hdr = chain.head()
    f = hdr.get_header_fields()  # type: ignore[union-attr]
    if f.slot < current_slot:
        return block_context_from_prev_header(hdr)  # type: ignore[arg-type]
    if f.slot > current_slot:
        return TraceBlockFromFuture(current_slot=current_slot, tip_slot=f.slot)
    if header_is_ebb(hdr) is not None:
        return block_context_from_prev_header(hdr)  # type: ignore[arg-type]
    return BlockContext(bc_block_no=f.block_no, bc_prev_point=chain.drop_newest(1).head_point())
