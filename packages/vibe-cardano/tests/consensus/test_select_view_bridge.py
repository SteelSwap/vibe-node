"""The interim SelectView bridge and ChainDB's two tiebreak sites (plan module 3.5).

``vibe.cardano.consensus.shelley.select_view_bridge`` reads a stored block's
``SelectView`` with the legacy header decoder and feeds it to
``prefer_candidate_select_view``; ChainDB's ``add_block`` and
``_best_candidate_from`` use it on equal block numbers. The chain order itself
is checked against Haskell by
``tests/conformance/consensus/test_chain_order_vectors.py``; these tests pin
what the bridge reads from a header (which VRF, which era flavor) and that
ChainDB asks it, including Haskell's filter-then-sort over candidates.
"""

from __future__ import annotations

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, block_tag_of_era
from vibe.cardano.consensus.shelley.select_view_bridge import (
    chain_order_view_of_block,
    chain_order_view_of_raw_header,
    compare_block_views,
    prefer_block_view,
)
from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
from vibe.cardano.storage.chaindb import ChainDB, header_chain_order_view
from vibe.cardano.storage.immutable import ImmutableDB
from vibe.cardano.storage.immutable_db.api import BlockComponent, tuple_component
from vibe.cardano.storage.ledger import LedgerDB
from vibe.cardano.testing.chain_blocks import ZERO_HASH, open_volatile_db

H32 = b"\xab" * 32
SIG = b"\xcd" * 64
KES_SIG = b"\xcd" * 448


def _vrf(byte: int) -> bytes:
    return bytes([byte]) * 64


def _block(
    era: CardanoEra,
    *,
    block_no: int,
    slot: int,
    issuer: bytes = b"\x01" * 32,
    issue_no: int = 0,
    vrf: bytes,
    nonce_vrf: bytes = b"\xee" * 64,
    prev: bytes | None = H32,
) -> bytes:
    """A disk block ``[tag, block]`` whose header the legacy decoder reads
    (shelley.cddl / babbage.cddl); ``prev=None`` follows genesis.
    """
    head = [block_no, slot, prev, issuer, H32]
    tail = [512, H32, H32, issue_no, 0, SIG]
    if era >= CardanoEra.BABBAGE:
        body = [*head, [vrf, b"\x02" * 80], 512, H32, [H32, issue_no, 0, SIG], [9, 0]]
    else:
        body = [*head, [nonce_vrf, b"\x02" * 80], [vrf, b"\x02" * 80], *tail, 4, 0]
    return legacy_cbor.dumps([block_tag_of_era(era), [[body, KES_SIG], [], [], {}, []]])


def _view(cbor: bytes):
    v = chain_order_view_of_block(cbor)
    return lambda: v


def test_tpraos_tiebreak_uses_the_leader_vrf_not_the_nonce_vrf() -> None:
    blk = _block(CardanoEra.ALONZO, block_no=5, slot=10, vrf=_vrf(7), nonce_vrf=_vrf(1))
    view = chain_order_view_of_block(blk)
    assert view is not None and view.era is CardanoEra.ALONZO
    tv = view.select_view.sv_tiebreaker_view
    assert tv.ptv_tie_break_vrf == _vrf(7)
    assert (view.select_view.sv_block_no, tv.ptv_slot_no, tv.ptv_issue_no) == (5, 10, 0)


def test_praos_tiebreak_uses_the_single_vrf_result() -> None:
    blk = _block(CardanoEra.CONWAY, block_no=5, slot=10, issue_no=3, vrf=_vrf(7))
    view = chain_order_view_of_block(blk)
    assert view is not None and view.era is CardanoEra.CONWAY
    tv = view.select_view.sv_tiebreaker_view
    assert (tv.ptv_tie_break_vrf, tv.ptv_issue_no) == (_vrf(7), 3)


