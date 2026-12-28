"""LedgerDB snapshots: the ``ledger/<slot>[_<suffix>]/`` container, read and written as Haskell does.

Plan module 6.4, part a (VNODE-651, part of VNODE-535). This is the part of
``Ouroboros.Consensus.Storage.LedgerDB.Snapshots`` and of the V2 in-memory
backend (``LedgerDB.V2.InMemory``) that reads and writes files and never looks
inside the ledger state: snapshot names, listing and trimming, the ``meta``
JSON, ``crcOfConcat``, the ``encodeL`` envelope of the ``state`` file,
``readIncremental``, the ``tables`` file wrapper and the order of the checks
``loadSnapshot`` makes and of the writes ``implTakeSnapshot`` makes.

What a ledger state *is* comes from a :class:`SnapshotCodec`, the Python
stand-in for the ``CodecConfig blk`` codecs Haskell passes in
(``decodeDiskExtLedgerState``, ``encodeDiskExtLedgerState``, the header-hash
``decode``, ``getTip``, ``decode/encodeTablesWithHint``). :func:`opaque_codec`
keeps the ``ExtLedgerState`` items and the table entries as their exact bytes,
for the container's own tests; the node's typed codec is
:func:`vibe.cardano.consensus.ledger.snapshot.cardano_snapshot_codec` (part c,
m7.6.4c), which plugs into the same seam. Part b (m7.6.4b) adds the
``SnapshotManager`` record, ``snapshotsMapM_``, ``destroySnapshots`` and the
``InvalidSnapshot`` trace; the ``StateRef`` operations live with the in-memory
backend (:mod:`vibe.cardano.storage.ledger_db.v2.in_memory`) and
``initialize`` with the LedgerDB API (:mod:`vibe.cardano.storage.ledger_db.api`).

Haskell, paths under ``vendor/ouroboros-consensus/`` at 88ae3dbc (cardano-node
11.2.4; ``OC`` is ``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus``):

* OC/Storage/LedgerDB/Snapshots.hs:166-185 ``DiskSnapshot``, :200-210
  ``ReadSnapshotErr``, :212-249 ``TablesCodecVersion`` and ``SnapshotMetadata``,
  :251-268 ``SnapshotBackend``, :297-323 names and listing, :326-336
  ``defaultDeleteSnapshotIfTemporary``, :338-369 the ``meta`` file, :383-414
  ``read``/``writeExtLedgerState``, :420-433 ``trimSnapshots``, :438-459 paths,
  :461-512 ``encodeL``/``decodeLBackwardsCompatible``, :1062-1076
  ``TraceSnapshotEvent``;
* OC/Storage/LedgerDB/V2/InMemory.hs:154-167 ``implTakeHandleSnapshot``,
  :189-227 ``implTakeSnapshot``, :227-278 ``loadSnapshot`` and
  ``snapshotToTablesPath``;
* OC/Util/CRC.hs:20-26 ``crcOfConcat``; OC/Util/CBOR.hs:198-232
  ``readIncremental``; OC/Util/Versioned.hs:96-162 ``encodeVersion`` and
  ``decodeVersionWithHook``; OC/Util/Enclose.hs ``Enclosing'``;
* OC/Ledger/Tables.hs:276-292 ``valuesMKEncoder``/``valuesMKDecoder``;
  ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Ledger.hs:187-255
  the Cardano ``SerializeTablesWithHint`` (``encodeMap encodeMemPack``).

Three behaviours here are not visible in the Haskell source and were measured
against the pinned ledger oracle (``tests/conformance/storage/test_ledger_snapshot_container.py``):
``snapshotFromPath`` parses with GHC's ``Read Word64`` (whitespace, parentheses,
``0x``/``0o``, a minus sign wrapping modulo 2^64); Aeson keeps the *first* of
two equal keys in ``meta``; ``readIncremental`` stops at the end of the chunk
the decoder finished in, so trailing bytes after a 32752-byte chunk boundary are
never read.
"""

from __future__ import annotations

import enum
import json
import mmap
import time
import zlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from vibe.cardano.binary.decoder import VersionedDecoder, enforce_size
from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderError,
    DecoderErrorDeserialiseFailure,
    DecoderErrorUnknownTag,
    TokenType,
    Version,
)
from vibe.cardano.binary.encoder import Encoder, variable_map_len_encoding
from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.fs.api import (
    AllowExisting,
    FsPath,
    HasFS,
    ReadMode,
    WriteMode,
    h_get_all,
    h_put_all,
    mk_fs_path,
    with_file,
)
from vibe.cardano.storage.ledger_db.api import (
    DiskSnapshot,
    InitFailureGenesis,
    InitFailureRead,
    MetadataBackendMismatch,
    MetadataErr,
    MetadataFileDoesNotExist,
    MetadataInvalid,
    ReadMetadataError,
    ReadSnapshotDataCorruption,
    ReadSnapshotFailed,
    ReadSnapshotIsLegacy,
    SnapshotFailure,
)
from vibe.cardano.storage.ledger_db.snapshot_policy import (
    ConfiguredSnapshotPolicy,
    SnapshotRequestCompleted,
    SnapshotRequestDelayed,
)

__haskell_module__ = "Ouroboros.Consensus.Storage.LedgerDB.Snapshots"

__all__ = [
    "DEFAULT_CHUNK_SIZE",
    "SNAPSHOT_ENCODING_VERSION1",
    "DeletedSnapshot",
    "FallingEdgeWith",
    "InvalidSnapshot",
    "InvalidSnapshotStart",
    "LoadedSnapshot",
    "OpaqueExtLedgerState",
    "ReadFailed",
    "RisingEdge",
    "SnapshotBackend",
    "SnapshotCodec",
    "SnapshotManager",
    "SnapshotMetadata",
    "TablesCodecVersion",
    "TookSnapshot",
    "TrailingBytes",
    "UnknownSnapshotEncodingVersion",
    "crc_of_concat",
    "decode_l_backwards_compatible",
    "decode_l_envelope",
    "decode_snapshot_metadata",
    "default_delete_snapshot_if_temporary",
    "default_list_snapshots",
    "destroy_snapshots",
    "disk_snapshot_is_permanent",
    "disk_snapshot_is_temporary",
    "encode_l",
    "encode_snapshot_metadata",
    "in_memory_take_handle_snapshot",
    "load_snapshot",
    "load_snapshot_metadata",
    "opaque_codec",
    "read_ext_ledger_state",
    "read_incremental",
    "show_fs_path",
    "snapshot_from_path",
    "snapshot_to_checksum_path",
    "snapshot_to_dir_name",
    "snapshot_to_dir_path",
    "snapshot_to_metadata_path",
    "snapshot_to_state_path",
    "snapshot_to_tables_path",
    "snapshots_map_m_",
    "take_snapshot",
    "trim_snapshots",
    "values_mk_decoder",
    "values_mk_encoder",
    "write_ext_ledger_state",
    "write_snapshot_metadata",
]

