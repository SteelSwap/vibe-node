"""The LedgerDB snapshot container and codecs against cardano-node 11.2.4's own ``loadSnapshot`` (m7.6.4a, m7.6.4c).

Every case is a snapshot directory built from the db-analyser 11.2.4 devnet
snapshot (``tests/conformance/vectors/ledger/devnet-conway/snapshot/1349_db-analyser``),
damaged in one way. The pinned ledger oracle opens it with the V2 in-memory
backend's ``openStateRefFromSnapshot`` = ``loadSnapshot``
(V2/InMemory.hs:227-275; ``load_snapshot`` in infra/ledger-oracle); vibe opens
it with ``storage.ledger_db.snapshots.load_snapshot``. The two outcomes must be
the same ``SnapshotFailure`` constructor chain (with the ``meta`` path), the
same exception, or both a success with the same number of UTxO entries.

The cases: directory names (``snapshotFromPath``'s ``readMaybe``), every
``meta`` failure, a file in place of the directory, ``state`` and ``tables``
read failures, ``crcOfConcat`` mismatches, ``readIncremental``'s 32752-byte
chunk boundary, missing data files, and every point at which a SIGKILL can
interrupt a snapshot write (``snapshot_sigkill_child.py``).

Every container case runs twice on the vibe side. With the opaque codec (the
items of the ``ExtLedgerState`` and the table entries as bytes) it checks the
container; the cases keep every MemPack ``TxIn``/``TxOut`` and every ledger
field well-formed. With the Cardano codec
(``consensus.ledger.snapshot.cardano_snapshot_codec``, m7.6.4c) the same cases
check the ledger codecs *through* the container, the node's path. The ledger
cases L1-L10 (``vibe.cardano.testing.ledger_snapshot_cases``) damage the
ledger fields and the MemPack bytes instead, checksums recomputed, and run
with the Cardano codec only: they confirm the expectations
``packages/vibe-cardano/tests/storage/ledger_db_snapshots/test_cardano_codec.py``
transcribes from the Haskell decoders. L11 (a CBOR ``TxOut`` in the tables)
checks Haskell's answer only: vibe refuses it until m7.1.8 (strict xfail
there). ``Origin`` (``InitFailureGenesis``) is not covered: no committed
snapshot is at Origin.

Needs the pinned ledger oracle image, so ``oracle``: never in CI, skipped
without the image.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import Version
from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.ledger.snapshot import cardano_snapshot_codec
from vibe.cardano.storage.fs.api import FsError, MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.ledger_db import snapshots as sn
from vibe.cardano.storage.ledger_db.api import (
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
from vibe.cardano.testing.ledger_snapshot_cases import (
    LEDGER_CASES,
    l11_cbor_tx_out,
    write_case,
)
from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    LedgerOracleError,
    SubprocessLedgerOracle,
    image_available,
    image_id,
    is_pinned,
)

pytestmark = pytest.mark.oracle

REPO = Path(__file__).resolve().parents[3]
ROOT = REPO / "tests/conformance/vectors/ledger/devnet-conway"
SRC = ROOT / "snapshot/1349_db-analyser"
CONFIG = ROOT / "env/configuration.yaml"
CHILD = REPO / "packages/vibe-cardano/tests/storage/ledger_db_snapshots/snapshot_sigkill_child.py"
CHUNK = sn.DEFAULT_CHUNK_SIZE

if not SRC.is_dir():
    pytest.skip("m7.0.10 ledger snapshot vectors not present", allow_module_level=True)

_CHAIN = json.loads((ROOT / "chain.json").read_text())
TIP = RealPoint(_CHAIN["tip_slot"], bytes.fromhex(_CHAIN["tip_hash"]))
CODECS = {"opaque": sn.opaque_codec(lambda _st: TIP), "cardano": cardano_snapshot_codec()}
STATE = (SRC / "state").read_bytes()
TABLES = (SRC / "tables").read_bytes()


# ---------------------------------------------------------------------------
# Case builders: each returns the snapshot directory path to open
# ---------------------------------------------------------------------------


def _meta_bytes(checksum: int | None = None, **over: object) -> bytes:
    d: dict[str, object] = {
        "backend": "utxohd-mem",
        "checksum": zlib.crc32(f"{zlib.crc32(STATE)}{zlib.crc32(TABLES)}".encode())
        if checksum is None
        else checksum,
        "tablesCodecVersion": 1,
    }
    for k, v in over.items():
        if v is None:
            d.pop(k)
        else:
            d[k] = v
    return json.dumps(d).encode()


def _snap(
    work: Path,
    name: str,
    *,
    state: bytes | None = STATE,
    tables: bytes | None = TABLES,
    meta: bytes | None = None,
    crc_tables: bytes | None = None,
) -> Path:
    """A snapshot directory; ``meta`` defaults to a valid one over ``state`` and ``crc_tables``."""
    d = work / name
    d.mkdir()
    if state is not None:
        (d / "state").write_bytes(state)
    if tables is not None:
        (d / "tables").write_bytes(tables)
    if meta is None:
        over = tables if crc_tables is None else crc_tables
        meta = _meta_bytes(sn.crc_of_concat(zlib.crc32(state or b""), zlib.crc32(over or b"")))
    if meta != b"<none>":
        (d / "meta").write_bytes(meta)
    return d


def _bstr(b: bytes, extra: int = 0) -> bytes:
    """A CBOR byte string, with a header ``extra`` bytes longer than canonical (cborg accepts it)."""
    n = len(b)
    head = {0: bytes([0x58, n]), 1: b"\x59" + n.to_bytes(2, "big")}
    head[3] = b"\x5a" + n.to_bytes(4, "big")
    head[7] = b"\x5b" + n.to_bytes(8, "big")
    return head[extra] + b


def _tables_of_size(total: int) -> bytes:
    """A Conway ``tables`` file of exactly ``total`` bytes: ``[map]`` of distinct keys.

    The values are the real ``TxOut``s of the 1349 snapshot, cycled; the keys are
    ``BigEndianTxIn``s with made-up ``TxId``s (any 32 bytes are a ``TxId``).
    The length is made exact with non-canonical byte-string headers on some keys.
    """
    d = VersionedDecoder(TABLES, Version(2))
    d.decode_list_len()
    values = []
    for _ in range(d.decode_map_len()):
        d.decode_bytes()
        values.append(d.decode_bytes())
    entries: list[list[object]] = []
    size = 4  # 0x81, then the 3-byte map header 0xb9 nn nn
    while True:
        key = len(entries).to_bytes(32, "big") + b"\x00\x00"
        value = values[len(entries) % len(values)]
        cost = len(_bstr(key)) + len(_bstr(value))
        if size + cost > total:
            break
        entries.append([key, value, 0])
        size += cost
    rest, i = total - size, 0
    for step in (7, 3, 1):
        while rest >= step:
            entries[i][2] = step
            rest -= step
            i += 1
    body = b"".join(_bstr(k, x) + _bstr(v) for k, v, x in entries)  # type: ignore[arg-type]
    out = b"\x81\xb9" + len(entries).to_bytes(2, "big") + body
    assert len(out) == total
    return out


def _flip(data: bytes, offset: int) -> bytes:
    b = bytearray(data)
    b[offset] ^= 0x01
    return bytes(b)


#: Directory names whose prefix tests GHC's ``readMaybe :: Maybe Word64``.
NAMES = [
    " 12_x",
    "12 _x",
    "(1349)_paren",
    "( (7) )_x",
    "-1_neg",
    "(-2)_x",
    "- 3_x",
    "0x10_hex",
    "0XfF_x",
    "0o17_x",
    "007_x",
    "18446744073709551616_x",
    "1e3_exp",
    "12.0_x",
    "12._x",
    "+1_x",
    "--1_x",
    "-+1_x",
    "0b1_x",
    "0x_x",
    "1 2_x",
    "(1_x",
    "\u0663_x",
    "\x1c7_x",
    "\xa07_x",
    "100_",
    "_x",
]


def _cases() -> dict[str, Callable[[Path], Path]]:
    tip_hash_at = STATE.index(TIP.hash)
    exact = _tables_of_size(CHUNK)
    short = _tables_of_size(CHUNK - 1)
    two = _tables_of_size(2 * CHUNK)
    cases: dict[str, Callable[[Path], Path]] = {
        "good": lambda w: _snap(w, "1349_good"),
        # meta
        "meta-missing": lambda w: _snap(w, "1349_nometa", meta=b"<none>"),
        "meta-dir": lambda w: _metadir(w),
        "meta-lsm": lambda w: _snap(w, "1349_lsm", meta=_meta_bytes(backend="utxohd-lsm")),
        "meta-lmdb": lambda w: _snap(w, "1349_lmdb", meta=_meta_bytes(backend="utxohd-lmdb")),
        "meta-foo": lambda w: _snap(w, "1349_foo", meta=_meta_bytes(backend="utxohd-foo")),
        "meta-no-version": lambda w: _snap(
            w, "1349_nover", meta=_meta_bytes(tablesCodecVersion=None)
        ),
        "meta-version-2": lambda w: _snap(w, "1349_v2", meta=_meta_bytes(tablesCodecVersion=2)),
        "meta-version-1.0": lambda w: _snap(
            w, "1349_v10", meta=_meta_bytes(tablesCodecVersion=1.0)
        ),
        "meta-checksum-float": lambda w: _snap(
            w,
            "1349_crcfloat",
            meta=_meta_bytes(float(sn.crc_of_concat(zlib.crc32(STATE), zlib.crc32(TABLES)))),
        ),
        "meta-checksum-exp": lambda w: _snap(
            w,
            "1349_crcexp",
            meta=_meta_bytes().replace(b"3018017333", b"3.018017333e9"),
        ),
        "meta-checksum-bool": lambda w: _snap(w, "1349_crcbool", meta=_meta_bytes(True)),
        "meta-checksum-big": lambda w: _snap(w, "1349_crcbig", meta=_meta_bytes(2**32)),
        "meta-extra-key": lambda w: _snap(w, "1349_extra", meta=_meta_bytes(x=[1])),
        "meta-dup-key": lambda w: _snap(
            w,
            "1349_dup",
            meta=_meta_bytes().replace(b"{", b'{"backend": "utxohd-lsm", ', 1),
        ),
        "meta-not-json": lambda w: _snap(w, "1349_notjson", meta=b"{"),
        "meta-nan": lambda w: _snap(
            w, "1349_nan", meta=_meta_bytes().replace(b"3018017333", b"NaN")
        ),
        "meta-bad-crc": lambda w: _snap(w, "1349_badcrc", meta=_meta_bytes(3018017334)),
        # legacy
        "legacy-file": lambda w: _file(w, "1349_legacy"),
        # state
        "state-truncated": lambda w: _snap(w, "1349_st_trunc", state=STATE[:-1]),
        "state-trailing": lambda w: _snap(w, "1349_st_trail", state=STATE + b"\x00"),
        "state-version-2": lambda w: _snap(w, "1349_st_v2", state=b"\x82\x02" + STATE[2:]),
        "state-invalid-start": lambda w: _snap(w, "1349_st_start", state=b"\x84" + STATE[1:]),
        "state-flipped-hash": lambda w: _snap(
            w,
            "1349_st_flip",
            state=_flip(STATE, tip_hash_at + 3),
            meta=_meta_bytes(),
        ),
        "state-missing": lambda w: _snap(w, "1349_st_missing", state=None, meta=_meta_bytes()),
        # tables
        "tables-truncated": lambda w: _snap(w, "1349_tb_trunc", tables=TABLES[:-3]),
        "tables-flipped-txid": lambda w: _snap(
            w, "1349_tb_flip", tables=_flip(TABLES, 10), meta=_meta_bytes()
        ),
        "tables-missing": lambda w: _snap(w, "1349_tb_missing", tables=None, meta=_meta_bytes()),
        "tables-chunk-exact": lambda w: _snap(w, "1349_ch_exact", tables=exact),
        "tables-chunk-junk-crc-prefix": lambda w: _snap(
            w, "1349_ch_prefix", tables=exact + b"\xde\xad", crc_tables=exact
        ),
        "tables-chunk-junk-crc-full": lambda w: _snap(
            w, "1349_ch_full", tables=exact + b"\xde\xad"
        ),
        "tables-chunk-short-junk": lambda w: _snap(
            w, "1349_ch_short", tables=short + b"\xde\xad", crc_tables=short
        ),
        "tables-two-chunks-junk": lambda w: _snap(
            w, "1349_ch_two", tables=two + b"\x00" * 5, crc_tables=two
        ),
    }
    for i, name in enumerate(NAMES):
        cases[f"name-{i}"] = lambda w, name=name: w / name
    for k in range(11):
        cases[f"sigkill-{k}"] = lambda w, k=k: _killed(w, k)
    return cases


def _metadir(work: Path) -> Path:
    d = _snap(work, "1349_metadir", meta=b"<none>")
    (d / "meta").mkdir()
    return d


def _file(work: Path, name: str) -> Path:
    (work / name).write_bytes(b"")
    return work / name


def _killed(work: Path, k: int) -> Path:
    out = work / f"sigkill{k}"
    out.mkdir()
    p = subprocess.run(
        [sys.executable, str(CHILD), str(SRC), str(out), str(TIP.slot), TIP.hash.hex(), str(k)],
        capture_output=True,
        timeout=120,
    )
    assert p.returncode in (0, -9), p.stderr.decode()
    return out / SRC.name


CASES = _cases()


def _ledger_case(work: Path, name: str) -> Path:
    damage = LEDGER_CASES[name][0] if name in LEDGER_CASES else l11_cbor_tx_out
    state, tables = damage(STATE, TABLES)
    return write_case(work / f"1349_{name.lower()}", state, tables)


# ---------------------------------------------------------------------------
# Outcomes, in one comparable form
# ---------------------------------------------------------------------------


_ASCII_TAB = (
    "NUL SOH STX ETX EOT ENQ ACK BEL BS HT LF VT FF CR SO SI "
    "DLE DC1 DC2 DC3 DC4 NAK SYN ETB CAN EM SUB ESC FS GS RS US"
).split()
_NAMED = {7: "a", 8: "b", 9: "t", 10: "n", 11: "v", 12: "f", 13: "r"}


def _show_bytes(b: bytes) -> str:
    """Haskell ``show`` of a ``ByteString``: ``showLitChar`` of each byte as a ``Char``.

    (GHC base ``GHC.Show``: numeric escapes above DEL, protected by ``\\&``
    before a digit; ``\\SO`` protected before ``H``; the ASCII control names.)
    """
    out = []
    for i, c in enumerate(b):
        nxt = b[i + 1] if i + 1 < len(b) else None
        if c > 0x7F:
            esc = f"\\{c}" + ("\\&" if nxt is not None and 0x30 <= nxt <= 0x39 else "")
        elif c == 0x7F:
            esc = "\\DEL"
        elif c == 0x5C:
            esc = "\\\\"
        elif c == 0x22:
            esc = '\\"'
        elif c >= 0x20:
            esc = chr(c)
        elif c in _NAMED:
            esc = "\\" + _NAMED[c]
        elif c == 14:
            esc = "\\SO" + ("\\&" if nxt == 0x48 else "")
        else:
            esc = "\\" + _ASCII_TAB[c]
        out.append(esc)
    return '"' + "".join(out) + '"'


def _ours(path: Path, codec: str = "opaque") -> tuple[str, int | None]:
    ds = sn.snapshot_from_path(path.name)
    if ds is None:
        return "not a snapshot name", None
    try:
        got = sn.load_snapshot(io_has_fs(MountPoint(str(path.parent))), CODECS[codec], ds)
    except FsError as e:
        return f"exception: {e.fs_error_type.value}", None
    match got:
        case sn.LoadedSnapshot():
            return "ok", len(got.tables)
        case InitFailureGenesis():
            return "InitFailureGenesis", None
        case InitFailureRead(error=ReadSnapshotIsLegacy()):
            return "InitFailureRead ReadSnapshotIsLegacy", None
        case InitFailureRead(error=ReadSnapshotDataCorruption()):
            return "InitFailureRead ReadSnapshotDataCorruption", None
        case InitFailureRead(error=ReadMetadataError(path=p, error=MetadataInvalid())):
            return f"InitFailureRead (ReadMetadataError {p} (MetadataInvalid))", None
        case (
            InitFailureRead(error=ReadMetadataError(path=p, error=MetadataFileDoesNotExist() as e))
            | InitFailureRead(
                error=ReadMetadataError(path=p, error=MetadataBackendMismatch() as e)
            )
        ):
            return f"InitFailureRead (ReadMetadataError {p} {type(e).__name__})", None
        case InitFailureRead(error=ReadSnapshotFailed(reason=r)) if r.startswith("TrailingBytes "):
            leftover = bytes.fromhex(r.removeprefix("TrailingBytes "))
            return (
                f"InitFailureRead (ReadSnapshotFailed (TrailingBytes {_show_bytes(leftover)}))",
                None,
            )
        case InitFailureRead(error=ReadSnapshotFailed(reason=r)) if r.startswith("ReadFailed "):
            return "InitFailureRead (ReadSnapshotFailed (ReadFailed))", None
    raise AssertionError(f"unexpected outcome {got!r}")


_PREFIX = "oracle rejected the request: "


def _theirs(o: SubprocessLedgerOracle, path: Path) -> tuple[str, int | None]:
    try:
        sid = o.load_snapshot(str(path), str(CONFIG))
    except LedgerOracleError as e:
        text = str(e)
        if "not a snapshot directory name" in text:
            return "not a snapshot name", None
        text = text.removeprefix(_PREFIX)
        if text.startswith("exception: "):
            return text.split(" for ")[0], None
        text = re.sub(r"\(MetadataInvalid \".*\"\)\)$", "(MetadataInvalid))", text)
        text = re.sub(r"\(ReadFailed .*\)\)$", "(ReadFailed))", text)
        return text, None
    n = o.digests_detailed(sid)["utxo_size"]
    o.drop_state(sid)
    return "ok", int(n)  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def work(tmp_path_factory: pytest.TempPathFactory) -> Path:
    w = tmp_path_factory.mktemp("snapshot-container")
    return w


@pytest.fixture(scope="module")
def oracle(work: Path) -> Iterator[SubprocessLedgerOracle]:
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(f"ledger oracle image {DEFAULT_IMAGE} is not built (infra/ledger-oracle)")
    if not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"{DEFAULT_IMAGE} is not a pinned build")
    with SubprocessLedgerOracle(mounts=[str(work), str(ROOT)]) as o:
        yield o


_BUILT: dict[str, Path] = {}
_THEIRS: dict[str, tuple[str, int | None]] = {}


def _case_path(case: str, work: Path) -> Path:
    """Build each case directory once; both codecs and the oracle open the same one."""
    if case not in _BUILT:
        _BUILT[case] = CASES[case](work) if case in CASES else _ledger_case(work, case)
    return _BUILT[case]


def _haskell(case: str, work: Path, oracle: SubprocessLedgerOracle) -> tuple[str, int | None]:
    if case not in _THEIRS:
        _THEIRS[case] = _theirs(oracle, _case_path(case, work))
    return _THEIRS[case]


@pytest.mark.parametrize("case", sorted(CASES))
@pytest.mark.parametrize("codec", sorted(CODECS))
def test_vibe_loads_as_haskell_loads(
    codec: str, case: str, work: Path, oracle: SubprocessLedgerOracle
) -> None:
    path = _case_path(case, work)
    assert _ours(path, codec) == _haskell(case, work, oracle)


@pytest.mark.parametrize("case", sorted(LEDGER_CASES))
def test_ledger_damage_loads_as_haskell_loads(
    case: str, work: Path, oracle: SubprocessLedgerOracle
) -> None:
    """L1-L10 through the Cardano codec: vibe's answer is Haskell's, and both are the
    answer ``ledger_snapshot_cases.LEDGER_CASES`` transcribes from the Haskell decoders.
    """
    path = _case_path(case, work)
    theirs = _haskell(case, work, oracle)
    assert _ours(path, "cardano") == theirs
    want = (
        ("ok", 9)
        if LEDGER_CASES[case][1]
        else ("InitFailureRead (ReadSnapshotFailed (ReadFailed))", None)
    )
    assert theirs == want


def test_haskell_loads_a_cbor_tx_out_in_the_tables(
    work: Path, oracle: SubprocessLedgerOracle
) -> None:
    """L11: Haskell's ``decShareCBOR`` takes a CBOR ``TxOut`` in the tables
    (Babbage/TxOut.hs:531-541); vibe refuses it until m7.1.8 (the strict xfail of
    ``test_cardano_codec.py::test_a_cbor_tx_out_in_the_tables_is_accepted_by_haskell``).
    """
    assert _haskell("L11-tables-cbor-tx-out", work, oracle) == ("ok", 9)


def test_the_cases_cover_every_outcome(tmp_path: Path) -> None:
    """Every ``loadSnapshot`` outcome but ``InitFailureGenesis`` is some case's (vibe side)."""
    seen = {re.sub(r" [^ ]*/meta", " <meta>", _ours(CASES[c](tmp_path))[0]) for c in sorted(CASES)}
    assert seen >= {
        "ok",
        "not a snapshot name",
        "exception: FsResourceDoesNotExist",
        "InitFailureRead ReadSnapshotIsLegacy",
        "InitFailureRead ReadSnapshotDataCorruption",
        "InitFailureRead (ReadMetadataError <meta> MetadataFileDoesNotExist)",
        "InitFailureRead (ReadMetadataError <meta> MetadataBackendMismatch)",
        "InitFailureRead (ReadMetadataError <meta> (MetadataInvalid))",
        "InitFailureRead (ReadSnapshotFailed (ReadFailed))",
        'InitFailureRead (ReadSnapshotFailed (TrailingBytes "\\222"))',
    }
