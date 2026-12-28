"""M7.4.14 against Haskell: per-pool ``PoolRewardInfo`` and likelihoods of two devnet epochs.

The frozen vectors are ``NewEpochState``s written by the 11.2.4 ledger oracle after
ticking a committed devnet snapshot past the randomness stabilisation window
(``vibe.tools.oracle.reward_info_vectors``): RUPD has run ``startStep``, so ``nesRu``
is ``Pulsing`` and holds what Haskell computed for every pool. From the *same* state
(go snapshot, ``nesBprev``, previous protocol parameters, the genesis' active slot
coefficient and epoch size) this test recomputes:

* ``mkPoolRewardInfo`` for every pool of the go snapshot: the pools that made blocks
  must equal ``fvPoolRewardInfo`` entry for entry, re-encoded byte for byte;
* ``likelihood (blocks) (leaderProbability asc sigma d) slotsPerEpoch`` for every pool
  (``Left`` and ``Right``): ``rewLikelihoods``, every single-precision weight bit for bit;
* the leader rewards (``rewLeaders``).

Inputs taken from Haskell's own reward snapshot rather than recomputed: ``rewR`` (the
pot after the treasury cut) and ``fvTotalStake`` (the circulation); both belong to the
pulser's ``startStep`` (M7.4.15). ``fvTotalStake`` is still checked against
``maxLovelaceSupply - reserves`` (PulsingReward.hs:144, :304-306).

Haskell: cardano-ledger 8af7a3a9, eras/shelley/impl/src/Cardano/Ledger/Shelley/
LedgerState/PulsingReward.hs:94-212 (``startStep``), RewardUpdate.hs:161-356 (codecs,
ported by M7.4.15a: ``nesRu`` is decoded into the typed ``Pulsing``).
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full, decode_rec_d
from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder, encode_seq
from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.core.base_types import PositiveUnitInterval, ProtVer, mk_active_slot_coeff
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.rewards import Reward, RewardSet, reward_ord
from vibe.cardano.ledger.eras.conway.governance._wire import dec_pparams
from vibe.cardano.ledger.eras.shelley import pool_rank, rewards
from vibe.cardano.ledger.eras.shelley.ledger_state_codec import (
    decode_new_epoch_state,
    encode_new_epoch_state,
)
from vibe.cardano.ledger.eras.shelley.reward_update import Pulsing
from vibe.cardano.ledger.eras.shelley.rewards import PoolRewardInfo, RewardPParams

REPO = Path(__file__).resolve().parents[6]
LEDGER = REPO / "tests/conformance/vectors/ledger"
OUT = LEDGER / "reward_info"
META = OUT / "reward_info.meta.json"


@dataclass
class HaskellRewardStart:
    """The parts of ``Pulsing RewardSnapShot RSLP`` this module checks."""

    prot_ver: ProtVer
    r: Coin
    likelihoods: dict[KeyHash, tuple[float, ...]]
    likelihood_bytes: dict[KeyHash, bytes]
    leaders: dict[Credential, RewardSet]
    total_stake: Coin
    pool_info: dict[KeyHash, PoolRewardInfo]
    pool_info_bytes: dict[KeyHash, bytes]


def _bytes(f: Any, x: Any) -> bytes:
    e = Encoder(Version(9))
    f(e, x)
    return e.result()


def haskell_start(u: Any) -> HaskellRewardStart:
    """The typed ``Pulsing`` update (M7.4.15a, ``ledger.eras.shelley.reward_update``).

    Its bytes per entry are the typed values' encodings: ``_load`` first checks that
    the whole state re-encodes to the oracle's bytes, so they are Haskell's.
    """
    assert isinstance(u, Pulsing), "the vector must hold a Pulsing reward update"
    snap, free = u.snapshot, u.pulser.free_vars
    lks = {k: tuple(v) for k, v in snap.rew_likelihoods.items()}

    def enc_lk(e: Encoder, lk: tuple[float, ...]) -> None:
        encode_seq(e, lambda e, x: e.encode_float(x), lk)

    return HaskellRewardStart(
        prot_ver=snap.rew_protocol_version,
        r=snap.rew_r,
        likelihoods=lks,
        likelihood_bytes={k: _bytes(enc_lk, v) for k, v in lks.items()},
        leaders=dict(snap.rew_leaders),
        total_stake=free.fv_total_stake,
        pool_info=dict(free.fv_pool_reward_info),
        pool_info_bytes={
            k: _bytes(rewards.enc_pool_reward_info, v) for k, v in free.fv_pool_reward_info.items()
        },
    )


def _vectors() -> list[dict]:  # type: ignore[type-arg]
    if not META.is_file():
        return []
    return json.loads(META.read_text())["vectors"]


VECTORS = _vectors()
pytestmark = pytest.mark.conformance  # frozen Haskell evidence: never skips (m7.0.15b audit)


def _load(v: dict) -> tuple[Any, HaskellRewardStart, dict]:  # type: ignore[type-arg]
    raw = (OUT / v["file"]).read_bytes()
    nes = decode_new_epoch_state(raw)
    assert encode_new_epoch_state(nes) == raw
    hs = haskell_start(nes.nes_ru)
    genesis = json.loads((LEDGER / v["fixture"] / "env" / "shelley-genesis.json").read_text())
    return nes, hs, genesis


def _prev_pparams(nes: Any) -> Any:
    """``prevPParamsEpochStateL``: field 5 of the 7-field ``ConwayGovState`` (Governance.hs:
    341-356), read without the proposals and committee, whose decoders are not ported.
    """
    raw = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.raw

    def body(d: VersionedDecoder) -> Any:
        for _ in range(4):  # proposals, committee, constitution, current
            d.decode_term()
        prev = dec_pparams(d)
        d.decode_term()  # future
        d.decode_term()  # DRep pulsing state
        return prev

    return decode_full(9, "ConwayGovState", lambda d: decode_rec_d(d, 7, body), raw)


@pytest.mark.parametrize("v", VECTORS, ids=[x["file"] for x in VECTORS])
def test_pool_reward_info_equals_haskells(v: dict) -> None:  # type: ignore[type-arg]
    nes, hs, genesis = _load(v)
    pp = RewardPParams.of_conway(_prev_pparams(nes))
    go = nes.nes_es.es_snapshots.ss_stake_go.gs_snap_shot
    blocks = nes.nes_bprev
    blocks_total = sum(blocks.un_blocks_made.values())
    reserves = nes.nes_es.es_chain_account_state.cas_reserves
    assert hs.total_stake == Coin(genesis["maxLovelaceSupply"] - reserves.un_coin)
    ours: dict[KeyHash, PoolRewardInfo] = {}
    for pool_id, snap in go.ss_stake_pools_snap_shot.items():
        out = rewards.mk_pool_reward_info(
            pp, hs.r, blocks, blocks_total, hs.total_stake, go.ss_total_active_stake, pool_id, snap
        )
        if isinstance(out, PoolRewardInfo):
            ours[pool_id] = out
    assert ours.keys() == hs.pool_info.keys()
    assert len(ours) >= 3
    for pool_id, info in ours.items():
        assert info == hs.pool_info[pool_id], pool_id.hex()
        e = Encoder(Version(9))
        rewards.enc_pool_reward_info(e, info)
        assert e.result() == hs.pool_info_bytes[pool_id]
    # the leader rewards (collectLRs; from Babbage every pool's account is credited)
    assert rewards.hardfork_babbage_forgo_reward_prefilter(hs.prot_ver)
    leaders: dict[Credential, list[Reward]] = {}
    for info in ours.values():
        acct = info.pool_ps.spss_account_id.credential
        leaders.setdefault(acct, []).append(
            rewards.leader_reward_to_general(info.pool_leader_reward)
        )
    assert {c: tuple(sorted(rs, key=reward_ord)) for c, rs in leaders.items()} == hs.leaders


def _f32_bits(x: float) -> bytes:
    return struct.pack(">f", x)


@pytest.mark.parametrize("v", VECTORS, ids=[x["file"] for x in VECTORS])
def test_likelihoods_equal_haskells_bit_for_bit(v: dict) -> None:  # type: ignore[type-arg]
    nes, hs, genesis = _load(v)
    pp = RewardPParams.of_conway(_prev_pparams(nes))
    go = nes.nes_es.es_snapshots.ss_stake_go.gs_snap_shot
    blocks = nes.nes_bprev
    blocks_total = sum(blocks.un_blocks_made.values())
    asc_q = Fraction(str(genesis["activeSlotsCoeff"]))
    asc_v = PositiveUnitInterval.bound_rational(asc_q)
    assert asc_v is not None
    asc = mk_active_slot_coeff(asc_v)
    slots = genesis["epochLength"]
    assert hs.likelihoods.keys() == go.ss_stake_pools_snap_shot.keys()
    for pool_id, snap in go.ss_stake_pools_snap_shot.items():
        out = rewards.mk_pool_reward_info(
            pp, hs.r, blocks, blocks_total, hs.total_stake, go.ss_total_active_stake, pool_id, snap
        )
        if isinstance(out, PoolRewardInfo):
            n, sigma = out.pool_blocks, out.pool_relative_stake
        else:
            n, sigma = 0, out
        ours = pool_rank.likelihood(n, pool_rank.leader_probability(asc, sigma, pp.pp_d), slots)
        theirs = hs.likelihoods[pool_id]
        assert [_f32_bits(x) for x in ours] == [_f32_bits(x) for x in theirs], pool_id.hex()
        e = Encoder(Version(9))
        encode_seq(e, lambda e, x: e.encode_float(x), ours)
        assert e.result() == hs.likelihood_bytes[pool_id]
