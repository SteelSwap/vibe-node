"""Byron protocol setup: the Byron genesis file and its canonical-JSON hash.

Mirrors the parts of ``Cardano.Node.Protocol.Byron``
(vendor/cardano-node/cardano-node/src/Cardano/Node/Protocol/Byron.hs, cited as
``Byron.hs``) that ``mkSomeConsensusProtocolCardano`` uses: ``readGenesis``
(Byron.hs:84-121) and ``readLeaderCredentials`` (:125-152).

The Byron genesis hash is not a hash of the file bytes. cardano-ledger's
``readGenesisData`` parses the file with canonical-json's
``parseCanonicalJSON`` and hashes the canonical-JSON *rendering*
(vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/Genesis/
Data.hs:164-181): blake2b-256 over the document with object keys sorted, no
whitespace and only ``"`` and ``\\`` escaped (``renderCanonicalJSON``).

canonical-json is not vendored; its parser and renderer are ported from
canonical-json 0.6.0.1 ``Text.JSON.Canonical.Parse`` (cited as ``Parse.hs``)
rather than built on Python's ``json``, because the two grammars differ in
ways that change which files are accepted and what they hash to: the input is
read byte by byte as Latin-1 (``Data.ByteString.Lazy.Char8``), strings may
hold any byte but ``"`` and ``\\``, which are the only escapes; numbers are at
most 15 decimal digits, with no sign on zero, no fraction and no exponent;
duplicate object keys are kept (sorted stably, all rendered); and anything
after the first value is ignored (the parser has no ``eof``).

M7.3.7 (plan §2.3 #10) owns this module: :func:`byron_genesis_data` is the
typed ``fromJSON :: GenesisData`` for the fields the node uses (start time,
``k``, protocol magic, slot duration), with canonical-json's ``SchemaError``
messages in Haskell's field order, and the errors render as Haskell's
``Show`` and ``prettyError`` (goldens from cardano-node 11.2.4 in
tests/conformance/vectors/node/genesis/).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from vibe.cardano.ledger.core._aeson import show_text
from vibe.cardano.node.configuration import ProtocolFilepaths
from vibe.cardano.node.protocol._ghc_read import read_either_natural

__all__ = [
    "ByronGenesisData",
    "ByronProtocolInstantiationError",
    "DelegationCertificateFilepathNotSpecified",
    "GenesisDataError",
    "GenesisDataIOError",
    "GenesisDataParseError",
    "GenesisDataSchemaError",
    "GenesisHashMismatch",
    "GenesisReadError",
    "JSObject",
    "SchemaError",
    "SigningKeyFilepathNotSpecified",
    "byron_genesis_data",
    "byron_genesis_hash",
    "network_magic_and_system_start",
    "parse_canonical_json",
    "read_genesis",
    "read_leader_credentials",
    "render_canonical_json",
    "to_python",
]


class ByronProtocolInstantiationError(Exception):
    """Haskell: ``ByronProtocolInstantiationError`` (Byron.hs:154-163).

    ``haskell_show()`` is the derived ``Show``; ``str()`` is ``prettyError``
    (Byron.hs:168-190).
    """

    def haskell_show(self) -> str:
        return type(self).__name__


class GenesisDataError:
    """cardano-ledger's ``GenesisDataError`` (Genesis/Data.hs:104-108); ``show()`` is its ``Show``."""

    def show(self) -> str:
        raise NotImplementedError


@dataclass(frozen=True)
class GenesisDataIOError(GenesisDataError):
    """The file could not be read; ``io_error`` is GHC's ``show :: IOException``."""

    io_error: str

    def show(self) -> str:
        return f"GenesisDataIOError {self.io_error}"


@dataclass(frozen=True)
class GenesisDataParseError(GenesisDataError):
    """``parseCanonicalJSON`` failed; ``message`` is the parser's text."""

    message: str

    def show(self) -> str:
        return f"GenesisDataParseError {show_text(self.message)}"


@dataclass(frozen=True)
class SchemaError:
    """canonical-json ``SchemaError {seExpected, seActual}`` (``Text.JSON.Canonical.FromJSON``)."""

    expected: str
    actual: str | None

    def show(self) -> str:
        actual = "Nothing" if self.actual is None else f"Just {show_text(self.actual)}"
        return f"SchemaError {{seExpected = {show_text(self.expected)}, seActual = {actual}}}"


@dataclass(frozen=True)
class GenesisDataSchemaError(GenesisDataError):
    """``fromJSON :: GenesisData`` failed (Genesis/Data.hs:85-102)."""

    error: SchemaError

    def show(self) -> str:
        return f"GenesisDataSchemaError ({self.error.show()})"


