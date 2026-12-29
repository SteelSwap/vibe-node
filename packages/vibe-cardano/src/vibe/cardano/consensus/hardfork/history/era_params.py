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

Implemented by plan module 3.4 (m7.3.4-hfc-history); verified against the
N2C ``LedgerConfig`` golden and Haskell's own decoder verdicts from the
``hfc-history`` exporter (``infra/ledger-oracle/hfc-history``; replay in
tests/conformance/consensus/test_hfc_history_replay.py).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoding import MIN_VERSION, Decoder, DecoderErrorCustom
from vibe.cardano.consensus.blockchain_time import (
    SlotLength,
    slot_length_from_millisec,
    slot_length_to_millisec,
)

# The CBOR reader and the encoder (vibe.cardano.binary.reader / .encoder) are not
# contract modules, so the codecs import them when they run (plan §2.1).

__haskell_api__ = "Ouroboros.Consensus.HardFork.History.EraParams"

__all__ = [
    "EraParams",
    "SafeZone",
    "StandardSafeZone",
    "UNSAFE_INDEFINITE_SAFE_ZONE",
    "UnsafeIndefiniteSafeZone",
    "deserialise_or_fail",
    "decode_era_params",
    "decode_era_params_from",
    "decode_safe_zone_from",
    "decode_slot_length_from",
    "default_era_params",
    "encode_era_params",
    "encode_era_params_into",
    "encode_safe_zone_into",
    "encode_slot_length_into",
]


@dataclass(frozen=True, slots=True)
class StandardSafeZone:
    """The next hard fork cannot happen within ``safe_from_tip`` slots of the ledger tip.

    Haskell: ``StandardSafeZone !Word64`` (EraParams.hs:180-194). On the wire it
    is ``[0, safe_from_tip, [0]]``; the trailing ``[0]`` is the obsolete
    ``safeBeforeEpoch`` kept for backward compatibility (``Serialise SafeZone`` and
    ``encodeSafeBeforeEpoch``, EraParams.hs:216-251).
    """

    safe_from_tip: int


@dataclass(frozen=True, slots=True)
class UnsafeIndefiniteSafeZone:
    """Pretend the transition to the next era never happens (wire ``[1]``).

    Haskell: ``UnsafeIndefiniteSafeZone`` (EraParams.hs:180-208).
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

    With Peras enabled the round length is ``2k`` (it must divide the epoch
    size). These are the Byron-era values; Shelley-based eras compute theirs
    from the Shelley genesis (``shelleyEraParams``, plan module 3.7).

    Haskell: ``defaultEraParams`` (EraParams.hs:162-177).
    """
    return EraParams(
        era_epoch_size=k * 10,
        era_slot_length=slot_length,
        era_safe_zone=StandardSafeZone(k * 2),
        era_genesis_win=k * 2,
        era_peras_round_length=k * 2 if peras_enabled else None,
    )


# ---------------------------------------------------------------------------
# Serialisation (EraParams.hs:216-279). ``Serialise`` (cborg), not versioned.
# ---------------------------------------------------------------------------


def _serialise(write: Callable[[Any], None]) -> bytes:
    """``Codec.Serialise.serialise``: the bytes ``write`` puts on the binary ``Encoder``.

    ``Serialise`` encodings are cborg ``Encoding``s and carry no version; none of
    the tokens written here reads the encoder's, so any version gives the same bytes.
    """
    from vibe.cardano.binary.encoder import Encoder

    e = Encoder(MIN_VERSION)
    write(e)
    return e.result()


def encode_safe_zone_into(buf: bytearray, zone: SafeZone) -> None:
    """``Serialise SafeZone`` encode (EraParams.hs:216-230).

    ``StandardSafeZone n`` is ``[0, n, [0]]``: the trailing ``[0]`` is
    ``encodeSafeBeforeEpoch`` (EraParams.hs:240-242), kept for backward
    compatibility (ouroboros-network#2646). ``UnsafeIndefiniteSafeZone`` is ``[1]``.
    """

    def write(e: Any) -> None:
        if isinstance(zone, StandardSafeZone):
            e.encode_list_len(3)
            e.encode_word8(0)
            e.encode_word64(zone.safe_from_tip)
            e.encode_list_len(1)  # encodeSafeBeforeEpoch (EraParams.hs:240-242)
            e.encode_word8(0)
        else:
            e.encode_list_len(1)
            e.encode_word8(1)

    buf += _serialise(write)


