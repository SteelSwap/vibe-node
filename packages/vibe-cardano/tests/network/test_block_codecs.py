"""Point, Tip and ChainHash codecs (m7.7.1) against the Haskell sources, CDDL and goldens.

What is checked, and against what (paths under ``vendor/``):

* the encoders and decoders of ``Ouroboros.Network.Block`` (Block.hs:302-325,
  392-427) instantiated, as every Cardano codec does, with ``encodeRawHash`` /
  ``decodeRawHash`` (ouroboros-consensus Block/Abstract.hs:302-314): Hypothesis
  round trips, byte equality with an independent CBOR encoder, and cborg's
  acceptance rules (non-canonical integer widths accepted; indefinite lists
  and byte strings, other list lengths, wrong hash sizes and trailing bytes
  rejected);
* the CDDL: ``point = [] / [ slotno, hash ]``, ``hash = bstr .size 32`` and
  ``slotno``/``blockno = word64`` from
  ``ouroboros-consensus-cardano/cddl/base.cddl``, and the chain-sync and
  block-fetch message shapes of
  ``ouroboros-network/cardano-diffusion/protocols/cddl/specs`` (which leave
  ``point`` and ``tip`` as ``any``). Until the m7.0.5 CDDL sidecar lands
  this is a structural check of pinned CDDL rules: the rules are read from
  the files and pinned here, and the encodings are checked against them by a
  small hand-written validator. The same encodings also go through the
  sidecar's ``CddlValidator`` in a test that skips until the sidecar is
  available;
* the Haskell goldens that embed a point: ``Result_*_LedgerTip`` (a
  ``Point`` encoded by ``encodePoint encode``, Shelley Ledger/Query.hs:898-899,
  inside ``encodeEitherMismatch``'s one-element list,
  HardFork/Combinator/Serialisation/Common.hs:546-550). No vendored golden
  carries a ``Tip`` or a ``ChainHash``;
* the Haskell oracle: a differential decode of every point and tip accept
  and reject case here, which needs a ledger-oracle image with point and tip
  decode kinds. The pinned image does not have them yet, so that test skips
  with the reason.
"""

from __future__ import annotations

import re
from pathlib import Path

import cbor2
import pytest
from hypothesis import given
from hypothesis import strategies as st

from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure, DecoderErrorLeftover
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.network import block as nb
from vibe.cardano.network import chainsync
from vibe.cardano.network.block import (
    GENESIS_HASH,
    ORIGIN,
    TIP_GENESIS,
    BlockHash,
    ChainRange,
    Point,
    Tip,
)

ROOT = Path(__file__).resolve().parents[4]
CONSENSUS_CDDL = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/cddl/base.cddl"
NETWORK_CDDL = ROOT / "vendor/ouroboros-network/cardano-diffusion/protocols/cddl/specs"
GOLDEN = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden"
LEDGER_TIP_GOLDENS = sorted(
    (GOLDEN / "cardano/QueryVersion3/CardanoNodeToClientVersion19").glob("Result_*_LedgerTip")
)
SHELLEY_LEDGER_TIP = GOLDEN / "shelley/QueryVersion3/ShelleyNodeToClientVersion15/Result_LedgerTip"

WORD64 = st.integers(min_value=0, max_value=(1 << 64) - 1)
HASH32 = st.binary(min_size=32, max_size=32)
POINTS = st.one_of(st.just(ORIGIN), st.builds(Point, slot=WORD64, hash=HASH32))
TIPS = st.one_of(
    st.just(TIP_GENESIS),
    st.builds(Tip, point=st.builds(Point, slot=WORD64, hash=HASH32), block_number=WORD64),
)
CHAIN_HASHES = st.one_of(st.just(GENESIS_HASH), st.builds(BlockHash, hash=HASH32))

H = bytes(range(32))


def _point_term(p: object) -> list[object]:
    return [] if p is ORIGIN else [p.slot, p.hash]  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Round trips and byte equality with an independent encoder
