"""The HFC envelope codecs (m7.1.7) against Haskell's goldens, vectors and ImmutableDB.

Evidence, all produced by Haskell (cardano-node 11.2.4 pins):

* every consensus golden of an envelope kind (``disk/Block_*``,
  ``CardanoNodeToNodeVersion2/{Block,Header,SerialisedBlock,SerialisedHeader}_*``,
  ``QueryVersion3/CardanoNodeToClientVersion19/{Block,SerialisedBlock}_*``)
  decodes at envelope level to the era its name gives and re-encodes byte
  for byte (``goldenTest_*``, Test/Util/Serialisation/Golden.hs:93-192),
  Byron and Dijkstra included;
* the header slice of each disk ``Block_<era>`` golden is the header of the
  ``Header_<era>`` golden (both are ``exampleBlock``'s, Examples.hs);
* ``golden/envelopes.oracle.jsonl``: the 11.2.4 ledger oracle's verdict on
  201 envelope mutations (``vibe.tools.oracle.envelope_vectors``): vibe
  accepts exactly what ``decodeDiskHfcBlock`` / ``decodeNodeToNode`` accept,
  reads the same era index, and fails at the same byte offset with the same
  error; for Shelley-based blocks with a non-shortest or indefinite era list
  head, vibe writes back the bytes Haskell writes (``reencode``) and finds
  the header where Haskell's ``getHfcBinaryBlockInfo`` says it is;
* the Haskell-written preview ImmutableDB chunks: ``binary_block_info`` is
  the ``(headerOffset, headerSize)`` of every secondary-index entry, the
  header slice hashes to the entry's ``headerHash``, ``cbor_item_end`` frames
  every block, and the temporary storage adapter (storage/cardano_disk.py)
  finds the same header extent.
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
from pathlib import Path
from typing import TypeVar

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import (
    DecoderErrorDeserialiseFailure,
    DecoderErrorLeftover,
    DecoderErrorSizeMismatch,
    DecoderErrorUnknownTag,
    Version,
)
from vibe.cardano.consensus.hardfork.cardano.eras import (
    ERA_NAMES,
    ByronBlockNotSupported,
    CardanoEra,
    UnsupportedEra,
)
from vibe.cardano.protocol.praos.header import decode_header
from vibe.cardano.protocol.tpraos.header import decode_bheader
from vibe.cardano.serialization import cardano_block as cb
from vibe.cardano.serialization.ns import NS_ERA_COUNT, decode_ns, encode_ns

pytestmark = [pytest.mark.serialization, pytest.mark.golden]

E = TypeVar("E", bound=BaseException)

REPO = Path(__file__).resolve().parents[4]
GOLDEN = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
DISK = GOLDEN / "disk"
N2N = GOLDEN / "CardanoNodeToNodeVersion2"
N2C = GOLDEN / "QueryVersion3/CardanoNodeToClientVersion19"
VECTORS = Path(__file__).parent / "golden" / "envelopes.oracle.jsonl"
IMM = REPO / "packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable"

needs_goldens = pytest.mark.skipif(
    not DISK.is_dir(), reason="vendor/ouroboros-consensus is not checked out"
)


def _goldens(directory: Path, prefix: str) -> list[Path]:
    return sorted(directory.glob(f"{prefix}_*")) if directory.is_dir() else []


def _era_of_name(path: Path) -> tuple[int, bool | None]:
    """The ``CardanoEras`` index (and EBB-ness for Byron) the golden's name gives."""
    label = path.name.split("_", 1)[1]
    era, _, rest = label.partition("_")
    return ERA_NAMES.index(era), (rest == "EBB") if era == "Byron" else None


def _decode(dec, data: bytes):  # type: ignore[no-untyped-def]
    return decode_full(Version(0), "Envelope", dec, data)


# ---------------------------------------------------------------------------
# Goldens: envelope decode, era, byte-identical re-encode
# ---------------------------------------------------------------------------

BLOCKS = (
    [("disk", p) for p in _goldens(DISK, "Block")]
    + [("n2n", p) for p in _goldens(N2N, "Block")]
    + [("n2c", p) for p in _goldens(N2C, "Block")]
)
_BLOCK_CODEC = {
    "disk": (cb.decode_disk_block, cb.encode_disk_block),
    "n2n": (cb.decode_n2n_block, cb.encode_n2n_block),
    "n2c": (cb.decode_n2c_block, cb.encode_n2c_block),
}


