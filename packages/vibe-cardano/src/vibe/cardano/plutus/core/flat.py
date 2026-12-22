"""Flat serialisation of Untyped Plutus Core programs: a strict, iterative decoder and an encoder.

Haskell (plutus-core 1.71.0.0, paths under ``vendor/plutus/plutus-core/``):

* ``UntypedPlutusCore.Core.Instance.Flat`` (``untyped-plutus-core/src/UntypedPlutusCore/Core/Instance/Flat.hs``):
  ``termTagWidth`` :100-101, ``encodeTerm`` :109-130, ``decodeTerm`` :132-186
  with the three check hooks, ``encodeProgram`` :220-231, ``decodeProgram``
  :233-244, ``UnrestrictedProgram`` :264-307.
* ``PlutusCore.FlatInstances`` (``plutus-core/src/PlutusCore/FlatInstances.hs``):
  ``constantWidth`` :118-119, ``decodeKindedUniFlat`` :129-135, ``Flat Version``
  :177-179, ``Flat Data`` via ``FlatViaSerialise`` :127, de Bruijn ``Index``
  as ``Word64`` :363, ``Binder DeBruijn`` encodes nothing :375-378.
* ``PlutusCore.Default.Universe.decodeDefaultUniValue`` (:168-187): constant
  values, lists and arrays both as flat lists.
* ``PlutusCore.Default.Builtins`` ``instance Flat DefaultFun`` (:2584-2804).
* ``PlutusCore.Value`` ``Flat K``/``Flat Quantity``/``Flat Value`` (:103-108,
  :137-145, :229-240) and ``buildValueWith`` (:692-757).
* ``PlutusCore.Crypto.BLS12_381.{G1,G2,Pairing}`` ``Flat`` instances: decoding
  a BLS12-381 constant always fails (G1.hs:86-91, G2.hs:72-77, Pairing.hs:56-60).
* The ``flat`` library port in ``flat/src/PlutusCore/Flat/``: ``Run.unflatWith``
  and ``Filler.postAlignedDecoder`` (Run.hs, Filler.hs), ``Decoder.Run.strictDecoder``
  (the input must end exactly after the final filler: Decoder/Run.hs:19-24),
  ``Decoder.Prim`` (``dBool``, ``dBEBits8``, ``ensureBits``, byte-string
  chunks), ``Decoder.Strict`` (``decodeListWith``, ``dWord64``, ``dNatural``,
  ``dInteger``, ``dUTF8``, ``dFiller``) and the matching encoders in
  ``Encoder/Prim.hs``/``Encoder/Strict.hs``.

What the decoder accepts and rejects is exactly what ``unflatWith
(decodeProgram decodeDefaultUniValue checkConstant checkBuiltin checkConstr)``
accepts and rejects, which is what ``deserialiseScript`` runs on chain (module
5.7 adds the CBOR wrapper and the protocol-version hooks). In particular
(review PLU-6):

* no trailing bits or bytes: after the term comes a filler (``0*1``) that must
  end exactly at the end of the input;
* fillers may be non-canonical (several zero bytes), as may variable-length
  integers (``0x80 0x00`` is 0) and byte-string chunking, all as in Haskell;
* a de Bruijn index or ``constr`` tag above 2^64-1 is rejected (``dWord64``);
* ``constr``/``case`` are rejected in programs of version < 1.1.0;
* the decoder never recurses on input depth, so a 200k-deep term decodes.

Every decode failure is a :class:`FlatDecodeError`. Any other exception is a
bug: it propagates loudly and must never be read as "the script is malformed".
"""

from __future__ import annotations

from collections.abc import Callable

from vibe.cardano.plutus.core.data import (
    DataDecodeError,
    decode_data_at,
    encode_data,
)
from vibe.cardano.plutus.core.default_fun import BUILTIN_TAG_WIDTH, DefaultFun
from vibe.cardano.plutus.core.term import (
    PLC_VERSION_110,
    Apply,
    Builtin,
    Case,
    Constant,
    Constr,
    Delay,
    Error,
    Force,
    LamAbs,
    Program,
    Term,
    Var,
    Version,
)
from vibe.cardano.plutus.core.universe import (
    CONSTANT_TAG_WIDTH,
    DefaultUni,
    Uni,
    UniApply,
    decode_kinded_uni,
    encode_uni,
)
from vibe.cardano.plutus.core.value import (
    Value,
    ValueBuildError,
    build_value_with,
    is_key,
    is_quantity,
)