def decode_safe_zone_from(r: Decoder) -> SafeZone:
    """``Serialise SafeZone`` decode (EraParams.hs:216-237).

    The obsolete field is read by ``decodeSafeBeforeEpoch`` (EraParams.hs:244-251).

    ``(3, 0)`` is a standard zone followed by the obsolete ``safeBeforeEpoch``,
    which is ``[0]`` (``NoLowerBound``) or ``[1, epoch]`` (the epoch is
    dropped); ``(1, 1)`` is the indefinite zone; anything else fails.
    """
    size = r.decode_list_len()
    tag = r.decode_word8()
    if (size, tag) == (3, 0):
        safe_from_tip = r.decode_word64()
        before_size = r.decode_list_len()
        before_tag = r.decode_word8()
        if (before_size, before_tag) == (1, 0):
            pass
        elif (before_size, before_tag) == (2, 1):
            r.decode_word64()  # decode @EpochNo, discarded
        else:
            r.fail(f"SafeBeforeEpoch: invalid size and tag {(before_size, before_tag)}")
        return StandardSafeZone(safe_from_tip)
    if (size, tag) == (1, 1):
        return UNSAFE_INDEFINITE_SAFE_ZONE
    r.fail(f"SafeZone: invalid size and tag {(size, tag)}")


def encode_slot_length_into(buf: bytearray, slot_length: SlotLength) -> None:
    """``Serialise SlotLength``: the length in whole milliseconds, truncated.

    Haskell: ``toCBOR = toCBOR . slotLengthToMillisec`` (an ``Integer``;
    cardano-slotting Cardano/Slotting/Time.hs:125-126, 156-165).
    """
    ms = slot_length_to_millisec(slot_length)
    buf += _serialise(lambda e: e.encode_integer(ms))


def decode_slot_length_from(r: Decoder) -> SlotLength:
    """``fromCBOR = slotLengthFromMillisec <$> fromCBOR`` (Time.hs:129-130): an ``Integer`` of ms."""
    return slot_length_from_millisec(r.decode_integer())


def encode_era_params_into(buf: bytearray, params: EraParams) -> None:
    """``Serialise EraParams`` encode (EraParams.hs:253-268)."""
    peras = params.era_peras_round_length

    def head(e: Any) -> None:
        e.encode_list_len(4 if peras is None else 5)
        e.encode_word64(params.era_epoch_size)

    def tail(e: Any) -> None:
        e.encode_word64(params.era_genesis_win)
        if peras is not None:
            e.encode_word64(peras)

    buf += _serialise(head)
    encode_slot_length_into(buf, params.era_slot_length)
    encode_safe_zone_into(buf, params.era_safe_zone)
    buf += _serialise(tail)


def decode_era_params_from(r: Decoder) -> EraParams:
    """``Serialise EraParams`` decode (EraParams.hs:253-279).

    As in Haskell, the four common fields are decoded before the list length
    is checked: 4 means ``NoPerasEnabled``, 5 reads the round length, any other
    length fails (``DecoderErrorCustom "EraParams" "unexpected list length"``).
    """
    n = r.decode_list_len()
    epoch_size = r.decode_word64()
    slot_length = decode_slot_length_from(r)
    safe_zone = decode_safe_zone_from(r)
    genesis_win = r.decode_word64()
    if n == 4:
        peras: int | None = None
    elif n == 5:
        peras = r.decode_word64()
    else:
        raise DecoderErrorCustom("EraParams", "unexpected list length")
    return EraParams(epoch_size, slot_length, safe_zone, genesis_win, peras)


def encode_era_params(params: EraParams) -> bytes:
    """``Serialise EraParams`` encode (EraParams.hs:253-268); 4 fields when Peras is off."""
    buf = bytearray()
    encode_era_params_into(buf, params)
    return bytes(buf)


def decode_era_params(data: bytes) -> EraParams:
    """``Serialise EraParams`` decode: a list of 4 or 5 fields (EraParams.hs:253-279).

    A ``SafeZone`` whose obsolete ``safeBeforeEpoch`` is ``[1, epoch]`` is
    accepted and the epoch dropped, as Haskell's ``decodeSafeBeforeEpoch``
    (EraParams.hs:244-251). Trailing bytes are ignored, as ``deserialiseOrFail``
    ignores them.
    """
    return deserialise_or_fail(data, decode_era_params_from)


def deserialise_or_fail[A](data: bytes, decoder: Callable[[Decoder], A]) -> A:
    """Run ``decoder`` over the start of ``data``; bytes after the value are ignored.

    Haskell: ``Codec.Serialise.deserialiseOrFail``
    (vendor/serialise/serialise/src/Codec/Serialise.hs:134-143), which is how
    ``Serialise`` values are read back from a whole bytestring. Its ``supplyAllInput``
    returns ``Right x`` on ``Done`` whatever input is left, so it does not reject
    trailing bytes: the hfc-history exporter's ``whole_ok`` verdicts
    (tests/conformance/vectors/consensus/hfc-history/codec.jsonl) accept
    ``Bound`` and ``Summary`` inputs with a trailing ``00``. Malformed or
    truncated values still fail with the decoder's error.
    """
    from vibe.cardano.binary.reader import CborReader

    return decoder(CborReader(data))
