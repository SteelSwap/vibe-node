"""``Ouroboros.Consensus.HeaderValidation`` (m7.3.8a) against Haskell-written data.

Evidence, strongest first:

* **Golden bytes** (Haskell 11.2.4's own golden files and a snapshot an
  11.2.4 node wrote): the ``HeaderState`` slice ``[WithOrigin annTip,
  chainDepState]`` of ``cardano/disk/ExtLedgerState_{Shelley..Conway}`` and of
  the devnet LedgerDB snapshot decodes and re-encodes byte for byte (the
  ``AnnTip_*`` files themselves are in ``test_codec_goldens.py``).
* **Haskell verdicts already given**: three complete Conway ImmutableDB chunks
  written by an 11.2.4 node (``tests/fixtures/haskell-db/preview/immutable``).
  Every header hashes to its secondary-index hash, and the generic envelope
  (block number, slot, previous hash, checkpoints) accepts the whole chain,
  which Haskell adopted.
* **Supporting only** (plan rule 6): crafted mutations of those real headers
  give the ``HeaderEnvelopeError`` constructor ``validateEnvelope``'s code
  gives (the Haskell-computed verdicts for the same mutations are the
  ``validate_header`` ledger-oracle op, pending the oracle image queue), and
  a port of ``Test/Consensus/HeaderValidation.hs``'s checkpoint properties.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, Version
from vibe.cardano.consensus import header_validation as hv
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.hardfork.combinator.block import OneEraTipInfo
from vibe.cardano.consensus.ledger.extended import TopLevelConfig
from vibe.cardano.consensus.protocol.praos import PraosState
from vibe.cardano.consensus.shelley.block import (
    ShelleyHeader,
    header_block_no,
    header_hash,
    header_prev_hash,
    header_slot,
    mk_shelley_header,
)
from vibe.cardano.ledger.core.state_codec import UndecodedTerm
from vibe.cardano.network.block import (
    GENESIS_HASH,
    ORIGIN,
    BlockHash,
    ChainHash,
    HeaderFields,
    Point,
)
from vibe.cardano.protocol.praos.header import decode_header

ROOT = Path(__file__).resolve().parents[4]
TESTS = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
IMMUTABLE = TESTS / "fixtures/haskell-db/preview/immutable"
DEVNET = ROOT / "tests/conformance/vectors/ledger/devnet-conway"

#: The example ``AnnTip`` of the Shelley-based golden examples:
#: ``AnnTip (SlotNo 14) (BlockNo 6) hash`` (ouroboros-consensus-cardano
#: unstable-shelley-testlib Test/Consensus/Shelley/Examples.hs:192-197).
EXAMPLE_HASH = bytes.fromhex("03170a2e7597b7b7e3d84c05391d139a62b157e78786d8c082f29dcf4c111314")

NO_CHECKPOINTS = TopLevelConfig(None, None, None, None, None, {})


def _read(path: Path) -> bytes:
    if not path.exists():
        pytest.fail(f"{path.relative_to(ROOT)} missing: run git submodule update --init")
    return path.read_bytes()


def _header_state_slice(ext_ledger_state: bytes, prefix: int = 0) -> bytes:
    """Item 2 of ``[ledgerState, headerState, perasState]`` (Extended.hs:411-438)."""
    d = VersionedDecoder(ext_ledger_state, Version(2))
    for _ in range(prefix):  # the LedgerDB snapshot's [version, state] wrapper
        d.decode_list_len()
        d.decode_word64()
    assert d.decode_list_len() == 3
    d.skip_term()
    _, raw = d.with_slice(lambda d: d.skip_term())
    return bytes(raw)


def _round_trip(raw: bytes) -> hv.HeaderState[Any]:
    st_ = hv.decode_header_state(
        sd.decode_disk_chain_dep_state, raw, decode_ann_tip=sd.decode_disk_ann_tip
    )
    again = hv.encode_header_state(
        sd.encode_disk_chain_dep_state, st_, encode_ann_tip=sd.encode_disk_ann_tip
    )
    assert again == raw
    return st_


# ---------------------------------------------------------------------------
# Golden bytes
# ---------------------------------------------------------------------------

_ERAS = {"Shelley": 1, "Allegra": 2, "Mary": 3, "Alonzo": 4, "Babbage": 5, "Conway": 6}


@pytest.mark.golden
@pytest.mark.parametrize("era", list(_ERAS))
def test_header_state_of_ext_ledger_state_golden(era: str) -> None:
    """``encodeHeaderState encodeChainDepState encodeAnnTip`` (HeaderValidation.hs:728-750),
    with the hard fork ``AnnTip`` and ``HardForkChainDepState`` disk codecs.

    The example's header state is ``genesisHeaderState chainDepState``
    (Test/Consensus/Shelley/Examples.hs:212-213), so the tip is ``Origin``; the
    ``NotOrigin`` tip is the devnet snapshot below and the ``AnnTip_*`` goldens.
    """
    raw = _header_state_slice(_read(GOLDEN / f"ExtLedgerState_{era}"))
    st_ = _round_trip(raw)
    assert st_.header_state_tip == ORIGIN
    assert hv.header_state_point(st_) == ORIGIN
    chain_dep = st_.header_state_chain_dep
    assert chain_dep.era.value == _ERAS[era]
    if era in ("Babbage", "Conway"):
        assert isinstance(chain_dep.current.current_state, PraosState)
    else:  # TPraosState: DEFER-LOW (m7.3.18), kept as its bytes
        assert isinstance(chain_dep.current.current_state, UndecodedTerm)


@pytest.mark.golden
@pytest.mark.parametrize("era", list(_ERAS))
def test_cardano_ann_tip_golden_fields(era: str) -> None:
    """``AnnTip (SlotNo 14) (BlockNo 6) hash`` in era ``era``, injected into the NS
    (Test/Consensus/Cardano/Examples.hs:211).
    """
    tip = sd.decode_disk_ann_tip(_read(GOLDEN / f"AnnTip_{era}"))
    assert tip == hv.AnnTip(14, 6, OneEraTipInfo(_ERAS[era], EXAMPLE_HASH))
    assert hv.ann_tip_point(tip) == Point(14, EXAMPLE_HASH)
    st_ = hv.HeaderState(tip, None)
    assert hv.header_state_block_no(st_) == 6


@pytest.mark.golden
def test_header_state_of_devnet_snapshot() -> None:
    """The ``HeaderState`` in a LedgerDB snapshot an 11.2.4 node wrote: the tip is the
    snapshot's own tip (slot 1349) and the bytes round-trip.
    """
    meta = json.loads(_read(DEVNET / "chain.json"))
    state = _read(DEVNET / "snapshot" / meta["snapshot"] / "state")
    st_ = _round_trip(_header_state_slice(state, prefix=1))
    tip = st_.header_state_tip
    assert tip.ann_tip_slot_no == meta["tip_slot"]
    assert hv.ann_tip_hash(tip).hex() == meta["tip_hash"]
    assert tip.ann_tip_info.era_index == 6
    assert isinstance(st_.header_state_chain_dep.current.current_state, PraosState)


def test_header_state_origin_codec() -> None:
    """``encodeWithOrigin`` of ``Origin`` is ``encodeMaybe Nothing``: the empty list."""
    st_ = hv.genesis_header_state(b"\x80")
    raw = hv.encode_header_state(lambda b: b, st_)
    assert raw == bytes.fromhex("828080")
    assert hv.decode_header_state(lambda b: b, raw) == st_


@pytest.mark.parametrize("bad", ["8382830e5820" + "00" * 32 + "0680", "8282808080"])
def test_header_state_decoder_rejects_bad_lengths(bad: str) -> None:
    """``enforceSize "HeaderState" 2`` and ``decodeMaybe``'s list of 0 or 1."""
    with pytest.raises(Exception, match="HeaderState"):
        hv.decode_header_state(lambda b: b, bytes.fromhex(bad))


