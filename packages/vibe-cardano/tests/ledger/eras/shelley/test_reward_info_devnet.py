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
LedgerState/PulsingReward.hs:94-212 (``startStep``), RewardUpdate.hs:161-356 (codecs).
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import (
    VersionedDecoder,
    decode_full,
    decode_map,
    decode_rec_d,
    decode_record_sum,
    decode_seq,
    decode_set,
    decode_vmap,
)
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.base_types import PositiveUnitInterval, ProtVer, mk_active_slot_coeff
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import Credential
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.core.rewards import Reward, RewardSet, dec_reward, reward_ord
from vibe.cardano.ledger.core.state_codec import Interns, cred_ord, dec_credential, dec_key_hash
from vibe.cardano.ledger.eras.conway.governance._wire import dec_pparams
from vibe.cardano.ledger.eras.shelley import pool_rank, rewards
from vibe.cardano.ledger.eras.shelley.ledger_state_codec import decode_new_epoch_state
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


def _dec_reward_set(d: VersionedDecoder) -> RewardSet:
    return tuple(sorted(decode_set(d, dec_reward), key=reward_ord))


def decode_pulsing(raw: bytes) -> HaskellRewardStart:
    """``DecCBOR PulsingRewUpdate``'s ``Pulsing`` branch (RewardUpdate.hs:350-355), as far
    as this module needs it; M7.4.15 owns the full codec.
    """

    def body(d: VersionedDecoder, tag: int) -> tuple[int, HaskellRewardStart]:
        assert tag == 0, "the vector must hold a Pulsing reward update"

        def rewsnap(d: VersionedDecoder) -> tuple[Any, ...]:
            d.decode_word64()  # rewFees
            pv = ProtVer.decode(d)
            d.decode_term()  # rewNonMyopic (the previous epoch's; M7.4.15 decays it)
            d.decode_word64()  # rewDeltaR1
            r = Coin(d.decode_word64())
            d.decode_word64()  # rewDeltaT1

            def lk(d: VersionedDecoder) -> tuple[float, ...]:
                # encodeStrictSeq: indefinite length above 23 elements
                return tuple(decode_seq(d, lambda d: d.decode_float()))

            pairs = decode_vmap(d, dec_key_hash, lambda d: d.with_slice(lk))
            lks = {k: v[0] for k, v in pairs.items()}
            lk_bytes = {k: v[1] for k, v in pairs.items()}
            leaders = decode_map(d, dec_credential, _dec_reward_set, key=cred_ord)
            return pv, r, lks, lk_bytes, leaders

        pv, r, lks, lk_bytes, leaders = decode_rec_d(d, 8, rewsnap)

        def pulser(d: VersionedDecoder) -> tuple[Coin, dict, dict]:  # type: ignore[type-arg]
            d.decode_int()  # pulse size

            def free(d: VersionedDecoder) -> tuple[Coin, dict, dict]:  # type: ignore[type-arg]
                d.decode_term()  # fvAddrsRew
                total = Coin(d.decode_word64())
                ProtVer.decode(d)
                ix = Interns()

                def entry(d: VersionedDecoder) -> tuple[PoolRewardInfo, bytes]:
                    return d.with_slice(lambda d: rewards.dec_pool_reward_info(d, ix))

                m = decode_vmap(d, dec_key_hash, entry)
                return total, {k: v[0] for k, v in m.items()}, {k: v[1] for k, v in m.items()}

            out = decode_rec_d(d, 4, free)
            d.decode_term()  # balance
            d.decode_term()  # RewardAns
            return out

        total, info, info_bytes = decode_rec_d(d, 4, pulser)
        return 3, HaskellRewardStart(pv, r, lks, lk_bytes, leaders, total, info, info_bytes)

    return decode_full(
        9, "PulsingRewUpdate", lambda d: decode_record_sum(d, "PulsingRewUpdate", body), raw
    )


def _vectors() -> list[dict]:  # type: ignore[type-arg]
    if not META.is_file():
        return []
    return json.loads(META.read_text())["vectors"]


VECTORS = _vectors()
pytestmark = pytest.mark.skipif(not VECTORS, reason="reward-info vectors not present")


def _load(v: dict) -> tuple[Any, HaskellRewardStart, dict]:  # type: ignore[type-arg]
    nes = decode_new_epoch_state((OUT / v["file"]).read_bytes())
    assert nes.nes_ru is not None
    hs = decode_pulsing(nes.nes_ru.raw)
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
        e = Enc(9)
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
        e = Enc(9)
        e.seq(ours, lambda e, x: e.float32(x))
        assert e.result() == hs.likelihood_bytes[pool_id]