class _SchemaFailure(Exception):
    def __init__(self, error: SchemaError) -> None:
        super().__init__(error.show())
        self.error = error


@dataclass(eq=False)
class GenesisHashMismatch(ByronProtocolInstantiationError):
    """The canonical-JSON hash differs from ``ByronGenesisHash``: actual, then
    expected (Byron.hs:156, message at :172-175). ``GenesisHash``'s ``Show``
    is the quoted hex.
    """

    actual: bytes
    expected: bytes

    def haskell_show(self) -> str:
        return f'GenesisHashMismatch "{self.actual.hex()}" "{self.expected.hex()}"'

    def __str__(self) -> str:
        return (
            f'Wrong Byron genesis file: the actual hash is "{self.actual.hex()}", but the '
            "expected Byron genesis hash given in the node configuration file is "
            f'"{self.expected.hex()}"'
        )


@dataclass(eq=False)
class GenesisReadError(ByronProtocolInstantiationError):
    """The file could not be read, is not canonical JSON, or does not decode
    (Byron.hs:159, message at :182-184).
    """

    path: str
    error: GenesisDataError

    def haskell_show(self) -> str:
        return f"GenesisReadError {show_text(self.path)} ({self.error.show()})"

    def __str__(self) -> str:
        return (
            f"There was an error parsing the genesis file: {show_text(self.path)} "
            f"Error: {self.error.show()}"
        )


class DelegationCertificateFilepathNotSpecified(ByronProtocolInstantiationError):
    """``--byron-signing-key`` without ``--byron-delegation-certificate`` (Byron.hs:157)."""

    def __str__(self) -> str:
        return "Delegation certificate filepath not specified"


class SigningKeyFilepathNotSpecified(ByronProtocolInstantiationError):
    """``--byron-delegation-certificate`` without ``--byron-signing-key`` (Byron.hs:162)."""

    def __str__(self) -> str:
        return "Signing key filepath not specified"


_WHITESPACE = frozenset(b" \t\n\r\f\v\xa0")
"""Parsec ``spaces``: ``isSpace`` on a Latin-1 ``Char``; U+00A0 is a space."""


class JSObject(tuple[tuple[str, Any], ...]):
    """canonical-json ``JSObject``: an association list, in file order,
    duplicates kept. :func:`to_python` turns it into a ``dict``.
    """

    __slots__ = ()


