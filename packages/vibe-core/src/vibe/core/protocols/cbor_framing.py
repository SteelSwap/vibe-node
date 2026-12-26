"""Structural CBOR item-boundary scanner for mini-protocol message framing.

Every Ouroboros mini-protocol message is exactly one CBOR data item. The
Haskell driver finds where a message ends by running the protocol's
incremental ``cborg`` decoder over the incoming chunks
(``Ouroboros.Network.Driver.Limits.runDecoderWithLimit``,
vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/Driver/Limits.hs:281-331):
the decoder returns ``DecodePartial`` until it has the whole item, then
``DecodeDone`` with the trailing bytes, or ``DecodeFail``.

This module answers the framing half of that question without decoding any
values: :class:`CborItemScanner` walks item heads (RFC 8949 section 3) and
skips string payloads by length, so finding the end of a 2.5 MB block costs a
few hundred head reads, not a decode. It is resumable: fed a growing buffer it
continues from where it stopped, so a message that arrives in many SDUs is
scanned once, O(n) in its length. (The runner it replaces re-decoded the whole
buffer after every SDU and gave up after 50 SDUs.)

The scanner rejects only what makes the item boundary undefined, which is what
RFC 8949 Appendix F calls not well-formed: reserved additional information
28-30, indefinite length on major types 0, 1 and 6, a break outside an
indefinite container, an indefinite map with an odd number of items, and an
indefinite string chunk that is not a definite string of the same major type.
``cborg``'s token reader fails on all of these too. Everything else (simple
values, canonical form, the message's own schema) is left to the protocol
codec, as in Haskell, where the codec's decoder runs on the same bytes.

Haskell's decoder also fails *as soon as* a token is wrong for the message,
without waiting for the item to end (``decodeListLen``, ``decodeWord`` and the
``case (key, len, stok)`` of each ``Codec.hs``). The scanner's optional
``check`` reproduces that: a generator that is sent every item head, in
order and once, as soon as the head's bytes have arrived (before a string's
payload), and that raises :class:`CborFramingError` on the first head the
Haskell decoder would reject. :mod:`vibe.core.protocols.cbor_prefix` has the
token decoders it is written with.

Item framing assumes the decoder ends where the item ends. That holds for every
codec that checks its declared lengths. ``codecPeerSharing`` does not
(``_ <- decodeListLen``), so its messages end where the decoder stops, which can
be before or after the end of the item. :class:`CborHeadStream` frames those:
it walks heads with no item structure and ends the message at the check's last
head.
"""

from __future__ import annotations

from collections.abc import Generator

__all__ = ["CborFramingError", "CborHead", "CborHeadStream", "CborItemScanner", "PrefixCheck"]

#: One item head as the scanner sends it to a check: ``(major type,
#: additional information, argument)``. The argument is ``-1`` for an
#: indefinite-length head and for a break (major 7, additional information 31).
CborHead = tuple[int, int, int]

#: A message check: a generator sent every :data:`CborHead` of one item. It
#: raises :class:`CborFramingError` to reject the message, and returns once it
#: has checked all it can.
PrefixCheck = Generator[None, CborHead]


class CborFramingError(ValueError):
    """The bytes are not a well-formed CBOR item (RFC 8949 Appendix F).

    Haskell counterpart: the ``DecodeFail`` step of the codec's incremental
    decoder (``runDecoderWithLimit`` maps it to ``Left (Just failure)``,
    Limits.hs:330-331), which the driver throws as ``DecoderFailure``.
    """


# Stack entry kinds. An entry is a two-element list [kind, n]:
#   _DEF:  n items still to come in a definite array, map or tag
#   _IARR: indefinite array, n items seen so far
#   _IMAP: indefinite map, n items (keys plus values) seen so far
#   _ISTR: indefinite byte (n = 2) or text (n = 3) string, awaiting chunks
_DEF = 0
_IARR = 1
_IMAP = 2
_ISTR = 3

_BREAK = 0xFF