# ---------------------------------------------------------------------------


@pytest.mark.property
@given(POINTS)
def test_point_round_trip_and_canonical_bytes(p):
    """``decodePoint . encodePoint = id``; the bytes are cborg's shortest form."""
    data = nb.encode_point(p)
    assert data == cbor2.dumps(_point_term(p))
    assert nb.decode_point(data) == p


@pytest.mark.property
@given(TIPS)
def test_tip_round_trip_and_canonical_bytes(t):
    """``decodeTip . encodeTip = id`` (Block.hs:302-325)."""
    data = nb.encode_tip(t)
    assert data == cbor2.dumps([_point_term(t.point), t.block_number])
    assert nb.decode_tip(data) == t


@pytest.mark.property
@given(CHAIN_HASHES)
def test_chain_hash_round_trip_and_canonical_bytes(h):
    """``decodeChainHash . encodeChainHash = id`` (Block.hs:392-406)."""
    data = nb.encode_chain_hash(h)
    assert data == cbor2.dumps([] if h is GENESIS_HASH else [h.hash])
    assert nb.decode_chain_hash(data) == h


@pytest.mark.property
@given(st.lists(POINTS, max_size=20), TIPS)
def test_chainsync_message_codec_agrees_with_point_and_tip_codecs(points, tip):
    """The chain-sync message encoder embeds exactly ``encodePoint``/``encodeTip``.

    The point list is ``encodeList``: ``[]`` when empty, else an indefinite
    array (ChainSync/Codec.hs:124-125, 204-207).
    """
    body = b"".join(nb.encode_point(p) for p in points)
    points_bytes = b"\x80" if not points else b"\x9f" + body + b"\xff"
    assert chainsync.encode_find_intersect(points) == b"\x82\x04" + points_bytes
    assert chainsync.encode_intersect_not_found(tip) == b"\x82\x06" + nb.encode_tip(tip)


def test_genesis_tip_always_carries_block_number_zero():
    """``encodeTip`` writes ``fromWithOrigin (BlockNo 0)``; ``decodeTip`` drops it."""
    assert nb.encode_tip(Tip(point=ORIGIN, block_number=7)) == bytes.fromhex("828000")
    # A genesis tip with any Word64 block number decodes to TipGenesis.
    assert nb.decode_tip(bytes.fromhex("82801b0000000000000007")) == TIP_GENESIS


# ---------------------------------------------------------------------------
# cborg acceptance rules
# ---------------------------------------------------------------------------

POINT_9 = "8209" + "5820" + H.hex()


POINT_ACCEPTS = [
    pytest.param("80", ORIGIN, id="genesis"),
    pytest.param(POINT_9, Point(9, H), id="block-point"),
    # decodeWord64 takes any argument width (cborg decodeWord64).
    pytest.param("82" + "1b0000000000000009" + "5820" + H.hex(), Point(9, H), id="wide-slot"),
    pytest.param("82" + "1809" + "5820" + H.hex(), Point(9, H), id="1-byte-slot"),
    # decodeListLen takes any argument width for the definite length.
    pytest.param("9802" + "09" + "5820" + H.hex(), Point(9, H), id="wide-list-len"),
    pytest.param("9800", ORIGIN, id="wide-empty-list"),
    # A definite byte string with a wide length argument.
    pytest.param("8209" + "590020" + H.hex(), Point(9, H), id="wide-bytes-len"),
    pytest.param("821bffffffffffffffff5820" + H.hex(), Point((1 << 64) - 1, H), id="max-slot"),
]

