"""The hard fork pipelining criterion, transcribed from Haskell (m7.6.6b).

Haskell: the ``BlockSupportsDiffusionPipelining (HardForkBlock xs)`` instance
and its description, ouroboros-consensus 5.5.0.0
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Node/DiffusionPipelining.hs``
(``HDP`` below), lines 22-60 (the rules) and 61-123 (the code). The Cardano
dictionaries are Byron's ``SelectViewDiffusionPipelining``
(Byron/Node.hs:346-349) and the Shelley instance for every later era.
"""

from __future__ import annotations

from typing import Any

import pytest

from vibe.cardano.consensus.block.supports_diffusion_pipelining import (
    NO_LAST_INVALID_SELECT_VIEW,
    LastInvalidSelectView,
)
from vibe.cardano.consensus.hardfork.cardano.chain_sel import (
    CARDANO_DIFFUSION_PIPELINING,
    get_header,
    header_to_is_ebb,
)
from vibe.cardano.consensus.hardfork.cardano.eras import (
    ByronBlockNotSupported,
    CardanoEra,
    UnsupportedEra,
)
from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
from vibe.cardano.consensus.hardfork.combinator.diffusion_pipelining import (
    HardForkDiffusionPipelining,
    OneEraTentativeHeaderState,
    OneEraTentativeHeaderView,
)
from vibe.cardano.consensus.protocol.abstract import SelectView
from vibe.cardano.consensus.protocol.pbft import PBftTiebreakerView
from vibe.cardano.consensus.shelley.diffusion_pipelining import (
    HotIdentity,
    ShelleyTentativeHeaderState,
    ShelleyTentativeHeaderView,
)
from vibe.cardano.core_types import KeyHash
from vibe.cardano.network.block import ORIGIN

PL = CARDANO_DIFFUSION_PIPELINING
BABBAGE, CONWAY = int(CardanoEra.BABBAGE), int(CardanoEra.CONWAY)
ID = HotIdentity(KeyHash(bytes(28)), 7)
ID2 = HotIdentity(KeyHash(bytes([2]) * 28), 0)


def _v(era: int, bno: int, ident: HotIdentity = ID) -> OneEraTentativeHeaderView:
    return OneEraTentativeHeaderView(era, ShelleyTentativeHeaderView(bno, ident))


def _st(era: int, bno: Any, *ids: HotIdentity) -> OneEraTentativeHeaderState:
    return OneEraTentativeHeaderState(era, ShelleyTentativeHeaderState(bno, frozenset(ids)))


def test_initial_state_is_the_first_eras() -> None:
    """``initialTentativeHeaderState`` is ``Z`` of the first era's (HDP:66-71): Byron's
    ``NoLastInvalidSelectView`` (SupportsDiffusionPipelining.hs:275).
    """
    assert PL.initial_tentative_header_state() == OneEraTentativeHeaderState(
        CardanoEra.BYRON, NO_LAST_INVALID_SELECT_VIEW
    )


def test_same_era_delegates_to_the_era() -> None:
    """``Match.matchNS`` is ``Right``: the era's ``applyTentativeHeaderView`` (HDP:84-96)."""
    st = _st(CONWAY, 100, ID)
    assert PL.apply_tentative_header_view(_v(CONWAY, 100, ID), st) is None  # known identity
    assert PL.apply_tentative_header_view(_v(CONWAY, 100, ID2), st) == _st(CONWAY, 100, ID, ID2)
    assert PL.apply_tentative_header_view(_v(CONWAY, 99), st) is None
    assert PL.apply_tentative_header_view(_v(CONWAY, 101), st) == _st(CONWAY, 101, ID)


def test_a_later_era_starts_from_that_eras_initial_state() -> None:
    """``mismatchNotFirst`` is ``Left``: the view is paired with its era's
    ``initialTentativeHeaderState`` (HDP:114-123). A Babbage trap at block 100 does not
    block a Conway header at block 50.
    """
    babbage_trap = _st(BABBAGE, 100, ID)
    assert PL.apply_tentative_header_view(_v(CONWAY, 50), babbage_trap) == _st(CONWAY, 50, ID)
    # The same view in Babbage is refused (LT).
    assert PL.apply_tentative_header_view(_v(BABBAGE, 50), babbage_trap) is None
    # From the Byron initial state, the first Shelley-based header is accepted.
    assert PL.apply_tentative_header_view(
        _v(CardanoEra.SHELLEY, 0), PL.initial_tentative_header_state()
    ) == _st(CardanoEra.SHELLEY, 0, ID)