@needs_goldens
@pytest.mark.parametrize(("area", "path"), BLOCKS, ids=[f"{a}/{p.name}" for a, p in BLOCKS])
def test_block_golden_envelope(area: str, path: Path) -> None:
    dec, enc = _BLOCK_CODEC[area]
    data = path.read_bytes()
    blk = _decode(dec, data)
    era, is_ebb = _era_of_name(path)
    assert blk.era_index == era
    assert blk.is_ebb is bool(is_ebb)
    assert enc(blk) == data


SERIALISED_BLOCKS = _goldens(N2N, "SerialisedBlock") + _goldens(N2C, "SerialisedBlock")


@needs_goldens
@pytest.mark.parametrize(
    "path", SERIALISED_BLOCKS, ids=[f"{p.parent.name}/{p.name}" for p in SERIALISED_BLOCKS]
)
def test_serialised_block_golden(path: Path) -> None:
    """``Serialised`` is opaque: the golden's payload is the dummy ``<CARDANO_BLOCK>``."""
    data = path.read_bytes()
    raw = _decode(cb.decode_serialised, data)
    assert raw == b"<CARDANO_BLOCK>"
    assert cb.encode_serialised(raw) == data


HEADERS = _goldens(N2N, "Header") + _goldens(N2N, "SerialisedHeader")


@needs_goldens
@pytest.mark.parametrize("path", HEADERS, ids=[p.name for p in HEADERS])
def test_header_golden_envelope(path: Path) -> None:
    data = path.read_bytes()
    era, is_ebb = _era_of_name(path)
    if path.name.startswith("Serialised"):
        hdr = _decode(cb.decode_serialised_header, data)
        assert cb.encode_serialised_header(hdr) == data
    else:
        index, hdr = _decode(cb.decode_n2n_header, data)
        assert index == hdr.era_index
        assert cb.encode_n2n_header(index, hdr) == data
    assert hdr.era_index == era
    assert (hdr.ctxt.byron is None) is (is_ebb is None)
    if hdr.ctxt.byron is not None:
        assert hdr.ctxt.byron.is_ebb is is_ebb


DISK_WITH_HEADER = [p for p in _goldens(DISK, "Block") if (N2N / f"Header_{p.name[6:]}").is_file()]


@needs_goldens
@pytest.mark.parametrize("path", DISK_WITH_HEADER, ids=[p.name for p in DISK_WITH_HEADER])
def test_binary_block_info_slices_the_golden_header(path: Path) -> None:
    """``binary_block_info`` of ``disk/Block_X`` cuts out exactly ``Header_X``'s header bytes."""
    data = path.read_bytes()
    blk = cb.decode_disk_block_bytes(data)
    offset, size = cb.binary_block_info(blk)
    _, hdr = _decode(cb.decode_n2n_header, (N2N / f"Header_{path.name[6:]}").read_bytes())
    assert data[offset : offset + size] == hdr.raw


# ---------------------------------------------------------------------------
# Haskell's verdicts on envelope mutations (frozen oracle vectors)
# ---------------------------------------------------------------------------

ROWS = [json.loads(line) for line in VECTORS.read_text().splitlines() if line]
FAILURE = re.compile(r'DeserialiseFailure (\d+) (".*")', re.DOTALL)
SIZE = re.compile(r"Size mismatch when decoding (.*)\.\nExpected (\d+), but found (\d+)\.")
TAG = re.compile(r"Found unknown tag (\d+) while decoding (.*)")
LEFTOVER = re.compile(r"leftover bytes after the value: (\d+)")

_ENVELOPE = {
    "disk-block": cb.decode_disk_block,
    "n2n-block": cb.decode_n2n_block,
    "n2n-header": cb.decode_serialised_header,
}
_STRICT = {
    "disk-block": cb.decode_disk_block_strict,
    "n2n-block": cb.decode_n2n_block_strict,
    "n2n-header": cb.decode_n2n_header_strict,
}


