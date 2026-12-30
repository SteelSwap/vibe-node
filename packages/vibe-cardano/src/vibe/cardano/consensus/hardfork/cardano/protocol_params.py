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

Contract module (rework plan §2.2, S3b row), implemented by plan module 3.7
(m7.3.7-protocol-config-genesis). The genesis files are read and hash-checked
by ``vibe.cardano.node.protocol.cardano.read_genesis_files`` (the reading half
of ``mkSomeConsensusProtocolCardano``) and decoded by the typed genesis
decoders; the errors render as Haskell's ``Show`` and ``prettyError``
(verified against cardano-node 11.2.4, tests/conformance/vectors/node/genesis/).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from vibe.cardano.ledger.core.base_types import Nonce, ProtVer
from vibe.cardano.node.configuration import (
    NodeProtocolConfigurationCardano as NodeProtocolConfiguration,
)

if TYPE_CHECKING:
    from vibe.cardano.ledger.eras.conway.transition import ConwayTransitionConfig
    from vibe.cardano.node.protocol.shelley import ShelleyLeaderCredentials

__haskell_api__ = "Ouroboros.Consensus.Cardano.Node"

# --- Consumed contract types -------------------------------------------------
# Defined once by their owners (plan §2.2). ``TransitionConfig`` is Haskell's
# ``L.TransitionConfig L.LatestKnownEra``; ``LatestKnownEra`` is ``DijkstraEra``
# at the 11.2.4 ledger pin, but vibe's latest era is Conway (Dijkstra is the
# upgrade track, decision D1), so it is the Conway transition config.
# ``CheckpointsMap`` is block number -> header hash
# (``vibe.cardano.node.protocol.checkpoints``). ``ShelleyLeaderCredentials`` is
# the credential-loading contract's (m7.2.9).
#
# ``ByronGenesisConfig`` stays ``Any``: it is
# ``vibe.cardano.node.protocol.byron.ByronGenesisData`` (the fields of Byron's
# ``Genesis.Config`` the node uses, m7.3.7), defined in an implementation
# module that a contract may not import.
type ByronGenesisConfig = Any
type TransitionConfig = ConwayTransitionConfig
type CheckpointsMap = dict[int, bytes]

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
    "ByronSecurityParamZero",
    "ERA_PROT_VER_LOW",
    "cardano_protocol_version",
    "max_major_prot_ver",
    "read_cardano_protocol_params",
    "to_trigger_hard_fork",
]


CARDANO_PROTOCOL_VERSION = ProtVer(11, 6)
"""``cardanoProtocolVersion`` without experimental hard forks: ``ProtVer 11 6``.

The greatest protocol version the node declares it handles; Shelley-era
envelope checks reject headers whose major version exceeds it
(``ObsoleteNode``). Haskell: the field ``mkSomeConsensusProtocolCardano`` sets
(cardano-node 11.2.4 Protocol/Cardano.hs:63-265, its lines 192-194).
"""

CARDANO_PROTOCOL_VERSION_EXPERIMENTAL = ProtVer(12, 0)
"""``cardanoProtocolVersion`` with ``ExperimentalHardForksEnabled``: ``ProtVer 12 0``."""


