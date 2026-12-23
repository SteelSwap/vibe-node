"""The Praos leader check (m7.3.6) against Haskell's own verdicts.

The tables under ``golden/`` were answered by the cardano-node 11.2.4 ledger
oracle (infra/ledger-oracle ``LedgerOracle.Leader``; regenerate with
``python -m vibe.tools.oracle.leader_vectors``), which runs the Haskell
functions themselves:

* ``leader_value.oracle.jsonl.gz``: ``checkLeaderNatValue`` (cardano-protocol
  0.2.0.3, ``Cardano/Protocol/TPraos/BlockHeader.hs:377-406``) on 12,000
  seeded ``(nat, max, sigma, f)`` cases, f = 1, f = 1/20, sigma 0 and 1 and
  nats on both sides of Haskell's own flip point included, with the
  intermediate ``FixedPoint`` values (``activeSlotLog``, ``recip_q``, ``x``)
  and the ``taylorExpCmp`` answer;
* ``check_is_leader.oracle.jsonl``: ``checkIsLeader`` of ``Praos
  StandardCrypto`` (ouroboros-consensus 5.5.0.0, ``Protocol/Praos.hs:408-430``)
  with the ``mkInputVRF`` hash, the certified VRF and ``vrfLeaderValue``.

Plus the one leader-check unit test Haskell ships with a fixed answer,
``testVRFCheckWithActiveSlotCoeffOne`` (cardano-ledger
``eras/shelley/test-suite/test/Test/Cardano/Ledger/Shelley/UnitTests.hs:130-136``).
"""

from __future__ import annotations

import gzip
import json
from fractions import Fraction
from functools import cache
from pathlib import Path

import pytest

from vibe.cardano.consensus.protocol.leader import (
    ABOVE,
    BELOW,
    FixedPoint,
    MaxReached,
    assert_bounded_natural,
    check_is_leader,
    check_leader_nat_value,
    check_leader_value,
    meets_leader_threshold,
    mk_input_vrf,
    taylor_exp_cmp,
)
from vibe.cardano.consensus.protocol.praos import (
    PraosConfig,
    PraosIsLeader,
    PraosLedgerView,
    PraosParams,
    PraosState,
    TickedPraosState,
)
from vibe.cardano.consensus.protocol.praos_common import PraosCanBeLeader
from vibe.cardano.crypto.vrf import CertifiedVRF
from vibe.cardano.ledger.core.base_types import (
    NEUTRAL_NONCE,
    ActiveSlotCoeff,
    Nonce,
    PositiveUnitInterval,
    mk_active_slot_coeff,
)
from vibe.cardano.ledger.core.keys import KeyHash, VKey
from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake, PoolDistr

pytestmark = pytest.mark.golden

GOLDEN = Path(__file__).resolve().parent / "golden"
VALUE = GOLDEN / "leader_value.oracle.jsonl.gz"
IS_LEADER = GOLDEN / "check_is_leader.oracle.jsonl"
META = GOLDEN / "leader.oracle.meta.json"


@cache
def _rows(path: Path) -> list[dict]:
    data = path.read_bytes()
    text = (gzip.decompress(data) if path.suffix == ".gz" else data).decode()
    return [json.loads(line) for line in text.splitlines() if line]


@cache
def _asc(n: int, d: int) -> ActiveSlotCoeff:
    f = PositiveUnitInterval.bound_rational(Fraction(n, d))
    assert f is not None
    return mk_active_slot_coeff(f)


# ---------------------------------------------------------------------------
# checkLeaderNatValue
# ---------------------------------------------------------------------------


def test_tables_are_from_a_pinned_oracle():
    from vibe.tools.oracle.ledger import is_pinned

    meta = json.loads(META.read_text())
    assert is_pinned(meta["oracle"]["image_id"]), "answered by a pinned 11.2.4 oracle build"
    assert meta["oracle"]["target"].startswith("cardano-node 11.2.4")
    assert meta["rows"] == {"leader_value": 12_000, "check_is_leader": 600}


def test_leader_value_agrees_with_haskell_on_every_row():
    rows = _rows(VALUE)
    assert len(rows) >= 10_000
    bad = [
        r["case"]
        for r in rows
        if check_leader_nat_value(
            assert_bounded_natural(r["cert_nat_max"], r["cert_nat"]),
            Fraction(*r["sigma"]),
            _asc(*r["f"]),
        )
        != r["leader"]
    ]
    assert not bad, f"vibe and checkLeaderNatValue disagree on cases {bad[:20]}"


