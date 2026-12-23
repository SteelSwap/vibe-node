"""The Conway genesis: the typed ``ConwayGenesis`` record and its JSON decoder.

Haskell: ``Cardano.Ledger.Conway.Genesis``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Genesis.hs,
cited as ``Genesis.hs``): ``ConwayExtraConfig`` (:87-103), ``ConwayGenesis``
(:105-112) and its ``FromJSON`` instance (:156-165); the upgrade parameters
``UpgradeConwayPParams`` and their ``FromJSON``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/PParams.hs:747-758,
1083-1096); ``Constitution`` and ``Committee``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Procedures.hs:656-662,
1025-1029); ``Anchor`` (BaseTypes.hs:1020-1024); ``FromJSONKey Credential``
(``parseCredential``, Credential.hs:170-190).

The values of ``delegs`` and ``initialDReps`` (``Delegatee`` and
``DRepState`` JSON) are kept as JSON values until m7.4.18, which injects
them; their keys are decoded (gap "Genesis files: injection payloads are not
schema-checked", docs/specs/gap-analysis.md).

Created by plan module m7.3.7 (rework plan §2.3 #10); m7.4.18 owns it
afterwards.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.ledger.core.base_types import EpochInterval, NonNegativeInterval, UnitInterval
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.plutus.cost_models import CostModel
from vibe.cardano.ledger.eras.conway.pparams import DRepVotingThresholds, PoolVotingThresholds
from vibe.cardano.ledger.eras.shelley.genesis import (
    InjectionData,
)

__haskell_api__ = "Cardano.Ledger.Conway.Genesis"


__all__ = [
    "Anchor",
    "Committee",
    "Constitution",
    "ConwayExtraConfig",
    "ConwayGenesis",
    "Credential",
    "UpgradeConwayPParams",
    "conway_genesis_from_json",
    "parse_credential",
]


@dataclass(frozen=True, order=True, slots=True)
class Credential:
    """``Credential kr``: ``KeyHashObj`` (``is_script = False``) or ``ScriptHashObj``.

    Haskell: ``Cardano.Ledger.Credential.Credential``; here only as a genesis
    key (``credToText``/``parseCredential``, Credential.hs:170-195).
    """

    is_script: bool
    hash: bytes


def parse_credential(text: str) -> Credential:
    """``parseCredential`` (Credential.hs:173-190): ``keyHash-<hex>`` or ``scriptHash-<hex>``.

    ``T.splitOn "-"`` must give exactly two parts; the hash goes through
    ``hashFromTextAsHex`` (28 bytes).
    """
    from vibe.cardano.ledger.eras.conway._genesis_json import parse_credential as impl

    return impl(text)


@dataclass(frozen=True, slots=True)
class Anchor:
    """``Anchor {anchorUrl, anchorDataHash}`` (BaseTypes.hs:1020-1024).

    ``url`` is the ``Url`` text (its JSON is the plain ``Text``, newtype-derived,
    BaseTypes.hs:675-677); ``data_hash`` the 32-byte ``SafeHash``.
    """

    url: str
    data_hash: bytes

    @classmethod
    def from_json(cls, v: object) -> Anchor:
        from vibe.cardano.ledger.eras.conway._genesis_json import anchor_from_json

        return anchor_from_json(v)


@dataclass(frozen=True, slots=True)
class Constitution:
    """``Constitution {constitutionAnchor, constitutionGuardrailsScriptHash}`` (Procedures.hs:1025-1029)."""

    anchor: Anchor
    guardrails_script_hash: bytes | None

    @classmethod
    def from_json(cls, v: object) -> Constitution:
        from vibe.cardano.ledger.eras.conway._genesis_json import constitution_from_json

        return constitution_from_json(v)


@dataclass(frozen=True, slots=True)
class Committee:
    """``Committee {committeeMembers, committeeThreshold}`` (Procedures.hs:656-662).

    ``members`` maps each cold credential to its expiry epoch (``Map``, so in
    key order).
    """

    members: dict[Credential, int]
    threshold: UnitInterval

    @classmethod
    def from_json(cls, v: object) -> Committee:
        from vibe.cardano.ledger.eras.conway._genesis_json import committee_from_json

        return committee_from_json(v)


@dataclass(frozen=True, slots=True)
class UpgradeConwayPParams:
    """The parameters Conway adds on top of Babbage's (``UpgradeConwayPParams Identity``).

    Haskell: PParams.hs:747-758; field names are the ``ucpp*`` fields in snake_case.
    """

    pool_voting_thresholds: PoolVotingThresholds
    drep_voting_thresholds: DRepVotingThresholds
    committee_min_size: int
    committee_max_term_length: EpochInterval
    gov_action_lifetime: EpochInterval
    gov_action_deposit: Coin
    drep_deposit: Coin
    drep_activity: EpochInterval
    min_fee_ref_script_cost_per_byte: NonNegativeInterval
    plutus_v3_cost_model: CostModel

    @classmethod
    def from_json(cls, v: object) -> UpgradeConwayPParams:
        from vibe.cardano.ledger.eras.conway._genesis_json import upgrade_conway_p_params_from_json

        return upgrade_conway_p_params_from_json(v)


@dataclass(frozen=True, slots=True)
class ConwayExtraConfig:
    """``ConwayExtraConfig {cecDelegs, cecInitialDReps}`` (Genesis.hs:87-103)."""

    delegs: InjectionData
    initial_dreps: InjectionData

    @classmethod
    def from_json(cls, v: object) -> ConwayExtraConfig:
        from vibe.cardano.ledger.eras.conway._genesis_json import conway_extra_config_from_json

        return conway_extra_config_from_json(v)


@dataclass(frozen=True, slots=True)
class ConwayGenesis:
    """The Conway genesis file, typed (Genesis.hs:105-112; ``cg*`` fields in snake_case).

    ``cg_delegs`` and ``cg_initial_dreps`` are ``ListMap``s (key order) whose
    values stay JSON (module docstring).
    """

    cg_upgrade_pparams: UpgradeConwayPParams
    cg_constitution: Constitution
    cg_committee: Committee
    cg_delegs: tuple[tuple[Credential, object], ...]
    cg_initial_dreps: tuple[tuple[Credential, object], ...]
    cg_extra_config: ConwayExtraConfig | None

    @classmethod
    def from_json(cls, v: object) -> ConwayGenesis:
        return conway_genesis_from_json(v)


def conway_genesis_from_json(v: object) -> ConwayGenesis:
    """``parseJSON :: ConwayGenesis`` (Genesis.hs:156-165), in Haskell's ``do`` order.

    The upgrade parameters are parsed from the same object
    (``parseJSON (Object obj)``), so their keys sit at the top level.
    """
    from vibe.cardano.ledger.eras.conway._genesis_json import conway_genesis_from_json as impl

    return impl(v)
