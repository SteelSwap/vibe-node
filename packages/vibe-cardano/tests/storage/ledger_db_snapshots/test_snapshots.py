"""The LedgerDB snapshot container against bytes cardano-node 11.2.4 wrote (m7.6.4a).

Inputs (all Haskell-produced):

* the two db-analyser 11.2.4 LedgerDB V2 snapshots of the Conway devnet,
  ``tests/conformance/vectors/ledger/devnet-conway*/snapshot/<slot>_db-analyser``
  (``state``, ``tables``, ``meta``), and the ledger oracle's digests of the
  first (``apply_tx.meta.json`` ``snapshot_digests``: the tip, the UTxO size and
  the SHA-256 of the state as Haskell re-encodes it);
* the vendored consensus golden ``cardano/disk/ExtLedgerState_*``
  (ouroboros-consensus-cardano/golden);
* the goldens of ``Test.Ouroboros.Storage.LedgerDB.Serialisation``
  (test/storage-test/Test/Ouroboros/Storage/LedgerDB/Serialisation.hs:35-82),
  transcribed from FlatTerm to CBOR bytes.

Expectations that are not visible in the Haskell source (GHC's ``Read Word64``,
Aeson's duplicate keys, ``readIncremental``'s chunking) were measured against
the pinned ledger oracle; the same cases run against it in
``tests/conformance/storage/test_ledger_snapshot_container.py``.

Haskell: OC/Storage/LedgerDB/Snapshots.hs, OC/Storage/LedgerDB/V2/InMemory.hs:154-275,
OC/Util/CRC.hs:20-26, OC/Util/CBOR.hs:198-232 (``OC`` =
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import zlib
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import Decoder, DecoderErrorDeserialiseFailure, Version
from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.fs.api import FsError, FsErrorType, MountPoint, mk_fs_path
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.ledger_db import snapshots as sn
from vibe.cardano.storage.ledger_db.api import (
    DiskSnapshot,
    InitFailureGenesis,
    InitFailureRead,
    MetadataBackendMismatch,
    MetadataFileDoesNotExist,
    MetadataInvalid,
    ReadMetadataError,
    ReadSnapshotDataCorruption,
    ReadSnapshotFailed,
    ReadSnapshotIsLegacy,
)

pytestmark = pytest.mark.golden

REPO = Path(__file__).resolve().parents[5]
LEDGER_VECTORS = REPO / "tests/conformance/vectors/ledger"
SNAPSHOTS = {
    "devnet-1349": LEDGER_VECTORS / "devnet-conway/snapshot/1349_db-analyser",
    "devnet-1358": LEDGER_VECTORS / "devnet-conway-n2c/snapshot/1358_db-analyser",
}
CHAINS = {
    "devnet-1349": LEDGER_VECTORS / "devnet-conway/chain.json",
    "devnet-1358": LEDGER_VECTORS / "devnet-conway-n2c/chain.json",
}
ORACLE_META = LEDGER_VECTORS / "apply_tx.meta.json"
DISK_GOLDEN = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"

if not all(p.is_dir() for p in SNAPSHOTS.values()):
    pytest.skip("m7.0.10 ledger snapshot vectors not present", allow_module_level=True)

NAMES = sorted(SNAPSHOTS)


def _tip(name: str) -> RealPoint:
    """The snapshot's tip as the capture recorded it (``chain.json``)."""
    chain = json.loads(CHAINS[name].read_text())
    return RealPoint(chain["tip_slot"], bytes.fromhex(chain["tip_hash"]))


def _codec(tip: RealPoint | None) -> sn.SnapshotCodec:
    return sn.opaque_codec(lambda _st: tip)


def _copy(name: str, root: Path, as_name: str | None = None) -> Path:
    src = SNAPSHOTS[name]
    dst = root / (as_name or src.name)
    shutil.copytree(src, dst)
    return dst


def _fs(root: Path):
    return io_has_fs(MountPoint(str(root)))