# ---------------------------------------------------------------------------
# Haskell-written chain: hashes and the generic envelope
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _EnvelopeOnly(ShelleyHeader):
    """A Shelley header whose block-specific checks (plan module 3.8b) are skipped,
    so the generic ``validateEnvelope`` checks can run alone.
    """

    def additional_envelope_checks(self, cfg: object, ledger_view: object) -> None:
        return None


def _chain() -> list[tuple[ShelleyHeader, bytes]]:
    out = []
    for chunk in (30380, 30381, 30382):
        data = _read(IMMUTABLE / f"{chunk:05d}.chunk")
        sec = _read(IMMUTABLE / f"{chunk:05d}.secondary")
        for i in range(0, len(sec), 56):  # Secondary.Entry (Secondary.hs:60-104)
            e = sec[i : i + 56]
            start = int.from_bytes(e[0:8]) + int.from_bytes(e[8:10])
            raw = data[start : start + int.from_bytes(e[10:12])]
            hdr = decode_full(ERA_PROT_VER_LOW["Conway"], "Header", decode_header, raw)
            out.append((mk_shelley_header(hdr), e[16:48]))
    return out


@pytest.fixture(scope="module")
def chain() -> list[ShelleyHeader]:
    return [h for h, _ in _chain()]


def _envelope_only(h: ShelleyHeader) -> _EnvelopeOnly:
    return _EnvelopeOnly(h.shelley_header_raw, h.shelley_header_hash)


