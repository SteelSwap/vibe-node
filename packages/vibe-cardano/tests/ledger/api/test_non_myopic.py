"""``GetNonMyopicMemberRewards``: the result codec, PoolRank's query-side ranking, the wallet.

The cardano-ledger-api goldens have no non-myopic entry. The result codec is checked
against ouroboros-consensus's ``Result_Conway_NonMyopicMemberRewards`` golden, the
HFC-wrapped encoding of Shelley's ``exampleNonMyopicRewards``
(vendor/cardano-ledger/eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/Examples.hs:291-297).
The ranking (PoolRank.hs:180-430) and ``getNonMyopicMemberRewards`` (Wallet.hs:217-253)
have no Haskell test or golden; the cases here are worked by hand from the Haskell
definitions. Agreement with Haskell's own functions (the 11.2.4 build) over 60 requests on
30 states, and of ``percentile'`` over 163 likelihoods, is ``test_query_vectors``
(docs/specs/gaps/ledger.md, "GetNonMyopicMemberRewards").
"""

from __future__ import annotations

import dataclasses
from fractions import Fraction
from types import MappingProxyType, SimpleNamespace

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.api import query_codec as q
from vibe.cardano.ledger.api import state_query as sq
from vibe.cardano.ledger.core.base_types import NonNegativeInterval, UnitInterval
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import credential_hash
from vibe.cardano.ledger.core.state.chain_account import ChainAccountState
from vibe.cardano.ledger.core.state.stake_pool import mk_stake_pool_state
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.ledger.eras.conway.state.stake import ConwayInstantStake
from vibe.cardano.ledger.eras.shelley import pool_rank as pr
from vibe.cardano.ledger.eras.shelley.pool_rank import NonMyopic

from .haskell_examples import EXAMPLE_STAKE_POOL_PARAMS, REPO, key, mk_key_hash, script
from .test_state_query import (
    account,
    def_nes,
    with_accounts,
    with_es,
    with_pstate,
    with_utxo_state,
)

RESULT_GOLDEN = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/QueryVersion3"
    / "CardanoNodeToClientVersion19/Result_Conway_NonMyopicMemberRewards"
)


def _unit(x: Fraction) -> UnitInterval:
    u = UnitInterval.bound_rational(x)
    assert u is not None
    return u


def _nn(x: Fraction) -> NonNegativeInterval:
    v = NonNegativeInterval.bound_rational(x)
    assert v is not None
    return v


# ---------------------------------------------------------------------------
# Result codec
# ---------------------------------------------------------------------------


@pytest.mark.golden
@pytest.mark.skipif(
    not RESULT_GOLDEN.is_file(), reason="vendor/ouroboros-consensus not checked out"
)
def test_non_myopic_member_rewards_codec_matches_consensus_golden() -> None:
    """``exampleNonMyopicRewards`` (Shelley Examples.hs:291-297) inside the consensus
    golden's one-element HFC result list (``0x81``).
    """
    data = RESULT_GOLDEN.read_bytes()
    assert data[0] == 0x81
    inner = data[1:]
    value = sq.QueryResultNonMyopicMemberRewards(
        {
            Coin(100): {mk_key_hash(2): Coin(3)},
            script(1): {},
            key(2): {mk_key_hash(3): Coin(9)},
        }
    )
    e = Encoder(Version(11))
    q.enc_non_myopic_member_rewards(e, value)
    assert e.result() == inner
    assert (
        decode_full(11, "NonMyopicMemberRewards", q.dec_non_myopic_member_rewards, inner) == value
    )


# ---------------------------------------------------------------------------
# percentile (PoolRank.hs:197-215)
# ---------------------------------------------------------------------------

_ZEROS = (0.0,) * 100


def test_percentile_cdf_is_the_unscaled_running_sum() -> None:
    """A flat prior and likelihood normalize to weights of ~1 (area 100 x 0.01), and the
    CDF ``scanl (+) 0`` is not scaled by the width: position ``i`` carries ``~i``.
    """
    assert pr.percentile(0.5, _ZEROS, _ZEROS) == pr.SAMPLE_POSITIONS[1]
    assert pr.percentile(41.5, _ZEROS, _ZEROS) == pr.SAMPLE_POSITIONS[42]
    assert pr.percentile(98.5, _ZEROS, _ZEROS) == pr.SAMPLE_POSITIONS[99]
    # cdf[100] is past the 100 positions ``zip`` keeps: no entry, so 1.
    assert pr.percentile(99.5, _ZEROS, _ZEROS) == 1.0