DEFAULT_CHUNK_SIZE = 32 * 1024 - 2 * 8
"""``Data.ByteString.Builder.Extra.defaultChunkSize`` (32 KiB minus two ``Int``s):
the size of each ``hGetSome`` in ``readIncremental`` (Util/CBOR.hs:217)."""

SNAPSHOT_ENCODING_VERSION1 = 1
"""``snapshotEncodingVersion1`` (Snapshots.hs:461-464): the only version 11.2.4 writes and reads."""

_PLAIN_CBOR = Version(2)
"""The ``state`` and ``tables`` envelopes are plain cborg (``Serialise``), with no
protocol version; a codec that needs one (the ``NewEpochState``, the era's
``TxOut``) sets its own, as ``snapshot_codec`` does."""


# ---------------------------------------------------------------------------
# DiskSnapshot names and paths (Snapshots.hs:297-323, :438-459)
# ---------------------------------------------------------------------------


def disk_snapshot_is_permanent(ds: DiskSnapshot) -> bool:
    """A named snapshot (one with a suffix) is never deleted.

    Haskell: ``diskSnapshotIsPermanent = isJust . dsSuffix`` (Snapshots.hs:295-298).
    """
    return ds.ds_suffix is not None


def disk_snapshot_is_temporary(ds: DiskSnapshot) -> bool:
    """A snapshot without a suffix is deleted when trimming or when it fails to load.

    Haskell: ``diskSnapshotIsTemporary = not . diskSnapshotIsPermanent`` (Snapshots.hs:300-303).
    """
    return not disk_snapshot_is_permanent(ds)


_WORD64 = 1 << 64


def _is_space(c: str) -> bool:
    """``Data.Char.isSpace`` (GHC base): the Latin-1 spaces, then the Unicode ``Zs`` category.

    Python's ``str.isspace`` differs: it also takes U+001C..U+001F, which GHC does not.
    """
    import unicodedata

    o = ord(c)
    if o < 0x100:
        return o == 0x20 or 0x09 <= o <= 0x0D or o == 0xA0
    return unicodedata.category(c) == "Zs"


def _skip_spaces(s: str, i: int) -> int:
    while i < len(s) and _is_space(s[i]):
        i += 1
    return i


_DIGITS = {
    10: frozenset("0123456789"),
    8: frozenset("01234567"),
    16: frozenset("0123456789abcdefABCDEF"),
}


def _lex_integer(s: str, i: int) -> tuple[int, int] | None:
    """One ``Text.Read.Lex`` number token that ``numberToInteger`` accepts, at ``s[i:]``.

    ``0x``/``0X`` hex and ``0o``/``0O`` octal (``lexNumberBase``); otherwise
    decimal digits. A decimal with a fraction or exponent is a token
    ``numberToInteger`` refuses, so the read fails. Returns the value and the
    end index, or ``None``.
    """
    if s.startswith(("0x", "0X", "0o", "0O"), i):
        base = 16 if s[i + 1] in "xX" else 8
        j = i + 2
        while j < len(s) and s[j] in _DIGITS[base]:
            j += 1
        if j > i + 2:
            return int(s[i + 2 : j], base), j
        # "0x" with no digit lexes as the number 0 followed by "x...": fall through.
    j = i
    while j < len(s) and s[j] in _DIGITS[10]:
        j += 1
    if j == i:
        return None
    # lexDecNumber takes an optional fraction ".d+" and exponent "e[+-]?d+";
    # numberToInteger then rejects the token, so readMaybe gives Nothing.
    k = j
    if k + 1 < len(s) and s[k] == "." and s[k + 1] in _DIGITS[10]:
        return None
    if k < len(s) and s[k] in "eE":
        m = k + 1
        if m < len(s) and s[m] in "+-":
            m += 1
        if m < len(s) and s[m] in _DIGITS[10]:
            return None
    return int(s[i:j]), j


def _read_number(s: str, i: int) -> tuple[int, int] | None:
    """``parens (readNumber convertInt)`` for ``Integer`` at ``s[i:]``: value and end index."""
    i = _skip_spaces(s, i)
    if i < len(s) and s[i] == "(":
        inner = _read_number(s, i + 1)
        if inner is None:
            return None
        n, j = inner
        j = _skip_spaces(s, j)
        if j < len(s) and s[j] == ")":
            return n, j + 1
        return None
    negative = False
    if i < len(s) and s[i] == "-":
        # lexP must give exactly the symbol "-": a longer run of symbol
        # characters ("--", "-+") is another symbol and the read fails.
        if i + 1 < len(s) and s[i + 1] in "!#$%&*+./<=>?@\\^|-~:":
            return None
        negative = True
        i = _skip_spaces(s, i + 1)
    tok = _lex_integer(s, i)
    if tok is None:
        return None
    n, j = tok
    return (-n if negative else n), j


def _read_maybe_word64(s: str) -> int | None:
    """``readMaybe :: String -> Maybe Word64`` (GHC base).

    ``Read Word64`` reads an ``Integer`` and applies ``fromInteger``, so a
    negative or too large number wraps modulo 2^64. ``readMaybe`` allows
    surrounding whitespace and parentheses. Each behaviour is checked against
    the pinned 11.2.4 oracle's ``snapshotFromPath``
    (tests/conformance/storage/test_ledger_snapshot_container.py).
    """
    r = _read_number(s, 0)
    if r is None:
        return None
    n, j = r
    if _skip_spaces(s, j) != len(s):
        return None
    return n % _WORD64


def snapshot_from_path(file_name: str) -> DiskSnapshot | None:
    """Parse a snapshot directory name ``<number>[_<suffix>]``.

    The name is split at the first ``_``; the prefix must ``readMaybe`` as a
    ``Word64``; an empty prefix or a non-number gives ``None``. ``"123_"`` has
    the suffix ``""`` (``Just ""``), so it is permanent.

    Haskell: ``snapshotFromPath`` (Snapshots.hs:305-315).
    """
    prefix, sep, suffix = file_name.partition("_")
    number = _read_maybe_word64(prefix)
    if number is None:
        return None
    return DiskSnapshot(number, suffix if sep else None)