def _vibe(row: dict) -> tuple[str, object]:
    """The verdict of vibe: the envelope codec, or (layer ``era``) the strict
    codec, which runs the era's registered decoder where Haskell runs it.
    """
    data = bytes.fromhex(row["cbor"])
    try:
        if row["layer"] == "era":
            value, _ = _decode(_STRICT[row["kind"]], data)
        else:
            value = _decode(_ENVELOPE[row["kind"]], data)
    except DecoderErrorLeftover as e:
        return "leftover", e
    except DecoderErrorDeserialiseFailure as e:
        return "failure", e
    return "ok", value


def test_vectors_cover_the_corpus() -> None:
    from vibe.tools.oracle.envelope_vectors import cases

    if not DISK.is_dir():
        pytest.skip("vendor/ouroboros-consensus is not checked out")
    assert [(r["id"], r["kind"], r["layer"], r["cbor"]) for r in cases()] == [
        (r["id"], r["kind"], r["layer"], r["cbor"]) for r in ROWS
    ]


def _cause(e: BaseException, cls: type[E]) -> E:
    """The first ``cls`` in ``e``'s cause chain (an inner CBOR-in-CBOR failure
    is re-raised at the outer offset, as ``fromSerialised``'s ``fail reason``).
    """
    c: BaseException | None = e
    while c is not None and not isinstance(c, cls):
        c = c.__cause__
    assert c is not None, f"no {cls.__name__} behind {e!r}"
    return c


def _check(row: dict) -> None:
    kind, got = _vibe(row)
    if row["ok"]:
        assert kind == "ok", f"vibe rejects ({got}), Haskell accepts"
        assert getattr(got, "era_index") == row["era_index"]
        return
    error = row["error"]
    if m := LEFTOVER.fullmatch(error):
        assert kind == "leftover", f"vibe {kind} {got}, Haskell {error}"
        assert isinstance(got, DecoderErrorLeftover)
        assert len(got.leftover) == int(m.group(1))
        return
    m = FAILURE.fullmatch(error)
    assert m, error
    assert kind == "failure", f"vibe {kind} {got!r}, Haskell {error}"
    assert isinstance(got, DecoderErrorDeserialiseFailure)
    message = json.loads(m.group(2))
    assert got.offset == int(m.group(1)), f"vibe {got}, Haskell {error}"
    if size := SIZE.fullmatch(message):
        cause = _cause(got, DecoderErrorSizeMismatch)
        assert (cause.label, cause.expected, cause.actual) == (
            size.group(1),
            int(size.group(2)),
            int(size.group(3)),
        )
    elif tag := TAG.fullmatch(message):
        cause = _cause(got, DecoderErrorUnknownTag)
        assert (cause.tag, cause.label) == (int(tag.group(1)), tag.group(2))
    else:
        assert got.message == message, f"vibe {got}, Haskell {message}"


ENVELOPE_ROWS = [r for r in ROWS if r["layer"] == "envelope" or r["kind"] != "n2n-header"]
ERA_HEADER_ROWS = [r for r in ROWS if r["layer"] == "era" and r["kind"] == "n2n-header"]


@pytest.mark.parametrize("row", ENVELOPE_ROWS, ids=[r["id"] for r in ENVELOPE_ROWS])
def test_vibe_verdict_is_haskells(row: dict) -> None:
    _check(row)


_PRAOS_ERAS = (CardanoEra.BABBAGE, CardanoEra.CONWAY)
_TPRAOS_ERAS = (CardanoEra.SHELLEY, CardanoEra.ALLEGRA, CardanoEra.MARY, CardanoEra.ALONZO)


def _praos_header(d, _ctxt):  # type: ignore[no-untyped-def]
    return decode_header(d)


def _tpraos_header(d, _ctxt):  # type: ignore[no-untyped-def]
    return decode_bheader(d)


def _register_shelley_based_headers() -> None:
    for era in _TPRAOS_ERAS:
        cb.register_header_decoder(era, _tpraos_header)
    for era in _PRAOS_ERAS:
        cb.register_header_decoder(era, _praos_header)


#: ``kEpochSlots dummyK`` (cardano-ledger Test/Cardano/Chain/Genesis/Dummy.hs:67-71),
#: the epoch size of the Byron goldens' ``codecConfig`` (Byron/Examples.hs:110-111).
_GOLDEN_BYRON_EPOCH_SLOTS = 100


