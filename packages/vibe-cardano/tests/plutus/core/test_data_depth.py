"""``PlutusCore.Data`` (module 5.2) handles any nesting depth, as Haskell does.

Haskell's ``decodeData``/``encodeData``/derived ``Eq`` have no depth limit, so
a ``RecursionError`` on a deeply nested datum or redeemer would split vibe from
Haskell (review PLU-6/PLU-7; live-sync finding LIVE-9 froze the preview tip on
a redeemer nested 500 deep). The 100k-deep cases are also in the oracle corpus
(``test_data_golden.py``); this test pushes far past Python's recursion limit
on every entry point, including ``memory_usage`` and ``hash``.
"""

from __future__ import annotations

import sys

import pytest

from vibe.cardano.plutus.core.data import (
    Constr,
    I,
    List,
    Map,
    decode_data,
    encode_data,
    memory_usage,
)

pytestmark = pytest.mark.unit

DEPTH = 200_000


@pytest.mark.parametrize(
    "wrap",
    [
        lambda d: List((d,)),
        lambda d: Constr(0, (d,)),
        lambda d: Constr(200, (I(1), d)),
        lambda d: Map(((d, I(0)),)),
    ],
    ids=["list", "constr", "constr102", "map_key"],
)
def test_deep_values_round_the_codec_without_recursion(wrap):
    assert DEPTH > 100 * sys.getrecursionlimit()
    d = I(0)
    for _ in range(DEPTH):
        d = wrap(d)
    raw = encode_data(d)
    back = decode_data(raw)
    assert back == d
    assert hash(back) == hash(d)
    assert memory_usage(back) > 4 * DEPTH
    assert back != wrap(d)