@pytest.mark.golden
def test_shelley_header_hash_is_the_immutable_db_hash() -> None:
    """``mkShelleyHeader``/``headerFieldHash`` = ``pHeaderHash`` (Ledger/Block.hs:228-247):
    the hash Haskell wrote into each secondary-index entry.
    """
    pairs = _chain()
    assert len(pairs) == 460
    for h, index_hash in pairs:
        assert h.shelley_header_hash == index_hash
        assert header_hash(h) == index_hash
        assert h.get_tip_info() == index_hash
        f = h.get_header_fields()
        assert f == HeaderFields(header_slot(h), header_block_no(h), index_hash)
        assert hv.get_ann_tip(h) == hv.AnnTip(f.slot, f.block_no, index_hash)


@pytest.mark.golden
def test_generic_envelope_accepts_the_haskell_chain(chain: list[ShelleyHeader]) -> None:
    """Each header is a valid successor of the one before it; Haskell adopted all 460."""
    for prev, hdr in zip(chain, chain[1:], strict=False):
        assert header_prev_hash(hdr) == BlockHash(header_hash(prev))
        hv.validate_envelope(NO_CHECKPOINTS, None, hv.get_ann_tip(prev), _envelope_only(hdr))


def test_shelley_additional_envelope_checks_are_module_3_8b(chain: list[ShelleyHeader]) -> None:
    """The Praos ``envelopeChecks`` hook is a stub until plan module 3.8b, and its
    ``NotImplementedError`` is not wrapped as an envelope verdict.
    """
    with pytest.raises(NotImplementedError):
        hv.validate_envelope(NO_CHECKPOINTS, None, hv.get_ann_tip(chain[0]), chain[1])


# ---------------------------------------------------------------------------
# Crafted mutations (supporting; oracle verdicts pending)
# ---------------------------------------------------------------------------


def _tip(h: ShelleyHeader, **changes: Any) -> hv.AnnTip[bytes]:
    return replace(hv.get_ann_tip(h), **changes)


def test_unexpected_block_no(chain: list[ShelleyHeader]) -> None:
    prev, hdr = chain[10], _envelope_only(chain[11])
    tip = _tip(prev, ann_tip_block_no=prev.get_header_fields().block_no + 1000)
    with pytest.raises(hv.UnexpectedBlockNo) as e:
        hv.validate_envelope(NO_CHECKPOINTS, None, tip, hdr)
    assert e.value == hv.UnexpectedBlockNo(tip.ann_tip_block_no + 1, header_block_no(hdr))


