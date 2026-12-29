"""The TPraos protocol's forging half: ``Ouroboros.Consensus.Protocol.TPraos`` (m7.8.8b).

Shelley, Allegra, Mary and Alonzo run the transitional Praos protocol. This
module holds what a node needs to *forge* a block in those eras:

* the node-independent parameters ``TPraosParams`` (:func:`mk_tpraos_params`,
  ``mkTPraosParams``) and the static config ``TPraosConfig``; the hard fork
  combinator keeps the parameters as the era's partial consensus config and
  completes them with its ``EpochInfo``
  (:func:`vibe.cardano.consensus.hardfork.combinator.basics.complete_consensus_config`);
* the leader proof ``TPraosIsLeader`` (two certified VRF outputs and, in the
  overlay schedule, the genesis delegate's VRF key hash);
* the signed header fields ``TPraosToSign``/``TPraosFields`` and
  :func:`forge_tpraos_fields` (``forgeTPraosFields``), which the TPraos
  ``mkHeader`` of :mod:`vibe.cardano.forge.block` calls;
* ``TPraosCannotForge`` and :func:`tpraos_check_can_forge`
  (``tpraosCheckCanForge``);
* the leader check :func:`tpraos_check_is_leader` (``checkIsLeader``) over a
  ``Ticked TPraosState`` (:class:`TickedTPraosState`): the overlay schedule
  (:mod:`vibe.cardano.protocol.tpraos.overlay`) first, then, in a Praos slot,
  :func:`meets_leader_threshold` on the certified leader value.

The rest of the ``ConsensusProtocol (TPraos c)`` instance
(``tickChainDepState``, which builds the ticked state from a
``TPraosLedgerView`` forecast, ``updateChainDepState``,
``reupdateChainDepState``) is TPraos validation, plan module 3.18 (M7.3.18,
DEFER-LOW); until it lands the hard fork combinator does not call
:func:`tpraos_check_is_leader` (its TPraos ``tick`` raises). The protocol state ``TPraosState`` is
:mod:`vibe.cardano.consensus.protocol.tpraos_state`'s (plan module 3.15).

Haskell sources (11.2.4 pins, ouroboros-consensus 88ae3dbc):
``T`` = vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/
ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/TPraos.hs:
``TPraosFields`` (T:91-95), ``TPraosToSign`` (T:104-127),
``forgeTPraosFields`` (T:132-160), ``TPraosParams`` (T:172-206),
``mkTPraosParams`` (T:208-231), ``TPraosIsLeader`` (T:233-240),
``TPraosConfig`` (T:245-252), ``protoMaxMajorPV`` (T:256-257),
``TPraosCannotForge`` (T:461-482), ``tpraosCheckCanForge`` (T:484-509),
``Ticked TPraosState`` (T:298-301), ``checkIsLeader`` (T:318-370),
``meetsLeaderThreshold`` (T:432-453); ``firstSlotOfEpochOfSlot`` is
ouroboros-consensus-protocol Ouroboros/Consensus/Protocol/Ledger/Util.hs:45-51.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Any

from vibe.cardano.consensus.blockchain_time import SystemStart
from vibe.cardano.consensus.protocol.abstract import SecurityParam
from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer, PraosCanBeLeader
from vibe.cardano.crypto.vrf import CertifiedVRF, hash_vrf_vkey
from vibe.cardano.ledger.core.base_types import ActiveSlotCoeff, Nonce
from vibe.cardano.ledger.core.keys import VKey, hash_key

if TYPE_CHECKING:
    from vibe.cardano.consensus.hardfork.history.epoch_info import EpochInfo
    from vibe.cardano.consensus.protocol.hotkey import HotKey, KESInfo
    from vibe.cardano.consensus.protocol.tpraos_state import ChainDepState
    from vibe.cardano.protocol.praos.header import OCert
    from vibe.cardano.protocol.tpraos.api import TPraosLedgerView

__all__ = [
    "TPraosCannotForge",
    "TPraosCannotForgeKeyNotUsableYet",
    "TPraosCannotForgeWrongVRF",
    "TPraosConfig",
    "TPraosFields",
    "TPraosIsLeader",
    "TPraosParams",
    "TPraosToSign",
    "TickedTPraosState",
    "UnknownGenesisKeyInOverlaySchedule",
    "first_slot_of_epoch_of_slot",
    "forge_tpraos_fields",
    "forging_vrf_hash",
    "meets_leader_threshold",
    "mk_tpraos_params",
    "proto_max_major_pv",
    "tpraos_check_can_forge",
    "tpraos_check_is_leader",
]


# ---------------------------------------------------------------------------
# Fields required by TPraos in the header (T:87-160)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TPraosFields[ToSign]:
    """The TPraos fields of a forged header: the signed part and its KES signature.

    Haskell: ``data TPraosFields c toSign`` (T:91-95).
    """

    tpraos_signature: bytes
    tpraos_to_sign: ToSign


@dataclass(frozen=True, slots=True)
class TPraosToSign:
    """The TPraos fields the block signature covers.

    Haskell: ``data TPraosToSign c`` (T:104-127).

    Attributes:
        tpraos_to_sign_issuer_vk: The issuer's cold verification key.
        tpraos_to_sign_vrf_vk: The 32-byte VRF verification key.
        tpraos_to_sign_eta: The certified VRF output of the nonce (``CertifiedVRF Nonce``).
        tpraos_to_sign_leader: The certified VRF output of the leader value (``CertifiedVRF Natural``).
        tpraos_to_sign_ocert: The operational certificate.
    """

    tpraos_to_sign_issuer_vk: VKey
    tpraos_to_sign_vrf_vk: bytes
    tpraos_to_sign_eta: CertifiedVRF
    tpraos_to_sign_leader: CertifiedVRF
    tpraos_to_sign_ocert: OCert


@dataclass(frozen=True, slots=True)
class TPraosIsLeader:
    """Proof that the node may issue a block in the slot.

    Haskell: ``data TPraosIsLeader c`` (T:233-240).

    Attributes:
        tpraos_is_leader_eta: The certified nonce VRF output (``tpraosIsLeaderEta``).
        tpraos_is_leader_proof: The certified leader VRF output (``tpraosIsLeaderProof``).
        tpraos_is_leader_gen_vrf_hash: In the overlay schedule, the hash of the
            genesis delegate's registered VRF key; ``None`` (``Nothing``) otherwise.
    """

    tpraos_is_leader_eta: CertifiedVRF
    tpraos_is_leader_proof: CertifiedVRF
    tpraos_is_leader_gen_vrf_hash: bytes | None = None


def _derive_ver_key_vrf(sign_key_vrf: bytes) -> bytes:
    """``deriveVerKeyVRF`` for ``PraosVRF``: the last 32 bytes of ``seed || pk``.

    Haskell: vendor/cardano-base/cardano-crypto-praos/src/Cardano/Crypto/VRF/Praos.hs:444-449, 549.
    """
    if len(sign_key_vrf) != 64:
        raise ValueError(f"VRF sign key must be 64 bytes, got {len(sign_key_vrf)}")
    return bytes(sign_key_vrf[32:])


def _signable_representation(to_sign: object) -> bytes:
    """``getSignableRepresentation`` of what ``forgeTPraosFields`` signs (``KES.Signable``).

    Bytes are their own representation; a TPraos ``BHBody`` is ``serialize'
    (pvMajor (bprotver bh)) bh`` (cardano-protocol
    ``Cardano/Protocol/TPraos/BlockHeader.hs:174-175``).
    """
    if isinstance(to_sign, bytes | bytearray | memoryview):
        return bytes(to_sign)
    from vibe.cardano.protocol.tpraos.header import BHBody, signable_representation

    if isinstance(to_sign, BHBody):
        return signable_representation(to_sign)
    raise TypeError(f"no SignableRepresentation for {type(to_sign).__name__}")


def forge_tpraos_fields[ToSign](
    hot_key: HotKey,
    can_be_leader: PraosCanBeLeader,
    is_leader: TPraosIsLeader,
    mk_to_sign: Callable[[TPraosToSign], ToSign],
) -> TPraosFields[ToSign]:
    """Assemble and KES-sign the TPraos fields of a header being forged.

    ``ocert <- HotKey.getOCert hotKey``; the signed fields are the cold key
    (``praosCanBeLeaderColdVerKey``), ``deriveVerKeyVRF`` of the VRF signing
    key, the leader proof's two certificates and the opcert; ``toSign =
    mkToSign signedFields`` is signed with ``HotKey.sign`` through its
    ``SignableRepresentation``.

    Haskell: ``forgeTPraosFields`` (T:132-160).

    Raises:
        RuntimeError: from ``HotKey.getOCert`` or ``HotKey.sign`` on a poisoned key.
    """
    from vibe.cardano.consensus.protocol.hotkey import get_ocert, sign

    ocert = get_ocert(hot_key)
    signed_fields = TPraosToSign(
        tpraos_to_sign_issuer_vk=can_be_leader.praos_can_be_leader_cold_ver_key,
        tpraos_to_sign_vrf_vk=_derive_ver_key_vrf(can_be_leader.praos_can_be_leader_sign_key_vrf),
        tpraos_to_sign_eta=is_leader.tpraos_is_leader_eta,
        tpraos_to_sign_leader=is_leader.tpraos_is_leader_proof,
        tpraos_to_sign_ocert=ocert,
    )
    to_sign = mk_to_sign(signed_fields)
    signature = sign(hot_key, _signable_representation(to_sign))
    return TPraosFields(tpraos_signature=signature, tpraos_to_sign=to_sign)


# ---------------------------------------------------------------------------
# Parameters and configuration (T:172-257)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TPraosParams:
    """Node-independent TPraos parameters (``PartialConsensusConfig (TPraos c)``).

    Haskell: ``data TPraosParams`` (T:172-206).

    Attributes:
        tpraos_slots_per_kes_period: ``tpraosSlotsPerKESPeriod``.
        tpraos_leader_f: ``tpraosLeaderF``: the active slot coefficient.
        tpraos_security_param: ``tpraosSecurityParam``.
        tpraos_max_kes_evo: ``tpraosMaxKESEvo``.
        tpraos_quorum: ``tpraosQuorum``.
        tpraos_max_major_pv: ``tpraosMaxMajorPV``.
        tpraos_max_lovelace_supply: ``tpraosMaxLovelaceSupply``.
        tpraos_network_id: ``tpraosNetworkId``.
        tpraos_initial_nonce: ``tpraosInitialNonce`` (read when the Byron
            ``ChainDepState`` is translated to Shelley's).
        tpraos_system_start: ``tpraosSystemStart``.
    """

    tpraos_slots_per_kes_period: int
    tpraos_leader_f: ActiveSlotCoeff
    tpraos_security_param: SecurityParam
    tpraos_max_kes_evo: int
    tpraos_quorum: int
    tpraos_max_major_pv: MaxMajorProtVer
    tpraos_max_lovelace_supply: int
    tpraos_network_id: Any
    tpraos_initial_nonce: Nonce
    tpraos_system_start: SystemStart


def mk_tpraos_params(
    max_major_pv: MaxMajorProtVer, initial_nonce: Nonce, genesis: Any
) -> TPraosParams:
    """``mkTPraosParams maxMajorPV initialNonce genesis`` (T:208-231).

    ``genesis`` is a :class:`~vibe.cardano.ledger.eras.shelley.genesis.ShelleyGenesis`.
    ``protocolInfoCardano`` passes ``MaxMajorProtVer (pvMajor
    cardanoProtocolVersion)`` and ``shelleyBasedInitialNonce``
    (Cardano/Node.hs:588-589, 618-623); every TPraos era shares the result
    (Node.hs:654, 676, 695, 714).
    """
    return TPraosParams(
        tpraos_slots_per_kes_period=genesis.sg_slots_per_kes_period,
        tpraos_leader_f=genesis.sg_active_slot_coeff,
        tpraos_security_param=SecurityParam(genesis.sg_security_param),
        tpraos_max_kes_evo=genesis.sg_max_kes_evolutions,
        tpraos_quorum=genesis.sg_update_quorum,
        tpraos_max_major_pv=max_major_pv,
        tpraos_max_lovelace_supply=genesis.sg_max_lovelace_supply,
        tpraos_network_id=genesis.sg_network_id,
        tpraos_initial_nonce=initial_nonce,
        tpraos_system_start=SystemStart(genesis.sg_system_start),
    )


@dataclass(frozen=True, slots=True)
class TPraosConfig:
    """The static TPraos configuration (``ConsensusConfig (TPraos c)``).

    Haskell: ``data instance ConsensusConfig (TPraos c) = TPraosConfig`` (T:245-252).

    Attributes:
        tpraos_params: ``tpraosParams``.
        tpraos_epoch_info: ``tpraosEpochInfo``: may raise ``PastHorizonException``.
    """

    tpraos_params: TPraosParams
    tpraos_epoch_info: EpochInfo


def proto_max_major_pv(cfg: TPraosConfig) -> MaxMajorProtVer:
    """``instance HasMaxMajorProtVer (TPraos c)``: ``tpraosMaxMajorPV . tpraosParams`` (T:256-257)."""
    return cfg.tpraos_params.tpraos_max_major_pv


# ---------------------------------------------------------------------------
# CannotForge (T:457-509)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TPraosCannotForgeKeyNotUsableYet:
    """The wall-clock KES period is before the KES key's start period.

    A key past its end is caught earlier, by ``updateForgeState``
    (``HotKey.evolve`` reports ``KESCouldNotEvolve``).

    Haskell: constructor ``TPraosCannotForgeKeyNotUsableYet`` (T:462-474).

    Attributes:
        current_kes_period: The KES period of the wall-clock slot.
        start_kes_period: The KES key's start period.
    """

    current_kes_period: int
    start_kes_period: int


@dataclass(frozen=True, slots=True)
class TPraosCannotForgeWrongVRF:
    """We lead as a genesis delegate, but our VRF key is not the one registered for it.

    Haskell: constructor ``TPraosCannotForgeWrongVRF`` (T:475-480).

    Attributes:
        gen_vrf_hash: The registered VRF key hash of the delegate (first field).
        forging_vrf_hash: The hash of our own VRF verification key (second field).
    """

    gen_vrf_hash: bytes
    forging_vrf_hash: bytes


type TPraosCannotForge = TPraosCannotForgeKeyNotUsableYet | TPraosCannotForgeWrongVRF
"""Haskell: ``data TPraosCannotForge c`` (T:461-480)."""


def forging_vrf_hash(can_be_leader: PraosCanBeLeader) -> bytes:
    """``VRF.hashVerKeyVRF . VRF.deriveVerKeyVRF . praosCanBeLeaderSignKeyVRF``.

    The ``forgingVRFHash`` that ``shelleySharedBlockForging`` passes to
    ``tpraosCheckCanForge`` (ouroboros-consensus-cardano
    Shelley/Node/TPraos.hs:131-136): Blake2b-256 of the 32-byte VRF
    verification key (:func:`~vibe.cardano.crypto.vrf.hash_vrf_vkey`).
    """
    return hash_vrf_vkey(_derive_ver_key_vrf(can_be_leader.praos_can_be_leader_sign_key_vrf))


def tpraos_check_can_forge(
    cfg: TPraosConfig,
    forging_vrf_hash: bytes,
    cur_slot: int,
    is_leader: TPraosIsLeader,
    kes_info: KESInfo,
) -> TPraosCannotForge | None:
    """``None`` (``Right ()``) if we can forge, else the reason we cannot.

    The guards run in Haskell's order: first ``startPeriod > wallclockPeriod``
    (``TPraosCannotForgeKeyNotUsableYet wallclockPeriod startPeriod``, with
    ``wallclockPeriod = curSlot `div` tpraosSlotsPerKESPeriod``), then, in the
    overlay schedule, a registered VRF key hash other than ours
    (``TPraosCannotForgeWrongVRF genVRFHash forgingVRFHash``).

    Haskell: ``tpraosCheckCanForge`` (T:484-509).
    """
    wallclock_period = cur_slot // cfg.tpraos_params.tpraos_slots_per_kes_period
    start_period = kes_info.kes_start_period
    if start_period > wallclock_period:
        return TPraosCannotForgeKeyNotUsableYet(
            current_kes_period=wallclock_period, start_kes_period=start_period
        )
    gen_vrf_hash = is_leader.tpraos_is_leader_gen_vrf_hash
    if gen_vrf_hash is not None and bytes(gen_vrf_hash) != bytes(forging_vrf_hash):
        return TPraosCannotForgeWrongVRF(
            gen_vrf_hash=bytes(gen_vrf_hash), forging_vrf_hash=bytes(forging_vrf_hash)
        )
    return None


# ---------------------------------------------------------------------------
# checkIsLeader (T:298-370, T:432-453)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TickedTPraosState:
    """The TPraos chain-dependent state ticked to a slot, with the ledger view of that slot.

    Haskell: ``data instance Ticked TPraosState = TickedChainDepState
    {tickedTPraosStateChainDepState, tickedTPraosStateLedgerView}`` (T:298-301).
    ``tickChainDepState`` builds it (M7.3.18).

    Attributes:
        ticked_tpraos_state_chain_dep_state: The ledger's ``ChainDepState``
            (:class:`vibe.cardano.consensus.protocol.tpraos_state.ChainDepState`).
        ticked_tpraos_state_ledger_view: The ``TPraosLedgerView``
            (:class:`vibe.cardano.protocol.tpraos.api.TPraosLedgerView`).
    """

    ticked_tpraos_state_chain_dep_state: ChainDepState
    ticked_tpraos_state_ledger_view: TPraosLedgerView


def first_slot_of_epoch_of_slot(ei: EpochInfo, slot: int) -> int:
    """``epochInfoFirst ei =<< epochInfoEpoch ei slot``.

    Haskell: ``firstSlotOfEpochOfSlot`` (Protocol/Ledger/Util.hs:45-51), over
    ``History.toPureEpochInfo``: a ``PastHorizonException`` propagates.
    """
    return ei.epoch_info_first(ei.epoch_info_epoch(slot))


def meets_leader_threshold(
    cfg: TPraosConfig, ledger_view: TPraosLedgerView, key_hash: bytes, cert_nat: CertifiedVRF
) -> bool:
    """``checkLeaderValue (certifiedOutput certNat) r (tpraosLeaderF tpraosParams)``.

    ``r = maybe 0 individualPoolStake (Map.lookup keyHash poolDistr)``. Unlike
    Praos's, the value checked is the certified VRF output itself (64 bytes,
    ``certNatMax = 2^512``), not its ``"L"``-prefixed hash.

    Haskell: ``meetsLeaderThreshold`` (T:432-453); ``checkLeaderValue`` is
    cardano-protocol ``Cardano/Protocol/TPraos/BlockHeader.hs:341-352``
    (:func:`vibe.cardano.consensus.protocol.leader.check_leader_value`).
    """
    from vibe.cardano.consensus.protocol.leader import check_leader_value

    entry = ledger_view.tplv_pool_distr.un_pool_distr.get(key_hash)
    sigma = entry.individual_pool_stake if entry is not None else Fraction(0)
    return check_leader_value(cert_nat.output, sigma, cfg.tpraos_params.tpraos_leader_f)


class UnknownGenesisKeyInOverlaySchedule(RuntimeError):
    """Haskell's ``error "unknown genesis key in overlay schedule"`` (T:350-351).

    The overlay schedule named a genesis key that ``tplvGenDelegs`` does not
    hold; the schedule is built from that very key set, so this cannot happen
    on a consistent ledger view.
    """


def tpraos_check_is_leader(
    cfg: TPraosConfig,
    can_be_leader: PraosCanBeLeader,
    slot: int,
    ticked: TickedTPraosState,
) -> TPraosIsLeader | None:
    """``Just`` the leader proof if this node may forge in ``slot``, else ``Nothing`` (``None``).

    With ``eta0 = ticknStateEpochNonce``, ``rho = evalCertified (mkSeed seedEta
    slot eta0)`` and ``y = evalCertified (mkSeed seedL slot eta0)`` under the
    credentials' VRF key, ``lookupInOverlaySchedule firstSlot gkeys d f slot``
    (``firstSlot = firstSlotOfEpochOfSlot``, ``gkeys`` the genesis keys of
    ``tplvGenDelegs``, ``d = tplvD``, ``f = tpraosLeaderF``) decides:

    * ``Nothing`` (a Praos slot): ``TPraosIsLeader rho y Nothing`` iff
      :func:`meets_leader_threshold` holds for ``hashKey coldVK`` and ``y``;
    * ``Just NonActiveSlot``: nobody forges;
    * ``Just (ActiveSlot gk)``: if ``gk``'s delegate is ``hashKey coldVK``,
      ``TPraosIsLeader rho y (Just genDlgVRFHash)`` (the leader value is not
      checked); another delegate: ``Nothing``; ``gk`` missing from the map:
      Haskell's ``error``.

    The VRF proofs are evaluated only where Haskell's lazy ``rho`` and ``y``
    (``where`` bindings, T:362-366) are forced: a Praos slot evaluates ``y``
    for the threshold and ``rho`` only if it leads; a ``NonActiveSlot`` or
    another delegate's slot evaluates neither. ``firstSlot`` is always forced
    (``isOverlaySlot`` reads it for every ``d``), so a ``PastHorizonException``
    surfaces as in Haskell.

    Haskell: ``checkIsLeader`` of ``instance ConsensusProtocol (TPraos c)`` (T:318-370).

    Raises:
        UnknownGenesisKeyInOverlaySchedule: Haskell's ``error`` (T:350-351).
        PastHorizonException: from the epoch info (``toPureEpochInfo``).
    """
    from vibe.cardano.consensus.protocol.leader import _eval_certified
    from vibe.cardano.protocol.tpraos.header import SEED_ETA, SEED_L, mk_seed
    from vibe.cardano.protocol.tpraos.overlay import NonActiveSlot, lookup_in_overlay_schedule

    chain_state = ticked.ticked_tpraos_state_chain_dep_state
    lv = ticked.ticked_tpraos_state_ledger_view
    # Map.keysSet / Map.lookup over the key hashes' bytes (Haskell's Ord on Hash).
    dlg_map = {bytes(k): v for k, v in lv.tplv_gen_delegs.gen_delegs.items()}
    first_slot = first_slot_of_epoch_of_slot(cfg.tpraos_epoch_info, slot)
    eta0 = chain_state.cs_tickn.tickn_state_epoch_nonce
    vkh_cold = bytes(hash_key(can_be_leader.praos_can_be_leader_cold_ver_key))
    sk_vrf = can_be_leader.praos_can_be_leader_sign_key_vrf

    def rho() -> CertifiedVRF:
        return _eval_certified(mk_seed(SEED_ETA, slot, eta0), sk_vrf)

    def y() -> CertifiedVRF:
        return _eval_certified(mk_seed(SEED_L, slot, eta0), sk_vrf)

    overlay = lookup_in_overlay_schedule(
        first_slot, dlg_map.keys(), lv.tplv_d, cfg.tpraos_params.tpraos_leader_f, slot
    )
    if overlay is None:
        y_cert = y()
        if meets_leader_threshold(cfg, lv, vkh_cold, y_cert):
            return TPraosIsLeader(
                tpraos_is_leader_eta=rho(),
                tpraos_is_leader_proof=y_cert,
                tpraos_is_leader_gen_vrf_hash=None,
            )
        return None
    if isinstance(overlay, NonActiveSlot):
        return None
    pair = dlg_map.get(overlay.genesis_key_hash)
    if pair is None:
        raise UnknownGenesisKeyInOverlaySchedule("unknown genesis key in overlay schedule")
    if bytes(pair.key_hash) == vkh_cold:
        return TPraosIsLeader(
            tpraos_is_leader_eta=rho(),
            tpraos_is_leader_proof=y(),
            tpraos_is_leader_gen_vrf_hash=bytes(pair.vrf_hash),
        )
    return None