POINT_REJECTS = [
    pytest.param("9fff", "expected list len", id="indefinite-empty"),
    pytest.param("9f09" + "5820" + H.hex() + "ff", "expected list len", id="indefinite-point"),
    pytest.param("8109", "decodePoint: invalid tag", id="list-1"),
    pytest.param("830900" + "5820" + H.hex(), "decodePoint: invalid tag", id="list-3"),
    pytest.param("8209" + "581f" + H[:31].hex(), "unexpected size", id="hash-31"),
    pytest.param("8209" + "5821" + H.hex() + "00", "unexpected size", id="hash-33"),
    pytest.param("8209" + "5f5820" + H.hex() + "ff", "expected bytes", id="indefinite-hash"),
    pytest.param("8229" + "5820" + H.hex(), "expected word", id="negative-slot"),
    pytest.param("82c249010000000000000000" + "5820" + H.hex(), "expected word", id="bignum-slot"),
    pytest.param("8209" + "7820" + "61" * 32, "expected bytes", id="text-hash"),
    pytest.param("a0", "expected list len", id="map"),
    pytest.param("8209", "end of input", id="truncated"),
]

TIP_ACCEPTS = [
    pytest.param("828000", TIP_GENESIS, id="genesis"),
    # decodeTip drops a genesis tip's block number (Block.hs:316-325).
    pytest.param("82801b0000000000000007", TIP_GENESIS, id="genesis-wide-block-no"),
    pytest.param("82" + POINT_9 + "05", Tip(Point(9, H), 5), id="block-tip"),
    pytest.param("82" + POINT_9 + "1b0000000000000005", Tip(Point(9, H), 5), id="wide-block-no"),
]

TIP_REJECTS = [
    pytest.param("8180", "expected list len of 2|expected list of length 2", id="tip-list-1"),
    pytest.param("83800000", "expected list of length 2", id="tip-list-3"),
    pytest.param("9f8000ff", "expected list len", id="tip-indefinite"),
    pytest.param("828020", "expected word", id="negative-block-no"),
    pytest.param("8281094100", "decodePoint: invalid tag", id="bad-point"),
    pytest.param("82" + "8209" + "581f" + H[:31].hex() + "05", "unexpected size", id="hash-31"),
]


@pytest.mark.parametrize(("hex_", "expected"), POINT_ACCEPTS)
def test_point_decoder_accepts(hex_, expected):
    """Encodings ``decodePoint (decodeRawHash p)`` accepts (Block.hs:417-427)."""
    assert nb.decode_point(bytes.fromhex(hex_)) == expected


@pytest.mark.parametrize(("hex_", "message"), POINT_REJECTS)
def test_point_decoder_rejects(hex_, message):
    """Encodings ``decodePoint (decodeRawHash p)`` rejects, with cborg's failure."""
    with pytest.raises(DecoderErrorDeserialiseFailure, match=message):
        nb.decode_point(bytes.fromhex(hex_))


def test_point_decoder_rejects_trailing_bytes():
    """Unconsumed input after a full point is ``DecoderErrorLeftover``."""
    with pytest.raises(DecoderErrorLeftover):
        nb.decode_point(bytes.fromhex("8000"))


def test_hash_size_is_cardano_by_default_and_optional():
    """``decodeRawHash`` checks ``hashSize`` (32 for CardanoBlock); ``None`` skips it."""
    short = bytes.fromhex("8209" + "4401020304")
    with pytest.raises(DecoderErrorDeserialiseFailure, match="unexpected size"):
        nb.decode_point(short)
    assert nb.decode_point(short, hash_size=None) == Point(9, b"\x01\x02\x03\x04")
    assert nb.CARDANO_HASH_SIZE == 32


@pytest.mark.parametrize(("hex_", "expected"), TIP_ACCEPTS)
def test_tip_decoder_accepts(hex_, expected):
    """Encodings ``decodeTip (decodeRawHash p)`` accepts (Block.hs:316-325)."""
    assert nb.decode_tip(bytes.fromhex(hex_)) == expected


@pytest.mark.parametrize(("hex_", "message"), TIP_REJECTS)
def test_tip_decoder_rejects(hex_, message):
    """Encodings ``decodeTip (decodeRawHash p)`` rejects (Block.hs:316-325)."""
    with pytest.raises(DecoderErrorDeserialiseFailure, match=message):
        nb.decode_tip(bytes.fromhex(hex_))