# ---------------------------------------------------------------------------
# Names (Snapshots.hs:297-323, :438-459)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "want"),
    [
        ("1349_db-analyser", DiskSnapshot(1349, "db-analyser")),
        ("1358_db-analyser", DiskSnapshot(1358, "db-analyser")),
        # The example in the dsSuffix comment (Snapshots.hs:178-181).
        ("4492799_last_Byron", DiskSnapshot(4492799, "last_Byron")),
        ("100", DiskSnapshot(100, None)),
        # break (== '_') "100_" = ("100", "_"): suffix' = Just "" (Snapshots.hs:310-315).
        ("100_", DiskSnapshot(100, "")),
        ("_x", None),
        ("", None),
        ("abc", None),
        ("ledger", None),
    ],
)
def test_snapshot_from_path(name: str, want: DiskSnapshot | None) -> None:
    assert sn.snapshot_from_path(name) == want


#: ``readMaybe :: Maybe Word64`` of the prefix, measured with the pinned 11.2.4
#: oracle's ``snapshotFromPath`` (the conformance test re-runs every row).
READ_WORD64 = [
    (" 12_x", 12),
    ("12 _x", 12),
    ("(1349)_paren", 1349),
    ("( (7) )_x", 7),
    ("-1_neg", 2**64 - 1),
    ("(-2)_x", 2**64 - 2),
    ("- 3_x", 2**64 - 3),
    ("0x10_hex", 16),
    ("0XfF_x", 255),
    ("0o17_x", 15),
    ("007_x", 7),
    ("18446744073709551616_x", 0),
    ("1e3_exp", None),
    ("12.0_x", None),
    ("12._x", None),
    ("+1_x", None),
    ("--1_x", None),
    ("-+1_x", None),
    ("0b1_x", None),
    ("0x_x", None),
    ("1 2_x", None),
    ("(1_x", None),
    ("\u0663_x", None),  # ARABIC-INDIC DIGIT THREE: not an ASCII digit
    ("\x1c7_x", None),  # Python's isspace takes U+001C, GHC's isSpace does not
    ("\xa07_x", 7),  # NO-BREAK SPACE is a GHC space
]


@pytest.mark.parametrize(("name", "number"), READ_WORD64)
def test_snapshot_from_path_reads_like_ghc(name: str, number: int | None) -> None:
    ds = sn.snapshot_from_path(name)
    assert (None if ds is None else ds.ds_number) == number
    if ds is not None:
        assert ds.ds_suffix == name.partition("_")[2]


def test_names_and_paths() -> None:
    """``snapshotToDirName`` is ``show dsNumber``, so a non-canonical name maps elsewhere."""
    ds = DiskSnapshot(1349, "db-analyser")
    assert sn.snapshot_to_dir_name(ds) == "1349_db-analyser"
    assert sn.snapshot_to_dir_name(DiskSnapshot(7, None)) == "7"
    assert sn.snapshot_to_dir_name(DiskSnapshot(7, "")) == "7_"
    assert sn.snapshot_to_dir_name(sn.snapshot_from_path("0x10_hex")) == "16_hex"
    assert sn.snapshot_to_dir_path(ds) == mk_fs_path(["1349_db-analyser"])
    assert sn.snapshot_to_state_path(ds) == mk_fs_path(["1349_db-analyser", "state"])
    assert sn.snapshot_to_tables_path(ds) == mk_fs_path(["1349_db-analyser", "tables"])
    assert sn.snapshot_to_metadata_path(ds) == mk_fs_path(["1349_db-analyser", "meta"])
    assert sn.snapshot_to_checksum_path(ds) == mk_fs_path(["1349_db-analyser", "checksum"])
    assert sn.show_fs_path(sn.snapshot_to_metadata_path(ds)) == "1349_db-analyser/meta"
    assert sn.disk_snapshot_is_temporary(DiskSnapshot(7, None))
    assert sn.disk_snapshot_is_permanent(DiskSnapshot(7, ""))


def test_list_snapshots_highest_number_first(tmp_path: Path) -> None:
    """``sortOn (Down . dsNumber)`` of the parsed names; files count; ties keep ``Set`` order."""
    for d in ("100", "200_x", "50", "200", "junk", "200_a"):
        (tmp_path / d).mkdir()
    (tmp_path / "300").write_bytes(b"")
    assert sn.default_list_snapshots(_fs(tmp_path)) == [
        DiskSnapshot(300, None),
        DiskSnapshot(200, None),
        DiskSnapshot(200, "a"),
        DiskSnapshot(200, "x"),
        DiskSnapshot(100, None),
        DiskSnapshot(50, None),
    ]


