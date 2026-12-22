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

Moves to M7.3.7: the canonical-JSON hash check here, with the typed
genesis parsers (plan §2.3 #10). M7.3.7 owns the typed Byron ``GenesisData`` decoder (``fromJSON``, the
``GenesisDataSchemaError`` case). Until then the decoded genesis is plain
Python data and only the two fields the node needs now are decoded:
:func:`network_magic_and_system_start`.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from vibe.cardano.node.configuration import ProtocolFilepaths

__all__ = [
    "ByronProtocolInstantiationError",
    "DelegationCertificateFilepathNotSpecified",
    "GenesisHashMismatch",
    "GenesisReadError",
    "JSObject",
    "SigningKeyFilepathNotSpecified",
    "byron_genesis_hash",
    "network_magic_and_system_start",
    "parse_canonical_json",
    "read_genesis",
    "read_leader_credentials",
    "render_canonical_json",
    "to_python",
]


class ByronProtocolInstantiationError(Exception):
    """Haskell: ``ByronProtocolInstantiationError`` (Byron.hs:154-163)."""


@dataclass(eq=False)
class GenesisHashMismatch(ByronProtocolInstantiationError):
    """The canonical-JSON hash differs from ``ByronGenesisHash``: actual, then
    expected (Byron.hs:156, message at :170-173).
    """

    actual: bytes
    expected: bytes

    def __str__(self) -> str:
        return (
            f"Wrong Byron genesis file: the actual hash is {self.actual.hex()}, but the "
            "expected Byron genesis hash given in the node configuration file is "
            f"{self.expected.hex()}"
        )


@dataclass(eq=False)
class GenesisReadError(ByronProtocolInstantiationError):
    """The file could not be read, is not canonical JSON, or does not decode
    (Byron.hs:159; the ledger's ``GenesisDataIOError``/``GenesisDataParseError``/
    ``GenesisDataSchemaError``).
    """

    path: str
    message: str

    def __str__(self) -> str:
        return f"There was an error parsing the genesis file: {self.path!r} Error: {self.message}"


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


def network_magic_and_system_start(genesis: Any) -> tuple[int, datetime]:
    """The Byron genesis's ``protocolConsts.protocolMagic`` and ``startTime``.

    These are what the node uses as *the* network magic and system start: the
    hard-fork combinator takes both from its first era, Byron
    (``getSameConfigValue``, ouroboros-consensus
    Ouroboros/Consensus/HardFork/Combinator/Node.hs:35-55, whose all-eras
    equality check is an ``assertWithMsg`` compiled out of release builds,
    Util/Assert.hs:9-13; ``ConfigSupportsNode ByronBlock``,
    ouroboros-consensus-cardano src/byron/Ouroboros/Consensus/Byron/Node.hs:292-302).

    Decoded as cardano-ledger's ``FromJSON GenesisData`` does these two fields
    (Genesis/Data.hs:85-102): ``protocolMagic`` is a ``Word32`` from a canonical
    number (cardano-prelude ``fromIntegral``, so it wraps), ``startTime`` an
    ``Int54`` of POSIX seconds. Raises ``ValueError`` for a schema error
    (Haskell's ``GenesisDataSchemaError``).
    """
    if not isinstance(genesis, dict):
        raise ValueError("expected an object for GenesisData")
    consts = genesis.get("protocolConsts")
    if consts is None:
        raise ValueError("expected field protocolConsts")
    if not isinstance(consts, dict):
        raise ValueError("expected an object for protocolConsts")

    def number(obj: dict[str, Any], name: str) -> int:
        if name not in obj:
            raise ValueError(f"field {name} not found")
        v = obj[name]
        if isinstance(v, bool) or not isinstance(v, int):
            raise ValueError(f"expected a number for {name}, got {v!r}")
        return v

    start = number(genesis, "startTime")
    magic = number(consts, "protocolMagic")
    return magic % _WORD32, datetime.fromtimestamp(start, tz=UTC)


def read_genesis(path: str, expected: bytes | None) -> tuple[Any, bytes]:
    """Read the Byron genesis, check its canonical-JSON hash; return it and the hash.

    Haskell: ``readGenesis`` (Byron.hs:84-121) over ``readGenesisData``
    (Genesis/Data.hs:164-181). A file that cannot be read, parsed or decoded
    (here: the two fields of :func:`network_magic_and_system_start`) is
    :class:`GenesisReadError`; a hash other than ``expected`` (when given) is
    :class:`GenesisHashMismatch`.
    """
    try:
        with open(path, "rb") as f:
            content = f.read()
    except OSError as exc:
        raise GenesisReadError(path, f"GenesisDataIOError {exc}") from exc
    try:
        genesis, actual = byron_genesis_hash(content)
    except ValueError as exc:
        raise GenesisReadError(path, f"GenesisDataParseError {exc}") from exc
    try:
        network_magic_and_system_start(genesis)
    except (ValueError, OverflowError, OSError) as exc:
        raise GenesisReadError(path, f"GenesisDataSchemaError {exc}") from exc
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
