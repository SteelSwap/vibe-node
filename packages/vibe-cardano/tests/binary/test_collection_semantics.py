"""Duplicate-key and ordering semantics of ``decode_map`` / ``decode_set`` / ``decode_vmap``.

What Haskell does, per protocol-version band
(cardano-ledger-binary ``Decoding/Decoder.hs``):

==========  ==========================================  ==========================
version     ``decodeMap`` (:791-821)                    ``decodeSet`` (:942-965)
==========  ==========================================  ==========================
``< 2``     ``decodeMapSkel`` (:726-756): definite      ``decodeSetSkel``
            length, keys strictly ascending; a repeat   (:902-940): tag 258,
            or out-of-order key is                      definite, strictly
            ``DecoderErrorCanonicityViolation "Map"``   ascending, else
                                                        ``...Violation "Set"``
``2 .. 8``  ``Map.fromList <$> decodeCollection``       ``Set.fromList``
            (:811): any order, duplicates collapse,     (:949): duplicates
            the LAST key and value win                  collapse, LAST wins
``>= 9``    ``decodeMapLikeEnforceNoDuplicates``        no duplicates (:954-965)
            (:824-846, 1033-1052): any order, a
            duplicate fails with ``fail "Final number
            of elements: N does not match ..."``
==========  ==========================================  ==========================

At every version a ``Map`` iterates in ascending key ``Ord``. "Last wins"
comes from containers: ``Map.fromList``/``Set.fromList`` insert left to right
and ``insert`` replaces an equal key/element and its value with the new ones.

These expectations are read from the Haskell source; the 11.2.4 oracle run
over the same inputs is still pending.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from vibe.cardano.binary import decoder as D
from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderErrorCanonicityViolation,
    DecoderErrorDeserialiseFailure,
    Version,
    decode_full_decoder,
)
from vibe.cardano.binary.term import Term, TermKind

pytestmark = [pytest.mark.serialization, pytest.mark.unit]

V1, V2, V8, V9, V12 = (Version(v) for v in (1, 2, 8, 9, 12))
COLLAPSE = (V2, V8)
REJECT = (V9, V12)


@dataclass(frozen=True, order=True)
class Memo:
    """A key equal by decoded value but carrying its wire bytes (like ``MemoBytes``)."""

    value: int
    raw: bytes = field(compare=False)


def _memo(d: Decoder) -> Memo:
    value, raw = d.with_slice(lambda d: d.decode_int())
    return Memo(value, raw)


def _int(d: Decoder) -> int:
    return d.decode_int()


def _map_memo(d: Decoder) -> dict[Memo, int]:
    return D.decode_map(d, _memo, _int)


def _set_memo(d: Decoder) -> frozenset[Memo]:
    return D.decode_set(d, _memo)


def _map_int(d: Decoder) -> dict[int, int]:
    return D.decode_map(d, _int, _int)


def _decode(v: Version, f, hex_: str):
    return decode_full_decoder(v, "t", f, bytes.fromhex(hex_))


# {1: 1, 1: 2} with the second key written non-minimally (18 01).
DUP_KEY_SECOND_WIDE = "a2" + "01" + "01" + "1801" + "02"
# {1: 1, 1: 2} with the first key written non-minimally.
DUP_KEY_FIRST_WIDE = "a2" + "1801" + "01" + "01" + "02"


# --- duplicates -------------------------------------------------------------


@pytest.mark.parametrize("v", COLLAPSE, ids=str)
def test_map_dup_last_key_and_value_win(v: Version) -> None:
    got = _decode(v, _map_memo, DUP_KEY_SECOND_WIDE)
    assert got == {Memo(1, b""): 2}
    [(k, val)] = got.items()
    assert (k.raw, val) == (b"\x18\x01", 2)

    got = _decode(v, _map_memo, DUP_KEY_FIRST_WIDE)
    [(k, val)] = got.items()
    assert (k.raw, val) == (b"\x01", 2)


@pytest.mark.parametrize("v", COLLAPSE, ids=str)
def test_map_dup_by_value_collapses_on_plain_int(v: Version) -> None:
    assert _decode(v, _map_int, DUP_KEY_SECOND_WIDE) == {1: 2}


@pytest.mark.parametrize("v", REJECT, ids=str)
@pytest.mark.parametrize("data", [DUP_KEY_SECOND_WIDE, DUP_KEY_FIRST_WIDE, "a201010102"])
def test_map_dup_fails_from_v9(v: Version, data: str) -> None:
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode(v, _map_memo, data)
    assert ei.value.message == (
        "Final number of elements: 1 does not match the total count that was decoded: 2"
    )


@pytest.mark.parametrize("data", [DUP_KEY_SECOND_WIDE, "a201010102"])
def test_map_dup_is_canonicity_violation_below_v2(data: str) -> None:
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode(V1, _map_memo, data)
    assert isinstance(ei.value.__cause__, DecoderErrorCanonicityViolation)
    assert ei.value.__cause__.args[0] == "Map"


@pytest.mark.parametrize("v", COLLAPSE, ids=str)
def test_set_dup_last_element_wins(v: Version) -> None:
    [e] = _decode(v, _set_memo, "82" + "01" + "1801")
    assert e.raw == b"\x18\x01"
    [e] = _decode(v, _set_memo, "82" + "1801" + "01")
    assert e.raw == b"\x01"


@pytest.mark.parametrize("v", REJECT, ids=str)
def test_set_dup_by_value_fails_from_v9(v: Version) -> None:
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode(v, _set_memo, "82011801")
    assert ei.value.message == (
        "Final number of elements: 1 does not match the total count that was decoded: 2"
    )


@pytest.mark.parametrize("v", (V1, *COLLAPSE, *REJECT), ids=str)
def test_vmap_dup_fails_at_every_version(v: Version) -> None:
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode(v, lambda d: D.decode_vmap(d, _int, _int), "a201010102")
    assert ei.value.message.startswith("Final number of elements: 1")


# --- ordering ---------------------------------------------------------------


@pytest.mark.parametrize("v", (*COLLAPSE, *REJECT), ids=str)
def test_map_iterates_in_ascending_key_order(v: Version) -> None:
    # {3: 0, 1: 0, 2: 0} on the wire; Haskell's Map iterates 1, 2, 3.
    got = _decode(v, _map_int, "a3" + "0300" + "0100" + "0200")
    assert list(got.items()) == [(1, 0), (2, 0), (3, 0)]
    got = _decode(v, lambda d: D.decode_vmap(d, _int, _int), "a3" + "0300" + "0100" + "0200")
    assert list(got) == [1, 2, 3]


@pytest.mark.parametrize("v", COLLAPSE, ids=str)
def test_map_dup_then_order(v: Version) -> None:
    # {3: 0, 1: 0, 3: 7, 2: 0}: 3 keeps the later value and still sorts last.
    got = _decode(v, _map_int, "a4" + "0300" + "0100" + "0307" + "0200")
    assert list(got.items()) == [(1, 0), (2, 0), (3, 7)]


@pytest.mark.parametrize("v", (*COLLAPSE, *REJECT), ids=str)
def test_map_bytes_keys_sort_like_bytestring(v: Version) -> None:
    # Keys 02, 01ff, "" -> ByteString Ord is lexicographic: "", 01ff, 02.
    data = "a3" + "4102" + "00" + "4201ff" + "00" + "40" + "00"
    got = _decode(v, lambda d: D.decode_map(d, lambda d: d.decode_bytes(), _int), data)
    assert list(got) == [b"", b"\x01\xff", b"\x02"]


@pytest.mark.parametrize("v", (*COLLAPSE, *REJECT), ids=str)
def test_map_custom_ord_orders_and_dedups(v: Version) -> None:
    # A key type whose Haskell Ord is the reverse of the integer order.
    def f(d: Decoder) -> dict[int, int]:
        return D.decode_map(d, _int, _int, key=lambda k: -k)

    got = _decode(v, f, "a3" + "0100" + "0300" + "0200")
    assert list(got) == [3, 2, 1]


@pytest.mark.parametrize("v", (*COLLAPSE, *REJECT), ids=str)
def test_map_by_key_orders(v: Version) -> None:
    got = _decode(
        v,
        lambda d: D.decode_map_by_key(d, _int, lambda d, k: (k, _int(d))),
        "a2" + "0205" + "0106",
    )
    assert list(got.items()) == [(1, (1, 6)), (2, (2, 5))]


@pytest.mark.parametrize("v", COLLAPSE, ids=str)
def test_unorderable_term_keys_keep_first_occurrence_order(v: Version) -> None:
    # Known gap: no port of cborg's ``Ord Term`` yet, so Term keys cannot be
    # sorted. Duplicates still collapse last-wins; order is first occurrence.
    got = _decode(
        v,
        lambda d: D.decode_map(d, lambda d: d.decode_term(), _int),
        "a3" + "4100" + "01" + "00" + "02" + "4100" + "03",
    )
    one = Term(TermKind.BYTES, b"\x00")
    zero = Term(TermKind.INT, 0)
    assert list(got.items()) == [(one, 3), (zero, 2)]