def test_trim_keeps_the_newest_temporaries_and_every_permanent(tmp_path: Path) -> None:
    """``trimSnapshots`` (Snapshots.hs:416-433) with ``defaultDeleteSnapshotIfTemporary``."""
    for d in ("10", "20", "30", "40", "5_keep", "50_keep"):
        (tmp_path / d).mkdir()
    fs = _fs(tmp_path)
    traced: list[object] = []
    deleted = sn.trim_snapshots(
        lambda: sn.default_list_snapshots(fs),
        lambda ds: sn.default_delete_snapshot_if_temporary(fs, traced.append, ds),
        2,
    )
    assert deleted == [DiskSnapshot(20, None), DiskSnapshot(10, None)]
    assert traced == [sn.DeletedSnapshot(ds) for ds in deleted]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["30", "40", "50_keep", "5_keep"]
    assert sn.trim_snapshots(lambda: sn.default_list_snapshots(fs), lambda ds: None, 0) == [
        DiskSnapshot(40, None),
        DiskSnapshot(30, None),
    ]


def test_delete_if_temporary_branches(tmp_path: Path) -> None:
    """Permanent: untouched, no trace. Missing directory: still traced. Exceptions: swallowed."""
    fs = _fs(tmp_path)
    (tmp_path / "9_keep").mkdir()
    traced: list[object] = []
    sn.default_delete_snapshot_if_temporary(fs, traced.append, DiskSnapshot(9, "keep"))
    assert (tmp_path / "9_keep").is_dir() and traced == []
    sn.default_delete_snapshot_if_temporary(fs, traced.append, DiskSnapshot(8, None))
    assert traced == [sn.DeletedSnapshot(DiskSnapshot(8, None))]

    def boom(_ev: object) -> None:
        raise RuntimeError("tracer failed")

    (tmp_path / "7").mkdir()
    sn.default_delete_snapshot_if_temporary(fs, boom, DiskSnapshot(7, None))
    assert not (tmp_path / "7").exists()


# ---------------------------------------------------------------------------
# meta (Snapshots.hs:212-268, :338-369)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", NAMES)
def test_meta_parses_and_re_encodes_byte_for_byte(name: str) -> None:
    raw = (SNAPSHOTS[name] / "meta").read_bytes()
    meta = sn.decode_snapshot_metadata(raw)
    assert isinstance(meta, sn.SnapshotMetadata)
    assert meta.snapshot_backend is sn.SnapshotBackend.UTXOHD_MEM
    assert meta.snapshot_tables_codec_version is sn.TablesCodecVersion.TABLES_CODEC_VERSION1
    assert sn.encode_snapshot_metadata(meta) == raw


_GOOD = {"backend": "utxohd-mem", "checksum": 3018017333, "tablesCodecVersion": 1}


def _meta(**over: object) -> bytes:
    d = dict(_GOOD)
    for k, v in over.items():
        if v is _DROP:
            d.pop(k)
        else:
            d[k] = v
    return json.dumps(d).encode()


_DROP = object()


@pytest.mark.parametrize(
    "raw",
    [
        _meta(tablesCodecVersion=_DROP),  # pre-10.7 meta
        _meta(tablesCodecVersion=2),  # enforceVersion (Snapshots.hs:224-227)
        _meta(tablesCodecVersion=256),  # not a Word8
        _meta(tablesCodecVersion=1.5),
        _meta(checksum=2**32),  # not a Word32
        _meta(checksum=-1),
        _meta(checksum=1.5),
        _meta(checksum="3018017333"),
        _meta(checksum=True),
        _meta(checksum=_DROP),
        _meta(backend="utxohd-foo"),  # "unknown SnapshotBackend"
        _meta(backend=1),
        _meta(backend=_DROP),
        b"[]",
        b"",
        b"{",
        b'{"backend":"utxohd-mem","checksum":NaN,"tablesCodecVersion":1}',
        b'{"backend":"utxohd-mem","checksum":3018017333,"tablesCodecVersion":1} x',
        b'\xff{"backend":"utxohd-mem"}',
    ],
)
def test_meta_invalid(raw: bytes) -> None:
    assert isinstance(sn.decode_snapshot_metadata(raw), MetadataInvalid)


