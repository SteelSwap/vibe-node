"""TPraos ``checkIsLeader`` and the overlay schedule (M7.8.8b, FORGE-8).

Frozen vectors for:

* ``classifyOverlaySlot`` / ``lookupInOverlaySchedule``
  (cardano-protocol-tpraos ``Rules/Overlay.hs:314-344``): tables worked by
  hand from Haskell's formulas for d in {0, 1/2, 1, 11/20} and f in {1/20,
  1/5}, the genesis key picked by ``Set.elemAt`` (ascending bytes), exact
  rationals (a float ``d`` changes the 11/20 row), and the Shelley spec's
  count of ``ceiling (d * epochLength)`` overlay slots per epoch;
* ``checkIsLeader`` of ``ConsensusProtocol (TPraos c)``
  (ouroboros-consensus-protocol ``Protocol/TPraos.hs:318-370``): in a Praos
  slot over the 600 seeded rows of the 11.2.4 leader oracle
  (``golden/check_is_leader.oracle.jsonl``: VRF keys, slots, epoch nonces,
  pool distributions, f), whose ``mkInputVRF`` hash anchors ``mkSeed``; in an
  overlay slot the delegate, the non-delegate and the non-active cases; and
  the two certificates verify against ``mkSeed seedEta`` and ``mkSeed seedL``.
"""

from __future__ import annotations

import json
from fractions import Fraction
from functools import cache
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from vibe.cardano.consensus.blockchain_time import slot_length_from_sec
from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info
from vibe.cardano.consensus.protocol.abstract import SecurityParam
from vibe.cardano.consensus.protocol.leader import check_leader_value
from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer, PraosCanBeLeader
from vibe.cardano.consensus.protocol.tpraos import (
    TickedTPraosState,
    TPraosCannotForgeWrongVRF,
    TPraosConfig,
    TPraosIsLeader,
    TPraosParams,
    forging_vrf_hash,
    tpraos_check_can_forge,
    tpraos_check_is_leader,
)
from vibe.cardano.consensus.protocol.tpraos_state import ChainDepState, PrtclState, TicknState
from vibe.cardano.crypto.vrf import verify_certified, vrf_keypair_from_seed
from vibe.cardano.ledger.core.base_types import (
    NEUTRAL_NONCE,
    ActiveSlotCoeff,
    Nonce,
    PositiveUnitInterval,
    mk_active_slot_coeff,
)
from vibe.cardano.ledger.core.keys import GenDelegPair, GenDelegs, VKey, hash_key
from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake, PoolDistr
from vibe.cardano.protocol.tpraos.api import TPraosLedgerView
from vibe.cardano.protocol.tpraos.header import SEED_ETA, SEED_L, mk_seed
from vibe.cardano.protocol.tpraos.overlay import (
    NON_ACTIVE_SLOT,
    ActiveSlot,
    classify_overlay_slot,
    lookup_in_overlay_schedule,
)

GOLDEN = Path(__file__).resolve().parent / "golden"
IS_LEADER = GOLDEN / "check_is_leader.oracle.jsonl"

EPOCH_SIZE = 100


@cache
def _asc(n: int, d: int) -> ActiveSlotCoeff:
    f = PositiveUnitInterval.bound_rational(Fraction(n, d))
    assert f is not None
    return mk_active_slot_coeff(f)


#: Three genesis keys, deliberately not in byte order: ``Set.elemAt`` sorts them.
G0, G1, G2 = b"\x01" * 28, b"\x05" * 28, b"\x09" * 28
GKEYS_UNSORTED = (G2, G0, G1)