def _register_byron(monkeypatch: pytest.MonkeyPatch) -> None:
    from vibe.cardano.consensus.byron.serialisation import ByronCodecConfig, register_byron_codecs

    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    register_byron_codecs(ByronCodecConfig(_GOLDEN_BYRON_EPOCH_SLOTS))


@pytest.mark.parametrize("row", ERA_HEADER_ROWS, ids=[r["id"] for r in ERA_HEADER_ROWS])
def test_vibe_era_header_verdict_is_haskells(row: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """The strict header codec with the m7.1.5b TPraos header decoder
    registered for Shelley to Alonzo, the m7.1.5 Praos one for Babbage and
    Conway (as the golden adapter registers them) and the m7.2.13a Byron
    ``decodeDiskDep`` gives Haskell's verdict.
    """
    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    _register_shelley_based_headers()
    _register_byron(monkeypatch)
    _check(row)


BYRON_ROWS = [r for r in ROWS if r["id"].split("/")[1].startswith("Byron")]


@pytest.mark.parametrize("row", BYRON_ROWS, ids=[r["id"] for r in BYRON_ROWS])
def test_byron_strict_verdict_is_haskells(row: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every Byron row, envelope layer included, through the strict codecs with
    Byron's decoders registered (m7.2.13a): the oracle ran Haskell's whole
    decoder (``decodeDiskHfcBlock``/``decodeNodeToNode``) on each, so the
    accepted rows (non-shortest list heads and tags among them) must decode in
    full and the rejected ones fail where and as Haskell's do.
    """
    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    _register_byron(monkeypatch)
    _check({**row, "layer": "era"})


@needs_goldens
@pytest.mark.parametrize("era", (*_TPRAOS_ERAS, *_PRAOS_ERAS), ids=lambda e: ERA_NAMES[e])
def test_shelley_based_golden_header_decodes_in_place(
    era: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``Header_Shelley`` to ``Header_Conway`` through the strict codec: the era
    value is the TPraos or Praos header, memoized over exactly the tag-24 contents.
    """
    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    _register_shelley_based_headers()
    hdr, value = _decode(
        cb.decode_n2n_header_strict, (N2N / f"Header_{ERA_NAMES[era]}").read_bytes()
    )
    assert hdr.era_index == era
    assert value.memo.original_bytes == hdr.raw


def _one_item_header(d, _ctxt):  # type: ignore[no-untyped-def]
    d.skip_term()
    return "header"


@pytest.mark.parametrize("row", ERA_HEADER_ROWS, ids=[r["id"] for r in ERA_HEADER_ROWS])
def test_era_header_rows_flip_once_decoders_register(
    row: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With any header decoder that reads one item registered (as m7.1.5 and
    m7.2.13 will), the strict codec already gives Haskell's verdict: the
    trailing-bytes check and its offset are the envelope's, not the era's.
    """
    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    for i in range(NS_ERA_COUNT - 1):
        cb.register_header_decoder(i, _one_item_header)
    _check(row)


REENCODED = [r for r in ROWS if "reencode" in r]


@needs_goldens
@pytest.mark.parametrize("row", REENCODED, ids=[r["id"] for r in REENCODED])
def test_vibe_writes_what_haskell_writes(row: dict) -> None:
    """A Shelley-based era block is written with a canonical list head, as
    ``encCBOR (Block h era)`` does, and the header is where
    ``getHfcBinaryBlockInfo`` puts it in those bytes.
    """
    data = bytes.fromhex(row["cbor"])
    written = bytes.fromhex(row["reencode"])
    if row["kind"] == "disk-block":
        blk = _decode(cb.decode_disk_block, data)
        assert cb.encode_disk_block(blk) == written
        disk = written
    else:
        blk = _decode(cb.decode_n2n_block, data)
        assert cb.encode_n2n_block(blk) == written
        disk = cb.encode_disk_block(blk)
    label = row["id"].split("/")[1]
    _, hdr = _decode(cb.decode_n2n_header, (N2N / f"Header_{label}").read_bytes())
    offset, size = cb.binary_block_info(blk)
    assert disk[offset : offset + size] == hdr.raw


# ---------------------------------------------------------------------------
# Haskell-written ImmutableDB chunks
# ---------------------------------------------------------------------------

#: ``putEntry`` (ImmutableDB/Impl/Index/Secondary.hs:124-133): blockOffset
#: Word64, headerOffset Word16, headerSize Word16, CRC Word32, the 32-byte
#: header hash, blockOrEBB Word64; all big-endian.
ENTRY = struct.Struct(">QHHI32sQ")
CHUNKS = ("00000", "00001", "30380", "30381", "30382")


@pytest.mark.parametrize("chunk", CHUNKS)
def test_binary_block_info_is_the_secondary_index(chunk: str) -> None:
    from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block

    data = (IMM / f"{chunk}.chunk").read_bytes()
    sec = (IMM / f"{chunk}.secondary").read_bytes()
    entries = [ENTRY.unpack_from(sec, i) for i in range(0, len(sec), ENTRY.size)]
    ends = [e[0] for e in entries[1:]] + [len(data)]
    for (block_offset, header_offset, header_size, _crc, header_hash, _slot), end in zip(
        entries, ends, strict=True
    ):
        assert cb.cbor_item_end(data, block_offset) == end
        raw = data[block_offset:end]
        blk = cb.decode_disk_block_bytes(raw)
        assert cb.encode_disk_block(blk) == raw
        assert cb.binary_block_info(blk) == (header_offset, header_size)
        header = raw[header_offset : header_offset + header_size]
        assert hashlib.blake2b(header, digest_size=32).digest() == header_hash
        assert cb.reconstruct_nested_ctxt(raw[: cb.RECONSTRUCT_PREFIX_LEN], len(raw)) == (
            cb.NestedCtxt(blk.era_index)
        )
        # The storage adapter this module replaces finds the same extent.
        adapter = decode_cardano_disk_block(raw)
        assert (adapter.header_offset, len(adapter.header.raw)) == (header_offset, header_size)


# ---------------------------------------------------------------------------
# NS, nested contexts and the era-decoder registry
# ---------------------------------------------------------------------------


def test_ns_round_trip_and_bounds() -> None:
    for i in range(NS_ERA_COUNT):
        data = encode_ns(i, b"\xf6")
        assert data == bytes([0x82, i, 0xF6])
        assert _decode(lambda d: decode_ns(d, lambda _i, d: d.decode_null()), data) == (i, None)
    with pytest.raises(ValueError):
        encode_ns(NS_ERA_COUNT, b"\xf6")


def test_reconstruct_nested_ctxt() -> None:
    assert cb.reconstruct_nested_ctxt(b"\x82\x00", 87) == cb.NestedCtxt(
        0, cb.ByronHeaderCtxt(True, 87)
    )
    assert cb.reconstruct_nested_ctxt(b"\x82\x01", 9) == cb.NestedCtxt(
        0, cb.ByronHeaderCtxt(False, 9)
    )
    for tag in range(2, 9):
        assert cb.reconstruct_nested_ctxt(bytes([0x82, tag]), 1) == cb.NestedCtxt(tag - 1)
    with pytest.raises(ValueError, match="invalid prefix 8209"):
        cb.reconstruct_nested_ctxt(b"\x82\x09", 1)


@needs_goldens
def test_era_payload_defaults_fail_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    """Until an era's owner registers its decoder, the strict codecs name the owner.

    Run against the default registries: the golden adapters register the
    Praos header decoder in the same process (golden_adapters/serialization.py).
    """
    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    conway = (DISK / "Block_Conway").read_bytes()
    with pytest.raises(NotImplementedError, match="m7.1.12"):
        _decode(cb.decode_disk_block_strict, conway)
    with pytest.raises(NotImplementedError, match="m7.1.12"):
        _decode(cb.decode_n2n_block_strict, (N2N / "Block_Conway").read_bytes())
    with pytest.raises(NotImplementedError, match="m7.1.15"):
        _decode(cb.decode_disk_block_strict, (DISK / "Block_Shelley").read_bytes())
    with pytest.raises(ByronBlockNotSupported):
        _decode(cb.decode_disk_block_strict, (DISK / "Block_Byron_EBB").read_bytes())
    dijkstra = cb.CardanoBlock(7, cb.decode_disk_block_bytes(conway).raw)
    with pytest.raises(UnsupportedEra):
        _decode(cb.decode_disk_block_strict, cb.encode_disk_block(dijkstra))
    with pytest.raises(UnsupportedEra):
        _ = dijkstra.era
    with pytest.raises(NotImplementedError, match="m7.1.5"):
        _decode(cb.decode_n2n_header_strict, (N2N / "Header_Conway").read_bytes())
    with pytest.raises(ByronBlockNotSupported):
        _decode(cb.decode_n2n_header_strict, (N2N / "Header_Byron_EBB").read_bytes())
    with pytest.raises(UnsupportedEra):
        _decode(cb.decode_n2n_header_strict, (N2N / "Header_Dijkstra").read_bytes())


@needs_goldens
def test_registered_decoder_runs_in_place_at_era_prot_ver_low(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    seen: list[tuple[int, int]] = []

    def conway(d):  # type: ignore[no-untyped-def]
        seen.append((d.version, d.offset()))
        d.skip_term()
        return "conway block"

    cb.register_block_decoder(7, conway)
    with pytest.raises(ValueError, match="already registered"):
        cb.register_block_decoder(7, conway)
    with pytest.raises(UnsupportedEra):
        cb.register_block_decoder(8, conway)
    data = (DISK / "Block_Conway").read_bytes()
    blk, value = _decode(cb.decode_disk_block_strict, data)
    assert value == "conway block"
    assert blk == cb.decode_disk_block_bytes(data)
    # eraProtVerLow Conway = 9, and the decoder starts at byte 2 of the
    # envelope (its failures count from there, as Haskell's do).
    assert seen == [(9, 2)]
    blk, value = _decode(cb.decode_n2n_block_strict, (N2N / "Block_Conway").read_bytes())
    assert value == "conway block"


@needs_goldens
def test_strict_failure_offsets_are_haskells(monkeypatch: pytest.MonkeyPatch) -> None:
    """On disk an era failure keeps its offset in the whole input; inside tag 24
    it fails the envelope just past the tag-24 item (``fromSerialised``).
    """
    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))

    def conway(d):  # type: ignore[no-untyped-def]
        d.decode_list_len()
        d.fail("era says no")

    cb.register_block_decoder(7, conway)
    with pytest.raises(DecoderErrorDeserialiseFailure) as disk:
        _decode(cb.decode_disk_block_strict, (DISK / "Block_Conway").read_bytes())
    assert (disk.value.offset, disk.value.message) == (3, "era says no")
    n2n = (N2N / "Block_Conway").read_bytes()
    with pytest.raises(DecoderErrorDeserialiseFailure) as wire:
        _decode(cb.decode_n2n_block_strict, n2n)
    assert (wire.value.offset, wire.value.message) == (len(n2n), "era says no")


def test_value_invariants() -> None:
    with pytest.raises(ValueError):
        cb.CardanoBlock(NS_ERA_COUNT, b"\x80")
    with pytest.raises(ValueError):
        cb.CardanoBlock(6, b"\x80", is_ebb=True)
    with pytest.raises(ValueError):
        cb.NestedCtxt(0)
    with pytest.raises(ValueError):
        cb.NestedCtxt(6, cb.ByronHeaderCtxt(False, 1))
    with pytest.raises(ValueError):
        cb.ByronHeaderCtxt(False, 1 << 32)
    hdr = cb.SerialisedHeader(cb.NestedCtxt(6), b"\x80")
    with pytest.raises(ValueError):
        cb.encode_n2n_header(5, hdr)


@pytest.mark.oracle
def test_frozen_vectors_are_the_live_oracles() -> None:
    """The live 11.2.4 oracle still gives every frozen verdict (skips without the image)."""
    from vibe.tools.oracle.envelope_vectors import _ask, cases
    from vibe.tools.oracle.ledger import (
        DEFAULT_IMAGE,
        SubprocessLedgerOracle,
        image_available,
        image_id,
        is_pinned,
    )

    if not image_available(DEFAULT_IMAGE) or not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"pinned ledger oracle image {DEFAULT_IMAGE} is not available")
    if not DISK.is_dir():
        pytest.skip("vendor/ouroboros-consensus is not checked out")
    meta = json.loads(VECTORS.with_name("envelopes.oracle.meta.json").read_text())
    # Frozen by a pinned build; any later pinned build must answer it identically
    # (PINNED_IMAGES in vibe.tools.oracle.ledger).
    assert is_pinned(meta["image_id"])
    with SubprocessLedgerOracle() as oracle:
        assert [_ask(oracle, r) for r in cases()] == ROWS