@pytest.mark.parametrize(
    ("hex_", "message"),
    [
        pytest.param("82" + "5820" + H.hex() + "00", "decodeChainHash: invalid tag", id="list-2"),
        pytest.param("9fff", "expected list len", id="indefinite"),
        pytest.param("81" + "4100", "unexpected size", id="hash-1"),
    ],
)
def test_chain_hash_decoder_rejects(hex_, message):
    """Encodings ``decodeChainHash (decodeRawHash p)`` rejects (Block.hs:399-406)."""
    with pytest.raises(DecoderErrorDeserialiseFailure, match=message):
        nb.decode_chain_hash(bytes.fromhex(hex_))


def test_read_functions_compose_inside_a_message():
    """``read_point``/``read_tip`` read one value each from a shared decoder."""
    msg = b"\x83\x05" + nb.encode_point(Point(9, H)) + nb.encode_tip(Tip(Point(10, H), 3))
    d = CborReader(msg)
    d.decode_list_len_of(3)
    assert d.decode_word() == 5
    assert nb.read_point(d) == Point(9, H)
    assert nb.read_tip(d) == Tip(Point(10, H), 3)
    assert d.at_end()


def test_encoders_reject_values_outside_word64():
    """``SlotNo``/``BlockNo`` are ``Word64``; Python ints outside it have no encoding."""
    with pytest.raises(ValueError):
        nb.encode_point(Point(-1, H))
    with pytest.raises(ValueError):
        nb.encode_tip(Tip(Point(1, H), 1 << 64))


def test_chain_range_is_ordered_lower_then_upper():
    """``ChainRange`` derives ``Ord`` (BlockFetch/Type.hs:25-28)."""
    a = ChainRange(ORIGIN, Point(5, H))
    b = ChainRange(Point(1, H), Point(2, H))
    assert a < b and sorted([b, a]) == [a, b]


# ---------------------------------------------------------------------------
# CDDL
# ---------------------------------------------------------------------------


def _cddl_rules(path: Path) -> dict[str, str]:
    """``name = rhs`` rules of a CDDL file, comments stripped, whitespace collapsed."""
    rules: dict[str, str] = {}
    name = None
    for raw in path.read_text().splitlines():
        line = raw.split(";", 1)[0].rstrip()
        if not line.strip():
            continue
        m = re.match(r"^([A-Za-z][\w.-]*(?:<[^>]*>)?)\s*=\s*(.*)$", line)
        if m:
            name = m.group(1)
            rules[name] = m.group(2).strip()
        elif name is not None:
            rules[name] += " " + line.strip()
    return {k: re.sub(r"\s+", " ", v) for k, v in rules.items()}


def test_cddl_rules_are_the_ones_the_validator_implements():
    """Pin the CDDL rules the structural validator below implements.

    A Haskell bump that changes any of them fails here, before the validator
    could silently check the wrong shape.
    """
    base = _cddl_rules(CONSENSUS_CDDL)
    assert base["point"] == "[] / [ slotno, hash ]"
    assert base["hash"] == "bstr .size 32"
    assert base["slotno"] == "word64"
    assert base["blockno"] == "word64"
    assert base["word64"] == "uint .size 8"
    net = _cddl_rules(NETWORK_CDDL / "network.base.cddl")
    assert net["point"] == "any" and net["tip"] == "any"
    assert net["points"] == "[ *point ]"
    assert net["slotNo"] == "word64" and net["word64"] == "uint .size 8"
    cs = _cddl_rules(NETWORK_CDDL / "chain-sync.cddl")
    assert cs["msgRollBackward"] == "[3, base.point, base.tip]"
    assert cs["msgFindIntersect"] == "[4, base.points]"
    assert cs["msgIntersectFound"] == "[5, base.point, base.tip]"
    assert cs["msgIntersectNotFound"] == "[6, base.tip]"
    bf = _cddl_rules(NETWORK_CDDL / "block-fetch.cddl")
    assert bf["msgRequestRange"] == "[0, base.point, base.point]"


