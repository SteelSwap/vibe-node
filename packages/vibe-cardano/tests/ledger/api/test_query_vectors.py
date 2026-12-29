"""The state queries and ``percentile'`` against Haskell's answers (11.2.4 build).

``tests/conformance/vectors/ledger/state_query/query.json`` was written by
``infra/ledger-oracle/scripts/gen-query-vectors.sh`` (infra/ledger-oracle/README.md,
"State-query vectors"): Haskell's own ``Cardano.Ledger.Api.State.Query`` functions
(cardano-ledger-api 1.15.0.0) and ``PoolRank.percentile'`` (cardano-ledger-shelley
1.20.0.1) decoded the states built by ``query_vector_cases`` and answered every request.
Here the same states are rebuilt, required to encode to the stored bytes (so they are the
states Haskell answered for), and every query answered by vibe must be byte-identical to
Haskell's answer at version 11. Runs in default CI with no Docker.
"""

from __future__ import annotations

import json
import struct
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.api import query_codec as q
from vibe.cardano.ledger.eras.shelley import pool_rank as pr
from vibe.cardano.ledger.eras.shelley.ledger_state import encode_new_epoch_state

from . import query_vector_cases as cases
from .haskell_examples import REPO

VECTORS = REPO / "tests/conformance/vectors/ledger/state_query/query.json"
REGENERATE = "infra/ledger-oracle/scripts/gen-query-vectors.sh"

pytestmark = pytest.mark.golden

DOC = json.loads(VECTORS.read_text())
BUILT = cases.build()


def test_the_states_are_the_ones_haskell_answered_for() -> None:
    assert len(BUILT.states) == len(DOC["states"])
    for i, nes in enumerate(BUILT.states):
        assert encode_new_epoch_state(nes).hex() == DOC["states"][i], (
            f"state {i} no longer encodes to the stored bytes: rerun {REGENERATE}"
        )


def test_the_requests_are_the_stored_ones() -> None:
    stored = [(c["state"], c["query"], tuple(c["args"])) for c in DOC["cases"]]
    assert [(c.state, c.query, c.args) for c in BUILT.cases] == stored, REGENERATE
    assert [[cases.f32_bits(x) for x in lk] for lk in BUILT.percentile] == [
        p["weights"] for p in DOC["percentile"]
    ], REGENERATE


def test_every_query_has_cases() -> None:
    asked = {c["query"] for c in DOC["cases"]}
    assert asked == {
        "queryAccountsDeposits",
        "queryChainAccountState",
        "queryCommitteeMembersState",
        "queryCurrentEpochNo",
        "queryDRepDelegatees",
        "queryDRepDelegations",
        "queryDRepStakeDistr",
        "queryDRepState",
        "queryFuturePParams",
        "queryNonMyopicMemberRewards",
        "queryPoolParameters",
        "queryPoolState",
        "queryRegisteredDRepStakeDistr",
        "querySPOStakeDistr",
        "querySetSnapshotStakePoolDistr",
        "queryStakePoolDefaultVote",
        "queryStakePoolDelegsAndRewards",
        "queryStakePoolRelays",
        "queryStakeSnapshots",
        "poolsByTotalStakeFraction",
    }


@pytest.mark.parametrize("query", sorted({c["query"] for c in DOC["cases"]}))
def test_query_answers_match_haskell(query: str) -> None:
    wrong = []
    for built, stored in zip(BUILT.cases, DOC["cases"], strict=True):
        if built.query != query:
            continue
        ours = built.ours(BUILT.states[built.state])
        if ours != stored["answer"]:
            wrong.append((built.state, stored["args"], ours, stored["answer"]))
    assert not wrong, f"{len(wrong)} answers differ, first: {wrong[0]}"


# -- GetStakeDistribution2: Wallet.poolsByTotalStakeFraction (M7.4.20b) ------------------

_SD2 = [
    (built, stored)
    for built, stored in zip(BUILT.cases, DOC["cases"], strict=True)
    if built.query == "poolsByTotalStakeFraction"
]


def _sd2(globals_: object, nes: object) -> Any:
    from vibe.cardano.ledger.eras.shelley.api import wallet

    return wallet.pools_by_total_stake_fraction(globals_, nes)  # type: ignore[arg-type]


def _supply(stored: dict) -> int:
    return int(stored["args"][0], 16)


