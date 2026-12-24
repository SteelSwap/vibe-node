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

LocalStateQuery ``Query`` goldens (m7.8.6a) are ``encodeNodeToClient`` of a
``SomeBlockQuery`` at the directory's block version (``testQuery "Query"``,
Test/Util/Serialisation/Golden.hs:384): no top-level ``Query`` wrapper.

* ``cardano/n2c/Query``: the hard fork ``BlockQuery`` at
  ``CardanoNodeToClientVersion19``
  (``vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client``;
  SerialiseNodeToClient.hs:418-478). Byron's query raises
  ``ByronBlockNotSupported`` (DEFER-LOW, byron-deferred.toml) and Dijkstra's
  ``UnsupportedEra``; ``GetNonMyopicMemberRewards`` waits for M7.1.4's
  ``Credential`` decoder (part b).
* ``shelley/n2c/Query``: the bare ``ShelleyBlock (TPraos c) ShelleyEra`` query
  at ``ShelleyNodeToClientVersion15`` (``vibe.cardano.consensus.shelley.query``;
  Shelley/Ledger/Query.hs:721-889, Shelley/Node/Serialisation.hs:407-417).
"""

from __future__ import annotations

from golden_adapters._base import Adapter
from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
    CARDANO_NODE_TO_CLIENT_VERSION_19,
)
from vibe.cardano.consensus.hardfork.combinator import serialise_node_to_client as hfc_n2c
from vibe.cardano.consensus.shelley import query as shelley_query
from vibe.cardano.consensus.shelley.network_protocol_version import ShelleyNodeToClientVersion
from vibe.cardano.network.block import encode_header_hash, read_header_hash
from vibe.tools.oracle.types import GoldenCase, register_codec

HEADER_HASH = Adapter(
    kinds=frozenset(
        {"cardano/disk/HeaderHash", "shelley/disk/HeaderHash", "byron/disk/HeaderHash"}
    ),
    dec=lambda case: decode_full(0, "HeaderHash", read_header_hash, case.data),
    enc=lambda value, _case: encode_header_hash(value),  # type: ignore[arg-type]
    hsh=lambda value: bytes(value),  # type: ignore[call-overload]
)

register_codec(HEADER_HASH)


def _block_version(case: GoldenCase) -> object:
    if case.version != "QueryVersion3/CardanoNodeToClientVersion19":
        raise AssertionError(f"no vibe block version for {case.version}")
    return CARDANO_NODE_TO_CLIENT_VERSION_19


register_codec(
    Adapter(
        kinds=frozenset({"cardano/n2c/Query"}),
        dec=lambda case: decode_full(
            0,
            "SomeBlockQuery",
            lambda d: hfc_n2c.decode_hard_fork_block_query(d, _block_version(case)),  # type: ignore[arg-type]
            case.data,
        ),
        enc=lambda value, case: hfc_n2c.encode_hard_fork_block_query(value, _block_version(case)),  # type: ignore[arg-type]
    )
)

_SHELLEY_V15 = ShelleyNodeToClientVersion.ShelleyNodeToClientVersion15

register_codec(
    Adapter(
        kinds=frozenset({"shelley/n2c/Query"}),
        # ouroboros-consensus-cardano golden/shelley: ShelleyBlock (TPraos c) ShelleyEra.
        dec=lambda case: decode_full(
            0,
            "SomeBlockQuery",
            lambda d: shelley_query.decode_shelley_query(d, CardanoEra.SHELLEY),
            case.data,
        ),
        enc=lambda value, _case: shelley_query.encode_shelley_query_node_to_client(
            value,  # type: ignore[arg-type]
            _SHELLEY_V15,
            era=CardanoEra.SHELLEY,
        ),
    )
)
