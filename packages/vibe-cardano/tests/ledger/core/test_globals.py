"""``mkShelleyGlobals`` (Cardano.Ledger.Shelley.Genesis, Genesis.hs:768-791)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from fractions import Fraction

import pytest

from vibe.cardano.ledger.core import _aeson
from vibe.cardano.ledger.core.base_types import (
    ActiveSlotCoeff,
    Network,
    NonZero,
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


def test_mk_shelley_globals_refuses_zero_security_param():
    """``securityParameter :: NonZero Word64`` (BaseTypes.hs:780): no ``Globals`` has k = 0."""
    asc = mk_active_slot_coeff(PositiveUnitInterval.bound_rational(Fraction(1, 20)))
    g = _Genesis(datetime(2022, 10, 25, tzinfo=UTC), Network.TESTNET, asc, 0, 62, 129600, 5, 1)
    with pytest.raises(ValueError, match="NonZero"):
        mk_shelley_globals(g, epoch_info=None)


def test_security_param_json_rejects_zero():
    """``obj .: "securityParam"`` parses a ``NonZero Word64`` (Genesis.hs:312, 502).

    ``parseJSON v >>= nonZeroM`` fails on 0 with Haskell's own message
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes/NonZero.hs:108-109, 126-129).
    """

    def word64(v: object) -> int:
        return _aeson.parse_bounded_integral(v, 0, 2**64 - 1, "Word64")

    genesis = _aeson.loads('{"securityParam": 0}')
    with pytest.raises(
        _aeson.JsonParseError, match="Encountered zero while trying to construct a NonZero value"
    ):
        NonZero.from_json(genesis["securityParam"], word64)
    assert NonZero.from_json(_aeson.loads("2160"), word64).un_non_zero == 2160


@pytest.mark.oracle
@pytest.mark.skip(
    reason="oracle: compare mk_shelley_globals for the preview, preprod and mainnet genesis "
    "files with the 11.2.4 node's GetGenesisConfig / Globals (needs m7.0.8 oracle harness)"
)
def test_globals_match_haskell_for_public_networks():
    raise AssertionError("unreachable until the oracle harness lands")
