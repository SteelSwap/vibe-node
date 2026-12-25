"""Protocol-version gates of the Conway ledger, in one place.

Every place where the Haskell ledger branches on ``pvMajor`` is a named
predicate here, so rules never compare protocol versions inline and the
PV 9 → 10 → 11 behaviour of the 11.2.4 node can be audited from one table.

Haskell sources (vendor/cardano-ledger at the 11.2.4 pin):

* ``hardfork*`` predicates: eras/shelley/impl/src/Cardano/Ledger/Shelley/Era.hs:231-262,
  eras/conway/impl/src/Cardano/Ledger/Conway/Era.hs:255-266.
* inline gates: eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/Utxo.hs:222-227
  (``disjointRefInputs``), eras/conway/impl/src/Cardano/Ledger/Conway/TxInfo.hs:512
  (PlutusV3 ``TxInfo``), eras/conway/impl/src/Cardano/Ledger/Conway/PParams.hs:953-954
  (``ppuWellFormed``), eras/conway/impl/src/Cardano/Ledger/Conway/Rules/HardFork.hs:70-77
  (``hardforkTransition``), eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Rules/Utxow.hs:294-298
  (``checkScriptIntegrityHash``, reused by Babbage and Conway UTXOW),
  eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Deleg.hs:282-295
  (``ConwayDelegCert`` → ``processDelegationInternal``).
* era bounds ``ProtVerLow``/``ProtVerHigh``:
  libs/cardano-ledger-core/internal/Cardano/Ledger/Internal/Definition/Era.hs:124-133.
"""

from __future__ import annotations

import enum

from vibe.cardano.ledger.core.base_types import ProtVer

__all__ = [
    "BABBAGE_PROT_VER_HIGH",
    "CONWAY_PROT_VER_HIGH",
    "CONWAY_PROT_VER_LOW",
    "HardForkStateUpdate",
    "alonzo_script_integrity_mismatch_reports_expected_bytes",
    "babbage_check_disjoint_ref_inputs",
    "conway_deleg_preserve_incorrect_delegation",
    "conway_tx_info_check_ref_inputs_disjoint",
    "hard_fork_state_update",
    "hardfork_allegra_aggregated_rewards",
    "hardfork_alonzo_allow_mir_transfer",
    "hardfork_alonzo_validate_pool_account_address_net_id",
    "hardfork_babbage_forgo_reward_prefilter",
    "hardfork_conway_bootstrap_phase",
    "hardfork_conway_deleg_incorrect_deposits_and_refunds",
    "hardfork_conway_disallow_duplicated_vrf_keys",
    "hardfork_conway_disallow_unelected_committee_from_voting",
    "ppu_well_formed_checks_n_opt",
    "restrict_pool_metadata_hash",
]

#: ``ProtVerHigh BabbageEra`` (Definition/Era.hs:125).
BABBAGE_PROT_VER_HIGH = 8
#: ``ProtVerLow ConwayEra`` / ``ProtVerHigh ConwayEra`` (Definition/Era.hs:132-133).
CONWAY_PROT_VER_LOW = 9
CONWAY_PROT_VER_HIGH = 11


# -- Shelley/Era.hs -----------------------------------------------------------


def hardfork_allegra_aggregated_rewards(pv: ProtVer) -> bool:
    """``pvMajor pv > 2`` (Shelley/Era.hs:231-232)."""
    return pv.major > 2


def hardfork_alonzo_allow_mir_transfer(pv: ProtVer) -> bool:
    """``pvMajor pv > 4`` (Shelley/Era.hs:241-244)."""
    return pv.major > 4


def hardfork_alonzo_validate_pool_account_address_net_id(pv: ProtVer) -> bool:
    """``pvMajor pv > 4`` (Shelley/Era.hs:248-251)."""
    return pv.major > 4


def hardfork_babbage_forgo_reward_prefilter(pv: ProtVer) -> bool:
    """``pvMajor pv > 6`` (Shelley/Era.hs:256-257)."""
    return pv.major > 6