def test_stake_distribution2_equals_haskell_by_value() -> None:
    """Haskell's answer decoded with vibe's ``PoolDistr`` codec equals vibe's ``PoolDistr``.

    The bytes are compared in ``test_query_answers_match_haskell``; this compares the
    values, so an encoder that hid a difference would not pass both. Five random states
    hold more than ``2^64`` lovelace of active stake: ``EncCBOR Coin`` writes that total
    as a bignum, which ``DecCBOR Coin`` (``decodeWord64``, Coin.hs:108-112) refuses, in
    Haskell as in vibe, so those answers are compared by their bytes only.
    """
    from types import SimpleNamespace

    from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure
    from vibe.cardano.ledger.core.state_codec import dec_pool_distr

    assert len(_SD2) == 201
    beyond_word64 = 0
    for built, stored in _SD2:
        g = SimpleNamespace(max_lovelace_supply=_supply(stored))
        ours = _sd2(g, BUILT.states[built.state])
        raw = bytes.fromhex(stored["answer"])
        if ours.pd_total_active_stake.un_non_zero.un_coin >= 1 << 64:
            beyond_word64 += 1
            with pytest.raises(DecoderErrorDeserialiseFailure, match="expected word"):
                decode_full(11, "PoolDistr", dec_pool_distr, raw)
            continue
        assert ours == decode_full(11, "PoolDistr", dec_pool_distr, raw), (
            built.state,
            stored["args"],
        )
    assert beyond_word64 == 5


def test_stake_distribution2_cases_reach_every_branch() -> None:
    """The cases cover the total stake's cases and the pool shapes that matter.

    Total stake 0 (``%?``'s 0), negative, equal to, below and above the active stake;
    pools with zero stake; states with no instant stake; fractions other than 0 and 1.
    """
    from types import SimpleNamespace

    from vibe.cardano.ledger.eras.shelley.api import wallet

    kinds, zero_pools, no_active, scaled = set(), 0, 0, 0
    for built, stored in _SD2:
        nes = BUILT.states[built.state]
        g = SimpleNamespace(max_lovelace_supply=_supply(stored))
        pd = _sd2(g, nes)  # equal to Haskell's answer (test_query_answers_match_haskell)
        total = wallet.get_total_stake(g, nes).un_coin  # type: ignore[arg-type]
        active = pd.pd_total_active_stake.un_non_zero.un_coin
        if total <= 0:
            kinds.add("zero" if total == 0 else "negative")
        else:
            kinds.add("equal" if total == active else "above" if total > active else "below")
        zero_pools += any(
            s.individual_total_pool_stake.un_compact_coin == 0 for s in pd.un_pool_distr.values()
        )
        stake = nes.nes_es.es_l_state.ls_utxo_state.utxos_instant_stake.cis_credential_stake
        no_active += not len(stake)
        scaled += any(s.individual_pool_stake not in (0, 1) for s in pd.un_pool_distr.values())
    assert kinds == {"zero", "negative", "equal", "above", "below"}
    assert zero_pools > 0 and no_active > 0 and scaled > 50


@pytest.mark.parametrize(
    "mutant",
    ["no_scaling", "scales_total_pool_stake", "inverted_ratio", "total_on_zero"],
)
def test_stake_distribution2_mutants_disagree_with_haskell(mutant: str) -> None:
    """Each wrong reading of ``poolsByTotalStakeFraction`` differs from Haskell somewhere.

    ``no_scaling``: the active-stake distribution as is (``calculatePoolDistr``).
    ``scales_total_pool_stake``: ``individualTotalPoolStake`` rescaled too.
    ``inverted_ratio``: ``totalStake %? totalActiveStake``.
    ``total_on_zero``: a zero total stake read as 1 instead of ``%?``'s 0.
    """
    import dataclasses
    from fractions import Fraction
    from types import SimpleNamespace

    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
    from vibe.cardano.ledger.core.state.snapshots import calculate_pool_distr
    from vibe.cardano.ledger.core.state_codec import enc_pool_distr
    from vibe.cardano.ledger.eras.shelley.api import wallet

    def run(supply: int, nes: object) -> PoolDistr:
        g = SimpleNamespace(max_lovelace_supply=supply)
        pd = calculate_pool_distr(wallet.current_snapshot(nes))  # type: ignore[arg-type]
        if mutant == "no_scaling":
            return pd
        total = wallet.get_total_stake(g, nes).un_coin  # type: ignore[arg-type]
        active = pd.pd_total_active_stake.un_non_zero.un_coin
        if mutant == "inverted_ratio":
            ratio = Fraction(total, active)
        elif mutant == "total_on_zero":
            ratio = Fraction(active, total or 1)
        else:
            ratio = Fraction(0) if total == 0 else Fraction(active, total)
        out = {}
        for k, s in pd.un_pool_distr.items():
            s = dataclasses.replace(s, individual_pool_stake=s.individual_pool_stake * ratio)
            if mutant == "scales_total_pool_stake":
                c = s.individual_total_pool_stake.un_compact_coin
                s = dataclasses.replace(
                    s, individual_total_pool_stake=CompactCoin(max(0, int(c * ratio)) % (1 << 64))
                )
            out[k] = s
        return PoolDistr(out, pd.pd_total_active_stake)

    differ = 0
    for built, stored in _SD2:
        e = Encoder(Version(11))
        enc_pool_distr(e, run(_supply(stored), BUILT.states[built.state]))
        differ += e.result().hex() != stored["answer"]
    assert differ > 0, f"mutant {mutant} agrees with Haskell on every case"


