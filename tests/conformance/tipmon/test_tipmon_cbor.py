"""The tip monitor's CBOR module (m7.0.7b, VNODE-643): its interface, cross-checked with cbor2.

``vibe.tools.oracle.tipmon_cbor`` is the only CBOR the chain-sync follower
uses: ``dumps``, ``loads``, ``load_prefix``, ``Tag``, ``CBORError`` and
``Incomplete``. These tests are written against that interface, so a
cbor2-backed module (Elder's CBOR choice (b) or (c)) must pass them too. The
round trips compare with cbor2 (the repository's cbor2 fork), both ways.
"""

from __future__ import annotations

import cbor2
import pytest

from vibe.tools.oracle import tipmon_cbor as c
from vibe.tools.oracle.tipmon_cbor import CBORError, Incomplete, Tag


def _to_cbor2(x):
    """Our representation as cbor2 objects (Tag -> CBORTag)."""
    if isinstance(x, Tag):
        return cbor2.CBORTag(x.tag, _to_cbor2(x.value))
    if isinstance(x, list):
        return [_to_cbor2(i) for i in x]
    if isinstance(x, dict):
        return {k: _to_cbor2(v) for k, v in x.items()}
    return x


def _from_cbor2(x):
    if isinstance(x, cbor2.CBORTag):
        return Tag(x.tag, _from_cbor2(x.value))
    if isinstance(x, list):
        return [_from_cbor2(i) for i in x]
    if isinstance(x, dict):
        return {k: _from_cbor2(v) for k, v in x.items()}
    return x


H32 = bytes(range(32))

#: The message shapes the follower sends and receives, and the edge integers.
VALUES = [
    0,
    23,
    24,
    255,
    256,
    65535,
    65536,
    2**32 - 1,
    2**32,
    2**64 - 1,
    -1,
    -24,
    -25,
    -(2**64),
    True,
    False,
    None,
    b"",
    H32,
    b"\x00" * 300,
    "",
    "refused",
    "\u00e9\u4e2d",
    [],
    [0],
    [1],
    [0, {14: [42, True, 0, False], 15: [42, True, 0, False]}],
    [1, 15, [42, False, 1, False]],
    [2, [0, [14, 15]]],
    [4, [[], [120, H32], [55, H32]]],
    [5, [], [[], 0]],
    [6, [[1200, H32], 77]],
    [2, [6, Tag(24, b"\x82\x8a" + b"\x00" * 40)], [[1200, H32], 77]],
    [3, [1199, H32], [[1200, H32], 77]],
    [0, 65535],
    [1, 7],
    {1: [], 2: {3: "x"}},
    Tag(24, H32),
    [[[[[[[[1]]]]]]]],
]


@pytest.mark.parametrize("value", VALUES, ids=[repr(v)[:40] for v in VALUES])
def test_dumps_matches_cbor2_and_both_decoders_agree(value):
    ours = c.dumps(value)
    assert ours == cbor2.dumps(_to_cbor2(value))
    assert c.loads(ours) == value
    assert _from_cbor2(cbor2.loads(ours)) == value
    v, end = c.load_prefix(ours + b"\x01\x02")
    assert (v, end) == (value, len(ours))


def test_load_prefix_walks_back_to_back_messages():
    stream = c.dumps([1]) + c.dumps([2, 5, 6]) + c.dumps([0, 3])
    out, i = [], 0
    while i < len(stream):
        v, i = c.load_prefix(stream, i)
        out.append(v)
    assert out == [[1], [2, 5, 6], [0, 3]]


@pytest.mark.parametrize("cut", range(1, 12))
def test_a_cut_message_is_incomplete_not_an_error(cut):
    msg = cbor2.dumps([2, [6, cbor2.CBORTag(24, b"\xaa" * 5)], [[1, H32], 7]])
    with pytest.raises(Incomplete):
        c.load_prefix(msg[:cut])
    with pytest.raises(CBORError):
        c.loads(msg[:cut])


def test_an_empty_buffer_is_incomplete():
    with pytest.raises(Incomplete):
        c.load_prefix(b"")


# Malformed CBOR both decoders reject.
BOTH_REJECT = [
    b"\x1c",  # reserved additional information
    b"\x3d",
    b"\xff",  # break where an item belongs
    b"\x5f\x61a\xff",  # a text chunk in an indefinite byte string
    b"\x62\xff\xfe",  # text that is not UTF-8
]


