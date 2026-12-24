"""Folding genesis injection data: ``foldInjectionData`` and ``resolveInjectionSource``.

Haskell: ``Cardano.Ledger.Shelley.Genesis.foldInjectionData`` and
``hGetSomeStream``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs:871-937),
``InjectionError`` (:850-869), and
``Cardano.Ledger.Shelley.Transition.resolveInjectionSource``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs:494-517).

An ``EmbeddedInjection`` is folded in key order, as ``F.foldl'`` over
``ListMap.toList``. An ``InjectionFromFile`` is streamed: the file is read in
64 KiB ``hGetSome`` chunks, every chunk is hashed (Blake2b-256), and the
top-level object's items are parsed one at a time, so the whole file is never
held. The hash is compared after the fold, so a parse error in a file whose
hash is also wrong reports the parse error, as in Haskell.

Haskell parses the items with json-stream's ``objectItems value``; here the
same items come from an incremental reader over :class:`json.JSONDecoder`
configured like :func:`vibe.cardano.ledger.core._aeson.loads`. The texts of
json-stream's ``ParseFailed`` (malformed JSON) are not reproduced (gap
"Genesis files: injection file parse errors are not json-stream's",
docs/specs/gap-analysis.md); the key and value errors are aeson's.
"""

from __future__ import annotations

import codecs
import hashlib
import json
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.eras.shelley.genesis import (
    EmbeddedInjection,
    InjectionData,
    InjectionFromFile,
    NoInjection,
)

__all__ = [
    "InjectionConflictingSources",
    "InjectionError",
    "InjectionHashMismatch",
    "InjectionNotAllowedOnMainnet",
    "InjectionParseError",
    "fold_injection_data",
    "resolve_injection_source",
]

_CHUNK = 65_536  # hGetSomeStream: hGetSome fs handle 65_536


class InjectionError(Exception):
    """``data InjectionError`` (Genesis.hs:850-855); ``str`` is ``displayException`` (:857-869)."""


class InjectionHashMismatch(InjectionError):
    """``InjectionHashMismatch !FsPath !Text !Text``."""

    def __init__(self, fp: tuple[str, ...], expected: str, actual: str) -> None:
        self.fp, self.expected, self.actual = fp, expected, actual
        super().__init__(
            f"Hash mismatch for injection file {_show_fs_path(fp)}: expected {expected}, got {actual}"
        )


class InjectionParseError(InjectionError):
    """``InjectionParseError !FsPath !String``."""

    def __init__(self, fp: tuple[str, ...], err: str) -> None:
        self.fp, self.err = fp, err
        super().__init__(f"Parse error in injection file {_show_fs_path(fp)}: {err}")


class InjectionNotAllowedOnMainnet(InjectionError):
    """``InjectionNotAllowedOnMainnet``."""

    def __init__(self) -> None:
        super().__init__("Injection of initial data is not allowed on Mainnet")


class InjectionConflictingSources(InjectionError):
    """``InjectionConflictingSources !String``."""

    def __init__(self, msg: str) -> None:
        self.msg = msg
        super().__init__(f"Conflicting injection sources: {msg}")


def _show_fs_path(fp: tuple[str, ...]) -> str:
    """``show :: FsPath`` (fs-api 0.4.0.0: ``show = intercalate "/" . map unpack``).

    The ``Show`` instance is hand-written, so the path is not quoted (measured:
    ``Hash mismatch for injection file funds.json: ...``, injection.json).
    """
    return "/".join(fp)


def resolve_injection_source(
    name: str,
    extra_config: object | None,
    get_extra: Callable[[Any], InjectionData],
    legacy: tuple[tuple[Any, Any], ...],
) -> InjectionData:
    """``resolveInjectionSource`` (Transition.hs:497-517).

    No ``extraConfig``, or an ``extraConfig`` without this source: the legacy
    field, embedded. Otherwise the ``extraConfig`` source, unless the legacy
    field is also non-empty (``InjectionConflictingSources``).
    """
    if extra_config is None:
        return EmbeddedInjection(legacy)
    source = get_extra(extra_config)
    if isinstance(source, NoInjection):
        return EmbeddedInjection(legacy)
    if not legacy:
        return source
    raise InjectionConflictingSources(
        f"Both legacy and 'extraConfig.{name}' are specified. Please use only one source."
    )


