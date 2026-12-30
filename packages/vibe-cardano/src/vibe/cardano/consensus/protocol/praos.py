"""The Praos protocol: contract for ``Ouroboros.Consensus.Protocol.Praos`` and ``.Praos.Views``.

Contract module (M7 rework plan §2.2, S3a row; plan module 3.0a). It holds:

* ``PraosState`` (the Praos ``ChainDepState``: exactly Haskell's eight fields)
  and its CBOR, ``TickedPraosState``;
* ``PraosParams``/``PraosConfig``, ``PraosIsLeader``, ``PraosToSign``,
  ``PraosFields``;
* the Praos instance of ``ConsensusProtocol`` (:class:`Praos`, whose methods
  are the module functions :func:`tick_chain_dep_state`,
  :func:`update_chain_dep_state`, :func:`reupdate_chain_dep_state`, and
  :func:`vibe.cardano.consensus.protocol.leader.check_is_leader`);
* the header checks (``validateKESSignature``, ``validateVRFSignature``) and
  every ``PraosValidationErr`` constructor;
* ``PraosCannotForge`` and ``praosCheckCanForge``;
* the Praos views ``HeaderView`` and ``PraosLedgerView``
  (``Ouroboros.Consensus.Protocol.Praos.Views``);
* the ``TPraos`` → ``Praos`` translation (``TranslateProto``).

Haskell sources (ouroboros-consensus 5.5.0.0, cardano-node 11.2.4):

* ``P`` = vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos.hs;
* ``V`` = vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos/Views.hs.

Errors: ``PraosValidationErr`` is an exception hierarchy, one subclass per
Haskell constructor with the constructor's name and fields in order.
``Except e a`` is "return ``a`` or raise ``e``".

Imported contracts: ``Nonce``, ``ActiveSlotCoeff``, ``ProtVer`` (m7.4.0a
``ledger.core.base_types``); ``KeyHash``, ``VKey`` (m7.1.0
``ledger.core.keys``); ``CertifiedVRF`` (m7.1.0 ``crypto.vrf``);
``WithOrigin`` (m7.7.0 ``network.block``). Type-only imports:
``BabbageForecast`` (the ledger's ``Forecast`` for Babbage and Conway, m7.4.0b
``ledger.eras.shelley.api.forecast``), whose ``ChainChecksPParams`` is m7.4.0a
``ledger.eras.shelley.api.validation``'s; ``PoolDistr``, ``IndividualPoolStake``
(m7.4.0b ``ledger.core.state.pool_distr``); ``OCert``, ``HeaderBody`` (m7.1.0
``protocol.praos.header``); ``EpochInfo`` (m7.3.0b
``consensus.hardfork.history``). ``TPraosLedgerView`` (plan module 3.11a,
``protocol.tpraos.api``) is defined in an implementation module, which a
contract may not import even for type checking, so it is named as ``Any``
below; for the same reason ``TPraosState`` (plan module 3.15,
``consensus/protocol/tpraos_state.py``) is typed ``Any``.
``PrevHash`` is a 32-byte hash or ``None`` for ``GenesisHash``.

Filled in by plan modules 3.3 (``m7.3.3-praos-state``: state, CBOR, tick,
reupdate), 3.9 (``m7.3.9-praos-header-checks``; part 3.9a filled the update
and the KES/VRF checks),
3.10 (``m7.3.10-hotkey``: forging fields, ``praosCheckCanForge``: done), 3.11a
(``forecastToPraosLedgerView`` and the TPraos → Praos ``translateLedgerView``:
done) and 3.15 (``m7.3.15-hfc-era-translations``: the TPraos → Praos
``translateChainDepState``: done).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from fractions import Fraction
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderErrorCanonicityViolation,
    DecoderErrorSizeMismatch,
    Version,
    decode_full_decoder,
)
from vibe.cardano.consensus.hardfork.cardano.eras import DIJKSTRA_ERA_INDEX, CardanoEra
from vibe.cardano.consensus.protocol.abstract import SecurityParam
from vibe.cardano.consensus.protocol.praos_common import (
    MaxMajorProtVer,
    PraosCanBeLeader,
    PraosNonces,
)
from vibe.cardano.core_types import KeyHash
from vibe.cardano.crypto.vrf import (
    CertifiedVRF,
    hash_vrf_vkey,
    verify_certified,
    vrf_nonce_value,
)
from vibe.cardano.ledger.core.base_types import (
    NEUTRAL_NONCE,
    ActiveSlotCoeff,
    Nonce,
    ProtVer,
    compute_randomness_stabilisation_window,
    compute_stability_window,
    nonce_combine,
)
from vibe.cardano.ledger.core.keys import VKey, hash_key
from vibe.cardano.network.block import ORIGIN, Origin, WithOrigin

if TYPE_CHECKING:
    from vibe.cardano.consensus.hardfork.history.epoch_info import EpochInfo
    from vibe.cardano.consensus.protocol.hotkey import HotKey, KESInfo
    from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake, PoolDistr
    from vibe.cardano.ledger.eras.shelley.api.forecast import BabbageForecast
    from vibe.cardano.protocol.praos.header import HeaderBody, OCert

__haskell_api__ = "Ouroboros.Consensus.Protocol.Praos"

# --- Consumed types -----------------------------------------------------------
# ``TPraosLedgerView`` is defined in the implementation module
# vibe.cardano.protocol.tpraos.api (m7.3.11a); a contract may not import it,
# even under TYPE_CHECKING, so it is named here as ``Any``.
type TPraosLedgerView = Any

_SHELLEY_VERSION = Version(2)  # eraProtVerLow @ShelleyEra: fromEraCBOR @ShelleyEra
_WORD64_MAX = 2**64 - 1
_KEY_HASH_SIZE = 28  # Blake2b_224

__all__ = [
    "CounterOverIncrementedOCERT",
    "CounterTooSmallOCERT",
    "HeaderView",
    "InvalidKesSignatureOCERT",
    "InvalidSignatureOCERT",
    "KESAfterEndOCERT",
    "KESBeforeStartOCERT",
    "NoCounterForKeyHashOCERT",
    "Praos",
    "PraosCannotForge",
    "PraosCannotForgeKeyNotUsableYet",
    "PraosConfig",
    "PraosFields",
    "PraosIsLeader",
    "PraosLedgerView",
    "PraosParams",
    "PraosState",
    "PraosToSign",
    "PraosValidationErr",
    "TickedPraosState",
    "VRFKeyBadProof",
    "VRFKeyUnknown",
    "VRFKeyWrongVRFKey",
    "VRFLeaderValueTooBig",
    "decode_praos_state",
    "decode_praos_state_cbor",
    "do_validate_kes_signature",
    "do_validate_vrf_signature",
    "encode_praos_state",
    "forecast_to_praos_ledger_view",
    "forge_praos_fields",
    "get_op_cert_counters",
    "get_praos_nonces",
    "is_new_epoch",
    "mk_praos_params",
    "praos_check_can_forge",
    "proto_max_major_pv",
    "protocol_security_param",
    "reupdate_chain_dep_state",
    "tick_chain_dep_state",
    "translate_chain_dep_state_from_tpraos",
    "translate_ledger_view_from_tpraos",
    "update_chain_dep_state",
    "validate_kes_signature",
    "validate_vrf_signature",
]


# ---------------------------------------------------------------------------
# Views (Ouroboros.Consensus.Protocol.Praos.Views)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HeaderView:
    """The view of a block header that Praos validates (``ValidateView (Praos c)``).

    Haskell: ``data HeaderView crypto`` (V:27-44); ``type PraosValidateView c =
    Views.HeaderView c`` (P:256).

    Attributes:
        hv_prev_hash: ``hvPrevHash``: the previous header hash, ``None`` for genesis.
        hv_vk: ``hvVK``: the issuer's cold verification key.
        hv_vrf_vk: ``hvVrfVK``: the issuer's VRF verification key.
        hv_vrf_res: ``hvVrfRes``: the certified VRF result (output and proof).
        hv_ocert: ``hvOCert``: the operational certificate.
        hv_slot_no: ``hvSlotNo``.
        hv_signed: ``hvSigned``: the header body the KES key signs.
        hv_signature: ``hvSignature``: the KES signature of ``hv_signed``.
    """

    hv_prev_hash: bytes | None
    hv_vk: VKey
    hv_vrf_vk: bytes
    hv_vrf_res: CertifiedVRF
    hv_ocert: OCert
    hv_slot_no: int
    hv_signed: HeaderBody
    hv_signature: bytes


@dataclass(frozen=True, slots=True)
class PraosLedgerView:
    """What Praos needs from the ledger to validate a header (``LedgerView (Praos c)``).

    Haskell: ``data PraosLedgerView`` (V:46-56).

    Attributes:
        plv_pool_distr: ``plvPoolDistr``: the stake distribution for leader checks.
        plv_max_header_size: ``plvMaxHeaderSize`` (``Word16``).
        plv_max_body_size: ``plvMaxBodySize`` (``Word32``).
        plv_protocol_version: ``plvProtocolVersion``: the **ledger's** protocol version.
    """

    plv_pool_distr: PoolDistr
    plv_max_header_size: int
    plv_max_body_size: int
    plv_protocol_version: ProtVer


def forecast_to_praos_ledger_view(forecast: BabbageForecast) -> PraosLedgerView:
    """Build a ``PraosLedgerView`` from a ledger forecast.

    The pool distribution as it is (sigma stays an exact ``Fraction``), and the
    forecast's ``ChainChecksPParams``: ``ccMaxBHSize``, ``ccMaxBBSize``,
    ``ccProtocolVersion``.

    Haskell: ``forecastToPraosLedgerView`` (V:59-72).
    """
    from vibe.cardano.ledger.eras.shelley.api.forecast import forecast_chain_checks

    cc = forecast_chain_checks(forecast)
    return PraosLedgerView(
        plv_pool_distr=forecast.bf_pool_distr,
        plv_max_header_size=cc.cc_max_b_h_size,
        plv_max_body_size=cc.cc_max_b_b_size,
        plv_protocol_version=cc.cc_protocol_version,
    )


# ---------------------------------------------------------------------------
# Fields in the header
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PraosFields[ToSign]:
    """The Praos fields of a forged header: the signed part and its KES signature.

    Haskell: ``data PraosFields c toSign`` (P:139-151).
    """

    praos_signature: bytes
    praos_to_sign: ToSign


@dataclass(frozen=True, slots=True)
class PraosToSign:
    """The Praos fields that the block signature covers.

    Haskell: ``data PraosToSign c`` (P:155-170).
    """

    praos_to_sign_issuer_vk: VKey
    praos_to_sign_vrf_vk: bytes
    praos_to_sign_vrf_res: CertifiedVRF
    praos_to_sign_ocert: OCert


def forge_praos_fields[ToSign](
    hot_key: HotKey,
    can_be_leader: PraosCanBeLeader,
    is_leader: PraosIsLeader,
    mk_to_sign: Callable[[PraosToSign], ToSign],
) -> PraosFields[ToSign]:
    """Assemble and KES-sign the Praos fields of a header being forged.

    The KES key signs ``mk_to_sign``'s result through its
    ``SignableRepresentation``: a ``HeaderBody`` signs its re-serialisation
    (``signable_representation``), raw bytes sign themselves.

    Haskell: ``forgePraosFields`` (P:172-205).

    Raises:
        RuntimeError: from ``HotKey.getOCert`` or ``HotKey.sign`` on a poisoned key.
    """
    from vibe.cardano.consensus.protocol.hotkey import get_ocert, sign

    ocert = get_ocert(hot_key)
    signed_fields = PraosToSign(
        praos_to_sign_issuer_vk=can_be_leader.praos_can_be_leader_cold_ver_key,
        praos_to_sign_vrf_vk=_derive_ver_key_vrf(can_be_leader.praos_can_be_leader_sign_key_vrf),
        praos_to_sign_vrf_res=is_leader.praos_is_leader_vrf_res,
        praos_to_sign_ocert=ocert,
    )
    to_sign = mk_to_sign(signed_fields)
    signature = sign(hot_key, _signable_representation(to_sign))
    return PraosFields(praos_signature=signature, praos_to_sign=to_sign)


def _derive_ver_key_vrf(sign_key_vrf: bytes) -> bytes:
    """``deriveVerKeyVRF`` for ``PraosVRF``: ``skToVerKey``, the last 32 bytes of ``seed || pk``.

    Haskell: vendor/cardano-base/cardano-crypto-praos/src/Cardano/Crypto/VRF/Praos.hs:444-449
    (``crypto_vrf_sk_to_pk``), 549.
    """
    if len(sign_key_vrf) != 64:
        raise ValueError(f"VRF sign key must be 64 bytes, got {len(sign_key_vrf)}")
    return bytes(sign_key_vrf[32:])


def _signable_representation(to_sign: object) -> bytes:
    """``getSignableRepresentation`` of what ``forgePraosFields`` signs (``KES.Signable``).

    Bytes are their own representation (``instance SignableRepresentation
    ByteString``); a Praos ``HeaderBody`` is ``serialize' (pvMajor ...) hb``.
    """
    if isinstance(to_sign, bytes | bytearray | memoryview):
        return bytes(to_sign)
    from vibe.cardano.protocol.praos.header import HeaderBody, signable_representation

    if isinstance(to_sign, HeaderBody):
        return signable_representation(to_sign)
    raise TypeError(f"no SignableRepresentation for {type(to_sign).__name__}")


# ---------------------------------------------------------------------------
# Parameters and configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PraosParams:
    """Node-independent Praos parameters.

    The randomness stabilisation window is set per era by the caller, exactly as
    ``protocolInfoCardano`` does: ``computeRandomnessStabilisationWindow``
    (``ceiling (4k/f)``) for Conway, ``computeStabilityWindow``
    (``ceiling (3k/f)``) for Babbage, with exact rationals.

    Haskell: ``data PraosParams`` (P:211-233).

    Attributes:
        praos_slots_per_kes_period: ``praosSlotsPerKESPeriod``.
        praos_leader_f: ``praosLeaderF``: the active slot coefficient.
        praos_security_param: ``praosSecurityParam``.
        praos_max_kes_evo: ``praosMaxKESEvo``.
        praos_max_major_pv: ``praosMaxMajorPV``.
        praos_randomness_stabilisation_window: ``praosRandomnessStabilisationWindow``.
    """

    praos_slots_per_kes_period: int
    praos_leader_f: ActiveSlotCoeff
    praos_security_param: SecurityParam
    praos_max_kes_evo: int
    praos_max_major_pv: MaxMajorProtVer
    praos_randomness_stabilisation_window: int


@dataclass(frozen=True, slots=True)
class PraosIsLeader:
    """Proof that the node may issue a block in the slot: the certified VRF result.

    Haskell: ``newtype PraosIsLeader c = PraosIsLeader {praosIsLeaderVrfRes}`` (P:237-242).
    """

    praos_is_leader_vrf_res: CertifiedVRF


@dataclass(frozen=True, slots=True)
class PraosConfig:
    """The static Praos configuration (``ConsensusConfig (Praos c)``).

    Haskell: ``data instance ConsensusConfig (Praos c) = PraosConfig`` (P:245-254).

    Attributes:
        praos_params: ``praosParams``.
        praos_epoch_info: ``praosEpochInfo``: may raise ``PastHorizonException``.
    """

    praos_params: PraosParams
    praos_epoch_info: EpochInfo


def proto_max_major_pv(cfg: PraosConfig) -> MaxMajorProtVer:
    """Haskell: ``instance HasMaxMajorProtVer (Praos c)``, ``protoMaxMajorPV`` (P:258-259)."""
    return cfg.praos_params.praos_max_major_pv


def mk_praos_params(
    era: CardanoEra | int,
    *,
    slots_per_kes_period: int,
    active_slots_coeff: ActiveSlotCoeff,
    security_param: int,
    max_kes_evolutions: int,
    max_major_pv: MaxMajorProtVer,
) -> PraosParams:
    """The ``PraosParams`` ``protocolInfoCardano`` builds for a Praos era, window included.

    ``praosParams`` takes ``praosRandomnessStabilisationWindow`` from
    ``computeRandomnessStabilisationWindow`` (``ceiling (4k/f)``); Babbage
    overrides it with ``computeStabilityWindow`` (``ceiling (3k/f)``, erratum
    17.3 of the Shelley ledger spec), and Conway and Dijkstra keep the 4k/f
    value. Both windows are computed with exact rationals from the genesis
    ``activeSlotsCoeff`` (:func:`~vibe.cardano.ledger.core.base_types.compute_stability_window`).
    ``era`` is a ``CardanoEras`` index: a :class:`CardanoEra` or
    ``DIJKSTRA_ERA_INDEX``. The TPraos eras (Shelley to Alonzo) have no
    ``PraosParams``.

    Haskell: the ``praosParams`` binding of ``protocolInfoCardano``
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:627-641)
    and ``partialConsensusConfigBabbage``
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:731-741).

    Raises:
        ValueError: ``era`` is not a Praos era (Byron or a TPraos era).
    """
    if era == CardanoEra.BABBAGE:
        window = compute_stability_window(security_param, active_slots_coeff)
    elif CardanoEra.CONWAY <= era <= DIJKSTRA_ERA_INDEX:
        window = compute_randomness_stabilisation_window(security_param, active_slots_coeff)
    else:
        raise ValueError(f"era index {int(era)} is not a Praos era")
    return PraosParams(
        praos_slots_per_kes_period=slots_per_kes_period,
        praos_leader_f=active_slots_coeff,
        praos_security_param=SecurityParam(security_param),
        praos_max_kes_evo=max_kes_evolutions,
        praos_max_major_pv=max_major_pv,
        praos_randomness_stabilisation_window=window,
    )


# ---------------------------------------------------------------------------
# Chain-dependent state
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PraosState:
    """The Praos chain-dependent state: last slot, opcert counters and six nonces.

    No epoch number, epoch length, ``k`` or ``f`` lives here; epochs come from
    the ``EpochInfo`` in :class:`PraosConfig`.

    Haskell: ``data PraosState`` (P:270-290).

    Attributes:
        praos_state_last_slot: ``praosStateLastSlot``: ``WithOrigin SlotNo``.
        praos_state_ocert_counters: ``praosStateOCertCounters``: issuer key hash to
            the last opcert issue number seen (``Map (KeyHash BlockIssuer) Word64``).
        praos_state_evolving_nonce: ``praosStateEvolvingNonce``.
        praos_state_candidate_nonce: ``praosStateCandidateNonce``.
        praos_state_epoch_nonce: ``praosStateEpochNonce``.
        praos_state_previous_epoch_nonce: ``praosStatePreviousEpochNonce``.
        praos_state_lab_nonce: ``praosStateLabNonce``: from the previous block's hash.
        praos_state_last_epoch_block_nonce: ``praosStateLastEpochBlockNonce``: the
            LAB nonce of the last block of the previous epoch.
    """

    praos_state_last_slot: WithOrigin[int]
    praos_state_ocert_counters: Mapping[KeyHash, int]
    praos_state_evolving_nonce: Nonce
    praos_state_candidate_nonce: Nonce
    praos_state_epoch_nonce: Nonce
    praos_state_previous_epoch_nonce: Nonce
    praos_state_lab_nonce: Nonce
    praos_state_last_epoch_block_nonce: Nonce


def encode_praos_state(state: PraosState) -> bytes:
    """``encodeVersion 0`` around a list of 8: ``WithOrigin`` slot, the counter map,
    then the six nonces in Shelley-era encoding.

    The slot is ``WithOrigin``'s generic ``Serialise`` (``[0]`` for ``Origin``,
    ``[1, slot]`` for ``At slot``); the counters are cardano-binary's
    ``encodeMapSkel`` (a definite map in ascending key order, each key a
    28-byte string, each counter a ``Word64``); each nonce is ``[0]`` or
    ``[1, hash]`` (``EncCBOR Nonce``). cborg writes every head in its
    shortest form.

    Haskell: ``instance Serialise PraosState``, ``encode`` (P:298-322).
    """
    from vibe.cardano.binary.encoder import Encoder

    last_slot = state.praos_state_last_slot
    counters = state.praos_state_ocert_counters
    e = Encoder(_SHELLEY_VERSION)
    e.encode_list_len(2)  # encodeVersion 0
    e.encode_word(0)
    e.encode_list_len(8)
    if isinstance(last_slot, Origin):
        e.encode_list_len(1)
        e.encode_word(0)
    else:
        if not 0 <= last_slot <= _WORD64_MAX:
            raise ValueError(f"PraosState last slot {last_slot} is not a Word64")
        e.encode_list_len(2)
        e.encode_word(1)
        e.encode_word64(last_slot)
    e.encode_map_len(len(counters))
    for kh in sorted(counters):
        n = counters[kh]
        if len(kh) != _KEY_HASH_SIZE:
            raise ValueError(f"opcert counter key of {len(kh)} bytes, expected 28")
        if not 0 <= n <= _WORD64_MAX:
            raise ValueError(f"opcert counter {n} is not a Word64")
        e.encode_bytes(kh)
        e.encode_word64(n)
    for nonce in (
        state.praos_state_evolving_nonce,
        state.praos_state_candidate_nonce,
        state.praos_state_epoch_nonce,
        state.praos_state_previous_epoch_nonce,
        state.praos_state_lab_nonce,
        state.praos_state_last_epoch_block_nonce,
    ):
        nonce.enc_cbor(e)
    return e.result()


def decode_praos_state(data: bytes) -> PraosState:
    """``decodeVersion [(0, ...)]``, ``enforceSize "PraosState" 8``, over all of ``data``.

    The whole input must be one ``PraosState`` (trailing bytes are an error,
    as with ``decodeFull``). See :func:`decode_praos_state_cbor` for what is
    accepted.

    Haskell: ``instance Serialise PraosState``, ``decode`` (P:323-337).
    """
    return decode_full_decoder(_SHELLEY_VERSION, "PraosState", decode_praos_state_cbor, data)


def decode_praos_state_cbor(d: Decoder) -> PraosState:
    """Decode one ``PraosState`` from ``d`` (for codecs that embed it, such as the HFC telescope).

    Accepts and rejects what Haskell's decoder does, token by token:

    * ``decodeVersion``: ``enforceSize "Versioned" 2`` (a definite list of 2),
      the version as ``Word8``, and only version 0 is known
      (``UnknownVersion`` otherwise; ``decodeVersion`` and ``decodeVersioned``,
      vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Util/Versioned.hs:112-117,171-180);
    * ``enforceSize "PraosState" 8``;
    * ``WithOrigin SlotNo`` by GHC-generic ``Serialise``: a definite list
      whose length is one more than the constructor's field count, the
      constructor index as a ``Word`` (0 ``Origin``, 1 ``At``), then the slot
      as a ``Word64``;
    * the counters by cardano-binary's ``decodeMapSkel``: a definite map,
      keys strictly ascending (``DecoderErrorCanonicityViolation "Map"``
      otherwise), each key a definite byte string of exactly 28 bytes
      (``decodeFixedSized``), each value a ``Word64``;
    * six nonces by ``fromEraCBOR @ShelleyEra`` (``DecCBOR Nonce`` at version
      2: ``decodeRecordSum``, definite or indefinite list, 32-byte hash).

    cborg accepts integers and lengths in non-shortest form; so does this.

    Haskell: ``instance Serialise PraosState``, ``decode`` (P:323-337).
    """
    n = d.decode_list_len()
    if n != 2:
        raise DecoderErrorSizeMismatch("Versioned", 2, n)
    version = d.decode_word8()
    if version != 0:
        d.fail(f"UnknownVersion (VersionNumber {version})")
    n = d.decode_list_len()
    if n != 8:
        raise DecoderErrorSizeMismatch("PraosState", 8, n)
    last_slot = _decode_with_origin_slot(d)
    counters = _decode_ocert_counters(d)
    nonces = [_decode_nonce(d) for _ in range(6)]
    return PraosState(last_slot, counters, *nonces)


def _decode_with_origin_slot(d: Decoder) -> WithOrigin[int]:
    # GHC.Generics Serialise of `data WithOrigin t = Origin | At !t`
    # (vendor/cardano-base/cardano-slotting/src/Cardano/Slotting/Slot.hs:53-65):
    # decodeListLen, decodeWord constructor index, field count = length - 1.
    n = d.decode_list_len()
    if n == 0:
        d.fail("Empty list encountered for sum type")
    tag = d.decode_word()
    if tag == 0:
        fields = 0
    elif tag == 1:
        fields = 1
    else:
        d.fail(f"WithOrigin: bad constructor number {tag}")
    if n - 1 != fields:
        d.fail(f"Number of fields mismatch: expected={fields} got={n}")
    if tag == 0:
        return ORIGIN
    return d.decode_word64()


def _decode_ocert_counters(d: Decoder) -> Mapping[KeyHash, int]:
    # cardano-binary decodeMapSkel (vendor/cardano-base/cardano-binary/src/
    # Cardano/Binary/FromCBOR.hs:499-538): definite map, keys strictly
    # increasing; KeyHash = Hash Blake2b_224 via PackedBytes 28
    # (decodeFixedSized, Cardano/Binary/FixedSizeCodec.hs:51-52,
    # guardFixedSized :31-49).
    n = d.decode_map_len()
    out: dict[KeyHash, int] = {}
    previous: bytes | None = None
    for _ in range(n):
        key = d.decode_bytes()
        if len(key) != _KEY_HASH_SIZE:
            d.fail(f"PackedBytes 28: wrong length, expected 28 bytes but got {len(key)}")
        value = d.decode_word64()
        if previous is not None and not key > previous:
            raise DecoderErrorCanonicityViolation("Map")
        previous = key
        out[key] = value
    return MappingProxyType(out)


def _decode_nonce(d: Decoder) -> Nonce:
    # DecCBOR Nonce (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:580-596)
    # at the Shelley version: `decode (Summands "Nonce" ...)`, the Coders form
    # of decodeRecordSum (definite or indefinite list, tag, size check).
    from vibe.cardano.binary.decoder import decode_record_sum

    def body(d: Decoder, tag: int) -> tuple[int, Nonce]:
        if tag == 0:
            return 1, NEUTRAL_NONCE
        if tag == 1:
            h = d.decode_bytes()
            if len(h) != 32:
                d.fail(f"PackedBytes 32: wrong length, expected 32 bytes but got {len(h)}")
            return 2, Nonce(h)
        from vibe.cardano.binary.decoding import DecoderErrorUnknownTag

        raise DecoderErrorUnknownTag("Nonce", tag)

    return decode_record_sum(d, "Nonce", body)


@dataclass(frozen=True, slots=True)
class TickedPraosState:
    """The Praos state ticked to a slot, with the ledger view for that slot.

    Haskell: ``data instance Ticked PraosState = TickedPraosState`` (P:339-342).
    """

    ticked_praos_state_chain_dep_state: PraosState
    ticked_praos_state_ledger_view: PraosLedgerView


# ---------------------------------------------------------------------------
# Validation errors
# ---------------------------------------------------------------------------


class PraosValidationErr(Exception):
    """A Praos header-validation failure (``ValidationErr (Praos c)``).

    Haskell: ``data PraosValidationErr c`` (P:345-389). One subclass per constructor.
    """


@dataclass(eq=True)
class VRFKeyUnknown(PraosValidationErr):
    """The issuer's pool is not in the stake distribution.

    Haskell: constructor ``VRFKeyUnknown`` (P:346-347).
    """

    pool: KeyHash


@dataclass(eq=True)
class VRFKeyWrongVRFKey(PraosValidationErr):
    """The header's VRF key hash differs from the one registered for the pool.

    Haskell: constructor ``VRFKeyWrongVRFKey`` (P:348-351).
    """

    pool: KeyHash
    registered_vrf_key_hash: bytes
    header_vrf_key_hash: bytes


@dataclass(eq=True)
class VRFKeyBadProof(PraosValidationErr):
    """The VRF proof does not verify for ``mkInputVRF slot epoch_nonce``.

    Haskell: constructor ``VRFKeyBadProof`` (P:352-355).
    """

    slot: int
    epoch_nonce: Nonce
    vrf_res: CertifiedVRF


@dataclass(eq=True)
class VRFLeaderValueTooBig(PraosValidationErr):
    """The VRF leader value is above the pool's threshold.

    Haskell: constructor ``VRFLeaderValueTooBig Natural Rational ActiveSlotCoeff`` (P:356).
    """

    leader_value: int
    sigma: Fraction
    active_slot_coeff: ActiveSlotCoeff


@dataclass(eq=True)
class KESBeforeStartOCERT(PraosValidationErr):
    """The current KES period is before the opcert's start period.

    Haskell: constructor ``KESBeforeStartOCERT`` (P:357-359).
    """

    ocert_start_period: int
    current_period: int


@dataclass(eq=True)
class KESAfterEndOCERT(PraosValidationErr):
    """The current KES period is at or past ``start + maxKESEvo``.

    Haskell: constructor ``KESAfterEndOCERT`` (P:360-363).
    """

    current_period: int
    ocert_start_period: int
    max_kes_evolutions: int


@dataclass(eq=True)
class CounterTooSmallOCERT(PraosValidationErr):
    """The opcert issue number is below the last one seen for the issuer.

    Haskell: constructor ``CounterTooSmallOCERT`` (P:364-366).
    """

    last_counter: int
    current_counter: int


@dataclass(eq=True)
class CounterOverIncrementedOCERT(PraosValidationErr):
    """The opcert issue number grew by more than one.

    Haskell: constructor ``CounterOverIncrementedOCERT`` (P:367-370).
    """

    last_counter: int
    current_counter: int


@dataclass(eq=True)
class InvalidSignatureOCERT(PraosValidationErr):
    """The cold key's signature on the opcert does not verify.

    Haskell: constructor ``InvalidSignatureOCERT`` (P:371-374).
    """

    ocert_counter: int
    ocert_kes_period: int
    message: str


@dataclass(eq=True)
class InvalidKesSignatureOCERT(PraosValidationErr):
    """The KES signature on the header body does not verify.

    Haskell: constructor ``InvalidKesSignatureOCERT`` (P:375-380).
    """

    current_period: int
    start_period: int
    expected_evolutions: int
    max_kes_evolutions: int
    message: str


@dataclass(eq=True)
class NoCounterForKeyHashOCERT(PraosValidationErr):
    """The issuer has no opcert counter and is not in the stake distribution.

    Haskell: constructor ``NoCounterForKeyHashOCERT`` (P:381-382).
    """

    issuer: KeyHash


# ---------------------------------------------------------------------------
# The ConsensusProtocol instance
# ---------------------------------------------------------------------------


def protocol_security_param(cfg: PraosConfig) -> SecurityParam:
    """Haskell: ``protocolSecurityParam = praosSecurityParam . praosParams`` (P:406)."""
    return cfg.praos_params.praos_security_param


def is_new_epoch(epoch_info: EpochInfo, reference: WithOrigin[int], new_slot: int) -> bool:
    """Whether ``new_slot`` lies in a later epoch than ``reference`` (``Origin`` counts as epoch 0).

    It does not ask the ``EpochInfo`` for the epoch of ``new_slot`` (which may
    lie beyond its range): it counts whole epochs of the reference epoch's
    size from that epoch's first slot. Precondition, as in Haskell: both
    slots are in the same era. ``countSlots`` is a ``Word64`` subtraction, so a
    ``new_slot`` before the reference epoch's first slot wraps as it does in
    Haskell (assertions are off in release builds).

    Haskell: ``isNewEpoch``
    (vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Ledger/Util.hs:22-42).
    """
    old_epoch = 0 if isinstance(reference, Origin) else epoch_info.epoch_info_epoch(reference)
    epoch_size = epoch_info.epoch_info_size(old_epoch)
    first_slot = epoch_info.epoch_info_first(old_epoch)
    epochs_after = ((new_slot - first_slot) & _WORD64_MAX) // epoch_size
    new_epoch = (old_epoch + epochs_after) & _WORD64_MAX
    return new_epoch > old_epoch


def tick_chain_dep_state(
    cfg: PraosConfig, ledger_view: PraosLedgerView, slot: int, state: PraosState
) -> TickedPraosState:
    """Tick to ``slot``; on a new epoch rotate the nonces.

    On a new epoch (``isNewEpoch`` over the ``EpochInfo``): epoch nonce :=
    candidate ⭒ last-epoch-block nonce, previous epoch nonce := the old epoch
    nonce, last-epoch-block nonce := LAB nonce. Otherwise the state is unchanged.

    Haskell: ``tickChainDepState`` (P:442-468).
    """
    st = state
    if is_new_epoch(cfg.praos_epoch_info, st.praos_state_last_slot, slot):
        st = replace(
            st,
            praos_state_epoch_nonce=nonce_combine(
                st.praos_state_candidate_nonce, st.praos_state_last_epoch_block_nonce
            ),
            praos_state_previous_epoch_nonce=st.praos_state_epoch_nonce,
            praos_state_last_epoch_block_nonce=st.praos_state_lab_nonce,
        )
    return TickedPraosState(st, ledger_view)


def update_chain_dep_state(
    cfg: PraosConfig, view: HeaderView, slot: int, ticked: TickedPraosState
) -> PraosState:
    """Validate the header (KES first, then VRF), then :func:`reupdate_chain_dep_state`.

    The KES check uses the ticked state's opcert counters and the ticked
    ledger view's pool distribution; the VRF check uses the ticked state's
    epoch nonce (so a header in a new epoch is checked against the nonce the
    tick rotated in) and ``praosLeaderF``.

    Haskell: ``updateChainDepState`` (P:470-497). Its comment lists the VRF
    check first, but the code runs ``validateKESSignature`` first; this
    follows the code.

    Raises:
        PraosValidationErr: the first check that fails, as a subclass.
    """
    lv = ticked.ticked_praos_state_ledger_view
    cs = ticked.ticked_praos_state_chain_dep_state
    validate_kes_signature(cfg, lv, cs.praos_state_ocert_counters, view)
    validate_vrf_signature(cs.praos_state_epoch_nonce, lv, cfg.praos_params.praos_leader_f, view)
    return reupdate_chain_dep_state(cfg, view, slot, ticked)


def reupdate_chain_dep_state(
    cfg: PraosConfig, view: HeaderView, slot: int, ticked: TickedPraosState
) -> PraosState:
    """Apply a header without checks: last slot, LAB nonce, evolving/candidate nonces, counter.

    The candidate nonce follows the evolving nonce only while
    ``slot + randomness_stabilisation_window < firstSlotNextEpoch``.

    The new evolving nonce is ``evolving ⭒ vrfNonceValue (hvVrfRes)``; the LAB
    nonce is ``prevHashToNonce (hvPrevHash)`` (the previous header hash
    itself, ``NeutralNonce`` for genesis); the counter of
    ``hashKey (hvVK)`` becomes the opcert's issue number.
    ``firstSlotNextEpoch`` asks the ``EpochInfo``, which may raise
    ``PastHorizonException`` (Haskell throws it the same way).

    Haskell: ``reupdateChainDepState`` (P:506-538).
    """
    cs = ticked.ticked_praos_state_chain_dep_state
    ei = cfg.praos_epoch_info
    window = cfg.praos_params.praos_randomness_stabilisation_window
    first_slot_next_epoch = ei.epoch_info_first(ei.epoch_info_epoch(slot) + 1)
    eta = Nonce(vrf_nonce_value(view.hv_vrf_res.output))
    new_evolving = nonce_combine(cs.praos_state_evolving_nonce, eta)
    if (slot + window) & _WORD64_MAX < first_slot_next_epoch:
        candidate = new_evolving
    else:
        candidate = cs.praos_state_candidate_nonce
    counters = dict(cs.praos_state_ocert_counters)
    counters[hash_key(view.hv_vk)] = view.hv_ocert.n
    return replace(
        cs,
        praos_state_last_slot=slot,
        praos_state_lab_nonce=_prev_hash_to_nonce(view.hv_prev_hash),
        praos_state_evolving_nonce=new_evolving,
        praos_state_candidate_nonce=candidate,
        praos_state_ocert_counters=MappingProxyType(counters),
    )


def _prev_hash_to_nonce(prev_hash: bytes | None) -> Nonce:
    # prevHashToNonce / hashHeaderToNonce (vendor/cardano-ledger-protocol/libs/
    # cardano-protocol/src/Cardano/Protocol/TPraos/BlockHeader.hs:287-298):
    # the 32-byte header hash cast to a nonce, NeutralNonce for GenesisHash.
    return NEUTRAL_NONCE if prev_hash is None else Nonce(prev_hash)


def validate_vrf_signature(
    epoch_nonce: Nonce,
    ledger_view: PraosLedgerView,
    f: ActiveSlotCoeff,
    view: HeaderView,
) -> None:
    """:func:`do_validate_vrf_signature` on the ledger view's pool distribution.

    Haskell: ``validateVRFSignature`` (P:563-572).
    """
    do_validate_vrf_signature(epoch_nonce, ledger_view.plv_pool_distr.un_pool_distr, f, view)


def do_validate_vrf_signature(
    epoch_nonce: Nonce,
    pool_distr: Mapping[KeyHash, IndividualPoolStake],
    f: ActiveSlotCoeff,
    view: HeaderView,
) -> None:
    """Check pool membership, the VRF key hash, the VRF proof and the leader value, in that order.

    The pool is ``hashKey hvVK``. Its registered VRF key hash
    (``individualPoolStakeVrf``) must equal ``hashVerKeyVRF hvVrfVK``; the
    certified VRF result must verify for ``mkInputVRF hvSlotNo epoch_nonce``
    (``verifyCertified``: the proof's output is the header's output); and the
    leader value of that result (``vrfLeaderValue``: Blake2b-256 of ``"L" <>
    output``) must pass ``checkLeaderNatValue`` for the pool's relative stake
    and ``f``.

    Haskell: ``doValidateVRFSignature`` (P:576-606).

    Raises:
        VRFKeyUnknown: the pool is not in ``pool_distr``.
        VRFKeyWrongVRFKey: the header's VRF key is not the registered one.
        VRFKeyBadProof: the proof does not certify the header's output.
        VRFLeaderValueTooBig: the leader value is above the pool's threshold.
    """
    from vibe.cardano.consensus.protocol.leader import (
        _vrf_leader_value,
        check_leader_nat_value,
        mk_input_vrf,
    )

    hk = hash_key(view.hv_vk)
    entry = pool_distr.get(hk)
    if entry is None:
        raise VRFKeyUnknown(hk)
    sigma = entry.individual_pool_stake
    vrf_hk_stake = bytes(entry.individual_pool_stake_vrf)
    vrf_hk_block = hash_vrf_vkey(view.hv_vrf_vk)
    if vrf_hk_stake != vrf_hk_block:
        raise VRFKeyWrongVRFKey(hk, vrf_hk_stake, vrf_hk_block)
    slot = view.hv_slot_no
    vrf_cert = view.hv_vrf_res
    if not verify_certified(view.hv_vrf_vk, mk_input_vrf(slot, epoch_nonce), vrf_cert):
        raise VRFKeyBadProof(slot, epoch_nonce, vrf_cert)
    vrf_leader_val = _vrf_leader_value(vrf_cert)
    if not check_leader_nat_value(vrf_leader_val, sigma, f):
        raise VRFLeaderValueTooBig(vrf_leader_val.bv_value, sigma, f)


def validate_kes_signature(
    cfg: PraosConfig,
    ledger_view: PraosLedgerView,
    ocert_counters: Mapping[KeyHash, int],
    view: HeaderView,
) -> None:
    """:func:`do_validate_kes_signature` with the config's ``praosMaxKESEvo`` and
    ``praosSlotsPerKESPeriod`` and the ledger view's pool distribution.

    Haskell: ``validateKESSignature`` (P:608-622).
    """
    params = cfg.praos_params
    do_validate_kes_signature(
        params.praos_max_kes_evo,
        params.praos_slots_per_kes_period,
        ledger_view.plv_pool_distr.un_pool_distr,
        ocert_counters,
        view,
    )


def do_validate_kes_signature(
    max_kes_evo: int,
    slots_per_kes_period: int,
    stake_distribution: Mapping[KeyHash, IndividualPoolStake],
    ocert_counters: Mapping[KeyHash, int],
    view: HeaderView,
) -> None:
    """Check the KES period window, the opcert's cold signature, the KES signature, then the counter.

    In Haskell's order, with ``(vk_hot, n, c0, tau)`` the header's opcert and
    ``kp = hvSlotNo div slots_per_kes_period`` the current KES period:

    1. ``c0 <= kp``, else ``KESBeforeStartOCERT c0 kp``;
    2. ``kp < c0 + max_kes_evo`` (a ``Word`` sum, so it wraps at ``2^64``),
       else ``KESAfterEndOCERT kp c0 max_kes_evo``;
    3. the cold key ``hvVK`` signs ``OCertSignable vk_hot n c0`` with ``tau``,
       else ``InvalidSignatureOCERT n c0 msg``;
    4. ``vk_hot`` signs the header body (its ``SignableRepresentation``, the
       re-serialisation at ``pvMajor``) at evolution ``t = kp - c0``, else
       ``InvalidKesSignatureOCERT kp c0 t max_kes_evo msg``;
    5. the counter: ``ocert_counters``'s entry for ``hashKey hvVK``; failing
       that, a pool in the stake distribution starts from 0; otherwise
       ``NoCounterForKeyHashOCERT``. Then ``m <= n`` (``CounterTooSmallOCERT
       m n``) and ``n <= m + 1``, a ``Word64`` sum that wraps
       (``CounterOverIncrementedOCERT m n``).

    ``msg`` is the ``Left`` of ``verifyDSIGN``/``verifyKES``.

    Haskell: ``doValidateKESSignature`` (P:626-671).

    Raises:
        PraosValidationErr: the first check that fails, as a subclass.
        ValueError: ``slots_per_kes_period`` is 0 (Haskell's ``error
            "kesPeriod: slots per KES period was set to zero"``).
    """
    from vibe.cardano.crypto.dsign import SigDSIGN, VerKeyDSIGN, verify_dsign
    from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, verify_kes
    from vibe.cardano.protocol.praos.header import (
        kes_period,
        ocert_signable,
        signable_representation,
    )

    oc = view.hv_ocert
    vk_hot, n, c0, tau = oc.vk_hot, oc.n, oc.kes_period, oc.sigma
    hk = hash_key(view.hv_vk)
    kp = kes_period(view.hv_slot_no, slots_per_kes_period)

    if not c0 <= kp:
        raise KESBeforeStartOCERT(c0, kp)
    if not kp < (c0 + max_kes_evo) & _WORD64_MAX:
        raise KESAfterEndOCERT(kp, c0, max_kes_evo)
    # kp >= c0 here; Haskell guards the subtraction anyway (P:639-641).
    t = kp - c0 if kp >= c0 else 0

    err = verify_dsign(VerKeyDSIGN(view.hv_vk), ocert_signable(vk_hot, n, c0), SigDSIGN(tau))
    if err is not None:
        raise InvalidSignatureOCERT(n, c0, err)
    err = verify_kes(
        vk_hot, CARDANO_KES_DEPTH, t, signable_representation(view.hv_signed), view.hv_signature
    )
    if err is not None:
        raise InvalidKesSignatureOCERT(kp, c0, t, max_kes_evo, err)

    current_issue_no = ocert_counters.get(hk)
    if current_issue_no is None and hk in stake_distribution:
        current_issue_no = 0
    if current_issue_no is None:
        raise NoCounterForKeyHashOCERT(hk)
    m = current_issue_no
    if not m <= n:
        raise CounterTooSmallOCERT(m, n)
    # ``m + 1`` is a Word64 sum (Praos.hs:653), so it wraps: a last counter
    # of 2^64 - 1 rejects even n = 2^64 - 1.
    if not n <= (m + 1) & _WORD64_MAX:
        raise CounterOverIncrementedOCERT(m, n)


# ---------------------------------------------------------------------------
# CannotForge
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PraosCannotForgeKeyNotUsableYet:
    """The wall-clock KES period is before the KES key's start period.

    Haskell: constructor ``PraosCannotForgeKeyNotUsableYet`` of ``PraosCannotForge``
    (P:679-695).

    Attributes:
        current_kes_period: The KES period of the wall-clock slot.
        start_kes_period: The KES key's start period.
    """

    current_kes_period: int
    start_kes_period: int


type PraosCannotForge = PraosCannotForgeKeyNotUsableYet
"""Haskell: ``data PraosCannotForge c`` (P:679-695): one constructor in 11.2.4."""


def praos_check_can_forge(
    cfg: PraosConfig, cur_slot: int, kes_info: KESInfo
) -> PraosCannotForge | None:
    """``None`` if we can forge; ``PraosCannotForgeKeyNotUsableYet`` before the key's start.

    Only the start is checked: a key past its end was already poisoned by
    ``updateForgeState`` (``HotKey.evolve``), which reports ``KESCouldNotEvolve``
    first (the note on ``PraosCannotForgeKeyNotUsableYet``, P:679-692).

    Haskell: ``praosCheckCanForge`` (P:697-717).
    """
    wallclock_period = cur_slot // cfg.praos_params.praos_slots_per_kes_period
    start_period = kes_info.kes_start_period
    if start_period > wallclock_period:
        return PraosCannotForgeKeyNotUsableYet(
            current_kes_period=wallclock_period, start_kes_period=start_period
        )
    return None


# ---------------------------------------------------------------------------
# PraosProtocolSupportsNode
# ---------------------------------------------------------------------------


def get_praos_nonces(state: PraosState) -> PraosNonces:
    """Haskell: ``getPraosNonces`` of ``instance PraosProtocolSupportsNode (Praos c)`` (P:726-741).

    ``previousLabNonce`` is ``praosStateLastEpochBlockNonce``.
    """
    return PraosNonces(
        candidate_nonce=state.praos_state_candidate_nonce,
        epoch_nonce=state.praos_state_epoch_nonce,
        evolving_nonce=state.praos_state_evolving_nonce,
        lab_nonce=state.praos_state_lab_nonce,
        previous_lab_nonce=state.praos_state_last_epoch_block_nonce,
    )


def get_op_cert_counters(state: PraosState) -> Mapping[KeyHash, int]:
    """Haskell: ``getOpCertCounters`` of ``instance PraosProtocolSupportsNode (Praos c)`` (P:743-748)."""
    return state.praos_state_ocert_counters


# ---------------------------------------------------------------------------
# Translation from TPraos
# ---------------------------------------------------------------------------


def translate_ledger_view_from_tpraos(view: TPraosLedgerView) -> PraosLedgerView:
    """The Praos ledger view of a TPraos one: the pool distribution and the chain checks.

    ``tplvD``, ``tplvExtraEntropy`` and ``tplvGenDelegs`` are dropped (Praos
    has no overlay schedule and no extra entropy).

    Haskell: ``translateLedgerView`` of ``instance TranslateProto (TPraos c) (Praos c)`` (P:761-767).
    """
    cc = view.tplv_chain_checks
    return PraosLedgerView(
        plv_pool_distr=view.tplv_pool_distr,
        plv_max_header_size=cc.cc_max_b_h_size,
        plv_max_body_size=cc.cc_max_b_b_size,
        plv_protocol_version=cc.cc_protocol_version,
    )


def translate_chain_dep_state_from_tpraos(state: Any) -> PraosState:
    """The TPraos state as a Praos state; the previous epoch nonce starts equal to the epoch nonce.

    ``state`` is a :class:`~vibe.cardano.consensus.protocol.tpraos_state.TPraosState`.

    ``praosStateLastEpochBlockNonce`` is TICKN's ``ticknStatePrevHashNonce``;
    the opcert counters keep their keys (``mapKeysMonotonic coerce``: the
    ``BlockIssuer`` key hashes are the same bytes).

    Haskell: ``translateChainDepState`` of ``instance TranslateProto (TPraos c) (Praos c)``
    (P:769-786).
    """
    cds = state.tpraos_state_chain_dep_state
    prtcl = cds.cs_protocol
    epoch_nonce = cds.cs_tickn.tickn_state_epoch_nonce
    return PraosState(
        praos_state_last_slot=state.tpraos_state_last_slot,
        praos_state_ocert_counters=prtcl.prtcl_ocert_counters,
        praos_state_evolving_nonce=prtcl.prtcl_evolving_nonce,
        praos_state_candidate_nonce=prtcl.prtcl_candidate_nonce,
        praos_state_epoch_nonce=epoch_nonce,
        praos_state_previous_epoch_nonce=epoch_nonce,
        praos_state_lab_nonce=cds.cs_lab_nonce,
        praos_state_last_epoch_block_nonce=cds.cs_tickn.tickn_state_prev_hash_nonce,
    )


# ---------------------------------------------------------------------------
# The instance as an object
# ---------------------------------------------------------------------------


class Praos:
    """``instance ConsensusProtocol (Praos c)`` (P:397-538) as an object.

    Satisfies :class:`vibe.cardano.consensus.protocol.abstract.ConsensusProtocol`
    with ``Cfg = PraosConfig``, ``ChainDepState = PraosState``,
    ``TickedChainDepState = TickedPraosState``, ``LedgerView = PraosLedgerView``,
    ``ValidateView = HeaderView``, ``CanBeLeader = PraosCanBeLeader`` and
    ``IsLeader = PraosIsLeader``. Each method is the module function of the same name.
    """

    def check_is_leader(
        self,
        cfg: PraosConfig,
        can_be_leader: PraosCanBeLeader,
        slot: int,
        ticked: TickedPraosState,
    ) -> PraosIsLeader | None:
        """Haskell: ``checkIsLeader`` (P:408-430)."""
        from vibe.cardano.consensus.protocol.leader import check_is_leader

        return check_is_leader(cfg, can_be_leader, slot, ticked)

    def tick_chain_dep_state(
        self, cfg: PraosConfig, ledger_view: PraosLedgerView, slot: int, state: PraosState
    ) -> TickedPraosState:
        """Haskell: ``tickChainDepState`` (P:442-468)."""
        return tick_chain_dep_state(cfg, ledger_view, slot, state)

    def update_chain_dep_state(
        self, cfg: PraosConfig, view: HeaderView, slot: int, ticked: TickedPraosState
    ) -> PraosState:
        """Haskell: ``updateChainDepState`` (P:479-497)."""
        return update_chain_dep_state(cfg, view, slot, ticked)

    def reupdate_chain_dep_state(
        self, cfg: PraosConfig, view: HeaderView, slot: int, ticked: TickedPraosState
    ) -> PraosState:
        """Haskell: ``reupdateChainDepState`` (P:506-538)."""
        return reupdate_chain_dep_state(cfg, view, slot, ticked)

    def protocol_security_param(self, cfg: PraosConfig) -> SecurityParam:
        """Haskell: ``protocolSecurityParam`` (P:406)."""
        return protocol_security_param(cfg)