class _CanonicalParser:
    """canonical-json ``parseCanonicalJSON`` (Parse.hs): Parsec over the bytes."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def fail(self, what: str) -> ValueError:
        got = self.data[self.pos : self.pos + 1] or b"end of input"
        return ValueError(f"byte {self.pos + 1}: unexpected {got!r}; expecting {what}")

    def spaces(self) -> None:
        while self.pos < len(self.data) and self.data[self.pos] in _WHITESPACE:
            self.pos += 1

    def char(self, c: int, what: str) -> None:
        if self.pos < len(self.data) and self.data[self.pos] == c:
            self.pos += 1
            return
        raise self.fail(what)

    def tok_char(self, c: int, what: str) -> None:
        """``tok (char c)``."""
        self.char(c, what)
        self.spaces()

    def peek(self) -> int | None:
        return self.data[self.pos] if self.pos < len(self.data) else None

    def value(self) -> Any:
        """``p_jvalue``: null, boolean, array, string, object, number, in that order."""
        for literal, result in ((b"null", None), (b"true", True), (b"false", False)):
            if self.data.startswith(literal[:1], self.pos):
                if not self.data.startswith(literal, self.pos):
                    raise self.fail(f'"{literal.decode()}"')
                self.pos += len(literal)
                self.spaces()
                return result
        c = self.peek()
        if c == ord("["):
            return self.array()
        if c == ord('"'):
            return self.string()
        if c == ord("{"):
            return self.object()
        return self.number()

    def array(self) -> list[Any]:
        """``p_array``: ``between (tok '[') (tok ']') (p_jvalue `sepBy` tok ',')``."""
        self.tok_char(ord("["), '"["')
        items: list[Any] = []
        if self.peek() != ord("]"):
            items.append(self.value())
            while self.peek() == ord(","):
                self.tok_char(ord(","), '","')
                items.append(self.value())
        self.tok_char(ord("]"), '"," or "]"')
        return items

    def object(self) -> JSObject:
        """``p_object``: fields ``p_string <* tok ':'`` then ``p_jvalue``."""
        self.tok_char(ord("{"), '"{"')
        fields: list[tuple[str, Any]] = []
        if self.peek() != ord("}"):
            fields.append(self.field())
            while self.peek() == ord(","):
                self.tok_char(ord(","), '","')
                fields.append(self.field())
        self.tok_char(ord("}"), '"," or "}"')
        return JSObject(fields)

    def field(self) -> tuple[str, Any]:
        key = self.string()
        self.tok_char(ord(":"), '":"')
        return key, self.value()

    def string(self) -> str:
        """``p_string``: any byte but ``"`` and ``\\``; escapes are only ``\\"``, ``\\\\``."""
        self.char(ord('"'), "JSON value")
        out = bytearray()
        while True:
            c = self.peek()
            if c is None:
                raise self.fail('"\\"" (end of string)')
            if c == ord('"'):
                self.pos += 1
                self.spaces()
                return out.decode("latin-1")
            if c == ord("\\"):
                self.pos += 1
                e = self.peek()
                if e not in (ord('"'), ord("\\")):
                    raise self.fail("escape character")
                out.append(e)
                self.pos += 1
            else:
                out.append(c)
                self.pos += 1

    def number(self) -> int:
        """``p_number``: ``'-' pnat | pnat | '0'``; ``pnat`` is a digit 1-9 and at
        most 14 more digits (``manyN 14 digit``).
        """
        negative = self.peek() == ord("-")
        if negative:
            self.pos += 1
        c = self.peek()
        if c is None or not (ord("1") <= c <= ord("9")):
            if not negative and c == ord("0"):
                self.pos += 1
                self.spaces()
                return 0
            raise self.fail("digit" if negative else "JSON value")
        start = self.pos
        self.pos += 1
        while (
            self.pos - start < 15
            and self.pos < len(self.data)
            and ord("0") <= self.data[self.pos] <= ord("9")
        ):
            self.pos += 1
        n = int(self.data[start : self.pos])
        self.spaces()
        return -n if negative else n


def parse_canonical_json(data: bytes) -> Any:
    """canonical-json ``parseCanonicalJSON`` (Parse.hs): ``spaces *> p_jvalue``.

    Objects come back as :class:`JSObject`; trailing input is not examined.
    Raises ``ValueError`` where Haskell returns ``Left``.
    """
    p = _CanonicalParser(data)
    p.spaces()
    return p.value()


def to_python(value: Any) -> Any:
    """Plain Python data: objects become ``dict`` keeping the *first* value of a
    repeated key, as canonical-json's ``fromJSField`` does (``lookup`` on the
    association list, ``Text.JSON.Canonical.Class``).
    """
    if isinstance(value, JSObject):
        out: dict[str, Any] = {}
        for k, v in value:
            if k not in out:
                out[k] = to_python(v)
        return out
    if isinstance(value, list):
        return [to_python(v) for v in value]
    return value


def _render_string(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_canonical_json(value: Any) -> bytes:
    """canonical-json ``renderCanonicalJSON`` (Parse.hs): object fields sorted by
    key with a stable sort (duplicates kept), no whitespace, only ``"`` and
    ``\\`` escaped, integers in decimal, characters written back as bytes
    (``BS.pack``). A ``dict`` renders like a :class:`JSObject`.
    """
    parts: list[str] = []

    def go(v: Any) -> None:
        if v is None:
            parts.append("null")
        elif v is True:
            parts.append("true")
        elif v is False:
            parts.append("false")
        elif isinstance(v, int):
            parts.append(str(v))
        elif isinstance(v, str):
            parts.append(_render_string(v))
        elif isinstance(v, list):
            parts.append("[")
            for i, item in enumerate(v):
                if i:
                    parts.append(",")
                go(item)
            parts.append("]")
        elif isinstance(v, JSObject | dict):
            fields = list(v.items()) if isinstance(v, dict) else list(v)
            parts.append("{")
            for i, (key, item) in enumerate(sorted(fields, key=lambda kv: kv[0])):
                if i:
                    parts.append(",")
                parts.append(_render_string(key))
                parts.append(":")
                go(item)
            parts.append("}")
        else:  # pragma: no cover - parse_canonical_json yields only the above
            raise TypeError(f"not a canonical JSON value: {v!r}")

    go(value)
    return "".join(parts).encode("latin-1")


def byron_genesis_hash(genesis_bytes: bytes) -> tuple[Any, bytes]:
    """Parse a Byron genesis file and hash its canonical-JSON rendering.

    Haskell: ``readGenesisData`` (Genesis/Data.hs:164-181):
    ``GenesisHash $ hashRaw (renderCanonicalJSON genesisDataJSON)``. Returns
    the document as plain Python data (:func:`to_python`) and the hash of the
    parsed document itself, duplicate keys included.
    """
    value = parse_canonical_json(genesis_bytes)
    digest = hashlib.blake2b(render_canonical_json(value), digest_size=32).digest()
    return to_python(value), digest


_WORD32 = 2**32
_WORD64 = 2**64


@dataclass(frozen=True, slots=True)
class ByronGenesisData:
    """The parts of cardano-ledger's ``GenesisData`` the node uses, typed.

    Haskell: ``Cardano.Chain.Genesis.Data.GenesisData`` (Genesis/Data.hs:52-63).
    ``start_time`` is ``gdStartTime`` in POSIX seconds; ``k`` is
    ``gdK :: BlockCount`` (``fromIntegral @Int54``, so it wraps into
    ``Word64``); ``protocol_magic`` is ``gdProtocolMagicId`` (a ``Word32``,
    wrapping); ``slot_duration_ms`` is ``ppSlotDuration`` of
    ``gdProtocolParameters`` (milliseconds). ``document`` is the whole file as
    plain Python data (:func:`to_python`).
    """

    start_time: int
    k: int
    protocol_magic: int
    slot_duration_ms: int
    document: Any

    @property
    def system_start(self) -> datetime:
        return datetime.fromtimestamp(self.start_time, tz=UTC)

    @property
    def epoch_slots(self) -> int:
        """``kEpochSlots``: ten times ``k`` (Cardano.Chain.Common.BlockCount)."""
        return 10 * self.k


def _describe(v: Any) -> str:
    """canonical-json's name for a value's type in ``seActual``."""
    if v is None:
        return "null"
    if v is True or v is False:
        return "bool"
    if isinstance(v, int):
        return "num"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def _object(v: Any) -> dict[str, Any]:
    if not isinstance(v, dict):
        raise _SchemaFailure(SchemaError("object", _describe(v)))
    return v


def _field(obj: dict[str, Any], key: str, parse: Any) -> Any:
    """canonical-json ``fromJSField``: ``field "<key>"`` when absent, else ``fromJSON``."""
    if key not in obj:
        raise _SchemaFailure(SchemaError(f"field {show_text(key)}", None))
    return parse(obj[key])


def _int54(v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise _SchemaFailure(SchemaError("int", _describe(v)))
    return v


def _natural(v: Any) -> int:
    """cardano-prelude ``FromJSON m Natural`` (``Cardano.Prelude.Json.Canonical``):
    ``parseJSString (readEither . Text.unpack)``.

    A non-string is ``expectedButGotValue "Natural"``. A string is read with
    GHC's ``Read Natural`` (:func:`._ghc_read.read_either_natural`: spaces,
    parentheses, ``0x``/``0o`` literals, ``-0``); when that fails,
    ``parseJSString`` (``Cardano.Prelude.Json.Parse``) reports
    ``expected "Natural" (Just ("Failed to parse value from JSString " <> s <>
    "\\nParser failed with error: " <> err))``.
    """
    if not isinstance(v, str):
        raise _SchemaFailure(SchemaError("Natural", _describe(v)))
    result = read_either_natural(v)
    if isinstance(result, str):
        message = f"Failed to parse value from JSString {v}\nParser failed with error: {result}"
        raise _SchemaFailure(SchemaError("Natural", message))
    return result


def _any(v: Any) -> Any:
    return v


#: ``FromJSON m ProtocolParameters`` (Update/ProtocolParameters.hs:144-160), in order.
_PROTOCOL_PARAMETER_FIELDS = (
    "scriptVersion",
    "slotDuration",
    "maxBlockSize",
    "maxHeaderSize",
    "maxTxSize",
    "maxProposalSize",
    "mpcThd",
    "heavyDelThd",
    "updateVoteThd",
    "updateProposalThd",
    "updateImplicit",
    "softforkRule",
    "txFeePolicy",
    "unlockStakeEpoch",
)


def _protocol_parameters(v: Any) -> int:
    """The ``blockVersionData`` object: every field present, in Haskell's order; ``slotDuration``."""
    obj = _object(v)
    slot_duration = 0
    for key in _PROTOCOL_PARAMETER_FIELDS:
        value = _field(obj, key, _natural if key == "slotDuration" else _any)
        if key == "slotDuration":
            slot_duration = value
    return slot_duration


