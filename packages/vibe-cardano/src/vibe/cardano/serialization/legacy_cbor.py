"""Value-level CBOR for the legacy codecs, on the cbor2 6.x fork.

Until module 1.1c the pre-rework modules (network codecs, ``serialization/``,
``forge/``, ``node/``, ``storage/``, ``sync/``, ``plutus/`` and the legacy
ledger) decoded and encoded Python values through ``cbor2pure`` 5.8.1, the
pure-Python decoder of Elder's cbor2 fork (branch
``fix/cbor2pure-indefinite-roundtrip``), **as patched by pycardano 0.19.2**: the
node always imported pycardano, and pycardano's ``serialization.py`` changes
cbor2pure on import (it pops the tag-258 decoder and replaces the array decoder;
see below). ``cbor2pure`` cannot be installed next to cbor2 6, so this module
reproduces, on top of the cbor2 6.x fork, the behaviour those modules saw at
runtime. It is a port, not a redesign: the strict, cborg-faithful decoder is
``vibe.cardano.binary``, and these modules move onto it in their own rework
modules.

What is reproduced:

* **Tag 258 as ``CBORTag(258, [...])``, in wire order.** Plain ``cbor2pure``
  decoded a set to a Python ``set``; pycardano removed that decoder, so the
  legacy modules always saw the tag. The replay (``sync/replay.py``,
  ``_unwrap_cbor_set``) and the tx-body re-encode in ``transaction.py``
  (``_tx_hash``) depend on it: a ``set`` has no wire order, and its iteration
  order follows ``PYTHONHASHSEED``.
* **Indefinite-length maps and strings.** ``loads`` returns an indefinite-length
  map, byte string or text string as :class:`IndefiniteMap`,
  :class:`IndefiniteByteString` or :class:`IndefiniteTextString` (subclasses of
  ``dict``, ``bytes`` and ``str``), and ``dumps`` writes them back indefinite,
  strings with their original chunk boundaries. cbor2 6 reports the framing
  through its ``indefinite_map_hook`` and ``indefinite_string_hook`` decoder
  options and writes these types through ``encoders``. A map decoded in an
  immutable position (a map key) is a plain ``frozendict``, and an empty
  indefinite string is kept as one empty chunk (``5fff`` re-encodes as
  ``5f40ff``).
* **``raw_tags=True``.** Every semantic tag, including the ones cbor2 decodes
  itself (0-5, 25, 28-30, 35-37, 52, 54, 100, 256, 258, 260, 261, 1004,
  43000 and 55799), decodes as a :class:`cbor2.CBORTag`. vibe-node's own
  block storage wraps a block as ``CBORTag(era, block)`` with era tags 0-7.
* **The default tag table of 5.8.** Tags 52 and 54 (IP addresses), which
  cbor2 6 decodes and 5.8 did not, stay :class:`cbor2.CBORTag`, and the
  content of tag 55799 (self-described CBOR) is returned as decoded, not
  forced immutable.
* **Exception classes, mostly.** In 5.8 a decode failure was a ``ValueError``
  (``CBORDecodeValueError``) or an ``EOFError`` (``CBORDecodeEOF``), and an
  encode failure a ``TypeError`` or ``ValueError``. cbor2 6's exceptions are
  none of these, so the codecs' ``except ValueError`` handlers would no
  longer see them. ``loads``, ``load`` and ``dumps`` re-raise cbor2's errors as
  the subclasses below, which are both. Where the class still differs, see
  the last list.
* **No nesting limit on decode.** cbor2 6 stops at 400 levels unless told
  otherwise; ``cbor2pure`` was bounded only by Python's recursion limit
  (about 500 levels at the default limit, about 50,000 under the deployment's
  ``sys.setrecursionlimit(100_000)`` shim).
* **Deep encoding.** ``cbor2pure`` encoded recursively, bounded by the recursion
  limit (about 200 levels at the default, about 20,000 under the shim, on any
  thread). The fork's encoder (6.1.5.post5, fork PR #3) is iterative: definite
  arrays and maps and semantic tags are frames on a heap stack, so their depth
  does not depend on the thread's stack, and preview's 16,053-level metadata or a
  block-sized (90,112-level) item encodes from an 8 MB thread. It stops at
  ``max_depth``, 100,000 levels by default (arrays, maps and tags; a set counts
  two), with a ``CBOREncodeValueError`` (here the subclass that is also a
  ``ValueError``). No valid item reaches it: each level takes at least one byte,
  and a block body is at most 90,112 bytes. The exception is this module's own
  encoders for the ``Indefinite*`` types: each is a Python hook that calls back
  into the encoder for its items, so a chain of indefinite containers still
  recurses, bounded by the recursion limit and the thread's C stack. Plutus Data
  has that shape (a constructor is a tag around an indefinite field list), so the
  node keeps its 64 MiB thread stacks (``configure_thread_stack_size``) and
  ``dumps`` keeps its retry on a 256 MiB thread; see the comment above
  ``NODE_THREAD_STACK_SIZE``.
* **``memoryview`` is refused by ``dumps``.** 5.8 had no encoder for it;
  cbor2 6 would encode it as an array of integers.

What changes from the deployed node (each pinned with its count by
``tests/serialization/test_legacy_cbor.py`` against a golden recorded with
pycardano imported):

* **Indefinite-length arrays.** pycardano made cbor2pure return them as
  ``IndefiniteFrozenList``, a frozen ``FrozenList`` that is not a ``list``, in
  every position including map keys. ``loads`` returns :class:`IndefiniteArray`,
  a ``list`` subclass (and a plain ``tuple`` in an immutable position). So
  ``isinstance(x, list)`` is now true for a nested indefinite array, where on
  ``main`` it was false. At the top of a miniprotocol message, where Haskell's
  ``decodeListLen`` rejects ``0x9f``, the codecs check ``type(msg) is list``
  instead (module 1.1c, review fix).
* **Re-encoding indefinite arrays.** ``cbor2pure.dumps`` could not encode an
  ``IndefiniteFrozenList`` at all (``CBOREncodeTypeError``), so ``main``
  re-encoded such a value only after ``transaction.py``'s
  ``_normalize_cbor_types`` turned it into a definite list, changing the bytes
  (and a tx hash computed from them). ``dumps`` now writes it back indefinite,
  as pycardano's own ``default_encoder`` did. An indefinite array in a map key
  re-encodes definite (it decodes as a tuple).
* **Inputs main accepted and cbor2 6 rejects** (each also rejected by the
  Haskell node, except the first): ``0xf8`` followed by a byte below 32 (5.8
  decoded a simple value; RFC 8949 forbids it, but cborg accepts it, and
  ``vibe.cardano.binary`` follows cborg); a lone break code (``0xff``) where an
  item is expected (5.8 returned its internal break marker); malformed standard
  tags (a tag 30 that is not a two-element array, a tag 0 that is not a string,
  a bignum whose content is not a byte string).
* **Inputs main rejected and cbor2 6 accepts:** an empty bignum (``c240``,
  ``c25fff``) decodes to 0.
* **Error classes:** a malformed standard tag that 5.8 failed with ``TypeError``
  is now a decode error (``ValueError``); input that 5.8 read past a lone break
  code or a ``0xf8`` simple value before running out (``EOFError``) now fails at
  that byte (``ValueError``); a length beyond ``sys.maxsize`` is an
  ``EOFError`` here, a ``ValueError`` in 5.8.
* **Tag 35 (regular expression) holding bytes:** 5.8 wrote the pattern's
  ``repr`` back; cbor2 6 writes the bytes. Only non-raw decoding is affected.
* ``tag_hook`` and ``object_hook`` signatures: 5.8 passed the decoder first;
  cbor2 6 passes the value and the ``immutable`` flag. No vibe-node caller
  passes either hook to this module.

The differential check behind these lists is described in
``docs/reference/dependency-audit.md``.

Part M7.1.14a deleted what no src path reached: ``dumps(canonical=True)`` (and its
canonical map ordering) and the unused re-exports ``CBORDecodeError``,
``CBOREncodeError``, ``CBORPreEncoded``, ``CBORSimpleValue`` and ``undefined``.
The forbidden-imports guard keeps them retired, and it freezes the set of files
that import this module: it may only shrink.
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable
from typing import IO, Any

import cbor2
from cbor2 import CBORTag, frozendict

from vibe.core.resource_registry import MaskedLock

__all__ = [
    "CBORDecodeEOF",
    "CBORDecodeValueError",
    "CBOREncodeTypeError",
    "CBOREncodeValueError",
    "CBORTag",
    "IndefiniteArray",
    "IndefiniteByteString",
    "IndefiniteMap",
    "IndefiniteTextString",
    "dumps",
    "frozendict",
    "load",
    "loads",
]


class CBORDecodeValueError(cbor2.CBORDecodeError, ValueError):
    """A decode failure, also a ``ValueError`` as in cbor2 5.8."""


class CBORDecodeEOF(cbor2.CBORDecodeEOF, EOFError):
    """Input that ends inside a data item, also an ``EOFError`` as in cbor2 5.8."""


class CBOREncodeTypeError(cbor2.CBOREncodeTypeError, TypeError):
    """An object that cannot be encoded, also a ``TypeError`` as in cbor2 5.8."""


class CBOREncodeValueError(cbor2.CBOREncodeValueError, ValueError):
    """An object that cannot be encoded, also a ``ValueError`` as in cbor2 5.8."""


# ---------------------------------------------------------------------------
# Indefinite-length types (cbor2pure 5.8.1, _types.py)
# ---------------------------------------------------------------------------


class IndefiniteArray(list):
    """A list decoded from an indefinite-length array (``0x9f ... 0xff``)."""

    __slots__ = ()


class IndefiniteMap(dict):
    """A dict decoded from an indefinite-length map (``0xbf ... 0xff``)."""

    __slots__ = ()


class IndefiniteByteString(bytes):
    """Bytes decoded from an indefinite-length byte string; keeps its chunks."""

    chunks: list[bytes]

    def __new__(cls, data: bytes, chunks: list[bytes] | None = None) -> IndefiniteByteString:
        instance = super().__new__(cls, data)
        instance.chunks = chunks or [data]
        return instance


class IndefiniteTextString(str):
    """A str decoded from an indefinite-length text string; keeps its chunks."""

    chunks: list[str]

    def __new__(cls, data: str, chunks: list[str] | None = None) -> IndefiniteTextString:
        instance = super().__new__(cls, data)
        instance.chunks = chunks or [data]
        return instance


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------


def _array_hook(value: Any, indefinite: bool) -> Any:
    # An immutable array (a tuple) stays a tuple, as cbor2pure's decode_array
    # returned tuple(items) for an IndefiniteArray in immutable position.
    if indefinite and type(value) is list:
        return IndefiniteArray(value)
    return value


def _indefinite_map_hook(value: Any) -> Any:
    # In immutable position cbor2pure returned FrozenDict(IndefiniteMap(...)),
    # a plain frozen mapping; cbor2 6 passes a frozendict there.
    if type(value) is dict:
        return IndefiniteMap(value)
    return value


def _indefinite_string_hook(value: bytes | str, lengths: tuple[int, ...]) -> Any:
    if isinstance(value, bytes):
        chunks: list[bytes] = []
        pos = 0
        for n in lengths:
            chunks.append(value[pos : pos + n])
            pos += n
        return IndefiniteByteString(value, chunks=chunks)
    raw = value.encode("utf-8")
    text_chunks: list[str] = []
    pos = 0
    for n in lengths:
        # cbor2pure decoded each chunk on its own, so a chunk that splits a
        # UTF-8 sequence failed ("error decoding unicode string").
        try:
            text_chunks.append(raw[pos : pos + n].decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise CBORDecodeValueError("error decoding unicode string") from exc
        pos += n
    return IndefiniteTextString(value, chunks=text_chunks)


def _raw_tag(tagnum: int) -> Callable[[Any, bool], CBORTag]:
    def decode(value: Any, immutable: bool) -> CBORTag:
        return CBORTag(tagnum, value)

    return decode


# Tags cbor2 6 decodes itself (rust/decoder.rs, decode_semantic). raw_tags maps
# every one of them to a CBORTag, as cbor2pure's raw_tags skipped its whole
# semantic_decoders table.
_CBOR2_BUILTIN_TAGS = (
    0,
    1,
    2,
    3,
    4,
    5,
    25,
    28,
    29,
    30,
    35,
    36,
    37,
    52,
    54,
    100,
    256,
    258,
    260,
    261,
    1004,
    43000,
    55799,
)
# Tags cbor2 6 decodes that cbor2pure 5.8 left as CBORTag.
_CBOR2_ONLY_TAGS = (52, 54)
# Tag 258 (a set). cbor2pure 5.8 decoded it to a Python set, but the running
# node never saw that: importing pycardano (0.19.2, pycardano/serialization.py)
# pops 258 from cbor2pure's semantic_decoders, so every legacy module got
# CBORTag(258, [...]) with the elements in wire order. The replay extractor
# (sync/replay.py, _unwrap_cbor_set) and every re-encode of a Conway tx body
# (serialization/transaction.py, _tx_hash) depend on that: a Python set has
# no wire order, and its iteration order follows PYTHONHASHSEED.
_SET_TAG = 258


def _self_describe(value: Any, immutable: bool) -> Any:
    # cbor2pure returned tag 55799's content as decoded in place; cbor2 6
    # decodes it as immutable (a list became a tuple).
    return value


_RAW_TAG_DECODERS = {t: _raw_tag(t) for t in _CBOR2_BUILTIN_TAGS}
_DEFAULT_TAG_DECODERS = {t: _raw_tag(t) for t in (*_CBOR2_ONLY_TAGS, _SET_TAG)} | {
    55799: _self_describe
}

_DECODE_OPTIONS: dict[str, Any] = {
    # No nesting limit. cbor2 6 stops at 400 levels by default; cbor2pure had
    # none beyond Python's recursion limit, and cborg has none. cbor2 6 decodes
    # iteratively, so depth costs heap, not stack.
    "max_depth": sys.maxsize,
    "array_hook": _array_hook,
    "indefinite_map_hook": _indefinite_map_hook,
    "indefinite_string_hook": _indefinite_string_hook,
}


def _options(raw_tags: bool) -> dict[str, Any]:
    return {
        **_DECODE_OPTIONS,
        "semantic_decoders": _RAW_TAG_DECODERS if raw_tags else _DEFAULT_TAG_DECODERS,
    }


_OPTIONS = {False: _options(False), True: _options(True)}


def _decode_error(exc: cbor2.CBORDecodeError) -> cbor2.CBORDecodeError:
    if isinstance(exc, CBORDecodeValueError | CBORDecodeEOF):
        return exc
    if isinstance(exc, cbor2.CBORDecodeEOF):
        return CBORDecodeEOF(str(exc))
    # A hook's own CBORDecodeValueError comes back wrapped by cbor2.
    cause = exc.__cause__
    if isinstance(cause, CBORDecodeValueError):
        return cause
    return CBORDecodeValueError(str(exc))


def loads(data: bytes | bytearray | memoryview, *, raw_tags: bool = False) -> Any:
    """Decode the first data item of ``data`` (trailing bytes are ignored, as in 5.8)."""
    try:
        return cbor2.loads(data, **_OPTIONS[raw_tags])
    except cbor2.CBORDecodeError as exc:
        raise _decode_error(exc) from exc


def load(fp: IO[bytes], *, raw_tags: bool = False) -> Any:
    """Decode one data item from a binary stream, leaving it just past the item."""
    try:
        return cbor2.CBORDecoder(fp, **_OPTIONS[raw_tags]).decode()
    except cbor2.CBORDecodeError as exc:
        raise _decode_error(exc) from exc


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------


def _encode_indefinite_array(encoder: cbor2.CBOREncoder, value: IndefiniteArray) -> None:
    encoder.encode_length(4, None)
    for item in value:
        encoder.encode_value(item)
    encoder.encode_break()


def _encode_indefinite_map(encoder: cbor2.CBOREncoder, value: IndefiniteMap) -> None:
    encoder.encode_length(5, None)
    for k, v in value.items():
        encoder.encode_value(k)
        encoder.encode_value(v)
    encoder.encode_break()


def _encode_indefinite_bytes(encoder: cbor2.CBOREncoder, value: IndefiniteByteString) -> None:
    encoder.encode_length(2, None)
    for chunk in value.chunks:
        encoder.encode_length(2, len(chunk))
        encoder.write(bytes(chunk))
    encoder.encode_break()


def _encode_indefinite_text(encoder: cbor2.CBOREncoder, value: IndefiniteTextString) -> None:
    encoder.encode_length(3, None)
    for chunk in value.chunks:
        raw = chunk.encode("utf-8")
        encoder.encode_length(3, len(raw))
        encoder.write(raw)
    encoder.encode_break()


def _refuse_memoryview(encoder: cbor2.CBOREncoder, value: memoryview) -> None:
    raise CBOREncodeTypeError("cannot serialize type memoryview")


_ENCODERS: dict[type, Callable[[cbor2.CBOREncoder, Any], None]] = {
    IndefiniteArray: _encode_indefinite_array,
    IndefiniteMap: _encode_indefinite_map,
    IndefiniteByteString: _encode_indefinite_bytes,
    IndefiniteTextString: _encode_indefinite_text,
    memoryview: _refuse_memoryview,
}


def _dumps(obj: Any) -> bytes:
    try:
        return cbor2.dumps(obj, encoders=_ENCODERS)
    except CBOREncodeTypeError, CBOREncodeValueError:
        raise
    except cbor2.CBOREncodeTypeError as exc:
        raise CBOREncodeTypeError(str(exc)) from exc
    except cbor2.CBOREncodeValueError as exc:
        raise CBOREncodeValueError(str(exc)) from exc
    except cbor2.CBOREncodeError as exc:
        cause = exc.__cause__
        if isinstance(cause, CBOREncodeTypeError | CBOREncodeValueError):
            raise cause from exc
        if str(exc).startswith("cannot encode type"):
            # cbor2 6 raises the base class for an unsupported type; 5.8 raised
            # CBOREncodeTypeError (a TypeError).
            raise CBOREncodeTypeError(str(exc)) from exc
        raise CBOREncodeValueError(str(exc)) from exc


# The fork's encoder (cbor2 6.1.5.post5, fork PR #3) is iterative: a definite array
# or map or a semantic tag is a frame on a heap stack, so the C stack does not
# limit how deep those nest. It refuses a value deeper than its max_depth, 100,000
# levels by default, with CBOREncodeValueError, which a valid item never reaches
# (a block body is at most 90,112 bytes, and every level takes at least one).
#
# The thread stacks below are for this module's own Indefinite* encoders. Each is a
# Python hook that calls encoder.encode_value for its items, so every indefinite
# level re-enters the encoder: one Python frame and one guarded native re-entry,
# about 2.1 KB of C stack per level in the build measured, on top of a recursion
# limit frame. CPython 3.14 raises RecursionError ("Stack overflow") near the end
# of the thread's stack: an 8 MB stack, the Linux default for the main thread and
# for new threads, holds about 3,800 indefinite levels, 64 MiB about 30,700,
# 256 MiB about 122,000. At the default recursion limit (1,000) such a chain stops
# near 990 levels on any stack; the deployment shim raises the limit to 100,000.
# Plutus Data is such a chain: PlutusCore.Data.encodeData (Data.hs:149) writes a
# constructor as a tag around its field list, which is indefinite when non-empty
# (test/CBOR/DataStability.hs), four bytes per constructor, so a transaction can
# hold about 4,000 nested constructors, beyond what 8 MB encodes.
#
# What still needs the deep stacks (m7.1.14a): the re-encodes of decoded peer and
# disk data left on live paths, chiefly serialization/transaction.py's _tx_hash
# over every tx body that decode_block_body_from_array decodes (no src caller since
# M7.7.12c deleted node/peer_manager.py) and the header re-encodes in serialization/block.py,
# sync/replay.py, sync/mithril.py and storage/chaindb.py. They decode whatever the
# peer or the store holds with no schema check first, so an item's depth is bounded
# only by its size, not by the CDDL: a malformed body that chains indefinite
# containers reaches dumps before any decoder could refuse it, where Haskell's
# decoder (decodeDiskHfcBlock, the era's DecCBOR) rejects it and keeps the original
# bytes for every hash (MemoBytes originalBytes). No live path re-encodes Plutus
# Data through dumps any more: compute_script_integrity_hash went with
# ledger/alonzo_types.py, and _validate_metadata_hash with ledger/alonzo.py, when
# m7.4.21 deleted the flat legacy validators. The stacks go with this
# module (M7.1.14, after M7.6.9 and M7.7.12 move those paths onto original bytes).
#
# NODE_THREAD_STACK_SIZE is the stack the node gives its threads
# (configure_thread_stack_size, called by node/run.py before any thread starts):
# enough for about 30,000 indefinite levels, more than three times the deepest a
# transaction can hold (at most 16,384 bytes, two per indefinite level).
# DEEP_ENCODE_STACK_SIZE is for the retry in dumps, used when a thread with a
# smaller stack (the main thread, or one not started by the node) overflows, or
# an item is block-sized: a block body is at most 90,112 bytes, so no decoded
# item holds more than 45,056 indefinite levels. Both stacks are reserved, not
# committed: only the pages a deep encode touches use memory. The fork's encoder
# reports an overflow as a clean RecursionError; it no longer swallows one inside
# its isinstance checks (fork PR #3).
NODE_THREAD_STACK_SIZE = 64 * 1024 * 1024
DEEP_ENCODE_STACK_SIZE = 256 * 1024 * 1024
# Masked (M7.7.12f survey row 21): see _dumps_on_deep_stack.
_deep_stack_lock = MaskedLock()


def configure_thread_stack_size() -> None:
    """Give threads started from now on a :data:`NODE_THREAD_STACK_SIZE` stack."""
    threading.stack_size(NODE_THREAD_STACK_SIZE)


def _dumps_on_deep_stack(obj: Any) -> bytes:
    result: list[bytes] = []
    error: list[BaseException] = []

    def run() -> None:
        try:
            result.append(_dumps(obj))
        except BaseException as exc:  # re-raised in the caller's thread
            error.append(exc)

    # threading.stack_size is process-wide; hold it only while starting the thread.
    # The lock, the set and the restore run masked (withMVarMasked, M7.7.12f survey
    # row 21): an N2C or N2N worker's cancel that landed right after the bare lock's
    # acquire left the lock held for good, so every later deep encode blocked; one
    # that landed between the set and the ``try`` left every thread started from then
    # on with a 256 MB stack. Under the mask the acquire is still interruptible (a
    # cancel that ends a wait is raised without the lock), and a throw that arrives
    # once it is taken is raised after the restore. The join stays unmasked.
    with _deep_stack_lock.masked():
        previous = threading.stack_size(DEEP_ENCODE_STACK_SIZE)
        try:
            worker = threading.Thread(target=run, name="legacy-cbor-deep-encode")
            worker.start()
        finally:
            threading.stack_size(previous)
    worker.join()
    if error:
        raise error[0]
    return result[0]


def dumps(obj: Any) -> bytes:
    """Encode ``obj``, writing the ``Indefinite*`` types back indefinite.

    Definite containers and tags nest up to the fork encoder's ``max_depth``
    (100,000) on any thread. A chain of ``Indefinite*`` values, which this module
    encodes through recursive hooks, that overflows the calling thread's C stack is
    encoded again on a thread with a :data:`DEEP_ENCODE_STACK_SIZE` stack, so the
    depth ``dumps`` accepts does not depend on which thread calls it.
    """
    try:
        return _dumps(obj)
    except RecursionError:
        return _dumps_on_deep_stack(obj)