def test_unexpected_slot_no_equal_slot(chain: list[ShelleyHeader]) -> None:
    """``minimumNextSlotNo = succ``: the same slot as the tip is rejected."""
    prev, hdr = chain[10], _envelope_only(chain[11])
    tip = _tip(prev, ann_tip_slot_no=header_slot(hdr))
    with pytest.raises(hv.UnexpectedSlotNo) as e:
        hv.validate_envelope(NO_CHECKPOINTS, None, tip, hdr)
    assert e.value == hv.UnexpectedSlotNo(header_slot(hdr) + 1, header_slot(hdr))


def test_unexpected_prev_hash(chain: list[ShelleyHeader]) -> None:
    prev, hdr = chain[10], _envelope_only(chain[11])
    tip = _tip(prev, ann_tip_info=bytes(32))
    with pytest.raises(hv.UnexpectedPrevHash) as e:
        hv.validate_envelope(NO_CHECKPOINTS, None, tip, hdr)
    assert e.value == hv.UnexpectedPrevHash(bytes(32), BlockHash(header_hash(prev)))


def test_first_block_from_origin(chain: list[ShelleyHeader]) -> None:
    """From ``Origin`` the block number must be ``expectedFirstBlockNo`` (0), checked
    before the slot and the previous hash.
    """
    hdr = _envelope_only(chain[11])
    with pytest.raises(hv.UnexpectedBlockNo) as e:
        hv.validate_envelope(NO_CHECKPOINTS, None, ORIGIN, hdr)
    assert e.value == hv.UnexpectedBlockNo(0, header_block_no(hdr))


def test_check_order_block_no_before_slot_before_prev_hash(chain: list[ShelleyHeader]) -> None:
    prev, hdr = chain[10], _envelope_only(chain[11])
    every = _tip(
        prev,
        ann_tip_block_no=0,
        ann_tip_slot_no=header_slot(hdr),
        ann_tip_info=bytes(32),
    )
    with pytest.raises(hv.UnexpectedBlockNo):
        hv.validate_envelope(NO_CHECKPOINTS, None, every, hdr)
    with pytest.raises(hv.UnexpectedSlotNo):
        hv.validate_envelope(
            NO_CHECKPOINTS, None, replace(every, ann_tip_block_no=header_block_no(hdr) - 1), hdr
        )


def test_checkpoint_mismatch_after_prev_hash(chain: list[ShelleyHeader]) -> None:
    prev, hdr = chain[10], _envelope_only(chain[11])
    bno = header_block_no(hdr)
    cfg = replace(NO_CHECKPOINTS, checkpoints={bno: bytes(32)})
    with pytest.raises(hv.CheckpointMismatch) as e:
        hv.validate_envelope(cfg, None, hv.get_ann_tip(prev), hdr)
    assert e.value == hv.CheckpointMismatch(bno, bytes(32), header_hash(hdr))
    # A matching checkpoint passes.
    ok = replace(NO_CHECKPOINTS, checkpoints={bno: header_hash(hdr)})
    hv.validate_envelope(ok, None, hv.get_ann_tip(prev), hdr)


# ---------------------------------------------------------------------------
# Test/Consensus/HeaderValidation.hs: the validateIfCheckpoint properties
# ---------------------------------------------------------------------------


class _NoOtherError(Exception):
    """``OtherHeaderEnvelopeError TestBlock = Void``."""


class _TestProtocol:
    """A protocol with ``ChainDepState = ()`` that accepts every header (``Bft`` in the
    Haskell test config, whose ``updateChainDepState`` on ``()`` never fails here).
    """

    def tick_chain_dep_state(self, cfg: object, lv: object, slot: int, s: object) -> object:
        return s

    def update_chain_dep_state(self, cfg: object, view: object, slot: int, t: object) -> object:
        return t

    def reupdate_chain_dep_state(self, cfg: object, view: object, slot: int, t: object) -> object:
        return ("reupdated", t)


class _ProtocolErr(Exception):
    pass