def _valid_word64(d: CborReader) -> None:
    # uint .size 8: major type 0 with a value below 2^64 (any argument width).
    assert d.peek_token_type().name in ("UINT", "UINT64")
    d.decode_word64()


def _valid_hash(d: CborReader) -> None:
    # bstr .size 32
    assert len(d.decode_bytes()) == 32


def _valid_point(d: CborReader) -> None:
    # point = [] / [ slotno, hash ]   (base.cddl); the codec takes definite lists only
    n = d.decode_list_len()
    assert n in (0, 2)
    if n == 2:
        _valid_word64(d)
        _valid_hash(d)


def _valid_tip(d: CborReader) -> None:
    # tip = [ point, blockno ]: the shape of encodeTip (Block.hs:302-314) over
    # base.cddl's point and blockno; no CDDL file spells the tip out.
    assert d.decode_list_len() == 2
    _valid_point(d)
    _valid_word64(d)


def _validate(data: bytes, validator) -> None:
    d = CborReader(data)
    validator(d)
    assert d.at_end()


@pytest.mark.golden
@given(POINTS)
def test_encoded_points_satisfy_the_cddl(p):
    """``encode_point`` output matches ``point = [] / [ slotno, hash ]``."""
    _validate(nb.encode_point(p), _valid_point)


@pytest.mark.golden
@given(TIPS)
def test_encoded_tips_satisfy_the_cddl(t):
    """``encode_tip`` output matches ``[ point, blockno ]``."""
    _validate(nb.encode_tip(t), _valid_tip)


@pytest.mark.golden
@given(st.lists(POINTS, max_size=30), POINTS, TIPS)
def test_chainsync_messages_satisfy_the_cddl(points, point, tip):
    """The chain-sync point- and tip-carrying messages match chain-sync.cddl."""

    def find_intersect(d: CborReader) -> None:
        assert d.decode_list_len() == 2 and d.decode_word() == 4
        # points = [ *point ]; encodeList writes it definite when empty and
        # indefinite otherwise (ChainSync/Codec.hs:124-125, 204-207)
        n = d.decode_list_len_or_indef()
        if n is None:
            assert points
            while not d.decode_break_or():
                _valid_point(d)
        else:
            assert n == 0 and not points

    def point_tip(tag: int):
        def check(d: CborReader) -> None:
            assert d.decode_list_len() == 3 and d.decode_word() == tag
            _valid_point(d)
            _valid_tip(d)

        return check

    _validate(chainsync.encode_find_intersect(points), find_intersect)
    _validate(chainsync.encode_roll_backward(point, tip), point_tip(3))
    _validate(chainsync.encode_intersect_found(point, tip), point_tip(5))


# ---------------------------------------------------------------------------
# Haskell goldens
# ---------------------------------------------------------------------------


@pytest.mark.golden
@pytest.mark.parametrize("path", LEDGER_TIP_GOLDENS, ids=lambda p: p.name)
def test_decode_points_in_cardano_ledger_tip_goldens(path: Path):
    """The ``Point`` inside each era's ``GetLedgerTip`` result decodes and re-encodes exactly."""
    raw = path.read_bytes()
    assert raw[0] == 0x81  # encodeEitherMismatch: Right a = [a] (Common.hs:546-550)
    point = nb.decode_point(raw[1:])
    assert isinstance(point, Point) and point.slot == 9 and len(point.hash) == 32
    assert nb.encode_point(point) == raw[1:]


def test_ledger_tip_goldens_exist():
    """All seven Shelley-based eras have a golden (the vendored checkout is complete)."""
    assert len(LEDGER_TIP_GOLDENS) == 7


@pytest.mark.golden
def test_decode_point_in_shelley_ledger_tip_golden():
    """The single-era Shelley codec writes the bare point (no HFC wrapper)."""
    raw = SHELLEY_LEDGER_TIP.read_bytes()
    point = nb.decode_point(raw)
    assert point == Point(9, bytes.fromhex(raw[4:].hex()))
    assert nb.encode_point(point) == raw


