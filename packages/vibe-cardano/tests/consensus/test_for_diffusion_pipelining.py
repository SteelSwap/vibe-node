"""``mkForDiffusionPipelining`` over the Cardano block's pipelining criterion (m7.6.9c).

Haskell: ``mkForDiffusionPipelining``
(ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:64-87)
over ``BlockSupportsDiffusionPipelining (CardanoBlock c)``
(HardFork/Combinator/Node/DiffusionPipelining.hs:61-123, m7.6.6b). The two
branches: a header that satisfies the criterion from the shared state advances
it and punishes nobody (``Just st'``); one that does not leaves the state and
enacts the wrapped punishment with the same ``Invalidity`` (``Nothing``).

The seeded property drives the branches with 6.6b's
``prop_cardanoDiffusionPipeliningSubsequenceConsistency`` generator
(Test/Consensus/Cardano/DiffusionPipelining.hs:47-102,
Test/Ouroboros/Consensus/DiffusionPipelining.hs:15-44): every sublist of a
generated list satisfies the criterion, so wrapping each of its headers' punishments
in turn punishes nobody; giving any one of them a second time punishes exactly
that second one, whichever ``Invalidity`` it carries.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.consensus.hardfork.cardano.chain_sel import CARDANO_DIFFUSION_PIPELINING
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
from vibe.cardano.consensus.shelley.block import mk_shelley_header
from vibe.cardano.storage.chain_db.api import Invalidity
from vibe.cardano.storage.chain_db.invalid_block_punishment import mk_for_diffusion_pipelining

from .test_shelley_diffusion_pipelining import _cardano_views, _conway_header


class _Recorded:
    """A punishment that records each enactment."""

    def __init__(self) -> None:
        self.enacted: list[Invalidity] = []

    async def enact(self, invalidity: Invalidity) -> None:
        self.enacted.append(invalidity)


class _ViewIsTheHeader:
    """The Cardano criterion with the header standing for its own ``tentativeHeaderView``.

    The generator gives views, not headers; ``initialTentativeHeaderState`` and
    ``applyTentativeHeaderView`` are the Cardano instance's.
    """

    def initial_tentative_header_state(self) -> Any:
        return CARDANO_DIFFUSION_PIPELINING.initial_tentative_header_state()

    def tentative_header_view(self, _bcfg: Any, hdr: Any) -> Any:
        return hdr

    def apply_tentative_header_view(self, view: Any, st_: Any) -> Any:
        return CARDANO_DIFFUSION_PIPELINING.apply_tentative_header_view(view, st_)


def _enact(p: Any, invalidity: Invalidity) -> None:
    asyncio.run(p.enact(invalidity))


def test_a_conway_header_once_is_forgiven_twice_is_punished() -> None:
    """On a Haskell-written Conway header through the real ``tentativeHeaderView``.

    The first pipelined invalid header of a block number and hot key satisfies
    the criterion (``initialTentativeHeaderState`` accepts any, SDP:95-111); the
    same header again does not (same block number, known identity), so the
    second enactment punishes, with the ``Invalidity`` given.
    """
    hdr = HardForkHeader(CardanoEra.CONWAY, mk_shelley_header(_conway_header()))
    wrap = mk_for_diffusion_pipelining(CARDANO_DIFFUSION_PIPELINING)
    first, second = _Recorded(), _Recorded()
    _enact(wrap(None, hdr, first), Invalidity.BlockItself)
    assert first.enacted == []
    _enact(wrap(None, hdr, second), Invalidity.BlockPrefix)
    assert second.enacted == [Invalidity.BlockPrefix]
    # A refused header leaves the state: it is refused again, and punished again.
    _enact(wrap(None, hdr, second), Invalidity.BlockItself)
    assert second.enacted == [Invalidity.BlockPrefix, Invalidity.BlockItself]


def test_each_allocation_has_its_own_state() -> None:
    """``newTVar`` per ``mkForDiffusionPipelining``: a second allocation starts afresh."""
    hdr = HardForkHeader(CardanoEra.CONWAY, mk_shelley_header(_conway_header()))
    a = mk_for_diffusion_pipelining(CARDANO_DIFFUSION_PIPELINING)
    b = mk_for_diffusion_pipelining(CARDANO_DIFFUSION_PIPELINING)
    p = _Recorded()
    _enact(a(None, hdr, p), Invalidity.BlockItself)
    _enact(b(None, hdr, p), Invalidity.BlockItself)
    assert p.enacted == []
    _enact(a(None, hdr, p), Invalidity.BlockItself)
    assert p.enacted == [Invalidity.BlockItself]


def test_the_state_only_moves_when_a_punishment_is_enacted() -> None:
    """Building the wrapped punishment reads nothing: the transaction runs in ``enact``."""
    hdr = HardForkHeader(CardanoEra.CONWAY, mk_shelley_header(_conway_header()))
    wrap = mk_for_diffusion_pipelining(CARDANO_DIFFUSION_PIPELINING)
    p = _Recorded()
    built = [wrap(None, hdr, p) for _ in range(3)]
    _enact(built[2], Invalidity.BlockItself)
    _enact(built[0], Invalidity.BlockItself)
    assert p.enacted == [Invalidity.BlockItself]


@settings(derandomize=True, max_examples=300, deadline=None)
@given(data=st.data())
def test_branches_follow_the_cardano_subsequence_property(data: Any) -> None:
    """Every sublist of a generated list is forgiven in full; a repeat is punished."""
    views = data.draw(_cardano_views())
    keep = data.draw(st.lists(st.booleans(), min_size=len(views), max_size=len(views)))
    sub = [v for v, k in zip(views, keep, strict=True) if k]
    wrap = mk_for_diffusion_pipelining(_ViewIsTheHeader())
    forgiven = _Recorded()
    for v in sub:
        _enact(wrap(None, v, forgiven), Invalidity.BlockItself)
    assert forgiven.enacted == []
    if not sub:
        return
    again = data.draw(st.sampled_from(sub))
    invalidity = data.draw(st.sampled_from(list(Invalidity)))
    punished = _Recorded()
    _enact(wrap(None, again, punished), invalidity)
    assert punished.enacted == [invalidity]


@pytest.mark.parametrize("invalidity", list(Invalidity))
def test_the_wrapped_punishment_gets_the_invalidity(invalidity: Invalidity) -> None:
    hdr = HardForkHeader(CardanoEra.CONWAY, mk_shelley_header(_conway_header()))
    wrap = mk_for_diffusion_pipelining(CARDANO_DIFFUSION_PIPELINING)
    _enact(wrap(None, hdr, _Recorded()), Invalidity.BlockItself)
    p = _Recorded()
    _enact(wrap(None, hdr, p), invalidity)
    assert p.enacted == [invalidity]