def hardfork_conway_disallow_duplicated_vrf_keys(pv: ProtVer) -> bool:
    """``pvMajor pv > 10`` (Shelley/Era.hs:259-262)."""
    return pv.major > 10


def restrict_pool_metadata_hash(pv: ProtVer) -> bool:
    """``restrictPoolMetadataHash pv = pv > ProtVer 4 0`` (Shelley/SoftForks.hs:11-14).

    A soft fork, so it compares the whole ``ProtVer``: PV 4.1 already restricts.
    """
    return pv > ProtVer(4, 0)


# -- Conway/Era.hs ------------------------------------------------------------


def hardfork_conway_bootstrap_phase(pv: ProtVer) -> bool:
    """``pvMajor pv == 9`` (Conway/Era.hs:256-257)."""
    return pv.major == 9


def hardfork_conway_disallow_unelected_committee_from_voting(pv: ProtVer) -> bool:
    """``pvMajor pv > 10`` (Conway/Era.hs:261-262)."""
    return pv.major > 10


def hardfork_conway_deleg_incorrect_deposits_and_refunds(pv: ProtVer) -> bool:
    """``pvMajor pv > 10`` (Conway/Era.hs:265-266)."""
    return pv.major > 10


# -- inline gates ---------------------------------------------------------------


def babbage_check_disjoint_ref_inputs(pv: ProtVer) -> bool:
    """``disjointRefInputs`` runs when ``eraProtVerHigh @BabbageEra < pvMajor < 11``.

    Babbage/Rules/Utxo.hs:222-227: inside Conway that is PV 9 and 10 only.
    """
    return BABBAGE_PROT_VER_HIGH < pv.major < 11


def conway_tx_info_check_ref_inputs_disjoint(pv: ProtVer) -> bool:
    """PlutusV3 ``TxInfo`` rejects overlapping inputs/reference inputs from PV 11 (TxInfo.hs:512)."""
    return pv.major >= 11


def ppu_well_formed_checks_n_opt(pv: ProtVer) -> bool:
    """``ppuWellFormed``: ``pvMajor pv < 11 || isValid (/= 0) ppuNOptL`` (PParams.hs:953-954).

    True when a zero ``nOpt`` in an update makes it ill-formed (PV 11 on).
    """
    return not pv.major < 11


def alonzo_script_integrity_mismatch_reports_expected_bytes(pv: ProtVer) -> bool:
    """Which UTXOW failure a script-integrity hash mismatch raises.

    ``checkScriptIntegrityHash``: ``PPViewHashesDontMatch mismatch`` while
    ``pvMajor < 11``, ``ScriptIntegrityHashMismatch mismatch expectedBytes``
    from PV 11 (Alonzo/Rules/Utxow.hs:294-298). True selects the PV 11 form.
    """
    return not pv.major < 11


def conway_deleg_preserve_incorrect_delegation(pv: ProtVer) -> bool:
    """``pvMajor pv < 10``: the ``preserveIncorrectDelegation`` flag of a ``ConwayDelegCert``.

    Conway/Rules/Deleg.hs:282-295 passes it to ``processDelegationInternal``
    (Deleg.hs:323-335), which then keeps the old DRep's reverse delegation
    (ledger issue #4772) during the bootstrap phase.
    """
    return pv.major < 10


class HardForkStateUpdate(enum.Enum):
    """What ``hardforkTransition`` does to the ledger state for a new PV (HardFork.hs:70-77)."""

    NONE = "id"
    UPDATE_DREP_DELEGATIONS = "updateDRepDelegations"
    POPULATE_VRF_KEY_HASHES = "oldPopulateVRFKeyHashes"


def hard_fork_state_update(new_pv: ProtVer) -> HardForkStateUpdate:
    """Select the ``HARDFORK`` rule's state update for ``newPv`` (HardFork.hs:73-77)."""
    if new_pv.major == 10:
        return HardForkStateUpdate.UPDATE_DREP_DELEGATIONS
    if new_pv.major == 11:
        return HardForkStateUpdate.POPULATE_VRF_KEY_HASHES
    return HardForkStateUpdate.NONE
