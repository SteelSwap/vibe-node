"""``CardanoProtocolParams``: everything needed to build the Cardano ``ProtocolInfo``.

The node configuration (``NodeProtocolConfiguration``, plan module 2.0's
contract) plus the four genesis files become one ``CardanoProtocolParams``,
exactly as cardano-node's ``mkSomeConsensusProtocolCardano`` does. From it
plan module 3.16 builds the ``TopLevelConfig`` and the initial
``ExtLedgerState`` (``protocolInfoCardano``, ``hardfork/cardano/node.py``).

Haskell:

* ``Ouroboros.Consensus.Cardano.Node``
  (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/
  ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs):
  ``CardanoHardForkTrigger`` (:356-364), ``toTriggerHardFork`` (:366-376),
  ``CardanoHardForkTriggers`` and the ``CardanoHardForkTriggers'`` pattern
  (:413-447), ``CardanoProtocolParams`` (:471-493);
* ``Ouroboros.Consensus.HardFork.Simple`` — ``TriggerHardFork``
  (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
  Ouroboros/Consensus/HardFork/Simple.hs:21-39);
* ``ProtocolParamsByron`` (byron/Ouroboros/Consensus/Byron/Node.hs:208-214),
  ``ProtocolParamsShelleyBased``
  (shelley/Ouroboros/Consensus/Shelley/Node/Common.hs:125-133);
* cardano-node ``Cardano.Node.Protocol.Cardano``
  (vendor/cardano-node/cardano-node/src/Cardano/Node/Protocol/Cardano.hs):
  ``mkSomeConsensusProtocolCardano`` (:63-270; initial nonce from the
  Shelley genesis hash :188-189; ``cardanoProtocolVersion`` :192-194;
  triggers from ``TestXHardForkAtEpoch`` else the default version
  :202-260) and ``CardanoProtocolInstantiationError`` (:276-299).

Contract module (rework plan §2.2, S3b row). Implementation: plan module 3.7
(m7.3.7-protocol-config-genesis).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__haskell_api__ = "Ouroboros.Consensus.Cardano.Node"

# --- Consumed contract types -------------------------------------------------
# Defined once by their owners (plan §2.2); typing.Any until those merge.
type Nonce = Any  # vibe.cardano.ledger.core.base_types.Nonce (m7.4.0a)
type ProtVer = tuple[int, int]  # vibe.cardano.ledger.core.base_types.ProtVer (m7.4.0a)
type NodeProtocolConfiguration = Any  # vibe.cardano.node.configuration (m7.2.0)
type ByronGenesisConfig = Any  # Byron Genesis.Config (genesis loading, m7.3.7)
type TransitionConfig = Any  # Cardano.Ledger TransitionConfig LatestKnownEra (m7.4.x)
type CheckpointsMap = Any  # block number -> header hash (m7.3.7)
type ShelleyLeaderCredentials = Any  # credential loading (m7.2.9)

__all__ = [
    "CARDANO_PROTOCOL_VERSION",
    "CARDANO_PROTOCOL_VERSION_EXPERIMENTAL",
    "CardanoHardForkTrigger",
    "CardanoHardForkTriggers",
    "CardanoProtocolInstantiationError",
    "CardanoProtocolParams",
    "CardanoTriggerHardForkAtDefaultVersion",
    "CardanoTriggerHardForkAtEpoch",
    "ProtocolParamsByron",
    "ProtocolParamsShelleyBased",
    "TriggerHardFork",
    "TriggerHardForkAtEpoch",
    "TriggerHardForkAtVersion",
    "TriggerHardForkNotDuringThisExecution",
    "cardano_protocol_version",
    "read_cardano_protocol_params",
    "to_trigger_hard_fork",
]


CARDANO_PROTOCOL_VERSION: ProtVer = (11, 6)
"""``cardanoProtocolVersion`` without experimental hard forks: ``ProtVer 11 6``.

