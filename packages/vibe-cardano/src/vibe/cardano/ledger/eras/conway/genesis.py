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
(``parseCredential``, Credential.hs:170-190); ``Delegatee``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxCert.hs:401-409);
``DRepState`` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/DRep.hs:213-221).

The fields are the ledger's own types: credentials are
``vibe.cardano.ledger.core.credential`` values, the constitution and anchor
``ledger.eras.conway.governance.procedures``'s, the committee
``ledger.eras.conway.governance.state.Committee``, the ``delegs`` values
``Delegatee`` (``ledger.eras.conway.tx_cert``) and the ``initialDReps`` values
``DRepState`` (``ledger.eras.conway.state.vstate``, named in annotations only:
it is not a contract module), so the injection
(``ledger.eras.conway.transition``) uses them as they are. The typed values
equal Haskell's ``expectedConwayGenesis`` for
vendor/cardano-ledger/eras/conway/impl/test/data/conway-genesis.json
(Test/Cardano/Ledger/Conway/Genesis.hs:53-139; the golden test
``goldenConwayGenesisJSON``, GenesisSpec.hs:33-41).

Created by plan module m7.3.7 (rework plan §2.3 #10); m7.4.18 owns it
afterwards.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.core_types import Credential
from vibe.cardano.ledger.core.base_types import EpochInterval, NonNegativeInterval
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.plutus.cost_models import CostModel
from vibe.cardano.ledger.eras.conway.governance.procedures import Anchor, Constitution
from vibe.cardano.ledger.eras.conway.governance.state import Committee
from vibe.cardano.ledger.eras.conway.pparams import DRepVotingThresholds, PoolVotingThresholds
from vibe.cardano.ledger.eras.conway.tx_cert import Delegatee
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
    "UpgradeConwayPParams",
    "conway_genesis_from_json",
    "parse_credential",
]


def parse_credential(text: str) -> Credential:
    """``parseCredential`` (Credential.hs:173-190): ``keyHash-<hex>`` or ``scriptHash-<hex>``.

    ``T.splitOn "-"`` must give exactly two parts; the hash goes through
    ``hashFromTextAsHex`` (28 bytes).
    """
    from vibe.cardano.ledger.core._ledger_json import parse_credential_key

    return parse_credential_key(text)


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
    """``ConwayExtraConfig {cecDelegs, cecInitialDReps}`` (Genesis.hs:63-70, 78-103).

    ``cec_delegs`` is ``InjectionData (Credential Staking) Delegatee``,
    ``cec_initial_dreps`` ``InjectionData (Credential DRepRole) DRepState``.
    """

    cec_delegs: InjectionData
    cec_initial_dreps: InjectionData

    @classmethod
    def from_json(cls, v: object) -> ConwayExtraConfig:
        from vibe.cardano.ledger.eras.conway._genesis_json import conway_extra_config_from_json

        return conway_extra_config_from_json(v)


@dataclass(frozen=True, slots=True)
class ConwayGenesis:
    """The Conway genesis file, typed (Genesis.hs:105-112; ``cg*`` fields in snake_case).

    ``cg_delegs`` and ``cg_initial_dreps`` are ``ListMap``s, in key order.
    """

    cg_upgrade_pparams: UpgradeConwayPParams
    cg_constitution: Constitution
    cg_committee: Committee
    cg_delegs: tuple[tuple[Credential, Delegatee], ...]
    cg_initial_dreps: tuple[tuple[Credential, DRepState], ...]  # noqa: F821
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