@pytest.mark.parametrize(
    "raw",
    [
        b' {"backend":"utxohd-mem","checksum":3018017333.0,"tablesCodecVersion":1.0}\n',
        b'{"backend":"utxohd-mem","checksum":3.018017333e9,"tablesCodecVersion":1,"x":[]}',
        b'{"tablesCodecVersion":1,"checksum":3018017333,"backend":"utxohd-mem"}',
    ],
)
def test_meta_accepts_what_aeson_accepts(raw: bytes) -> None:
    """Aeson reads numbers as ``Scientific``: an integral ``1.0`` or ``3.0e9`` is an integer."""
    assert sn.decode_snapshot_metadata(raw) == sn.SnapshotMetadata(
        sn.SnapshotBackend.UTXOHD_MEM, 3018017333, sn.TablesCodecVersion.TABLES_CODEC_VERSION1
    )


def test_meta_duplicate_key_keeps_the_first() -> None:
    """Measured: the 11.2.4 oracle reports ``MetadataBackendMismatch`` for this meta."""
    raw = (
        b'{"backend":"utxohd-lsm","backend":"utxohd-mem",'
        b'"checksum":3018017333,"tablesCodecVersion":1}'
    )
    meta = sn.decode_snapshot_metadata(raw)
    assert isinstance(meta, sn.SnapshotMetadata)
    assert meta.snapshot_backend is sn.SnapshotBackend.UTXOHD_LSM


def test_load_meta_missing_or_a_directory(tmp_path: Path) -> None:
    fs = _fs(tmp_path)
    (tmp_path / "1").mkdir()
    assert sn.load_snapshot_metadata(fs, DiskSnapshot(1, None)) == MetadataFileDoesNotExist()
    (tmp_path / "1" / "meta").mkdir()
    assert sn.load_snapshot_metadata(fs, DiskSnapshot(1, None)) == MetadataFileDoesNotExist()


def test_write_meta_must_be_new(tmp_path: Path) -> None:
    fs = _fs(tmp_path)
    (tmp_path / "1").mkdir()
    meta = sn.decode_snapshot_metadata(_meta())
    sn.write_snapshot_metadata(fs, DiskSnapshot(1, None), meta)
    assert (tmp_path / "1" / "meta").read_bytes() == sn.encode_snapshot_metadata(meta)
    with pytest.raises(FsError) as e:
        sn.write_snapshot_metadata(fs, DiskSnapshot(1, None), meta)
    assert e.value.fs_error_type is FsErrorType.FS_RESOURCE_ALREADY_EXIST


# ---------------------------------------------------------------------------
# crcOfConcat (Util/CRC.hs:20-26)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", NAMES)
def test_crc_of_concat_is_the_meta_checksum(name: str) -> None:
    d = SNAPSHOTS[name]
    state, tables = (d / "state").read_bytes(), (d / "tables").read_bytes()
    meta = sn.decode_snapshot_metadata((d / "meta").read_bytes())
    assert sn.crc_of_concat(zlib.crc32(state), zlib.crc32(tables)) == meta.snapshot_checksum
    assert zlib.crc32(state + tables) != meta.snapshot_checksum


# ---------------------------------------------------------------------------
# encodeL / decodeLBackwardsCompatible (Snapshots.hs:461-512)
# ---------------------------------------------------------------------------

#: ``golden_ledger`` (Serialisation.hs:37-42): [TkListLen 2, TkInt 1, TkInt 100].
GOLDEN_LEDGER = bytes.fromhex("82011864")
#: ``golden_ChainSummary`` (Serialisation.hs:46-59): [TkListLen 3, TkListLen 1,
#: TkListLen 2, TkInt 3, TkListBegin, TkInt 0, TkInt 0, TkBreak, TkInt 10, TkInt 100].
GOLDEN_CHAIN_SUMMARY = bytes.fromhex("838182039f0000ff0a1864")


