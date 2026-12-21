"""``mkShelleyGlobals`` (Cardano.Ledger.Shelley.Genesis, Genesis.hs:768-791)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from fractions import Fraction

import pytest

from vibe.cardano.ledger.core.base_types import (
    ActiveSlotCoeff,
    Network,
    PositiveUnitInterval,
    mk_active_slot_coeff,
    mk_shelley_globals,
)


@dataclass(frozen=True)
class _Genesis:
    sg_system_start: datetime
    sg_network_id: Network
    sg_active_slot_coeff: ActiveSlotCoeff
    sg_security_param: int
    sg_max_kes_evolutions: int
    sg_slots_per_kes_period: int
    sg_update_quorum: int
    sg_max_lovelace_supply: int


def test_mk_shelley_globals_field_mapping():
    asc = mk_active_slot_coeff(PositiveUnitInterval.bound_rational(Fraction(1, 20)))
    g = _Genesis(
        datetime(2022, 10, 25, tzinfo=UTC),
        Network.TESTNET,
        asc,
        432,
        62,
        129600,
        5,
        45_000_000_000_000_000,
    )
    glob = mk_shelley_globals(g, epoch_info="epoch-info")
    assert glob.epoch_info == "epoch-info"
    assert glob.security_parameter == 432
    assert glob.active_slot_coeff is asc
    assert glob.network_id is Network.TESTNET
    assert (glob.max_kes_evo, glob.quorum, glob.slots_per_kes_period) == (62, 5, 129600)
    # computeStabilityWindow / computeRandomnessStabilisationWindow = ceiling (3k/f), (4k/f)
    # (Shelley/StabilityWindow.hs:14-34).
    assert (glob.stability_window, glob.randomness_stabilisation_window) == (25920, 34560)


@pytest.mark.oracle
@pytest.mark.skip(
    reason="oracle: compare mk_shelley_globals for the preview, preprod and mainnet genesis "
    "files with the 11.2.4 node's GetGenesisConfig / Globals (needs m7.0.8 oracle harness)"
)
def test_globals_match_haskell_for_public_networks():
    raise AssertionError("unreachable until the oracle harness lands")