def cardano_protocol_version(experimental_hard_forks_enabled: bool) -> ProtVer:
    """The node's declared protocol version, chosen as cardano-node 11.2.4 chooses it.

    Haskell: ``if npcExperimentalHardForksEnabled then ProtVer 12 0 else
    ProtVer 11 6`` in ``mkSomeConsensusProtocolCardano`` (Protocol/Cardano.hs:63-265, its
    lines 192-194).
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
    if isinstance(trigger, CardanoTriggerHardForkAtEpoch):
        return TriggerHardForkAtEpoch(trigger.epoch)
    return TriggerHardForkAtVersion(era_prot_ver_low)


ERA_PROT_VER_LOW: dict[str, int] = {
    "shelley": 2,
    "allegra": 3,
    "mary": 4,
    "alonzo": 5,
    "babbage": 7,
    "conway": 9,
    "dijkstra": 12,
}
"""``eraProtVerLow`` of each era's ``Era`` instance (cardano-ledger
``Cardano.Ledger.<Era>.Era``): the major version the default trigger waits for."""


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


#: ``prettyError`` prefixes (Protocol/Cardano.hs:301-317): the Shelley-based genesis
#: errors are prefixed, with Haskell's spacing ("Conway related : ").
_PRETTY_PREFIX = {
    "CardanoProtocolInstantiationShelleyGenesisReadError": "Shelley related: ",
    "CardanoProtocolInstantiationAlonzoGenesisReadError": "Alonzo related: ",
    "CardanoProtocolInstantiationConwayGenesisReadError": "Conway related : ",
    "CardanoProtocolInstantiationDijkstraGenesisReadError": "Dijkstra related : ",
}


class CardanoProtocolInstantiationError(Exception):
    """Building the protocol parameters failed (genesis read, hash mismatch, credentials …).

    ``kind`` is the Haskell constructor name, e.g.
    ``"CardanoProtocolInstantiationShelleyGenesisReadError"``; ``detail`` the
    wrapped error. ``str()`` is ``prettyError`` and :meth:`haskell_show` the
    derived ``Show``, the two lines cardano-node prints for it.

    Haskell: ``CardanoProtocolInstantiationError`` (Protocol/Cardano.hs:276-317).
    """

    def __init__(self, kind: str, detail: object) -> None:
        super().__init__(kind, detail)
        self.kind = kind
        self.detail = detail

    def haskell_show(self) -> str:
        show = getattr(self.detail, "haskell_show", None)
        inner = show() if show is not None else str(self.detail)
        return f"CardanoProtocolInstantiationError ({self.kind} ({inner}))"

    def __str__(self) -> str:
        return _PRETTY_PREFIX.get(self.kind, "") + str(self.detail)


class ByronSecurityParamZero(Exception):
    """The Byron genesis's ``k`` is 0.

    Haskell does not reject it while reading: ``fromByronBlockCount`` calls
    ``error`` when the consensus config is first forced
    (ouroboros-consensus-cardano src/byron/Ouroboros/Consensus/Byron/Ledger/
    Conversions.hs:45, ``nonZeroOr k (error …)``), so the node dies after the
    other genesis files have been read. vibe raises this at the end of
    :func:`read_cardano_protocol_params`, the same point in the reading order.
    """

    def __str__(self) -> str:
        return "Zero found while trying to construct a NonZero"


def max_major_prot_ver(params: CardanoProtocolParams) -> int:
    """``maxMajorProtVer = MaxMajorProtVer $ pvMajor cardanoProtocolVersion`` (Node.hs:588-589).

    Headers whose major protocol version exceeds it are ``ObsoleteNode``.
    """
    return params.cardano_protocol_version.major


def read_cardano_protocol_params(
    npc: NodeProtocolConfiguration, files: Any = None
) -> CardanoProtocolParams:
    """Read the genesis files (checking their hashes) and build :class:`CardanoProtocolParams`.

    ``files`` is the command line's ``ProtocolFilepaths`` (leader credentials).
    Raises :class:`CardanoProtocolInstantiationError` for a read, hash or
    decode error, then :class:`ByronSecurityParamZero` for a Byron ``k`` of 0.

    Haskell: ``mkSomeConsensusProtocolCardano`` (Protocol/Cardano.hs:63-270).
    """
    from vibe.cardano.node.protocol.cardano import read_genesis_files

    read = read_genesis_files(npc, files)
    return protocol_params_from_files(npc, read)


def protocol_params_from_files(npc: NodeProtocolConfiguration, read: Any) -> CardanoProtocolParams:
    """The ``CardanoProtocolParams`` record (Node.hs:471) from the read files.

    Haskell: as ``mkSomeConsensusProtocolCardano`` builds it (Protocol/Cardano.hs:63-265).
    """
    from vibe.cardano.ledger.eras.conway.transition import mk_transition_config
    from vibe.cardano.node.protocol.shelley import genesis_hash_to_praos_nonce

    hf = npc.hard_fork
    byron_cfg = npc.byron

    def trigger(epoch: int | None) -> CardanoHardForkTrigger:
        if epoch is None:
            return CardanoTriggerHardForkAtDefaultVersion()
        return CardanoTriggerHardForkAtEpoch(epoch)

    params = CardanoProtocolParams(
        byron_protocol_params=ProtocolParamsByron(
            byron_genesis=read.byron,
            byron_pbft_signature_threshold=byron_cfg.pbft_signature_thresh,
            byron_protocol_version=(
                byron_cfg.supported_protocol_version_major,
                byron_cfg.supported_protocol_version_minor,
                byron_cfg.supported_protocol_version_alt,
            ),
            # ``softwareVersion`` (ouroboros-consensus-cardano Byron/Node.hs:205).
            byron_software_version=("cardano-sl", 1),
            byron_leader_credentials=read.byron_credentials,
        ),
        shelley_based_protocol_params=ProtocolParamsShelleyBased(
            shelley_based_initial_nonce=genesis_hash_to_praos_nonce(read.shelley_hash),
            shelley_based_leader_credentials=read.shelley_leader_credentials,
        ),
        cardano_hard_fork_triggers=CardanoHardForkTriggers(
            shelley=trigger(hf.test_shelley_hard_fork_at_epoch),
            allegra=trigger(hf.test_allegra_hard_fork_at_epoch),
            mary=trigger(hf.test_mary_hard_fork_at_epoch),
            alonzo=trigger(hf.test_alonzo_hard_fork_at_epoch),
            babbage=trigger(hf.test_babbage_hard_fork_at_epoch),
            conway=trigger(hf.test_conway_hard_fork_at_epoch),
            dijkstra=trigger(hf.test_dijkstra_hard_fork_at_epoch),
        ),
        # ``mkLatestTransitionConfig shelley alonzo conway dijkstra``: vibe's
        # latest era is Conway, so the chain stops at Conway's link.
        cardano_ledger_transition_config=mk_transition_config(
            read.shelley, read.alonzo, read.conway
        ),
        cardano_checkpoints=read.checkpoints,
        cardano_protocol_version=cardano_protocol_version(hf.experimental_hard_forks_enabled),
    )
    if read.byron.k == 0:
        raise ByronSecurityParamZero()
    return params
