"""Hard-fork n-ary sums: the ``NS`` codec of ``Ouroboros.Consensus.HardFork.Combinator.AcrossEras``.

Every hard-fork-combinator value that is not a block on disk (headers in
chain-sync, transactions and tx ids in tx-submission and local tx-submission,
query results) is an ``NS``: ``[word8 era_index, payload]`` with
0 = Byron, 1 = Shelley, ..., 6 = Conway, 7 = Dijkstra. The indices are
``vibe.cardano.consensus.hardfork.cardano.eras``'s (``CardanoEra``); there is
no other era numbering. Filled in by m7.1.7 (cardano-envelope-codecs).

The NS layer is a plain cborg codec: it is not version-gated, so the index and
the list header read the same at every ledger protocol version. Only the
payload decoders (``decoders`` below) choose a ledger version, each its era's
``eraProtVerLow``.

Haskell counterpart (11.2.4 pins, ``A`` =
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/AcrossEras.hs).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from vibe.cardano.binary.decoding import Decoder, DecoderErrorSizeMismatch
from vibe.cardano.consensus.hardfork.cardano.eras import DIJKSTRA_ERA_INDEX

__haskell_api__ = "Ouroboros.Consensus.HardFork.Combinator.AcrossEras"

T = TypeVar("T")

NS_ERA_COUNT = DIJKSTRA_ERA_INDEX + 1
"""Number of eras in ``CardanoEras`` (Byron through Dijkstra); the indices are
``vibe.cardano.consensus.hardfork.cardano.eras``'s."""


def encode_ns(era_index: int, payload: bytes) -> bytes:
    """Encode ``[word8 era_index, payload]``; ``payload`` is already-encoded CBOR.

    ``era_index`` must name one of the :data:`NS_ERA_COUNT` eras (an ``NS``
    value always selects one; Haskell's ``nsToIndex`` cannot produce any
    other), else ``ValueError``.

    Haskell: ``encodeNS`` (A:128-138): ``encodeListLen 2``, ``encodeWord8
    (nsToIndex ns)``, then the era's own encoding.
    """
    if not 0 <= era_index < NS_ERA_COUNT:
        raise ValueError(f"encodeNS: no era at index {era_index}")
    from vibe.cardano.binary.decoding import MIN_VERSION
    from vibe.cardano.binary.encoder import Encoder

    e = Encoder(MIN_VERSION)
    e.encode_list_len(2)
    e.encode_word8(era_index)
    e.encode_pre_encoded(payload)
    return e.result()


def decode_ns(d: Decoder, decoders: Callable[[int, Decoder], T]) -> tuple[int, T]:
    """Decode an ``NS``: exactly two items, a ``Word8`` index, then that era's payload.

    The list header is a definite length of exactly 2 (``enforceSize``:
    ``DecoderErrorSizeMismatch "decodeNS"`` otherwise; an indefinite list is
    a token failure, as with cborg's ``decodeListLen``). The index is any
    ``Word8`` encoding cborg accepts, non-shortest forms included. An index
    at or beyond :data:`NS_ERA_COUNT` fails with ``decodeNS: invalid index
    <i>``. ``decoders`` is then called with the index and must decode that
    era's payload from ``d``.

    Haskell: ``decodeNS`` (A:140-158), ``enforceSize "decodeNS" 2``,
    ``Dec.decodeWord8``, ``nsFromIndex``.
    """
    n = d.decode_list_len()
    if n != 2:
        raise DecoderErrorSizeMismatch("decodeNS", 2, n)
    i = d.decode_word8()
    if i >= NS_ERA_COUNT:
        d.fail(f"decodeNS: invalid index {i}")
    return i, decoders(i, d)