def _int(d: Decoder) -> int:
    return d.decode_int()


def _skip(d: Decoder) -> None:
    d.skip_term()  # type: ignore[attr-defined]


def test_encode_l_golden() -> None:
    """``test_encode_ledger`` (Serialisation.hs:61-65)."""
    assert sn.encode_l(bytes.fromhex("1864")) == GOLDEN_LEDGER


@pytest.mark.parametrize("golden", [GOLDEN_LEDGER, GOLDEN_CHAIN_SUMMARY])
def test_decode_l_goldens(golden: bytes) -> None:
    """``test_decode_ledger`` and ``test_decode_ChainSummary`` (Serialisation.hs:67-82).

    ``TestBlock``'s hash is a list (``TestHash``), read here as one term.
    """
    d = VersionedDecoder(golden, Version(2))
    assert sn.decode_l_backwards_compatible(d, _int, _skip) == 100
    assert d.at_end()


def test_old_format_with_origin_tip() -> None:
    """``decodeWithOrigin`` of ``Origin`` is the empty list."""
    d = VersionedDecoder(bytes.fromhex("83800a1864"), Version(2))
    assert sn.decode_l_backwards_compatible(d, _int, _skip) == 100


@pytest.mark.parametrize(
    ("data", "exc", "text"),
    [
        (bytes.fromhex("82021864"), sn.UnknownSnapshotEncodingVersion, "UnknownVersion 2"),
        (bytes.fromhex("80"), sn.InvalidSnapshotStart, "invalid start Just 0"),
        (bytes.fromhex("84"), sn.InvalidSnapshotStart, "invalid start Just 4"),
        (bytes.fromhex("a0"), sn.InvalidSnapshotStart, "invalid start Nothing"),
        (bytes.fromhex("9f"), sn.InvalidSnapshotStart, "invalid start Nothing"),
    ],
)
def test_decode_l_failures(data: bytes, exc: type, text: str) -> None:
    with pytest.raises(exc) as e:
        sn.decode_l_backwards_compatible(VersionedDecoder(data, Version(2)), _int, _skip)
    assert text in e.value.message


@pytest.mark.parametrize("name", NAMES)
def test_state_file_splits_and_re_encodes(name: str) -> None:
    """``[1, [ledger, headerState, perasState]]``, written back byte for byte."""
    state = (SNAPSHOTS[name] / "state").read_bytes()
    codec = _codec(_tip(name))
    d = VersionedDecoder(state, Version(2))
    ext = sn.decode_l_backwards_compatible(
        d, codec.decode_ext_ledger_state, codec.decode_header_hash
    )
    assert d.at_end()
    assert len(ext.items) == 3
    assert sn.encode_l(codec.encode_ext_ledger_state(ext)) == state


def test_state_file_is_what_haskell_re_encodes() -> None:
    """The oracle loaded 1349 and re-encoded its ``ExtLedgerState``: the same bytes."""
    want = json.loads(ORACLE_META.read_text())["snapshot_digests"]
    state = (SNAPSHOTS["devnet-1349"] / "state").read_bytes()
    assert hashlib.sha256(state).hexdigest() == want["ext_ledger_state_sha256"]
    assert (want["tip_slot"], want["tip_hash"]) == (
        _tip("devnet-1349").slot,
        _tip("devnet-1349").hash.hex(),
    )


EXT_GOLDENS = sorted(DISK_GOLDEN.glob("ExtLedgerState_*"))


@pytest.mark.parametrize("path", EXT_GOLDENS, ids=lambda p: p.name)
def test_ext_ledger_state_goldens_go_through_encode_l(path: Path) -> None:
    golden = path.read_bytes()
    codec = _codec(None)
    data = sn.encode_l(golden)
    d = VersionedDecoder(data, Version(2))
    ext = sn.decode_l_backwards_compatible(
        d, codec.decode_ext_ledger_state, codec.decode_header_hash
    )
    assert d.at_end() and len(ext.items) == 3
    assert codec.encode_ext_ledger_state(ext) == golden


