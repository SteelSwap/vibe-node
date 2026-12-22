"""Plutus ``Data``: the generic data type scripts receive as datums, redeemers and contexts.

Port of ``PlutusCore.Data`` from plutus-core 1.71.0.0 (the version cardano-node
11.2.4 links): ``vendor/plutus/plutus-core/plutus-core/src/PlutusCore/Data.hs``.
Contract module of rework plan §2.2 (S5 row, §2.3 conflict #2), filled in by
module 5.2 (``m7.5.2-plutus-data``).

This is the *plutus-core* value type. The ledger's MemoBytes wrapper around it
(``Data era``, ``BinaryData``, ``Datum``; ``Cardano.Ledger.Plutus.Data``) is a
different type owned by serialization module 1.6
(``vibe.cardano.ledger.core.plutus.data``). That wrapper keeps the original
bytes and hashes them; it calls :func:`decode_data` (``makeBinaryData`` /
``decodeBinaryData``) or :func:`decode_data_at` (the in-stream
``fromPlainDecoder Cborg.decode`` of ``DecCBOR (PlutusData era)``) here.

What this module provides, each traced to Haskell:

| Python | Haskell (plutus-core 1.71.0.0) |
|---|---|
| `Constr` / `Map` / `List` / `I` / `B` | `data Data` (Data.hs:42-48) |
| `==` / `hash` | derived `Eq` / `Hashable` (Data.hs:48-49) |
| `encode_data` | `encodeData`, `encodeInteger`, `encodeBs`, `to64ByteChunks` (Data.hs:145-198) |
| `serialise_data` | the `serialiseData` builtin denotation (PlutusCore/Default/Builtins.hs:1868-1874) |
| `decode_data` | `decodeData` run by `decodeFull'`, which rejects leftover bytes, as `decodeBinaryData` does (cardano-ledger-core Plutus/Data.hs:235-239) |
| `decode_data_at` | `decodeData` inside a larger CBOR stream |
| `memory_usage` | `instance ExMemoryUsage Data` (`sizeData`, PlutusCore/Evaluation/Machine/ExMemoryUsage.hs:383-395) |

Haskell's derived ``Ord`` is not ported: no consumer orders ``Data`` values
structurally (the ledger's ``Data era`` orders by its memoized bytes), and no
Haskell vector could check it.

Every algorithm here is **iterative**. A ``Data`` value arriving from a tx can
be nested hundreds of thousands deep, and a Python ``RecursionError`` would be a
consensus divergence: Haskell has no depth limit (review PLU-6, PLU-7, LIVE-9).

The decoder follows cborg's lenient-but-exact token semantics, because
``decodeData`` runs on cborg primitives, not on canonical CBOR:

* non-minimal heads (``0x18 0x05`` for 5, ``0xd9 0x00 0x79`` for tag 121) are
  accepted, exactly as ``decodeInteger``/``decodeTag64``/``decodeListLenOrIndef``
  accept them;
* only the one-byte heads ``0xc2``/``0xc3`` peek as ``TypeInteger`` (bignum). A
  bignum tag written with a longer head (``0xd8 0x02``) peeks as ``TypeTag``
  and fails in ``decodeConstr`` ("Unrecognized tag 2");
* a definite bytestring (a ``B`` leaf, a bignum payload or an indefinite-string
  chunk) longer than 64 bytes is rejected (Note [The 64-byte limit]);
* indefinite and definite lists and maps are both accepted, duplicate map keys
  are kept in order, and a break between a map key and its value fails;
* the tag-102 form needs a length-2 (or indefinite, then break) outer list whose
  first element is a ``Word64`` (major type 0 only).
"""

from __future__ import annotations

from dataclasses import dataclass

__haskell_api__ = "PlutusCore.Data"

__all__ = [
    "B",
    "Constr",
    "DATA_TYPES",
    "Data",
    "DataDecodeError",
    "I",
    "List",
    "Map",
    "decode_data",
    "decode_data_at",
    "encode_data",
    "memory_usage",
    "serialise_data",
]

_MAX_WORD64 = (1 << 64) - 1

