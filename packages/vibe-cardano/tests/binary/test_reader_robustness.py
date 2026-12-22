"""Depth, slicing and failure-mode properties of the token reader.

* LIVE-9: the preview chain carries values nested thousands deep (metadata
  16,053 deep) that the Haskell node accepts; ``decode_term`` and
  ``skip_term`` must not recurse.
* Arbitrary input must only ever produce a ``DecoderError`` (never an
  ``IndexError``, ``RecursionError`` or ``UnicodeDecodeError``), because
  Haskell's ``decodeFullDecoder`` returns ``Left`` on every malformed input.
  The fuzz runs with a fixed seed so it is deterministic (Antithesis-friendly);
  the differential half (the same kind of streams through the 11.2.4
  oracle's ``decodeTerm``) is ``test_decode_term_oracle_fuzz.py``, which needs
  the oracle image and so never runs in CI.
"""

from __future__ import annotations

import pytest
from hypothesis import given, seed, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import (
    DecoderError,
    DecoderErrorDeserialiseFailure,
    Version,
    decode_full_annotator,
    decode_full_decoder,
    mk_version,
)
from vibe.cardano.binary.term import Term, TermKind

pytestmark = [pytest.mark.serialization, pytest.mark.unit]

V9 = Version(9)
DEPTH = 20_000


def _term(data: bytes) -> Term:
    return decode_full_decoder(V9, "t", lambda d: d.decode_term(), data)


def _depth(t: Term) -> int:
    depth = 0
    while t.kind in (TermKind.LIST, TermKind.LIST_I, TermKind.TAGGED, TermKind.MAP):
        depth += 1
        v = t.value
        if t.kind is TermKind.TAGGED:
            t = v[1]  # type: ignore[index]
        elif t.kind is TermKind.MAP:
            t = v[0][1]  # type: ignore[index]
        else:
            t = v[0]  # type: ignore[index]
    return depth


@pytest.mark.parametrize(
    ("prefix", "suffix"),
    [
        (b"\x81", b""),  # definite arrays
        (b"\x9f", b"\xff"),  # indefinite arrays
        (b"\xa1\x00", b""),  # maps, nested in the value
        (b"\xd8\x18", b""),  # tags
    ],
    ids=["list", "list-indef", "map", "tag"],
)
def test_deep_nesting_decodes_without_recursion(prefix: bytes, suffix: bytes) -> None:
    data = prefix * DEPTH + b"\x00" + suffix * DEPTH
    assert _depth(_term(data)) == DEPTH
    d = VersionedDecoder(data, V9)
    d.skip_term()
    assert d.at_end()


def test_deep_nesting_unterminated_fails_cleanly() -> None:
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _term(b"\x9f" * DEPTH)


def test_with_slice_returns_exact_noncanonical_bytes() -> None:
    # [1 (as 0x1801), indefinite "ab"] at v12: the slice is the wire bytes, not a re-encoding.
    data = bytes.fromhex("8218017f61616162ff")

    def dec(d):
        d.decode_list_len_of(2)
        (n, s1) = d.with_slice(lambda d: d.decode_word())
        (s, s2) = d.with_slice(lambda d: d.decode_string())
        return n, s1, s, s2

    n, s1, s, s2 = decode_full_decoder(Version(12), "slice", dec, data)
    assert (n, s1, s, s2) == (1, bytes.fromhex("1801"), "ab", bytes.fromhex("7f61616162ff"))
    assert type(s1) is bytes


def test_decode_full_annotator_runs_the_annotator_on_the_full_input() -> None:
    data = bytes.fromhex("8201820203")

    def dec(d):
        d.decode_list_len_of(2)
        first = d.decode_word()
        _, inner = d.with_slice(lambda d: d.skip_term())
        return lambda full: (first, inner, full)

    assert decode_full_annotator(V9, "ann", dec, data) == (1, bytes.fromhex("820203"), data)


def test_inner_errors_surface_as_deserialise_failure_with_cause() -> None:
    from vibe.cardano.binary.decoder import decode_map

    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        decode_full_decoder(
            Version(1),
            "Map",
            lambda d: decode_map(d, lambda d: d.decode_int(), lambda d: d.decode_int()),
            bytes.fromhex("a202020101"),
        )
    assert ei.value.label == "Map"
    assert type(ei.value.__cause__).__name__ == "DecoderErrorCanonicityViolation"


def test_version_gates_and_enforce_version() -> None:
    d = VersionedDecoder(bytes.fromhex("5f4101ff"), Version(9))
    assert d.if_version_at_least(Version(9), lambda: "new", lambda: "old") == "new"
    assert d.if_version_at_least(Version(10), lambda: "new", lambda: "old") == "old"
    assert d.enforce_decoder_version(Version(12), lambda d: d.decode_bytes()) == b"\x01"
    assert d.version == 9


@pytest.mark.parametrize("v", [-1, 14, 2**32])
def test_mk_version_rejects_out_of_range(v: int) -> None:
    with pytest.raises(ValueError):
        mk_version(v)


def test_mk_version_bounds() -> None:
    assert mk_version(0) == 0 and mk_version(13) == 13


# Token-ish byte soup: initial bytes of every major type, reserved values, breaks.
_tokens = st.lists(
    st.one_of(
        st.integers(0, 255).map(lambda b: bytes([b])),
        st.sampled_from([b"\x9f", b"\xbf", b"\xff", b"\x5f", b"\x7f", b"\xd8\x18", b"\xc2"]),
        st.binary(max_size=9),
    ),
    max_size=40,
).map(b"".join)


@seed(20261221)
@settings(max_examples=3000, deadline=None, derandomize=True)
@given(_tokens, st.sampled_from([1, 2, 9, 12]))
def test_arbitrary_input_only_raises_decoder_errors(data: bytes, version: int) -> None:
    try:
        decode_full_decoder(Version(version), "fuzz", lambda d: d.decode_term(), data)
    except DecoderError:
        pass