def test_percentile_short_histogram_reads_one_more_cdf_entry() -> None:
    """``zipWith`` stops at a 3-entry likelihood; ``scanl`` then has 4 entries, all zipped.

    Weights are ``1 / 0.03`` each: the CDF is ``0, 33.3, 66.7, 100``.
    """
    short = (0.0, 0.0, 0.0)
    assert pr.percentile(50.0, _ZEROS, short) == pr.SAMPLE_POSITIONS[2]
    assert pr.percentile(70.0, _ZEROS, short) == pr.SAMPLE_POSITIONS[3]
    assert pr.percentile(101.0, _ZEROS, short) == 1.0


def test_percentile_prime_of_mempty_is_a_sample_position() -> None:
    """``percentile' mempty``: the Beta(40, 1) prior alone; mass sits near 1, and with the
    unscaled CDF the first position past 0.5 is well inside the upper tail.
    """
    pe = pr.percentile_(pr.likelihood_mempty())
    assert pe in pr.SAMPLE_POSITIONS
    assert pe > 0.5
    # A likelihood favouring low performance moves the estimate down.
    low = tuple(pr._f32(-0.5 * i) for i in range(100))
    assert pr.percentile_(low) < pe


def test_beta_prior_is_normalized() -> None:
    """``normalize`` makes the maximum ``-log area`` and the area 1 (up to ``Float``)."""
    area = pr._reimann_sum(0.01, [pr._from_log_weight(x) for x in pr._BETA_PRIOR])
    assert area == pytest.approx(1.0, rel=1e-5)
    assert all(pr._f32(x) == x for x in pr._BETA_PRIOR)


# ---------------------------------------------------------------------------
# calcStakePoolDesirability, getTopRankedPools, nonMyopicStake (PoolRank.hs:270-400)
# ---------------------------------------------------------------------------


def _des(
    cost: int, margin: Fraction = Fraction(0), pledge: int = 0, a0: Fraction = Fraction(0)
) -> float:
    return pr.calc_stake_pool_desirability(
        Coin(1000), _nn(a0), 10, Coin(1000), Coin(cost), _unit(margin), Coin(pledge), 1.0
    )


def test_desirability_by_hand() -> None:
    """``fTilde = p * r * (z0 + min s z0 * a0) / (1 + a0)``; ``z0 = 1/10``, ``r = 1000``."""
    assert _des(10) == 90.0  # fTilde 100
    assert _des(10, Fraction(1, 2)) == 45.0
    assert _des(100) == 0.0  # fTilde <= cost
    # a0 = 1, pledge share 5% < z0: fTilde = 1000 * (0.1 + 0.05) / 2 = 75.
    assert _des(0, pledge=50, a0=Fraction(1)) == 75.0
    # The pledge share is capped at z0: 1000 * (0.1 + 0.1) / 2 = 100.
    assert _des(0, pledge=900, a0=Fraction(1)) == 100.0


def _pp(n_opt: int) -> ConwayPParams:
    return dataclasses.replace(ConwayPParams.empty(), cpp_n_opt=n_opt, cpp_a0=_nn(Fraction(0)))


def _spss(cost: int) -> SimpleNamespace:
    return SimpleNamespace(
        spss_cost=Coin(cost), spss_margin=_unit(Fraction(0)), spss_pledge=Coin(0)
    )


def test_top_ranked_pools_ties_keep_pool_id_order() -> None:
    """``sortBy (flip compare `on` snd)`` is stable over ``Map.toList``: equal desirability
    keeps ascending pool ids, and ``take nOpt`` cuts there.
    """
    ids = sorted(mk_key_hash(n) for n in range(1, 5))
    pools = {
        ids[3]: (1.0, _spss(10)),
        ids[0]: (1.0, _spss(10)),
        ids[2]: (1.0, _spss(10)),
        ids[1]: (1.0, _spss(0)),
    }
    top = pr.get_top_ranked_pools(Coin(1000), Coin(1000), _pp(2), pools)
    assert top == frozenset({ids[1], ids[0]})
    assert pr.get_top_ranked_pools(Coin(1000), Coin(1000), _pp(0), pools) == frozenset()