class CborItemScanner:
    """Finds the end of the first CBOR data item in a growing buffer.

    Call :meth:`scan` with the buffer each time it grows; it returns the
    offset just past the item once the item is complete and ``None`` while it
    is not. State (the offset of the next unread head and the stack of open
    containers) is kept between calls, so each byte is examined once.

    Haskell counterpart: the framing behaviour of ``cborg``'s incremental
    decoder (``Codec.CBOR.Read.deserialiseIncremental``) as driven by
    ``runDecoderWithLimit`` (Limits.hs:281-331): ``None`` is
    ``DecodePartial``, an offset is ``DecodeDone`` (the bytes after it are the
    trailing input), and :class:`CborFramingError` is ``DecodeFail``.

    Args:
        start: Offset of the item's first byte in the buffers passed to
            :meth:`scan`.
        check: A :data:`PrefixCheck` for the item, or ``None``. It is primed
            here and then sent each head once, in order, as soon as the head
            is complete; when it returns, no further heads are sent. This is
            the codec's incremental decoder failing on its first wrong token
            (``DecodeFail`` before ``DecodeDone``).
        primed: ``check`` was already started (it is carried over from an
            earlier item), so it is not primed again.
    """

    __slots__ = ("_pos", "_stack", "_check", "_checked")

    def __init__(
        self, start: int = 0, check: PrefixCheck | None = None, *, primed: bool = False
    ) -> None:
        self._pos = start
        self._stack: list[list[int]] = []
        # Offset of the last head sent to ``check``: a head whose payload is
        # incomplete is parsed again on the next call, but sent only once.
        self._checked = start - 1
        self._check: PrefixCheck | None = None
        if check is not None and primed:
            self._check = check
        elif check is not None:
            try:
                next(check)
            except StopIteration:
                pass
            else:
                self._check = check

    @property
    def check(self) -> PrefixCheck | None:
        """The check, while it still wants heads; ``None`` once it has returned.

        A check still running when :meth:`scan` returns the item's end is a
        decoder that would read past the item (``cborg`` decoders do not stop
        at an array's declared end).
        """
        return self._check

    def scan(self, buf: bytes | bytearray | memoryview) -> int | None:
        """Continue scanning ``buf``; return the end offset of the item or ``None``.

        ``buf`` must start with the same bytes as the previous call's buffer
        (it may only have grown at the end).

        Raises:
            CborFramingError: The bytes are not a well-formed CBOR item.
        """
        pos = self._pos
        stack = self._stack
        n = len(buf)
        while True:
            if pos >= n:
                break
            ib = buf[pos]
            major = ib >> 5
            ai = ib & 0x1F
            # Head length and argument (RFC 8949 section 3).
            if ai < 24:
                arg = ai
                hl = 1
            elif ai < 28:
                k = 1 << (ai - 24)
                if pos + 1 + k > n:
                    break
                arg = int.from_bytes(buf[pos + 1 : pos + 1 + k], "big")
                hl = 1 + k
            elif ai == 31:
                arg = -1
                hl = 1
            else:
                raise CborFramingError(f"reserved additional information {ai} at offset {pos}")

            if self._check is not None and pos > self._checked:
                self._checked = pos
                try:
                    self._check.send((major, ai, arg))
                except StopIteration:
                    self._check = None

            if stack and stack[-1][0] == _ISTR:
                # Inside an indefinite string: definite chunks of the same
                # major type, then a break (RFC 8949 section 3.2.3).
                if ib == _BREAK:
                    stack.pop()
                    pos += 1
                elif major != stack[-1][1] or arg < 0:
                    raise CborFramingError(
                        f"indefinite-length string chunk at offset {pos} is not a "
                        f"definite string of major type {stack[-1][1]}"
                    )
                else:
                    if pos + hl + arg > n:
                        break
                    pos += hl + arg
                    continue
            elif arg < 0:
                if major == 2 or major == 3:
                    stack.append([_ISTR, major])
                    pos += 1
                    continue
                if major == 4:
                    stack.append([_IARR, 0])
                    pos += 1
                    continue
                if major == 5:
                    stack.append([_IMAP, 0])
                    pos += 1
                    continue
                if major == 7:
                    if not stack or stack[-1][0] == _DEF:
                        raise CborFramingError(f"unexpected break at offset {pos}")
                    top = stack.pop()
                    if top[0] == _IMAP and top[1] % 2:
                        raise CborFramingError(
                            f"indefinite-length map closed at offset {pos} after "
                            f"an odd number of items"
                        )
                    pos += 1
                else:
                    raise CborFramingError(
                        f"indefinite length on major type {major} at offset {pos}"
                    )
            elif major == 2 or major == 3:
                if pos + hl + arg > n:
                    break
                pos += hl + arg
            elif major == 4 or major == 5:
                pos += hl
                count = arg if major == 4 else 2 * arg
                if count:
                    stack.append([_DEF, count])
                    continue
            elif major == 6:
                pos += hl
                stack.append([_DEF, 1])
                continue
            else:
                # Major types 0, 1 and 7 (simple values, floats): head only.
                pos += hl

            # One item is complete: count it against the open containers.
            while stack:
                top = stack[-1]
                if top[0] == _DEF:
                    top[1] -= 1
                    if top[1]:
                        break
                    stack.pop()
                else:
                    top[1] += 1
                    break
            else:
                self._pos = pos
                return pos
        self._pos = pos
        return None