The greatest protocol version the node declares it handles; Shelley-era
envelope checks reject headers whose major version exceeds it
(``ObsoleteNode``). Haskell: Protocol/Cardano.hs:192-194 (cardano-node 11.2.4).
"""

CARDANO_PROTOCOL_VERSION_EXPERIMENTAL: ProtVer = (12, 0)
"""``cardanoProtocolVersion`` with ``ExperimentalHardForksEnabled``: ``ProtVer 12 0``."""


def cardano_protocol_version(experimental_hard_forks_enabled: bool) -> ProtVer:
    """The node's declared protocol version, chosen as cardano-node 11.2.4 chooses it.

    Haskell: ``if npcExperimentalHardForksEnabled then ProtVer 12 0 else
    ProtVer 11 6`` (Protocol/Cardano.hs:192-194).
    """
    if experimental_hard_forks_enabled:
        return CARDANO_PROTOCOL_VERSION_EXPERIMENTAL
    return CARDANO_PROTOCOL_VERSION


# ---------------------------------------------------------------------------
# Hard fork triggers
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TriggerHardForkAtVersion:
    """Transition when the ledger's protocol major version reaches ``major``.

    Haskell: ``TriggerHardForkAtVersion !Word16`` (HardFork/Simple.hs:27).
    """

    major: int


@dataclass(frozen=True, slots=True)
class TriggerHardForkAtEpoch:
    """Transition at a fixed epoch, whatever the ledger says (testing only).

    Haskell: ``TriggerHardForkAtEpoch !EpochNo`` (HardFork/Simple.hs:30).
    """

    epoch: int


@dataclass(frozen=True, slots=True)
class TriggerHardForkNotDuringThisExecution:
    """Ledger states of this era cannot determine the transition (the last era).

    Haskell: ``TriggerHardForkNotDuringThisExecution`` (HardFork/Simple.hs:31-38).
    """


type TriggerHardFork = (
    TriggerHardForkAtVersion | TriggerHardForkAtEpoch | TriggerHardForkNotDuringThisExecution
)
"""Haskell ``TriggerHardFork`` (HardFork/Simple.hs:21-39)."""


@dataclass(frozen=True, slots=True)
class CardanoTriggerHardForkAtDefaultVersion:
    """Transition into the era when the ledger adopts the era's lowest protocol version.

    Haskell: ``CardanoTriggerHardForkAtDefaultVersion`` (Node.hs:356-364);
    ``toTriggerHardFork`` maps it to ``TriggerHardForkAtVersion (eraProtVerLow)``.
    """


@dataclass(frozen=True, slots=True)
class CardanoTriggerHardForkAtEpoch:
    """Transition into the era at ``epoch`` (``TestXHardForkAtEpoch``; testing only).

    Haskell: ``CardanoTriggerHardForkAtEpoch EpochNo`` (Node.hs:356-364).
    """

    epoch: int


type CardanoHardForkTrigger = (
    CardanoTriggerHardForkAtDefaultVersion | CardanoTriggerHardForkAtEpoch
)
"""Haskell ``CardanoHardForkTrigger blk`` (Node.hs:356-364)."""


@dataclass(frozen=True, slots=True)
class CardanoHardForkTriggers:
    """What triggers the transition *into* each Shelley-based era.

    Dijkstra is carried because the Haskell record has it; vibe never enters
    Dijkstra (``UnsupportedEra``).

    Haskell: ``CardanoHardForkTriggers'`` pattern fields
    ``triggerHardForkShelley`` … ``triggerHardForkDijkstra`` (Node.hs:413-447).
    """

    shelley: CardanoHardForkTrigger
    allegra: CardanoHardForkTrigger
    mary: CardanoHardForkTrigger
    alonzo: CardanoHardForkTrigger
    babbage: CardanoHardForkTrigger
    conway: CardanoHardForkTrigger
    dijkstra: CardanoHardForkTrigger


def to_trigger_hard_fork(
    era_prot_ver_low: int, trigger: CardanoHardForkTrigger
) -> TriggerHardFork:
    """``toTriggerHardFork``: the era's ``eraProtVerLow`` major, or the fixed epoch.

    Haskell: ``toTriggerHardFork`` (Node.hs:366-376).
    """
    raise NotImplementedError("to_trigger_hard_fork lands in m7.3.7-protocol-config-genesis")


# ---------------------------------------------------------------------------
# Protocol parameters
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ProtocolParamsByron:
    """Parameters to run Byron (kept for the Byron era of the telescope).

    Haskell: ``ProtocolParamsByron { byronGenesis, byronPbftSignatureThreshold,
    byronProtocolVersion, byronSoftwareVersion, byronLeaderCredentials }``
    (byron/Ouroboros/Consensus/Byron/Node.hs:208-214).
    """

    byron_genesis: ByronGenesisConfig
    byron_pbft_signature_threshold: float | None
    byron_protocol_version: tuple[int, int, int]
    byron_software_version: tuple[str, int]
    byron_leader_credentials: Any | None


@dataclass(frozen=True, slots=True)
class ProtocolParamsShelleyBased:
    """Parameters shared by all Shelley-based eras.

    ``shelley_based_initial_nonce`` is the Blake2b-256 hash of the Shelley
    genesis file (``genesisHashToPraosNonce``); chains with different values
    are mutually incompatible.

    Haskell: ``ProtocolParamsShelleyBased { shelleyBasedInitialNonce,
    shelleyBasedLeaderCredentials }``
    (shelley/Ouroboros/Consensus/Shelley/Node/Common.hs:125-133).
    """

    shelley_based_initial_nonce: Nonce
    shelley_based_leader_credentials: tuple[ShelleyLeaderCredentials, ...]


@dataclass(frozen=True, slots=True)
class CardanoProtocolParams:
    """Everything ``protocolInfoCardano`` needs.

    Haskell: ``CardanoProtocolParams { byronProtocolParams,
    shelleyBasedProtocolParams, cardanoHardForkTriggers,
    cardanoLedgerTransitionConfig, cardanoCheckpoints, cardanoProtocolVersion }``
    (Node.hs:471-493).
    """

    byron_protocol_params: ProtocolParamsByron
    shelley_based_protocol_params: ProtocolParamsShelleyBased
    cardano_hard_fork_triggers: CardanoHardForkTriggers
    cardano_ledger_transition_config: TransitionConfig
    cardano_checkpoints: CheckpointsMap
    cardano_protocol_version: ProtVer


class CardanoProtocolInstantiationError(Exception):
    """Building the protocol parameters failed (genesis read, hash mismatch, credentials …).

    ``kind`` is the Haskell constructor name, e.g.
    ``"CardanoProtocolInstantiationShelleyGenesisReadError"``.

    Haskell: ``CardanoProtocolInstantiationError`` (Protocol/Cardano.hs:276-299).
    """

    def __init__(self, kind: str, detail: object) -> None:
        super().__init__(f"{kind}: {detail!r}")
        self.kind = kind
        self.detail = detail


def read_cardano_protocol_params(npc: NodeProtocolConfiguration) -> CardanoProtocolParams:
    """Read the genesis files (checking their hashes) and build :class:`CardanoProtocolParams`.

    Raises :class:`CardanoProtocolInstantiationError`.

    Haskell: ``mkSomeConsensusProtocolCardano`` (Protocol/Cardano.hs:63-270).
    """
    raise NotImplementedError(
        "read_cardano_protocol_params lands in m7.3.7-protocol-config-genesis"
    )
