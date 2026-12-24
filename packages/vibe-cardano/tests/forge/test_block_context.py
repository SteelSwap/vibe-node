"""``mkCurrentBlockContext`` and ``blockContextFromPrevHeader`` (m7.8.5a) against Haskell.

Haskell: ``Ouroboros.Consensus.NodeKernel.Forge`` (ouroboros-consensus 88ae3dbc,
``FORGE`` = vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel/Forge.hs).

Evidence, strongest first:

* **Haskell-written chain**: the three Conway ImmutableDB chunks an 11.2.4
  node wrote (``tests/fixtures/haskell-db/preview/immutable/30380-30382``,
  460 blocks Haskell forged and adopted). For each block ``B`` with parent
  ``P``, forging in ``slot(B)`` on the fragment that ends at ``P`` gives
  exactly ``B``'s header block number and previous hash; so does the
  fragment that ends at ``B`` (the sibling case); and the fragment emptied
  to an anchor at ``P`` (the ImmutableDB-tip case). Both header
  representations are checked: the consensus ``ShelleyHeader`` (inside the
  hard fork ``HardForkHeader``) and the storage ``CardanoDiskHeader``.
* **Vendored golden**: ``CardanoNodeToNodeVersion2/Header_Conway`` (block 3,
  slot 9) built on its predecessor.
* **Table tests transcribed from FORGE:212-261**, one per branch, plus the
  corner case ``Empty a :> B`` with ``B`` in the current slot from
  ``prop_simple_real_pbft_convergence``'s "exercise a corner case of
  mkCurrentBlockContext" (vendor/ouroboros-consensus/ouroboros-consensus-cardano/
  test/byron-test/Test/ThreadNet/Byron.hs:366-373).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cbor2
import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
from vibe.cardano.consensus.hardfork.cardano.eras import ByronBlockNotSupported, CardanoEra
from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
from vibe.cardano.consensus.shelley.block import (
    ShelleyHeader,
    header_block_no,
    header_prev_hash,
    mk_shelley_header,
)
from vibe.cardano.forge import block_context as bc
from vibe.cardano.forge.api import (
    BlockContext,
    TraceBlockFromFuture,
    TraceSlotIsImmutable,
    block_context_from_prev_header,
    mk_current_block_context,
)
from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    Anchor,
    AnchoredFragment,
    anchor_from_block,
)
from vibe.cardano.network.block import ORIGIN, BlockHash, HeaderFields, Point
from vibe.cardano.protocol.praos.header import decode_header
from vibe.cardano.storage.cardano_disk import CardanoDiskHeader, decode_cardano_disk_block

ROOT = Path(__file__).resolve().parents[4]
TESTS = Path(__file__).resolve().parents[1]
IMMUTABLE = TESTS / "fixtures/haskell-db/preview/immutable"
GOLDEN_N2N = (
    ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2"
)


def _read(path: Path) -> bytes:
    if not path.exists():
        pytest.fail(f"{path.relative_to(ROOT)} missing: run git submodule update --init")
    return path.read_bytes()


# ---------------------------------------------------------------------------
# Synthetic headers for the table tests
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Hdr:
    """A header with ``HasHeader`` fields and ``headerIsEBB`` (Block/Abstract.hs:173)."""

    slot: int
    block_no: int
    hash: bytes
    ebb_epoch: int | None = None

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=self.slot, block_no=self.block_no, hash=self.hash)

    def header_is_ebb(self) -> int | None:
        return self.ebb_epoch


def _h(n: int) -> bytes:
    return bytes([n]) * 32


A = Anchor(slot=100, hash=_h(0xA0), block_no=50)
P_A = Point(slot=100, hash=_h(0xA0))


def _frag(anchor, *hdrs: _Hdr) -> AnchoredFragment:  # type: ignore[no-untyped-def]
    return AnchoredFragment(anchor, hdrs)


# ---------------------------------------------------------------------------
# blockContextFromPrevHeader (FORGE:184-191)
# ---------------------------------------------------------------------------


def test_block_context_from_prev_header() -> None:
    """``BlockContext (succ (blockNo hdr)) (headerPoint hdr)``."""
    hdr = _Hdr(slot=7, block_no=3, hash=_h(1))
    assert block_context_from_prev_header(hdr) == BlockContext(4, Point(7, _h(1)))


def test_block_context_from_prev_header_ebb_is_succ_too() -> None:
    """FORGE:188-189: an EBB shares its predecessor's number, so ``succ`` is right for it too."""
    ebb = _Hdr(slot=21600, block_no=9, hash=_h(2), ebb_epoch=1)
    assert block_context_from_prev_header(ebb) == BlockContext(10, Point(21600, _h(2)))