# ---------------------------------------------------------------------------
# Haskell oracle (needs a ledger-oracle image with point and tip decode kinds)
# ---------------------------------------------------------------------------

ORACLE_KINDS = ("n2n-point", "n2n-tip")


def haskell_decode_verdict(oracle, kind: str, data: bytes) -> bool:
    """Whether 11.2.4's ``decodeNodeToNode`` accepts ``data`` as a Cardano ``kind``.

    ``kind`` is ``n2n-point`` or ``n2n-tip``: the ``SerialiseNodeToNode blk
    (Point blk)`` / ``(Tip blk)`` instances for ``CardanoBlock``
    (ouroboros-consensus Node/Serialisation.hs:200-206). ``oracle`` is a
    ``vibe.tools.oracle.ledger.SubprocessLedgerOracle``. Fails closed: an
    answer that is an error object (unknown kind, malformed request) raises
    ``LedgerOracleError`` through ``decode_detailed`` instead of reading as a
    rejection.
    """
    return oracle.decode_detailed(kind, data).ok  # type: ignore[arg-type]


def _ours(decode, data: bytes) -> bool:
    try:
        decode(data)
    except DecoderErrorDeserialiseFailure, DecoderErrorLeftover:
        return False
    return True


def _hex_cases(params) -> list[str]:
    return [p.values[0] for p in params]


ORACLE_CASES = [
    *(("n2n-point", h) for h in _hex_cases(POINT_ACCEPTS + POINT_REJECTS)),
    ("n2n-point", "8000"),  # trailing bytes
    *(("n2n-tip", h) for h in _hex_cases(TIP_ACCEPTS + TIP_REJECTS)),
    ("n2n-tip", "82800000"),  # trailing bytes
]


def test_oracle_cases_cover_every_codec_case():
    """The differential below runs every accept and reject case of this file."""
    kinds = {k for k, _ in ORACLE_CASES}
    assert kinds == set(ORACLE_KINDS)
    n = len(POINT_ACCEPTS) + len(POINT_REJECTS) + len(TIP_ACCEPTS) + len(TIP_REJECTS)
    assert len(ORACLE_CASES) == n + 2


@pytest.mark.oracle
def test_point_and_tip_acceptance_matches_haskell():
    """Every point and tip accept/reject case above gets the same verdict from Haskell."""
    from vibe.tools.oracle.ledger import (
        DEFAULT_IMAGE,
        SubprocessLedgerOracle,
        image_available,
        image_id,
        is_pinned,
    )

    if not image_available(DEFAULT_IMAGE) or not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"pinned ledger oracle image {DEFAULT_IMAGE} is not available")
    with SubprocessLedgerOracle() as oracle:
        kinds = oracle.version().get("kinds", [])
        missing = [k for k in ORACLE_KINDS if k not in kinds]  # type: ignore[operator]
        if missing:
            pytest.skip(
                f"the pinned ledger oracle has no {missing} decode kinds "
                "(infra/ledger-oracle needs decodeNodeToNode for Point/Tip of CardanoBlock)"
            )
        decoders = {"n2n-point": nb.decode_point, "n2n-tip": nb.decode_tip}
        disagreements = [
            (kind, hex_)
            for kind, hex_ in ORACLE_CASES
            if haskell_decode_verdict(oracle, kind, bytes.fromhex(hex_))
            != _ours(decoders[kind], bytes.fromhex(hex_))
        ]
        assert not disagreements


# ---------------------------------------------------------------------------
# CDDL sidecar (m7.0.5): the validator Haskell's own CDDL tests use
# ---------------------------------------------------------------------------

