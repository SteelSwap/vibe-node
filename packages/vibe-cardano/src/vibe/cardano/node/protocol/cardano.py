"""Reading every file the Cardano protocol is instantiated from, with their hash checks.

Mirrors the reading half of ``mkSomeConsensusProtocolCardano``
(vendor/cardano-node/cardano-node/src/Cardano/Node/Protocol/Cardano.hs:112-153,
cited as ``Cardano.hs``), in the same order and with the same error wrapping
(``CardanoProtocolInstantiationError``, :276-299): the Byron genesis, the Byron
leader credentials, the Shelley, Alonzo and Conway genesis files, the Dijkstra
genesis only when configured (:139-146), the Shelley leader credentials, then
the checkpoints file.

Building ``CardanoProtocolParams`` from what is read here (typed genesis
records, transition config, hard-fork triggers) is M7.3.7's
``read_cardano_protocol_params``; it takes this module over and replaces the
plain-JSON decoders with the typed ones (rework plan §2.3 #10).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    CardanoProtocolInstantiationError,
)
from vibe.cardano.node.configuration import (
    NodeProtocolConfigurationCardano,
    ProtocolFilepaths,
)
from vibe.cardano.node.protocol import byron, checkpoints, shelley

__all__ = ["CardanoGenesisFiles", "read_genesis_files"]


def _decode_json_object(content: bytes) -> dict[str, Any]:
    """Stand-in for the aeson ``FromJSON`` genesis instances until M7.3.7: the
    file must be a JSON object (``eitherDecodeStrict'``).
    """
    value = json.loads(content)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


@dataclass(frozen=True, slots=True)
class CardanoGenesisFiles:
    """The decoded genesis files, their hashes, the credentials and the checkpoints.

    ``shelley_hash`` is the Shelley genesis hash Haskell turns into the initial
    Praos nonce (``genesisHashToPraosNonce``, Cardano.hs:188-189).
    """

    byron: Any
    byron_hash: bytes
    byron_credentials: tuple[str, str] | None
    shelley: dict[str, Any]
    shelley_hash: bytes
    alonzo: dict[str, Any]
    alonzo_hash: bytes
    conway: dict[str, Any]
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

    def era(kind: str, path: str, expected: bytes | None) -> tuple[dict[str, Any], bytes]:
        return wrap(
            kind,
            shelley.GenesisReadError,
            lambda: shelley.read_genesis_any(path, expected, _decode_json_object),
        )

    sg, sg_hash = era(
        "CardanoProtocolInstantiationShelleyGenesisReadError",
        npc.shelley.genesis_file,
        npc.shelley.genesis_file_hash,
    )
    ag, ag_hash = era(
        "CardanoProtocolInstantiationAlonzoGenesisReadError",
        npc.alonzo.genesis_file,
        npc.alonzo.genesis_file_hash,
    )
    cg, cg_hash = era(
        "CardanoProtocolInstantiationConwayGenesisReadError",
        npc.conway.genesis_file,
        npc.conway.genesis_file_hash,
    )
    dg: dict[str, Any] | None = None
    dg_hash: bytes | None = None
    if npc.dijkstra is not None:
        dg, dg_hash = era(
            "CardanoProtocolInstantiationDijkstraGenesisReadError",
            npc.dijkstra.genesis_file,
            npc.dijkstra.genesis_file_hash,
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