def snapshot_to_dir_name(ds: DiskSnapshot) -> str:
    """``show dsNumber``, then ``_<suffix>`` if there is a suffix.

    Haskell: ``snapshotToDirName`` (Snapshots.hs:438-444).
    """
    return str(ds.ds_number) + ("" if ds.ds_suffix is None else "_" + ds.ds_suffix)


def snapshot_to_dir_path(ds: DiskSnapshot) -> FsPath:
    """Haskell: ``snapshotToDirPath`` (Snapshots.hs:452-454)."""
    return mk_fs_path([snapshot_to_dir_name(ds)])


def snapshot_to_state_path(ds: DiskSnapshot) -> FsPath:
    """Haskell: ``snapshotToStatePath`` (Snapshots.hs:456-459)."""
    return mk_fs_path([snapshot_to_dir_name(ds), "state"])


def snapshot_to_metadata_path(ds: DiskSnapshot) -> FsPath:
    """Haskell: ``snapshotToMetadataPath`` (Snapshots.hs:449-450)."""
    return mk_fs_path([snapshot_to_dir_name(ds), "meta"])


def snapshot_to_checksum_path(ds: DiskSnapshot) -> FsPath:
    """The legacy ``checksum`` file (no 11.2.4 backend writes it).

    Haskell: ``snapshotToChecksumPath`` (Snapshots.hs:446-447).
    """
    return mk_fs_path([snapshot_to_dir_name(ds), "checksum"])


def snapshot_to_tables_path(ds: DiskSnapshot) -> FsPath:
    """The in-memory backend's ``tables`` file.

    Haskell: ``snapshotToTablesPath`` (V2/InMemory.hs:277-278).
    """
    return mk_fs_path([snapshot_to_dir_name(ds), "tables"])


def show_fs_path(path: FsPath) -> str:
    """fs-api's ``Show FsPath``: the names joined by ``/`` (``1349_x/meta``).

    This is the path ``ReadMetadataError`` carries; the format was read off the
    pinned oracle's ``show`` of the error.
    """
    return "/".join(path.fs_path_to_list)


def default_list_snapshots(has_fs: HasFS[Any]) -> list[DiskSnapshot]:
    """Every name in the snapshot directory that parses, highest number first.

    Files are listed too (``listDirectory`` does not filter), which is what
    lets ``loadSnapshot`` report ``ReadSnapshotIsLegacy``. Equal numbers keep
    the ``Set String`` order (code-point order), as ``sortOn`` is stable.

    Haskell: ``defaultListSnapshots`` (Snapshots.hs:317-323).
    """
    names = sorted(has_fs.list_directory(mk_fs_path([])))
    found = [ds for ds in map(snapshot_from_path, names) if ds is not None]
    return sorted(found, key=lambda ds: -ds.ds_number)


@dataclass(frozen=True, slots=True)
class DeletedSnapshot:
    """An old or invalid snapshot was deleted.

    Haskell: ``TraceSnapshotEvent`` constructor ``DeletedSnapshot DiskSnapshot``
    (Snapshots.hs:1074-1075).
    """

    snapshot: DiskSnapshot


@dataclass(frozen=True, slots=True)
class RisingEdge:
    """Haskell: ``Enclosing'`` constructor ``RisingEdge`` (Util/Enclose.hs:54-59)."""


@dataclass(frozen=True, slots=True)
class FallingEdgeWith:
    """``FallingEdgeWith`` the elapsed time in seconds (``EnclosingTimed``).

    Haskell: ``Enclosing'`` constructor ``FallingEdgeWith`` (Util/Enclose.hs:54-59).
    """

    elapsed: float


@dataclass(frozen=True, slots=True)
class TookSnapshot:
    """A snapshot was written; traced before (``RisingEdge``) and after the write.

    Haskell: ``TraceSnapshotEvent`` constructor ``TookSnapshot DiskSnapshot
    (RealPoint blk) EnclosingTimed`` (Snapshots.hs:1072-1073).
    """

    snapshot: DiskSnapshot
    point: RealPoint
    edge: RisingEdge | FallingEdgeWith


@dataclass(frozen=True, slots=True)
class InvalidSnapshot:
    """An on-disk snapshot was skipped by ``initialize`` because it was invalid.

    Haskell: ``TraceSnapshotEvent`` constructor ``InvalidSnapshot DiskSnapshot
    (SnapshotFailure blk)`` (Snapshots.hs:1065-1066).
    """

    snapshot: DiskSnapshot
    failure: SnapshotFailure


type TraceSnapshotEvent = (
    DeletedSnapshot
    | TookSnapshot
    | InvalidSnapshot
    | ConfiguredSnapshotPolicy
    | SnapshotRequestDelayed
    | SnapshotRequestCompleted
)
"""``TraceSnapshotEvent`` (Snapshots.hs:1062-1076). ``ConfiguredSnapshotPolicy``,
``SnapshotRequestDelayed`` and ``SnapshotRequestCompleted`` are defined with the
snapshot policy, :mod:`vibe.cardano.storage.ledger_db.snapshot_policy` (m7.6.4d)."""

type SnapshotTracer = Callable[[TraceSnapshotEvent], None]


@dataclass(frozen=True, slots=True)
class SnapshotManager[St]:
    """How a backend lists, deletes and takes snapshots.

    ``take_snapshot(suffix, st)`` returns the snapshot and its tip if one was
    written, ``None`` if not (the state is at ``Origin`` or the name is listed
    already). ``St`` is what a snapshot is taken of: a ``StateRef`` in V2.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots.SnapshotManager``
    (Snapshots.hs:279-293).
    """

    list_snapshots: Callable[[], list[DiskSnapshot]]
    delete_snapshot_if_temporary: Callable[[DiskSnapshot], None]
    take_snapshot: Callable[[str | None, St], tuple[DiskSnapshot, RealPoint] | None]


def snapshots_map_m_(snap_manager: SnapshotManager[Any], f: Callable[[DiskSnapshot], Any]) -> None:
    """Run ``f`` on every listed snapshot, newest first.

    Haskell: ``snapshotsMapM_`` (Snapshots.hs:371-373).
    """
    for ds in snap_manager.list_snapshots():
        f(ds)


