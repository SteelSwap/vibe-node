"""Read Plutus ``Data`` test vectors straight out of the vendored Haskell sources.

Test support only. Module 5.2's tests take their expected values from Haskell
source text instead of restating them in Python, so a submodule bump that
changes a vector changes the test:

* :func:`data_stability_vectors` reads ``testData`` from plutus-core's
  ``test/CBOR/DataStability.hs`` (pairs of Haskell-produced CBOR encodings and
  the ``Data`` value both decode to);
* :func:`haskell_data_binding` reads a top-level ``Data`` binding such as
  ``exampleDatum`` from a cardano-ledger ``Examples.hs``.

:func:`parse_haskell_data` understands the ``Show``-style syntax those files
use: ``Constr n [..]``, ``Map [(k, v), ..]``, ``List [..]``, ``I n`` (also
``I (-n)``), ``B "..."`` with Haskell string escapes, optional module
qualifiers (``P.I``) and parentheses.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from vibe.cardano.core_types import (
    PlutusByteString,
    PlutusConstr,
    PlutusData,
    PlutusInteger,
    PlutusList,
    PlutusMap,
)

__all__ = [
    "DataStabilityVector",
    "data_stability_vectors",
    "haskell_data_binding",
    "parse_haskell_data",
    "parse_haskell_string",
]

# Haskell 2010 report §2.6: ASCII control-character escape names. Longest match
# wins ("\SOH" is SOH, "\SO" followed by "H" must be written "\SO\&H").
_ASCII_NAMES = {
    "NUL": 0,
    "SOH": 1,
    "STX": 2,
    "ETX": 3,
    "EOT": 4,
    "ENQ": 5,
    "ACK": 6,
    "BEL": 7,
    "BS": 8,
    "HT": 9,
    "LF": 10,
    "VT": 11,
    "FF": 12,
    "CR": 13,
    "SO": 14,
    "SI": 15,
    "DLE": 16,
    "DC1": 17,
    "DC2": 18,
    "DC3": 19,
    "DC4": 20,
    "NAK": 21,
    "SYN": 22,
    "ETB": 23,
    "CAN": 24,
    "EM": 25,
    "SUB": 26,
    "ESC": 27,
    "FS": 28,
    "GS": 29,
    "RS": 30,
    "US": 31,
    "SP": 32,
    "DEL": 127,
}
_ASCII_BY_LENGTH = sorted(_ASCII_NAMES, key=len, reverse=True)
_SINGLE = {
    "a": 7,
    "b": 8,
    "f": 12,
    "n": 10,
    "r": 13,
    "t": 9,
    "v": 11,
    "\\": 92,
    '"': 34,
    "'": 39,
}


def parse_haskell_string(src: str, pos: int) -> tuple[bytes, int]:
    """Parse the Haskell string literal starting at ``src[pos] == '"'``.

    Returns the bytes (each character's code point, which must be < 256, as for
    an ``OverloadedStrings`` ``ByteString``) and the offset after the closing
    quote.
    """
    if src[pos] != '"':
        raise ValueError(f"expected a string literal at {pos}")
    i = pos + 1
    out = bytearray()
    while True:
        c = src[i]
        if c == '"':
            return bytes(out), i + 1
        if c != "\\":
            out.append(ord(c))
            i += 1
            continue
        i += 1
        c = src[i]
        if c.isdigit():
            m = re.compile(r"\d+").match(src, i)
            out.append(int(m.group()))  # type: ignore[union-attr]
            i = m.end()  # type: ignore[union-attr]
        elif c == "x":
            m = re.compile(r"[0-9a-fA-F]+").match(src, i + 1)
            out.append(int(m.group(), 16))  # type: ignore[union-attr]
            i = m.end()  # type: ignore[union-attr]
        elif c == "o":
            m = re.compile(r"[0-7]+").match(src, i + 1)
            out.append(int(m.group(), 8))  # type: ignore[union-attr]
            i = m.end()  # type: ignore[union-attr]
        elif c == "&":
            i += 1
        elif c == "^":
            out.append(ord(src[i + 1]) - 64)
            i += 2
        elif c in _SINGLE:
            out.append(_SINGLE[c])
            i += 1
        elif c.isspace():  # a string gap: backslash, whitespace, backslash
            while src[i].isspace():
                i += 1
            if src[i] != "\\":
                raise ValueError(f"malformed string gap at {i}")
            i += 1
        else:
            for name in _ASCII_BY_LENGTH:
                if src.startswith(name, i):
                    out.append(_ASCII_NAMES[name])
                    i += len(name)
                    break
            else:
                raise ValueError(f"unknown escape at {i}: {src[i : i + 4]!r}")


_TOKEN = re.compile(
    r"""\s*(?:
        (?P<str>")
      | (?P<int>-?\d+)
      | (?:[A-Z]\w*\.)*(?P<con>Constr|Map|List|I|B)\b
      | (?P<punct>[\[\](),])
    )""",
    re.VERBOSE,
)


class _Parser:
    def __init__(self, src: str, pos: int) -> None:
        self.src = src
        self.pos = pos

    def token(self) -> tuple[str, str]:
        m = _TOKEN.match(self.src, self.pos)
        if not m:
            raise ValueError(
                f"unexpected text at {self.pos}: {self.src[self.pos : self.pos + 30]!r}"
            )
        kind = m.lastgroup or ""
        if kind == "str":
            self.pos = m.start("str")
            return kind, ""
        self.pos = m.end()
        return kind, m.group(kind)

    def expect(self, punct: str) -> None:
        kind, val = self.token()
        if kind != "punct" or val != punct:
            raise ValueError(f"expected {punct!r} before {self.pos}, got {val!r}")

    def peek_punct(self) -> str | None:
        m = _TOKEN.match(self.src, self.pos)
        return m.group("punct") if m and m.lastgroup == "punct" else None

    def integer(self) -> int:
        kind, val = self.token()
        if kind == "int":
            return int(val)
        if kind == "punct" and val == "(":
            n = self.integer()
            self.expect(")")
            return n
        raise ValueError(f"expected an integer before {self.pos}")

    def items(self, item) -> list:
        self.expect("[")
        out: list = []
        if self.peek_punct() == "]":
            self.token()
            return out
        while True:
            out.append(item())
            kind, val = self.token()
            if val == "]":
                return out
            if val != ",":
                raise ValueError(f"expected ',' or ']' before {self.pos}")

    def pair(self) -> tuple[PlutusData, PlutusData]:
        self.expect("(")
        k = self.data()
        self.expect(",")
        v = self.data()
        self.expect(")")
        return k, v

    def data(self) -> PlutusData:
        kind, val = self.token()
        if kind == "punct" and val == "(":
            d = self.data()
            self.expect(")")
            return d
        if kind != "con":
            raise ValueError(f"expected a Data constructor before {self.pos}, got {val!r}")
        if val == "Constr":
            tag = self.integer()
            return PlutusConstr(tag, self.items(self.data))
        if val == "Map":
            return PlutusMap(tuple(self.items(self.pair)))
        if val == "List":
            return PlutusList(self.items(self.data))
        if val == "I":
            return PlutusInteger(self.integer())
        kind, _ = self.token()
        if kind != "str":
            raise ValueError(f"expected a string literal after B at {self.pos}")
        b, self.pos = parse_haskell_string(self.src, self.pos)
        return PlutusByteString(b)


def parse_haskell_data(src: str, pos: int = 0) -> tuple[PlutusData, int]:
    """Parse one Haskell ``Data`` expression at ``src[pos:]``; return it and the end offset."""
    p = _Parser(src, pos)
    d = p.data()
    return d, p.pos


@dataclass(frozen=True)
class DataStabilityVector:
    """One ``testData`` entry: two Haskell encodings of the same ``Data``."""

    name: str
    cbor_old: bytes
    cbor_new: bytes
    expected: PlutusData


def data_stability_vectors(path: Path) -> list[DataStabilityVector]:
    """Every ``(name, hex1, hex2, Data)`` tuple of ``testData`` in ``DataStability.hs``."""
    src = path.read_text()
    start = src.index("testData =")
    pos = src.index("[", start) + 1
    out: list[DataStabilityVector] = []
    while True:
        m = re.compile(r"\s*(\]|,?\s*\()").match(src, pos)
        if not m or m.group(1) == "]":
            return out
        pos = m.end()
        fields: list[str] = []
        for _ in range(3):
            pos = src.index('"', pos)
            raw, pos = parse_haskell_string(src, pos)
            fields.append(raw.decode("latin-1"))
            pos = src.index(",", pos) + 1
        expected, pos = parse_haskell_data(src, pos)
        pos = src.index(")", pos) + 1
        out.append(
            DataStabilityVector(
                name=fields[0],
                cbor_old=bytes.fromhex(fields[1]),
                cbor_new=bytes.fromhex(fields[2]),
                expected=expected,
            )
        )


def haskell_data_binding(path: Path, name: str) -> PlutusData:
    """The ``Data`` inside ``name = Data (<expr>)`` (or ``name = <expr>``) in a Haskell file.

    Also finds a ``where``-bound definition such as ``redeemerData = Data (...)``.
    """
    src = path.read_text()
    m = re.search(rf"^\s*{re.escape(name)}\s*=\s*(?:Data\s*)?", src, re.M)
    if not m:
        raise ValueError(f"{name} not found in {path.name}")
    d, _ = parse_haskell_data(src, m.end())
    return d
