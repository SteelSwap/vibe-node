"""The JSON decoders the genesis files share: hashes, key hashes, ``ListMap``, ``Map``, injection data.

These are the aeson instances the four ``FromJSON`` genesis instances are
built from, written once so the Shelley, Alonzo and Conway genesis decoders
(``vibe.cardano.ledger.eras.{shelley,alonzo,conway}.genesis``) report exactly
the errors Haskell reports, at the same JSON path:

* ``Hash h a`` (cardano-crypto-class ``Cardano.Crypto.Hash.Class``,
  vendor/cardano-base/cardano-crypto-class/src/Cardano/Crypto/Hash/Class.hs:324-350):
  ``withText "hash"`` then ``parseHash``: base16 (``Base16.decode``: even
  length, ``0-9a-fA-F`` only) and the algorithm's size.
* ``ListMap k v`` (cardano-data ``Data.ListMap``,
  vendor/cardano-ledger/libs/cardano-data/src/Data/ListMap.hs:109-125): an
  object read through aeson's ``KeyMap`` (so in key order), each key through
  ``FromJSONKeyTextParser`` and each value through ``parseJSON``, **without**
  a ``Key`` on the error path.
* ``Map k v`` (aeson's own instance): the same pairs in key order, but both the
  key and the value parser run under ``<?> Key k``.
* ``InjectionData k v``'s parser (the type is in ``vibe.cardano.ledger.eras.shelley.genesis``;
  ``Cardano.Ledger.Shelley.Genesis``,
  vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs:795-848).

Plan module m7.3.7 (rework plan §2.3 #10) writes these; m7.4.18 owns the
genesis types afterwards.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.eras.shelley.genesis import (
    EmbeddedInjection,
    InjectionData,
    InjectionFromFile,
    NoInjection,
)

__all__ = [
    "base16_decode",
    "parse_hash",
    "parse_hash_key",
    "parse_injection_data",
    "parse_list_map",
    "parse_map",
    "parse_word",
]

_HEX = re.compile(r"(?:[0-9a-fA-F]{2})*")
_HEX_BYTES = frozenset(b"0123456789abcdefABCDEF")


def base16_decode(text: str) -> bytes:
    """``B16.decode (Text.encodeUtf8 text)`` (base16-bytestring 1.0.2.0).

    The ``Left`` texts, measured with GHC on the 11.2.4 dependency set
    (tests/conformance/vectors/node/genesis/payloads.json): an odd number of
    UTF-8 *bytes* is ``"invalid bytestring size"`` whatever the characters,
    checked first; otherwise the first byte that is not a hex digit (either
    case) is ``"invalid character at offset: <byte offset>"``.

    Raises:
        JsonParseError: with that text.
    """
    raw = text.encode("utf-8")
    if len(raw) % 2:
        raise a.JsonParseError("invalid bytestring size")
    for i, b in enumerate(raw):
        if b not in _HEX_BYTES:
            raise a.JsonParseError(f"invalid character at offset: {i}")
    return bytes.fromhex(raw.decode("ascii"))


def parse_hash_key(size: int) -> Callable[[str], bytes]:
    """``parseHash`` on a text (``FromJSONKeyTextParser parseHash``): hex of ``size`` bytes.

    Haskell: ``parseHash`` (Hash/Class.hs:340-350): ``Base16.decode`` failing is
    ``"Hashes are expected in hex encoding"``; a decoded length other than the
    algorithm's is ``"Hash is the wrong length"``.
    """

    def parse(text: str) -> bytes:
        if not _HEX.fullmatch(text):
            raise a.JsonParseError("Hashes are expected in hex encoding")
        raw = bytes.fromhex(text)
        if len(raw) != size:
            raise a.JsonParseError("Hash is the wrong length")
        return raw

    return parse


def parse_hash(size: int) -> Callable[[object], bytes]:
    """``parseJSON :: Hash h a`` = ``withText "hash" parseHash`` (Hash/Class.hs:331-332)."""
    key = parse_hash_key(size)

    def parse(v: object) -> bytes:
        if not isinstance(v, str):
            raise a.JsonParseError(
                f"parsing hash failed, expected String, but encountered {a._kind(v)}"
            )
        return key(v)

    return parse


def parse_list_map[K, V](
    parse_key: Callable[[str], K], parse_value: Callable[[object], V]
) -> Callable[[object], tuple[tuple[K, V], ...]]:
    """``parseJSON :: ListMap k v`` (Data/ListMap.hs:109-125).

    ``withObject "ListMap"``, then ``KM.toList`` (keys ascending), each key
    parsed before its value; neither adds to the error path.
    """

    def parse(v: object) -> tuple[tuple[K, V], ...]:
        o = a.with_object("ListMap", v)
        return tuple((parse_key(k), parse_value(o[k])) for k in sorted(o))

    return parse


def parse_map[K, V](
    parse_key: Callable[[str], K], parse_value: Callable[[object], V]
) -> Callable[[object], dict[K, V]]:
    """Aeson's ``parseJSON :: Map k v`` with a ``FromJSONKeyTextParser`` key.

    ``withObject "Map"``; for each key in ascending order, the key parser then
    the value parser, both under ``<?> Key k``.
    """

    def parse(v: object) -> dict[K, V]:
        o = a.with_object("Map", v)
        out: dict[K, V] = {}
        for k in sorted(o):
            key = a.under_key(k, k, parse_key)
            out[key] = a.under_key(k, o[k], parse_value)
        return out

    return parse


# ---------------------------------------------------------------------------
# InjectionData
# ---------------------------------------------------------------------------


def _fs_path_segments(v: object) -> tuple[str, ...]:
    """``parseJSON :: [Text]`` for the ``file`` segments."""
    items = a.with_array("[a]", v)
    out = []
    for i, x in enumerate(items):
        if not isinstance(x, str):
            raise a.JsonParseError(
                f"parsing Text failed, expected String, but encountered {a._kind(x)}", (i,)
            )
        out.append(x)
    return tuple(out)


def parse_injection_data[K, V](
    parse_key: Callable[[str], K], parse_value: Callable[[object], V]
) -> Callable[[object], InjectionData]:
    """``parseJSON :: InjectionData k v`` (Genesis.hs:833-848).

    ``file`` and ``data`` are both ``.:?``; ``file`` alone needs ``hash``
    (``hashFromTextAsHex``, else ``"Invalid hash format: " <> show hashText``);
    both together fail.
    """
    data_parser = parse_list_map(parse_key, parse_value)

    def parse(v: object) -> InjectionData:
        o = a.with_object("InjectionData", v)
        m_file = a.field_maybe(o, "file", _fs_path_segments)
        m_data = a.field_maybe(o, "data", data_parser)
        if m_file is not None and m_data is None:
            text = a.field(o, "hash", _text)
            h = _hash_from_text_as_hex(text, 32)
            if h is None:
                raise a.JsonParseError(f"Invalid hash format: {a.show_text(text)}")
            return InjectionFromFile(m_file, h)
        if m_file is None and m_data is not None:
            return EmbeddedInjection(m_data)
        if m_file is None and m_data is None:
            return NoInjection()
        raise a.JsonParseError('InjectionData: cannot specify both "file" and "data" fields')

    return parse


def _text(v: object) -> str:
    """``parseJSON :: Text``."""
    if not isinstance(v, str):
        raise a.JsonParseError(
            f"parsing Text failed, expected String, but encountered {a._kind(v)}"
        )
    return v


def _hash_from_text_as_hex(text: str, size: int) -> bytes | None:
    """``hashFromTextAsHex``: ``Nothing`` for bad hex or a wrong size (Hash/Class.hs)."""
    if not _HEX.fullmatch(text):
        return None
    raw = bytes.fromhex(text)
    return raw if len(raw) == size else None


def parse_word(bits: int) -> Callable[[object], int]:
    """``parseJSON :: WordN`` (``parseBoundedIntegral``)."""

    def parse(v: object) -> int:
        return a.parse_bounded_integral(v, 0, 2**bits - 1, f"Word{bits}")

    return parse
