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
(goldens: tests/conformance/vectors/node/genesis/). Two parts are kept as
JSON values, not decoded, until their owners land (gap "Genesis files:
injection payloads are not schema-checked", docs/specs/gap-analysis.md):
the address keys of ``initialFunds`` are checked as hex only (``decodeAddr``
is m7.1.4's) and the stake-pool parameters of ``staking.pools`` and
``extraConfig.stakePools`` stay raw (``StakePoolParams`` JSON, m7.4.18).

Created by plan module m7.3.7 (rework plan §2.3 #10); m7.4.18 owns it
afterwards and adds the injection into the initial ledger state.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from typing import Any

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
class GenDelegPair:
    """``GenDelegPair {genDelegKeyHash, genDelegVrfHash}``: a genesis delegate.

    Haskell: ``Cardano.Ledger.Hashes.GenDelegPair``; JSON ``delegate`` and
    ``vrf`` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Hashes.hs:267-272).
    """

    delegate: bytes
    vrf: bytes

    @classmethod
    def from_json(cls, v: object) -> GenDelegPair:
        from vibe.cardano.ledger.eras.shelley._genesis_json import gen_deleg_pair_from_json

        return gen_deleg_pair_from_json(v)


@dataclass(frozen=True, slots=True)
class ShelleyGenesisStaking:
    """Genesis stake pools and delegations (test networks).

    ``pools`` maps the pool key hash to its ``StakePoolParams`` (kept as JSON),
    ``stake`` a staking key hash to the pool key hash; both in key order.

    Haskell: ``ShelleyGenesisStaking`` (Genesis.hs:170-188, 526-531).
    """

    pools: tuple[tuple[bytes, object], ...]
    stake: tuple[tuple[bytes, bytes], ...]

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

    initial_funds: InjectionData
    stake_pools: InjectionData
    stake_credentials: InjectionData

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
    (``shelleyGenesisFS``, cardano-node Protocol/Cardano.hs:157-159).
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
    sg_gen_delegs: dict[bytes, GenDelegPair]
    sg_initial_funds: tuple[tuple[bytes, Coin], ...]
    sg_staking: ShelleyGenesisStaking
    sg_extra_config: ShelleyExtraConfig | None

    @property
    def sg_active_slot_coeff(self) -> ActiveSlotCoeff:
        """``sgActiveSlotCoeff = mkActiveSlotCoeff . sgActiveSlotsCoeff`` (Genesis.hs:342-343)."""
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