def fold_injection_data[K, V, Acc](
    has_fs: Any,
    source: InjectionData,
    parse_key: Callable[[str], K],
    parse_value: Callable[[object], V],
    f: Callable[[Acc, tuple[K, V]], Acc],
    acc0: Acc,
) -> Acc:
    """``foldInjectionData`` (Genesis.hs:874-937).

    ``parse_key``/``parse_value`` are the ``FromJSONKey k``/``FromJSON v``
    instances, used only for a file source (an embedded source was typed when
    the genesis was decoded). ``has_fs`` is the ``HasFS`` the genesis file's
    directory is mounted on (``shelleyGenesisFS``, cardano-node
    Protocol/Cardano.hs:157-159).
    """
    if isinstance(source, NoInjection):
        return acc0
    if isinstance(source, EmbeddedInjection):
        acc = acc0
        for kv in source.data:
            acc = f(acc, kv)
        return acc
    if not isinstance(source, InjectionFromFile):
        raise TypeError(f"not an InjectionData: {source!r}")
    from vibe.cardano.storage.fs.api import ReadMode, fs_path_from_list, with_file

    fp = source.file
    ctx = hashlib.blake2b(digest_size=32)
    with with_file(has_fs, fs_path_from_list(fp), ReadMode()) as h:

        def chunks() -> Iterator[bytes]:
            while True:
                chunk = has_fs.h_get_some(h, _CHUNK)
                if not chunk:
                    return
                ctx.update(chunk)
                yield chunk

        acc = acc0
        for text_key, value in _object_items(chunks(), fp):
            try:
                k = parse_key(text_key)
            except a.JsonParseError as e:
                # fromJSONKeyText = parseEither p: aeson's formatted error.
                raise InjectionParseError(
                    fp, f"Failed to parse key from text: {text_key}: {a.format_error(e)}"
                ) from None
            try:
                v = parse_value(value)
            except a.JsonParseError as e:
                # fromJSON: the message alone (aeson ``parse`` drops the path).
                raise InjectionParseError(
                    fp, f"Failed to parse value for key {text_key}: {e.message}"
                ) from None
            acc = f(acc, (k, v))
    actual = ctx.digest()
    if actual != source.hash:
        raise InjectionHashMismatch(fp, source.hash.hex(), actual.hex())
    return acc


_DECODER = json.JSONDecoder(
    parse_float=Decimal,
    parse_int=int,
    parse_constant=a._reject_constant,
    object_pairs_hook=a.first_key_wins,
)
_WS = " \t\n\r"
# json-stream's text for a key or string that is not UTF-8 (measured, injection.json).
_BAD_UTF8 = (
    "JSON parse error: Cannot decode input: "
    "Data.Text.Internal.Encoding.decodeUtf8: Invalid UTF-8 stream"
)


def _object_items(chunks: Iterator[bytes], fp: tuple[str, ...]) -> Iterator[tuple[str, Any]]:
    """The ``(key, value)`` items of a JSON object read from ``chunks``, one at a time.

    The buffer holds at most one item plus a chunk. A value that ends exactly
    at the end of the buffer is re-read once more data arrives (a number could
    continue in the next chunk).
    """
    utf8 = codecs.getincrementaldecoder("utf-8")()
    buf = ""
    pos = 0
    eof = False

    def more() -> bool:
        nonlocal buf, pos, eof
        if eof:
            return False
        chunk = next(chunks, None)
        if chunk is None:
            eof = True
            try:
                tail = utf8.decode(b"", final=True)
            except UnicodeDecodeError:
                raise InjectionParseError(fp, _BAD_UTF8) from None
            buf = buf[pos:] + tail
            pos = 0
            return bool(tail)
        try:
            text = utf8.decode(chunk)
        except UnicodeDecodeError:
            raise InjectionParseError(fp, _BAD_UTF8) from None
        buf = buf[pos:] + text
        pos = 0
        return True

    def skip_ws() -> None:
        nonlocal pos
        while True:
            while pos < len(buf) and buf[pos] in _WS:
                pos += 1
            if pos < len(buf) or not more():
                return

    def expect(ch: str) -> bool:
        nonlocal pos
        skip_ws()
        if pos < len(buf) and buf[pos] == ch:
            pos += 1
            return True
        return False

    def fail(what: str) -> InjectionParseError:
        return InjectionParseError(fp, f"JSON parse error: {what}")

    def value() -> Any:
        nonlocal pos
        skip_ws()
        while True:
            try:
                v, end = _DECODER.raw_decode(buf, pos)
            except json.JSONDecodeError as e:
                if more():
                    continue
                raise fail(e.msg) from None
            if end == len(buf) and more():
                continue  # the value may continue in the next chunk
            pos = end
            return v

    skip_ws()
    if pos < len(buf) and buf[pos] in '["':
        # json-stream's ``objectItems`` on an array or a string yields no items and
        # stops there, without reading the rest (measured: ``[]``, ``[1,}``,
        # ``"x"`` and ``"{}" {...}`` all fold to the initial accumulator,
        # injection.json).
        return
    if not expect("{"):
        raise fail("expected an object")
    if expect("}"):
        return
    while True:
        skip_ws()
        if pos >= len(buf) or buf[pos] != '"':
            raise fail("expected an object key")
        key = value()
        if not expect(":"):
            raise fail("expected ':'")
        yield key, value()
        if expect(","):
            continue
        if expect("}"):
            return
        raise fail("expected ',' or '}'")