# ---------------------------------------------------------------------------
# classifyOverlaySlot / lookupInOverlaySchedule (Overlay.hs:314-344)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "d", "f", "slot", "expected"),
    [
        # d = 0 (every era from Babbage; Alonzo on the public networks): no overlay slot.
        (0, Fraction(0), (1, 20), 0, None),
        (0, Fraction(0), (1, 20), 40, None),
        # d = 1: every slot is an overlay slot; position = slot - first; ascInv = 20.
        (0, Fraction(1), (1, 20), 0, ActiveSlot(G0)),
        (0, Fraction(1), (1, 20), 1, NON_ACTIVE_SLOT),
        (0, Fraction(1), (1, 20), 19, NON_ACTIVE_SLOT),
        (0, Fraction(1), (1, 20), 20, ActiveSlot(G1)),
        (0, Fraction(1), (1, 20), 40, ActiveSlot(G2)),
        (0, Fraction(1), (1, 20), 60, ActiveSlot(G0)),
        # d = 1/2: the even offsets are overlay slots, position = offset / 2.
        (0, Fraction(1, 2), (1, 20), 0, ActiveSlot(G0)),
        (0, Fraction(1, 2), (1, 20), 1, None),
        (0, Fraction(1, 2), (1, 20), 2, NON_ACTIVE_SLOT),
        (0, Fraction(1, 2), (1, 20), 40, ActiveSlot(G1)),
        (0, Fraction(1, 2), (1, 20), 80, ActiveSlot(G2)),
        (0, Fraction(1, 2), (1, 20), 120, ActiveSlot(G0)),
        # The offset counts from the epoch's first slot.
        (1000, Fraction(1, 2), (1, 20), 1040, ActiveSlot(G1)),
        (1000, Fraction(1, 2), (1, 20), 1041, None),
        # Exact rationals: 100 * (11/20) = 55 (a float gives 55.00000000000001, ceiling 56);
        # with f = 1/5, ascInv = 5, so position 55 is active (genesisIdx 11 mod 3 = 2);
        # position 56 would be non-active.
        (0, Fraction(11, 20), (1, 5), 100, ActiveSlot(G2)),
        (0, Fraction(11, 20), (1, 5), 99, None),
    ],
)
def test_lookup_in_overlay_schedule(
    first: int, d: Fraction, f: tuple[int, int], slot: int, expected: Any
) -> None:
    assert lookup_in_overlay_schedule(first, GKEYS_UNSORTED, d, _asc(*f), slot) == expected


def test_float_d_would_disagree_on_the_exact_rational_row() -> None:
    """The row above that pins exact arithmetic really separates exact from float."""
    import math

    assert math.ceil(100 * (11 / 20)) == 56
    assert math.ceil(Fraction(100) * Fraction(11, 20)) == 55


@pytest.mark.parametrize(
    "d", [Fraction(0), Fraction(1, 10), Fraction(3, 10), Fraction(1, 2), Fraction(1)]
)
def test_an_epoch_has_ceiling_d_times_its_length_overlay_slots(d: Fraction) -> None:
    """``isOverlaySlot`` telescopes: ``ceiling (d * epochLength)`` overlay slots per epoch.

    The Shelley ledger spec's overlay schedule (``isOverlaySlot``,
    cardano-ledger-core Slot.hs:117-130): ``step (s + 1) > step s`` counts each
    increment of ``ceiling (s * d)`` once.
    """
    import math

    asc = _asc(1, 20)
    n = 2 * EPOCH_SIZE
    looked = [lookup_in_overlay_schedule(500, GKEYS_UNSORTED, d, asc, 500 + s) for s in range(n)]
    assert sum(x is not None for x in looked) == math.ceil(Fraction(d) * n)


def test_an_active_slot_with_no_genesis_keys_divides_by_zero() -> None:
    """``position `div` ascInv `mod` length gkeys`` with no keys: Haskell's ``divide by zero``."""
    with pytest.raises(ZeroDivisionError):
        classify_overlay_slot(0, (), Fraction(1), _asc(1, 20), 0)
    assert classify_overlay_slot(0, (), Fraction(1), _asc(1, 20), 1) == NON_ACTIVE_SLOT


# ---------------------------------------------------------------------------
# checkIsLeader (TPraos.hs:318-370)
# ---------------------------------------------------------------------------


def _cfg(f: ActiveSlotCoeff) -> TPraosConfig:
    # checkIsLeader reads tpraosLeaderF and tpraosEpochInfo.
    params = TPraosParams(
        tpraos_slots_per_kes_period=129600,
        tpraos_leader_f=f,
        tpraos_security_param=SecurityParam(2160),
        tpraos_max_kes_evo=62,
        tpraos_quorum=5,
        tpraos_max_major_pv=MaxMajorProtVer(11),
        tpraos_max_lovelace_supply=45 * 10**15,
        tpraos_network_id=None,
        tpraos_initial_nonce=NEUTRAL_NONCE,
        tpraos_system_start=None,  # type: ignore[arg-type]
    )
    return TPraosConfig(params, fixed_epoch_info(EPOCH_SIZE, slot_length_from_sec(1)))


def _distr(rows: list) -> PoolDistr:
    return PoolDistr(
        un_pool_distr={
            bytes.fromhex(p): IndividualPoolStake(
                individual_pool_stake=Fraction(*s),
                individual_total_pool_stake=1,  # type: ignore[arg-type]
                individual_pool_stake_vrf=bytes.fromhex(v),  # type: ignore[arg-type]
                individual_pool_stake_bls=None,
            )
            for p, s, v in rows
        },
        pd_total_active_stake=45 * 10**15,  # type: ignore[arg-type]
    )