# ---------------------------------------------------------------------------
# tables (Ledger/Tables.hs:276-292, Cardano/Ledger.hs:187-255)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", NAMES)
def test_tables_file_splits_and_re_encodes(name: str) -> None:
    tables = (SNAPSHOTS[name] / "tables").read_bytes()
    codec = _codec(_tip(name))
    d = VersionedDecoder(tables, Version(2))
    values = sn.values_mk_decoder(codec, None, d)
    assert d.at_end()
    assert sn.values_mk_encoder(codec, None, values) == tables
    if name == "devnet-1349":
        want = json.loads(ORACLE_META.read_text())["snapshot_digests"]
        assert len(values) == want["utxo_size"]


def test_tables_refuse_a_duplicate_key() -> None:
    """``decodeMapLikeEnforceNoDuplicates`` at Conway (cardano-ledger-binary Decoder.hs:800-816)."""
    data = bytes.fromhex("81a2" + "4101" + "4102" + "4101" + "4103")
    with pytest.raises(DecoderErrorDeserialiseFailure):
        sn.values_mk_decoder(_codec(None), None, VersionedDecoder(data, Version(2)))


def test_tables_indefinite_map_beyond_23_entries() -> None:
    """``variableMapLenEncoding``: indefinite above 23 entries (Encoder.hs:436-443)."""
    values = {bytes([i]) * 34: b"\x00" for i in range(24)}
    enc = sn.values_mk_encoder(_codec(None), None, values)
    assert enc[:2] == b"\x81\xbf" and enc[-1:] == b"\xff"
    d = VersionedDecoder(enc, Version(2))
    assert sn.values_mk_decoder(_codec(None), None, d) == values and d.at_end()


# ---------------------------------------------------------------------------
# readIncremental (Util/CBOR.hs:198-232)
# ---------------------------------------------------------------------------


def _bstr_of_len(total: int) -> bytes:
    """A CBOR byte string whose encoding is exactly ``total`` bytes (``0x59`` header)."""
    return b"\x59" + (total - 3).to_bytes(2, "big") + b"\x00" * (total - 3)


def _read(tmp_path: Path, data: bytes):
    (tmp_path / "f").write_bytes(data)
    return sn.read_incremental(_fs(tmp_path), lambda d: d.decode_bytes(), mk_fs_path(["f"]))


def test_read_incremental_whole_file(tmp_path: Path) -> None:
    data = _bstr_of_len(100)
    value, crc = _read(tmp_path, data)
    assert len(value) == 97 and crc == zlib.crc32(data)


def test_read_incremental_never_reads_past_the_chunk_it_finished_in(tmp_path: Path) -> None:
    """Measured with the oracle: a ``tables`` file ending at 32752 bytes plus junk loads."""
    data = _bstr_of_len(sn.DEFAULT_CHUNK_SIZE)
    value, crc = _read(tmp_path, data + b"\xde\xad")
    assert len(value) == sn.DEFAULT_CHUNK_SIZE - 3 and crc == zlib.crc32(data)
    data = _bstr_of_len(2 * sn.DEFAULT_CHUNK_SIZE)
    _, crc = _read(tmp_path, data + b"\x00" * 5)
    assert crc == zlib.crc32(data)


def test_read_incremental_trailing_bytes_are_the_rest_of_the_chunk(tmp_path: Path) -> None:
    """Measured with the oracle: ``TrailingBytes "\\222"``, the one junk byte in the chunk."""
    data = _bstr_of_len(sn.DEFAULT_CHUNK_SIZE - 1)
    assert _read(tmp_path, data + b"\xde\xad") == sn.TrailingBytes(b"\xde")
    assert _read(tmp_path, _bstr_of_len(10) + b"\x01\x02") == sn.TrailingBytes(b"\x01\x02")


@pytest.mark.parametrize("data", [b"", b"\x59\x00\x10\x00"])
def test_read_incremental_failures(tmp_path: Path, data: bytes) -> None:
    r = _read(tmp_path, data)
    assert isinstance(r, sn.ReadFailed)
    assert isinstance(r.error, DecoderErrorDeserialiseFailure) and r.error.label == ""


