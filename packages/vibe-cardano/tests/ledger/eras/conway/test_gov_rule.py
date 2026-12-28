"""Unit tests of the Conway GOV rule's pieces (m7.4.12).

The rule's behaviour is covered by the GovSpec transcription (test_gov_spec_imp.py) and
the differential against the 11.2.4 ledger (tests/conformance/test_gov_matches_haskell.py,
which compares every ``ConwayGovPredFailure`` constructor's bytes). These pin the
corners neither reaches: ``pvCanFollow``'s ``Word32`` wrap and ``MaxVersion``, the
constructor tags, and ``encodeList``'s switch to an indefinite list above 23 elements.
"""

from __future__ import annotations

import pytest

from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import TxId
from vibe.cardano.ledger.core.base_types import MAX_VERSION, ProtVer
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    GovActionId,
    HardForkInitiation,
    InfoAction,
    NewConstitution,
    NoConfidence,
    ParameterChange,
    TreasuryWithdrawals,
    UpdateCommittee,
)
from vibe.cardano.ledger.eras.conway.rules import gov
from vibe.cardano.ledger.eras.shelley.pparams import pv_can_follow, succ_version

W32 = 2**32 - 1


@pytest.mark.parametrize(
    ("prev", "new", "ok"),
    [
        ((10, 0), (11, 0), True),
        ((10, 0), (10, 1), True),
        ((10, 3), (11, 0), True),
        ((10, 0), (11, 1), False),
        ((10, 0), (10, 2), False),
        ((10, 0), (10, 0), False),
        ((10, 0), (12, 0), False),
        ((10, 1), (10, 0), False),
        ((10, W32), (10, 0), True),  # ``curMinor + 1`` is a Word32 and wraps
        ((10, W32), (11, 0), True),
        ((MAX_VERSION, 0), (MAX_VERSION, 1), True),  # no major after MaxVersion
    ],
)
def test_pv_can_follow(prev: tuple[int, int], new: tuple[int, int], ok: bool) -> None:
    assert pv_can_follow(ProtVer(*prev), ProtVer(*new)) is ok


def test_succ_version_stops_at_max_version() -> None:
    assert MAX_VERSION == 13  # Version.hs:63
    assert succ_version(12) == 13
    assert succ_version(13) is None


def test_failure_tags_follow_the_constructor_order() -> None:
    """``EncCBOR`` tags 0-18 in ``data ConwayGovPredFailure`` order (Gov.hs:177-226, 258-298)."""
    names = [cls.__name__ for cls, _ in sorted(gov._TAGS.items(), key=lambda kv: kv[1])]
    assert names == [
        "GovActionsDoNotExist",
        "MalformedProposal",
        "ProposalProcedureNetworkIdMismatch",
        "TreasuryWithdrawalsNetworkIdMismatch",
        "ProposalDepositIncorrect",
        "DisallowedVoters",
        "ConflictingCommitteeUpdate",
        "ExpirationEpochTooSmall",
        "InvalidPrevGovActionId",
        "VotingOnExpiredGovAction",
        "ProposalCantFollow",
        "InvalidGuardrailsScriptHash",
        "DisallowedProposalDuringBootstrap",
        "DisallowedVotesDuringBootstrap",
        "VotersDoNotExist",
        "ZeroTreasuryWithdrawals",
        "ProposalReturnAccountDoesNotExist",
        "TreasuryWithdrawalReturnAccountsDoNotExist",
        "UnelectedCommitteeVoters",
    ]


def _enc(f: object) -> bytes:
    e = Encoder(Version(11))
    gov.enc_conway_gov_pred_failure(e, f)  # type: ignore[arg-type]
    return e.result()


def _gaid(ix: int) -> GovActionId:
    return GovActionId(TxId(b"\x11" * 32), ix)  # type: ignore[arg-type]


def test_non_empty_lists_go_indefinite_above_23() -> None:
    """``encodeList``: a definite list up to 23 elements, then ``0x9f ... 0xff``
    (cardano-ledger-binary Encoding/Encoder.hs ``encodeList``; ``NonEmpty`` uses it).
    """
    gaid = b"\x82\x58\x20" + b"\x11" * 32
    small = _enc(gov.GovActionsDoNotExist(tuple(_gaid(0) for _ in range(23))))
    assert small[:3] == b"\x82\x00\x97"
    big = _enc(gov.GovActionsDoNotExist(tuple(_gaid(0) for _ in range(24))))
    assert big[:3] == b"\x82\x00\x9f" and big.endswith(b"\xff")
    assert big[3:-1] == (gaid + b"\x00") * 24


def test_mismatch_fields_are_inlined() -> None:
    """``ProposalCantFollow``: ``[10, prev, supplied, expected]`` (``ToGroup Mismatch``)."""
    f = gov.ProposalCantFollow(None, gov.Mismatch(ProtVer(10, 2), ProtVer(10, 0)))
    assert _enc(f).hex() == "840a80" + "820a02" + "820a00"


@pytest.mark.parametrize(
    ("action", "spo", "cc"),
    [
        (InfoAction(), True, True),
        (NoConfidence(None), True, False),
        (UpdateCommittee(None, frozenset(), {}, None), True, False),  # type: ignore[arg-type]
        (NewConstitution(None, None), False, True),  # type: ignore[arg-type]
        (HardForkInitiation(None, ProtVer(11, 0)), True, True),
        (TreasuryWithdrawals({}, None), False, True),
    ],
)
def test_who_may_vote(action: object, spo: bool, cc: bool) -> None:
    """``isStakePoolVotingAllowed`` / ``isCommitteeVotingAllowed`` / ``isDRepVotingAllowed``
    by constructor (Governance/Internal.hs:350-534); a ``ParameterChange`` is covered by
    the GovSpec transcription (it depends on the parameters' groups).
    """
    assert gov.is_stake_pool_voting_allowed(action) is spo  # type: ignore[arg-type]
    assert gov.is_committee_voting_allowed(0, None, action) is cc  # type: ignore[arg-type]
    assert gov.is_drep_voting_allowed(action) is True  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("action", "bootstrap"),
    [
        (InfoAction(), True),
        (HardForkInitiation(None, ProtVer(10, 0)), True),
        (ParameterChange(None, None, None), True),  # type: ignore[arg-type]
        (NoConfidence(None), False),
        (NewConstitution(None, None), False),  # type: ignore[arg-type]
        (UpdateCommittee(None, frozenset(), {}, None), False),  # type: ignore[arg-type]
        (TreasuryWithdrawals({}, None), False),
    ],
)
def test_is_bootstrap_action(action: object, bootstrap: bool) -> None:
    """``isBootstrapAction`` (Gov.hs:633-639): by constructor only."""
    assert gov.is_bootstrap_action(action) is bootstrap  # type: ignore[arg-type]