def test_percentile_matches_haskell() -> None:
    """``percentile'`` bit for bit, including the empty and over-long likelihoods."""
    wrong = []
    for lk, stored in zip(BUILT.percentile, DOC["percentile"], strict=True):
        ours = format(struct.unpack("<Q", struct.pack("<d", pr.percentile_(lk)))[0], "x")
        if ours != stored["answer"]:
            wrong.append((len(lk), ours, stored["answer"]))
    assert not wrong, f"{len(wrong)} estimates differ, first: {wrong[0]}"


def test_non_myopic_cases_pay_rewards() -> None:
    """The non-myopic states are not trivial: Haskell pays non-zero rewards in most cases."""
    answers = [c["answer"] for c in DOC["cases"] if c["query"] == "queryNonMyopicMemberRewards"]
    paying = 0
    for a in answers:
        r = decode_full(11, "nmm", q.dec_non_myopic_member_rewards, bytes.fromhex(a))
        paying += any(
            c.un_coin > 0 for m in r.un_non_myopic_member_rewards.values() for c in m.values()
        )
    assert len(answers) == 60 and paying > len(answers) // 2


def test_queries_on_a_decoded_state() -> None:
    """A state decoded from bytes holds its gov state typed (``ConwayGovState``, decoded
    in place by the ``NewEpochState`` codec, M7.4.3b), equal to the built state's.

    The queries that read only the protocol parameters go through
    ``curPParamsEpochStateL``/``futurePParamsEpochStateL`` as Haskell does
    (``cur_pparams_epoch_state``); the other gov-state queries read the record
    (``typed_conway_gov_state``, M7.4.3). Both answer on the decoded state exactly as on
    the built one.
    """
    from types import SimpleNamespace

    from vibe.cardano.ledger.api import state_query as sq
    from vibe.cardano.ledger.eras.conway.governance.state import (
        ConwayGovState,
        encode_conway_gov_state,
        typed_conway_gov_state,
    )
    from vibe.cardano.ledger.eras.shelley.ledger_state import decode_new_epoch_state

    typed = [BUILT.states[i] for i in (0, 2, 40, 45)]  # PV 9 and 11 snapshots, two pool states
    for nes in typed:
        loaded = decode_new_epoch_state(encode_new_epoch_state(nes))
        gov = loaded.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
        assert isinstance(gov, ConwayGovState)
        assert encode_conway_gov_state(gov) == encode_conway_gov_state(
            typed_conway_gov_state(nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state)
        )
        assert sq.query_current_pparams(loaded) == sq.query_current_pparams(nes)
        assert sq.query_future_pparams(loaded) == sq.query_future_pparams(nes)
        assert sq.query_stake_snapshots(loaded, None) == sq.query_stake_snapshots(nes, None)
        g = SimpleNamespace(max_lovelace_supply=cases.MAX_SUPPLY)
        keys = frozenset({cases.Coin(10**9)})
        assert sq.query_non_myopic_member_rewards(g, loaded, keys) == (
            sq.query_non_myopic_member_rewards(g, nes, keys)
        )
        for query in (
            lambda n: sq.query_gov_state(n),
            lambda n: sq.query_constitution(n),
            lambda n: sq.query_drep_stake_distr(n, frozenset()),
            lambda n: sq.query_spo_stake_distr(n, frozenset()),
            lambda n: sq.query_registered_drep_stake_distr(n, frozenset()),
            lambda n: sq.query_committee_members_state(frozenset(), frozenset(), frozenset(), n),
            lambda n: sq.query_proposals(n, frozenset()),
            lambda n: sq.query_ratify_state(n),
        ):
            assert query(loaded) == query(nes)
