"""The forge's interim leader check against 600 Haskell ``checkIsLeader`` answers.

``packages/vibe-cardano/tests/consensus/protocol/golden/check_is_leader.oracle.jsonl``
holds what ``checkIsLeader`` of ``instance ConsensusProtocol (Praos c)``
(vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/
ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos.hs:408-430 at
88ae3dbc) answered in the pinned 11.2.4 ledger oracle, for a pool distribution,
an epoch nonce, a slot, a VRF signing key and ``f`` per case.

The forge loop reaches that decision through two interim pieces
(:mod:`vibe.cardano.node.forge`, until module 3.11): ``interim_pool_sigma``,
which reads our pool's ``individualPoolStake`` from the kernel's stake TVar
afresh in every slot, ``0`` when the pool is absent (``r = maybe 0
individualPoolStake (Map.lookup keyHash poolDistr)``, ``meetsLeaderThreshold``,
Praos.hs:541-561); and the interim protocol's ``check_is_leader`` on an
``InterimTickedLeaderView``. Fed each case's distribution through the stake
TVar, they must give Haskell's answer and certified VRF in every case.
"""

from __future__ import annotations

import json
import math
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from vibe.cardano.consensus.protocol.praos import PraosConfig, PraosIsLeader, PraosParams
from vibe.cardano.consensus.protocol.praos_common import PraosCanBeLeader
from vibe.cardano.crypto.vrf import CertifiedVRF
from vibe.cardano.ledger.core.base_types import (
    NEUTRAL_NONCE,
    Nonce,
    PositiveUnitInterval,
    mk_active_slot_coeff,
)
from vibe.cardano.ledger.core.keys import VKey
from vibe.cardano.node.forge import (
    INTERIM_PRAOS_LEADER_PROTOCOL,
    InterimTickedLeaderView,
    interim_pool_sigma,
)

GOLDEN = Path(__file__).resolve().parents[1] / "consensus/protocol/golden"
ROWS = [
    json.loads(line)
    for line in (GOLDEN / "check_is_leader.oracle.jsonl").read_text().splitlines()
    if line
]


def _cfg(n: int, d: int) -> PraosConfig:
    f = PositiveUnitInterval.bound_rational(Fraction(n, d))
    assert f is not None
    params = PraosParams(
        praos_slots_per_kes_period=129600,
        praos_leader_f=mk_active_slot_coeff(f),
        praos_security_param=None,  # type: ignore[arg-type]
        praos_max_kes_evo=62,
        praos_max_major_pv=None,  # type: ignore[arg-type]
        praos_randomness_stabilisation_window=0,
    )
    return PraosConfig(praos_params=params, praos_epoch_info=None)  # type: ignore[arg-type]


def _pool_info(stake: list[int]) -> Any:
    """A published ``PoolInfo`` entry; ``Fraction`` keeps the oracle's ratio exact."""
    return SimpleNamespace(relative_stake=Fraction(*stake))


def _kernel(row: dict[str, Any]) -> Any:
    snap = {bytes.fromhex(p): _pool_info(s) for p, s, _vrf in row["pool_distr"]}
    return SimpleNamespace(stake_tvar=SimpleNamespace(value=snap), stake_distribution={})


def _sums_to_at_most_one(row: dict[str, Any]) -> bool:
    return sum(Fraction(*s) for _p, s, _v in row["pool_distr"]) <= 1


#: Integer stakes give each pool ``stake / total``, so they reproduce a case's
#: ratios exactly only when those sum to at most 1 (the rest is other pools).
#: 143 of the oracle's distributions sum to more than 1; they are covered by the
#: exact ``PoolInfo`` form above.
LEGACY_ROWS = [r for r in ROWS if _sums_to_at_most_one(r)]


