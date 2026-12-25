"""``MsgFindIntersect`` bytes: the point list is Haskell's ``encodeList``.

ouroboros-network f4bf3dd0,
``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/ChainSync/Codec.hs``:

* ``encode (MsgFindIntersect ps) = encodeListLen 2 <> encodeWord 4 <> encodeList encodePoint ps``
  (Codec.hs:124-125);
* ``encodeList _ [] = encodeListLen 0``; otherwise ``encodeListLenIndef``, the
  points, ``encodeBreak`` (Codec.hs:204-207).

So an empty list is the definite ``0x80`` and any other list is indefinite
(``0x9f ... 0xff``), never a definite ``0x8n``. The point bytes are
``encodePoint`` (``vibe.cardano.network.block.encode_point``, checked against
Haskell in ``test_block_codecs.py``).
"""

from __future__ import annotations

from vibe.cardano.network.block import ORIGIN, Point, encode_point
from vibe.cardano.network.chainsync import decode_client_message, encode_find_intersect
from vibe.cardano.network.chainsync_protocol import ChainSyncCodec, CsMsgFindIntersect

P1 = Point(slot=10, hash=b"\x01" * 32)
P2 = Point(slot=7, hash=b"\x02" * 32)


def test_empty_list_is_definite_zero() -> None:
    assert encode_find_intersect([]) == bytes.fromhex("820480")


def test_one_point_is_indefinite() -> None:
    assert encode_find_intersect([ORIGIN]) == bytes.fromhex("82049f80ff")


def test_points_are_indefinite_in_order() -> None:
    want = b"\x82\x04\x9f" + encode_point(P1) + encode_point(P2) + encode_point(ORIGIN) + b"\xff"
    assert encode_find_intersect([P1, P2, ORIGIN]) == want


def test_codec_encodes_find_intersect_with_encode_list() -> None:
    assert ChainSyncCodec().encode(CsMsgFindIntersect([P1])) == (
        b"\x82\x04\x9f" + encode_point(P1) + b"\xff"
    )


def test_indefinite_list_decodes() -> None:
    # decodeList accepts both forms (Codec.hs:209-214)
    msg = decode_client_message(encode_find_intersect([P1, ORIGIN]))
    assert msg.points == [P1, ORIGIN]
