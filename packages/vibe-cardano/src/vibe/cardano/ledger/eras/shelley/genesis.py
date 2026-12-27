"""The Shelley genesis: the typed ``ShelleyGenesis`` record and its JSON decoder.

Haskell: ``Cardano.Ledger.Shelley.Genesis``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs,
cited as ``Genesis.hs``): ``ShelleyGenesis`` (:304-325), its ``FromJSON``
instance (:494-517), the legacy JSON form of the Shelley protocol parameters
(``LegacyJSONPParams``, :400-436), ``ShelleyGenesisStaking`` (:170-188,
526-531), ``ShelleyExtraConfig`` (:212-260) and ``NominalDiffTimeMicro``
(:262-298). ``validateGenesis`` (:718-761) is not ported: cardano-node's
Cardano protocol never calls it (Protocol/Cardano.hs reads the genesis files
and builds the protocol without validating them), so a node that did would
refuse files Haskell accepts.

:func:`shelley_genesis_from_json` mirrors the ``FromJSON`` instance field by
field, in the same order, with the same aeson messages and paths, so a file
Haskell refuses is refused here with the text cardano-node 11.2.4 prints
(goldens: tests/conformance/vectors/node/genesis/). The stake pool
parameters of ``staking.pools`` and ``extraConfig.stakePools`` are typed
``StakePoolParams`` (``vibe.cardano.ledger.core._ledger_json``). The ``initialFunds``
address keys are decoded (``decodeAddr``, m7.1.4) and kept as ``serialiseAddr``
of the decoded address; a negative coin is refused only when the funds are
injected (gap "Genesis files: initialFunds coins are checked only at
injection", docs/specs/gap-analysis.md).

The typed values equal Haskell's ``exampleShelleyGenesis`` for the Shelley
genesis golden (Shelley/Serialisation/Golden/Genesis.hs:192-285;
packages/vibe-cardano/tests/ledger/eras/test_genesis_examples.py).

Created by plan module m7.3.7 (rework plan §2.3 #10); m7.4.18 owns it
afterwards and injects it into the initial ledger state
(``vibe.cardano.ledger.eras.shelley.transition``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from typing import Any

from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core.base_types import (
    ActiveSlotCoeff,
    EpochInterval,
    Network,
    Nonce,
    NonNegativeInterval,
    PositiveUnitInterval,
    ProtVer,
    UnitInterval,
    mk_active_slot_coeff,
)
from vibe.cardano.ledger.core.coin import Coin, CoinPerByte, CompactCoin
from vibe.cardano.ledger.core.keys import GenDelegPair
from vibe.cardano.ledger.core.state.stake_pool import StakePoolParams

__haskell_api__ = "Cardano.Ledger.Shelley.Genesis"


__all__ = [
    "EmbeddedInjection",
    "GenDelegPair",
    "InjectionData",
    "InjectionFromFile",
    "NoInjection",
    "NominalDiffTimeMicro",
    "ShelleyExtraConfig",
    "ShelleyGenesis",
    "ShelleyGenesisPParams",
    "ShelleyGenesisStaking",
    "parse_utc_time",
    "shelley_genesis_from_json",
]


@dataclass(frozen=True, order=True, slots=True)
class NominalDiffTimeMicro:
    """A duration with microsecond resolution: ``newtype NominalDiffTimeMicro Micro``.

    ``micro`` is the ``Micro`` (``Fixed E6``) as an integer count of
    microseconds. JSON: aeson's ``Fixed`` instance, ``withScientific "Fixed"
    (pure . realToFrac)``: ``fromRational`` on ``Fixed`` floors, so
    ``0.0000001`` is 0 µs (Genesis.hs:262-268).
    """

    micro: int

    @property
    def seconds(self) -> Fraction:
        """``nominalDiffTimeMicroToSeconds`` as an exact rational."""
        return Fraction(self.micro, 1_000_000)

    @classmethod
    def from_json(cls, v: object) -> NominalDiffTimeMicro:
        from vibe.cardano.ledger.eras.shelley._genesis_json import (
            nominal_diff_time_micro_from_json,
        )

        return nominal_diff_time_micro_from_json(v)


def parse_utc_time(v: object) -> datetime:
    """``parseJSON :: UTCTime`` (``withText "UTCTime"`` and text-iso8601's ``utcTime``).

    ``FromJSON ShelleyGenesis`` reads ``systemStart`` with it, then ``forceUTCTime``
    (Genesis.hs:494-498); aeson and text-iso8601 are not vendored.

    The grammar and messages are :class:`_UtcTimeParser`'s. The fraction is
    kept to the microsecond (Python's resolution; Haskell keeps picoseconds:
    gap "Genesis files: systemStart below a microsecond",
    docs/specs/gap-analysis.md).
    """
    from vibe.cardano.ledger.eras.shelley._genesis_json import parse_utc_time as impl

    return impl(v)


@dataclass(frozen=True, slots=True)
class ShelleyGenesisPParams:
    """The Shelley protocol parameters as the genesis file gives them.

    Haskell: ``PParams ShelleyEra`` = ``ShelleyPParams Identity ShelleyEra``
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/PParams.hs:100-136),
    read through ``LegacyJSONPParams`` (Genesis.hs:400-422). Field names are
    the ``spp*`` record fields in snake_case.
    """

    tx_fee_per_byte: CoinPerByte
    tx_fee_fixed: CompactCoin
    max_bb_size: int
    max_tx_size: int
    max_bh_size: int
    key_deposit: CompactCoin
    pool_deposit: CompactCoin
    e_max: EpochInterval
    n_opt: int
    a0: NonNegativeInterval
    rho: UnitInterval
    tau: UnitInterval
    d: UnitInterval
    extra_entropy: Nonce
    protocol_version: ProtVer
    min_utxo_value: CompactCoin
    min_pool_cost: CompactCoin

    @classmethod
    def from_json(cls, v: object) -> ShelleyGenesisPParams:
        from vibe.cardano.ledger.eras.shelley._genesis_json import (
            shelley_genesis_p_params_from_json,
        )

        return shelley_genesis_p_params_from_json(v)


@dataclass(frozen=True, slots=True)
class ShelleyGenesisStaking:
    """Genesis stake pools and delegations (test networks).

    ``sgs_pools`` maps the pool key hash to its ``StakePoolParams``,
    ``sgs_stake`` a staking key hash to the pool key hash; both ``ListMap``s,
    in key order.

    Haskell: ``ShelleyGenesisStaking`` (Genesis.hs:169-188, 526-531).
    """

    sgs_pools: tuple[tuple[KeyHash, StakePoolParams], ...]
    sgs_stake: tuple[tuple[KeyHash, KeyHash], ...]

    @classmethod
    def from_json(cls, v: object) -> ShelleyGenesisStaking:
        from vibe.cardano.ledger.eras.shelley._genesis_json import (
            shelley_genesis_staking_from_json,
        )

        return shelley_genesis_staking_from_json(v)


@dataclass(frozen=True, slots=True)
class ShelleyExtraConfig:
    """``ShelleyExtraConfig``: streamed or embedded initial funds, pools, delegations.

    Haskell: Genesis.hs:212-260 (each field ``.:? ... .!= NoInjection``).
    """

    sec_initial_funds: InjectionData
    sec_stake_pools: InjectionData
    sec_stake_credentials: InjectionData

    @classmethod
    def from_json(cls, v: object) -> ShelleyExtraConfig:
        from vibe.cardano.ledger.eras.shelley._genesis_json import shelley_extra_config_from_json

        return shelley_extra_config_from_json(v)


@dataclass(frozen=True, slots=True)
class NoInjection:
    """Haskell ``NoInjection`` (Genesis.hs:797-798)."""


@dataclass(frozen=True, slots=True)
class InjectionFromFile:
    """``InjectionFromFile !FsPath !(Hash Blake2b_256 ByteString)`` (Genesis.hs:799-800).

    ``file`` is the ``FsPath`` segments, relative to the genesis file's directory
    (``shelleyGenesisFS``, cardano-node Protocol/Cardano.hs:156).
    """

    file: tuple[str, ...]
    hash: bytes


@dataclass(frozen=True, slots=True)
class EmbeddedInjection[K, V]:
    """``EmbeddedInjection !(ListMap k v)`` (Genesis.hs:801-802): pairs in key order."""

    data: tuple[tuple[K, V], ...]


type InjectionData = NoInjection | InjectionFromFile | EmbeddedInjection[Any, Any]


@dataclass(frozen=True, slots=True)
class ShelleyGenesis:
    """The Shelley genesis file, typed.

    Field names are the Haskell ``sg*`` record fields in snake_case
    (Genesis.hs:304-325). ``sg_security_param`` is the ``NonZero Word64`` as an
    ``int`` (never 0: the decoder refuses it), as ``Globals`` keeps it
    (``vibe.cardano.ledger.core.base_types.Globals``). ``sg_initial_funds`` maps
    address bytes to coins, in key order (``ListMap Addr Coin``).
    """

    sg_system_start: datetime
    sg_network_magic: int
    sg_network_id: Network
    sg_active_slots_coeff: PositiveUnitInterval
    sg_security_param: int
    sg_epoch_length: int
    sg_slots_per_kes_period: int
    sg_max_kes_evolutions: int
    sg_slot_length: NominalDiffTimeMicro
    sg_update_quorum: int
    sg_max_lovelace_supply: int
    sg_protocol_params: ShelleyGenesisPParams
    sg_gen_delegs: dict[KeyHash, GenDelegPair]
    sg_initial_funds: tuple[tuple[bytes, Coin], ...]
    sg_staking: ShelleyGenesisStaking
    sg_extra_config: ShelleyExtraConfig | None

    @property
    def sg_active_slot_coeff(self) -> ActiveSlotCoeff:
        """``sgActiveSlotCoeff = mkActiveSlotCoeff . sgActiveSlotsCoeff`` (Genesis.hs:349-350)."""
        return mk_active_slot_coeff(self.sg_active_slots_coeff)

    @classmethod
    def from_json(cls, v: object) -> ShelleyGenesis:
        return shelley_genesis_from_json(v)


def shelley_genesis_from_json(v: object) -> ShelleyGenesis:
    """``parseJSON :: ShelleyGenesis`` (Genesis.hs:494-517), every field in Haskell's order.

    Raises :class:`vibe.cardano.ledger.core._aeson.JsonParseError` with aeson's
    message and path (``eitherDecodeStrict'`` renders it with
    :func:`vibe.cardano.ledger.core._aeson.format_error`).
    """
    from vibe.cardano.ledger.eras.shelley._genesis_json import shelley_genesis_from_json as impl

    return impl(v)