__all__ = [
    "TERM_TAG_WIDTH",
    "CheckBuiltin",
    "CheckConstant",
    "CheckConstr",
    "FlatDecodeError",
    "FlatEncodeError",
    "decode_program",
    "encode_program",
]

#: ``termTagWidth = 4`` (Instance/Flat.hs:100-101).
TERM_TAG_WIDTH = 4
_WORD64_MAX = 2**64 - 1
_MAX_BUILTIN_TAG = max(DefaultFun)
_FUN_BY_TAG = tuple(DefaultFun)

#: ``SomeTypeIn uni -> Maybe String``: reject a constant's type with a message, or ``None``.
CheckConstant = Callable[[Uni], str | None]
#: ``fun -> Maybe String``: reject a builtin with a message, or ``None``.
CheckBuiltin = Callable[[DefaultFun], str | None]
#: ``Int -> Maybe String``: reject a ``constr`` by its **number of fields**, or ``None``.
CheckConstr = Callable[[int], str | None]


class FlatDecodeError(ValueError):
    """The flat decoder failed: Haskell's ``DecodeException`` or a ``fail`` in a ``Get``.

    ``Left`` from ``unflatWith``; in ``deserialiseScript`` it becomes a
    ``CBORDeserialiseError`` (phase-1 failure).
    """


class FlatEncodeError(ValueError):
    """The value has no flat encoding (Haskell raises ``error`` in ``encode``)."""


# --- the bit reader (PlutusCore.Flat.Decoder.Prim / .Strict) -------------------------


class _Reader:
    """A big-endian bit cursor over a byte string (``S { currPtr, usedBits }``)."""

    __slots__ = ("buf", "end", "pos", "used")

    def __init__(self, buf: bytes) -> None:
        self.buf = buf
        self.end = len(buf)
        self.pos = 0
        self.used = 0

    def bits(self, n: int) -> int:
        """``dBEBits8 n`` (1 <= n <= 8): the next ``n`` bits, right-aligned."""
        if (self.end - self.pos) * 8 - self.used < n:
            raise FlatDecodeError("Not enough space")  # ensureBits / notEnoughSpace
        pos, used = self.pos, self.used
        if used + n <= 8:
            v = (self.buf[pos] >> (8 - used - n)) & ((1 << n) - 1)
        else:
            w = (self.buf[pos] << 8) | self.buf[pos + 1]
            v = (w >> (16 - used - n)) & ((1 << n) - 1)
        used += n
        if used >= 8:
            self.pos = pos + 1
            self.used = used - 8
        else:
            self.used = used
        return v

    def bit(self) -> bool:
        """``dBool``: one bit."""
        if self.pos >= self.end:
            raise FlatDecodeError("Not enough space")
        b = (self.buf[self.pos] >> (7 - self.used)) & 1
        if self.used == 7:
            self.pos += 1
            self.used = 0
        else:
            self.used += 1
        return b == 1

    def filler(self) -> None:
        """``dFiller`` / ``Flat Filler``: zero bits up to and including a one bit."""
        while not self.bit():
            pass

    def word64(self) -> int:
        """``dWord64`` (Decoder/Strict.hs): at most 10 groups of 7 bits, value < 2^64.

        ``wordStep`` for shifts 0..56, then ``lastStep 63``, which fails on a
        continuation bit or on a final group above 1 (``countLeadingZeros w < 63``).
        """
        v = 0
        for shl in range(0, 63, 7):
            tw = self.bits(8)
            v |= (tw & 0x7F) << shl
            if tw < 0x80:
                return v
        tw = self.bits(8)
        if tw > 1:
            raise FlatDecodeError(f"Unexpected extra byte in unsigned integer: {v}")
        return v | (tw << 63)

    def natural(self) -> int:
        """``dNatural`` / ``dUnsigned``: unbounded groups of 7 bits, low group first."""
        v = 0
        shl = 0
        while True:
            tw = self.bits(8)
            v |= (tw & 0x7F) << shl
            if tw < 0x80:
                return v
            shl += 7

    def integer(self) -> int:
        """``dInteger = zagZig <$> dNatural``."""
        n = self.natural()
        return (n >> 1) ^ -(n & 1)

    def bytestring(self) -> bytes:
        """``dByteString = dFiller >> dByteString_``: pre-aligned length-prefixed chunks.

        After the filler the cursor must be byte aligned (``getChunksInfo``
        fails with ``usedBits /= 0`` otherwise). Chunks of any length
        1..255 are accepted; a zero length ends the string.
        """
        self.filler()
        if self.used != 0:
            raise FlatDecodeError("usedBits /= 0")
        buf = self.buf
        end = self.end
        pos = self.pos
        parts: list[bytes] = []
        while True:
            if pos >= end:
                raise FlatDecodeError("Not enough space")
            n = buf[pos]
            pos += 1
            if n == 0:
                break
            if end - pos < n:
                raise FlatDecodeError("Not enough space")
            parts.append(buf[pos : pos + n])
            pos += n
        self.pos = pos
        return b"".join(parts)

    def text(self) -> str:
        """``dUTF8``: a byte string that must be valid UTF-8 (``decodeUtf8'``)."""
        bs = self.bytestring()
        try:
            return bs.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise FlatDecodeError(f"Input contains invalid UTF-8 data{exc}") from None


