"""The Shelley and Cardano diffusion-pipelining criteria, transcribed from Haskell (m7.6.6b).

Haskell sources (ouroboros-consensus 5.5.0.0):

* ``SDP`` = ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Node/DiffusionPipelining.hs:
  the instance's three methods (SDP:84-111);
* ``CT`` = ouroboros-consensus-cardano/test/cardano-test/Test/Consensus/Cardano/DiffusionPipelining.hs:
  ``prop_cardanoDiffusionPipeliningSubsequenceConsistency`` and its
  ``GenTentativeHeaderViews`` generators (CT:47-102);
* ``TL`` = ouroboros-consensus/src/unstable-consensus-testlib/Test/Ouroboros/Consensus/DiffusionPipelining.hs:
  ``prop_diffusionPipeliningSubsequenceConsistency`` (TL:15-44).

The header views are read from Haskell-written headers: a Conway (Praos)
header of the preview fixtures (``tests/fixtures/praos/preview``) and an
Alonzo (TPraos) header of the preview ImmutableDB chunk
``tests/fixtures/haskell-db/preview/immutable/00000.chunk``.

The property runs under Hypothesis with a fixed seed (``derandomize``), so it
is deterministic and can run on Antithesis as is. Haskell's ``CardanoBlock``
also has the Dijkstra era; vibe stops at Conway (``UnsupportedEra``), so the
generator covers eras 0 to 6.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
from vibe.cardano.consensus.hardfork.cardano.chain_sel import (
    CARDANO_DIFFUSION_PIPELINING,
    compare_byron_select_views,
)
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.combinator.diffusion_pipelining import (
    OneEraTentativeHeaderView,
)
from vibe.cardano.consensus.protocol.abstract import SelectView
from vibe.cardano.consensus.protocol.pbft import PBftTiebreakerView
from vibe.cardano.consensus.shelley.block import mk_shelley_header
from vibe.cardano.consensus.shelley.diffusion_pipelining import (
    SHELLEY_DIFFUSION_PIPELINING,
    HotIdentity,
    ShelleyTentativeHeaderState,
    ShelleyTentativeHeaderView,
)
from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core.keys import hash_key
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.protocol.praos.header import decode_header
from vibe.cardano.protocol.tpraos.header import BHeader, decode_bheader

ROOT = Path(__file__).resolve().parents[4]
PREVIEW = ROOT / "packages/vibe-cardano/tests/fixtures/praos/preview"
IMMUTABLE = ROOT / "packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable"

PL = SHELLEY_DIFFUSION_PIPELINING
A = HotIdentity(KeyHash(bytes(28)), 3)
B = HotIdentity(KeyHash(bytes([1]) * 28), 0)


def _apply(view: ShelleyTentativeHeaderView, st_: ShelleyTentativeHeaderState) -> Any:
    return PL.apply_tentative_header_view(view, st_)


# ---------------------------------------------------------------------------
# applyTentativeHeaderView, branch by branch (SDP:95-111)
# ---------------------------------------------------------------------------


def test_initial_state_accepts_any_header() -> None:
    """``initialTentativeHeaderState = ShelleyTentativeHeaderState Origin Set.empty`` (SDP:84-85):
    ``NotOrigin bno`` is above ``Origin``, so the ``GT`` branch resets (SDP:107-111).
    """
    st0 = PL.initial_tentative_header_state()
    assert st0 == ShelleyTentativeHeaderState(ORIGIN, frozenset())
    for bno in (0, 1, 2**64 - 1):
        assert _apply(ShelleyTentativeHeaderView(bno, A), st0) == ShelleyTentativeHeaderState(
            bno, frozenset({A})
        )


def test_lower_block_number_is_refused() -> None:
    """``LT -> Nothing`` (SDP:101)."""
    st_ = ShelleyTentativeHeaderState(10, frozenset({A}))
    assert _apply(ShelleyTentativeHeaderView(9, B), st_) is None
    assert _apply(ShelleyTentativeHeaderView(0, A), st_) is None


def test_equal_block_number_new_identity_is_inserted() -> None:
    """``EQ``, ``hdrIdentity `Set.notMember` badIdentities``: insert (SDP:102-106)."""
    st_ = ShelleyTentativeHeaderState(10, frozenset({A}))
    assert _apply(ShelleyTentativeHeaderView(10, B), st_) == ShelleyTentativeHeaderState(
        10, frozenset({A, B})
    )


def test_equal_block_number_known_identity_is_refused() -> None:
    """``EQ`` and the identity already sent a trap at this block number: ``guard`` fails (SDP:103)."""
    st_ = ShelleyTentativeHeaderState(10, frozenset({A, B}))
    assert _apply(ShelleyTentativeHeaderView(10, A), st_) is None
    assert _apply(ShelleyTentativeHeaderView(10, B), st_) is None


def test_higher_block_number_resets_to_a_singleton() -> None:
    """``GT``: the new block number with only this identity (SDP:107-111)."""
    st_ = ShelleyTentativeHeaderState(10, frozenset({A, B}))
    assert _apply(ShelleyTentativeHeaderView(11, A), st_) == ShelleyTentativeHeaderState(
        11, frozenset({A})
    )


def test_a_new_opcert_is_a_new_identity() -> None:
    """The issue number is part of the identity (SDP:33-37): the owner of a compromised
    opcert issues one with an incremented counter and is pipelined again.
    """
    st_ = ShelleyTentativeHeaderState(10, frozenset({A}))
    renewed = HotIdentity(A.hi_issuer, A.hi_issue_no + 1)
    assert renewed != A
    assert _apply(ShelleyTentativeHeaderView(10, renewed), st_) == ShelleyTentativeHeaderState(
        10, frozenset({A, renewed})
    )


# ---------------------------------------------------------------------------
# tentativeHeaderView of Haskell-written headers (SDP:87-93)
# ---------------------------------------------------------------------------


def _read(path: Path) -> bytes:
    if not path.is_file():
        pytest.skip(f"{path.name} not checked out")
    return path.read_bytes()


def _conway_header() -> Any:
    return decode_header(VersionedDecoder(_read(PREVIEW / "headers_89765263_89771093.cbor"), 9))


def _alonzo_header() -> BHeader:
    """The second header of preview chunk 00000 (Alonzo, disk tag 5), cut out by its secondary entry."""
    data = _read(IMMUTABLE / "00000.chunk")
    sec = _read(IMMUTABLE / "00000.secondary")
    e = sec[56:112]  # Secondary.Entry: block offset, header offset, header size, ...
    block_offset = int.from_bytes(e[0:8])
    header_offset = int.from_bytes(e[8:10])
    size = int.from_bytes(e[10:12])
    assert data[block_offset : block_offset + 2] == b"\x82\x05"
    raw = data[block_offset + header_offset : block_offset + header_offset + size]
    return decode_full(ERA_PROT_VER_LOW["Alonzo"], "BHeader", decode_bheader, raw)


def test_tentative_header_view_of_a_conway_header() -> None:
    raw = _conway_header()
    view = PL.tentative_header_view(None, mk_shelley_header(raw))
    body = raw.body
    assert view == ShelleyTentativeHeaderView(
        body.block_no, HotIdentity(hash_key(body.issuer_vk), body.ocert.n)
    )
    assert len(view.identity.hi_issuer) == 28


def test_tentative_header_view_of_an_alonzo_tpraos_header() -> None:
    """``pHeaderIssuer = bheaderVk . bhbody`` and ``pHeaderIssueNo = ocertN . bheaderOCert .
    bhbody`` (TPraos.hs:131-132) on a TPraos header.
    """
    raw = _alonzo_header()
    hdr = mk_shelley_header(raw)  # type: ignore[arg-type]
    view = PL.tentative_header_view(None, hdr)
    body = raw.body
    assert view == ShelleyTentativeHeaderView(
        body.block_no, HotIdentity(hash_key(body.issuer_vk), body.ocert.n)
    )
    assert view.block_no == 1  # the second block of preview


# ---------------------------------------------------------------------------
# prop_cardanoDiffusionPipeliningSubsequenceConsistency (CT:47-102, TL:15-44)
# ---------------------------------------------------------------------------

WORD64 = st.integers(min_value=0, max_value=2**64 - 1)


@st.composite
def _byron_views(draw: Any) -> list[Any]:
    """``nubOrd . sort <$> listOf (SelectView bno (PBftTiebreakerView isEBB))`` (CT:79-84)."""
    pairs = draw(st.lists(st.tuples(WORD64, st.booleans()), max_size=8))
    views = [SelectView(bno, PBftTiebreakerView(ebb)) for bno, ebb in set(pairs)]
    from functools import cmp_to_key

    return sorted(views, key=cmp_to_key(compare_byron_select_views))


@st.composite
def _shelley_views(draw: Any) -> list[ShelleyTentativeHeaderView]:
    """``GenTentativeHeaderViews (ShelleyBlock proto era)`` (CT:86-102): ordered distinct
    block numbers, up to 5 issuers with 1 or 2 consecutive issue numbers each, and per
    block number a shuffled sublist of those identities.
    """
    bnos = sorted(set(draw(st.lists(WORD64, max_size=6))))
    issuers = list(dict.fromkeys(draw(st.lists(st.binary(min_size=28, max_size=28), max_size=5))))
    identities = []
    for issuer in issuers:
        n = draw(st.sampled_from([1, 2]))
        first = draw(st.integers(min_value=0, max_value=2**64 - 2))
        identities += [HotIdentity(KeyHash(issuer), first + k) for k in range(n)]
    out = []
    for bno in bnos:
        chosen = [i for i in identities if draw(st.booleans())]
        out += [ShelleyTentativeHeaderView(bno, i) for i in draw(st.permutations(chosen))]
    return out


@st.composite
def _cardano_views(draw: Any) -> list[OneEraTentativeHeaderView]:
    """``GenTentativeHeaderViews (HardForkBlock xs)`` (CT:63-77): every era's list, in era
    order, injected into its era.
    """
    out = [OneEraTentativeHeaderView(CardanoEra.BYRON, v) for v in draw(_byron_views())]
    for era in range(CardanoEra.SHELLEY, CardanoEra.CONWAY + 1):
        out += [OneEraTentativeHeaderView(era, v) for v in draw(_shelley_views())]
    return out


def _satisfies(views: list[OneEraTentativeHeaderView]) -> bool:
    """``satisfyPipeliningCriterion`` (TL:34-44): every view applies, from the initial state."""
    pl = CARDANO_DIFFUSION_PIPELINING
    s = pl.initial_tentative_header_state()
    for v in views:
        s = pl.apply_tentative_header_view(v, s)
        if s is None:
            return False
    return True


@settings(derandomize=True, max_examples=300, deadline=None)
@given(data=st.data())
def test_cardano_pipelining_is_consistent_under_subsequences(data: Any) -> None:
    """The generated list satisfies the criterion (``assert``), and so does every sublist
    of it (``forAllShrink (sublistOf thvs)``), TL:23-32.
    """
    views = data.draw(_cardano_views())
    assert _satisfies(views)
    keep = data.draw(st.lists(st.booleans(), min_size=len(views), max_size=len(views)))
    assert _satisfies([v for v, k in zip(views, keep, strict=True) if k])


# ---------------------------------------------------------------------------
# tiebreakerView of both protocol headers (Shelley/Ledger/Protocol.hs:32-41)
# ---------------------------------------------------------------------------


def test_tiebreaker_view_of_a_tpraos_header_uses_the_leader_vrf() -> None:
    """TPraos ``pTieBreakVRFValue = certifiedOutput . bheaderL . bhbody`` (TPraos.hs:133-139):
    the leader VRF, not the nonce VRF ``bheaderEta``.
    """
    from vibe.cardano.consensus.shelley.block import select_view, tiebreaker_view

    raw = _alonzo_header()
    hdr = mk_shelley_header(raw)  # type: ignore[arg-type]
    body = raw.body
    tv = tiebreaker_view(hdr)
    assert tv.ptv_slot_no == body.slot_no
    assert tv.ptv_issuer == body.issuer_vk
    assert tv.ptv_issue_no == body.ocert.n
    assert tv.ptv_tie_break_vrf == body.leader.output
    assert tv.ptv_tie_break_vrf != body.eta.output
    assert select_view(hdr) == SelectView(body.block_no, tv)


def test_tiebreaker_view_of_a_praos_header_uses_the_vrf_result() -> None:
    """Praos ``pTieBreakVRFValue = certifiedOutput . hbVrfRes . headerBody`` (Praos.hs:142)."""
    from vibe.cardano.consensus.shelley.block import select_view, tiebreaker_view

    raw = _conway_header()
    hdr = mk_shelley_header(raw)
    body = raw.body
    tv = tiebreaker_view(hdr)
    assert (tv.ptv_slot_no, tv.ptv_issuer, tv.ptv_issue_no) == (
        body.slot_no,
        body.issuer_vk,
        body.ocert.n,
    )
    assert tv.ptv_tie_break_vrf == body.vrf_res.output
    assert select_view(hdr) == SelectView(body.block_no, tv)
