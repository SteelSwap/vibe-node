"""M7.4.14 against Haskell on preview: every pool's ``PoolRewardInfo`` and likelihood of epoch 1037.

The devnet checks (``test_reward_info_devnet.py``) have ``a0 = 0`` and pools with
pledge, cost and margin 0, so the pledge term of ``maxPool'`` never moves a number.
Preview has ``a0 = 0.3`` and 517 pools with real pledges, costs and margins. Preview
snapshot A (slot 89,735,034, about 51.8k slots into epoch 1038, after the reward
calculation started at 4k/f = 34,560 slots in) holds Haskell's ``Pulsing`` ``nesRu``:
what ``startStep`` computed from the go snapshot, ``nesBprev`` (the 2,937 blocks of
epoch 1037, 120 pools) and the previous parameters. None of those change inside an
epoch, so the same state gives ``mkPoolRewardInfo`` the inputs Haskell had.

Two parts:

* **gated** (``VIBE_PREVIEW_SNAPSHOT_A``, a db-analyser 11.2.4 ``--store-ledger`` V2
  snapshot directory; its ``state`` file's SHA-256 is checked against the committed
  preview-replay meta first; nothing of it is in the repository): ``mkPoolRewardInfo``
  of every go-snapshot pool equals ``fvPoolRewardInfo`` for the 120 block producers
  (typed and re-encoded byte for byte) and is ``Left sigma`` for the other 397; the
  leader rewards equal ``rewLeaders``; and the pledge term is exercised (a pool
  with pledge > 0 and a non-zero pot, and ``a0 = 0`` gives different pots).
  ``rewR`` and ``fvTotalStake`` are taken from Haskell's snapshot, as in the devnet
  test; ``startStep`` itself is M7.4.15's (``test_rupd_preview.py``).
* **committed** (``vectors/ledger/reward_info/preview-1038-likelihoods.json``): every
  pool's blocks and ``sigma`` with Haskell's 100 single-precision weights, so
  ``likelihood (leaderProbability asc sigma d)`` is checked without the snapshot.

Likelihoods are ``Double`` arithmetic through the C library's ``pow`` and ``log``
(``(**)`` is ``powerDouble``, ``log`` is ``logDouble``), so their last bit follows the
host's libm, in Haskell as in Python. On glibc all 51,700 weights equal Haskell's bit for
bit (measured: also in a glibc container); another libm can round a few weights of a
pool with a tiny stake share differently (one single-precision ulp, 3 weights of one
pool with this data). The likelihood test therefore runs where the libm is glibc
(the Linux targets and CI) and skips elsewhere, naming the gap (docs/specs/gaps/
ledger.md, "pool-ranking likelihoods use the platform's double log and pow").

Haskell: cardano-ledger 8af7a3a9, Shelley/LedgerState/PulsingReward.hs:94-212
(``startStep``), Shelley/Rewards.hs:331-394 (``mkPoolRewardInfo``), Shelley/PoolRank.hs:
126-172 (``leaderProbability``, ``likelihood``), cardano-ledger-core
State/SnapShots.hs (``maxPool'``).
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import os
import platform
import struct
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.core.base_types import (
    NonNegativeInterval,
    PositiveUnitInterval,
    UnitInterval,
    mk_active_slot_coeff,
)
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.rewards import Reward, reward_ord
from vibe.cardano.ledger.eras.shelley import pool_rank, rewards
from vibe.cardano.ledger.eras.shelley.reward_update import Pulsing
from vibe.cardano.ledger.eras.shelley.rewards import PoolRewardInfo

REPO = Path(__file__).resolve().parents[6]
LIKELIHOODS = REPO / "tests/conformance/vectors/ledger/reward_info/preview-1038-likelihoods.json"
REPLAY_META = REPO / "tests/conformance/vectors/block/preview-replay/replay.meta.json"
GLIBC = platform.libc_ver()[0] == "glibc"
LIBM_GAP = (
    "the host libm is not glibc: Double log/pow round differently in the last bit "
    "(docs/specs/gaps/ledger.md, 'pool-ranking likelihoods use the platform's double log and pow')"
)

pytestmark = pytest.mark.conformance


def _snapshot_a() -> Path | None:
    a = os.environ.get("VIBE_PREVIEW_SNAPSHOT_A")
    return Path(a) if a else None


needs_a = pytest.mark.skipif(_snapshot_a() is None, reason="VIBE_PREVIEW_SNAPSHOT_A is not set")


@functools.cache
def _nes_a() -> Any:
    """A's ``NewEpochState`` (its ``state`` file, gov state typed), after the SHA-256 check."""
    from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state
    from vibe.cardano.consensus.shelley.snapshot_codec import with_typed_gov_state

    a = _snapshot_a()
    assert a is not None
    raw = (a / "state").read_bytes()
    want = json.loads(REPLAY_META.read_text())["files"]["start_snapshot"]["state"]
    assert hashlib.sha256(raw).hexdigest() == want, "not preview snapshot A"
    hfs = decode_ext_ledger_state(raw).ledger_state
    return with_typed_gov_state(hfs.era, hfs.current.current_state).shelley_ledger_state