# --- decoding --------------------------------------------------------------------------


def decode_program(
    data: bytes,
    *,
    check_constant: CheckConstant | None = None,
    check_builtin: CheckBuiltin | None = None,
    check_constr: CheckConstr | None = None,
) -> Program:
    """Decode a whole flat-encoded program, failing on any trailing bits or bytes.

    Haskell: ``unflatWith (decodeProgram decodeDefaultUniValue checkConstant
    checkBuiltin checkConstr)`` (Run.hs ``unflatWith`` = ``strictDecoder``
    of ``postAlignedDecoder``; Instance/Flat.hs:233-244). With no hooks this
    is the ``UnrestrictedProgram`` decoder (Instance/Flat.hs:287-305), which
    the conformance suite and ``uplc --if flat`` use; ``deserialiseScript``
    passes hooks that bound constant types, builtins and ``constr`` arity by
    ledger language and protocol version (module 5.7).

    Raises :class:`FlatDecodeError`. Free variables are **not** an error here
    (see :func:`vibe.cardano.plutus.core.term.check_closed`).
    """
    r = _Reader(bytes(data))
    version = Version(r.natural(), r.natural(), r.natural())
    term = _decode_term(r, version, check_constant, check_builtin, check_constr)
    r.filler()  # postAlignedDecoder: the closing Filler
    if r.pos != r.end or r.used != 0:
        raise FlatDecodeError("Too much space")  # strictDecoder: tooMuchSpace
    return Program(version, term)


# Continuation frames for the term decoder.
_F_LAM = 0
_F_DELAY = 1
_F_FORCE = 2
_F_APP_FUN = 3
_F_APP_ARG = 4
_F_CONSTR = 5
_F_CASE_SCRUT = 6
_F_CASE_BRANCHES = 7

_LAM_FRAME = (_F_LAM,)
_DELAY_FRAME = (_F_DELAY,)
_FORCE_FRAME = (_F_FORCE,)
_APP_FUN_FRAME = (_F_APP_FUN,)
_CASE_SCRUT_FRAME = (_F_CASE_SCRUT,)
_ERROR = Error()