@pytest.mark.parametrize("data", BOTH_REJECT, ids=lambda b: b.hex())
def test_malformed_cbor_is_rejected_like_cbor2(data):
    with pytest.raises(cbor2.CBORDecodeError):
        cbor2.loads(data)
    with pytest.raises(CBORError):
        c.loads(data, indefinite=True)


# The subset's own strictness (cbor2 accepts these).
OURS_REJECT = [
    (b"\x01\x02", {}),  # trailing bytes (loads)
    (b"\xf9\x3c\x00", {}),  # a float
    (b"\xfb" + b"\x00" * 8, {}),
    (b"\xf7", {}),  # undefined
    (b"\xe0", {}),  # simple value 0
    (b"\xa2\x01\x01\x01\x02", {}),  # a duplicate map key
    (b"\xa1\x80\x01", {}),  # an unhashable (array) key
    (b"\x9f\x01\xff", {}),  # an indefinite array where a definite one belongs
    (b"\xbf\x01\x02\xff", {}),  # an indefinite map
    (b"\x5f\x41a\xff", {}),  # an indefinite byte string
    (b"\x1f", {"indefinite": True}),  # an indefinite integer
    (b"\xdf\x01", {"indefinite": True}),  # an indefinite tag
    (b"\x82\x01\xff", {"indefinite": True}),  # a break inside a definite array
    (b"\x81" * 70 + b"\x01", {}),  # nesting deeper than MAX_DEPTH
]


@pytest.mark.parametrize(
    "data,kw", OURS_REJECT, ids=lambda x: x.hex() if isinstance(x, bytes) else ""
)
def test_the_subset_rejects_what_the_messages_never_contain(data, kw):
    with pytest.raises(CBORError):
        c.loads(data, **kw)


def test_indefinite_items_are_accepted_only_where_asked():
    data = b"\x9f\x01\x5f\x41a\x41b\xff\xbf\x01\x02\xff\xff"
    assert c.loads(data, indefinite=True) == [1, b"ab", {1: 2}]
    assert _from_cbor2(cbor2.loads(data)) == [1, b"ab", {1: 2}]
    with pytest.raises(CBORError):
        c.loads(data)


def test_non_minimal_integer_heads_are_accepted_as_cborg_does():
    assert c.loads(b"\x18\x05") == 5
    assert c.loads(b"\x1b" + (7).to_bytes(8, "big")) == 7
    assert cbor2.loads(b"\x18\x05") == 5


def test_a_huge_declared_length_is_incomplete_not_a_hang():
    # A garbage length is "need more bytes"; the follower's byte limit ends it.
    with pytest.raises(Incomplete):
        c.load_prefix(b"\x5b" + (2**63).to_bytes(8, "big"))
    with pytest.raises(Incomplete):
        c.load_prefix(b"\x9b" + (2**40).to_bytes(8, "big"))


def test_dumps_refuses_what_it_cannot_encode():
    for bad in (1.5, object(), 2**64, -(2**64) - 1, {1, 2}):
        with pytest.raises(CBORError):
            c.dumps(bad)


# The m7.0.7b review: what a cbor2-backed module must also get right.


@pytest.mark.parametrize(
    "items,wire",
    [
        ((), "9fff"),
        (([],), "9f80ff"),
        (([1, H32],), None),
        ((1, 2, 3), "9f010203ff"),
    ],
)
def test_an_indefinite_list_is_written_as_cborg_encodelistlenindef_does(items, wire):
    data = c.dumps(c.IndefiniteList(items))
    if wire is None:
        assert data == b"\x9f" + c.dumps([1, H32]) + b"\xff"
    else:
        assert data.hex() == wire
    assert [_from_cbor2(x) for x in cbor2.loads(data)] == list(items)
    assert c.loads(data, indefinite=True) == list(items)
    with pytest.raises(CBORError):
        c.loads(data)  # a message frame never is one


@pytest.mark.parametrize(
    "data,tag",
    [
        (b"\xc2\x41\x46", Tag(2, b"F")),  # a bignum: cbor2 makes it the int 70
        (b"\xc3\x41\x00", Tag(3, b"\x00")),  # a negative bignum
        (b"\xc1\x01", Tag(1, 1)),  # an epoch time: cbor2 makes it a datetime
        (b"\xd8\x1e\x82\x01\x02", Tag(30, [1, 2])),  # a rational
        (b"\xd9\xd9\xf7\x01", Tag(55799, 1)),  # the self-describe tag
    ],
)
def test_tags_are_never_interpreted(data, tag):
    # cborg's decodeWord rejects a tagged integer, so a slot sent as a bignum
    # must reach the follower as a Tag (and fail its integer check), not an int.
    assert c.loads(data) == tag