def byron_genesis_data(document: Any) -> ByronGenesisData:
    """``fromJSON :: GenesisData`` (Genesis/Data.hs:85-102), in Haskell's order.

    ``protocolConsts`` is looked up first (``expected "field protocolConsts"``),
    then ``bootStakeholders``, ``heavyDelegation``, ``startTime``,
    ``nonAvvmBalances``, ``blockVersionData``, ``protocolConsts.k``,
    ``protocolConsts.protocolMagic`` and ``avvmDistr``. Raises
    :class:`GenesisDataSchemaError`'s :class:`SchemaError` (wrapped by
    :func:`read_genesis`). The contents of the stakeholder, delegation,
    balance and AVVM maps and of the other protocol parameters are not
    type-checked (gap "Byron genesis: only the fields the node uses are
    schema-checked", docs/specs/gap-analysis.md).
    """
    top = _object(document)
    if "protocolConsts" not in top:
        raise _SchemaFailure(SchemaError("field protocolConsts", None))
    consts = top["protocolConsts"]
    _field(top, "bootStakeholders", _any)
    _field(top, "heavyDelegation", _any)
    start = _field(top, "startTime", _int54)
    _field(top, "nonAvvmBalances", _any)
    slot_duration = _field(top, "blockVersionData", _protocol_parameters)
    consts_obj = _object(consts)
    k = _field(consts_obj, "k", _int54) % _WORD64
    magic = _field(consts_obj, "protocolMagic", _int54) % _WORD32
    _field(top, "avvmDistr", _any)
    return ByronGenesisData(start, k, magic, slot_duration, document)


