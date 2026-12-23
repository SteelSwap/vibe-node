"""Network system (S7) adapters: header hashes.

``HeaderHash`` goldens are ``encode exampleHeaderHash``
(Golden.hs:291): for the Cardano block, ``OneEraHash``'s ``Serialise``
instance writes the raw bytes as a CBOR byte string, as do ``ShelleyHash``
and ``ByronHash``. vibe reads and writes them with ``decodeRawHash`` /
``encodeRawHash`` (``vibe.cardano.network.block``, m7.7.1;
ouroboros-consensus Block/Abstract.hs:302-314).

A header hash's ``hash`` is the hash itself: the Byron ``HeaderHash`` is
``blockHash exampleBlock`` and is compared with the hash vibe takes from
``Block_regular`` (``vibe.tools.conformance.golden.hash_source``).
"""

from __future__ import annotations

from golden_adapters._base import Adapter
from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.network.block import encode_header_hash, read_header_hash
from vibe.tools.oracle.types import register_codec

HEADER_HASH = Adapter(
    kinds=frozenset(
        {"cardano/disk/HeaderHash", "shelley/disk/HeaderHash", "byron/disk/HeaderHash"}
    ),
    dec=lambda case: decode_full(0, "HeaderHash", read_header_hash, case.data),
    enc=lambda value, _case: encode_header_hash(value),  # type: ignore[arg-type]
    hsh=lambda value: bytes(value),  # type: ignore[call-overload]
)

register_codec(HEADER_HASH)