def _kernel_legacy(row: dict[str, Any]) -> Any:
    """The same distribution as legacy lovelace integers, scaled to the exact ratios."""
    assert _sums_to_at_most_one(row)
    denom = 1
    for _p, (_n, d), _v in row["pool_distr"]:
        denom = math.lcm(denom, d)
    stakes = {bytes.fromhex(p): n * (denom // d) for p, (n, d), _v in row["pool_distr"]}
    # The distribution's ratios need not sum to 1: the rest is other pools.
    rest = denom - sum(stakes.values())
    if rest > 0:
        stakes[b"\xee" * 28] = rest
    return SimpleNamespace(stake_tvar=SimpleNamespace(value=stakes), stake_distribution={})


def _decide(row: dict[str, Any], kernel: Any) -> PraosIsLeader | None:
    nonce = (
        NEUTRAL_NONCE if row["epoch_nonce"] is None else Nonce(bytes.fromhex(row["epoch_nonce"]))
    )
    sigma = interim_pool_sigma(kernel, bytes.fromhex(row["cold_key_hash"]))
    cbl = PraosCanBeLeader(
        praos_can_be_leader_cold_ver_key=VKey(bytes.fromhex(row["cold_vk"])),
        praos_can_be_leader_sign_key_vrf=bytes.fromhex(row["vrf_sign_key"]),
        praos_can_be_leader_credentials_source=None,  # type: ignore[arg-type]
    )
    ticked = InterimTickedLeaderView(epoch_nonce=nonce, pool_sigma=sigma)
    return INTERIM_PRAOS_LEADER_PROTOCOL.check_is_leader(_cfg(*row["f"]), cbl, row["slot"], ticked)


def _expected(row: dict[str, Any]) -> PraosIsLeader | None:
    if not row["is_leader"]:
        return None
    out, proof = row["is_leader_vrf_res"]
    return PraosIsLeader(CertifiedVRF(bytes.fromhex(out), bytes.fromhex(proof)))


def test_interim_leader_check_agrees_with_haskell_on_every_case() -> None:
    assert len(ROWS) == 600
    for row in ROWS:
        assert _decide(row, _kernel(row)) == _expected(row), row["case"]


def test_legacy_integer_stakes_give_the_same_answers() -> None:
    """The bootstrap's legacy ``dict[bytes, int]`` form of the stake TVar."""
    assert len(LEGACY_ROWS) == 457
    for row in LEGACY_ROWS:
        assert _decide(row, _kernel_legacy(row)) == _expected(row), row["case"]


def test_the_stake_distribution_is_read_when_the_tvar_is_empty() -> None:
    """With the stake TVar empty, the kernel's ``stake_distribution`` is read now."""
    for row in LEGACY_ROWS:
        legacy = _kernel_legacy(row)
        kernel = SimpleNamespace(
            stake_tvar=SimpleNamespace(value={}), stake_distribution=legacy.stake_tvar.value
        )
        assert _decide(row, kernel) == _expected(row), row["case"]


def test_absent_pool_counts_are_measured_on_the_frozen_file() -> None:
    """Absent from ``poolDistr``: sigma 0. With f < 1 Haskell never elects (79
    cases); with f = 1 ``checkLeaderNatValue`` leads without reading sigma (30).
    """
    absent = [r for r in ROWS if r["cold_key_hash"] not in {p for p, _s, _v in r["pool_distr"]}]
    below = [r for r in absent if r["f"][0] != r["f"][1]]
    one = [r for r in absent if r["f"][0] == r["f"][1]]
    assert (len(below), len(one)) == (79, 30)
    for r in absent:
        assert interim_pool_sigma(_kernel(r), bytes.fromhex(r["cold_key_hash"])) == 0
    assert not any(r["is_leader"] for r in below)
    assert all(r["is_leader"] for r in one)
    assert all(_decide(r, _kernel(r)) is None for r in below)
    assert all(_decide(r, _kernel(r)) is not None for r in one)


def test_no_source_at_all_is_sigma_zero() -> None:
    kernel = SimpleNamespace(stake_tvar=SimpleNamespace(value={}), stake_distribution={})
    assert interim_pool_sigma(kernel, b"\x01" * 28) == 0
    zero = SimpleNamespace(
        stake_tvar=SimpleNamespace(value={b"\x01" * 28: 0}), stake_distribution={}
    )
    assert interim_pool_sigma(zero, b"\x01" * 28) == 0
