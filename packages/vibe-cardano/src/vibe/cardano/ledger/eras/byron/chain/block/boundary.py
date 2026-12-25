"""``Cardano.Chain.Block.Boundary``: the deprecated epoch boundary block pieces.

Haskell (vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/Block/Boundary.hs):
``decCBORBoundaryConsensusData`` (:33-38): ``[Word64 epoch, ChainDifficulty]``;
``dropBoundaryExtraHeaderData`` (:44-47); ``dropBoundaryExtraHeaderDataRetainGenesisTag``
(:61-67): whether the attributes hold key 255 with value ``"Genesis"`` (the
genesis EBB of a chain started in a non-zero epoch); ``dropBoundaryBody``
(:73-74): an indefinite list of byte strings; ``dropBoundaryExtraBodyData``
(:80-83).
"""

from __future__ import annotations

from vibe.cardano.binary.decoder import enforce_size
from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.ledger.eras.byron.binary import drop_bytes, drop_list
from vibe.cardano.ledger.eras.byron.chain.common import (
    decode_attributes,
    decode_chain_difficulty,
    drop_attributes,
)

__all__ = [
    "decode_boundary_consensus_data",
    "drop_boundary_body",
    "drop_boundary_extra_body_data",
    "drop_boundary_extra_header_data",
    "drop_boundary_extra_header_data_retain_genesis_tag",
]


def decode_boundary_consensus_data(d: Decoder) -> tuple[int, int]:
    """``(epoch, difficulty)`` (Boundary.hs:33-38)."""
    enforce_size(d, "BoundaryConsensusData", 2)
    epoch = d.decode_word64()
    return epoch, decode_chain_difficulty(d)


def drop_boundary_extra_header_data(d: Decoder) -> None:
    """``dropBoundaryExtraHeaderData`` (Boundary.hs:44-47)."""
    enforce_size(d, "BoundaryExtraHeaderData", 1)
    drop_attributes(d)


def drop_boundary_extra_header_data_retain_genesis_tag(d: Decoder) -> bool:
    """``dropBoundaryExtraHeaderDataRetainGenesisTag`` (Boundary.hs:61-67).

    The updater claims every key (``pure . Just``) and ORs in ``w8 == 255 &&
    bs == "Genesis"``.
    """
    enforce_size(d, "BoundaryExtraHeaderData", 1)
    attrs = decode_attributes(
        d, False, lambda _d, w8, bs, t: t or (w8 == 255 and bs == b"Genesis")
    )
    return attrs.data


def drop_boundary_body(d: Decoder) -> None:
    """``dropBoundaryBody = dropList dropBytes`` (Boundary.hs:73-74)."""
    drop_list(d, drop_bytes)


def drop_boundary_extra_body_data(d: Decoder) -> None:
    """``dropBoundaryExtraBodyData`` (Boundary.hs:80-83)."""
    enforce_size(d, "BoundaryExtraBodyData", 1)
    drop_attributes(d)