def destroy_snapshots(snap_manager: SnapshotManager[Any]) -> None:
    """Testing only: delete every *temporary* snapshot; permanent ones survive.

    Haskell: ``destroySnapshots = snapshotsMapM_ snapManager
    (deleteSnapshotIfTemporary snapManager)`` (Snapshots.hs:375-380).
    """
    snapshots_map_m_(snap_manager, snap_manager.delete_snapshot_if_temporary)


def default_delete_snapshot_if_temporary(
    has_fs: HasFS[Any], tracer: SnapshotTracer, ds: DiskSnapshot
) -> None:
    """Delete a temporary snapshot's directory; never fails.

    A permanent snapshot is left alone. ``DeletedSnapshot`` is traced even when
    the directory was already gone; any exception (including the tracer's) is
    swallowed, as ``void $ try @SomeException`` does.

    Haskell: ``defaultDeleteSnapshotIfTemporary`` (Snapshots.hs:325-336).
    """
    if not disk_snapshot_is_temporary(ds):
        return
    try:
        p = snapshot_to_dir_path(ds)
        if has_fs.does_directory_exist(p):
            has_fs.remove_directory_recursive(p)
        tracer(DeletedSnapshot(ds))
    except Exception:  # noqa: BLE001 - try @SomeException
        pass


def trim_snapshots(
    list_snapshots: Callable[[], list[DiskSnapshot]],
    delete_snapshot_if_temporary: Callable[[DiskSnapshot], None],
    on_disk_num_snapshots: int,
) -> list[DiskSnapshot]:
    """Delete all but the newest ``on_disk_num_snapshots`` temporary snapshots.

    Permanent snapshots are neither counted nor deleted. Returns the deleted
    snapshots, oldest last. The two callables are the ``SnapshotManager``'s
    ``listSnapshots`` and ``deleteSnapshotIfTemporary`` fields.

    Haskell: ``trimSnapshots`` (Snapshots.hs:416-433).
    """
    ss = [ds for ds in list_snapshots() if disk_snapshot_is_temporary(ds)]
    too_old = ss[on_disk_num_snapshots:]
    for s in too_old:
        delete_snapshot_if_temporary(s)
    return too_old


# ---------------------------------------------------------------------------
# The meta file (Snapshots.hs:212-268, :338-369)
# ---------------------------------------------------------------------------


class SnapshotBackend(enum.Enum):
    """The backend that wrote a snapshot; its JSON text is the value.

    Haskell: ``SnapshotBackend`` and its ``ToJSON``/``FromJSON`` (Snapshots.hs:251-268).
    """

    UTXOHD_MEM = "utxohd-mem"
    UTXOHD_LMDB = "utxohd-lmdb"
    UTXOHD_LSM = "utxohd-lsm"


class TablesCodecVersion(enum.Enum):
    """The ``tables`` codec: version 1 (cardano-node 10.7+), ``[{BigEndianTxIn => TxOut}]``.

    Haskell: ``TablesCodecVersion`` (Snapshots.hs:212-227).
    """

    TABLES_CODEC_VERSION1 = 1


@dataclass(frozen=True, slots=True)
class SnapshotMetadata:
    """The ``meta`` file: the backend, the snapshot's CRC-32 and the tables codec version.

    Haskell: ``SnapshotMetadata`` (Snapshots.hs:229-234).
    """

    snapshot_backend: SnapshotBackend
    snapshot_checksum: int
    snapshot_tables_codec_version: TablesCodecVersion


def encode_snapshot_metadata(meta: SnapshotMetadata) -> bytes:
    """``Aeson.encode``: compact, keys in ``KeyMap`` (sorted) order.

    ``{"backend":"utxohd-mem","checksum":3018017333,"tablesCodecVersion":1}``,
    byte for byte what 11.2.4 wrote in the committed vectors.

    Haskell: ``ToJSON SnapshotMetadata`` (Snapshots.hs:236-242), written by
    ``writeSnapshotMetadata`` (:338-347).
    """
    return (
        f'{{"backend":"{meta.snapshot_backend.value}",'
        f'"checksum":{meta.snapshot_checksum},'
        f'"tablesCodecVersion":{meta.snapshot_tables_codec_version.value}}}'
    ).encode()


def _reject_constant(name: str) -> Any:
    raise ValueError(f"not JSON: {name}")