# ---------------------------------------------------------------------------
# mkCurrentBlockContext: one test per branch (FORGE:212-261)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("slot", [0, 1, 10**9])
def test_empty_at_genesis_is_expected_first_block_no(slot: int) -> None:
    """``Empty AnchorGenesis`` gives ``BlockContext (expectedFirstBlockNo) GenesisPoint``
    (FORGE:213-215) whatever the slot. For the Cardano block it is the first
    era's, Byron's ``BlockNo 0`` (HardFork/Combinator/Block.hs:238-240;
    Byron/Ledger/HeaderValidation.hs:39).
    """
    assert mk_current_block_context(slot, _frag(ANCHOR_GENESIS)) == BlockContext(0, ORIGIN)


def test_empty_at_genesis_uses_the_blocks_expected_first_block_no() -> None:
    """``expectedFirstBlockNo (Proxy @blk)``: the number comes from the block type's
    ``BasicEnvelopeValidation`` instance (HeaderValidation.hs:311-313), not a constant.
    """

    class _StartsAtSeven:
        @classmethod
        def expected_first_block_no(cls) -> int:
            return 7

    ctx = mk_current_block_context(5, _frag(ANCHOR_GENESIS), blk=_StartsAtSeven)
    assert ctx == BlockContext(7, ORIGIN)


def test_empty_at_anchor_before_slot_builds_on_anchor() -> None:
    """``anchorSlot < currentSlot``: ``BlockContext (succ anchorBlockNo) (BlockPoint ..)`` (FORGE:216-219)."""
    assert mk_current_block_context(101, _frag(A)) == BlockContext(51, P_A)


@pytest.mark.parametrize("slot", [100, 99, 0])
def test_empty_at_anchor_not_before_slot_is_immutable(slot: int) -> None:
    """Otherwise ``TraceSlotIsImmutable currentSlot p anchorBlockNo`` (FORGE:220); equal slots too."""
    assert mk_current_block_context(slot, _frag(A)) == TraceSlotIsImmutable(slot, P_A, 50)


def test_tip_before_slot_builds_on_tip() -> None:
    """``LT -> Right $ blockContextFromPrevHeader hdr`` (FORGE:221-225)."""
    tip = _Hdr(slot=105, block_no=52, hash=_h(2))
    frag = _frag(A, _Hdr(slot=103, block_no=51, hash=_h(1)), tip)
    assert mk_current_block_context(106, frag) == BlockContext(53, Point(105, _h(2)))
    assert mk_current_block_context(10**6, frag) == BlockContext(53, Point(105, _h(2)))


@pytest.mark.parametrize("slot", [104, 101, 0])
def test_tip_after_slot_is_block_from_future(slot: int) -> None:
    """``GT -> Left $ TraceBlockFromFuture currentSlot (blockSlot hdr)`` (FORGE:226-250)."""
    frag = _frag(
        A, _Hdr(slot=103, block_no=51, hash=_h(1)), _Hdr(slot=105, block_no=52, hash=_h(2))
    )
    assert mk_current_block_context(slot, frag) == TraceBlockFromFuture(slot, 105)


def test_tip_in_slot_gives_sibling_of_tip() -> None:
    """``EQ``, not an EBB: ``BlockContext (blockNo hdr) (castPoint (AF.headPoint c'))``,
    the same number and predecessor as the tip (FORGE:251-261).
    """
    frag = _frag(
        A, _Hdr(slot=103, block_no=51, hash=_h(1)), _Hdr(slot=105, block_no=52, hash=_h(2))
    )
    assert mk_current_block_context(105, frag) == BlockContext(52, Point(103, _h(1)))


def test_tip_in_slot_with_one_header_gives_sibling_on_anchor() -> None:
    """``Empty a :> hdr`` in the current slot: the predecessor is the anchor point."""
    frag = _frag(A, _Hdr(slot=103, block_no=51, hash=_h(1)))
    assert mk_current_block_context(103, frag) == BlockContext(51, P_A)


def test_byron_threadnet_corner_case_sibling_of_first_block() -> None:
    """Byron.hs:366-373: the fragment is ``Empty a :> B`` and the node leads slot(B)
    a second time. With ``a`` genesis, ``B'`` is block ``blockNo B`` on ``GenesisPoint``.
    """
    frag = _frag(ANCHOR_GENESIS, _Hdr(slot=1, block_no=0, hash=_h(1)))
    assert mk_current_block_context(1, frag) == BlockContext(0, ORIGIN)


def test_ebb_tip_in_slot_builds_on_ebb() -> None:
    """``EQ`` and ``isJust (headerIsEBB hdr)``: ``blockContextFromPrevHeader hdr`` (FORGE:253-256)."""
    ebb = _Hdr(slot=21600, block_no=9, hash=_h(3), ebb_epoch=1)
    frag = _frag(A, _Hdr(slot=21599, block_no=9, hash=_h(1)), ebb)
    assert mk_current_block_context(21600, frag) == BlockContext(10, Point(21600, _h(3)))