def test_read_incremental_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FsError) as e:
        sn.read_incremental(_fs(tmp_path), lambda d: d.decode_bytes(), mk_fs_path(["nope"]))
    assert e.value.fs_error_type is FsErrorType.FS_RESOURCE_DOES_NOT_EXIST


# ---------------------------------------------------------------------------
# loadSnapshot (V2/InMemory.hs:227-275): every outcome, in Haskell's order
# ---------------------------------------------------------------------------

DS = DiskSnapshot(1349, "db-analyser")
META_PATH = "1349_db-analyser/meta"


def _load(root: Path, tip: RealPoint | None = None, ds: DiskSnapshot = DS):
    return sn.load_snapshot(_fs(root), _codec(_tip("devnet-1349") if tip is None else tip), ds)


@pytest.mark.parametrize("name", NAMES)
def test_load_the_haskell_snapshots(name: str, tmp_path: Path) -> None:
    d = _copy(name, tmp_path)
    ds = sn.snapshot_from_path(d.name)
    got = sn.load_snapshot(_fs(tmp_path), _codec(_tip(name)), ds)
    assert isinstance(got, sn.LoadedSnapshot)
    assert got.point == _tip(name)
    assert len(got.state.items) == 3
    assert len(got.tables) == 9


def test_load_legacy_file_first(tmp_path: Path) -> None:
    (tmp_path / "1349_db-analyser").write_bytes(b"")
    assert _load(tmp_path) == InitFailureRead(ReadSnapshotIsLegacy())


def test_load_missing_meta(tmp_path: Path) -> None:
    d = _copy("devnet-1349", tmp_path)
    (d / "meta").unlink()
    (d / "state").write_bytes(b"garbage")
    assert _load(tmp_path) == InitFailureRead(
        ReadMetadataError(META_PATH, MetadataFileDoesNotExist())
    )


@pytest.mark.parametrize("backend", ["utxohd-lsm", "utxohd-lmdb"])
def test_load_backend_mismatch_before_the_state(tmp_path: Path, backend: str) -> None:
    d = _copy("devnet-1349", tmp_path)
    (d / "meta").write_bytes(_meta(backend=backend))
    (d / "state").write_bytes(b"garbage")
    assert _load(tmp_path) == InitFailureRead(
        ReadMetadataError(META_PATH, MetadataBackendMismatch())
    )


def test_load_meta_invalid(tmp_path: Path) -> None:
    d = _copy("devnet-1349", tmp_path)
    (d / "meta").write_bytes(_meta(tablesCodecVersion=_DROP))
    got = _load(tmp_path)
    assert isinstance(got, InitFailureRead) and isinstance(got.error, ReadMetadataError)
    assert got.error.path == META_PATH and isinstance(got.error.error, MetadataInvalid)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: s[:-1],  # truncated
        lambda s: s + b"\x00",  # trailing byte in the last chunk
        lambda s: b"\x82\x02" + s[2:],  # encoding version 2
        lambda s: b"\x84" + s[1:],  # invalid start
    ],
)
def test_load_state_read_failure_before_the_crc(tmp_path: Path, mutate) -> None:
    d = _copy("devnet-1349", tmp_path)
    (d / "state").write_bytes(mutate((d / "state").read_bytes()))
    got = _load(tmp_path)
    assert isinstance(got, InitFailureRead) and isinstance(got.error, ReadSnapshotFailed)


def test_load_origin_before_the_tables(tmp_path: Path) -> None:
    d = _copy("devnet-1349", tmp_path)
    (d / "tables").unlink()
    fs = _fs(tmp_path)
    assert sn.load_snapshot(fs, sn.opaque_codec(lambda _st: None), DS) == InitFailureGenesis()


def test_load_tables_read_failure(tmp_path: Path) -> None:
    d = _copy("devnet-1349", tmp_path)
    (d / "tables").write_bytes((d / "tables").read_bytes()[:-3])
    got = _load(tmp_path)
    assert isinstance(got, InitFailureRead) and isinstance(got.error, ReadSnapshotFailed)


