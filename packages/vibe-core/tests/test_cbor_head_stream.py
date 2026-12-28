"""CborHeadStream: a message ends where its decoder stops, not where a CBOR item ends.

Haskell's driver runs the codec's ``cborg`` decoder over a token stream and
ends the message where the decoder returns: ``DecodeDone x trailing``, the
bytes after it being the start of the next message
(``Ouroboros.Network.Driver.Limits.runDecoderWithLimit``,
vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/Driver/Limits.hs:325-328,
fed by typed-protocols' ``mkCodecCborLazyBS``). A decoder that ignores the
declared array lengths, as ``codecPeerSharing.decodeMsg`` does
(ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/PeerSharing/Codec.hs:62-70:
``_ <- decodeListLen``, ``decodeWord``, then ``CBOR.decode`` at ``Word8`` for
``MsgShareRequest``), therefore reads past or stops short of the item.

The checks here are written with the ``cborg`` primitives of
:mod:`vibe.core.protocols.cbor_prefix`, so they are that decoder in
head-by-head form. The expectations follow from it token by token:

* ``81 00 05`` is ``MsgShareRequest 5``: three tokens, though the array has one
  element;
* ``83 00 05 81 02``: ``MsgShareRequest 5`` ends after three bytes and
  ``81 02`` (``MsgDone``) is the trailing input.

The 2-split and 3-split tests are the ``splits2``/``splits3`` properties of the
peer-sharing codec (ouroboros-network
protocols/tests-lib/Ouroboros/Network/Protocol/PeerSharing/Test.hs:59-60, 177-185):
the end does not depend on where the chunks are cut.
"""

from __future__ import annotations

from collections.abc import Generator

import pytest

from vibe.core.protocols.cbor_framing import CborFramingError, CborHead, CborHeadStream
from vibe.core.protocols.cbor_prefix import (
    PrefixDecodeFailure,
    decode_list_len,
    decode_list_len_indef,
    decode_sequence_len_indef,
    decode_word,
    decode_word8,
    fail,
    is_break,
)


def share_request_or_done() -> Generator[None, CborHead]:
    """``codecPeerSharing.decodeMsg SingIdle`` (PeerSharing/Codec.hs:62-73)."""
    decode_list_len((yield))
    key = decode_word((yield))
    if key == 0:
        decode_word8((yield))  # Serialise Word8 (PeerSharing/Type.hs:29-31)
        return
    if key == 2:
        return
    fail(f"codecPeerSharing.StIdle: unexpected key: {key}")


def words_until_break() -> Generator[None, CborHead]:
    """``decodeListLenIndef`` then ``decodeSequenceLenIndef decodeWord``."""
    decode_list_len_indef((yield))

    def word(head: CborHead) -> Generator[None, CborHead]:
        decode_word(head)
        return
        yield  # pragma: no cover - makes this a generator

    yield from decode_sequence_len_indef((yield), word)


class Recorder:
    """A check that records every head it is sent, then defers to ``inner``."""

    def __init__(self, inner: Generator[None, CborHead]) -> None:
        self.heads: list[CborHead] = []
        self.inner = inner

    def run(self) -> Generator[None, CborHead]:
        next(self.inner)
        while True:
            head = yield
            self.heads.append(head)
            try:
                self.inner.send(head)
            except StopIteration:
                return


def end_of(data: bytes, check: Generator[None, CborHead], start: int = 0) -> int | None:
    return CborHeadStream(start, check).scan(data)


# ---------------------------------------------------------------------------
# The message ends at the decoder's last token.
# ---------------------------------------------------------------------------


def test_ends_past_the_declared_item() -> None:
    """``81 00 05``: decodeListLen 1, decodeWord 0, decodeWord8 5: three bytes."""
    assert end_of(bytes.fromhex("810005"), share_request_or_done()) == 3


def test_ends_before_the_declared_item() -> None:
    """``83 00 05 81 02``: the request ends at 3; ``81 02`` is trailing input."""
    data = bytes.fromhex("8300058102")
    assert end_of(data, share_request_or_done()) == 3
    assert end_of(data, share_request_or_done(), start=3) == 5


def test_done_is_two_tokens_whatever_the_length() -> None:
    """``80 02`` is ``MsgDone``: decodeListLen 0, decodeWord 2."""
    assert end_of(bytes.fromhex("8002"), share_request_or_done()) == 2
    assert end_of(bytes.fromhex("820200"), share_request_or_done()) == 2