def test_ebb_tip_epoch_zero_is_still_an_ebb() -> None:
    """``isJust``: ``Just (EpochNo 0)`` is an EBB, so epoch 0 must not read as false."""
    ebb = _Hdr(slot=0, block_no=0, hash=_h(3), ebb_epoch=0)
    assert mk_current_block_context(0, _frag(ANCHOR_GENESIS, ebb)) == BlockContext(
        1, Point(0, _h(3))
    )


def test_ebb_tip_other_slots_take_the_ordinary_branches() -> None:
    """The EBB check is only in the ``EQ`` branch: LT and GT ignore it."""
    ebb = _Hdr(slot=21600, block_no=9, hash=_h(3), ebb_epoch=1)
    frag = _frag(A, ebb)
    assert mk_current_block_context(21601, frag) == BlockContext(10, Point(21600, _h(3)))
    assert mk_current_block_context(21599, frag) == TraceBlockFromFuture(21599, 21600)


# ---------------------------------------------------------------------------
# headerIsEBB of the Cardano header types
# ---------------------------------------------------------------------------


def test_header_is_ebb_of_shelley_based_headers_is_nothing(
    chain: list[ShelleyHeader], disk_chain: list[CardanoDiskHeader]
) -> None:
    """``headerIsEBB = const Nothing`` for every Shelley-based era
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:226),
    through the hard fork's ``hcmap`` (HardFork/Combinator/Block.hs:73-75).
    """
    assert bc.header_is_ebb(chain[0]) is None
    assert bc.header_is_ebb(HardForkHeader(CardanoEra.CONWAY, chain[0])) is None
    assert bc.header_is_ebb(disk_chain[0]) is None


def test_header_is_ebb_of_byron_header_is_not_supported(chain: list[ShelleyHeader]) -> None:
    """Byron headers are DEFER-LOW across vibe-node (no Byron decoder), so the
    Byron instance (Byron/Ledger/Block.hs:183-189) raises ``ByronBlockNotSupported``.
    """
    with pytest.raises(ByronBlockNotSupported):
        bc.header_is_ebb(HardForkHeader(CardanoEra.BYRON, chain[0]))


def test_header_is_ebb_needs_a_get_header_instance() -> None:
    with pytest.raises(TypeError, match="headerIsEBB"):
        bc.header_is_ebb(object())


# ---------------------------------------------------------------------------
# The Haskell-written preview chain
# ---------------------------------------------------------------------------


def _entries(chunk: int) -> tuple[bytes, list[tuple[int, int, int, bytes]]]:
    """``(chunk bytes, [(block offset, header offset, header size, hash)])``.

    ``Secondary.Entry`` is 56 bytes: blockOffset (8), headerOffset (2),
    headerSize (2), checksum (4), headerHash (32), blockOrEBB (8)
    (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
    Ouroboros/Consensus/Storage/ImmutableDB/Impl/Index/Secondary.hs:60-104).
    """
    data = _read(IMMUTABLE / f"{chunk:05d}.chunk")
    sec = _read(IMMUTABLE / f"{chunk:05d}.secondary")
    out = []
    for i in range(0, len(sec), 56):
        e = sec[i : i + 56]
        out.append(
            (
                int.from_bytes(e[0:8]),
                int.from_bytes(e[8:10]),
                int.from_bytes(e[10:12]),
                e[16:48],
            )
        )
    return data, out


CHUNKS = (30380, 30381, 30382)


@pytest.fixture(scope="module")
def chain() -> list[ShelleyHeader]:
    out = []
    for chunk in CHUNKS:
        data, entries = _entries(chunk)
        for off, hoff, hsize, index_hash in entries:
            raw = data[off + hoff : off + hoff + hsize]
            hdr = mk_shelley_header(
                decode_full(ERA_PROT_VER_LOW["Conway"], "Header", decode_header, raw)
            )
            assert hdr.shelley_header_hash == index_hash
            out.append(hdr)
    assert len(out) == 460
    return out


@pytest.fixture(scope="module")
def disk_chain() -> list[CardanoDiskHeader]:
    out = []
    for chunk in CHUNKS:
        data, entries = _entries(chunk)
        ends = [e[0] for e in entries[1:]] + [len(data)]
        for (off, _, _, index_hash), end in zip(entries, ends, strict=True):
            hdr = decode_cardano_disk_block(data[off:end]).get_header()
            assert hdr.hash == index_hash
            out.append(hdr)
    assert len(out) == 460
    return out