def test_table_covers_the_brief_cases():
    rows = _rows(VALUE)
    fs = {tuple(r["f"]) for r in rows}
    sigmas = {tuple(r["sigma"]) for r in rows}
    assert {(1, 1), (1, 20), (1, 10**19)} <= fs
    assert {(0, 1), (1, 1)} <= sigmas
    whys = {r["why"] for r in rows}
    assert {"flip-1", "flip+0", "exact+0", "nat max", "uniform"} <= whys
    # Haskell's own flip point: flip-1 leads and flip+0 does not, for every f < 1.
    by_case: dict[tuple, dict[str, bool]] = {}
    for r in rows:
        if r["why"].startswith("flip"):
            key = (r["cert_nat_max"], tuple(r["sigma"]), tuple(r["f"]))
            by_case.setdefault(key, {})[r["why"]] = r["leader"]
    pairs = [v for v in by_case.values() if "flip-1" in v and "flip+0" in v]
    assert len(pairs) >= 50
    assert all(v["flip-1"] and not v["flip+0"] for v in pairs)


def test_fixed_point_intermediates_match_haskell():
    """``activeSlotLog``, ``recip_q`` and ``x`` exactly as ``Data.Fixed`` computes them."""
    for r in _rows(VALUE):
        f = _asc(*r["f"])
        assert f.log == r["active_slot_log"], r["case"]
        mx, nat = r["cert_nat_max"], r["cert_nat"]
        recip_q = (
            FixedPoint.from_integer(mx)
            if mx == nat
            else FixedPoint.from_rational(Fraction(mx, mx - nat))
        )
        assert recip_q.raw == r["recip_q"], r["case"]
        x = -(FixedPoint.from_rational(Fraction(*r["sigma"])) * FixedPoint(f.log))
        assert x.raw == r["x"], r["case"]


def test_taylor_exp_cmp_matches_haskell():
    """``taylorExpCmp 3 recip_q x``: constructor, approximation and iteration count."""
    three = FixedPoint.from_integer(3)
    for r in _rows(VALUE):
        got = taylor_exp_cmp(three, FixedPoint(r["recip_q"]), FixedPoint(r["x"]))
        want = r["taylor"]
        if isinstance(got, MaxReached):
            assert (want["result"], want["iterations"]) == ("MaxReached", got.iterations)
            continue
        name = "ABOVE" if isinstance(got, ABOVE) else "BELOW"
        assert isinstance(got, ABOVE | BELOW)
        assert (name, got.approximation.raw, got.iterations) == (
            want["result"],
            want["approx"],
            want["iterations"],
        ), r["case"]


def test_active_slot_coeff_one_always_leads():
    # testVRFCheckWithActiveSlotCoeffOne (UnitTests.hs:130-136):
    # checkLeaderValue (mkTestOutputVRF 0) (1 % 2) (mkActiveSlotCoeff 1) @?= True.
    # mkTestOutputVRF 0 for MockCrypto's VRF is the 8-byte big-endian encoding of 0.
    one = mk_active_slot_coeff(PositiveUnitInterval.max_bound())
    assert check_leader_value(b"\x00" * 8, Fraction(1, 2), one)


def test_assert_bounded_natural_rejects_out_of_range():
    with pytest.raises(ValueError, match="greater than max value"):
        assert_bounded_natural(10, 11)


# ---------------------------------------------------------------------------
# checkIsLeader
# ---------------------------------------------------------------------------


def _cfg(f: ActiveSlotCoeff) -> PraosConfig:
    # check_is_leader reads only praos_leader_f from the config.
    params = PraosParams(
        praos_slots_per_kes_period=129600,
        praos_leader_f=f,
        praos_security_param=None,  # type: ignore[arg-type]
        praos_max_kes_evo=62,
        praos_max_major_pv=None,  # type: ignore[arg-type]
        praos_randomness_stabilisation_window=0,
    )
    return PraosConfig(praos_params=params, praos_epoch_info=None)  # type: ignore[arg-type]


def _ticked(nonce: Nonce, distr: PoolDistr) -> TickedPraosState:
    # check_is_leader reads only the epoch nonce and the pool distribution.
    st = PraosState(
        praos_state_last_slot=None,  # type: ignore[arg-type]
        praos_state_ocert_counters={},
        praos_state_evolving_nonce=NEUTRAL_NONCE,
        praos_state_candidate_nonce=NEUTRAL_NONCE,
        praos_state_epoch_nonce=nonce,
        praos_state_previous_epoch_nonce=NEUTRAL_NONCE,
        praos_state_lab_nonce=NEUTRAL_NONCE,
        praos_state_last_epoch_block_nonce=NEUTRAL_NONCE,
    )
    lv = PraosLedgerView(
        plv_pool_distr=distr,
        plv_max_header_size=1100,
        plv_max_body_size=90112,
        plv_protocol_version=None,  # type: ignore[arg-type]
    )
    return TickedPraosState(
        ticked_praos_state_chain_dep_state=st, ticked_praos_state_ledger_view=lv
    )


