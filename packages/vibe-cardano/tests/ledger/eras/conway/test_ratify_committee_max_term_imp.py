"""The conway Imp ``RATIFY`` cases ``Committee members can serve full
`CommitteeMaxTermLength``` (M7.4.17), through GOV, GOVCERT, EPOCH and the DRep pulser.

Source (cardano-ledger 8af7a3a9): ``eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/
Imp/RatifySpec.hs:1829-2040`` (``committeeMaxTermLengthSpec``: the helper
``electMembersWithMaxTermLength`` :1836-1851, ``maxTermLength = 0`` :1852-1919,
``maxTermLength = 1`` :1920-1972, ``maxTermLength = 2`` :1973-2026). ``whenPostBootstrap``:
each case runs at PV 10 and PV 11. The harness is ``_imp_epoch.ImpEpoch``: proposals and
votes go through vibe's GOV, the hot keys through GOVCERT, and ``passEpoch`` is EPOCH with
the pulser's RATIFY and ENACT. ``setupSingleDRep 1_000_000`` and ``setupPoolWithStake
(Coin 10_000_000)`` are an account with that UTxO stake delegated to the DRep and one
delegated to the pool; the committee is the Imp genesis committee (two members, no hot
keys, threshold 1).

The claim of the three cases: a member elected with expiry ``e + 1 + maxTermLength`` is
enacted two boundaries after the election (the pulser started at the boundary into
``e + 1`` ratifies it, the next boundary enacts it), and its vote counts only while
``reCurrentEpoch`` (the epoch the pulser started in) is at most its expiry: with term 0
or 1 the committee's yes on the hard fork comes too late, with term 2 it is enacted.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

import pytest

from vibe.cardano.ledger.core.base_types import EpochInterval, ProtVer
from vibe.cardano.ledger.eras.conway.era import (
    hardfork_conway_disallow_unelected_committee_from_voting,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    CommitteeVoter,
    DRepVoter,
    GovPurposeId,
    HardForkInitiation,
    StakePoolVoter,
    UpdateCommittee,
)
from vibe.cardano.ledger.eras.conway.rules.gov import UnelectedCommitteeVoters

from ..shelley._boundary import cred
from . import _ratify as g
from ._imp_epoch import ImpEpoch
from .test_ratify_active_voting_stake import Imp, deleg, drep, pool

pytestmark = pytest.mark.unit

POST = [10, 11]  # ``whenPostBootstrap``
INITIAL = frozenset({cred(90), cred(91)})  # the Imp genesis committee (ImpTest.hs:257-260)


def _setup(pv: int, term: int) -> ImpEpoch:
    """``modifyPParams (ppCommitteeMaxTermLengthL .~ termLength)``, ``setupSingleDRep
    1_000_000``, ``setupPoolWithStake (Coin 10_000_000)`` (RatifySpec.hs:1857-1864).
    """
    w = Imp(
        accounts={
            deleg(1): (1_000_000, 0, None, drep(1)),
            deleg(9): (10_000_000, 0, pool(1), None),
        },
        dreps=[drep(1)],
        pools=[pool(1)],
        pp={
            "cpp_committee_max_term_length": EpochInterval(term),
            "cpp_protocol_version": ProtVer(pv, 0),
        },
    )
    imp = ImpEpoch(w.nes())
    assert imp.committee_members() == INITIAL
    return imp


def _elect_and_propose_hard_fork(imp: ImpEpoch, pv: int) -> tuple[list[Any], Any]:
    """``electMembersWithMaxTermLength`` (RatifySpec.hs:1836-1851): two members expiring
    at ``e + 1 + maxTermLength``, the DRep's yes (``submitCommitteeElection``,
    ImpTest.hs:1336-1356) and the pool's; then ``HardForkInitiation SNothing (pv + 1)``
    with the pool's and the DRep's yes (:1869-1877).
    """
    m1, m2 = cred(150), cred(151)
    term = imp.pparams.cpp_committee_max_term_length.un_epoch_interval
    expiry = imp.epoch + 1 + term
    election = imp.submit_gov_action(
        UpdateCommittee(None, frozenset(), {m1: expiry, m2: expiry}, g.ui(Fraction(1, 2))),
        deleg(9),
    )
    imp.submit_yes_vote(DRepVoter(drep(1)), election)
    imp.submit_yes_vote(StakePoolVoter(pool(1)), election)
    hf = imp.submit_gov_action(HardForkInitiation(None, ProtVer(pv + 1, 0)), deleg(9))
    imp.submit_yes_vote(StakePoolVoter(pool(1)), hf)
    imp.submit_yes_vote(DRepVoter(drep(1)), hf)
    return [m1, m2], hf


def _register_hot_keys(imp: ImpEpoch, members: list[Any]) -> list[Any]:
    return [imp.register_committee_hot_key(m, cred(160 + i)) for i, m in enumerate(members)]


def _cc_yes(imp: ImpEpoch, hots: list[Any], gaid: Any) -> None:
    """``submitYesVoteCCs_``."""
    for h in hots:
        imp.submit_yes_vote(CommitteeVoter(h), gaid)


@pytest.mark.parametrize("pv", POST)
def test_max_term_length_0(pv: int) -> None:
    """``maxTermLength = 0`` (RatifySpec.hs:1852-1919)."""
    imp = _setup(pv, 0)
    new, gid = _elect_and_propose_hard_fork(imp, pv)
    disallow = hardfork_conway_disallow_unelected_committee_from_voting(ProtVer(pv, 0))
    imp.pass_epoch()  # e + 1
    hots = _register_hot_keys(imp, new)
    if disallow:
        # from PV 11 an unelected member's vote is a GOV failure (Gov.hs, M7.4.12)
        assert imp.submit_vote(CommitteeVoter(hots[0]), gid) == [
            UnelectedCommitteeVoters((hots[0],))
        ]
        imp.pass_epoch()
    _cc_yes(imp, hots, gid)
    if not disallow:
        assert not imp.is_committee_accepted(gid)
        assert not (imp.committee_members() & set(new))  # expectCommitteeMemberAbsence
    imp.pass_epoch()  # e + 2 (PV 10) or e + 3 (PV 11)
    assert imp.last_enacted("gr_hard_fork") is None
    if not disallow:
        assert imp.is_committee_accepted(gid)
    assert imp.committee_members() == INITIAL | set(new)
    assert all(imp.cc_is_expired(m) for m in new)
    imp.pass_epoch()
    assert imp.last_enacted("gr_hard_fork") is None
    assert imp.protocol_version() == ProtVer(pv, 0)
    assert not imp.is_committee_accepted(gid)


@pytest.mark.parametrize("pv", POST)
def test_max_term_length_1(pv: int) -> None:
    """``maxTermLength = 1`` (RatifySpec.hs:1920-1972)."""
    imp = _setup(pv, 1)
    new, gid = _elect_and_propose_hard_fork(imp, pv)
    imp.pass_epoch(2)  # e + 2
    hots = _register_hot_keys(imp, new)
    _cc_yes(imp, hots, gid)
    assert imp.last_enacted("gr_hard_fork") is None
    assert imp.is_committee_accepted(gid)
    assert imp.committee_members() == INITIAL | set(new)
    assert not any(imp.cc_is_expired(m) for m in new)
    imp.pass_epoch(2)  # e + 4
    assert all(imp.cc_is_expired(m) for m in new)
    assert imp.last_enacted("gr_hard_fork") is None
    assert imp.protocol_version() == ProtVer(pv, 0)
    assert not imp.is_committee_accepted(gid)


@pytest.mark.parametrize("pv", POST)
def test_max_term_length_2(pv: int) -> None:
    """``maxTermLength = 2`` (RatifySpec.hs:1973-2026)."""
    imp = _setup(pv, 2)
    new, gid = _elect_and_propose_hard_fork(imp, pv)
    imp.pass_epoch(2)  # e + 2
    hots = _register_hot_keys(imp, new)
    _cc_yes(imp, hots, gid)
    assert imp.last_enacted("gr_hard_fork") is None
    assert imp.is_committee_accepted(gid)
    assert imp.committee_members() == INITIAL | set(new)
    assert not any(imp.cc_is_expired(m) for m in new)
    imp.pass_epoch(2)  # e + 4
    assert all(imp.cc_is_expired(m) for m in new)
    assert imp.last_enacted("gr_hard_fork") == GovPurposeId(gid)
    assert imp.protocol_version() == ProtVer(pv + 1, 0)
