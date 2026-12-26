"""The forge's interim leader check against 600 Haskell ``checkIsLeader`` answers.

``packages/vibe-cardano/tests/consensus/protocol/golden/check_is_leader.oracle.jsonl``
holds what ``checkIsLeader`` of ``instance ConsensusProtocol (Praos c)``
(vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/
ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos.hs:408-430 at
88ae3dbc) answered in the pinned 11.2.4 ledger oracle, for a pool distribution,
an epoch nonce, a slot, a VRF signing key and ``f`` per case.

The forge loop reaches that decision through the interim protocol's
``check_is_leader`` on an ``InterimTickedLeaderView`` (:mod:`vibe.cardano.node.forge`,
until M7.8.15): the epoch nonce is given, and the ledger view is the slot's
``PraosLedgerView`` (``NodeKernel.ledger_view``, M7.3.11b), whose ``plvPoolDistr``
gives our pool's sigma, ``0`` when the pool is absent (``r = maybe 0
individualPoolStake (Map.lookup keyHash poolDistr)``, ``meetsLeaderThreshold``,
Praos.hs:541-561). Fed each case's distribution as that view, it must give
Haskell's answer and certified VRF in every case.
"""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from typing import Any

from vibe.cardano.consensus.protocol.praos import (
    PraosConfig,
    PraosIsLeader,
    PraosLedgerView,
    PraosParams,
)
from vibe.cardano.consensus.protocol.praos_common import PraosCanBeLeader
from vibe.cardano.crypto.vrf import CertifiedVRF
from vibe.cardano.ledger.core.base_types import (
    NEUTRAL_NONCE,
    Nonce,
    PositiveUnitInterval,
    mk_active_slot_coeff,
)
from vibe.cardano.ledger.core.keys import VKey
from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake, PoolDistr
from vibe.cardano.node.forge import (
    INTERIM_PRAOS_LEADER_PROTOCOL,
    InterimTickedLeaderView,
)
from vibe.cardano.node.forge_loop import leader_sigma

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


def _view(row: dict[str, Any]) -> PraosLedgerView:
    """The case's ``PoolDistr`` as the slot's ledger view; ``Fraction`` keeps it exact."""
    distr = PoolDistr(
        un_pool_distr={
            bytes.fromhex(p): IndividualPoolStake(
                individual_pool_stake=Fraction(*s),
                individual_total_pool_stake=1,  # type: ignore[arg-type]
                individual_pool_stake_vrf=bytes.fromhex(v),  # type: ignore[arg-type]
                individual_pool_stake_bls=None,
            )
            for p, s, v in row["pool_distr"]
        },
        pd_total_active_stake=45 * 10**15,  # type: ignore[arg-type]
    )
    return PraosLedgerView(
        plv_pool_distr=distr,
        plv_max_header_size=1100,
        plv_max_body_size=90112,
        plv_protocol_version=None,  # type: ignore[arg-type]
    )


def _decide(row: dict[str, Any]) -> PraosIsLeader | None:
    nonce = (
        NEUTRAL_NONCE if row["epoch_nonce"] is None else Nonce(bytes.fromhex(row["epoch_nonce"]))
    )
    cbl = PraosCanBeLeader(
        praos_can_be_leader_cold_ver_key=VKey(bytes.fromhex(row["cold_vk"])),
        praos_can_be_leader_sign_key_vrf=bytes.fromhex(row["vrf_sign_key"]),
        praos_can_be_leader_credentials_source=None,  # type: ignore[arg-type]
    )
    ticked = InterimTickedLeaderView(epoch_nonce=nonce, ledger_view=_view(row))
    return INTERIM_PRAOS_LEADER_PROTOCOL.check_is_leader(_cfg(*row["f"]), cbl, row["slot"], ticked)


def _expected(row: dict[str, Any]) -> PraosIsLeader | None:
    if not row["is_leader"]:
        return None
    out, proof = row["is_leader_vrf_res"]
    return PraosIsLeader(CertifiedVRF(bytes.fromhex(out), bytes.fromhex(proof)))


def test_interim_leader_check_agrees_with_haskell_on_every_case() -> None:
    assert len(ROWS) == 600
    for row in ROWS:
        assert _decide(row) == _expected(row), row["case"]


def test_the_pool_is_looked_up_by_the_cold_key_hash() -> None:
    """``vkhCold = hashKey praosCanBeLeaderColdVerKey`` (Praos.hs:427): each case's
    ``cold_key_hash`` is the Blake2b-224 of its ``cold_vk``, and the sigma the check
    reads is that pool's ``individualPoolStake`` in the view.
    """
    from vibe.cardano.ledger.core.keys import hash_key

    for row in ROWS:
        key = hash_key(VKey(bytes.fromhex(row["cold_vk"])))
        assert key.hex() == row["cold_key_hash"], row["case"]
        listed = {p: Fraction(*s) for p, s, _v in row["pool_distr"]}
        assert leader_sigma(_view(row), key) == listed.get(row["cold_key_hash"], 0)


def test_absent_pool_counts_are_measured_on_the_frozen_file() -> None:
    """Absent from ``poolDistr``: sigma 0. With f < 1 Haskell never elects (79
    cases); with f = 1 ``checkLeaderNatValue`` leads without reading sigma (30).
    """
    absent = [r for r in ROWS if r["cold_key_hash"] not in {p for p, _s, _v in r["pool_distr"]}]
    below = [r for r in absent if r["f"][0] != r["f"][1]]
    one = [r for r in absent if r["f"][0] == r["f"][1]]
    assert (len(below), len(one)) == (79, 30)
    for r in absent:
        assert leader_sigma(_view(r), bytes.fromhex(r["cold_key_hash"])) == 0
    assert not any(r["is_leader"] for r in below)
    assert all(r["is_leader"] for r in one)
    assert all(_decide(r) is None for r in below)
    assert all(_decide(r) is not None for r in one)