def _decode_term(
    r: _Reader,
    version: Version,
    check_constant: CheckConstant | None,
    check_builtin: CheckBuiltin | None,
    check_constr: CheckConstr | None,
) -> Term:
    """``decodeTerm`` (Instance/Flat.hs:132-186), with an explicit continuation stack.

    The bits are read in exactly the order Haskell's ``go`` reads them; the
    stack only replaces Haskell's (unbounded) call stack.
    """
    stack: list[tuple] = []
    while True:
        tag = r.bits(TERM_TAG_WIDTH)
        result: Term
        if tag == 3:
            stack.append(_APP_FUN_FRAME)
            continue
        if tag == 2:  # LamAbs: the Binder DeBruijn decodes no bits
            stack.append(_LAM_FRAME)
            continue
        if tag == 1:
            stack.append(_DELAY_FRAME)
            continue
        if tag == 5:
            stack.append(_FORCE_FRAME)
            continue
        if tag == 0:
            result = Var(r.word64())
        elif tag == 4:
            result = _decode_constant(r, check_constant)
        elif tag == 7:
            ftag = r.bits(BUILTIN_TAG_WIDTH)
            if ftag > _MAX_BUILTIN_TAG:
                raise FlatDecodeError(f"Failed to decode builtin tag, got: {ftag}")
            fun = _FUN_BY_TAG[ftag]
            if check_builtin is not None and (msg := check_builtin(fun)) is not None:
                raise FlatDecodeError(msg)
            result = Builtin(fun)
        elif tag == 6:
            result = _ERROR
        elif tag == 8:
            if version < PLC_VERSION_110:
                raise FlatDecodeError(
                    "'constr' is not allowed before version 1.1.0, "
                    f"this program has version: {version}"
                )
            ctag = r.word64()
            if r.bit():
                stack.append((_F_CONSTR, ctag, []))
                continue
            result = _finish_constr(ctag, [], check_constr)
        elif tag == 9:
            if version < PLC_VERSION_110:
                raise FlatDecodeError(
                    f"'case' is not allowed before version 1.1.0, this program has version: {version}"
                )
            stack.append(_CASE_SCRUT_FRAME)
            continue
        else:
            raise FlatDecodeError(f"Unknown term constructor tag: {tag}")

        # A term is complete: hand it to the innermost waiting frame.
        while stack:
            frame = stack[-1]
            kind = frame[0]
            if kind == _F_APP_FUN:
                stack[-1] = (_F_APP_ARG, result)
                break
            if kind == _F_APP_ARG:
                stack.pop()
                result = Apply(frame[1], result)
            elif kind == _F_LAM:
                stack.pop()
                result = LamAbs(result)
            elif kind == _F_DELAY:
                stack.pop()
                result = Delay(result)
            elif kind == _F_FORCE:
                stack.pop()
                result = Force(result)
            elif kind == _F_CONSTR:
                frame[2].append(result)
                if r.bit():
                    break
                stack.pop()
                result = _finish_constr(frame[1], frame[2], check_constr)
            elif kind == _F_CASE_SCRUT:
                if r.bit():
                    stack[-1] = (_F_CASE_BRANCHES, result, [])
                    break
                stack.pop()
                result = Case(result, ())
            else:  # _F_CASE_BRANCHES
                frame[2].append(result)
                if r.bit():
                    break
                stack.pop()
                result = Case(frame[1], tuple(frame[2]))
        else:
            return result


def _finish_constr(tag: int, fields: list[Term], check_constr: CheckConstr | None) -> Constr:
    """``Constr`` once its field list is decoded; ``constrPred`` sees the field count."""
    if check_constr is not None and (msg := check_constr(len(fields))) is not None:
        raise FlatDecodeError(msg)
    return Constr(tag, tuple(fields))


def _decode_constant(r: _Reader, check_constant: CheckConstant | None) -> Constant:
    """``handleTerm 4`` (Instance/Flat.hs:148-156): type tags, ``checkStar``, hook, value."""
    tags: list[int] = []
    while r.bit():  # decodeListWith decodeConstant
        tags.append(r.bits(CONSTANT_TAG_WIDTH))
    decoded = decode_kinded_uni(tags)
    if decoded is None:
        raise FlatDecodeError("Failed to decode a universe")
    uni, arity = decoded
    if arity != 0:
        raise FlatDecodeError("A non-star type can't have a value to decode")
    if check_constant is not None and (msg := check_constant(uni)) is not None:
        raise FlatDecodeError(msg)
    return Constant(uni, _decode_value(r, uni))