def _ticked(
    eta0: Nonce, distr: PoolDistr, d: Fraction = Fraction(0), gen_delegs: dict | None = None
) -> TickedTPraosState:
    cds = ChainDepState(
        cs_protocol=PrtclState(MappingProxyType({}), NEUTRAL_NONCE, NEUTRAL_NONCE),
        cs_tickn=TicknState(
            tickn_state_epoch_nonce=eta0, tickn_state_prev_hash_nonce=NEUTRAL_NONCE
        ),
        cs_lab_nonce=NEUTRAL_NONCE,
    )
    lv = TPraosLedgerView(
        tplv_d=d,  # type: ignore[arg-type]
        tplv_extra_entropy=NEUTRAL_NONCE,
        tplv_pool_distr=distr,
        tplv_gen_delegs=GenDelegs(MappingProxyType(gen_delegs or {})),
        tplv_chain_checks=None,  # type: ignore[arg-type]
    )
    return TickedTPraosState(cds, lv)


def _nonce(h: str | None) -> Nonce:
    return NEUTRAL_NONCE if h is None else Nonce(bytes.fromhex(h))


@cache
def _oracle_rows() -> list[dict]:
    text = IS_LEADER.read_bytes().decode()
    return [json.loads(line) for line in text.splitlines() if line]


def _xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b, strict=True))


@pytest.mark.golden
def test_praos_slots_lead_on_the_certified_leader_value() -> None:
    """With d = 0 every slot is a Praos slot: ``meetsLeaderThreshold`` on ``y``.

    Over the oracle's 600 (key, slot, nonce, distribution, f) rows:
    ``mkSeed seedL slot eta0`` is the oracle's ``mkInputVRF`` hash XOR ``seedL``
    (both Blake2b-256 of ``word64BE slot <> nonce``); the node leads iff
    ``checkLeaderValue (certifiedOutput y) sigma f`` (TPraos.hs:432-453, the
    raw 64-byte output, not Praos's ``"L"`` hash); a leader's ``rho`` and ``y``
    verify under the VRF key against their seeds; the genesis VRF hash is
    ``Nothing``.
    """
    rows = _oracle_rows()
    assert len(rows) == 600
    leaders = 0
    for r in rows:
        eta0 = _nonce(r["epoch_nonce"])
        slot = r["slot"]
        seed_l = mk_seed(SEED_L, slot, eta0)
        assert SEED_L.hash is not None
        assert seed_l == _xor(bytes.fromhex(r["input_vrf"]), SEED_L.hash), r["case"]
        sk = bytes.fromhex(r["vrf_sign_key"])
        vk = sk[32:]
        cbl = PraosCanBeLeader(VKey(bytes.fromhex(r["cold_vk"])), sk, None)  # type: ignore[arg-type]
        distr = _distr(r["pool_distr"])
        cfg = _cfg(_asc(*r["f"]))
        got = tpraos_check_is_leader(cfg, cbl, slot, _ticked(eta0, distr))
        entry = distr.un_pool_distr.get(bytes.fromhex(r["cold_key_hash"]))
        sigma = entry.individual_pool_stake if entry is not None else Fraction(0)
        if got is None:
            # Not a leader: the leader value of y (recomputed here) is above the threshold.
            from vibe.cardano.consensus.protocol.leader import _eval_certified

            y = _eval_certified(seed_l, sk)
            assert not check_leader_value(y.output, sigma, cfg.tpraos_params.tpraos_leader_f)
            continue
        leaders += 1
        assert got.tpraos_is_leader_gen_vrf_hash is None
        assert check_leader_value(
            got.tpraos_is_leader_proof.output, sigma, cfg.tpraos_params.tpraos_leader_f
        )
        assert verify_certified(vk, seed_l, got.tpraos_is_leader_proof)
        assert verify_certified(vk, mk_seed(SEED_ETA, slot, eta0), got.tpraos_is_leader_eta)
    assert 0 < leaders < len(rows)


#: A VRF key, a cold key and its hash for the overlay cases.
_VRF_VK, _VRF_SK = vrf_keypair_from_seed(b"\x07" * 32)
_COLD = VKey(b"\x33" * 32)
_COLD_HASH = bytes(hash_key(_COLD))
_CBL = PraosCanBeLeader(_COLD, _VRF_SK, None)  # type: ignore[arg-type]
_OTHER_DELEGATE = b"\x44" * 28


