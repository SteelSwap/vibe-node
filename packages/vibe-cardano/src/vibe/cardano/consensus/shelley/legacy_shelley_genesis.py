"""``CompactGenesis`` and its 15-field CBOR: the ``GetGenesisConfig`` result (m7.8.13a).

Haskell, ouroboros-consensus 88ae3dbc, ``O`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley:

* ``newtype CompactGenesis`` and ``compactGenesis`` (O/Ledger/Config.hs:119-147):
  the Shelley genesis with ``sgInitialFunds``, ``sgStaking`` and
  ``sgExtraConfig`` erased;
* ``encodeShelleyGenesisNoExtraConfig``/``decodeShelleyGenesisNoExtraConfig``
  and ``activeSlotsCoeffEncCBOR``/``activeSlotsCoeffDecCBOR``
  (O/Ledger/Query/LegacyShelleyGenesis.hs:23-95), the 15-field record of
  cardano-ledger-shelley 1.18, written and read at ``shelleyProtVer`` (2).

The fields are the ledger's ``ShelleyGenesis`` (cardano-ledger 8af7a3a9,
vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs:304-325),
each through its ``EncCBOR``/``DecCBOR`` at version 2: ``UTCTime``
(cardano-ledger-binary Encoder.hs:549-557, Decoder.hs:1312-1325),
``Network`` (BaseTypes.hs:897-915), ``NonZero Word64`` (NonZero.hs:102-103),
``NominalDiffTimeMicro`` (``Micro`` = ``Fixed E6``, its ``Integer``;
Genesis.hs:262-266, EncCBOR.hs:187), ``PParams ShelleyEra``, ``Map``,
``ListMap`` (libs/cardano-data/src/Data/ListMap.hs:77-89) and
``ShelleyGenesisStaking`` (Genesis.hs:198-207).

``decodeShelleyGenesisNoExtraConfig`` decodes non-empty ``sgInitialFunds`` and
``sgStaking`` (and ``compactGenesis`` then drops them); vibe's ``Addr`` and
``StakePoolParams`` decoders are m7.1.4b's, so a non-empty one raises
``NotImplementedError`` here. A Haskell server never sends one: its answer is
``compactGenesis`` of the genesis, which empties both (gap entry
"LocalStateQuery Shelley results whose leaf codecs come from libraries outside
the pins", docs/specs/gaps/miniprotocols_n2c.md).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from vibe.cardano.binary.decoder import decode_map, decode_rational, decode_record_named
from vibe.cardano.binary.decoding import Decoder, DecoderErrorCustom, Version
from vibe.cardano.binary.encoder import Encoder, encode_map
from vibe.cardano.consensus.blockchain_time import SystemStart
from vibe.cardano.consensus.ledger.query_result import (
    UTCTime,
    decode_utc_time,
    encode_utc_time_into,
    utc_time_of_system_start,
)
from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core._aeson import show_rational
from vibe.cardano.ledger.core.base_types import Network, NonZero, PositiveUnitInterval
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.keys import GenDelegPair
from vibe.cardano.ledger.core.state_codec import _dec_gen_deleg_pair, dec_key_hash
from vibe.cardano.ledger.eras.shelley.api.byron_translation import shelley_pparams_from_genesis
from vibe.cardano.ledger.eras.shelley.genesis import (
    NominalDiffTimeMicro,
    ShelleyGenesis,
    ShelleyGenesisStaking,
)
from vibe.cardano.ledger.eras.shelley.pparams import ShelleyPParams

__all__ = [
    "CompactGenesis",
    "ShelleyGenesisStaking",
    "compact_genesis",
    "decode_shelley_genesis_no_extra_config",
    "encode_shelley_genesis_no_extra_config",
]

SHELLEY_PROT_VER = Version(2)
"""``shelleyProtVer = natVersion @2`` (cardano-ledger-binary Version.hs:166-167)."""

_FIELDS = 15
_OWNER = "m7.1.4b"


@dataclass(frozen=True, slots=True)
class CompactGenesis:
    """``newtype CompactGenesis = CompactGenesis {getCompactGenesis :: ShelleyGenesis}`` (Config.hs:133-137).

    The 15 fields of the 15-field record, in Haskell's order; ``sgExtraConfig``
    is not one of them (``compactGenesis`` erases it and the 15-field codec
    never carries it). ``sg_system_start`` is the exact ``UTCTime``
    (picoseconds), ``sg_security_param`` the ``NonZero Word64`` as a positive
    ``int``, ``sg_protocol_params`` the ``PParams ShelleyEra`` record,
    ``sg_initial_funds`` the ``ListMap Addr Coin`` as (address bytes, coin)
    pairs.
    """

    sg_system_start: UTCTime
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
    sg_protocol_params: ShelleyPParams
    sg_gen_delegs: Mapping[KeyHash, GenDelegPair]
    sg_initial_funds: tuple[tuple[bytes, Coin], ...]
    sg_staking: ShelleyGenesisStaking


_EMPTY_STAKING = ShelleyGenesisStaking((), ())
"""``emptyGenesisStaking`` (Genesis.hs:210-211)."""


def compact_genesis(g: ShelleyGenesis) -> CompactGenesis:
    """``compactGenesis`` (Config.hs:140-147): ``sgInitialFunds = mempty``, ``sgStaking = emptyGenesisStaking``.

    ``sgExtraConfig = SNothing`` is the field's absence. The start converts
    exactly (``utc_time_of_system_start``); the parameters become the
    ``ShelleyPParams`` record (``shelley_pparams_from_genesis``).
    """
    return CompactGenesis(
        sg_system_start=utc_time_of_system_start(SystemStart(g.sg_system_start)),
        sg_network_magic=g.sg_network_magic,
        sg_network_id=g.sg_network_id,
        sg_active_slots_coeff=g.sg_active_slots_coeff,
        sg_security_param=g.sg_security_param,
        sg_epoch_length=g.sg_epoch_length,
        sg_slots_per_kes_period=g.sg_slots_per_kes_period,
        sg_max_kes_evolutions=g.sg_max_kes_evolutions,
        sg_slot_length=g.sg_slot_length,
        sg_update_quorum=g.sg_update_quorum,
        sg_max_lovelace_supply=g.sg_max_lovelace_supply,
        sg_protocol_params=shelley_pparams_from_genesis(g.sg_protocol_params),
        sg_gen_delegs=g.sg_gen_delegs,
        sg_initial_funds=(),
        sg_staking=_EMPTY_STAKING,
    )


# ---------------------------------------------------------------------------
# Field codecs at shelleyProtVer
# ---------------------------------------------------------------------------


def _encode_gen_deleg_pair(e: Encoder, g: GenDelegPair) -> None:
    """``EncCBOR GenDelegPair``: ``[delegate key hash, vrf key hash]`` (libs/cardano-ledger-core Hashes.hs:248-258)."""
    e.encode_list_len(2)
    e.encode_bytes(g.key_hash)
    e.encode_bytes(g.vrf_hash)


def _empty_list_map(e: Encoder, what: str, pairs: tuple[object, ...]) -> None:
    """``EncCBOR (ListMap k v)``: ``encodeMapLen n`` then the pairs (ListMap.hs:86-89); empty only here."""
    if pairs:
        raise NotImplementedError(
            f"{_OWNER}: encoding a non-empty {what} needs the Addr/StakePoolParams codecs "
            "(compactGenesis always empties it)"
        )
    e.encode_map_len(0)


def _decode_empty_list_map(d: Decoder, what: str) -> tuple[()]:
    """``DecCBOR (ListMap k v)``: ``decodeMapLen`` (definite) then the pairs (ListMap.hs:77-84)."""
    n = d.decode_map_len()
    if n:
        raise NotImplementedError(
            f"{_OWNER}: decoding a non-empty {what} needs the Addr/StakePoolParams decoders"
        )
    return ()


def _encode_active_slots_coeff(e: Encoder, f: PositiveUnitInterval) -> None:
    """``activeSlotsCoeffEncCBOR = enforceEncodingVersion shelleyProtVer . encCBOR . unboundRational``.

    ``encCBOR :: Rational`` at version 2 is the untagged ``[n, d]``
    (LegacyShelleyGenesis.hs:86-87).
    """
    r = f.unbound_rational()
    e.encode_list_len(2)
    e.encode_integer(r.numerator)
    e.encode_integer(r.denominator)


def _decode_active_slots_coeff(d: Decoder) -> PositiveUnitInterval:
    """``activeSlotsCoeffDecCBOR`` (LegacyShelleyGenesis.hs:89-95).

    ``decodeRational`` at ``shelleyProtVer`` (untagged, zero denominator
    refused), then ``boundRational``; out of ``(0, 1]`` it is
    ``DecoderErrorCustom "ActiveSlotsCoeff (PositiveUnitInterval)" (show r)``.
    """
    r = d.enforce_decoder_version(SHELLEY_PROT_VER, decode_rational)  # type: ignore[attr-defined]
    u = PositiveUnitInterval.bound_rational(r)
    if u is None:
        raise DecoderErrorCustom("ActiveSlotsCoeff (PositiveUnitInterval)", show_rational(r))
    return u


def _encode_body(e: Encoder, g: CompactGenesis) -> None:
    e.encode_list_len(_FIELDS)
    encode_utc_time_into(e, g.sg_system_start)
    e.encode_word32(g.sg_network_magic)
    g.sg_network_id.enc_cbor(e)
    _encode_active_slots_coeff(e, g.sg_active_slots_coeff)
    e.encode_word64(g.sg_security_param)
    e.encode_word64(g.sg_epoch_length)  # unEpochSize
    e.encode_word64(g.sg_slots_per_kes_period)
    e.encode_word64(g.sg_max_kes_evolutions)
    e.encode_integer(g.sg_slot_length.micro)
    e.encode_word64(g.sg_update_quorum)
    e.encode_word64(g.sg_max_lovelace_supply)
    g.sg_protocol_params.enc_cbor(e)
    encode_map(e, lambda e, k: e.encode_bytes(k), _encode_gen_deleg_pair, dict(g.sg_gen_delegs))
    _empty_list_map(e, "sgInitialFunds", g.sg_initial_funds)
    # EncCBOR ShelleyGenesisStaking: encodeListLen 2 <> pools <> stake (Genesis.hs:198-200).
    e.encode_list_len(2)
    _empty_list_map(e, "sgsPools", g.sg_staking.sgs_pools)
    _empty_list_map(e, "sgsStake", g.sg_staking.sgs_stake)


def encode_shelley_genesis_no_extra_config(e: Encoder, g: CompactGenesis) -> None:
    """``encodeShelleyGenesisNoExtraConfig . getCompactGenesis`` (LegacyShelleyGenesis.hs:23-46).

    ``toPlainEncoding shelleyProtVer``: ``encodeListLen 15`` and each field's
    ``encCBOR`` at version 2.
    """
    e.enforce_encoding_version(SHELLEY_PROT_VER, lambda e: _encode_body(e, g))


def _decode_staking(d: Decoder) -> ShelleyGenesisStaking:
    """``DecCBOR ShelleyGenesisStaking``: ``decodeRecordNamed "ShelleyGenesisStaking" (const 2)`` (Genesis.hs:202-207)."""

    def body(d: Decoder) -> ShelleyGenesisStaking:
        _decode_empty_list_map(d, "sgsPools")
        _decode_empty_list_map(d, "sgsStake")
        return _EMPTY_STAKING

    return decode_record_named(d, "ShelleyGenesisStaking", lambda _s: 2, body)


def _decode_fields(d: Decoder) -> CompactGenesis:
    start = decode_utc_time(d)
    magic = d.decode_word32()
    network = Network.decode(d)
    coeff = _decode_active_slots_coeff(d)
    k = NonZero.decode(d, lambda d: d.decode_word64()).un_non_zero
    epoch_length = d.decode_word64()
    slots_per_kes = d.decode_word64()
    max_kes = d.decode_word64()
    slot_length = NominalDiffTimeMicro(d.decode_integer())
    quorum = d.decode_word64()
    supply = d.decode_word64()
    pparams = ShelleyPParams.decode(d)
    delegs = decode_map(d, dec_key_hash, _dec_gen_deleg_pair)
    _decode_empty_list_map(d, "sgInitialFunds")
    staking = _decode_staking(d)
    return CompactGenesis(
        start,
        magic,
        network,
        coeff,
        k,
        epoch_length,
        slots_per_kes,
        max_kes,
        slot_length,
        quorum,
        supply,
        pparams,
        delegs,
        (),
        staking,
    )


def decode_shelley_genesis_no_extra_config(d: Decoder) -> CompactGenesis:
    """``compactGenesis <$> decodeShelleyGenesisNoExtraConfig`` (Query.hs:981-999; LegacyShelleyGenesis.hs:48-82).

    ``toPlainDecoder Nothing shelleyProtVer``: ``decodeRecordNamed
    "ShelleyGenesis" (const 15)`` (a definite record of exactly 15, or an
    indefinite one) and each field's ``decCBOR`` at version 2.
    """
    return d.enforce_decoder_version(  # type: ignore[attr-defined, no-any-return]
        SHELLEY_PROT_VER,
        lambda d: decode_record_named(d, "ShelleyGenesis", lambda _g: _FIELDS, _decode_fields),
    )