def _decode_value(r: _Reader, uni: Uni) -> object:
    """``decodeDefaultUniValue uni`` (Universe.hs:168-187), iterative over nested types.

    Lists and arrays are flat lists (``decodeListWith``; one cons bit per
    element, even for ``unit`` elements that take no bits); pairs are the
    first value then the second.
    """
    # Frames: [0, elem_uni, items, is_array] for a list being read,
    #         [1, second_uni] while the first component of a pair is read,
    #         [2, first_value] while the second component is read.
    stack: list[list] = []
    cur = uni
    while True:
        value: object
        if isinstance(cur, UniApply):
            fun = cur.fun
            if isinstance(fun, UniApply):  # (pair a b)
                stack.append([1, cur.arg])
                cur = fun.arg
                continue
            # (list a) or (array a)
            if r.bit():
                stack.append([0, cur.arg, []])
                cur = cur.arg
                continue
            value = ()
        else:
            value = _decode_atom(r, cur)
        while stack:
            frame = stack[-1]
            kind = frame[0]
            if kind == 0:
                frame[2].append(value)
                if r.bit():
                    cur = frame[1]
                    break
                stack.pop()
                value = tuple(frame[2])
            elif kind == 1:
                stack[-1] = [2, value]
                cur = frame[1]
                break
            else:
                stack.pop()
                value = (frame[1], value)
        else:
            return value


def _decode_atom(r: _Reader, uni: DefaultUni) -> object:
    """The ``Flat`` instance of one atomic built-in type."""
    if uni is DefaultUni.Integer:
        return r.integer()
    if uni is DefaultUni.ByteString:
        return r.bytestring()
    if uni is DefaultUni.Bool:
        return r.bit()
    if uni is DefaultUni.Unit:
        return ()
    if uni is DefaultUni.String:
        return r.text()
    if uni is DefaultUni.Data:
        raw = r.bytestring()
        # FlatViaSerialise (Codec/Extras/FlatViaSerialise.hs:35-38): a byte
        # string, then ``deserialiseOrFail`` running ``decodeData``.
        # ``deserialiseOrFail`` stops at the end of the first CBOR item and
        # ignores any bytes after it (frozen case ``data-trailing-cbor``), so
        # this is ``decode_data_at`` (iterative, any depth) with the end
        # offset discarded, not the leftover-rejecting ``decode_data``.
        try:
            return decode_data_at(raw, 0)[0]
        except DataDecodeError as exc:
            raise FlatDecodeError(str(exc)) from None
    if uni is DefaultUni.Value:
        return _decode_value_constant(r)
    if uni is DefaultUni.BLS12_381_G1_Element:
        raise FlatDecodeError(
            "Flat decoding is not supported for objects of type bls12_381_G1_element: "
            "use bls12_381_G1_uncompress on a bytestring instead."
        )
    if uni is DefaultUni.BLS12_381_G2_Element:
        raise FlatDecodeError(
            "Flat decoding is not supported for objects of type bls12_381_G2_element: "
            "use bls12_381_G2_uncompress on a bytestring instead."
        )
    if uni is DefaultUni.BLS12_381_MlResult:
        raise FlatDecodeError(
            "Flat decoding is not supported for objects of type bls12_381_mlresult"
        )
    # ProtoList/ProtoArray/ProtoPair are never of kind * on their own.
    raise AssertionError(f"unreachable: atom {uni!r} of kind other than *")


def _decode_key(r: _Reader) -> bytes:
    """``Flat K`` (Value.hs:103-108): a byte string of at most 32 bytes."""
    b = r.bytestring()
    if not is_key(b):
        raise FlatDecodeError(f"Invalid Value key: {list(b)}")
    return b


def _decode_value_constant(r: _Reader) -> Value:
    """``Flat Value`` (Value.hs:229-240): nested flat lists, then ``buildValueWith``."""
    outer: list[tuple[bytes, list[tuple[bytes, int]]]] = []
    while r.bit():
        currency = _decode_key(r)
        inner: list[tuple[bytes, int]] = []
        while r.bit():
            token = _decode_key(r)
            q = r.integer()
            if not is_quantity(q):  # Flat Quantity (Value.hs:137-145)
                raise FlatDecodeError(f"Quantity out of signed 128-bit integer bounds: {q}")
            inner.append((token, q))
        outer.append((currency, inner))
    try:
        return build_value_with("Value Flat decoder", outer)
    except ValueBuildError as exc:
        raise FlatDecodeError(str(exc)) from None