def test_non_myopic_stake() -> None:
    top = frozenset({mk_key_hash(1)})
    half, tenth = Fraction(1, 2), Fraction(1, 10)
    pp = _pp(4)
    assert pr.non_myopic_stake(pp, tenth, Fraction(0), tenth, mk_key_hash(1), top) == Fraction(
        1, 4
    )
    assert pr.non_myopic_stake(pp, tenth, half, tenth, mk_key_hash(1), top) == Fraction(6, 10)
    assert pr.non_myopic_stake(pp, tenth, half, tenth, mk_key_hash(2), top) == Fraction(2, 10)


# ---------------------------------------------------------------------------
# getNonMyopicMemberRewards (Wallet.hs:217-253)
# ---------------------------------------------------------------------------

_GLOBALS = SimpleNamespace(max_lovelace_supply=45_000_000_000_000_000)


def _wallet_nes(pledge: int) -> tuple[object, object]:
    """One pool, owned and delegated to by ``key(1)`` with 1000 ADA of instant stake."""
    spp = dataclasses.replace(
        EXAMPLE_STAKE_POOL_PARAMS,
        spp_owners=frozenset({credential_hash(key(1))}),
        spp_pledge=Coin(pledge),
        spp_cost=Coin(0),
    )
    pool_id = spp.spp_id
    nes = with_pstate(
        def_nes(),
        ps_stake_pools={pool_id: mk_stake_pool_state(0, CompactCoin(0), frozenset({key(1)}), spp)},
    )
    nes = with_accounts(nes, {key(1): account(pool=pool_id)})
    nes = with_utxo_state(
        nes, utxos_instant_stake=ConwayInstantStake({key(1): CompactCoin(1_000_000_000)})
    )
    nes = with_es(
        nes,
        es_chain_account_state=ChainAccountState(
            Coin(0), Coin(_GLOBALS.max_lovelace_supply - 10_000_000_000)
        ),
        es_non_myopic=NonMyopic(MappingProxyType({}), Coin(1_000_000_000)),
    )
    pp = dataclasses.replace(ConwayPParams.empty(), cpp_n_opt=1, cpp_a0=_nn(Fraction(0)))
    nes = with_utxo_state(
        nes,
        utxos_gov_state=dataclasses.replace(
            nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state, cgs_cur_pparams=pp
        ),
    )
    return nes, pool_id


def test_wallet_every_pool_for_every_key() -> None:
    nes, pool_id = _wallet_nes(pledge=0)
    keys = {Coin(1_000_000_000), key(1), key(9)}
    out = sq.query_non_myopic_member_rewards(_GLOBALS, nes, keys).un_non_myopic_member_rewards  # type: ignore[arg-type]
    assert set(out) == keys
    assert all(set(m) == {pool_id} for m in out.values())
    # An unknown credential has no stake: share 0 of a pool that is not in the top
    # (no likelihoods), so ``nm = s + t = 0`` and nothing is paid.
    assert out[key(9)][pool_id] == Coin(0)
    # The owner's 1000 ADA and a 1000 ADA ``Left`` are the same share.
    assert out[key(1)] == out[Coin(1_000_000_000)]


def test_wallet_pledge_not_met_pays_nothing() -> None:
    nes, pool_id = _wallet_nes(pledge=2_000_000_000)  # owners hold 1000 ADA
    out = sq.query_non_myopic_member_rewards(
        _GLOBALS, nes, {Coin(5_000_000_000)}
    ).un_non_myopic_member_rewards  # type: ignore[arg-type]
    assert out == {Coin(5_000_000_000): {pool_id: Coin(0)}}


def test_wallet_zero_circulation_shares_are_zero() -> None:
    """``x %? 0 = 0``: with all supply in the reserves every share is 0."""
    nes, pool_id = _wallet_nes(pledge=0)
    nes = with_es(
        nes, es_chain_account_state=ChainAccountState(Coin(0), Coin(_GLOBALS.max_lovelace_supply))
    )
    out = sq.query_non_myopic_member_rewards(_GLOBALS, nes, {key(1)}).un_non_myopic_member_rewards  # type: ignore[arg-type]
    assert out == {key(1): {pool_id: Coin(0)}}