@dataclass(frozen=True, slots=True)
class _TestHeader(hv.BasicEnvelopeValidationDefaults):
    """``TestBlock``'s header: hash, slot, block number and previous hash
    (ouroboros-consensus unstable-consensus-testlib Test/Util/TestBlock.hs).
    """

    hash: bytes
    slot: int
    block_no: int
    prev: ChainHash

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(self.slot, self.block_no, self.hash)

    def header_prev_hash(self) -> ChainHash:
        return self.prev

    def get_tip_info(self) -> bytes:
        return self.hash

    @classmethod
    def other_header_envelope_error(cls) -> type[Exception]:
        return _NoOtherError

    @classmethod
    def block_protocol(cls) -> _TestProtocol:
        return _TestProtocol()

    @classmethod
    def protocol_validation_err(cls) -> type[Exception]:
        return _ProtocolErr

    def validate_view(self, block_cfg: object) -> object:
        return self


def _mk_test_block(n: int, h: int) -> _TestHeader:
    """``mkTestBlock (NonNegative n) h``: ``successorBlockWithPayload (TestHash (h :| replicate n h))
    (n + 1)``, so block number ``n`` at slot ``n + 1`` with a hash of ``n + 1`` words.
    """
    hash_ = b"".join(x.to_bytes(8, "big") for x in [h] * (n + 1))
    prev = GENESIS_HASH if n == 0 else BlockHash(b"".join(x.to_bytes(8) for x in [h] * n))
    return _TestHeader(hash_, n + 1, n, prev)


def _validate_header_blocks(xs: list[_TestHeader], x: _TestHeader) -> hv.HeaderState[object]:
    """``validateHeaderBlocks``: the checkpoints are ``xs``; the header state is chosen
    so only the checkpoint can fail.
    """
    cfg = replace(NO_CHECKPOINTS, checkpoints={b.block_no: b.hash for b in xs})
    prev = x.header_prev_hash()
    ann_tip = ORIGIN if prev == GENESIS_HASH else hv.AnnTip(x.slot - 1, x.block_no - 1, prev.hash)
    st_ = hv.tick_header_state(_TestProtocol(), None, None, 0, hv.HeaderState(ann_tip, ()))
    return hv.validate_header(cfg, None, x, st_)


_NAT = st.integers(min_value=0, max_value=40)


@pytest.mark.property
@given(xs=st.lists(_NAT, max_size=8), x0=_NAT)
def test_validate_if_checkpoint_non_checkpoint(xs: list[int], x0: int) -> None:
    """``prop_validateIfCheckpoint_nonCheckpoint``."""
    blks = [_mk_test_block(n, 0) for n in xs if n != x0]
    _validate_header_blocks(blks, _mk_test_block(x0, 0))


@pytest.mark.property
@given(xs=st.lists(_NAT, max_size=8), x=_NAT)
def test_validate_if_checkpoint_checkpoint_matches(xs: list[int], x: int) -> None:
    """``prop_validateIfCheckpoint_checkpoint_matches``."""
    blks = [_mk_test_block(n, 0) for n in [x, *xs]]
    _validate_header_blocks(blks, _mk_test_block(x, 0))


@pytest.mark.property
@given(xs=st.lists(_NAT, max_size=8), x=_NAT)
def test_validate_if_checkpoint_checkpoint_mismatches(xs: list[int], x: int) -> None:
    """``prop_validateIfCheckpoint_checkpoint_mismatches``: ``HeaderEnvelopeError
    CheckpointMismatch{}``.
    """
    blks = [_mk_test_block(n, 0) for n in [x, *xs]]
    with pytest.raises(hv.HeaderEnvelopeFailure) as e:
        _validate_header_blocks(blks, _mk_test_block(x, 1))
    assert isinstance(e.value.error, hv.CheckpointMismatch)


# ---------------------------------------------------------------------------
# validateHeader / revalidateHeader wrappers
# ---------------------------------------------------------------------------