#: ``maxBound :: SatInt`` (Data.SatInt): ``CostingInteger`` saturates here.
_MAX_SAT_INT = (1 << 63) - 1


# --- equality and hashing ---------------------------------------------------------


def _data_eq(a: object, b: object) -> bool:
    """Structural equality of two ``Data`` trees, with an explicit stack.

    Haskell: the derived ``Eq Data`` instance (Data.hs:42-48).
    """
    stack: list[tuple[object, object]] = [(a, b)]
    while stack:
        x, y = stack.pop()
        if x is y:
            continue
        tx = type(x)
        if tx is not type(y):
            return False
        if tx is I or tx is B:
            if x.value != y.value:  # type: ignore[attr-defined]
                return False
        elif tx is Constr:
            if x.tag != y.tag or len(x.fields) != len(y.fields):  # type: ignore[attr-defined]
                return False
            stack.extend(zip(x.fields, y.fields))  # type: ignore[attr-defined]
        elif tx is List:
            if len(x.items) != len(y.items):  # type: ignore[attr-defined]
                return False
            stack.extend(zip(x.items, y.items))  # type: ignore[attr-defined]
        elif tx is Map:
            if len(x.entries) != len(y.entries):  # type: ignore[attr-defined]
                return False
            for (k1, v1), (k2, v2) in zip(x.entries, y.entries):  # type: ignore[attr-defined]
                stack.append((k1, k2))
                stack.append((v1, v2))
        else:
            return False
    return True


def _data_hash(root: object) -> int:
    """Hash consistent with :func:`_data_eq`, computed without recursion.

    The tree is flattened pre-order into tokens that carry each node's arity,
    so two trees give the same token tuple exactly when they are equal.
    """
    tokens: list[object] = []
    stack: list[object] = [root]
    while stack:
        node = stack.pop()
        t = type(node)
        if t is Constr:
            tokens += (0, node.tag, len(node.fields))  # type: ignore[attr-defined]
            stack.extend(node.fields)  # type: ignore[attr-defined]
        elif t is Map:
            tokens += (1, len(node.entries))  # type: ignore[attr-defined]
            for k, v in node.entries:  # type: ignore[attr-defined]
                stack.append(v)
                stack.append(k)
        elif t is List:
            tokens += (2, len(node.items))  # type: ignore[attr-defined]
            stack.extend(node.items)  # type: ignore[attr-defined]
        elif t is I:
            tokens += (3, node.value)  # type: ignore[attr-defined]
        else:
            tokens += (4, node.value)  # type: ignore[attr-defined]
    return hash(tuple(tokens))


class _DataNode:
    """Shared equality and hashing for the five ``Data`` constructors."""

    __slots__ = ()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, DATA_TYPES):
            return NotImplemented
        return _data_eq(self, other)

    def __ne__(self, other: object) -> bool:
        eq = self.__eq__(other)
        return eq if eq is NotImplemented else not eq

    def __hash__(self) -> int:
        return _data_hash(self)


@dataclass(frozen=True, slots=True, eq=False)
class Constr(_DataNode):
    """``Constr Integer [Data]``: constructor ``tag`` applied to ``fields`` (Data.hs:43).

    The type allows any integer, as Haskell's does; the CBOR decoder only ever
    produces tags in ``0 .. 2^64-1`` (``decodeConstr``, Data.hs:286-307).
    """

    tag: int
    fields: tuple[Data, ...]


@dataclass(frozen=True, slots=True, eq=False)
class Map(_DataNode):
    """``Map [(Data, Data)]``: an association list (Data.hs:44).

    Order is significant and duplicate keys are kept, as in Haskell.
    """

    entries: tuple[tuple[Data, Data], ...]


@dataclass(frozen=True, slots=True, eq=False)
class List(_DataNode):
    """``List [Data]`` (Data.hs:45)."""

    items: tuple[Data, ...]


@dataclass(frozen=True, slots=True, eq=False)
class I(_DataNode):  # noqa: E742 - Haskell constructor name
    """``I Integer``: an arbitrary-precision integer (Data.hs:46)."""

    value: int