def _overlay_ticked(our_vrf_hash: bytes) -> TickedTPraosState:
    # d = 1, f = 1/20: slot 0 is G0's, slot 20 is G1's, slot 1 is non-active.
    delegs = {
        G0: GenDelegPair(key_hash=_COLD_HASH, vrf_hash=our_vrf_hash),  # type: ignore[arg-type]
        G1: GenDelegPair(key_hash=_OTHER_DELEGATE, vrf_hash=b"\x66" * 32),  # type: ignore[arg-type]
        G2: GenDelegPair(key_hash=_OTHER_DELEGATE, vrf_hash=b"\x77" * 32),  # type: ignore[arg-type]
    }
    # No stake at all: an overlay leader is not checked against the leader value.
    return _ticked(Nonce(b"\x5a" * 32), _distr([]), Fraction(1), delegs)


#: Epoch 3's first slot (300) is a multiple of ``ascInv * |gkeys| = 60``, so
#: absolute and epoch-relative offsets pick the same genesis key there; epoch
#: 1's (100) is not: offset 0 is G0's (``firstSlotOfEpochOfSlot``, T:353-356),
#: but absolute position 100 would be G2's (100 / 20 mod 3 = 2).
_OVERLAY_EPOCHS = [1, 3]


@pytest.mark.parametrize("epoch", _OVERLAY_EPOCHS)
def test_overlay_slot_of_our_genesis_key_leads_without_a_leader_value_check(epoch: int) -> None:
    ours = forging_vrf_hash(_CBL)
    ticked = _overlay_ticked(ours)
    cfg = _cfg(_asc(1, 20))
    slot = epoch * EPOCH_SIZE  # the epoch's first slot: offset 0, G0's
    got = tpraos_check_is_leader(cfg, _CBL, slot, ticked)
    assert isinstance(got, TPraosIsLeader)
    assert got.tpraos_is_leader_gen_vrf_hash == ours
    eta0 = Nonce(b"\x5a" * 32)
    assert verify_certified(_VRF_VK, mk_seed(SEED_ETA, slot, eta0), got.tpraos_is_leader_eta)
    assert verify_certified(_VRF_VK, mk_seed(SEED_L, slot, eta0), got.tpraos_is_leader_proof)
    # Zero stake: a Praos slot would never lead.
    assert not check_leader_value(got.tpraos_is_leader_proof.output, Fraction(0), _asc(1, 20))


@pytest.mark.parametrize(
    "offset",
    [
        1,  # NonActiveSlot: nobody forges
        19,
        20,  # G1's slot: another delegate
        40,  # G2's slot: another delegate
    ],
)
@pytest.mark.parametrize("epoch", _OVERLAY_EPOCHS)
def test_overlay_slots_we_do_not_own_do_not_lead(epoch: int, offset: int) -> None:
    ticked = _overlay_ticked(forging_vrf_hash(_CBL))
    slot = epoch * EPOCH_SIZE + offset
    assert tpraos_check_is_leader(_cfg(_asc(1, 20)), _CBL, slot, ticked) is None


def test_overlay_leader_with_another_registered_vrf_key_cannot_forge() -> None:
    """``tpraosCheckCanForge`` (TPraos.hs:503-504) on ``checkIsLeader``'s genesis VRF hash."""
    from vibe.cardano.consensus.protocol.hotkey import KESInfo

    ours = forging_vrf_hash(_CBL)
    registered = b"\x99" * 32
    cfg = _cfg(_asc(1, 20))
    slot = 3 * EPOCH_SIZE
    got = tpraos_check_is_leader(cfg, _CBL, slot, _overlay_ticked(registered))
    assert got is not None and got.tpraos_is_leader_gen_vrf_hash == registered
    info = KESInfo(kes_start_period=0, kes_end_period=62, kes_evolution=0)
    assert tpraos_check_can_forge(cfg, ours, slot, got, info) == TPraosCannotForgeWrongVRF(
        registered, ours
    )
    ok = tpraos_check_is_leader(cfg, _CBL, slot, _overlay_ticked(ours))
    assert ok is not None
    assert tpraos_check_can_forge(cfg, ours, slot, ok, info) is None


def test_f_one_leads_every_praos_slot() -> None:
    """``activeSlotVal f == maxBound``: every leader value leads, even with no stake."""
    ticked = _ticked(NEUTRAL_NONCE, _distr([]))
    cfg = _cfg(_asc(1, 1))
    assert all(tpraos_check_is_leader(cfg, _CBL, s, ticked) is not None for s in range(5))