def test_validate_header_returns_the_new_tip() -> None:
    hdr = _mk_test_block(0, 7)
    st_ = hv.TickedHeaderState(ORIGIN, "ticked")
    new = hv.validate_header(NO_CHECKPOINTS, None, hdr, st_)
    assert new == hv.HeaderState(hv.AnnTip(1, 0, hdr.hash), "ticked")
    assert hv.revalidate_header(NO_CHECKPOINTS, None, hdr, st_) == hv.HeaderState(
        hv.AnnTip(1, 0, hdr.hash), ("reupdated", "ticked")
    )


def test_validate_header_wraps_envelope_then_protocol_errors() -> None:
    hdr = _mk_test_block(3, 7)  # block 3 from Origin
    with pytest.raises(hv.HeaderEnvelopeFailure) as env:
        hv.validate_header(NO_CHECKPOINTS, None, hdr, hv.TickedHeaderState(ORIGIN, ()))
    assert env.value.error == hv.UnexpectedBlockNo(0, 3)

    class _Rejecting(_TestProtocol):
        def update_chain_dep_state(
            self, cfg: object, view: object, slot: int, t: object
        ) -> object:
            raise _ProtocolErr("bad VRF")

    @dataclass(frozen=True, slots=True)
    class _Rejected(_TestHeader):
        @classmethod
        def block_protocol(cls) -> _TestProtocol:
            return _Rejecting()

    rejected = _Rejected(hdr.hash, 1, 0, GENESIS_HASH)
    with pytest.raises(hv.HeaderProtocolError) as proto:
        hv.validate_header(NO_CHECKPOINTS, None, rejected, hv.TickedHeaderState(ORIGIN, ()))
    assert isinstance(proto.value.error, _ProtocolErr)


def test_other_envelope_error_is_wrapped_and_others_propagate() -> None:
    @dataclass(frozen=True, slots=True)
    class _Other(_TestHeader):
        def additional_envelope_checks(self, cfg: object, ledger_view: object) -> None:
            raise _NoOtherError("era check")

    hdr = _Other(b"\x01" * 8, 1, 0, GENESIS_HASH)
    with pytest.raises(hv.OtherHeaderEnvelopeError) as e:
        hv.validate_envelope(NO_CHECKPOINTS, None, ORIGIN, hdr)
    assert isinstance(e.value.error, _NoOtherError)

    @dataclass(frozen=True, slots=True)
    class _Bug(_TestHeader):
        def additional_envelope_checks(self, cfg: object, ledger_view: object) -> None:
            raise KeyError("a bug, not a verdict")

    with pytest.raises(KeyError):
        hv.validate_envelope(NO_CHECKPOINTS, None, ORIGIN, _Bug(b"\x01" * 8, 1, 0, GENESIS_HASH))


def test_origin_needs_genesis_prev_hash() -> None:
    """``checkPrevHash' Origin (BlockHash _) = False``."""
    hdr = _TestHeader(b"\x02" * 8, 0, 0, BlockHash(b"\x01" * 8))
    with pytest.raises(hv.UnexpectedPrevHash) as e:
        hv.validate_envelope(NO_CHECKPOINTS, None, ORIGIN, hdr)
    assert e.value == hv.UnexpectedPrevHash(ORIGIN, BlockHash(b"\x01" * 8))
    # Slot 0 is allowed from Origin (minimumPossibleSlotNo = 0).
    hv.validate_envelope(NO_CHECKPOINTS, None, ORIGIN, replace(hdr, prev=GENESIS_HASH))


def test_tick_header_state_keeps_the_tip() -> None:
    tip = hv.AnnTip(5, 2, b"\x03" * 32)
    ticked = hv.tick_header_state(_TestProtocol(), None, None, 9, hv.HeaderState(tip, "s"))
    assert ticked == hv.TickedHeaderState(tip, "s")
    assert hv.header_state_point(hv.genesis_header_state(())) == ORIGIN
    assert hv.header_state_block_no(hv.genesis_header_state(())) == ORIGIN