def test_byron_or_undecodable_tips_have_no_view_and_never_tiebreak() -> None:
    assert chain_order_view_of_block(None) is None
    assert chain_order_view_of_block(b"\x00junk") is None
    good = _view(_block(CardanoEra.CONWAY, block_no=5, slot=10, vrf=_vrf(1)))
    none = lambda: None  # noqa: E731
    assert not prefer_block_view(5, none, 5, good)
    assert not prefer_block_view(5, good, 5, none)
    assert prefer_block_view(5, none, 6, none)  # longer still wins
    assert compare_block_views(5, none, 5, good) == 0


@pytest.mark.parametrize(
    ("era", "switch"),
    [(CardanoEra.BABBAGE, True), (CardanoEra.CONWAY, False)],
)
def test_vrf_window_is_unrestricted_before_conway_and_5_slots_from_conway(
    era: CardanoEra, switch: bool
) -> None:
    """Forks 10 slots apart: the lower VRF wins before Conway, not from Conway."""
    ours = _view(_block(era, block_no=5, slot=100, vrf=_vrf(9)))
    cand = _view(_block(era, block_no=5, slot=110, issuer=b"\x02" * 32, vrf=_vrf(1)))
    assert prefer_block_view(5, ours, 5, cand) is switch


def test_cross_era_tie_uses_the_later_era_flavor() -> None:
    """SameTiebreakerAcrossEras: Babbage tip vs Conway candidate is Restricted 5."""
    ours = _view(_block(CardanoEra.BABBAGE, block_no=5, slot=100, vrf=_vrf(9)))
    cand = _view(_block(CardanoEra.CONWAY, block_no=5, slot=110, vrf=_vrf(1)))
    assert not prefer_block_view(5, ours, 5, cand)
    near = _view(_block(CardanoEra.CONWAY, block_no=5, slot=102, vrf=_vrf(1)))
    assert prefer_block_view(5, ours, 5, near)


def test_same_issuer_same_slot_higher_issue_no_wins_over_vrf() -> None:
    ours = _view(_block(CardanoEra.CONWAY, block_no=5, slot=100, issue_no=1, vrf=_vrf(1)))
    cand = _view(_block(CardanoEra.CONWAY, block_no=5, slot=100, issue_no=2, vrf=_vrf(9)))
    assert prefer_block_view(5, ours, 5, cand)
    assert not prefer_block_view(5, cand, 5, ours)


# --------------------------------------------------------------------------
# ChainDB uses it
# --------------------------------------------------------------------------


@pytest.fixture
def chain_db(tmp_path):
    db = ChainDB(ImmutableDB(base_dir=tmp_path / "imm"), open_volatile_db(), LedgerDB(k=10), k=10)
    db.start_chain_sel_runner()
    yield db
    db.stop_chain_sel_runner()


_HASHES: dict[int, bytes] = {0: ZERO_HASH}
"""Test-local block names -> the hash of the block's header bytes."""


def _hash(n: int) -> bytes:
    return _HASHES[n]


def _add(db: ChainDB, n: int, pred: int, *, block_no: int, slot: int, vrf: bytes, era=None):
    era = era or CardanoEra.CONWAY
    prev = None if pred == 0 else _hash(pred)
    raw = _block(era, block_no=block_no, slot=slot, issuer=bytes([n]) * 32, vrf=vrf, prev=prev)
    hdr = decode_cardano_disk_block(raw).header
    _HASHES[n] = hdr.hash
    return db.add_block(
        slot=slot,
        block_hash=hdr.hash,
        predecessor_hash=_hash(pred),
        block_number=block_no,
        cbor_bytes=raw,
        header_cbor=[6, legacy_cbor.CBORTag(24, hdr.raw)],
        vrf_output=vrf,
    )


