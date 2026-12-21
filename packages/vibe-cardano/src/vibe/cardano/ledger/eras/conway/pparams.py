"""Cardano.Ledger.Conway.PParams -- Conway protocol parameters and updates.

Contract module (M7 rework plan §2.2, S4a row; §2.3 conflict 18). The single
definition of ``ConwayPParams`` (``PParams ConwayEra``), ``PParamsUpdate``
(``PParamsUpdate ConwayEra``), ``PoolVotingThresholds`` and
``DRepVotingThresholds``. Serialization 1.9 consumes ``PParamsUpdate`` inside
``ParameterChange``; nobody keeps a copy.

Haskell: ``Cardano.Ledger.Conway.PParams``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/PParams.hs).

Haskell's higher-kinded ``ConwayPParams f era`` is two Python classes:
``f = Identity`` → :class:`ConwayPParams` (every field present) and
``f = StrictMaybe`` → :class:`PParamsUpdate` (every field optional, ``None`` =
``SNothing``; ``cppProtocolVersion`` is ``HKDNoUpdate`` so the update has no
such field). Field names are the Haskell record fields in snake_case.

Field types not owned here are string forward references to their owners'
contracts: ``CostModels`` (m7.5.0, ``vibe.cardano.ledger.core.plutus.cost_models``),
``Prices`` and ``OrdExUnits`` (``Cardano.Ledger.Plutus.ExUnits``; owner to be
settled by m7.4.2, see the PR). ``EpochInterval`` (``Word32``) is an ``int``.

Codecs, ``ppuWellFormed`` and the JSON instances are implemented by
m7.4.2-conway-pparams; here they are stubs.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import TYPE_CHECKING, Self

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import (
        NonNegativeInterval,
        ProtVer,
        UnitInterval,
    )
    from vibe.cardano.ledger.core.coin import CoinPerByte, CompactCoin

__haskell_api__ = "Cardano.Ledger.Conway.PParams"

__all__ = [
    "ConwayPParams",
    "DRepVotingThresholds",
    "PParamsUpdate",
    "PoolVotingThresholds",
    "pp_u_well_formed",
]

_STUB = "lands in m7.4.2-conway-pparams"


@dataclass(frozen=True, slots=True)
class PoolVotingThresholds:
    """``PoolVotingThresholds`` (PParams.hs:305-312): SPO vote thresholds."""

    pvt_motion_no_confidence: UnitInterval
    pvt_committee_normal: UnitInterval
    pvt_committee_no_confidence: UnitInterval
    pvt_hard_fork_initiation: UnitInterval
    pvt_p_p_security_group: UnitInterval

    def to_cbor(self) -> bytes:
        """``encCBOR``: a 5-element list in field order."""
        raise NotImplementedError(f"PoolVotingThresholds.to_cbor {_STUB}")

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        raise NotImplementedError(f"PoolVotingThresholds.from_cbor {_STUB}")


@dataclass(frozen=True, slots=True)
class DRepVotingThresholds:
    """``DRepVotingThresholds`` (PParams.hs:395-407): DRep vote thresholds."""

    dvt_motion_no_confidence: UnitInterval
    dvt_committee_normal: UnitInterval
    dvt_committee_no_confidence: UnitInterval
    dvt_update_to_constitution: UnitInterval
    dvt_hard_fork_initiation: UnitInterval
    dvt_p_p_network_group: UnitInterval
    dvt_p_p_economic_group: UnitInterval
    dvt_p_p_technical_group: UnitInterval
    dvt_p_p_gov_group: UnitInterval
    dvt_treasury_withdrawal: UnitInterval

    def to_cbor(self) -> bytes:
        """``encCBOR``: a 10-element list in field order."""
        raise NotImplementedError(f"DRepVotingThresholds.to_cbor {_STUB}")

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        raise NotImplementedError(f"DRepVotingThresholds.from_cbor {_STUB}")


@dataclass(frozen=True, slots=True)
class ConwayPParams:
    """``PParams ConwayEra`` = ``ConwayPParams Identity ConwayEra`` (PParams.hs:644-711).

    The parameter groups (economic/network/technical/gov, security) of each
    field are in the Haskell ``THKD ('PPGroups …)`` annotations.
    """

    cpp_tx_fee_per_byte: CoinPerByte
    cpp_tx_fee_fixed: CompactCoin
    cpp_max_b_b_size: int  # Word32
    cpp_max_tx_size: int  # Word32
    cpp_max_b_h_size: int  # Word16
    cpp_key_deposit: CompactCoin
    cpp_pool_deposit: CompactCoin
    cpp_e_max: int  # EpochInterval (Word32)
    cpp_n_opt: int  # Word16
    cpp_a0: NonNegativeInterval
    cpp_rho: UnitInterval
    cpp_tau: UnitInterval
    cpp_protocol_version: ProtVer
    cpp_min_pool_cost: CompactCoin
    cpp_coins_per_u_tx_o_byte: CoinPerByte
    cpp_cost_models: CostModels  # noqa: F821 (forward ref, see module docstring)
    cpp_prices: Prices  # noqa: F821 (forward ref, see module docstring)
    cpp_max_tx_ex_units: OrdExUnits  # noqa: F821 (forward ref, see module docstring)
    cpp_max_block_ex_units: OrdExUnits  # noqa: F821 (forward ref, see module docstring)
    cpp_max_val_size: int  # Word32
    cpp_collateral_percentage: int  # Word16
    cpp_max_collateral_inputs: int  # Word16
    cpp_pool_voting_thresholds: PoolVotingThresholds
    cpp_d_rep_voting_thresholds: DRepVotingThresholds
    cpp_committee_min_size: int  # Word16
    cpp_committee_max_term_length: int  # EpochInterval
    cpp_gov_action_lifetime: int  # EpochInterval
    cpp_gov_action_deposit: CompactCoin
    cpp_d_rep_deposit: CompactCoin
    cpp_d_rep_activity: int  # EpochInterval
    cpp_min_fee_ref_script_cost_per_byte: NonNegativeInterval

    def to_cbor(self) -> bytes:
        """``encCBOR``: the 31-element array in field order."""
        raise NotImplementedError(f"ConwayPParams.to_cbor {_STUB}")

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        """``decCBOR`` of the 31-element array."""
        raise NotImplementedError(f"ConwayPParams.from_cbor {_STUB}")

    def apply_pp_update(self, ppu: PParamsUpdate) -> ConwayPParams:
        """``applyPPUpdates``: overwrite every field the update sets."""
        raise NotImplementedError(f"ConwayPParams.apply_pp_update {_STUB}")


@dataclass(frozen=True, slots=True)
class PParamsUpdate:
    """``PParamsUpdate ConwayEra`` = ``ConwayPParams StrictMaybe ConwayEra``.

    Same fields as :class:`ConwayPParams` minus ``cpp_protocol_version``; each
    is ``None`` (``SNothing``) unless the update sets it. CBOR is a map keyed
    by the parameter's update tag.
    """

    cpp_tx_fee_per_byte: CoinPerByte | None = None
    cpp_tx_fee_fixed: CompactCoin | None = None
    cpp_max_b_b_size: int | None = None
    cpp_max_tx_size: int | None = None
    cpp_max_b_h_size: int | None = None
    cpp_key_deposit: CompactCoin | None = None
    cpp_pool_deposit: CompactCoin | None = None
    cpp_e_max: int | None = None
    cpp_n_opt: int | None = None
    cpp_a0: NonNegativeInterval | None = None
    cpp_rho: UnitInterval | None = None
    cpp_tau: UnitInterval | None = None
    cpp_min_pool_cost: CompactCoin | None = None
    cpp_coins_per_u_tx_o_byte: CoinPerByte | None = None
    cpp_cost_models: CostModels | None = None  # noqa: F821 (forward ref, see module docstring)
    cpp_prices: Prices | None = None  # noqa: F821 (forward ref, see module docstring)
    cpp_max_tx_ex_units: OrdExUnits | None = None  # noqa: F821 (forward ref, see module docstring)
    cpp_max_block_ex_units: OrdExUnits | None = None  # noqa: F821 (forward ref, see module docstring)
    cpp_max_val_size: int | None = None
    cpp_collateral_percentage: int | None = None
    cpp_max_collateral_inputs: int | None = None
    cpp_pool_voting_thresholds: PoolVotingThresholds | None = None
    cpp_d_rep_voting_thresholds: DRepVotingThresholds | None = None
    cpp_committee_min_size: int | None = None
    cpp_committee_max_term_length: int | None = None
    cpp_gov_action_lifetime: int | None = None
    cpp_gov_action_deposit: CompactCoin | None = None
    cpp_d_rep_deposit: CompactCoin | None = None
    cpp_d_rep_activity: int | None = None
    cpp_min_fee_ref_script_cost_per_byte: NonNegativeInterval | None = None

    def is_empty(self) -> bool:
        """``ppu == emptyPParamsUpdate``: no field set."""
        return all(getattr(self, f.name) is None for f in fields(self))

    def to_cbor(self) -> bytes:
        """``encCBOR``: map from update tag to value, set fields only."""
        raise NotImplementedError(f"PParamsUpdate.to_cbor {_STUB}")

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        raise NotImplementedError(f"PParamsUpdate.from_cbor {_STUB}")


def pp_u_well_formed(pv: ProtVer, ppu: PParamsUpdate) -> bool:
    """``ppuWellFormed``: the GOV-rule well-formedness check of a parameter update.

    Haskell: Cardano.Ledger.Conway.PParams.ppuWellFormed (ConwayEraPParams
    ConwayEra instance, PParams.hs:935-962), including the PV ≥ 11 ``nOpt``
    gate and the bootstrap-phase ``coinsPerUTxOByte`` gate.
    """
    raise NotImplementedError(f"pp_u_well_formed {_STUB}")