@dataclass(frozen=True, slots=True, eq=False)
class B(_DataNode):
    """``B ByteString`` (Data.hs:47)."""

    value: bytes


#: ``data Data = Constr | Map | List | I | B`` (Data.hs:42-47).
Data = Constr | Map | List | I | B

#: The constructor classes, for ``isinstance`` checks.
DATA_TYPES = (Constr, Map, List, I, B)

# --- encoding ---------------------------------------------------------------------


def _head(major: int, n: int) -> bytes:
    """A CBOR head with the shortest argument encoding, as cborg's writer emits it.

    Haskell: ``Codec.CBOR.Write`` (``encodeWord64``, ``encodeTag``,
    ``encodeListLen``, ``encodeMapLen``, ``encodeBytes`` length prefixes).
    """
    mt = major << 5
    if n < 24:
        return bytes((mt | n,))
    if n <= 0xFF:
        return bytes((mt | 24, n))
    if n <= 0xFFFF:
        return bytes((mt | 25,)) + n.to_bytes(2, "big")
    if n <= 0xFFFF_FFFF:
        return bytes((mt | 26,)) + n.to_bytes(4, "big")
    return bytes((mt | 27,)) + n.to_bytes(8, "big")


def _integer_to_bytes_be(n: int) -> bytes:
    """Minimal big-endian bytes of ``n > 0``.

    Haskell: ``PlutusCore.Bitwise.integerToBytesBE`` (Bitwise.hs:304-306), only
    reached with ``n > 2^64-1``; and cborg's ``bigNatToBytes``.
    """
    return n.to_bytes((n.bit_length() + 7) // 8, "big")


def _encode_bs(b: bytes) -> bytes:
    """``encodeBs`` (Data.hs:185-198).

    Up to 64 bytes: a definite bytestring. Longer: an indefinite bytestring of
    64-byte chunks (the last one shorter or equal), then a break.
    """
    n = len(b)
    if n <= 64:
        return _head(2, n) + b
    out = bytearray(b"\x5f")
    for i in range(0, n, 64):
        chunk = b[i : i + 64]
        out += _head(2, len(chunk))
        out += chunk
    out += b"\xff"
    return bytes(out)


def _encode_integer(i: int) -> bytes:
    """``encodeInteger`` (Data.hs:170-182).

    In ``[-2^64, 2^64-1]``: cborg's ``encodeInteger`` (major type 0 or 1).
    Outside: a tag 2 / tag 3 bignum whose payload goes through ``encodeBs``, so
    payloads over 64 bytes are chunked.
    """
    if 0 <= i <= _MAX_WORD64:
        return _head(0, i)
    if -1 - _MAX_WORD64 <= i < 0:
        return _head(1, -1 - i)
    if i > 0:
        return b"\xc2" + _encode_bs(_integer_to_bytes_be(i))
    return b"\xc3" + _encode_bs(_integer_to_bytes_be(-1 - i))


def _cborg_encode_integer(i: int) -> bytes:
    """The ``encodeInteger`` of cborg itself: a bignum payload is one definite bytestring.

    Used only for a ``Constr`` tag outside ``Word64`` in the tag-102 form
    (Data.hs:151-160), which Haskell itself documents as a "soft failure": it
    encodes, but never decodes again.
    """
    if 0 <= i <= _MAX_WORD64:
        return _head(0, i)
    if -1 - _MAX_WORD64 <= i < 0:
        return _head(1, -1 - i)
    if i > 0:
        payload = _integer_to_bytes_be(i)
        return b"\xc2" + _head(2, len(payload)) + payload
    payload = _integer_to_bytes_be(-1 - i)
    return b"\xc3" + _head(2, len(payload)) + payload


_BREAK = b"\xff"


def _push_list(out: bytearray, stack: list[object], items: tuple[object, ...]) -> None:
    """Serialise's list encoding (``defaultEncodeList``), as ``encode ds`` uses it.

    ``[]`` is the definite empty list ``0x80``; a non-empty list is indefinite:
    ``0x9f``, the items, then a break.
    """
    if not items:
        out += b"\x80"
        return
    out += b"\x9f"
    stack.append(_BREAK)
    stack.extend(reversed(items))


def encode_data(d: Data) -> bytes:
    """Encode ``d`` as plutus-core CBOR (``serialise`` of the ``Serialise Data`` instance).

    Haskell: ``PlutusCore.Data.encodeData`` (Data.hs:145-166):

    * ``Constr i ds``: tag ``121+i`` for ``0 <= i < 7``, tag ``1280+(i-7)`` for
      ``7 <= i < 128``, otherwise tag 102 then the definite pair
      ``[i, ds]`` (``i`` as a ``Word64`` when it fits, else as cborg's
      ``encodeInteger``); the fields use the list encoding below;
    * ``Map es``: a definite map, entries in order;
    * ``List ds``: ``[]`` as ``0x80``, otherwise an indefinite list;
    * ``I i``: :func:`_encode_integer`; ``B b``: :func:`_encode_bs`.

    Iterative, so any depth encodes.
    """
    out = bytearray()
    stack: list[object] = [d]
    while stack:
        x = stack.pop()
        t = type(x)
        if t is bytes:  # a pending break
            out += x  # type: ignore[arg-type]
        elif t is I:
            out += _encode_integer(x.value)  # type: ignore[attr-defined]
        elif t is B:
            out += _encode_bs(x.value)  # type: ignore[attr-defined]
        elif t is Constr:
            i = x.tag  # type: ignore[attr-defined]
            if 0 <= i < 7:
                out += _head(6, 121 + i)
            elif 7 <= i < 128:
                out += _head(6, 1280 + (i - 7))
            else:
                out += b"\xd8\x66\x82"  # encodeTag 102 <> encodeListLen 2
                out += _cborg_encode_integer(i)
            _push_list(out, stack, x.fields)  # type: ignore[attr-defined]
        elif t is List:
            _push_list(out, stack, x.items)  # type: ignore[attr-defined]
        elif t is Map:
            entries = x.entries  # type: ignore[attr-defined]
            out += _head(5, len(entries))
            for k, v in reversed(entries):
                stack.append(v)
                stack.append(k)
        else:
            raise TypeError(f"not a Plutus Data value: {type(x).__name__}")
    return bytes(out)


def serialise_data(d: Data) -> bytes:
    """The ``serialiseData`` builtin: ``BSL.toStrict . serialise``.

    Haskell: ``toBuiltinMeaning _ SerialiseData``
    (PlutusCore/Default/Builtins.hs:1868-1874); ``serialise`` is
    :func:`encode_data`.
    """
    return encode_data(d)


# --- decoding ---------------------------------------------------------------------


class DataDecodeError(ValueError):
    """``decodeData`` failed: the cborg ``DeserialiseFailure`` analogue.

    Haskell: ``PlutusCore.Data.decodeData`` fails in the cborg ``Decoder``
    monad (Data.hs:208-307); ``decodeFull'`` adds the leftover-bytes failure.
    ``offset`` is the byte offset of the failing token, like cborg's.
    """

    def __init__(self, message: str, offset: int | None = None) -> None:
        self.message = message
        self.offset = offset
        super().__init__(message if offset is None else f"at byte {offset}: {message}")


def _token_type_name(ib: int) -> str:
    """The cborg ``TokenType`` of an initial byte, for ``decodeData``'s failure text.

    Haskell: ``Codec.CBOR.Read`` token classification (only used in messages).
    """
    major, ai = ib >> 5, ib & 0x1F
    if major == 0:
        return "TypeUInt64" if ai == 27 else ("TypeInvalid" if ai > 27 else "TypeUInt")
    if major == 1:
        return "TypeNInt64" if ai == 27 else ("TypeInvalid" if ai > 27 else "TypeNInt")
    if major == 2:
        return "TypeBytesIndef" if ai == 31 else ("TypeInvalid" if ai > 27 else "TypeBytes")
    if major == 3:
        return "TypeStringIndef" if ai == 31 else ("TypeInvalid" if ai > 27 else "TypeString")
    if major == 4:
        return "TypeListLenIndef" if ai == 31 else ("TypeInvalid" if ai > 27 else "TypeListLen")
    if major == 5:
        return "TypeMapLenIndef" if ai == 31 else ("TypeInvalid" if ai > 27 else "TypeMapLen")
    if major == 6:
        if ai in (2, 3):
            return "TypeInteger"
        return "TypeTag64" if ai == 27 else ("TypeInvalid" if ai > 27 else "TypeTag")
    return {
        20: "TypeBool",
        21: "TypeBool",
        22: "TypeNull",
        23: "TypeUndef",
        25: "TypeFloat16",
        26: "TypeFloat32",
        27: "TypeFloat64",
        31: "TypeBreak",
    }.get(ai, "TypeSimple" if ai < 28 else "TypeInvalid")


class _Reader:
    """cborg's primitive decoders over one buffer, as far as ``decodeData`` needs them."""

    __slots__ = ("buf", "end", "pos")

    def __init__(self, buf: bytes, pos: int) -> None:
        self.buf = buf
        self.end = len(buf)
        self.pos = pos

    def fail(self, message: str, at: int | None = None) -> DataDecodeError:
        return DataDecodeError(message, self.pos if at is None else at)

    def peek(self) -> int:
        if self.pos >= self.end:
            raise self.fail("end of input")
        return self.buf[self.pos]

    def argument(self, ai: int, at: int) -> int:
        """The head argument after an initial byte already consumed at ``at``.

        Non-minimal argument encodings are accepted, as by cborg's default
        (non-``Canonical``) decoders.
        """
        if ai < 24:
            return ai
        if ai > 27:
            raise self.fail("invalid CBOR head", at)
        size = 1 << (ai - 24)
        start = self.pos
        if start + size > self.end:
            raise self.fail("end of input")
        self.pos = start + size
        return int.from_bytes(self.buf[start : start + size], "big")

    def bounded_bytes(self) -> bytes:
        """``decodeBoundedBytes`` (Data.hs:261-266): cborg ``decodeBytes``, then ``<= 64``.

        ``decodeBytes`` accepts only a definite bytestring head.
        """
        at = self.pos
        ib = self.peek()
        if not 0x40 <= ib <= 0x5B:
            raise self.fail("expected bytes", at)
        self.pos += 1
        n = self.argument(ib & 0x1F, at)
        start = self.pos
        if n > self.end - start:
            raise self.fail("end of input")
        self.pos = start + n
        if n > 64:
            raise self.fail("ByteString exceeds 64 bytes", at)
        return self.buf[start : start + n]

    def bounded_bytes_indef(self) -> bytes:
        """``decodeBoundedBytesIndef`` (Data.hs:248-259): chunks until a break.

        The ``0x5f`` head has already been consumed.
        """
        chunks: list[bytes] = []
        while True:
            if self.peek() == 0xFF:  # decodeBreakOr
                self.pos += 1
                return b"".join(chunks)
            chunks.append(self.bounded_bytes())

    def list_len_or_indef(self) -> int:
        """Port of cborg ``decodeListLenOrIndef``: the length, or ``-1`` for indefinite."""
        at = self.pos
        ib = self.peek()
        if ib == 0x9F:
            self.pos += 1
            return -1
        if not 0x80 <= ib <= 0x9B:
            raise self.fail("expected list len or indef", at)
        self.pos += 1
        return self._count(self.argument(ib & 0x1F, at))

    def word64(self) -> int:
        """Port of cborg ``decodeWord64``: major type 0 only, any head width."""
        at = self.pos
        ib = self.peek()
        if ib > 0x1B:
            raise self.fail("expected word64", at)
        self.pos += 1
        return self.argument(ib, at)

    def _count(self, n: int) -> int:
        # Every element takes at least one byte: a longer count cannot be satisfied,
        # and failing now avoids looping toward the inevitable end-of-input failure.
        if n > self.end - self.pos:
            raise self.fail("end of input")
        return n


# Frame kinds of the iterative decoder.
_K_LIST = 0  # List [..]
_K_CONSTR = 1  # Constr t [..] from tags 121-127 / 1280-1400
_K_CONSTR102 = 2  # Constr t [..] from tag 102; then the outer-list check
_K_MAP = 3  # Map [..]

_NO_KEY = object()


class _Frame:
    """An open list or map: ``decodeSequenceLenN`` / ``decodeSequenceLenIndef`` in flight."""

    __slots__ = ("items", "key", "kind", "outer", "remaining", "tag")

    def __init__(self, kind: int, remaining: int, tag: int = 0, outer: int = 0) -> None:
        self.kind = kind
        self.remaining = remaining  # elements (pairs for a map) still due; -1 = indefinite
        self.items: list = []
        self.tag = tag
        self.outer = outer  # tag 102 only: the outer list length, -1 = indefinite
        self.key: object = _NO_KEY  # map only: a decoded key awaiting its value


def decode_data_at(buf: bytes | bytearray | memoryview, offset: int = 0) -> tuple[Data, int]:
    """Decode one ``Data`` starting at ``offset``; return it and the offset just past it.

    Haskell: ``PlutusCore.Data.decodeData`` (Data.hs:208-307) as a step of a
    larger cborg decode, e.g. ``fromPlainDecoder Cborg.decode`` in
    ``DecCBOR (PlutusData era)`` (cardano-ledger-core Plutus/Data.hs:99-103).
    Bytes after the value are left alone. Raises :class:`DataDecodeError`.
    """
    data = bytes(buf) if not isinstance(buf, bytes) else buf
    r = _Reader(data, offset)
    stack: list[_Frame] = []
    while True:
        # 1. Close every frame that is complete (decodeSequenceLenN reached n, or
        #    decodeSequenceLenIndef saw a break), delivering its value upwards.
        while stack:
            fr = stack[-1]
            if fr.remaining == 0:
                pass
            elif fr.remaining < 0 and (fr.kind != _K_MAP or fr.key is _NO_KEY):
                if r.peek() != 0xFF:
                    break
                r.pos += 1  # decodeBreakOr consumed the break
            else:
                break
            stack.pop()
            if fr.kind == _K_LIST:
                value = List(tuple(fr.items))
            elif fr.kind == _K_MAP:
                value = Map(tuple(fr.items))
            elif fr.kind == _K_CONSTR:
                value = Constr(fr.tag, tuple(fr.items))
            else:
                # decodeConstrExtended (Data.hs:298-307): the outer list must
                # hold exactly [word64, args].
                if fr.outer < 0:
                    if r.peek() != 0xFF:
                        raise r.fail("Expected exactly two elements")
                    r.pos += 1
                elif fr.outer != 2:
                    raise r.fail("Expected exactly two elements")
                value = Constr(fr.tag, tuple(fr.items))
            if not stack:
                return value, r.pos  # type: ignore[return-value]
            _deliver(stack[-1], value)
        # 2. Decode the next value (decodeData's peekTokenType dispatch).
        at = r.pos
        ib = r.peek()
        r.pos += 1
        leaf: object
        if ib <= 0x1B:  # TypeUInt / TypeUInt64
            leaf = I(r.argument(ib & 0x1F, at))
        elif 0x20 <= ib <= 0x3B:  # TypeNInt / TypeNInt64
            leaf = I(-1 - r.argument(ib & 0x1F, at))
        elif ib == 0xC2 or ib == 0xC3:  # TypeInteger: decodeBoundedBigInteger
            nxt = r.peek()
            if 0x40 <= nxt <= 0x5B:
                payload = r.bounded_bytes()
            elif nxt == 0x5F:
                r.pos += 1
                payload = r.bounded_bytes_indef()
            else:
                raise r.fail(f"Bignum must contain a byte string, got: {_token_type_name(nxt)}")
            n = int.from_bytes(payload, "big")  # uintegerFromBytes
            leaf = I(n if ib == 0xC2 else -1 - n)  # nintegerFromBytes
        elif 0x40 <= ib <= 0x5B:  # TypeBytes
            r.pos = at
            leaf = B(r.bounded_bytes())
        elif ib == 0x5F:  # TypeBytesIndef
            leaf = B(r.bounded_bytes_indef())
        elif 0x80 <= ib <= 0x9B or ib == 0x9F:  # decodeList
            r.pos = at
            stack.append(_Frame(_K_LIST, r.list_len_or_indef()))
            continue
        elif 0xA0 <= ib <= 0xBB or ib == 0xBF:  # decodeMap
            if ib == 0xBF:
                stack.append(_Frame(_K_MAP, -1))
            else:
                stack.append(_Frame(_K_MAP, r._count(r.argument(ib & 0x1F, at))))
            continue
        elif 0xC0 <= ib <= 0xDB:  # TypeTag / TypeTag64: decodeConstr
            t = r.argument(ib & 0x1F, at)
            if t == 102:
                outer = r.list_len_or_indef()
                i = r.word64()
                stack.append(_Frame(_K_CONSTR102, r.list_len_or_indef(), i, outer))
            elif 121 <= t < 128:
                stack.append(_Frame(_K_CONSTR, r.list_len_or_indef(), t - 121))
            elif 1280 <= t < 1401:
                stack.append(_Frame(_K_CONSTR, r.list_len_or_indef(), (t - 1280) + 7))
            else:
                raise r.fail(f"Unrecognized tag {t}", at)
            continue
        else:
            raise r.fail(f"Unrecognized value of type {_token_type_name(ib)}", at)
        if not stack:
            return leaf, r.pos  # type: ignore[return-value]
        _deliver(stack[-1], leaf)


def _deliver(fr: _Frame, value: object) -> None:
    """Append a finished value to the open frame ``fr`` (a key waits for its value)."""
    if fr.kind == _K_MAP:
        if fr.key is _NO_KEY:
            fr.key = value
            return
        fr.items.append((fr.key, value))
        fr.key = _NO_KEY
    else:
        fr.items.append(value)
    if fr.remaining > 0:
        fr.remaining -= 1


def decode_data(b: bytes | bytearray | memoryview) -> Data:
    """Decode plutus-core CBOR into ``Data``, rejecting trailing bytes.

    Haskell: ``decodeData`` (Data.hs:208-307) run by ``decodeFull'``, as
    ``makeBinaryData``/``decodeBinaryData`` do
    (cardano-ledger-core Plutus/Data.hs:225-239); leftover bytes are a
    ``DecoderErrorLeftover``. Raises :class:`DataDecodeError`.
    """
    data = bytes(b) if not isinstance(b, bytes) else b
    value, end = decode_data_at(data, 0)
    if end != len(data):
        raise DataDecodeError("Leftover bytes after Data", end)
    return value


# --- costing ------------------------------------------------------------------------


def _memory_usage_integer(i: int) -> int:
    """``memoryUsageInteger`` (ExMemoryUsage.hs:248-254): size in 64-bit words, 0 ↦ 1."""
    if i == 0:
        return 1
    return (abs(i).bit_length() - 1) // 64 + 1


def memory_usage(d: Data) -> int:
    """The ``ExMemoryUsage Data`` size measure, summed to one ``CostingInteger``.

    Haskell: ``sizeData`` (ExMemoryUsage.hs:383-395): 4 per node, plus
    ``memoryUsageInteger`` for an ``I`` leaf and ``((n - 1) `quot` 8) + 1``
    for a ``B`` leaf of ``n`` bytes (ExMemoryUsage.hs:320-325). The Haskell
    ``CostRose`` is streamed and summed in saturating ``SatInt`` arithmetic, so
    the total is capped at ``2^63-1``. Iterative.
    """
    total = 0
    stack: list[object] = [d]
    while stack:
        x = stack.pop()
        t = type(x)
        total += 4
        if t is I:
            total += _memory_usage_integer(x.value)  # type: ignore[attr-defined]
        elif t is B:
            n = len(x.value)  # type: ignore[attr-defined]
            total += 1 if n == 0 else (n - 1) // 8 + 1
        elif t is Constr:
            stack.extend(x.fields)  # type: ignore[attr-defined]
        elif t is List:
            stack.extend(x.items)  # type: ignore[attr-defined]
        elif t is Map:
            for k, v in x.entries:  # type: ignore[attr-defined]
                stack.append(k)
                stack.append(v)
        else:
            raise TypeError(f"not a Plutus Data value: {type(x).__name__}")
    return min(total, _MAX_SAT_INT)
