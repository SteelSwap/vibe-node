"""The vote halves of Conway Imp ``GovCertSpec``'s "Potential future committee members"
(M7.4.11), through GOV, GOVCERT and EPOCH.

Source (cardano-ledger 8af7a3a9): ``eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/
Imp/GovCertSpec.hs`` (``setupGovEnv`` :175-185, ``proposeWithdrawalAndMember`` :186-195,
"at protocol version 10, the vote is counted once the committee update is enacted"
:208-227, "... the vote is discarded when the committee update is rejected" :228-246,
"from protocol version 11, cannot vote until elected" :247-263). The hot-key half of the
last case is in ``test_govcert_spec_imp.py``.

The harness is ``_imp_epoch.ImpEpoch``: proposals and votes through vibe's GOV (as the
Imp's ``submitTx``, LEDGER without MEMPOOL, so a proposed member's vote is accepted
before PV 11), hot keys through GOVCERT, ``passEpoch`` through EPOCH with the pulser's
RATIFY and ENACT. ``setupSingleDRep 1_000_000_000`` and ``setupPoolWithStake (Coin
1_000_000_000)`` are an account with that UTxO stake delegated to the DRep and one to
the pool; ``donateToTreasury (Coin 1_000)`` is a treasury of 1 000 (no reward update
runs, so ``disableTreasuryExpansion`` holds).
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

import pytest

from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import EpochInterval, ProtVer
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    CommitteeVoter,
    DRepVoter,
    StakePoolVoter,
    TreasuryWithdrawals,
    UpdateCommittee,
    Vote,
)
from vibe.cardano.ledger.eras.conway.rules.gov import (
    UnelectedCommitteeVoters,
    VotersDoNotExist,
)

from ..shelley._boundary import cred, with_ledger
from . import _ratify as g
from ._imp_epoch import ImpEpoch
from .test_ratify_active_voting_stake import Imp, deleg, drep, pool

pytestmark = pytest.mark.unit

ADA = 1_000_000


def _setup_gov_env(pv: int) -> ImpEpoch:
    """``setupGovEnv`` (GovCertSpec.hs:175-185)."""
    w = Imp(
        accounts={
            deleg(1): (1_000 * ADA, 0, None, drep(1)),
            deleg(9): (1_000 * ADA, 0, pool(1), None),
            deleg(5): (0, 0, None, None),  # registerAccountAddress
        },
        dreps=[drep(1)],
        pools=[pool(1)],
        pp={
            "cpp_committee_min_size": 1,
            "cpp_committee_max_term_length": EpochInterval(30),
            "cpp_gov_action_lifetime": EpochInterval(30),
            "cpp_protocol_version": ProtVer(pv, 0),
        },
    )
    return ImpEpoch(with_ledger(w.nes(), treasury=1_000))


def _propose_withdrawal_and_member(imp: ImpEpoch) -> tuple[Any, frozenset[Any], Any, Any]:
    """``proposeWithdrawalAndMember`` (GovCertSpec.hs:186-195): a withdrawal of 1 to a
    registered account with the DRep's yes, and an ``UpdateCommittee`` removing the
    initial members and adding one member for 20 epochs, threshold 1/2.
    """
    acct = AccountAddress(0, AccountId(deleg(5)))
    withdrawal = imp.submit_gov_action(TreasuryWithdrawals({acct: Coin(1)}, None), deleg(9))
    imp.submit_yes_vote(DRepVoter(drep(1)), withdrawal)
    initial = imp.committee_members()
    member = cred(150)
    update = imp.submit_gov_action(
        UpdateCommittee(None, initial, {member: imp.epoch + 20}, g.ui(Fraction(1, 2))),
        deleg(9),
    )
    return withdrawal, initial, member, update


def test_pv10_vote_counted_once_the_committee_update_is_enacted() -> None:
    """GovCertSpec.hs:208-227 (``whenMajorVersion @10``)."""
    imp = _setup_gov_env(10)
    withdrawal, initial, member, update = _propose_withdrawal_and_member(imp)
    imp.submit_yes_vote(DRepVoter(drep(1)), update)
    imp.submit_yes_vote(StakePoolVoter(pool(1)), update)
    imp.pass_epoch()
    assert imp.committee_members() == initial
    hot = imp.register_committee_hot_key(member, cred(160))
    imp.submit_yes_vote(CommitteeVoter(hot), withdrawal)
    assert not imp.is_committee_accepted(withdrawal)
    imp.pass_epoch()
    assert imp.committee_members() == {member}
    assert not imp.cc_is_expired(member)
    assert imp.is_committee_accepted(withdrawal)
    imp.pass_epoch(2)
    assert not imp.has_gov_action(update)
    assert not imp.has_gov_action(withdrawal)
    # the withdrawal was enacted, not expired: the account holds it
    accounts = imp.cert_state.dstate.ds_accounts.accounts_map
    assert accounts[deleg(5)].balance.un_compact_coin == 1


def test_pv10_vote_discarded_when_the_committee_update_is_rejected() -> None:
    """GovCertSpec.hs:228-246 (``whenMajorVersion @10``)."""
    imp = _setup_gov_env(10)
    withdrawal, initial, member, update = _propose_withdrawal_and_member(imp)
    assert imp.submit_vote(DRepVoter(drep(1)), update, Vote.VOTE_NO) == []
    assert imp.submit_vote(StakePoolVoter(pool(1)), update, Vote.VOTE_NO) == []
    imp.pass_epoch()
    assert imp.committee_members() == initial
    hot = imp.register_committee_hot_key(member, cred(160))
    imp.submit_yes_vote(CommitteeVoter(hot), withdrawal)
    assert not imp.is_committee_accepted(withdrawal)
    imp.pass_epoch(2)
    assert imp.has_gov_action(update)
    assert member not in imp.committee_members()  # expectCommitteeMemberAbsence
    assert not imp.is_committee_accepted(withdrawal)
    assert imp.has_gov_action(withdrawal)


@pytest.mark.parametrize("epochs", [1, 2, 3, 4, 5])  # ``choose (1, 5)``
def test_pv11_cannot_vote_until_elected(epochs: int) -> None:
    """GovCertSpec.hs:247-263 (``whenMajorVersionAtLeast @11``), the vote half: the vote
    fails with ``UnelectedCommitteeVoters``; after the boundaries EPOCH has dropped the
    hot key of a cold credential that is not a member (``updateCommitteeState``, Conway
    Rules/Epoch.hs:340-343), so the voter is also unknown (``VotersDoNotExist``).
    """
    imp = _setup_gov_env(11)
    acct = AccountAddress(0, AccountId(deleg(5)))
    withdrawal = imp.submit_gov_action(TreasuryWithdrawals({acct: Coin(1)}, None), deleg(9))
    member = cred(150)
    imp.submit_gov_action(
        UpdateCommittee(None, frozenset(), {member: imp.epoch + 20}, g.ui(Fraction(1, 2))),
        deleg(9),
    )
    hot = imp.register_committee_hot_key(member, cred(160))
    voter = CommitteeVoter(hot)
    assert imp.submit_vote(voter, withdrawal) == [UnelectedCommitteeVoters((hot,))]
    imp.pass_epoch(epochs)
    assert imp.submit_vote(voter, withdrawal) == [
        UnelectedCommitteeVoters((hot,)),
        VotersDoNotExist((voter,)),
    ]
