"""Token decoders for message prefix checks: ``cborg``'s ``Decoder`` primitives.

Haskell's driver feeds each chunk to the codec's incremental ``cborg``
decoder (``Ouroboros.Network.Driver.Limits.runDecoderWithLimit``,
vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/Driver/Limits.hs:281-331).
The decoder runs as far as the bytes go and fails (``DecodeFail``, thrown as
``DecoderFailure``) on the first token that is wrong for the message, even if
the item is far from complete. A peer that sends ``[5, ...`` where only
keys 0, 4 and 7 are allowed is disconnected at once, not when the item ends.

A *prefix check* reproduces this. It is a generator that
:class:`~vibe.core.protocols.cbor_framing.CborItemScanner` sends every item
head (:data:`~vibe.core.protocols.cbor_framing.CborHead`) as soon as the head
has arrived; it raises :class:`PrefixDecodeFailure` where the Haskell decoder
would ``fail``. It is written with the functions below, each the counterpart
of one ``Codec.CBOR.Decoding`` primitive. A primitive that reads one token
takes that token's head and returns the value. A primitive that reads more
is a generator that takes the first head and is used with ``yield from``.
Parts of a message that a Haskell codec decodes with a decoder from another
layer (a header, a block, a transaction) are passed over with :func:`skip`,
and are checked by the full decode once the item is complete.

``cborg`` accepts the non-canonical (wider than needed) encodings of an
argument in every primitive used here; only ``decodeWord16`` and
``decodeWord32`` check that the value fits.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from typing import NoReturn

from vibe.core.protocols.cbor_framing import CborFramingError, CborHead

__all__ = [
    "PrefixDecodeFailure",
    "decode_bool",
    "decode_list_len",
    "decode_list_len_indef",
    "decode_list_len_of",
    "decode_list_len_or_indef",
    "decode_sequence_len_indef",
    "decode_sequence_len_n",
    "decode_word",
    "decode_word16",
    "decode_word32",
    "fail",
    "is_break",
    "skip",
]

_UINT = 0
_ARRAY = 4
_SIMPLE = 7
_INDEF = -1

#: A decoder of one value that starts at the given head (``yield from``).
ItemDecoder = Callable[[CborHead], Generator[None, CborHead, object]]


class PrefixDecodeFailure(CborFramingError):
    """The decoder ``fail``-ed on a head: the bytes cannot be the message.

    Haskell: ``DecodeFail`` from the codec's ``Decoder`` (``fail`` in each
    ``Codec.hs`` decode, or a ``cborg`` primitive meeting the wrong token).
    The driver throws it as ``DecoderFailure`` (Driver/Limits.hs:139).
    """


def fail(message: str) -> NoReturn:
    """``fail`` in a ``Decoder``."""
    raise PrefixDecodeFailure(message)


def is_break(head: CborHead) -> bool:
    """The head is a break (``0xff``), as ``decodeBreakOr`` tests."""
    return head[0] == _SIMPLE and head[2] == _INDEF


def decode_list_len(head: CborHead) -> int:
    """``decodeListLen``: a definite-length array head; returns its length."""
    if head[0] != _ARRAY or head[2] == _INDEF:
        fail(f"expected list len, got head {head}")
    return head[2]


def decode_list_len_of(head: CborHead, n: int) -> None:
    """``decodeListLenOf n``: a definite-length array head of length ``n``."""
    got = decode_list_len(head)
    if got != n:
        fail(f"expected list of length {n}, got {got}")


def decode_list_len_indef(head: CborHead) -> None:
    """``decodeListLenIndef``: an indefinite-length array head (``0x9f``)."""
    if head[0] != _ARRAY or head[2] != _INDEF:
        fail(f"expected indefinite list, got head {head}")


def decode_list_len_or_indef(head: CborHead) -> int | None:
    """``decodeListLenOrIndef``: an array head; its length, or ``None`` if indefinite."""
    if head[0] != _ARRAY:
        fail(f"expected list len or indef, got head {head}")
    return None if head[2] == _INDEF else head[2]


def decode_word(head: CborHead) -> int:
    """``decodeWord`` (and ``decodeWord64``): an unsigned integer."""
    if head[0] != _UINT:
        fail(f"expected word, got head {head}")
    return head[2]


def decode_word16(head: CborHead) -> int:
    """``decodeWord16``: an unsigned integer that fits in 16 bits."""
    w = decode_word(head)
    if w > 0xFFFF:
        fail(f"expected word16, got {w}")
    return w


def decode_word32(head: CborHead) -> int:
    """``decodeWord32``: an unsigned integer that fits in 32 bits."""
    w = decode_word(head)
    if w > 0xFFFF_FFFF:
        fail(f"expected word32, got {w}")
    return w


def decode_bool(head: CborHead) -> bool:
    """``decodeBool``: ``false`` (``0xf4``) or ``true`` (``0xf5``) only."""
    if head[0] != _SIMPLE or head[1] not in (20, 21):
        fail(f"expected bool, got head {head}")
    return head[1] == 21


def skip(head: CborHead) -> Generator[None, CborHead]:
    """Pass over one whole data item that starts at ``head``, checking nothing.

    For the parts a codec decodes with another layer's decoder. Counts nested
    items as the scanner does: definite arrays, maps and tags, indefinite
    containers and strings closed by a break.
    """
    pending: list[int] = []  # items still to come per open container; -1 = until break
    _open(pending, head)
    while pending:
        head = yield
        if is_break(head):
            pending.pop()
        else:
            if pending[-1] > 0:
                pending[-1] -= 1
            _open(pending, head)
        while pending and pending[-1] == 0:
            pending.pop()


def _open(pending: list[int], head: CborHead) -> None:
    major, _ai, arg = head
    if arg == _INDEF:
        if 2 <= major <= 5:
            pending.append(_INDEF)
    elif major == _ARRAY and arg:
        pending.append(arg)
    elif major == 5 and arg:
        pending.append(2 * arg)
    elif major == 6:
        pending.append(1)


def decode_sequence_len_indef(head: CborHead, item: ItemDecoder) -> Generator[None, CborHead, int]:
    """``decodeSequenceLenIndef``: items until a break; returns how many.

    ``head`` is the head after the ``decodeListLenIndef``. Each element is
    tested with ``decodeBreakOr`` first, as ``cborg`` does.
    """
    n = 0
    while not is_break(head):
        yield from item(head)
        n += 1
        head = yield
    return n


def decode_sequence_len_n(n: int, item: ItemDecoder) -> Generator[None, CborHead]:
    """``decodeSequenceLenN n``: exactly ``n`` items."""
    for _ in range(n):
        yield from item((yield))