# --- the bit writer (PlutusCore.Flat.Encoder.Prim / .Strict) -------------------------


class _Writer:
    """A big-endian bit sink."""

    __slots__ = ("cur", "out", "used")

    def __init__(self) -> None:
        self.out = bytearray()
        self.cur = 0
        self.used = 0

    def bits(self, n: int, v: int) -> None:
        """``eBits n v``: the low ``n`` bits of ``v``, most significant first."""
        while n > 0:
            take = min(n, 8 - self.used)
            n -= take
            chunk = (v >> n) & ((1 << take) - 1)
            self.cur = (self.cur << take) | chunk
            self.used += take
            if self.used == 8:
                self.out.append(self.cur)
                self.cur = 0
                self.used = 0

    def bit(self, b: bool) -> None:
        """``eTrue``/``eFalse``."""
        self.bits(1, 1 if b else 0)

    def filler(self) -> None:
        """``eFiller``: zero bits then a one bit, ending on a byte boundary."""
        self.bits(8 - self.used, 1)

    def varint(self, n: int) -> None:
        """``varWord``/``eIntegralW``: 7-bit groups, low first, continuation bit set on all but the last."""
        while True:
            low = n & 0x7F
            n >>= 7
            if n:
                self.bits(8, low | 0x80)
            else:
                self.bits(8, low)
                return

    def word64(self, n: int) -> None:
        """``eWord64``."""
        if not 0 <= n <= _WORD64_MAX:
            raise FlatEncodeError(f"{n} does not fit in a Word64")
        self.varint(n)

    def natural(self, n: int) -> None:
        """``eNatural``."""
        if n < 0:
            raise FlatEncodeError(f"{n} is not a Natural")
        self.varint(n)

    def integer(self, i: int) -> None:
        """``eInteger = eIntegralF . zigZag``."""
        self.varint((i << 1) if i >= 0 else ((-i << 1) - 1))

    def bytestring(self, b: bytes) -> None:
        """``eBytes``: a filler, then 255-byte chunks, then a zero byte (canonical form)."""
        self.filler()
        out = self.out
        for i in range(0, len(b), 255):
            chunk = b[i : i + 255]
            out.append(len(chunk))
            out += chunk
        out.append(0)

    def text(self, s: str) -> None:
        """``eUTF8``."""
        self.bytestring(s.encode("utf-8"))

    def finish(self) -> bytes:
        """The output; only valid after a final filler (byte aligned)."""
        assert self.used == 0
        return bytes(self.out)


# --- encoding --------------------------------------------------------------------------


def encode_program(program: Program) -> bytes:
    """Flat-encode a program: ``flat (UnrestrictedProgram program)`` (Instance/Flat.hs:220-231, :298).

    Emits the canonical encoding (minimal integers, a minimal final filler,
    255-byte chunks), which is what Haskell produces. Raises
    :class:`FlatEncodeError` for values without a flat encoding (BLS12-381
    elements), as Haskell's ``encode`` raises ``error``.
    """
    w = _Writer()
    v = program.version
    w.natural(v.major)
    w.natural(v.minor)
    w.natural(v.patch)
    _encode_term(w, program.term)
    w.filler()  # postAligned
    return w.finish()


_CONS = object()
_NIL = object()