def test_an_earlier_era_is_refused() -> None:
    """``mismatchNotFirst`` is ``Right``: the view is in an earlier era (HDP:110-112)."""
    assert PL.apply_tentative_header_view(_v(BABBAGE, 10**6), _st(CONWAY, 1, ID)) is None
    byron = OneEraTentativeHeaderView(
        CardanoEra.BYRON, SelectView(10**6, PBftTiebreakerView(True))
    )
    assert PL.apply_tentative_header_view(byron, _st(CardanoEra.SHELLEY, ORIGIN)) is None


def test_byron_is_select_view_pipelining() -> None:
    """Byron: ``deriving via SelectViewDiffusionPipelining ByronBlock`` (Byron/Node.hs:346-349):
    a view is pipelined iff it is above the last trap's (SDP:279-283), an EBB above the
    regular block of its number (PBFT.hs:157-170).
    """
    regular = SelectView(5, PBftTiebreakerView(False))
    ebb = SelectView(5, PBftTiebreakerView(True))
    st0 = PL.initial_tentative_header_state()
    s1 = PL.apply_tentative_header_view(OneEraTentativeHeaderView(0, regular), st0)
    assert s1 == OneEraTentativeHeaderState(0, LastInvalidSelectView(regular))
    assert PL.apply_tentative_header_view(OneEraTentativeHeaderView(0, regular), s1) is None
    assert PL.apply_tentative_header_view(
        OneEraTentativeHeaderView(0, ebb), s1
    ) == OneEraTentativeHeaderState(0, LastInvalidSelectView(ebb))


def test_tentative_header_view_delegates_to_the_header_era() -> None:
    """``tentativeHeaderView`` of the era header (HDP:73-78); the block config is per era."""
    seen: list[Any] = []

    class Era:
        def initial_tentative_header_state(self) -> str:
            return "init"

        def tentative_header_view(self, bcfg: Any, hdr: Any) -> tuple[Any, Any]:
            seen.append(bcfg)
            return (bcfg, hdr)

        def apply_tentative_header_view(self, view: Any, st: Any) -> Any:
            return None

    pl = HardForkDiffusionPipelining([Era(), Era()])
    assert pl.tentative_header_view(["b0", "b1"], HardForkHeader(1, "h")) == (
        OneEraTentativeHeaderView(1, ("b1", "h"))
    )
    assert pl.tentative_header_view(None, HardForkHeader(0, "h")) == OneEraTentativeHeaderView(
        0, (None, "h")
    )
    assert pl.initial_tentative_header_state() == OneEraTentativeHeaderState(0, "init")


def test_byron_and_dijkstra_headers_are_not_supported() -> None:
    """Byron's tentative header view is DEFER-LOW; Dijkstra is ``UnsupportedEra``."""
    with pytest.raises(ByronBlockNotSupported):
        PL.tentative_header_view(None, HardForkHeader(CardanoEra.BYRON, object()))
    with pytest.raises(UnsupportedEra):
        PL.tentative_header_view(None, HardForkHeader(7, object()))
    with pytest.raises(UnsupportedEra):
        PL.apply_tentative_header_view(_v(7, 1), _st(CONWAY, 0))


@pytest.mark.parametrize("kind", ["regular", "EBB"])
def test_byron_get_header_and_header_to_is_ebb(kind: str) -> None:
    """``getHeader`` of a Byron ``HardForkBlock`` is Byron's (Byron/Ledger/Block.hs:154-174)
    and ``headerToIsEBB = toIsEBB . isJust . headerIsEBB`` (Block/Abstract.hs:175-176)
    is ``True`` for the EBB only (Byron/Ledger/Block.hs:183-189; M7.7.9c), on the
    vendored ``exampleBlock`` and ``exampleEBB`` goldens (100-slot epochs).
    """
    from pathlib import Path

    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.consensus.byron import serialisation as bs
    from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import hard_fork_block

    golden = (
        Path(__file__).resolve().parents[4]
        / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
        / f"Block_Byron_{kind}"
    )
    if not golden.is_file():
        pytest.skip("vendor/ouroboros-consensus is not checked out")
    byron = decode_full(
        0,
        "Byron",
        lambda d: bs.decode_byron_block(bs.ByronCodecConfig(100), d),
        golden.read_bytes(),
    )
    hdr = get_header(hard_fork_block(CardanoEra.BYRON, byron))
    assert hdr == HardForkHeader(CardanoEra.BYRON, bs.get_header(byron))
    assert header_to_is_ebb(hdr) is (kind == "EBB")


def test_a_shelley_header_is_never_an_ebb() -> None:
    """``headerIsEBB = const Nothing`` (Shelley/Ledger/Block.hs:226) through the HFC (Block.hs:73-76)."""
    for era in range(CardanoEra.SHELLEY, CardanoEra.CONWAY + 1):
        assert header_to_is_ebb(HardForkHeader(era, object())) is False