def test_partial_input_is_none_and_resumes() -> None:
    """``DecodePartial`` until the last token arrives (Limits.hs:316-323)."""
    rec = Recorder(share_request_or_done())
    stream = CborHeadStream(0, rec.run())
    buf = bytearray()
    for b in bytes.fromhex("8100"):
        buf.append(b)
        assert stream.scan(buf) is None
    buf += b"\x19"  # the head of a two-byte argument, still incomplete
    assert stream.scan(buf) is None
    buf += b"\x00"
    assert stream.scan(buf) is None
    buf += b"\x05"
    assert stream.scan(buf) == 5
    # Each head went to the check once, in order, though scan ran five times.
    assert rec.heads == [(4, 1, 1), (0, 0, 0), (0, 25, 5)]


def test_rejected_head_fails_at_once() -> None:
    """The decoder fails on the first wrong token: ``82 04`` needs nothing more."""
    with pytest.raises(PrefixDecodeFailure):
        end_of(bytes.fromhex("8204"), share_request_or_done())
    with pytest.raises(PrefixDecodeFailure):  # decodeWord8 of 256
        end_of(bytes.fromhex("8200190100"), share_request_or_done())


@pytest.mark.parametrize("ai", [28, 29, 30])
def test_reserved_additional_information_is_an_error(ai: int) -> None:
    with pytest.raises(CborFramingError):
        end_of(bytes([0x80 | 0, ai]), share_request_or_done())


@pytest.mark.parametrize("ib", [0x1F, 0x3F, 0xDF])
def test_indefinite_length_on_an_integer_or_tag_is_an_error(ib: int) -> None:
    """Not well-formed (RFC 8949 Appendix F.1); cborg's token reader fails too."""
    with pytest.raises(CborFramingError):
        end_of(bytes([0x82, ib]), share_request_or_done())


def test_check_is_required() -> None:
    with pytest.raises(TypeError):
        CborHeadStream(0, None)  # type: ignore[arg-type]


def test_indefinite_sequence_ends_at_its_break() -> None:
    """``decodeSequenceLenIndef`` stops at the break; what follows is trailing."""
    data = bytes.fromhex("9f000102ff8102")
    assert end_of(data, words_until_break()) == 5


def test_break_and_indefinite_heads_go_to_the_check() -> None:
    rec = Recorder(words_until_break())
    assert CborHeadStream(0, rec.run()).scan(bytes.fromhex("9f00ff")) == 3
    assert rec.heads == [(4, 31, -1), (0, 0, 0), (7, 31, -1)]
    assert is_break(rec.heads[-1])


# ---------------------------------------------------------------------------
# String payloads: skipped by length, never sent to the check.
# ---------------------------------------------------------------------------


def bytes_then_word() -> Generator[None, CborHead]:
    decode_list_len((yield))
    head = yield
    if head[0] != 2:
        fail(f"expected bytes, got {head}")
    decode_word((yield))


def bytes_last() -> Generator[None, CborHead]:
    decode_list_len((yield))
    head = yield
    if head[0] != 2:
        fail(f"expected bytes, got {head}")


def test_string_payload_is_skipped_before_the_next_head() -> None:
    rec = Recorder(bytes_then_word())
    stream = CborHeadStream(0, rec.run())
    data = bytes.fromhex("8243aabb0007")  # the payload aabb00 holds a 0x00 "head"
    assert stream.scan(data[:3]) is None
    assert stream.scan(data[:5]) is None
    assert stream.scan(data) == 6
    assert rec.heads == [(4, 2, 2), (2, 3, 3), (0, 7, 7)]


def test_a_check_that_ends_on_a_string_head_ends_past_its_payload() -> None:
    stream = CborHeadStream(0, bytes_last())
    data = bytes.fromhex("8143aabbcc8102")
    assert stream.scan(data[:4]) is None
    assert stream.scan(data[:5]) == 5
    assert stream.scan(data) == 5


# ---------------------------------------------------------------------------
# splits2 / splits3 (PeerSharing/Test.hs:59-60, 177-185)
# ---------------------------------------------------------------------------

SPLIT_INPUTS = ["810005", "820018ff", "8102", "8002", "8300058102", "9f0001181819ffffff"]


def _scan_in_pieces(data: bytes, cuts: list[int], check: Generator[None, CborHead]) -> int | None:
    stream = CborHeadStream(0, check)
    end = None
    for cut in [*cuts, len(data)]:
        end = stream.scan(data[:cut])
        if end is not None:
            return end
    return end


@pytest.mark.parametrize("hex_", SPLIT_INPUTS)
def test_splits2_and_splits3_give_the_same_end(hex_: str) -> None:
    data = bytes.fromhex(hex_)
    make = words_until_break if data[0] == 0x9F else share_request_or_done
    whole = end_of(data, make())
    assert whole is not None
    for i in range(len(data) + 1):
        assert _scan_in_pieces(data, [i], make()) == whole
        for j in range(i, len(data) + 1):
            assert _scan_in_pieces(data, [i, j], make()) == whole
