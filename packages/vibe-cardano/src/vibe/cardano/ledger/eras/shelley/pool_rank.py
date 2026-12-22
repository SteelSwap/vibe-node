"""Pool-ranking data carried in the epoch state: ``NonMyopic`` and ``Likelihood``.

This module holds the types and their CBOR; the ranking computations
(``likelihood``, ``applyDecay``, ``getTopRankedPools``) belong to m7.4.14.

Haskell: vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/PoolRank.hs
(``LogWeight`` :88-89, ``Likelihood`` :101-103, ``NonMyopic`` :231-258).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from vibe.cardano.binary.decoder import (
    VersionedDecoder,
    decode_record_named,
    decode_seq,
    decode_vmap,
)
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.core.state_codec import Interns, dec_coin, dec_key_hash, enc_coin

__all__ = ["NonMyopic", "dec_non_myopic", "enc_non_myopic"]


@dataclass(frozen=True, slots=True)
class NonMyopic:
    """Per-pool performance likelihoods (``StrictSeq LogWeight``, single floats) and the reward pot.

    Encoded ``[likelihoods, reward_pot]``; a likelihood is a list of ``Float``s
    (``encodeFloat``, CBOR single precision).
    """

    likelihoods_nm: Mapping[KeyHash, Sequence[float]]
    reward_pot_nm: Coin


def dec_non_myopic(d: VersionedDecoder, ix: Interns) -> NonMyopic:
    """``DecShareCBOR NonMyopic`` (PoolRank.hs:252-258): a ``VMap`` then a ``Coin``."""

    def body(d: VersionedDecoder) -> NonMyopic:
        lk = decode_vmap(
            d,
            lambda d: dec_key_hash(d, ix),
            lambda d: tuple(decode_seq(d, lambda d: d.decode_float())),
        )
        return NonMyopic(lk, dec_coin(d))

    return decode_record_named(d, "NonMyopic", lambda _n: 2, body)


def enc_non_myopic(e: Enc, n: NonMyopic) -> None:
    """``EncCBOR NonMyopic`` (PoolRank.hs:245-250)."""
    e.list_len(2)
    e.map_(
        n.likelihoods_nm,
        lambda e, k: e.bytes_(k),
        lambda e, xs: e.seq(xs, lambda e, x: e.float32(x)),
    )
    enc_coin(e, n.reward_pot_nm)