def network_magic_and_system_start(genesis: Any) -> tuple[int, datetime]:
    """The Byron genesis's ``protocolConsts.protocolMagic`` and ``startTime``.

    These are what the node uses as *the* network magic and system start: the
    hard-fork combinator takes both from its first era, Byron
    (``getSameConfigValue``, ouroboros-consensus
    Ouroboros/Consensus/HardFork/Combinator/Node.hs:35-55, whose all-eras
    equality check is an ``assertWithMsg`` compiled out of release builds,
    Util/Assert.hs:9-13; ``ConfigSupportsNode ByronBlock``,
    ouroboros-consensus-cardano src/byron/Ouroboros/Consensus/Byron/Node.hs:292-302).
    ``genesis`` is a :class:`ByronGenesisData` or the plain document.
    """
    if not isinstance(genesis, ByronGenesisData):
        try:
            genesis = byron_genesis_data(genesis)
        except _SchemaFailure as exc:
            raise ValueError(exc.error.show()) from None
    return genesis.protocol_magic, genesis.system_start


def read_genesis(path: str, expected: bytes | None) -> tuple[ByronGenesisData, bytes]:
    """Read the Byron genesis, check its canonical-JSON hash; return it and the hash.

    Haskell: ``readGenesis`` (Byron.hs:84-121) over ``readGenesisData``
    (Genesis/Data.hs:164-181): read (``GenesisDataIOError``), parse
    (``GenesisDataParseError``), decode (``GenesisDataSchemaError``), all
    :class:`GenesisReadError`; then the hash, :class:`GenesisHashMismatch`
    when it is not ``expected`` (when given).
    """
    from vibe.cardano.node.protocol.shelley import show_io_error

    try:
        with open(path, "rb") as f:
            content = f.read()
    except OSError as exc:
        err = GenesisDataIOError(show_io_error(path, "withBinaryFile", exc))
        raise GenesisReadError(path, err) from exc
    try:
        document, actual = byron_genesis_hash(content)
    except ValueError as exc:
        raise GenesisReadError(path, GenesisDataParseError(str(exc))) from exc
    try:
        genesis = byron_genesis_data(document)
    except _SchemaFailure as exc:
        raise GenesisReadError(path, GenesisDataSchemaError(exc.error)) from None
    if expected is not None and actual != expected:
        raise GenesisHashMismatch(actual, expected)
    return genesis, actual


def read_leader_credentials(files: ProtocolFilepaths | None) -> tuple[str, str] | None:
    """Check the Byron credential flags and read both files.

    Haskell: ``readLeaderCredentials`` (Byron.hs:125-152): neither flag gives no
    credentials; exactly one is :class:`SigningKeyFilepathNotSpecified` or
    :class:`DelegationCertificateFilepathNotSpecified`; both are read (an
    unreadable file is an I/O error) and decoded.

    vibe-node does not forge Byron blocks, so the two files are read but not
    decoded (gap: Byron leader credentials, docs/specs/gap-analysis.md). The
    paths are returned so the caller can say they are unused.
    """
    if files is None:
        return None
    cert, key = files.byron_cert_file, files.byron_key_file
    if cert is None and key is None:
        return None
    if key is None:
        raise SigningKeyFilepathNotSpecified()
    if cert is None:
        raise DelegationCertificateFilepathNotSpecified()
    for path in (key, cert):
        with open(path, "rb") as f:
            f.read()
    return cert, key
