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

import pytest

from vibe.cardano.binary.decoder import decode_full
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
    """A state decoded from bytes keeps its gov state undecoded (``UndecodedGovState``) until
    m7.4.3's typed hook lands in the ``NewEpochState`` codec.

    The queries that read only the protocol parameters go through
    ``curPParamsEpochStateL``/``futurePParamsEpochStateL`` as Haskell does
    (``cur_pparams_epoch_state``, which projects them out of the undecoded term), so they
    answer on such a state exactly as on the typed one. The others raise
    ``NotImplementedError`` naming the owner, never a bare ``AttributeError``.
    """
    from types import SimpleNamespace

    from vibe.cardano.ledger.api import state_query as sq
    from vibe.cardano.ledger.eras.shelley.ledger_state import decode_new_epoch_state

    typed = [BUILT.states[i] for i in (0, 2, 40, 45)]  # PV 9 and 11 snapshots, two pool states
    for nes in typed:
        loaded = decode_new_epoch_state(encode_new_epoch_state(nes))
        owner = loaded.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.owner
        assert owner == "m7.4.3-conway-gov-types"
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
            with pytest.raises(NotImplementedError, match=owner):
                query(loaded)
