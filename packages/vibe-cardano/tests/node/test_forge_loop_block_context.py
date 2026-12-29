"""The forge loop's block context (M7.8.5b, M7.6.9d): ``getBlockContext`` over the ChainDB.

Haskell's ``forge`` takes the block number and predecessor of the block it
forges from ``getBlockContext`` (vendor/ouroboros-consensus/
ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/
Consensus/NodeKernel/Forge.hs:162-182 at 88ae3dbc): ``mkCurrentBlockContext
currentSlot <$> ChainDB.getCurrentChain``, and on a ``Left`` it traces the
event and exits early, so no block is forged in that slot. Since M7.6.9d the
loop reads ``getCurrentChain`` of the ported ChainDB; the legacy fragment
adapter is gone. ``mkCurrentBlockContext`` itself is checked on the
Haskell-written preview chain in ``tests/forge/test_block_context.py``.

Evidence:

* **The node's ChainDB over Haskell's devnet database** (ImmutableDB to slot
  1812, block 108): the current chain is empty, anchored at the ImmutableDB
  tip; the tip's slot and earlier ones are ``TraceSlotIsImmutable``, a later
  slot builds block 109 on the tip, and the header ``forge_block`` makes from
  that context has slot, block number 109 and the tip's hash as its previous
  hash. A fresh database (genesis) gives ``BlockContext 0 GenesisPoint``.
* **The running forge loop** over a fake ChainDB: with the tip in the forge
  slot every block is a sibling (the tip's block number, on the tip's
  predecessor, whose ledger state the forker is asked for); with the tip in an
  earlier slot it builds on the tip; with the tip in a later slot it forges
  nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.shelley.block import (
    header_block_no,
    header_prev_hash,
    mk_shelley_header,
)
from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, kes_keygen
from vibe.cardano.forge.api import BlockContext, TraceBlockFromFuture, TraceSlotIsImmutable
from vibe.cardano.network.block import ORIGIN, BlockHash, Point
from vibe.cardano.node.forge_loop import get_block_context
from vibe.cardano.protocol.praos.header import decode_header
from vibe.cardano.serialization import legacy_cbor

from .forge_harness import (
    DEVNET_TIP_SLOT,
    PARENT,
    TIP,
    LoopRun,
    forge_on,
    run_loop,
    with_devnet_chain_db,
)
from .test_node import _make_pool_keys

#: The devnet ImmutableDB tip's block number.
DEVNET_TIP_BLOCK_NO = 108


# ---------------------------------------------------------------------------
# The node's ChainDB
# ---------------------------------------------------------------------------


@pytest.mark.golden
def test_the_nodes_chain_db_at_the_immutable_tip(tmp_path: Path) -> None:
    """``Empty (Anchor 1812 h 108)``: slots up to 1812 are immutable
    (``mkCurrentBlockContext``, Forge.hs:212-220, the branch at 216-220), a later one
    builds block 109 on the tip, and the forged header says so.
    """

    def body(_config: Any, chain_db: Any) -> Any:
        chain = chain_db.get_current_chain()
        tip = chain_db.get_tip_point()
        out: dict[Any, Any] = {"null": chain.null(), "anchor": chain.anchor_point(), "tip": tip}
        for slot in (DEVNET_TIP_SLOT - 1, DEVNET_TIP_SLOT, DEVNET_TIP_SLOT + 1, 10**6):
            out[slot] = get_block_context(chain_db, slot)
        return out

    out = with_devnet_chain_db(tmp_path, body)
    tip = out["tip"]
    assert out["null"]
    assert out["anchor"] == tip
    assert tip.slot == DEVNET_TIP_SLOT
    for slot in (DEVNET_TIP_SLOT - 1, DEVNET_TIP_SLOT):
        assert out[slot] == TraceSlotIsImmutable(slot, tip, DEVNET_TIP_BLOCK_NO)
    for slot in (DEVNET_TIP_SLOT + 1, 10**6):
        assert out[slot] == BlockContext(DEVNET_TIP_BLOCK_NO + 1, tip)

    slot = DEVNET_TIP_SLOT + 1
    forged = forge_on(slot, out[slot], kes_keygen(CARDANO_KES_DEPTH))
    hdr = mk_shelley_header(
        decode_full(ERA_PROT_VER_LOW["Conway"], "Header", decode_header, forged.block.header_cbor)
    )
    assert hdr.get_header_fields().slot == slot
    assert header_block_no(hdr) == DEVNET_TIP_BLOCK_NO + 1
    assert header_prev_hash(hdr) == BlockHash(tip.hash)


@pytest.mark.golden
def test_a_fresh_chain_db_is_genesis(tmp_path: Path) -> None:
    """``Empty AnchorGenesis``: block 0 on ``GenesisPoint`` in any slot
    (Forge.hs:213-215; Cardano's ``expectedFirstBlockNo`` is Byron's ``BlockNo 0``,
    Byron/Ledger/HeaderValidation.hs:39).
    """

    def body(_config: Any, chain_db: Any) -> list[Any]:
        return [get_block_context(chain_db, slot) for slot in (0, 5, 10**6)]

    out = with_devnet_chain_db(tmp_path, body, empty=True)
    assert out == [BlockContext(0, ORIGIN)] * 3


# ---------------------------------------------------------------------------
# The running forge loop
# ---------------------------------------------------------------------------


def _header_bodies(run: LoopRun) -> list[list[Any]]:
    return [legacy_cbor.loads(fb.block.header_cbor)[0] for fb in run.forged]


def test_loop_tip_in_the_forge_slot_forges_a_sibling() -> None:
    """EQ branch of ``mkCurrentBlockContext`` (Forge.hs:212-261, the branch at 251-261):
    the tip's own block number on the tip's predecessor, where a child (``blockNo + 1``
    in its parent's slot) would be rejected by Haskell's envelope check. The ledger
    state is the forker's at that predecessor (``SpecificPoint bcPrevPoint`` in
    ``forge``, Forge.hs:72-93), not the tip's.
    """
    run = run_loop(_make_pool_keys(), lag=0)
    assert run.forged
    for fb, body in zip(run.forged, _header_bodies(run), strict=True):
        assert fb.block.block_number == 7
        assert body[0] == 7
        assert body[1] == fb.block.slot
        assert body[2] == PARENT
    assert run.chain_db.forker_points
    assert all(p.hash == PARENT for p in run.chain_db.forker_points)


def test_loop_header_has_the_nodes_protocol_version_and_era() -> None:
    """The forged header's ``protVer`` is the block config's
    ``shelleyProtocolVersion`` (Shelley/Ledger/Forge.hs:69), which
    ``protocolInfoCardano`` sets to ``cardanoProtocolVersion`` (Cardano/Node.hs:627-641):
    ``ProtVer 11 6`` for cardano-node 11.2.4 (Protocol/Cardano.hs:192-194). The
    block handed to ``addBlockAsync`` is the Conway ``HardForkBlock`` whose
    envelope is the era block, era index 6.
    """
    run = run_loop(_make_pool_keys(), lag=1)
    assert run.forged
    for body in _header_bodies(run):
        assert body[9] == [11, 6]
    for blk in run.blocks:
        assert blk.era_index == CardanoEra.CONWAY
        assert blk.envelope.era_index == CardanoEra.CONWAY


def test_loop_without_protocol_params_refuses_to_start() -> None:
    """The loop forges from ``protocolInfoCardano`` (``pInfoConfig``) and the node's
    ``CardanoProtocolParams``; a config without them is refused at start.
    """
    import threading

    from vibe.cardano.node.config import NodeConfig
    from vibe.cardano.node.forge_loop import forge_loop

    config = NodeConfig(network_magic=42, pool_keys=_make_pool_keys())
    with pytest.raises(ValueError, match="protocol_info"):
        forge_loop(config, None, threading.Event(), threading.Event(), chain_db=None)


def test_loop_tip_before_the_forge_slot_builds_on_it() -> None:
    """LT branch (Forge.hs:221-225): ``succ (blockNo tip)`` on the tip."""
    run = run_loop(_make_pool_keys(), lag=1)
    assert run.forged
    for fb, body in zip(run.forged, _header_bodies(run), strict=True):
        assert fb.block.block_number == 8
        assert body[2] == TIP
    assert all(p.hash == TIP for p in run.chain_db.forker_points)


def test_loop_tip_from_the_future_forges_nothing() -> None:
    """GT branch (Forge.hs:226-250): ``TraceBlockFromFuture``, exit early, no forker."""
    run = run_loop(_make_pool_keys(), lag=-1, slots=4)
    assert run.forged == []
    assert run.chain_db.forker_points == []
    assert [ev for ev in run.traces if isinstance(ev, TraceBlockFromFuture)] == [
        TraceBlockFromFuture(s, s + 1) for s in range(101, 105)
    ]


def test_the_sibling_gets_the_parents_point() -> None:
    """A sibling's ``bcPrevPoint`` is the parent's point (slot and hash)."""
    run = run_loop(_make_pool_keys(), lag=0, parent_gap=3, slots=3)
    assert run.chain_db.forker_points == [Point(slot=s - 3, hash=PARENT) for s in range(101, 104)]