CDDL_SIDECAR_SKIP = "m7.0.5 CDDL sidecar not available"
BASE_SPEC = str(CONSENSUS_CDDL.relative_to(ROOT))
CHAIN_SYNC_SPEC = str((NETWORK_CDDL / "chain-sync.cddl").relative_to(ROOT))
BLOCK_FETCH_SPEC = str((NETWORK_CDDL / "block-fetch.cddl").relative_to(ROOT))


def cddl_sidecar():
    """The m7.0.5 sidecar client, or ``None`` while it is not available.

    m7.0.5 puts the client in ``vibe.tools.oracle.cddl`` (conformance brief,
    m7.X.5); this helper expects it to expose ``default_validator()``,
    returning a :class:`vibe.tools.oracle.types.CddlValidator` or ``None``
    when the sidecar is not running. A client module without that function
    fails the test, so the wiring cannot silently stay skipped.
    """
    import importlib

    name = "vibe.tools.oracle.cddl"
    try:
        mod = importlib.import_module(name)
    except ModuleNotFoundError as e:
        if e.name != name:
            raise
        return None
    factory = getattr(mod, "default_validator", None)
    if factory is None:
        pytest.fail(f"{name} exposes no default_validator(); wire cddl_sidecar() to its client")
    return factory()


def cddl_failures(validator, cases) -> list[tuple[str, str, str, str]]:
    """``(spec, rule, hex, message)`` for every case the validator rejects."""
    out = []
    for spec, rule, data in cases:
        ok, message = validator.validate(spec, rule, data)
        if not ok:
            out.append((spec, rule, data.hex(), message))
    return out


@pytest.mark.oracle
@pytest.mark.golden
def test_encodings_validate_against_the_cddl_sidecar():
    """Point, tip and message encodings pass the CDDL validator Haskell's tests use.

    ``encode_point`` against ``point`` in the consensus ``base.cddl``
    (``Test/Util/Serialisation/CDDL.hs``), the chain-sync and block-fetch
    messages against ``chainSyncMessage`` / ``blockFetchMessage`` (as
    cardano-diffusion ``cddl/Main.hs`` ``prop_encodeChainSync`` /
    ``prop_encodeBlockFetch`` do). No CDDL spells out a Cardano tip, so tips
    are covered only inside the messages. Control: the point in a Haskell
    ``GetLedgerTip`` golden passes, and the same point with a 31-byte hash
    fails.
    """
    from vibe.tools.oracle.types import CddlValidator

    validator = cddl_sidecar()
    if validator is None:
        pytest.skip(CDDL_SIDECAR_SKIP)
    assert isinstance(validator, CddlValidator)
    from vibe.cardano.network.blockfetch.codec import encode_request_range

    top = (1 << 64) - 1
    points = [ORIGIN, Point(0, H), Point(9, H), Point(top, H)]
    tips = [TIP_GENESIS, Tip(Point(9, H), 5), Tip(Point(top, H), top)]
    cases = [(BASE_SPEC, "point", nb.encode_point(p)) for p in points]
    cases.append((CHAIN_SYNC_SPEC, "chainSyncMessage", chainsync.encode_find_intersect(points)))
    for t in tips:
        cases.append(
            (CHAIN_SYNC_SPEC, "chainSyncMessage", chainsync.encode_intersect_not_found(t))
        )
        for p in points:
            cases.append(
                (CHAIN_SYNC_SPEC, "chainSyncMessage", chainsync.encode_roll_backward(p, t))
            )
            cases.append(
                (CHAIN_SYNC_SPEC, "chainSyncMessage", chainsync.encode_intersect_found(p, t))
            )
    for a in points:
        for b in points:
            cases.append((BLOCK_FETCH_SPEC, "blockFetchMessage", encode_request_range(a, b)))
    golden_point = LEDGER_TIP_GOLDENS[0].read_bytes()[1:]
    cases.append((BASE_SPEC, "point", golden_point))
    assert not cddl_failures(validator, cases)
    bad = bytes.fromhex("8209" + "581f" + H[:31].hex())
    assert cddl_failures(validator, [(BASE_SPEC, "point", bad)])