def _distr(rows: list) -> PoolDistr:
    return PoolDistr(
        un_pool_distr={
            KeyHash(bytes.fromhex(p)): IndividualPoolStake(
                individual_pool_stake=Fraction(*s),
                individual_total_pool_stake=1,  # type: ignore[arg-type]
                individual_pool_stake_vrf=bytes.fromhex(v),  # type: ignore[arg-type]
                individual_pool_stake_bls=None,
            )
            for p, s, v in rows
        },
        pd_total_active_stake=45 * 10**15,  # type: ignore[arg-type]
    )


def _nonce(h: str | None) -> Nonce:
    return NEUTRAL_NONCE if h is None else Nonce(bytes.fromhex(h))


def test_check_is_leader_agrees_with_haskell():
    rows = _rows(IS_LEADER)
    assert len(rows) == 600
    leaders = 0
    for r in rows:
        nonce = _nonce(r["epoch_nonce"])
        assert mk_input_vrf(r["slot"], nonce).hex() == r["input_vrf"], r["case"]
        cbl = PraosCanBeLeader(
            praos_can_be_leader_cold_ver_key=VKey(bytes.fromhex(r["cold_vk"])),
            praos_can_be_leader_sign_key_vrf=bytes.fromhex(r["vrf_sign_key"]),
            praos_can_be_leader_credentials_source=None,  # type: ignore[arg-type]
        )
        cfg = _cfg(_asc(*r["f"]))
        ticked = _ticked(nonce, _distr(r["pool_distr"]))
        got = check_is_leader(cfg, cbl, r["slot"], ticked)
        if r["is_leader"]:
            leaders += 1
            out, proof = r["is_leader_vrf_res"]
            assert got == PraosIsLeader(CertifiedVRF(bytes.fromhex(out), bytes.fromhex(proof)))
        else:
            assert got is None, r["case"]
        # meetsLeaderThreshold on Haskell's certified VRF and the vrfLeaderValue natural.
        rho = CertifiedVRF(bytes.fromhex(r["vrf_output"]), bytes.fromhex(r["vrf_proof"]))
        pool = KeyHash(bytes.fromhex(r["cold_key_hash"]))
        assert (
            meets_leader_threshold(cfg, ticked.ticked_praos_state_ledger_view, pool, rho)
            == (r["is_leader"])
        )
    assert 0 < leaders < len(rows)


def test_forge_loop_path_agrees_with_haskell():
    """The forge loop's interim check (node/forge_loop.py, until module 3.11).

    It proves with ``vrf_prove`` + ``vrf_proof_to_hash`` on ``mk_input_vrf`` and
    decides with ``check_leader_value(vrf_leader_value(output), sigma, f)``;
    each step must give Haskell's ``checkIsLeader`` answer.
    """
    from vibe.cardano.crypto.vrf import vrf_leader_value, vrf_proof_to_hash, vrf_prove

    for r in _rows(IS_LEADER):
        input_vrf = mk_input_vrf(r["slot"], _nonce(r["epoch_nonce"]))
        proof = vrf_prove(bytes.fromhex(r["vrf_sign_key"]), input_vrf)
        assert proof.hex() == r["vrf_proof"], r["case"]
        output = vrf_proof_to_hash(proof)
        assert output.hex() == r["vrf_output"], r["case"]
        leader_value = vrf_leader_value(output)
        assert int.from_bytes(leader_value, "big") == r["leader_value"], r["case"]
        sigma = next(
            (Fraction(*s) for p, s, _ in r["pool_distr"] if p == r["cold_key_hash"]),
            Fraction(0),
        )
        assert check_leader_value(leader_value, sigma, _asc(*r["f"])) == r["is_leader"]


def test_absent_pool_never_leads():
    """``maybe 0 individualPoolStake``: a pool missing from the distribution has sigma 0."""
    rows = [
        r for r in _rows(IS_LEADER) if r["cold_key_hash"] not in {p for p, _, _ in r["pool_distr"]}
    ]
    assert rows
    assert not any(r["is_leader"] for r in rows if r["f"] != [1, 1])
