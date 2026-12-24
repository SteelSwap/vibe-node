"""Prefix checks for points and tips: ``Ouroboros.Network.Block``'s decoders.

The chain-sync and block-fetch codecs decode points and tips with
``decodePoint`` and ``decodeTip`` (ouroboros-network f4bf3dd0,
``ouroboros-network/api/lib/Ouroboros/Network/Block.hs:316-327`` and
``:417-428``), given the header-hash decoder ``decodeRawHash`` (ouroboros-consensus
88ae3dbc, ``Ouroboros/Consensus/Block/Abstract.hs:307-314``; installed by
``SerialiseNodeToNode`` for ``Point`` and ``Tip``,
``Ouroboros/Consensus/Node/Serialisation.hs:200-206``).

These are the head-by-head forms (:mod:`vibe.core.protocols.cbor_prefix`),
each starting at the head of the value. The slot and block numbers are
``SlotNo``/``BlockNo`` ``Word64`` newtypes with derived ``Serialise``
(cardano-slotting ``Slot.hs:38-41``, ``Block.hs:22-25``), so ``decodeWord64``.
The hash is a ``ShortByteString`` whose size ``decodeRawHash`` checks only
once it is read, so it is passed over here and checked by the full decode.
"""

from __future__ import annotations

from collections.abc import Generator

from vibe.core.protocols.cbor_framing import CborHead
from vibe.core.protocols.cbor_prefix import (
    decode_list_len,
    decode_list_len_of,
    decode_word,
    fail,
    skip,
)

__all__ = ["decode_point", "decode_tip"]


def decode_point(head: CborHead) -> Generator[None, CborHead]:
    """``decodePoint decodeRawHash`` (Block.hs:417-428).

    ``[]`` is the origin, ``[slot, hash]`` a block point; any other length
    fails ("decodePoint: invalid tag").
    """
    tag = decode_list_len(head)
    if tag == 0:
        return
    if tag != 2:
        fail("decodePoint: invalid tag")
    decode_word((yield))  # SlotNo
    yield from skip((yield))  # decodeRawHash


def decode_tip(head: CborHead) -> Generator[None, CborHead]:
    """``decodeTip decodeRawHash`` (Block.hs:316-327): ``[point, blockNo]``."""
    decode_list_len_of(head, 2)
    yield from decode_point((yield))
    decode_word((yield))  # BlockNo
