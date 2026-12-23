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

Forward references (contracts not on this PR's base; named in annotations only,
never imported until the branch is rebased onto them): ``Nonce``, ``ActiveSlotCoeff``, ``ProtVer`` (m7.4.0a
``ledger.core.base_types``, PR #161); ``ChainChecksPParams`` (m7.4.0a
``ledger.eras.shelley.api.validation``); ``BabbageForecast``
(the ledger's ``Forecast`` for Babbage and Conway, m7.4.0b
``ledger.eras.shelley.api.forecast``); ``PoolDistr``,
``IndividualPoolStake`` (m7.4.0b ``ledger.core.state.pool_distr``); ``KeyHash``,
``VKey`` (m7.1.0 ``ledger.core.keys``); ``OCert``, ``HeaderBody`` (m7.1.0
``protocol.praos.header``); ``CertifiedVRF`` (m7.1.0 ``crypto.vrf``);
``WithOrigin`` (m7.7.0 ``network.block``); ``EpochInfo`` (m7.3.0b
``consensus.hardfork.history``); ``TPraosState``, ``TPraosLedgerView``
(plan module 3.15, ``consensus/protocol/tpraos_state.py``). ``PrevHash`` is a
32-byte hash or ``None`` for ``GenesisHash``.

Filled in by plan modules 3.3 (``m7.3.3-praos-state``: state, CBOR, tick,
reupdate), 3.9 (``m7.3.9-praos-header-checks``: update and the KES/VRF checks),
3.10 (``m7.3.10-hotkey``: forging fields, ``praosCheckCanForge``: done), 3.11
(``m7.3.11-ledger-view-forecast``: ``forecastToPraosLedgerView``) and 3.15
(``m7.3.15-hfc-era-translations``: TPraos → Praos).
"""

# ruff: noqa: F821

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING

from vibe.cardano.consensus.protocol.abstract import SecurityParam
from vibe.cardano.consensus.protocol.praos_common import (
    MaxMajorProtVer,
    PraosCanBeLeader,
    PraosNonces,
)

if TYPE_CHECKING:
    from vibe.cardano.consensus.protocol.hotkey import HotKey, KESInfo

__haskell_api__ = "Ouroboros.Consensus.Protocol.Praos"

_STATE = "m7.3.3-praos-state"
_CHECKS = "m7.3.9-praos-header-checks"
_FORECAST = "m7.3.11-ledger-view-forecast"
_TRANSLATE = "m7.3.15-hfc-era-translations"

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
    "do_validate_kes_signature",
    "do_validate_vrf_signature",
    "encode_praos_state",
    "forecast_to_praos_ledger_view",
    "forge_praos_fields",
    "get_op_cert_counters",
    "get_praos_nonces",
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

    Haskell: ``forecastToPraosLedgerView`` (V:59-72).
    """
    raise NotImplementedError(_FORECAST)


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
    raise NotImplementedError(_STATE)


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

    Haskell: ``instance Serialise PraosState``, ``encode`` (P:298-322).
    """
    raise NotImplementedError(_STATE)


def decode_praos_state(data: bytes) -> PraosState:
    """``decodeVersion [(0, ...)]``, ``enforceSize "PraosState" 8``.

    Haskell: ``instance Serialise PraosState``, ``decode`` (P:324-337).
    """
    raise NotImplementedError(_STATE)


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
    raise NotImplementedError(_STATE)


def tick_chain_dep_state(
    cfg: PraosConfig, ledger_view: PraosLedgerView, slot: int, state: PraosState
) -> TickedPraosState:
    """Tick to ``slot``; on a new epoch rotate the nonces.

    On a new epoch (``isNewEpoch`` over the ``EpochInfo``): epoch nonce :=
    candidate ⭒ last-epoch-block nonce, previous epoch nonce := the old epoch
    nonce, last-epoch-block nonce := LAB nonce. Otherwise the state is unchanged.

    Haskell: ``tickChainDepState`` (P:442-468).
    """
    raise NotImplementedError(_STATE)


def update_chain_dep_state(
    cfg: PraosConfig, view: HeaderView, slot: int, ticked: TickedPraosState
) -> PraosState:
    """Validate the header (KES first, then VRF), then :func:`reupdate_chain_dep_state`.

    Raises a :class:`PraosValidationErr` subclass.

    Haskell: ``updateChainDepState`` (P:479-497).
    """
    raise NotImplementedError(_CHECKS)


def reupdate_chain_dep_state(
    cfg: PraosConfig, view: HeaderView, slot: int, ticked: TickedPraosState
) -> PraosState:
    """Apply a header without checks: last slot, LAB nonce, evolving/candidate nonces, counter.

    The candidate nonce follows the evolving nonce only while
    ``slot + randomness_stabilisation_window < firstSlotNextEpoch``.

    Haskell: ``reupdateChainDepState`` (P:506-538).
    """
    raise NotImplementedError(_STATE)


def validate_vrf_signature(
    epoch_nonce: Nonce,
    ledger_view: PraosLedgerView,
    f: ActiveSlotCoeff,
    view: HeaderView,
) -> None:
    """Haskell: ``validateVRFSignature`` (P:563-572)."""
    raise NotImplementedError(_CHECKS)


def do_validate_vrf_signature(
    epoch_nonce: Nonce,
    pool_distr: Mapping[KeyHash, IndividualPoolStake],
    f: ActiveSlotCoeff,
    view: HeaderView,
) -> None:
    """Check pool membership, the VRF key hash, the VRF proof and the leader value, in that order.

    Raises ``VRFKeyUnknown``, ``VRFKeyWrongVRFKey``, ``VRFKeyBadProof`` or
    ``VRFLeaderValueTooBig``.

    Haskell: ``doValidateVRFSignature`` (P:576-606).
    """
    raise NotImplementedError(_CHECKS)


def validate_kes_signature(
    cfg: PraosConfig,
    ledger_view: PraosLedgerView,
    ocert_counters: Mapping[KeyHash, int],
    view: HeaderView,
) -> None:
    """Haskell: ``validateKESSignature`` (P:608-622)."""
    raise NotImplementedError(_CHECKS)


def do_validate_kes_signature(
    max_kes_evo: int,
    slots_per_kes_period: int,
    stake_distribution: Mapping[KeyHash, IndividualPoolStake],
    ocert_counters: Mapping[KeyHash, int],
    view: HeaderView,
) -> None:
    """Check the KES period window, the opcert's cold signature, the KES signature, then the counter.

    The counter is looked up in ``ocert_counters``; failing that, a pool in the
    stake distribution starts from 0; otherwise ``NoCounterForKeyHashOCERT``.

    Haskell: ``doValidateKESSignature`` (P:626-671).
    """
    raise NotImplementedError(_CHECKS)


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
    first (P:683-686).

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
    """Haskell: ``getPraosNonces`` of ``instance PraosProtocolSupportsNode (Praos c)`` (P:726-741)."""
    raise NotImplementedError(_STATE)


def get_op_cert_counters(state: PraosState) -> Mapping[KeyHash, int]:
    """Haskell: ``getOpCertCounters`` of ``instance PraosProtocolSupportsNode (Praos c)`` (P:743-748)."""
    raise NotImplementedError(_STATE)


# ---------------------------------------------------------------------------
# Translation from TPraos
# ---------------------------------------------------------------------------


def translate_ledger_view_from_tpraos(view: TPraosLedgerView) -> PraosLedgerView:
    """Haskell: ``translateLedgerView`` of ``instance TranslateProto (TPraos c) (Praos c)`` (P:761-767)."""
    raise NotImplementedError(_TRANSLATE)


def translate_chain_dep_state_from_tpraos(state: TPraosState) -> PraosState:
    """The previous epoch nonce starts equal to the epoch nonce.

    Haskell: ``translateChainDepState`` of ``instance TranslateProto (TPraos c) (Praos c)``
    (P:769-786).
    """
    raise NotImplementedError(_TRANSLATE)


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