@pytest.mark.parametrize("target", ["tables", "state", "meta"])
def test_load_data_corruption(tmp_path: Path, target: str) -> None:
    """A flipped byte inside a key's TxId (tables), the ledger item (state), or the CRC (meta)."""
    d = _copy("devnet-1349", tmp_path)
    if target == "meta":
        (d / "meta").write_bytes(_meta(checksum=3018017334))
    else:
        raw = bytearray((d / target).read_bytes())
        raw[10 if target == "tables" else 200] ^= 0x01
        (d / target).write_bytes(bytes(raw))
    assert _load(tmp_path) == InitFailureRead(ReadSnapshotDataCorruption())


@pytest.mark.parametrize("missing", ["state", "tables"])
def test_load_missing_data_file_raises(tmp_path: Path, missing: str) -> None:
    """``withFile`` throws ``FsResourceDoesNotExist`` (measured with the oracle for ``tables``)."""
    d = _copy("devnet-1349", tmp_path)
    (d / missing).unlink()
    with pytest.raises(FsError) as e:
        _load(tmp_path)
    assert e.value.fs_error_type is FsErrorType.FS_RESOURCE_DOES_NOT_EXIST


# ---------------------------------------------------------------------------
# implTakeSnapshot (V2/InMemory.hs:154-227)
# ---------------------------------------------------------------------------


def _loaded(name: str, root: Path) -> sn.LoadedSnapshot:
    _copy(name, root)
    got = sn.load_snapshot(
        _fs(root), _codec(_tip(name)), sn.snapshot_from_path(SNAPSHOTS[name].name)
    )
    assert isinstance(got, sn.LoadedSnapshot)
    return got


@pytest.mark.parametrize("name", NAMES)
def test_take_snapshot_writes_haskell_bytes(name: str, tmp_path: Path) -> None:
    """Re-writing the loaded snapshot gives the three files db-analyser wrote."""
    got = _loaded(name, tmp_path / "src")
    out = tmp_path / "out"
    out.mkdir()
    fs = _fs(out)
    codec = _codec(got.point)
    traced: list[object] = []
    r = sn.take_snapshot(
        fs,
        codec,
        traced.append,
        "db-analyser",
        got.state,
        sn.in_memory_take_handle_snapshot(fs, codec, got.tables),
    )
    ds = DiskSnapshot(got.point.slot, "db-analyser")
    assert r == (ds, got.point)
    for f in ("state", "tables", "meta"):
        assert (out / SNAPSHOTS[name].name / f).read_bytes() == (SNAPSHOTS[name] / f).read_bytes()
    assert [type(t.edge) for t in traced] == [sn.RisingEdge, sn.FallingEdgeWith]
    assert all(t.snapshot == ds and t.point == got.point for t in traced)


def test_take_snapshot_skips_an_existing_name_and_origin(tmp_path: Path) -> None:
    got = _loaded("devnet-1349", tmp_path)
    fs = _fs(tmp_path)
    codec = _codec(got.point)
    called: list[object] = []
    take = sn.in_memory_take_handle_snapshot(fs, codec, got.tables)
    assert sn.take_snapshot(fs, codec, called.append, "db-analyser", got.state, take) is None
    assert sn.take_snapshot(fs, _codec(None), called.append, None, got.state, take) is None
    assert called == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["1349_db-analyser"]


def test_take_snapshot_without_a_tables_crc(tmp_path: Path) -> None:
    """``maybe crc1 (crcOfConcat crc1) crc2``: a handle with no CRC leaves ``crcState``."""
    got = _loaded("devnet-1349", tmp_path / "src")
    (tmp_path / "out").mkdir()
    fs = _fs(tmp_path / "out")
    sn.take_snapshot(fs, _codec(got.point), lambda _e: None, None, got.state, lambda _s, _n: None)
    d = tmp_path / "out" / "1349"
    assert sorted(p.name for p in d.iterdir()) == ["meta", "state"]
    meta = sn.decode_snapshot_metadata((d / "meta").read_bytes())
    assert meta.snapshot_checksum == zlib.crc32((d / "state").read_bytes())