@pytest.mark.parametrize("era", [CardanoEra.ALONZO, CardanoEra.BABBAGE, CardanoEra.CONWAY])
def test_stored_header_view_equals_the_block_view(era: CardanoEra) -> None:
    """What ChainDB reads from the VolatileDB (``GetNestedCtxt``, ``GetRawHeader``)
    gives the view the whole block gives.
    """
    raw = _block(era, block_no=5, slot=10, issue_no=2, vrf=_vrf(7), nonce_vrf=_vrf(1), prev=None)
    vol = open_volatile_db()
    blk = decode_cardano_disk_block(raw)
    vol.put_block(blk)
    view = tuple_component(BlockComponent.GET_NESTED_CTXT, BlockComponent.GET_RAW_HEADER)
    ctxt, raw_header = vol.get_block_component(view, blk.header.hash)
    stored = header_chain_order_view(ctxt, raw_header)
    assert stored is not None
    assert stored == chain_order_view_of_block(raw)
    assert stored == chain_order_view_of_raw_header(raw_header, era)
    assert stored.select_view.sv_tiebreaker_view.ptv_tie_break_vrf == _vrf(7)
    assert header_chain_order_view(object(), raw_header) is None
    assert chain_order_view_of_raw_header(raw_header, CardanoEra.BYRON) is None
    assert chain_order_view_of_raw_header(b"\x00junk", era) is None


async def test_chaindb_switches_on_a_lower_vrf_two_slots_apart(chain_db) -> None:
    _add(chain_db, 1, 0, block_no=1, slot=1, vrf=_vrf(1))
    _add(chain_db, 2, 1, block_no=2, slot=10, vrf=_vrf(9))
    result = _add(chain_db, 3, 1, block_no=2, slot=12, vrf=_vrf(2))
    assert result.adopted
    assert (await chain_db.get_tip())[1] == _hash(3)


async def test_chaindb_keeps_its_tip_ten_slots_apart_from_conway(chain_db) -> None:
    """The old inline ``cand_vrf < tip_vrf`` switched here; Haskell does not."""
    _add(chain_db, 1, 0, block_no=1, slot=1, vrf=_vrf(1))
    _add(chain_db, 2, 1, block_no=2, slot=10, vrf=_vrf(9))
    result = _add(chain_db, 3, 1, block_no=2, slot=20, vrf=_vrf(2))
    assert not result.adopted
    assert (await chain_db.get_tip())[1] == _hash(2)


async def test_chaindb_keeps_its_tip_ten_slots_apart_before_conway_only_if_vrf_higher(
    chain_db,
) -> None:
    babbage = CardanoEra.BABBAGE
    _add(chain_db, 1, 0, block_no=1, slot=1, vrf=_vrf(1), era=babbage)
    _add(chain_db, 2, 1, block_no=2, slot=10, vrf=_vrf(5), era=babbage)
    assert not _add(chain_db, 3, 1, block_no=2, slot=20, vrf=_vrf(6), era=babbage).adopted
    assert _add(chain_db, 4, 1, block_no=2, slot=20, vrf=_vrf(4), era=babbage).adopted
    assert (await chain_db.get_tip())[1] == _hash(4)


async def test_chaindb_filters_candidates_by_preference_before_sorting(chain_db) -> None:
    """Haskell's ChainSel filters by ``preferCandidate``, then sorts by ``Ord``.

    Tip t at slot 6. Candidate a (slot 0, lowest VRF) is the ``Ord`` maximum
    but is 6 slots from t, outside Conway's 5-slot window, so it is not
    preferred. Candidate b (slot 3) is preferred. Haskell adopts b; taking the
    ``Ord`` maximum first (or the old inline ``cand_vrf < tip_vrf``) picks a.
    The same shape as Praos/Common.hs:213-228's non-transitivity example.
    """
    _add(chain_db, 1, 0, block_no=1, slot=0, vrf=_vrf(0x50))
    # Tip: block_no 2 at slot 6.
    _add(chain_db, 6, 1, block_no=2, slot=6, vrf=_vrf(0x30))
    # a: slot 0 is 6 slots from the tip, outside the window; VRF lowest of all.
    assert not _add(chain_db, 7, 1, block_no=2, slot=0, vrf=_vrf(0x10)).adopted
    # b: slot 3, inside the window, VRF lower than the tip's but higher than a's.
    result = _add(chain_db, 8, 1, block_no=2, slot=3, vrf=_vrf(0x20))
    assert result.adopted
    assert (await chain_db.get_tip())[1] == _hash(8)
