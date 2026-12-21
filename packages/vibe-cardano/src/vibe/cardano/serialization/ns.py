"""Hard-fork n-ary sums: the contract for the ``NS`` codec of ``Ouroboros.Consensus.HardFork.Combinator.AcrossEras``.

Every hard-fork-combinator value that is not a block on disk (headers in
chain-sync, transactions and tx ids in tx-submission and local tx-submission,
query results) is an ``NS``: ``[word8 era_index, payload]`` with
0 = Byron, 1 = Shelley, ..., 6 = Conway, 7 = Dijkstra. Module m7.1.7
(cardano-envelope-codecs) fills the stubs.

Haskell counterpart (11.2.4 pins, ``A`` =
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/AcrossEras.hs).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from vibe.cardano.binary.decoding import Decoder

__haskell_api__ = "Ouroboros.Consensus.HardFork.Combinator.AcrossEras"

T = TypeVar("T")

NS_ERA_COUNT = 8
"""Number of eras in ``CardanoEras`` (Byron through Dijkstra)."""


def encode_ns(era_index: int, payload: bytes) -> bytes:
    """Encode ``[word8 era_index, payload]``; ``payload`` is already-encoded CBOR.

    Haskell: ``encodeNS`` (A:128-138).
    """
    raise NotImplementedError("m7.1.7 cardano-envelope-codecs")


def decode_ns(d: Decoder, decoders: Callable[[int, Decoder], T]) -> tuple[int, T]:
    """Decode an ``NS``: exactly two items, a ``Word8`` index, then that era's payload.

    An index at or beyond the number of eras fails with ``decodeNS: invalid
    index``; ``decoders`` is called with the index and must decode that era's
    payload.

    Haskell: ``decodeNS`` (A:140-158), ``enforceSize "decodeNS" 2``.
    """
    raise NotImplementedError("m7.1.7 cardano-envelope-codecs")