def _reward_pparams(nes: Any) -> rewards.RewardPParams:
    from vibe.cardano.ledger.eras.shelley.pulsing_reward import _prev_pparams, reward_pparams_view

    return reward_pparams_view(_prev_pparams(nes.nes_es)).reward


def _pool_infos(nes: Any, pp: rewards.RewardPParams) -> dict[KeyHash, Any]:
    ru = nes.nes_ru
    go = nes.nes_es.es_snapshots.ss_stake_go.gs_snap_shot
    blocks = nes.nes_bprev
    total = sum(blocks.un_blocks_made.values())
    return {
        pid: rewards.mk_pool_reward_info(
            pp,
            ru.snapshot.rew_r,
            blocks,
            total,
            ru.pulser.free_vars.fv_total_stake,
            go.ss_total_active_stake,
            pid,
            snap,
        )
        for pid, snap in go.ss_stake_pools_snap_shot.items()
    }


def _enc(info: PoolRewardInfo) -> bytes:
    e = Encoder(Version(9))
    rewards.enc_pool_reward_info(e, info)
    return e.result()


@pytest.mark.oracle  # preview snapshot A is outside the repository (m7.0.15)
@needs_a
def test_a_holds_haskells_pulsing_update_with_a0_and_pledges() -> None:
    nes = _nes_a()
    assert nes.nes_el == 1038
    assert isinstance(nes.nes_ru, Pulsing)
    pp = _reward_pparams(nes)
    assert pp.pp_a0.unbound_rational() == Fraction(3, 10)
    pools = nes.nes_es.es_snapshots.ss_stake_go.gs_snap_shot.ss_stake_pools_snap_shot
    assert len(pools) == 517
    assert sum(1 for s in pools.values() if s.spss_pledge.un_coin > 0) > 400


@pytest.mark.oracle  # preview snapshot A is outside the repository (m7.0.15)
@needs_a
def test_every_pools_reward_info_equals_haskells() -> None:
    nes = _nes_a()
    hs = nes.nes_ru.pulser.free_vars.fv_pool_reward_info
    infos = _pool_infos(nes, _reward_pparams(nes))
    ours = {k: v for k, v in infos.items() if isinstance(v, PoolRewardInfo)}
    assert ours.keys() == hs.keys()
    assert len(ours) == 120
    for pid, info in ours.items():
        assert info == hs[pid], bytes(pid).hex()
        assert _enc(info) == _enc(hs[pid]), bytes(pid).hex()
    # the pools that made no blocks get Left their share of the total stake
    total = nes.nes_ru.pulser.free_vars.fv_total_stake.un_coin
    pools = nes.nes_es.es_snapshots.ss_stake_go.gs_snap_shot.ss_stake_pools_snap_shot
    for pid, out in infos.items():
        if pid not in ours:
            assert out == Fraction(pools[pid].spss_stake.un_compact_coin, total)


@pytest.mark.oracle  # preview snapshot A is outside the repository (m7.0.15)
@needs_a
def test_the_leader_rewards_equal_haskells() -> None:
    nes = _nes_a()
    infos = _pool_infos(nes, _reward_pparams(nes))
    assert rewards.hardfork_babbage_forgo_reward_prefilter(
        nes.nes_ru.snapshot.rew_protocol_version
    )
    leaders: dict[Credential, list[Reward]] = {}
    for info in infos.values():
        if isinstance(info, PoolRewardInfo):
            acct = info.pool_ps.spss_account_id.credential
            leaders.setdefault(acct, []).append(
                rewards.leader_reward_to_general(info.pool_leader_reward)
            )
    want = dict(nes.nes_ru.snapshot.rew_leaders)
    assert {c: tuple(sorted(rs, key=reward_ord)) for c, rs in leaders.items()} == want


