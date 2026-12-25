"""Freeze Haskell's RATIFY and ENACT over states built for them (plan module m7.4.17, VNODE-549).

The route is the DRep pulser's (``drep_pulser_vectors``): the ledger oracle loads an
edited V2 snapshot (``load_snapshot``), ticks it across the epoch boundary (``tick``:
TICK, NEWEPOCH, EPOCH), and answers the ``NewEpochState`` (``digests`` with ``nes``).
EPOCH ends with ``setFreshDRepPulsingState`` (Conway/Rules/Epoch.hs:376) over the
proposals written into the snapshot, and the ``NewEpochState`` encoder finishes that
pulser (``finishDRepPulser``, DRepPulser.hs:388-430, 468-472), so the answered state's
``DRComplete`` holds Haskell's ``RatifyState`` of RATIFY over those proposals: what was
enacted (ENACT's effects on the enact state included: committee, constitution,
parameters, withdrawals, the last enacted action of each purpose), what expired, and
the delay flag. The offline test (``tests/conformance/test_ledger_ratify_vectors.py``)
rebuilds that pulser from the same state with vibe, runs vibe's RATIFY, and requires
the ``RatifyState`` to be Haskell's bytes.

Every case starts from the Conway devnet's db-analyser snapshot at slot 1349 (epoch 2,
three pools of about a third of the stake each, three DReps with one delegator each)
and is ticked to slot 1500, the first slot of epoch 3. The common edits (``_world``):

* a committee of seven cold credentials (key and script), threshold 2/3: three with
  their own hot key, one expired at epoch 2 with a hot key, one resigned, one with no
  hot key, one sharing the first member's hot key (so 4 active members). It is written
  into the governance state and into the snapshot's ``DRComplete`` enact state, since
  EPOCH takes the committee from the latter (Epoch.hs:322-325);
* a DRep that expired at epoch 2 (delegated stake 30M ada, it votes ``no`` everywhere
  and must not count), ``AlwaysAbstain`` (20M ada) and ``AlwaysNoConfidence`` (1000
  ada) delegations, and the reward accounts of the first two pools registered and
  delegated to ``AlwaysNoConfidence`` and ``AlwaysAbstain`` (the third pool's is left
  unregistered: ``DefaultNo``);
* the current parameters at protocol version 10 with the Imp thresholds
  (Test/Cardano/Ledger/Conway/ImpTest.hs:270-299), committee min size 3, max term 60;
  ``FuturePParams`` set to ``NoPParamsUpdate`` so EPOCH keeps those parameters;
* 5M ada moved from the reserves to the treasury.

The cases then add proposals with committee, DRep and SPO votes (``CASES``):

* ``mixed``: chained parameter changes (parent enacted earlier in the same run), a
  sibling whose parent no longer matches, security-group changes the SPOs pass and
  fail, a gov-group change below the DReps' 75%, treasury withdrawals that fit, one
  that no longer fits the remaining treasury, one over two addresses of one credential
  (``Map.mapKeys``), ones the committee and the DReps reject, one the committee
  passes only because its expired member does not count, and info actions, some
  expired;
* ``no_confidence``: a no-confidence motion passed by ``AlwaysNoConfidence`` DRep stake
  and a pool's ``AlwaysNoConfidence`` default vote, then delayed actions (one expired);
* ``update_committee``: a committee update over the max term, then a valid one
  (removes, adds, re-adds with a new term, new threshold), then a delayed constitution;
* ``constitution``: a new constitution, then a delayed hard fork;
* ``hard_fork``: a hard fork the SPOs reject (non-voters count ``no``), then one they
  pass, then a delayed parameter change;
* ``committee_too_small``: committee min size 5 (> 4 active): the committee has no
  threshold, so a parameter change and a withdrawal fail; ``committee_too_small_update``:
  a committee update, which the committee does not vote on, still passes;
* ``no_committee``: no committee: a parameter change and a withdrawal fail, an info
  action has no threshold;
* ``elect_committee``: no committee: a committee update with the no-confidence
  thresholds;
* ``bootstrap``: protocol version 9: committee min size ignored, DRep thresholds 0,
  pool non-votes abstain except on a hard fork;
* ``zero_thresholds``: committee threshold 0 and a zero DRep withdrawal threshold;
* ``edges``: a committee member whose term ends this epoch and a DRep whose
  registration expires this epoch both still count (``currentEpoch <= validUntil``,
  ``currentEpoch > drepExpiry`` excludes), and the committee's 2/3 is met exactly;
* ``word64``: two DReps with more than ``2^63`` each vote ``yes``: the ``Word64`` sums
  of ``dRepAcceptedRatio`` wrap, so the withdrawal is rejected.

The proposals are typed (vibe's ``GovActionState``) and written with vibe's encoders.
``AccountAddress`` has no typed encoder on ``main`` yet (m7.1.4): :func:`standin_account_address`
supplies ``putAccountAddress`` (Address.hs:306-316) for the key and script account
addresses used here, for the generator and the test alike. The governance state is not
decoded (its typed decoder needs m7.1.4's credentials): its seven fields are sliced and
the proposals, committee, current parameters and future parameters replaced; in the
``DRComplete`` only the enact state's committee.

Usage (needs a pinned oracle image)::

    python -m vibe.tools.oracle.ratify_vectors          # write
    python -m vibe.tools.oracle.ratify_vectors --check  # compare
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hashlib
import json
import sys
import tempfile
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from vibe.tools.oracle.drep_pulser_vectors import (
    DEVNET,
    TICK_SLOT,
    VECTORS,
    _delegate,
    _snapshot_dir,
    nes_span,
)
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
OUT_DIR = VECTORS / "ratify"
OUT = OUT_DIR / "ticked.oracle.jsonl"
META = OUT_DIR / "ticked.oracle.meta.json"
W64 = 1 << 64
ADA = 1_000_000
#: The epoch the tick enters (``reCurrentEpoch`` of the fresh pulser).
EPOCH = 3
DEPOSIT = 1_000_000  # the devnet genesis govActionDeposit
TREASURY_SHIFT = 5_000_000 * ADA


def h28(tag: str, i: int = 0) -> bytes:
    return hashlib.blake2b(f"vibe-ratify-{tag}-{i}".encode(), digest_size=28).digest()


def h32(tag: str, i: int = 0) -> bytes:
    return hashlib.blake2b(f"vibe-ratify-{tag}-{i}".encode(), digest_size=32).digest()


# ---------------------------------------------------------------------------
# AccountAddress bytes (m7.1.4 stand-in)
# ---------------------------------------------------------------------------


def account_address_bytes(acct: Any) -> bytes:
    """``putAccountAddress`` (Address.hs:306-316): ``0xE0 | network`` (``| 0x10`` for a
    script), then the 28-byte credential hash.
    """
    from vibe.cardano.ledger.core.credential import ScriptHashObj

    cred = acct.account_id.credential
    is_script = isinstance(cred, ScriptHashObj)
    header = 0xE0 | acct.network_id | (0x10 if is_script else 0)
    return bytes([header]) + bytes(cred.script_hash if is_script else cred.key_hash)


@contextlib.contextmanager
def standin_account_address() -> Iterator[None]:
    """Supply ``serialise_account_address`` (m7.1.4's, not on ``main``) while inside."""
    from vibe.cardano.ledger.core import address

    orig = address.serialise_account_address
    address.serialise_account_address = account_address_bytes  # type: ignore[assignment]
    try:
        yield
    finally:
        address.serialise_account_address = orig  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# The world every case shares
# ---------------------------------------------------------------------------


def _kc(tag: str, i: int = 0) -> Any:
    from vibe.cardano.ledger.core.credential import KeyHashObj
    from vibe.cardano.ledger.core.keys import KeyHash

    return KeyHashObj(KeyHash(h28(tag, i)))


def _sc(tag: str, i: int = 0) -> Any:
    from vibe.cardano.ledger.core.credential import ScriptHashObj
    from vibe.cardano.ledger.core.keys import ScriptHash

    return ScriptHashObj(ScriptHash(h28(tag, i)))


#: Cold committee credentials m1..m8 (m2 a script) and hot credentials h1..h4.
M = {i: (_sc("cold", i) if i == 2 else _kc("cold", i)) for i in range(1, 9)}
H = {i: (_sc("hot", i) if i == 2 else _kc("hot", i)) for i in range(1, 5)}
#: The DRep that expired at epoch 2, the two wrapping ones (``word64``).
D_EXPIRED = _kc("drep-expired")
D_W64 = (_kc("drep-w64", 1), _sc("drep-w64", 2))
#: Withdrawal targets.
X, Y, Z = _kc("wdrl", 1), _sc("wdrl", 2), _kc("wdrl", 3)


def committee_members() -> dict[Any, int]:
    """m1-m3 and m7 active; m4 expired (2 < 3); m5 resigned; m6 has no hot key."""
    return {M[1]: 50, M[2]: 50, M[3]: 50, M[4]: 2, M[5]: 50, M[6]: 50, M[7]: 50}


def committee_creds() -> dict[Any, Any]:
    from vibe.cardano.ledger.core.state.cert_state import (
        CommitteeHotCredential,
        CommitteeMemberResigned,
    )

    return {
        M[1]: CommitteeHotCredential(H[1]),
        M[2]: CommitteeHotCredential(H[2]),
        M[3]: CommitteeHotCredential(H[3]),
        M[4]: CommitteeHotCredential(H[4]),
        M[5]: CommitteeMemberResigned(None),
        M[7]: CommitteeHotCredential(H[1]),
    }


def _ui(n: int, d: int) -> Any:
    from vibe.cardano.ledger.core.base_types import UnitInterval

    u = UnitInterval.bound_rational(Fraction(n, d))
    assert u is not None
    return u


def committee(threshold: Fraction = Fraction(2, 3), members: dict[Any, int] | None = None) -> Any:
    from vibe.cardano.ledger.eras.conway.governance.state import Committee

    m = committee_members() if members is None else members
    return Committee(m, _ui(threshold.numerator, threshold.denominator))


def imp_pparams(pp: Any, *, major: int = 10, min_size: int = 3, **over: Any) -> Any:
    """The Imp thresholds (ImpTest.hs:270-299) on ``pp``, at protocol version ``major``."""
    from vibe.cardano.ledger.core.base_types import EpochInterval, ProtVer
    from vibe.cardano.ledger.eras.conway.pparams import (
        DRepVotingThresholds,
        PoolVotingThresholds,
    )

    p51, p65, p75 = _ui(51, 100), _ui(65, 100), _ui(75, 100)
    changes: dict[str, Any] = {
        "cpp_protocol_version": ProtVer(major, 0),
        "cpp_pool_voting_thresholds": PoolVotingThresholds(p51, p65, p65, p51, p51),
        "cpp_d_rep_voting_thresholds": DRepVotingThresholds(
            p51, p65, p65, p65, p51, p51, p51, p51, p75, p51
        ),
        "cpp_committee_min_size": min_size,
        "cpp_committee_max_term_length": EpochInterval(60),
    }
    changes.update(over)
    return dataclasses.replace(pp, **changes)


@dataclass
class Case:
    """One edited snapshot: its proposals and the edits on top of the shared world."""

    proposals: list[Any]
    committee: Any = field(default_factory=committee)
    #: the committee hot keys (default: :func:`committee_creds`).
    creds: dict[Any, Any] | None = None
    pparams: Callable[[Any], Any] = imp_pparams
    #: credential -> (instant stake, ``D_W64`` index or ``"edge"``) of extra accounts
    #: without a pool.
    extra: dict[Any, tuple[int, Any]] = field(default_factory=dict)
    #: extra DReps (credential -> expiry).
    dreps: dict[Any, int] = field(default_factory=dict)
    no_confidence_stake: int = 1_000 * ADA
    #: ids the test expects RATIFY to enact, in order (a check on the case, not the oracle).
    expect_enacted: list[str] = field(default_factory=list)
    expect_expired: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Proposals
# ---------------------------------------------------------------------------


def gid(name: str) -> Any:
    from vibe.cardano.ledger.core.tx_in import TxId
    from vibe.cardano.ledger.eras.conway.governance.procedures import GovActionId

    return GovActionId(TxId(h32(f"tx-{name}")), 0)


def votes(spec: str, keys: list[Any]) -> dict[Any, Any]:
    """``spec`` is one letter per key: ``y``es, ``n``o, ``a``bstain, ``.`` no vote."""
    from vibe.cardano.ledger.eras.conway.governance.procedures import Vote

    table = {"y": Vote.VOTE_YES, "n": Vote.VOTE_NO, "a": Vote.ABSTAIN}
    return {k: table[c] for k, c in zip(keys, spec, strict=True) if c != "."}


@dataclass
class P:
    """A proposal: its name (for its id), action, votes and expiry."""

    name: str
    action: Any
    cc: str = "yyyy"  # h1 h2 h3 h4
    drep: str = "yy.n"  # D_A D_B D_C D_EXPIRED
    spo: str = "..."  # pools in ascending id order
    expires_after: int = 10
    extra_drep_votes: dict[Any, Any] = field(default_factory=dict)


def gov_action_state(p: P, dreps: list[Any], pools: list[Any]) -> Any:
    from vibe.cardano.ledger.core.address import AccountAddress, AccountId
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.eras.conway.governance.procedures import (
        Anchor,
        ProposalProcedure,
    )
    from vibe.cardano.ledger.eras.conway.governance.proposals import GovActionState

    dv = votes(p.drep, [*dreps, D_EXPIRED])
    dv.update(p.extra_drep_votes)
    return GovActionState(
        gid(p.name),
        votes(p.cc, [H[1], H[2], H[3], H[4]]),
        dv,
        votes(p.spo, pools),
        ProposalProcedure(
            Coin(DEPOSIT),
            AccountAddress(0, AccountId(_kc("return", 0))),
            p.action,
            Anchor(f"https://vibe.example/{p.name}", h32("anchor", len(p.name))),
        ),
        2,
        p.expires_after,
    )


def _pc(parent: str | None, **ppu: Any) -> Any:
    from vibe.cardano.ledger.eras.conway.governance.procedures import GovPurposeId, ParameterChange
    from vibe.cardano.ledger.eras.conway.pparams import PParamsUpdate

    prev = None if parent is None else GovPurposeId(gid(parent))
    return ParameterChange(prev, PParamsUpdate(**ppu), None)


def _tw(*entries: tuple[int, Any, int]) -> Any:
    """``(network, credential, coin)`` entries."""
    from vibe.cardano.ledger.core.address import AccountAddress, AccountId
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.eras.conway.governance.procedures import TreasuryWithdrawals

    return TreasuryWithdrawals(
        {AccountAddress(n, AccountId(c)): Coin(v) for n, c, v in entries}, None
    )


def _hf(parent: str | None, major: int) -> Any:
    from vibe.cardano.ledger.core.base_types import ProtVer
    from vibe.cardano.ledger.eras.conway.governance.procedures import (
        GovPurposeId,
        HardForkInitiation,
    )

    return HardForkInitiation(
        None if parent is None else GovPurposeId(gid(parent)), ProtVer(major, 0)
    )


def _nc(parent: str | None = None) -> Any:
    from vibe.cardano.ledger.eras.conway.governance.procedures import GovPurposeId, NoConfidence

    return NoConfidence(None if parent is None else GovPurposeId(gid(parent)))


def _uc(parent: str | None, remove: set[Any], add: dict[Any, int], t: Fraction) -> Any:
    from vibe.cardano.ledger.eras.conway.governance.procedures import (
        GovPurposeId,
        UpdateCommittee,
    )

    return UpdateCommittee(
        None if parent is None else GovPurposeId(gid(parent)),
        frozenset(remove),
        dict(add),
        _ui(t.numerator, t.denominator),
    )


def _const(parent: str | None, tag: str) -> Any:
    from vibe.cardano.ledger.eras.conway.governance.procedures import (
        Anchor,
        Constitution,
        GovPurposeId,
        NewConstitution,
    )

    return NewConstitution(
        None if parent is None else GovPurposeId(gid(parent)),
        Constitution(Anchor(f"https://vibe.example/c/{tag}", h32("constitution", 1)), None),
    )


def _info() -> Any:
    from vibe.cardano.ledger.eras.conway.governance.procedures import InfoAction

    return InfoAction()


def _cc(n: int) -> Any:
    from vibe.cardano.ledger.core.coin import CompactCoin

    return CompactCoin(n)


def _case_mixed() -> list[P]:
    from vibe.cardano.ledger.eras.conway.governance.procedures import Vote

    t = 3_000_000 * ADA  # 60% of the 5M ada moved to the treasury
    return [
        P("pc1", _pc(None, cpp_key_deposit=_cc(500_000))),
        P("pc2", _pc("pc1", cpp_n_opt=100)),
        P("pc3", _pc(None, cpp_pool_deposit=_cc(1))),
        P("pc4", _pc("pc2", cpp_max_tx_size=20_000), spo="yn.", expires_after=1),
        P("pc5", _pc("pc2", cpp_max_b_h_size=1_200), spo="yy."),
        P("pc6", _pc("pc5", cpp_gov_action_deposit=_cc(2 * ADA)), spo="yyy"),
        P("tw1", _tw((0, X, t))),
        P("tw2", _tw((0, Y, t)), expires_after=2),
        P("tw3", _tw((0, X, 5 * ADA), (1, X, 7 * ADA), (0, Z, 1 * ADA))),
        P("tw4", _tw((0, Z, 1 * ADA)), cc="nyyy"),
        P("tw6", _tw((0, Z, 2 * ADA)), cc="yynn"),
        P(
            "tw5",
            _tw((0, Z, 1 * ADA)),
            drep="yna.",
            extra_drep_votes={D_EXPIRED: Vote.VOTE_YES},
        ),
        P("ia1", _info(), drep="yyyy", spo="yyy", expires_after=2),
        P("ia2", _info(), drep="yyyy", spo="yyy", expires_after=3),
    ]


def _case_no_confidence() -> list[P]:
    return [
        P("nc1", _nc(), cc="....", drep="y..n", spo="..y"),
        P("nc2", _nc(), cc="....", drep="yyy.", spo="yyy"),
        P("uc1", _uc(None, set(), {M[8]: 40}, Fraction(1, 2)), spo="yyy"),
        P("pc1", _pc(None, cpp_key_deposit=_cc(500_000))),
        P("tw1", _tw((0, X, 1 * ADA)), expires_after=1),
    ]


def _case_update_committee() -> list[P]:
    return [
        P("uc1", _uc(None, set(), {M[8]: EPOCH + 61}, Fraction(1, 2)), spo="yyy"),
        P(
            "uc2",
            _uc(None, {M[6]}, {M[8]: 40, M[1]: 45}, Fraction(3, 5)),
            spo="yy.",
        ),
        P("nc1", _const(None, "after-committee")),
    ]


def _case_constitution() -> list[P]:
    return [
        P("c1", _const(None, "one")),
        P("hf1", _hf(None, 11), spo="yyy"),
    ]


def _case_hard_fork() -> list[P]:
    return [
        P("hf1", _hf(None, 11), spo="y.."),
        P("hf2", _hf(None, 11), spo="yy."),
        P("hf3", _hf(None, 11), spo="yyy"),
        P("pc1", _pc(None, cpp_key_deposit=_cc(500_000))),
    ]


def _case_committee_too_small() -> list[P]:
    return [
        P("pc1", _pc(None, cpp_key_deposit=_cc(500_000))),
        P("tw1", _tw((0, X, 1 * ADA))),
        P("ia1", _info(), drep="yyy.", spo="yyy"),
    ]


def _case_committee_too_small_update() -> list[P]:
    return [
        P("uc1", _uc(None, set(), {M[8]: 40}, Fraction(1, 2)), spo="yyy", drep="yyyy"),
    ]


def _case_no_committee() -> list[P]:
    return [
        P("pc1", _pc(None, cpp_key_deposit=_cc(500_000)), cc="...."),
        P("tw1", _tw((0, X, 1 * ADA)), cc="....", expires_after=2),
        P("ia1", _info(), cc="....", drep="yyy.", spo="yyy"),
    ]


def _case_elect_committee() -> list[P]:
    return [
        P(
            "uc1",
            _uc(None, set(), {M[1]: 40, M[2]: 40, M[3]: 40}, Fraction(2, 3)),
            cc="....",
            spo="yy.",
            drep="yy..",
        ),
    ]


def _case_bootstrap() -> list[P]:
    return [
        P("hf1", _hf(None, 10), spo="y.."),
        P("pc1", _pc(None, cpp_max_b_h_size=1_200), spo="y..", drep="...."),
        P("tw1", _tw((0, X, 1 * ADA)), drep="nnn."),
        P("ia1", _info(), drep="yyy.", spo="yyy"),
    ]


def _case_zero_thresholds() -> list[P]:
    return [
        P("pc1", _pc(None, cpp_key_deposit=_cc(500_000)), cc="nnnn", drep="yy.."),
        P("tw1", _tw((0, X, 1 * ADA)), cc="....", drep="nnnn"),
    ]


D_EDGE = _kc("drep-edge")


def _case_edges() -> list[P]:
    from vibe.cardano.ledger.eras.conway.governance.procedures import Vote

    return [
        P(
            "tw1",
            _tw((0, X, 1 * ADA)),
            cc="yyn.",
            drep="ynn.",
            extra_drep_votes={D_EDGE: Vote.VOTE_YES},
        ),
    ]


def _edge_creds() -> dict[Any, Any]:
    from vibe.cardano.ledger.core.state.cert_state import CommitteeHotCredential

    return {M[i]: CommitteeHotCredential(H[i]) for i in (1, 2, 3)}


def _case_word64() -> list[P]:
    from vibe.cardano.ledger.eras.conway.governance.procedures import Vote

    yes = {c: Vote.VOTE_YES for c in D_W64}
    return [
        P("tw1", _tw((0, X, 1 * ADA)), drep="n...", extra_drep_votes=yes),
    ]


_W64_STAKE = (1 << 63) + 1_000_000 * ADA

CASES: dict[str, Case] = {
    "mixed": Case(
        _case_mixed(),
        expect_enacted=["pc1", "pc2", "pc5", "tw1", "tw3", "tw6"],
        expect_expired=["pc4", "tw2", "ia1"],
    ),
    "no_confidence": Case(
        _case_no_confidence(),
        no_confidence_stake=20_000_000 * ADA,
        expect_enacted=["nc1"],
        expect_expired=["tw1"],
    ),
    "update_committee": Case(_case_update_committee(), expect_enacted=["uc2"]),
    "constitution": Case(_case_constitution(), expect_enacted=["c1"]),
    "hard_fork": Case(_case_hard_fork(), expect_enacted=["hf2"]),
    "committee_too_small": Case(
        _case_committee_too_small(), pparams=lambda pp: imp_pparams(pp, min_size=5)
    ),
    "committee_too_small_update": Case(
        _case_committee_too_small_update(),
        pparams=lambda pp: imp_pparams(pp, min_size=5),
        expect_enacted=["uc1"],
    ),
    "no_committee": Case(_case_no_committee(), committee=None, expect_expired=["tw1"]),
    "elect_committee": Case(_case_elect_committee(), committee=None, expect_enacted=["uc1"]),
    "bootstrap": Case(
        _case_bootstrap(),
        pparams=lambda pp: imp_pparams(pp, major=9, min_size=5),
        expect_enacted=["pc1", "tw1"],
    ),
    "zero_thresholds": Case(
        _case_zero_thresholds(),
        committee=committee(Fraction(0)),
        pparams=lambda pp: imp_pparams(
            pp,
            cpp_d_rep_voting_thresholds=dataclasses.replace(
                imp_pparams(pp).cpp_d_rep_voting_thresholds, dvt_treasury_withdrawal=_ui(0, 1)
            ),
        ),
        expect_enacted=["pc1", "tw1"],
    ),
    "edges": Case(
        _case_edges(),
        committee=committee(members={M[1]: EPOCH, M[2]: 50, M[3]: 50}),
        creds=_edge_creds(),
        dreps={D_EDGE: EPOCH},
        extra={_kc("edge-acct"): (30_000_000 * ADA, "edge")},
        expect_enacted=["tw1"],
    ),
    "word64": Case(
        _case_word64(),
        dreps={D_W64[0]: 100, D_W64[1]: 100},
        extra={_kc("w64-acct", 1): (_W64_STAKE, 0), _kc("w64-acct", 2): (_W64_STAKE, 1)},
    ),
}


# ---------------------------------------------------------------------------
# Building the state
# ---------------------------------------------------------------------------


def sorted_dreps(nes: Any) -> list[Any]:
    """The devnet's three DReps (``D_A``, ``D_B``, ``D_C``), in ``Ord``."""
    from vibe.cardano.ledger.core.state_codec import cred_ord

    added = {D_EXPIRED, D_EDGE, *D_W64}
    dreps = nes.nes_es.es_l_state.ls_cert_state.vstate.vs_dreps
    out = sorted((c for c in dreps if c not in added), key=cred_ord)
    assert len(out) == 3
    return out


def sorted_pools(nes: Any) -> list[Any]:
    return sorted(nes.nes_es.es_l_state.ls_cert_state.pstate.ps_stake_pools)


def proposals_of(name: str, nes: Any) -> list[Any]:
    """The case's typed ``GovActionState``s, in submission order.

    ``nes`` is the source snapshot or the ticked state (same DReps and pools).
    """
    case = CASES[name]
    return [gov_action_state(p, sorted_dreps(nes), sorted_pools(nes)) for p in case.proposals]


def typed_proposals(name: str, nes: Any, roots: Any = None) -> Any:
    """The case's ``Proposals`` forest (``proposalsAddAction`` in order)."""
    from vibe.cardano.ledger.eras.conway.governance.proposals import (
        empty_proposals,
        proposals_add_action,
    )

    props = empty_proposals() if roots is None else roots
    for gas in proposals_of(name, nes):
        nxt = proposals_add_action(gas, props)
        assert nxt is not None, gas.gas_id
        props = nxt
    return props


def list_fields(raw: bytes, n: int | None = None) -> list[bytes]:
    """The top-level item slices of the CBOR list ``raw`` (definite length)."""
    from vibe.cardano.binary.decoder import VersionedDecoder

    d = VersionedDecoder(raw, 9)
    m = d.decode_list_len()
    assert n is None or m == n, (m, n)
    out: list[bytes] = []
    for _ in range(m):
        s = d.offset()
        d.decode_term()
        out.append(raw[s : d.offset()])
    assert d.offset() == len(raw)
    return out


def _list(items: list[bytes]) -> bytes:
    assert len(items) < 24
    return bytes([0x80 + len(items)]) + b"".join(items)


def _enc_committee(c: Any) -> bytes:
    from vibe.cardano.ledger.eras.conway.governance import _wire
    from vibe.cardano.ledger.eras.conway.governance.state import encode_committee

    return _wire.enc_strict_maybe(c, encode_committee)


def edit_gov_raw(gov_raw: bytes, name: str, nes: Any) -> bytes:
    """The ``ConwayGovState`` with the case's proposals, committee and parameters."""
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.ledger.core.state.governance import NoPParamsUpdate, encode_future_pparams
    from vibe.cardano.ledger.eras.conway.governance.proposals import encode_proposals
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

    case = CASES[name]
    f = list_fields(gov_raw, 7)
    roots, omap = list_fields(f[0], 2)
    assert omap == b"\x80", "the source snapshot has no proposals"
    with standin_account_address():
        props = encode_proposals(typed_proposals(name, nes))
    assert props[1 : 1 + len(roots)] == roots  # no roots: every purpose's root is SNothing
    f[0] = props
    f[1] = _enc_committee(case.committee)
    cur = ConwayPParams.decode(VersionedDecoder(f[3], 10))
    f[3] = case.pparams(cur).to_cbor()
    f[5] = encode_future_pparams(NoPParamsUpdate(), lambda pp: pp.to_cbor())
    # DRComplete [snapshot, [enactState, enacted, expired, delayed]]: the committee
    snap, rs = list_fields(f[6], 2)
    es, enacted, expired, delayed = list_fields(rs, 4)
    assert (enacted, expired) == (b"\x80", b"\xd9\x01\x02\x80")
    es_f = list_fields(es, 7)
    es_f[0] = _enc_committee(case.committee)
    f[6] = _list([snap, _list([_list(es_f), enacted, expired, delayed])])
    return _list(f)


def _edit(nes: Any, name: str) -> Any:
    """The shared world and the case's accounts, DReps, hot keys and treasury."""
    from vibe.cardano.ledger.core.coin import Coin, CompactCoin
    from vibe.cardano.ledger.core.credential import KeyHashObj
    from vibe.cardano.ledger.core.state.cert_state import CommitteeState
    from vibe.cardano.ledger.eras.conway.state.account import ConwayAccounts, ConwayAccountState
    from vibe.cardano.ledger.eras.conway.state.stake import ConwayInstantStake
    from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
    from vibe.cardano.ledger.eras.conway.tx_cert import (
        DRepAlwaysAbstain,
        DRepAlwaysNoConfidence,
        DRepKeyHash,
        DRepScriptHash,
    )

    case = CASES[name]
    es = nes.nes_es
    ls = es.es_l_state
    cs = ls.ls_cert_state
    us = ls.ls_utxo_state
    parts: dict[str, Any] = {
        "accounts": dict(cs.dstate.ds_accounts.ca_states),
        "instant": dict(us.utxos_instant_stake.cis_credential_stake),
        "dreps": dict(cs.vstate.vs_dreps),
        "pools": dict(cs.pstate.ps_stake_pools),
    }

    def drep_of(c: Any) -> Any:
        return (
            DRepKeyHash(c.key_hash) if isinstance(c, KeyHashObj) else DRepScriptHash(c.script_hash)
        )

    def add(cred: Any, stake: int, drep: Any) -> None:
        _delegate(
            parts, cred, ConwayAccountState(CompactCoin(0), CompactCoin(400_000), None, drep)
        )
        if stake:
            parts["instant"][cred] = CompactCoin(stake)

    for c, expiry in {D_EXPIRED: 2, **case.dreps}.items():
        parts["dreps"][c] = DRepState(expiry, None, CompactCoin(1_000_000), frozenset())
    add(_kc("acct-expired"), 30_000_000 * ADA, drep_of(D_EXPIRED))
    add(_kc("acct-abstain"), 20_000_000 * ADA, DRepAlwaysAbstain())
    add(_kc("acct-no-confidence"), case.no_confidence_stake, DRepAlwaysNoConfidence())
    for cred, (stake, which) in case.extra.items():
        add(cred, stake, drep_of(D_EDGE if which == "edge" else D_W64[which]))
    pools = sorted(parts["pools"])
    for pool, drep in zip(pools[:2], (DRepAlwaysNoConfidence(), DRepAlwaysAbstain()), strict=True):
        add(parts["pools"][pool].sps_account_id.credential, 0, drep)

    vs = dataclasses.replace(
        cs.vstate,
        vs_dreps=parts["dreps"],
        vs_committee_state=CommitteeState(
            ({} if case.committee is None else committee_creds())
            if case.creds is None
            else case.creds
        ),
    )
    cs2 = dataclasses.replace(
        cs,
        conway_cert_d_state=dataclasses.replace(
            cs.dstate, ds_accounts=ConwayAccounts(parts["accounts"])
        ),
        conway_cert_v_state=vs,
        conway_cert_p_state=dataclasses.replace(cs.pstate, ps_stake_pools=parts["pools"]),
    )
    gov = dataclasses.replace(
        us.utxos_gov_state, raw=edit_gov_raw(us.utxos_gov_state.raw, name, nes)
    )
    us2 = dataclasses.replace(
        us, utxos_gov_state=gov, utxos_instant_stake=ConwayInstantStake(parts["instant"])
    )
    cas = es.es_chain_account_state
    cas2 = dataclasses.replace(
        cas,
        cas_treasury=cas.cas_treasury + Coin(TREASURY_SHIFT),
        cas_reserves=cas.cas_reserves - Coin(TREASURY_SHIFT),
    )
    ls2 = dataclasses.replace(ls, ls_utxo_state=us2, ls_cert_state=cs2)
    return dataclasses.replace(
        nes, nes_es=dataclasses.replace(es, es_l_state=ls2, es_chain_account_state=cas2)
    )


def case_snapshot(name: str, work: Path) -> Path:
    """The devnet snapshot with case ``name``'s state spliced into its ``state`` file."""
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec

    src = _snapshot_dir()
    data = (src / "state").read_bytes()
    s, e = nes_span(data)
    nes = nes_codec.decode_new_epoch_state(data[s:e], nes_codec.CONWAY)
    new_nes = nes_codec.encode_new_epoch_state(_edit(nes, name), nes_codec.CONWAY)
    data = data[:s] + new_nes + data[e:]
    tables = (src / "tables").read_bytes()
    d = work / name / src.name
    d.mkdir(parents=True)
    (d / "state").write_bytes(data)
    (d / "tables").write_bytes(tables)
    meta = json.loads((src / "meta").read_text())
    meta["checksum"] = zlib.crc32(f"{zlib.crc32(data)}{zlib.crc32(tables)}".encode())
    (d / "meta").write_text(json.dumps(meta))
    return d


def run(image: str = DEFAULT_IMAGE) -> tuple[list[dict[str, Any]], str]:
    """Load, tick and read back every case; returns the rows and the image ID."""
    rows: list[dict[str, Any]] = []
    config = DEVNET / "env/configuration.yaml"
    with tempfile.TemporaryDirectory(prefix="vibe-ratify-") as tmp:
        work = Path(tmp)
        snaps = {name: case_snapshot(name, work) for name in CASES}
        with SubprocessLedgerOracle(image=image, mounts=[str(work), str(DEVNET)]) as o:
            iid = o.image_id
            for name, snap in snaps.items():
                sid = o.load_snapshot(str(snap), str(config))
                tid = o.tick(sid, TICK_SLOT)
                nes = o.digests_detailed(tid, nes=True)["nes_cbor"]
                rows.append({"case": name, "tick_slot": TICK_SLOT, "nes_cbor": nes})
                o.drop_state(tid)
                o.drop_state(sid)
    assert iid is not None
    return rows, iid


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="compare the frozen vectors")
    ap.add_argument("--image", default=DEFAULT_IMAGE)
    args = ap.parse_args(argv)
    rows, iid = run(args.image)
    if args.check:
        frozen = [json.loads(line) for line in OUT.read_text().splitlines()]
        if frozen != rows:
            print("RATIFY vectors differ from the oracle", file=sys.stderr)
            return 1
        print(f"{len(rows)} vectors agree with the oracle ({iid})")
        return 0
    require_freezable(iid)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    META.write_text(
        json.dumps(
            {
                "oracle": {
                    "image_id": iid,
                    "target": "cardano-node 11.2.4",
                    "ops": ["load_snapshot", "tick", "digests"],
                },
                "source_snapshot": str(_snapshot_dir().relative_to(REPO)),
                "tick_slot": TICK_SLOT,
                "cases": [r["case"] for r in rows],
                "generator": "python -m vibe.tools.oracle.ratify_vectors",
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    print(f"wrote {len(rows)} vectors with {iid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
