"""Per-era parameters of the hard fork history: epoch size, slot length, safe zone.

Haskell: ``Ouroboros.Consensus.HardFork.History.EraParams``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/HardFork/History/EraParams.hs): ``EraParams`` (:140-149),
``defaultEraParams`` (:162-177), ``SafeZone`` (:180-194) and the ``Serialise``
instances (:216-279). ``GenesisWindow`` is ``Ouroboros.Consensus.Block.Abstract``
(.../Block/Abstract.hs:344-346); ``PerasRoundLength`` is
``Ouroboros.Consensus.Peras.Params`` (.../Peras/Params.hs:107-111).

Peras fields exist only so the CBOR matches 11.2.4: every Cardano era has
``eraPerasRoundLength = NoPerasEnabled`` (``None`` here). Peras behaviour is NEW
(rework plan §7.2).

Contract module (rework plan §2.2, S3b row). Implementation: plan module 3.4
(m7.3.4-hfc-history).
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.consensus.blockchain_time import SlotLength

__haskell_api__ = "Ouroboros.Consensus.HardFork.History.EraParams"

__all__ = [
    "EraParams",
    "SafeZone",
    "StandardSafeZone",
    "UNSAFE_INDEFINITE_SAFE_ZONE",
    "UnsafeIndefiniteSafeZone",
    "decode_era_params",
    "default_era_params",
    "encode_era_params",
]


@dataclass(frozen=True, slots=True)
class StandardSafeZone:
    """The next hard fork cannot happen within ``safe_from_tip`` slots of the ledger tip.

    Haskell: ``StandardSafeZone !Word64`` (EraParams.hs:180-194). On the wire it
    is ``[0, safe_from_tip, [0]]``; the trailing ``[0]`` is the obsolete
    ``safeBeforeEpoch`` kept for backward compatibility (EraParams.hs:216-251).
    """

    safe_from_tip: int


@dataclass(frozen=True, slots=True)
class UnsafeIndefiniteSafeZone:
    """Pretend the transition to the next era never happens (wire ``[1]``).

    Haskell: ``UnsafeIndefiniteSafeZone`` (EraParams.hs:180-194).
    """


UNSAFE_INDEFINITE_SAFE_ZONE = UnsafeIndefiniteSafeZone()

type SafeZone = StandardSafeZone | UnsafeIndefiniteSafeZone
"""Haskell ``SafeZone`` (EraParams.hs:180-194)."""


@dataclass(frozen=True, slots=True)
class EraParams:
    """Parameters that are fixed for the whole of one era.

    ``era_epoch_size`` is ``EpochSize`` (slots per epoch), ``era_genesis_win``
    the ``GenesisWindow`` in slots, ``era_peras_round_length`` the
    ``PerasEnabled PerasRoundLength`` (``None`` = ``NoPerasEnabled``, the value
    for every Cardano era in 11.2.4).

    Haskell: ``Ouroboros.Consensus.HardFork.History.EraParams.EraParams``
    (EraParams.hs:140-149). CBOR: a list of 4 (``NoPerasEnabled``) or 5 fields
    (EraParams.hs:253-279).
    """

    era_epoch_size: int
    era_slot_length: SlotLength
    era_safe_zone: SafeZone
    era_genesis_win: int
    era_peras_round_length: int | None = None


def default_era_params(k: int, slot_length: SlotLength, peras_enabled: bool = False) -> EraParams:
    """``defaultEraParams``: epoch size ``10k``, safe zone ``2k``, genesis window ``2k``.

    These are the Byron-era values; Shelley-based eras compute theirs from the
    Shelley genesis (``shelleyEraParams``, plan module 3.7).

    Haskell: ``defaultEraParams`` (EraParams.hs:162-177).
    """
    raise NotImplementedError("default_era_params lands in m7.3.4-hfc-history")


def encode_era_params(params: EraParams) -> bytes:
    """``Serialise EraParams`` encode (EraParams.hs:253-268); 4 fields when Peras is off."""
    raise NotImplementedError("encode_era_params lands in m7.3.4-hfc-history")


def decode_era_params(data: bytes) -> EraParams:
    """``Serialise EraParams`` decode: a list of 4 or 5 fields (EraParams.hs:269-279).

    A ``SafeZone`` whose obsolete ``safeBeforeEpoch`` is ``[1, epoch]`` is
    accepted and the epoch dropped, as Haskell's ``decodeSafeBeforeEpoch``
    (EraParams.hs:244-251).
    """
    raise NotImplementedError("decode_era_params lands in m7.3.4-hfc-history")