def _first_key_wins(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Aeson keeps the first of two equal object keys (measured with the pinned oracle)."""
    out: dict[str, Any] = {}
    for k, v in pairs:
        out.setdefault(k, v)
    return out


def _bounded_integral(v: Any, bits: int) -> int | None:
    """Aeson's ``parseBoundedIntegral``: a JSON number that is an integer in range.

    ``1.0`` and ``1e2`` are integers (Aeson reads a ``Scientific``); booleans and
    strings are not numbers.
    """
    if isinstance(v, bool) or not isinstance(v, int | Decimal):
        return None
    if isinstance(v, Decimal):
        if not v.is_finite() or v < 0 or v >= (1 << bits):
            return None
        try:
            if v != v.to_integral_value():
                return None
        except InvalidOperation:
            return None
        v = int(v)
    return v if 0 <= v < (1 << bits) else None


def decode_snapshot_metadata(data: bytes) -> SnapshotMetadata | MetadataInvalid:
    """``Aeson.eitherDecode`` of a ``meta`` file.

    The file must be one UTF-8 JSON object with ``backend`` (one of the three
    texts), ``checksum`` (a ``Word32``) and ``tablesCodecVersion`` (a ``Word8``
    that is 1, ``enforceVersion``). A missing key, a wrong type, an unknown
    backend or codec version, or bytes that are not JSON give
    ``MetadataInvalid``; extra keys are ignored. The reason text is ours, not
    Aeson's.

    Haskell: ``FromJSON SnapshotMetadata`` (Snapshots.hs:244-249),
    ``FromJSON TablesCodecVersion``/``enforceVersion`` (:220-227),
    ``FromJSON SnapshotBackend`` (:262-268); ``loadSnapshotMetadata`` (:349-369).
    """
    try:
        text = data.decode("utf-8")
        obj = json.loads(
            text,
            parse_float=Decimal,
            parse_constant=_reject_constant,
            object_pairs_hook=_first_key_wins,
        )
    except (UnicodeDecodeError, ValueError) as e:
        return MetadataInvalid(f"not JSON: {e}")
    if not isinstance(obj, dict):
        return MetadataInvalid("expected Object (SnapshotMetadata)")
    for key in ("backend", "checksum", "tablesCodecVersion"):
        if key not in obj:
            return MetadataInvalid(f'key "{key}" not found')
    backend = obj["backend"]
    if not isinstance(backend, str):
        return MetadataInvalid("backend: expected String (SnapshotBackend)")
    try:
        sb = SnapshotBackend(backend)
    except ValueError:
        return MetadataInvalid("unknown SnapshotBackend")
    checksum = _bounded_integral(obj["checksum"], 32)
    if checksum is None:
        return MetadataInvalid("checksum: not a Word32")
    version = _bounded_integral(obj["tablesCodecVersion"], 8)
    if version is None:
        return MetadataInvalid("tablesCodecVersion: not a Word8")
    if version != 1:
        return MetadataInvalid("Unknown or outdated tables codec version")
    return SnapshotMetadata(sb, checksum, TablesCodecVersion.TABLES_CODEC_VERSION1)


def write_snapshot_metadata(has_fs: HasFS[Any], ds: DiskSnapshot, meta: SnapshotMetadata) -> None:
    """Write the ``meta`` file; it must not exist yet (``MustBeNew``).

    Haskell: ``writeSnapshotMetadata`` (Snapshots.hs:337-347).
    """
    with with_file(
        has_fs, snapshot_to_metadata_path(ds), WriteMode(AllowExisting.MUST_BE_NEW)
    ) as h:
        h_put_all(has_fs, h, encode_snapshot_metadata(meta))


def load_snapshot_metadata(has_fs: HasFS[Any], ds: DiskSnapshot) -> SnapshotMetadata | MetadataErr:
    """Read the ``meta`` file: ``MetadataFileDoesNotExist`` if there is no such file.

    A directory named ``meta`` is not a file (``doesFileExist``), so it is
    ``MetadataFileDoesNotExist`` too.

    Haskell: ``loadSnapshotMetadata`` (Snapshots.hs:349-369).
    """
    path = snapshot_to_metadata_path(ds)
    if not has_fs.does_file_exist(path):
        return MetadataFileDoesNotExist()
    with with_file(has_fs, path, ReadMode()) as h:
        return decode_snapshot_metadata(h_get_all(has_fs, h))


# ---------------------------------------------------------------------------
# CRC (Util/CRC.hs:20-26)
# ---------------------------------------------------------------------------


def crc_of_concat(crc1: int, crc2: int) -> int:
    """The CRC-32 of the *decimal text* of the two CRCs, one after the other.

    Not the CRC of the two files' bytes: ``word32Dec crc1 <> word32Dec crc2``,
    then ``computeCRC``.

    Haskell: ``crcOfConcat`` (Util/CRC.hs:20-26).
    """
    return zlib.crc32(f"{crc1}{crc2}".encode("ascii"))


# ---------------------------------------------------------------------------
# The state file envelope (Snapshots.hs:461-512, Util/Versioned.hs:96-162)
# ---------------------------------------------------------------------------


class UnknownSnapshotEncodingVersion(DecoderErrorDeserialiseFailure):
    """The ``state`` file is versioned with a version 11.2.4 does not read.

    11.3's snapshot encoding v2 lands here: decoding never guesses at a layout
    it does not know (rework plan R6). The message is Haskell's
    (``fail $ show $ UnknownVersion vn``, Versioned.hs:156-162, with the
    newtype-derived ``Show`` of ``VersionNumber``, :32-33), at the offset
    after the version byte, as cborg reports a ``fail``.
    """

    def __init__(self, offset: int, version: int) -> None:
        super().__init__("", offset, f"UnknownVersion {version}")
        self.version = version


class InvalidSnapshotStart(DecoderErrorDeserialiseFailure):
    """The ``state`` file starts with neither a 2-list (versioned) nor a 3-list (old format).

    Haskell: ``decodeOldFormat`` for any other start, ``fail $
    "decodeSnapshotBackwardsCompatible: invalid start " <> show mbListLen``
    (Snapshots.hs:508-511); ``mbListLen`` is ``Nothing`` when the first token
    is not a definite list header.
    """

    def __init__(self, offset: int, list_len: int | None) -> None:
        shown = "Nothing" if list_len is None else f"Just {list_len}"
        super().__init__("", offset, f"decodeSnapshotBackwardsCompatible: invalid start {shown}")
        self.list_len = list_len


def encode_l(encoded_ledger: bytes) -> bytes:
    """``encodeL``: ``encodeVersion 1`` = ``[1, ledger]`` (``encodeListLen 2``, ``encodeWord8 1``).

    Haskell: ``encodeL`` (Snapshots.hs:465-469), ``encodeVersion``
    (Versioned.hs:96-103); golden ``[TkListLen 2, TkInt 1, ledger]``
    (test/storage-test/Test/Ouroboros/Storage/LedgerDB/Serialisation.hs:37-42).
    """
    return b"\x82" + bytes([SNAPSHOT_ENCODING_VERSION1]) + encoded_ledger


def decode_l_envelope(d: Decoder, decode_hash: Callable[[Decoder], object]) -> int | None:
    """``decodeVersionWithHook decodeOldFormat [(1, …)]`` up to the ledger state.

    Returns 1 (``[1, l]``, the reader now at ``l``) or ``None`` (the old
    ``[tip, chainLength, l]``: the ``WithOrigin (RealPoint blk)`` tip, read
    with ``decode_hash`` for its hash, and the ``Word64`` chain length are read
    and dropped, as Haskell does). A versioned file of another version raises
    :class:`UnknownSnapshotEncodingVersion`; a start that is not a definite
    list of 2 or 3 raises :class:`InvalidSnapshotStart`.

    Haskell: ``decodeVersionWithHook`` (Versioned.hs:134-162),
    ``decodeLBackwardsCompatible``/``decodeOldFormat`` (Snapshots.hs:486-511),
    ``decodeWithOrigin`` (Util/CBOR.hs, cardano-binary ``decodeMaybe``),
    ``decodeRealPoint`` (Block/RealPoint.hs:88-93).
    """
    if d.peek_token_type() not in (TokenType.LIST_LEN, TokenType.LIST_LEN64):
        raise InvalidSnapshotStart(d.offset(), None)
    n = d.decode_list_len()
    if n == 2:
        version = d.decode_word8()  # Serialise VersionNumber = decodeWord8 (Versioned.hs:35-37)
        if version != SNAPSHOT_ENCODING_VERSION1:
            raise UnknownSnapshotEncodingVersion(d.offset(), version)
        return SNAPSHOT_ENCODING_VERSION1
    if n != 3:
        raise InvalidSnapshotStart(d.offset(), n)
    m = d.decode_list_len()
    if m == 1:
        enforce_size(d, "RealPoint", 2)
        d.decode_word64()  # SlotNo
        decode_hash(d)
    elif m != 0:
        raise DecoderErrorUnknownTag("Maybe", m)
    d.decode_word64()  # the chain length
    return None


def decode_l_backwards_compatible[L](
    d: Decoder, decode_ledger: Callable[[Decoder], L], decode_hash: Callable[[Decoder], object]
) -> L:
    """The ``state`` file decoder: the envelope (:func:`decode_l_envelope`), then the ledger.

    Haskell: ``decodeLBackwardsCompatible`` (Snapshots.hs:486-511); goldens
    ``golden_ledger`` and ``golden_ChainSummary``
    (test/storage-test/Test/Ouroboros/Storage/LedgerDB/Serialisation.hs:35-82).
    """
    decode_l_envelope(d, decode_hash)
    return decode_ledger(d)


# ---------------------------------------------------------------------------
# readIncremental (Util/CBOR.hs:198-232)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ReadFailed:
    """The decoder failed (``ReadIncrementalErr`` constructor ``ReadFailed DecoderError``).

    Haskell: Util/CBOR.hs:181-186; the error is
    ``DecoderErrorDeserialiseFailure "" err`` (:225-226).
    """

    error: DecoderError


@dataclass(frozen=True, slots=True)
class TrailingBytes:
    """The decoder finished before the end of the chunk it was reading.

    Haskell: ``ReadIncrementalErr`` constructor ``TrailingBytes ByteString``
    (Util/CBOR.hs:181-186, :220-224): the rest of *that chunk* only.
    """

    leftover: bytes


type ReadIncrementalErr = ReadFailed | TrailingBytes


def _show_read_incremental_err(err: ReadIncrementalErr) -> str:
    match err:
        case ReadFailed(error=e):
            return f"ReadFailed ({type(e).__name__} {e})"
        case TrailingBytes(leftover=b):
            return f"TrailingBytes {b.hex()}"


def read_incremental[A](
    has_fs: HasFS[Any], decoder: Callable[[Decoder], A], path: FsPath
) -> tuple[A, int] | ReadIncrementalErr:
    """Decode one CBOR value from a file and return it with the CRC-32 of the bytes read.

    Haskell reads ``defaultChunkSize`` chunks and feeds them to the decoder
    until it is done. So the bytes read are the file up to the end of the chunk
    the decoder finished in: leftover bytes in that chunk are ``TrailingBytes``,
    but when the decoder ends exactly at a chunk boundary the rest of the file
    is never read, the result is a success and its CRC covers only the bytes
    read. A decoder failure (including running out of input) is ``ReadFailed``.
    A missing file raises the ``FsError`` of ``withFile`` (an exception, not a
    ``ReadIncrementalErr``).

    The file is mapped, not copied, so a large ``tables`` file is not held
    twice; the decoder runs over the whole mapping, which gives the same
    result as feeding it chunk by chunk.

    Haskell: ``readIncremental`` (Util/CBOR.hs:198-232).
    """
    with with_file(has_fs, path, ReadMode()):
        file_path = has_fs.unsafe_to_file_path(path)
    with open(file_path, "rb") as f:
        size = f.seek(0, 2)
        data: bytes | mmap.mmap = (
            b"" if size == 0 else mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        )
    try:
        return _read_incremental_over(data, decoder)
    finally:
        if isinstance(data, mmap.mmap):
            try:
                data.close()
            except BufferError:
                # A decoded value still references the mapping (a memoryview);
                # it is unmapped when that value is collected.
                pass


def _read_incremental_over[A](
    data: bytes | mmap.mmap,
    decoder: Callable[[Decoder], A],
    crc_upto: Callable[[int], int] | None = None,
) -> tuple[A, int] | ReadIncrementalErr:
    """``readIncremental``'s answer for the bytes ``data``.

    ``crc_upto(end)`` is the CRC-32 of ``data[:end]``; by default it is computed
    here. The sqlite store restore (m7.6.4e) passes a running CRC it updates as
    the decoder advances, so the file's pages are never read a second time.
    """
    d = VersionedDecoder(data, _PLAIN_CBOR)
    try:
        value = decoder(d)
    except DecoderErrorDeserialiseFailure as e:
        return ReadFailed(DecoderErrorDeserialiseFailure("", e.offset, e.message))
    except DecoderError as e:
        return ReadFailed(DecoderErrorDeserialiseFailure("", d.offset(), str(e)))
    end = d.offset()
    view = memoryview(data)
    try:
        if end == len(data) or end % DEFAULT_CHUNK_SIZE == 0:
            return value, (zlib.crc32(view[:end]) if crc_upto is None else crc_upto(end))
        chunk_end = min(len(data), -(-end // DEFAULT_CHUNK_SIZE) * DEFAULT_CHUNK_SIZE)
        return TrailingBytes(bytes(view[end:chunk_end]))
    finally:
        view.release()


# ---------------------------------------------------------------------------
# Codecs (CodecConfig blk)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SnapshotCodec[S, T]:
    """The codecs ``loadSnapshot`` and ``implTakeSnapshot`` take from ``CodecConfig blk``.

    ``S`` is ``ExtLedgerState blk EmptyMK``, ``T`` is ``LedgerTables blk ValuesMK``.

    * ``decode_ext_ledger_state``/``encode_ext_ledger_state``:
      ``decodeDiskExtLedgerState ccfg``/``encodeDiskExtLedgerState ccfg``
      (inside the ``encodeL`` envelope);
    * ``decode_header_hash``: ``decode @(HeaderHash blk)``, for the old format's tip;
    * ``get_tip``: ``pointToWithOriginRealPoint (castPoint (getTip st))``,
      ``None`` for ``Origin``;
    * ``decode_tables_with_hint``/``encode_tables_with_hint``:
      ``decode/encodeTablesWithHint st`` (inside ``valuesMK*``'s 1-list).

    Haskell: V2/InMemory.hs:189-275, Ledger/Tables.hs:276-321.
    """

    decode_ext_ledger_state: Callable[[Decoder], S]
    encode_ext_ledger_state: Callable[[S], bytes]
    decode_header_hash: Callable[[Decoder], object]
    get_tip: Callable[[S], RealPoint | None]
    decode_tables_with_hint: Callable[[S, Decoder], T]
    encode_tables_with_hint: Callable[[S, T], bytes]


@dataclass(frozen=True, slots=True)
class OpaqueExtLedgerState:
    """An ``ExtLedgerState`` kept as the exact bytes of its list items.

    11.2.4 writes ``[ledgerState, headerState, perasState]``; a pre-Peras
    state has two items (``decodeExtLedgerState``, Ledger/Extended.hs:455-505).
    """

    items: tuple[bytes, ...]


def _decode_opaque_ext_ledger_state(d: Decoder) -> OpaqueExtLedgerState:
    n = d.decode_list_len()
    if n not in (2, 3):
        # decodeExtLedgerState reads the items first and then fails on the
        # length; the opaque split cannot read them, so it fails here.
        raise DecoderErrorDeserialiseFailure("", d.offset(), f"ExtLedgerState: list length {n}")
    items = []
    for _ in range(n):
        _, raw = d.with_slice(lambda d: d.skip_term())  # type: ignore[attr-defined]
        items.append(bytes(raw))
    return OpaqueExtLedgerState(tuple(items))


def _encode_opaque_ext_ledger_state(st: OpaqueExtLedgerState) -> bytes:
    e = Encoder(_PLAIN_CBOR)
    e.encode_list_len(len(st.items))
    return e.result() + b"".join(st.items)


def _decode_opaque_tables(_st: object, d: Decoder) -> dict[bytes, bytes]:
    """The Cardano tables map as packed bytes: ``{bytes(MemPack TxIn): bytes(MemPack TxOut)}``.

    ``decodeMap`` at Conway's version: definite or indefinite length, and a
    repeated key is an error (``decodeMapLikeEnforceNoDuplicates``,
    cardano-ledger-binary Decoder.hs:791-816). The packed bytes themselves are
    not unpacked.
    """
    n = d.decode_map_len_or_indef()
    out: dict[bytes, bytes] = {}

    def entry() -> None:
        k = d.decode_bytes()
        v = d.decode_bytes()
        if k in out:
            raise DecoderErrorDeserialiseFailure("", d.offset(), "duplicate key in map")
        out[k] = v

    if n is None:
        while not d.decode_break_or():
            entry()
    else:
        for _ in range(n):
            entry()
    return out


def _encode_opaque_tables(_st: object, tables: Mapping[bytes, bytes]) -> bytes:
    """``encodeMap encodeMemPack encodeMemPack`` in key order (``BigEndianTxIn`` order is byte order).

    Haskell: Cardano/Ledger.hs:191-211; ``variableMapLenEncoding`` (definite up
    to 23 entries, cardano-ledger-binary Encoder.hs:436-443).
    """
    e = Encoder(_PLAIN_CBOR)
    keys = sorted(tables)

    def contents(e: Encoder) -> None:
        for k in keys:
            e.encode_bytes(k)
            e.encode_bytes(tables[k])

    variable_map_len_encoding(e, len(keys), contents)
    return e.result()


def opaque_codec(
    get_tip: Callable[[OpaqueExtLedgerState], RealPoint | None],
) -> SnapshotCodec[OpaqueExtLedgerState, dict[bytes, bytes]]:
    """A codec that keeps the state's items and the table entries as bytes.

    The header hash of an old-format tip is a ``OneEraHash`` (a byte string).
    The tip cannot be read from opaque bytes, so the caller supplies it. This
    codec checks only the shapes above; it is not a ledger-state validator
    (the typed codec is).
    """
    return SnapshotCodec(
        decode_ext_ledger_state=_decode_opaque_ext_ledger_state,
        encode_ext_ledger_state=_encode_opaque_ext_ledger_state,
        decode_header_hash=lambda d: d.decode_bytes(),
        get_tip=get_tip,
        decode_tables_with_hint=_decode_opaque_tables,
        encode_tables_with_hint=_encode_opaque_tables,
    )


def values_mk_encoder[S, T](codec: SnapshotCodec[S, T], hint: S, tables: T) -> bytes:
    """``valuesMKEncoder``: ``encodeListLen 1 <> encodeTablesWithHint st tbs``.

    Haskell: Ledger/Tables.hs:276-282.
    """
    return b"\x81" + codec.encode_tables_with_hint(hint, tables)


def values_mk_decoder[S, T](codec: SnapshotCodec[S, T], hint: S, d: Decoder) -> T:
    """``valuesMKDecoder``: ``decodeListLenOf 1 >> decodeTablesWithHint st``.

    Haskell: Ledger/Tables.hs:284-292.
    """
    d.decode_list_len_of(1)
    return codec.decode_tables_with_hint(hint, d)


# ---------------------------------------------------------------------------
# Reading and writing the state file (Snapshots.hs:383-414)
# ---------------------------------------------------------------------------


def read_ext_ledger_state[S, T](
    has_fs: HasFS[Any], codec: SnapshotCodec[S, T], path: FsPath
) -> tuple[S, int] | ReadIncrementalErr:
    """Read a ``state`` file: ``readIncremental`` of ``decodeLBackwardsCompatible``.

    Haskell: ``readExtLedgerState`` (Snapshots.hs:382-398).
    """
    return read_incremental(
        has_fs,
        lambda d: decode_l_backwards_compatible(
            d, codec.decode_ext_ledger_state, codec.decode_header_hash
        ),
        path,
    )


def write_ext_ledger_state[S, T](
    has_fs: HasFS[Any], codec: SnapshotCodec[S, T], path: FsPath, st: S
) -> int:
    """Write a ``state`` file (``MustBeNew``) as ``encodeL``; return its CRC-32.

    Haskell: ``writeExtLedgerState`` (Snapshots.hs:400-414), ``hPutAllCRC``.
    """
    data = encode_l(codec.encode_ext_ledger_state(st))
    with with_file(has_fs, path, WriteMode(AllowExisting.MUST_BE_NEW)) as h:
        h_put_all(has_fs, h, data)
    return zlib.crc32(data)


# ---------------------------------------------------------------------------
# The V2 in-memory backend (V2/InMemory.hs:154-275)
# ---------------------------------------------------------------------------


def in_memory_take_handle_snapshot[S, T](
    has_fs: HasFS[Any], codec: SnapshotCodec[S, T], values: T
) -> Callable[[S, str], int]:
    """The in-memory handle's ``takeHandleSnapshot``: write ``<name>/tables``, return its CRC.

    The returned callable takes the state (the hint) and the snapshot's
    directory name: ``createDirectoryIfMissing True [name]``, then the
    ``tables`` file (``MustBeNew``) with ``valuesMKEncoder hint values``.

    Haskell: ``implTakeHandleSnapshot`` (V2/InMemory.hs:154-167).
    """

    def take(hint: S, snapshot_name: str) -> int:
        has_fs.create_directory_if_missing(True, mk_fs_path([snapshot_name]))
        data = values_mk_encoder(codec, hint, values)
        with with_file(
            has_fs, mk_fs_path([snapshot_name, "tables"]), WriteMode(AllowExisting.MUST_BE_NEW)
        ) as h:
            h_put_all(has_fs, h, data)
        return zlib.crc32(data)

    return take


def take_snapshot[S, T](
    has_fs: HasFS[Any],
    codec: SnapshotCodec[S, T],
    tracer: SnapshotTracer,
    suffix: str | None,
    state: S,
    take_handle_snapshot: Callable[[S, str], int | None],
) -> tuple[DiskSnapshot, RealPoint] | None:
    """Write snapshot ``<tip slot>[_<suffix>]`` of ``state`` unless it is at Origin or exists.

    The snapshot is named by the tip's slot. If a snapshot of that name is
    listed already (even one a crash left without ``meta``) nothing is written.
    Otherwise, between a ``TookSnapshot`` ``RisingEdge`` and
    ``FallingEdgeWith`` trace: the directory, the ``state`` file
    (``MustBeNew``), the tables through ``take_handle_snapshot`` (the
    ``StateRef``'s handle; :func:`in_memory_take_handle_snapshot`), and the
    ``meta`` file last (``MustBeNew``), whose checksum is
    ``crcOfConcat crcState crcTables`` (just ``crcState`` when the handle
    returns no CRC). Nothing is fsynced, as in Haskell.

    Haskell: ``implTakeSnapshot`` and its ``writeSnapshot`` (V2/InMemory.hs:189-227),
    ``encloseTimedWith`` (Util/Enclose.hs).
    """
    t = codec.get_tip(state)
    if t is None:
        return None
    ds = DiskSnapshot(int(t.slot), suffix)
    if ds in default_list_snapshots(has_fs):
        return None
    tracer(TookSnapshot(ds, t, RisingEdge()))
    start = time.monotonic()
    has_fs.create_directory_if_missing(True, snapshot_to_dir_path(ds))
    crc1 = write_ext_ledger_state(has_fs, codec, snapshot_to_state_path(ds), state)
    crc2 = take_handle_snapshot(state, snapshot_to_dir_name(ds))
    write_snapshot_metadata(
        has_fs,
        ds,
        SnapshotMetadata(
            SnapshotBackend.UTXOHD_MEM,
            crc1 if crc2 is None else crc_of_concat(crc1, crc2),
            TablesCodecVersion.TABLES_CODEC_VERSION1,
        ),
    )
    tracer(TookSnapshot(ds, t, FallingEdgeWith(time.monotonic() - start)))
    return ds, t


@dataclass(frozen=True, slots=True)
class LoadedSnapshot[S, T]:
    """A snapshot that loaded: the state, its tables and the tip.

    Haskell's ``loadSnapshot`` returns ``(StateRef extLedgerSt handle, pt)``;
    the in-memory backend's ``open_state_ref_from_snapshot`` makes the handle
    from ``tables`` (``newInMemoryLedgerTablesHandle``, V2/InMemory.hs:274-275).
    """

    state: S
    tables: T
    point: RealPoint


def load_snapshot[S, T](
    has_fs: HasFS[Any], codec: SnapshotCodec[S, T], ds: DiskSnapshot
) -> LoadedSnapshot[S, T] | SnapshotFailure:
    """Read a V2 in-memory snapshot, failing as Haskell fails and in Haskell's order.

    1. ``ledger/<name>`` is a file: ``ReadSnapshotIsLegacy``;
    2. the ``meta`` file: ``ReadMetadataError`` with its path and the
       ``MetadataErr`` (:func:`load_snapshot_metadata`);
    3. a backend other than ``utxohd-mem``: ``MetadataBackendMismatch``;
    4. the ``state`` file: ``ReadSnapshotFailed`` (:func:`read_ext_ledger_state`);
    5. a state at ``Origin``: ``InitFailureGenesis``;
    6. the ``tables`` file: ``ReadSnapshotFailed``;
    7. ``crcOfConcat crcState crcTables`` differs from ``meta``: ``ReadSnapshotDataCorruption``.

    A missing ``state`` or ``tables`` file raises ``FsError``
    (``FsResourceDoesNotExist``), as Haskell's ``withFile`` throws.

    Haskell: ``loadSnapshot`` (V2/InMemory.hs:227-275).
    """
    if has_fs.does_file_exist(snapshot_to_dir_path(ds)):
        return InitFailureRead(ReadSnapshotIsLegacy())
    meta_path = show_fs_path(snapshot_to_metadata_path(ds))
    meta = load_snapshot_metadata(has_fs, ds)
    if not isinstance(meta, SnapshotMetadata):
        return InitFailureRead(ReadMetadataError(meta_path, meta))
    if meta.snapshot_backend is not SnapshotBackend.UTXOHD_MEM:
        return InitFailureRead(ReadMetadataError(meta_path, MetadataBackendMismatch()))
    read = read_ext_ledger_state(has_fs, codec, snapshot_to_state_path(ds))
    if isinstance(read, ReadFailed | TrailingBytes):
        return InitFailureRead(ReadSnapshotFailed(_show_read_incremental_err(read)))
    st, crc_state = read
    pt = codec.get_tip(st)
    if pt is None:
        return InitFailureGenesis()
    tables = read_incremental(
        has_fs, lambda d: values_mk_decoder(codec, st, d), snapshot_to_tables_path(ds)
    )
    if isinstance(tables, ReadFailed | TrailingBytes):
        return InitFailureRead(ReadSnapshotFailed(_show_read_incremental_err(tables)))
    values, crc_tables = tables
    if crc_of_concat(crc_state, crc_tables) != meta.snapshot_checksum:
        return InitFailureRead(ReadSnapshotDataCorruption())
    return LoadedSnapshot(st, values, pt)