class CborHeadStream:
    """Ends a message where its decoder stops: ``cborg``'s view of the input.

    The input is a stream of tokens with no item structure. Each head is parsed
    (RFC 8949 section 3) and sent to ``check`` once, as soon as its bytes have
    arrived. When ``check`` returns, the message ends just past that head, or
    past its payload if it is a definite byte or text string. While ``check``
    still runs, a string payload is skipped before the next head is read. An
    indefinite-length head and a break go to ``check`` like any other head, and
    the check decides what they mean.

    Haskell counterpart: ``runDecoderWithLimit``
    (vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/Driver/Limits.hs:281-331)
    over a decoder built by typed-protocols' ``mkCodecCborLazyBS``: ``None`` is
    ``DecodePartial``, an offset is ``DecodeDone x trailing`` (the bytes after
    it are the trailing input, Limits.hs:325-328), and an exception is
    ``DecodeFail``. A decoder that ignores declared lengths
    (``codecPeerSharing.decodeMsg``,
    ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/PeerSharing/Codec.hs:62-70)
    ends a message wherever its last token is.

    Reserved additional information (28-30) and an indefinite length on major
    types 0, 1 and 6 are not well-formed tokens; ``cborg``'s token reader fails
    on them, so they raise :class:`CborFramingError` before ``check`` sees them.

    Args:
        start: Offset of the message's first byte in the buffers passed to
            :meth:`scan`.
        check: The message's decoder as a :data:`PrefixCheck`. Required: a
            token stream with no decoder has no end. It is primed here.
    """

    __slots__ = ("_pos", "_check", "_end")

    def __init__(self, start: int, check: PrefixCheck) -> None:
        if check is None:
            raise TypeError(
                "CborHeadStream needs a check: the decoder decides where a message ends"
            )
        self._pos = start
        self._end: int | None = None
        self._check: PrefixCheck | None = check
        try:
            next(check)
        except StopIteration:
            # A decoder that reads no token ends at once.
            self._check = None
            self._end = start

    def scan(self, buf: bytes | bytearray | memoryview) -> int | None:
        """Continue scanning ``buf``; return the end offset of the message or ``None``.

        ``buf`` must start with the same bytes as the previous call's buffer
        (it may only have grown at the end).

        Raises:
            CborFramingError: A token is not well-formed, or ``check`` rejected
                a head (:class:`~vibe.core.protocols.cbor_prefix.PrefixDecodeFailure`).
        """
        n = len(buf)
        if self._end is not None:
            return self._end if self._end <= n else None
        check = self._check
        assert check is not None
        pos = self._pos
        while pos < n:
            ib = buf[pos]
            major = ib >> 5
            ai = ib & 0x1F
            if ai < 24:
                arg = ai
                hl = 1
            elif ai < 28:
                k = 1 << (ai - 24)
                if pos + 1 + k > n:
                    break
                arg = int.from_bytes(buf[pos + 1 : pos + 1 + k], "big")
                hl = 1 + k
            elif ai == 31:
                if major in (0, 1, 6):
                    raise CborFramingError(
                        f"indefinite length on major type {major} at offset {pos}"
                    )
                arg = -1
                hl = 1
            else:
                raise CborFramingError(f"reserved additional information {ai} at offset {pos}")
            # A definite string's payload follows its head.
            nxt = pos + hl + (arg if (major == 2 or major == 3) and arg > 0 else 0)
            try:
                check.send((major, ai, arg))
            except StopIteration:
                self._check = None
                self._end = nxt
                self._pos = nxt
                return nxt if nxt <= n else None
            # The head is sent once: the next call resumes past it (and past
            # its payload, which a later call waits for if it is incomplete).
            pos = nxt
        self._pos = pos
        return None