def _encode_term(w: _Writer, term: Term) -> None:
    """``encodeTerm`` (Instance/Flat.hs:109-130) in pre-order with an explicit stack."""
    stack: list[object] = [term]
    while stack:
        t = stack.pop()
        if t is _CONS:
            w.bit(True)
            continue
        if t is _NIL:
            w.bit(False)
            continue
        tt = type(t)
        if tt is Var:
            w.bits(TERM_TAG_WIDTH, 0)
            w.word64(t.index)  # type: ignore[attr-defined]
        elif tt is Delay:
            w.bits(TERM_TAG_WIDTH, 1)
            stack.append(t.term)  # type: ignore[attr-defined]
        elif tt is LamAbs:
            w.bits(TERM_TAG_WIDTH, 2)
            stack.append(t.body)  # type: ignore[attr-defined]
        elif tt is Apply:
            w.bits(TERM_TAG_WIDTH, 3)
            stack.append(t.arg)  # type: ignore[attr-defined]
            stack.append(t.fun)  # type: ignore[attr-defined]
        elif tt is Constant:
            w.bits(TERM_TAG_WIDTH, 4)
            _encode_constant(w, t.uni, t.value)  # type: ignore[attr-defined]
        elif tt is Force:
            w.bits(TERM_TAG_WIDTH, 5)
            stack.append(t.term)  # type: ignore[attr-defined]
        elif tt is Error:
            w.bits(TERM_TAG_WIDTH, 6)
        elif tt is Builtin:
            w.bits(TERM_TAG_WIDTH, 7)
            w.bits(BUILTIN_TAG_WIDTH, int(t.fun))  # type: ignore[attr-defined]
        elif tt is Constr:
            w.bits(TERM_TAG_WIDTH, 8)
            w.word64(t.tag)  # type: ignore[attr-defined]
            _push_list(stack, t.fields)  # type: ignore[attr-defined]
        elif tt is Case:
            w.bits(TERM_TAG_WIDTH, 9)
            _push_list(stack, t.branches)  # type: ignore[attr-defined]
            stack.append(t.scrutinee)  # type: ignore[attr-defined]
        else:
            raise FlatEncodeError(f"not a term: {t!r}")


def _push_list(stack: list[object], items: tuple) -> None:
    """Schedule ``encodeListWith``: a 1 bit before each item, a 0 bit at the end."""
    stack.append(_NIL)
    for item in reversed(items):
        stack.append(item)
        stack.append(_CONS)


def _encode_constant(w: _Writer, uni: Uni, value: object) -> None:
    """``encode (Some (ValueOf uni x))``: the type tag list, then the value (FlatInstances.hs:154-167)."""
    for tag in encode_uni(uni):
        w.bit(True)
        w.bits(CONSTANT_TAG_WIDTH, tag)
    w.bit(False)
    # Iterative over nested lists and pairs: entries are (uni, value) or a marker.
    stack: list[object] = [(uni, value)]
    while stack:
        item = stack.pop()
        if item is _CONS:
            w.bit(True)
            continue
        if item is _NIL:
            w.bit(False)
            continue
        u, x = item  # type: ignore[misc]
        if isinstance(u, UniApply):
            fun = u.fun
            if isinstance(fun, UniApply):  # (pair a b)
                stack.append((u.arg, x[1]))
                stack.append((fun.arg, x[0]))
            else:  # (list a) / (array a)
                stack.append(_NIL)
                for elem in reversed(x):
                    stack.append((u.arg, elem))
                    stack.append(_CONS)
        else:
            _encode_atom(w, u, x)


def _encode_atom(w: _Writer, uni: DefaultUni, x: object) -> None:
    if uni is DefaultUni.Integer:
        w.integer(x)  # type: ignore[arg-type]
    elif uni is DefaultUni.ByteString:
        w.bytestring(x)  # type: ignore[arg-type]
    elif uni is DefaultUni.Bool:
        w.bit(bool(x))
    elif uni is DefaultUni.Unit:
        pass
    elif uni is DefaultUni.String:
        w.text(x)  # type: ignore[arg-type]
    elif uni is DefaultUni.Data:
        w.bytestring(encode_data(x))  # type: ignore[arg-type]
    elif uni is DefaultUni.Value:
        for currency, tokens in x.entries:  # type: ignore[attr-defined]
            w.bit(True)
            w.bytestring(currency)
            for token, q in tokens:
                w.bit(True)
                w.bytestring(token)
                w.integer(q)
            w.bit(False)
        w.bit(False)
    else:
        raise FlatEncodeError(f"Flat encoding is not supported for objects of type {uni.name}")