def _haskell_fields(hdr) -> tuple[int, int, bytes]:  # type: ignore[no-untyped-def]
    """``(slot, blockNo, prevHash)`` as Haskell wrote them in the header body."""
    if isinstance(hdr, HardForkHeader):
        hdr = hdr.header
    if isinstance(hdr, CardanoDiskHeader):
        prev = hdr.prev_hash
        return hdr.slot, hdr.block_no, prev.hash  # type: ignore[union-attr]
    prev = header_prev_hash(hdr)
    assert isinstance(prev, BlockHash)
    return hdr.get_header_fields().slot, header_block_no(hdr), prev.hash


def _views(chain: list[ShelleyHeader], disk_chain: list[CardanoDiskHeader]):  # type: ignore[no-untyped-def]
    return {
        "hard-fork-header": [HardForkHeader(CardanoEra.CONWAY, h) for h in chain],
        "shelley-header": chain,
        "disk-header": disk_chain,
    }


@pytest.mark.golden
@pytest.mark.parametrize("view", ["hard-fork-header", "shelley-header", "disk-header"])
def test_haskell_chain_next_block_is_the_one_haskell_forged(
    view: str, chain: list[ShelleyHeader], disk_chain: list[CardanoDiskHeader]
) -> None:
    """For each block ``B`` (parent ``P``), in ``slot(B)``:

    * on the fragment ending at ``P`` (``LT``): ``B``'s block number, on ``P``'s point,
      whose hash is ``B``'s previous hash;
    * on the fragment ending at ``B`` (``EQ``, sibling): the same context;
    * on the fragment ending at ``B`` one slot earlier than ``B`` (``GT``): from the future.
    """
    hdrs = _views(chain, disk_chain)[view]
    frag = AnchoredFragment(anchor_from_block(hdrs[0]))
    for parent, hdr in zip(hdrs, hdrs[1:], strict=False):
        if len(frag):
            assert frag.head() == parent
        slot, block_no, prev_hash = _haskell_fields(hdr)
        p_fields = parent.get_header_fields()
        expected = BlockContext(block_no, Point(p_fields.slot, prev_hash))
        assert prev_hash == p_fields.hash

        assert mk_current_block_context(slot, frag) == expected
        frag = frag.add_block(hdr)
        assert mk_current_block_context(slot, frag) == expected
        assert mk_current_block_context(slot - 1, frag) == TraceBlockFromFuture(slot - 1, slot)


@pytest.mark.golden
@pytest.mark.parametrize("view", ["hard-fork-header", "shelley-header", "disk-header"])
def test_haskell_chain_from_immutable_tip(
    view: str, chain: list[ShelleyHeader], disk_chain: list[CardanoDiskHeader]
) -> None:
    """An empty fragment anchored at ``P`` (the ImmutableDB tip): ``slot(B)`` builds
    ``B``'s number on ``P``; ``slot(P)`` is immutable (FORGE:216-220).
    """
    hdrs = _views(chain, disk_chain)[view]
    for parent, hdr in zip(hdrs, hdrs[1:], strict=False):
        slot, block_no, prev_hash = _haskell_fields(hdr)
        p = parent.get_header_fields()
        empty = AnchoredFragment(anchor_from_block(parent))
        assert mk_current_block_context(slot, empty) == BlockContext(
            block_no, Point(p.slot, prev_hash)
        )
        assert mk_current_block_context(p.slot, empty) == TraceSlotIsImmutable(
            p.slot, Point(p.slot, p.hash), p.block_no
        )


@pytest.mark.golden
def test_golden_conway_header_builds_on_its_predecessor() -> None:
    """``Header_Conway`` (ouroboros-consensus golden, ``[6, #6.24(header)]``, block 3 in
    slot 9): forging slot 9 after its predecessor gives its block number and previous
    hash; forging slot 9 on it gives its sibling; slot 10 builds on it.
    """
    outer = cbor2.loads(_read(GOLDEN_N2N / "Header_Conway"))
    assert outer[0] == CardanoEra.CONWAY
    raw = outer[1].value
    hdr = HardForkHeader(
        CardanoEra.CONWAY,
        mk_shelley_header(decode_full(ERA_PROT_VER_LOW["Conway"], "Header", decode_header, raw)),
    )
    slot, block_no, prev_hash = _haskell_fields(hdr)
    assert (slot, block_no) == (9, 3)
    # The predecessor's slot is not in the golden; any slot before 9 is its anchor.
    pred = Anchor(slot=slot - 1, hash=prev_hash, block_no=block_no - 1)
    expected = BlockContext(block_no, Point(slot - 1, prev_hash))
    assert mk_current_block_context(slot, AnchoredFragment(pred)) == expected
    assert mk_current_block_context(slot, AnchoredFragment(pred, [hdr])) == expected
    f = hdr.get_header_fields()
    assert mk_current_block_context(slot + 1, AnchoredFragment(pred, [hdr])) == BlockContext(
        block_no + 1, Point(slot, f.hash)
    )