@pytest.mark.oracle  # preview snapshot A is outside the repository (m7.0.15)
@needs_a
def test_the_pledge_term_is_exercised() -> None:
    """``maxPool'``'s pledge term moves the pots Haskell computed: pools with pledge > 0
    have a non-zero pot, and the same pools with their pledge set to 0, or ``a0 = 0``
    (the devnet's), get other pots.
    """
    nes = _nes_a()
    pp = _reward_pparams(nes)
    hs = nes.nes_ru.pulser.free_vars.fv_pool_reward_info
    pledged = {
        k for k, i in hs.items() if i.pool_ps.spss_pledge.un_coin > 0 and i.pool_pot.un_coin
    }
    assert len(pledged) > 50
    zero = NonNegativeInterval.bound_rational(Fraction(0))
    assert zero is not None
    flat = _pool_infos(nes, dataclasses.replace(pp, pp_a0=zero))
    assert all(flat[k].pool_pot != i.pool_pot for k, i in hs.items() if i.pool_pot.un_coin)
    unpledged = rewards.mk_pool_reward_info
    ru = nes.nes_ru
    go = nes.nes_es.es_snapshots.ss_stake_go.gs_snap_shot
    blocks = nes.nes_bprev
    total = sum(blocks.un_blocks_made.values())
    moved = 0
    for k in pledged:
        snap = dataclasses.replace(go.ss_stake_pools_snap_shot[k], spss_pledge=Coin(0))
        out = unpledged(
            pp,
            ru.snapshot.rew_r,
            blocks,
            total,
            ru.pulser.free_vars.fv_total_stake,
            go.ss_total_active_stake,
            k,
            snap,
        )
        moved += out.pool_pot != hs[k].pool_pot
    assert moved >= len(pledged) // 2, (moved, len(pledged))


def _f32_hex(xs: Any) -> str:
    return "".join(struct.pack(">f", x).hex() for x in xs)


@functools.cache
def _likelihood_vector() -> dict[str, Any]:
    return json.loads(LIKELIHOODS.read_text())


# oracle: the frozen answer holds only on a glibc libm, a property of the host outside the
# repository (docs/reference/testing.md, 'Live oracles may be absent'); CI and the devnet
# host are glibc, so it runs there and only skips elsewhere.
@pytest.mark.oracle
@pytest.mark.skipif(not GLIBC, reason=LIBM_GAP)
def test_every_pools_likelihood_equals_haskells_bit_for_bit() -> None:
    v = _likelihood_vector()
    asc_v = PositiveUnitInterval.bound_rational(Fraction(v["active_slot_coeff"]))
    d = UnitInterval.bound_rational(Fraction(v["d"]))
    assert asc_v is not None and d is not None
    asc = mk_active_slot_coeff(asc_v)
    assert len(v["pools"]) == 517
    for pool, n, num, den, want in v["pools"]:
        t = pool_rank.leader_probability(asc, Fraction(int(num), int(den)), d)
        assert _f32_hex(pool_rank.likelihood(n, t, v["slots_per_epoch"])) == want, pool


@pytest.mark.oracle  # preview snapshot A is outside the repository (m7.0.15)
@needs_a
def test_the_likelihood_vector_is_as_in_a() -> None:
    """The committed vector is A's: the same pools, ``nesBprev`` blocks, the ``sigma``
    ``startStep`` passes (``poolRelativeStake`` or ``Left sigma``) and Haskell's weights.
    """
    nes = _nes_a()
    infos = _pool_infos(nes, _reward_pparams(nes))
    hs = nes.nes_ru.snapshot.rew_likelihoods
    rows = {p: (n, Fraction(int(a), int(b)), w) for p, n, a, b, w in _likelihood_vector()["pools"]}
    assert rows.keys() == {bytes(k).hex() for k in hs}
    for pid, out in infos.items():
        n, sigma = (
            (out.pool_blocks, out.pool_relative_stake)
            if isinstance(out, PoolRewardInfo)
            else (0, out)
        )
        assert rows[bytes(pid).hex()] == (n, Fraction(sigma), _f32_hex(hs[pid]))
