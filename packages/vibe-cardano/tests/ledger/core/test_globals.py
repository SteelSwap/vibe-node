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


# --- Globals against the 11.2.4 node's own answers (M7.4.1) ---------------------------
#
# ``mkShelleyGlobals genesis`` (Genesis.hs:768-791) reads only fields that the node's
# ``GetGenesisConfig`` answer carries: it is ``compactGenesis genesis`` of the
# ``ShelleyGenesis`` the node built its ``Globals`` from (``shelleyLedgerCompactGenesis``
# and ``shelleyLedgerGlobals`` of one genesis, ouroboros-consensus 88ae3dbc
# Shelley/Ledger/Config.hs:120-147). The stability window the node computes is in its
# ``GetInterpreter`` answer: every Shelley-based era's ``eraSafeZone =
# StandardSafeZone (computeStabilityWindow k f)`` and ``eraGenesisWin`` of the same
# window (Shelley/Ledger/Ledger.hs:164-181). Both answers are frozen in
# ``tests/conformance/vectors/network/n2c_cli.jsonl``: cardano-cli 11.7.0.0's
# ``query tip`` against a live cardano-node 11.2.4 devnet (``n2c_cli.meta.json``),
# whose genesis files are frozen beside it (``n2c-cli/env``).

#: The capture's ``query tip`` connections: 0 is the era probe (``GetCurrentEra``, then
#: ``GetGenesisConfig`` in Conway); 1 asks ``GetInterpreter``, the block number, the
#: chain point and ``GetSystemStart``.
_GENESIS_CONFIG_QUERY = (
    "8203820082008206810b"  # BlockQuery (QueryIfCurrent Conway GetGenesisConfig)
)
_INTERPRETER_QUERY = "8203820082028100"  # MsgQuery (BlockQuery (QueryHardFork GetInterpreter))
_SYSTEM_START_QUERY = "82038101"  # MsgQuery GetSystemStart


def _lsq_reply(connection: int, query_hex: str) -> bytes:
    """The node's ``MsgResult`` payload (after ``[4, ...]``) to ``query_hex`` in ``query tip``."""
    from vibe.tools.oracle import n2c_cli

    (row,) = [r for r in n2c_cli.load_transcript() if r.id == "query-tip"]
    conn = row.connections[connection]
    (reply,) = [
        ex.replies[0]
        for ex in n2c_cli.exchanges(conn, n2c_cli.LOCAL_STATE_QUERY)
        if ex.sent.hex() == query_hex
    ]
    assert reply[:2] == bytes.fromhex("8204")  # MsgResult
    return reply[2:]


def _haskell_compact_genesis():
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.consensus.shelley.legacy_shelley_genesis import (
        decode_shelley_genesis_no_extra_config,
    )

    body = _lsq_reply(0, _GENESIS_CONFIG_QUERY)
    d = VersionedDecoder(body, Version(0))
    assert d.decode_list_len() == 1  # QueryIfCurrent's Right (encodeEitherMismatch)
    genesis = decode_shelley_genesis_no_extra_config(d)
    assert d.at_end()
    return genesis


def _vibe_genesis():
    from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json
    from vibe.tools.oracle import n2c_cli

    return shelley_genesis_from_json(
        _aeson.loads((n2c_cli.FIXTURE / "env/shelley-genesis.json").read_bytes())
    )


def test_vibe_reads_the_genesis_the_node_answers():
    """The devnet genesis file, read by vibe, is the node's ``GetGenesisConfig`` answer.

    Every field ``mkShelleyGlobals`` reads (start, network, f, k, KES, quorum, supply)
    is in it; the whole record is compared.
    """
    from vibe.cardano.consensus.shelley.legacy_shelley_genesis import compact_genesis

    assert compact_genesis(_vibe_genesis()) == _haskell_compact_genesis()


def test_globals_match_the_haskell_devnet_node():
    """``mkShelleyGlobals`` of the node's genesis, field by field, and its stability window.

    The left side is vibe's ``Globals`` of the genesis file; the right is
    ``mkShelleyGlobals`` transcribed on the node's ``GetGenesisConfig`` answer, the
    stability window being the one the node itself computed (its ``GetInterpreter``
    safe zones and genesis windows) and the start its ``GetSystemStart`` answer.
    """
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.consensus.blockchain_time import SystemStart
    from vibe.cardano.consensus.hardfork.history.era_params import StandardSafeZone
    from vibe.cardano.consensus.hardfork.history.qry import decode_interpreter
    from vibe.cardano.consensus.ledger.query_result import (
        decode_utc_time,
        utc_time_of_system_start,
    )

    hs = _haskell_compact_genesis()
    vibe = mk_shelley_globals(_vibe_genesis(), epoch_info=None)

    assert vibe.active_slot_coeff.val == hs.sg_active_slots_coeff
    assert vibe.active_slot_coeff == mk_active_slot_coeff(hs.sg_active_slots_coeff)
    assert vibe.max_kes_evo == hs.sg_max_kes_evolutions
    assert vibe.max_lovelace_supply == hs.sg_max_lovelace_supply
    assert vibe.network_id is hs.sg_network_id
    assert vibe.quorum == hs.sg_update_quorum
    assert vibe.security_parameter == hs.sg_security_param
    assert vibe.slots_per_kes_period == hs.sg_slots_per_kes_period
    assert utc_time_of_system_start(SystemStart(vibe.system_start)) == hs.sg_system_start
    d = VersionedDecoder(_lsq_reply(1, _SYSTEM_START_QUERY), Version(0))
    assert utc_time_of_system_start(SystemStart(vibe.system_start)) == decode_utc_time(d)

    # The node's own computeStabilityWindow, in every Shelley-based era of its summary
    # (era 0 is Byron, whose window is its genesis k).
    interpreter = decode_interpreter(_lsq_reply(1, _INTERPRETER_QUERY), 7)
    shelley_based = interpreter.summary.eras[1:]
    assert len(shelley_based) == 6
    for era in shelley_based:
        assert era.era_params.era_safe_zone == StandardSafeZone(vibe.stability_window)
        assert era.era_params.era_genesis_win == vibe.stability_window
    # computeRandomnessStabilisationWindow: ceiling (4k / f) (StabilityWindow.hs:28-34) of
    # the node's k and f; no node answer carries it.
    k, f = hs.sg_security_param, hs.sg_active_slots_coeff.unbound_rational()
    assert vibe.randomness_stabilisation_window == -(-4 * k // f)
    assert (vibe.stability_window, vibe.randomness_stabilisation_window) == (300, 400)


@pytest.mark.oracle
@pytest.mark.skip(
    reason="oracle: compare mk_shelley_globals for the preview, preprod and mainnet genesis "
    "files with an 11.2.4 node's GetGenesisConfig for each (the devnet's is checked above, "
    "test_globals_match_the_haskell_devnet_node); held in docs/development/milestones.md (M7.4.1)"
)
def test_globals_match_haskell_for_public_networks():
    raise AssertionError("unreachable until a node per public network answers")
