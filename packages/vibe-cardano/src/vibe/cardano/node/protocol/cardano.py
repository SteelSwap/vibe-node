"""Reading every file the Cardano protocol is instantiated from, with their hash checks.

Mirrors the reading half of ``mkSomeConsensusProtocolCardano``
(vendor/cardano-node/cardano-node/src/Cardano/Node/Protocol/Cardano.hs:112-153,
cited as ``Cardano.hs``), in the same order and with the same error wrapping
(``CardanoProtocolInstantiationError``, :276-299): the Byron genesis, the Byron
leader credentials, the Shelley, Alonzo and Conway genesis files, the Dijkstra
genesis only when configured (:139-146), the Shelley leader credentials, then
the checkpoints file.

The genesis files are decoded with the typed aeson-faithful decoders
(``vibe.cardano.ledger.eras.{shelley,alonzo,conway}.genesis``, plan module
M7.3.7, rework plan §2.3 #10). Building ``CardanoProtocolParams`` from what is
read here is :func:`vibe.cardano.consensus.hardfork.cardano.protocol_params
.read_cardano_protocol_params`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    CardanoProtocolInstantiationError,
)
from vibe.cardano.node.configuration import (
    NodeProtocolConfigurationCardano,
    ProtocolFilepaths,
)
from vibe.cardano.node.protocol import byron, checkpoints, shelley

if TYPE_CHECKING:
    from vibe.cardano.ledger.eras.alonzo.genesis import AlonzoGenesis
    from vibe.cardano.ledger.eras.conway.genesis import ConwayGenesis
    from vibe.cardano.ledger.eras.shelley.genesis import ShelleyGenesis

__all__ = [
    "CardanoGenesisFiles",
    "decode_alonzo_genesis",
    "decode_conway_genesis",
    "decode_dijkstra_genesis",
    "decode_shelley_genesis",
    "read_genesis_files",
]


def decode_shelley_genesis(content: bytes) -> tuple[ShelleyGenesis, dict[str, Any]]:
    """``eitherDecodeStrict' :: ShelleyGenesis``; also the plain JSON object.

    The plain object is kept for the consumers that still read the genesis as
    JSON (``initial_pool_stakes``, the ledger's genesis parameters), until
    their modules take the typed record (m7.3.16, m7.4.18).
    """
    from vibe.cardano.ledger.core import _aeson
    from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json

    typed = _aeson.decode_strict(content, shelley_genesis_from_json)
    # The same object the typed record was read from: a repeated key keeps its
    # first value here too, as in aeson (``_aeson.first_key_wins``).
    return typed, json.loads(content, object_pairs_hook=_aeson.first_key_wins)


def decode_alonzo_genesis(content: bytes) -> AlonzoGenesis:
    """``eitherDecodeStrict' :: AlonzoGenesis``."""
    from vibe.cardano.ledger.core import _aeson
    from vibe.cardano.ledger.eras.alonzo.genesis import alonzo_genesis_from_json

    return _aeson.decode_strict(content, alonzo_genesis_from_json)


def decode_conway_genesis(content: bytes) -> ConwayGenesis:
    """``eitherDecodeStrict' :: ConwayGenesis``."""
    from vibe.cardano.ledger.core import _aeson
    from vibe.cardano.ledger.eras.conway.genesis import conway_genesis_from_json

    return _aeson.decode_strict(content, conway_genesis_from_json)


def decode_dijkstra_genesis(content: bytes) -> dict[str, Any]:
    """Stand-in for ``eitherDecodeStrict' :: DijkstraGenesis``: a JSON object.

    vibe-node never enters Dijkstra; the file is read and hash-checked as
    Haskell does when it is configured (Cardano.hs:139-146), and decoded only
    as a JSON object (gap "Genesis files: Dijkstra genesis is not decoded",
    docs/specs/gap-analysis.md).
    """
    from vibe.cardano.ledger.core import _aeson

    return _aeson.decode_strict(content, lambda v: _aeson.with_object("DijkstraGenesis", v))


@dataclass(frozen=True, slots=True)
class CardanoGenesisFiles:
    """The decoded genesis files, their hashes, the credentials and the checkpoints.

    ``shelley_hash`` is the Shelley genesis hash Haskell turns into the initial
    Praos nonce (``genesisHashToPraosNonce``, Cardano.hs:188-189).
    """

    byron: byron.ByronGenesisData
    byron_hash: bytes
    byron_credentials: tuple[str, str] | None
    shelley: ShelleyGenesis
    shelley_json: dict[str, Any]
    shelley_hash: bytes
    alonzo: AlonzoGenesis
    alonzo_hash: bytes
    conway: ConwayGenesis
    conway_hash: bytes
    dijkstra: dict[str, Any] | None
    dijkstra_hash: bytes | None
    shelley_leader_credentials: tuple[shelley.ShelleyLeaderCredentials, ...]
    checkpoints: dict[int, bytes]


def read_genesis_files(
    npc: NodeProtocolConfigurationCardano, files: ProtocolFilepaths | None
) -> CardanoGenesisFiles:
    """Read and check every protocol file; raise ``CardanoProtocolInstantiationError``.

    ``kind`` is the Haskell constructor and ``detail`` the underlying error
    (also chained as ``__cause__``), e.g. a :class:`shelley.GenesisHashMismatch`
    under ``CardanoProtocolInstantiationShelleyGenesisReadError``.

    Haskell: ``mkSomeConsensusProtocolCardano`` (Cardano.hs:112-153).
    """

    def wrap[A](kind: str, errors: type[Exception] | tuple[type[Exception], ...], thunk: Any) -> A:
        try:
            return thunk()
        except errors as exc:
            raise CardanoProtocolInstantiationError(kind, exc) from exc

    byron_err = "CardanoProtocolInstantiationErrorByron"
    byron_genesis, byron_hash = wrap(
        byron_err,
        byron.ByronProtocolInstantiationError,
        lambda: byron.read_genesis(npc.byron.genesis_file, npc.byron.genesis_file_hash),
    )
    byron_credentials = wrap(
        byron_err,
        byron.ByronProtocolInstantiationError,
        lambda: byron.read_leader_credentials(files),
    )

    def era[G](kind: str, path: str, expected: bytes | None, decode: Any) -> tuple[G, bytes]:
        return wrap(
            kind,
            shelley.GenesisReadError,
            lambda: shelley.read_genesis_any(path, expected, decode),
        )

    (sg, sg_json), sg_hash = era(
        "CardanoProtocolInstantiationShelleyGenesisReadError",
        npc.shelley.genesis_file,
        npc.shelley.genesis_file_hash,
        decode_shelley_genesis,
    )
    ag, ag_hash = era(
        "CardanoProtocolInstantiationAlonzoGenesisReadError",
        npc.alonzo.genesis_file,
        npc.alonzo.genesis_file_hash,
        decode_alonzo_genesis,
    )
    cg, cg_hash = era(
        "CardanoProtocolInstantiationConwayGenesisReadError",
        npc.conway.genesis_file,
        npc.conway.genesis_file_hash,
        decode_conway_genesis,
    )
    dg: dict[str, Any] | None = None
    dg_hash: bytes | None = None
    if npc.dijkstra is not None:
        dg, dg_hash = era(
            "CardanoProtocolInstantiationDijkstraGenesisReadError",
            npc.dijkstra.genesis_file,
            npc.dijkstra.genesis_file_hash,
            decode_dijkstra_genesis,
        )
    leader_credentials = wrap(
        "CardanoProtocolInstantiationPraosLeaderCredentialsError",
        shelley.PraosLeaderCredentialsError,
        lambda: shelley.read_leader_credentials(files),
    )
    checkpoints_map = wrap(
        "CardanoProtocolInstantiationCheckpointsReadError",
        checkpoints.CheckpointsReadError,
        lambda: checkpoints.read_checkpoints_map(npc.checkpoints),
    )
    return CardanoGenesisFiles(
        byron=byron_genesis,
        byron_hash=byron_hash,
        byron_credentials=byron_credentials,
        shelley=sg,
        shelley_json=sg_json,
        shelley_hash=sg_hash,
        alonzo=ag,
        alonzo_hash=ag_hash,
        conway=cg,
        conway_hash=cg_hash,
        dijkstra=dg,
        dijkstra_hash=dg_hash,
        shelley_leader_credentials=tuple(leader_credentials),
        checkpoints=checkpoints_map,
    )
