"""The conway Imp ``RATIFY`` and ``ENACT`` specs, transcribed at the rule level (M7.4.17).

Sources (cardano-ledger 8af7a3a9, ``eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/``):
``RatifySpec.hs`` and ``EnactSpec.hs``. The Imp specs drive whole transactions and epoch
boundaries; vibe's GOV rule (proposals and votes arriving in transactions) and HARDFORK
are not ported yet, so each case is transcribed where its claim lives: the state the
transactions build (a committee and its hot keys, pools and their stake, DReps and
their stake, the proposals and votes) is set up directly, and RATIFY runs over it as
the DRep pulser runs it at each boundary (``reorderActions`` of the proposals,
Internal.hs:549-550). :func:`epochs` repeats that per epoch, carrying the enact state
forward and dropping enacted and expired proposals, as EPOCH does (Epoch.hs:296-376).
Each test names its Imp case and lines. The stake is the case's (Imp's own genesis
pools and DReps are left out where the case's ratios do not depend on them).

``futurePParams`` (EnactSpec.hs:271-291) runs on the 11.2.4 ledger's ticked
``hard_fork`` ratify vector, through vibe's TICK and HARDFORK. The ``Active voting
stake`` cases (RatifySpec.hs:764-1283), which need the pulser's stake distributions, are
in ``test_ratify_active_voting_stake.py`` (M7.4.16b, VNODE-662), run through EPOCH and the
DRep pulser. Here the proposals and votes are written into the state directly; the
parts of a case that check GOV itself (that a proposal or vote is recorded, the
bootstrap-phase proposal failures) are GOV's, transcribed with GovSpec (M7.4.12,
``test_gov_spec_imp.py``). The ``Committee members
can serve full `CommitteeMaxTermLength``` cases (RatifySpec.hs:1852-2026) run through GOV,
GOVCERT and EPOCH in ``test_ratify_committee_max_term_imp.py``.
"""

from __future__ import annotations

import dataclasses
import json
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

import pytest

from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import (
    EpochInterval,
    NonNegativeInterval,
    ProtVer,
    unsafe_non_zero,
)
from vibe.cardano.ledger.core.coin import Coin, CoinPerByte, CompactCoin
from vibe.cardano.ledger.core.state.cert_state import (
    CommitteeHotCredential,
    CommitteeMemberResigned,
)
from vibe.cardano.ledger.eras.conway.governance.enact import (
    EnactState,
    RatifyEnv,
    RatifySignal,
    RatifyState,
    VotingStakePoolDistr,
    reorder_actions,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    GovActionId,
    GovPurposeId,
    HardForkInitiation,
    NewConstitution,
    NoConfidence,
    ParameterChange,
    TreasuryWithdrawals,
    UpdateCommittee,
    Vote,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import GovActionState, GovRelation
from vibe.cardano.ledger.eras.conway.governance.state import Committee
from vibe.cardano.ledger.eras.conway.pparams import PParamsUpdate
from vibe.cardano.ledger.eras.conway.rules.enact import EnactSignal, enactment_transition
from vibe.cardano.ledger.eras.conway.rules.ratify import (
    committee_accepted,
    drep_accepted,
    drep_accepted_ratio,
    ratify_transition,
    spo_accepted,
    spo_accepted_ratio,
)
from vibe.cardano.ledger.eras.conway.state.account import ConwayAccountState
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
from vibe.cardano.ledger.eras.conway.tx_cert import DRepAlwaysAbstain, DRepAlwaysNoConfidence

from ..shelley._boundary import globals_, params, pool_state, vrf
from . import _ratify as g

pytestmark = pytest.mark.unit

YES, NO, ABSTAIN = Vote.VOTE_YES, Vote.VOTE_NO, Vote.ABSTAIN
POST, BOOT = 10, 9  # ``whenPostBootstrap`` / ``whenBootstrap``

# ---------------------------------------------------------------------------
# The world the Imp transactions build, and RATIFY over it
# ---------------------------------------------------------------------------


def cold(i: int) -> Any:
    return g.kcred(i, tag=2)


def hot(i: int) -> Any:
    return g.kcred(i, tag=3)


def drep(i: int) -> Any:
    return g.kcred(i, tag=4)


def pool(i: int) -> Any:
    return g.pool_id(i)


def acct(i: int) -> AccountAddress:
    return AccountAddress(0, AccountId(g.kcred(i, tag=5)))


@dataclass
class World:
    """The ledger state RATIFY reads: the enact state and the pulser's ``RatifyEnv``.

    ``members`` and ``threshold`` are the committee (``None``: ``SNothing``); ``hot``
    maps a cold credential to its hot one (``None``: resigned); ``pools`` and ``dreps``
    are voting stake; ``pool_drep`` is a pool reward account's DRep delegation (the
    default vote); every credential DRep is registered and active.
    """

    epoch: int = 0
    major: int = POST
    pp: dict[str, Any] = field(default_factory=dict)
    members: dict[Any, int] | None = field(default_factory=dict)
    threshold: Fraction = Fraction(1)
    hot: dict[Any, Any] = field(default_factory=dict)
    pools: dict[Any, int] = field(default_factory=dict)
    pool_drep: dict[Any, Any] = field(default_factory=dict)
    dreps: dict[Any, int] = field(default_factory=dict)
    treasury: int = 0
    prev: GovRelation[GovPurposeId | None] = g.NO_PREV
    es: EnactState | None = None

    def enact_state(self) -> EnactState:
        if self.es is not None:
            return self.es
        committee = (
            None if self.members is None else Committee(dict(self.members), g.ui(self.threshold))
        )
        return g.enact_state(
            committee=committee,
            pp=g.pparams(self.major, **self.pp),
            treasury=self.treasury,
            prev=self.prev,
        )

    def env(self) -> RatifyEnv:
        stake_pools = {}
        accounts = {}
        for i, p in enumerate(sorted(self.pools)):
            reward = g.kcred(i, tag=8)
            stake_pools[p] = pool_state(params(p, vrf(i % 250), reward), 0, ())
            if p in self.pool_drep:
                accounts[reward] = ConwayAccountState(
                    CompactCoin(0), CompactCoin(0), None, self.pool_drep[p]
                )
        distr = {}
        for d, s in self.dreps.items():
            distr[
                d if isinstance(d, (DRepAlwaysAbstain, DRepAlwaysNoConfidence)) else g.drep_of(d)
            ] = s
        dstate = {
            d: DRepState(10_000, None, CompactCoin(0), frozenset())
            for d in self.dreps
            if not isinstance(d, (DRepAlwaysAbstain, DRepAlwaysNoConfidence))
        }
        creds = {
            c: (CommitteeMemberResigned(None) if h is None else CommitteeHotCredential(h))
            for c, h in self.hot.items()
        }
        return dataclasses.replace(
            g.ratify_env(
                epoch=self.epoch, committee_state=creds, drep_distr=distr, drep_state=dstate
            ),
            re_voting_stake_pool_distr=VotingStakePoolDistr(
                {p: CompactCoin(s) for p, s in self.pools.items()},
                unsafe_non_zero(Coin(max(sum(self.pools.values()), 1))),
            ),
            re_stake_pools=stake_pools,
            re_accounts=accounts,
        )


def prop(
    i: int,
    action: Any,
    *,
    cc: Sequence[Any] | Mapping[Any, Vote] = (),
    dreps: Sequence[Any] | Mapping[Any, Vote] = (),
    spos: Sequence[Any] | Mapping[Any, Vote] = (),
    proposed_in: int = 0,
    lifetime: int = 30,
    idx: int = 0,
) -> GovActionState:
    """A proposal with its votes (a sequence of voters votes yes)."""

    def votes(v: Sequence[Any] | Mapping[Any, Vote]) -> dict[Any, Vote]:
        return dict(v) if isinstance(v, Mapping) else dict.fromkeys(v, YES)

    gas = g.gas(
        i,
        action,
        cc=votes(cc),
        drep=votes(dreps),
        spo=votes(spos),
        proposed_in=proposed_in,
        expires_after=proposed_in + lifetime,
    )
    if idx:
        gas = dataclasses.replace(gas, gas_id=GovActionId(gas.gas_id.tx_id, idx))
    return gas


def ratify(w: World, proposals: Sequence[GovActionState]) -> RatifyState:
    """RATIFY as the DRep pulser runs it (``reorderActions``, Internal.hs:549-550)."""
    st = RatifyState(w.enact_state(), (), frozenset(), False)
    return ratify_transition(
        globals_(), w.env(), st, RatifySignal(tuple(reorder_actions(proposals)))
    )


def epochs(
    w: World, proposals: Sequence[GovActionState], n: int
) -> tuple[World, list[GovActionState], list[RatifyState]]:
    """``n`` boundaries: RATIFY, then the enactment EPOCH applies (treasury withdrawals,
    the enacted and expired proposals removed), the next epoch's RATIFY over the rest.
    """
    props = list(proposals)
    out = []
    for _ in range(n):
        es0 = w.enact_state()
        rs = ratify(w, props)
        out.append(rs)
        es = rs.rs_enact_state
        paid = sum(c.un_coin for c in es.ens_withdrawals.values())
        w = dataclasses.replace(
            w,
            epoch=w.epoch + 1,
            es=dataclasses.replace(
                es, ens_treasury=Coin(es0.ens_treasury.un_coin - paid), ens_withdrawals={}
            ),
        )
        gone = {x.gas_id for x in rs.rs_enacted} | set(rs.rs_expired)
        props = [p for p in props if p.gas_id not in gone]
    return w, props, out


def enacted(rs: RatifyState) -> list[GovActionId]:
    return [x.gas_id for x in rs.rs_enacted]


def ids(*props: GovActionState) -> list[GovActionId]:
    return [p.gas_id for p in props]


def pid(p: GovActionState) -> GovPurposeId:
    return GovPurposeId(p.gas_id)


def ppu(**kw: Any) -> PParamsUpdate:
    return PParamsUpdate(**kw)


def pc(prev: GovActionState | None, **kw: Any) -> ParameterChange:
    return ParameterChange(None if prev is None else pid(prev), ppu(**kw), None)


def uc(
    prev: GovActionState | None, remove: Any, add: Mapping[Any, int], t: Fraction
) -> UpdateCommittee:
    return UpdateCommittee(
        None if prev is None else pid(prev), frozenset(remove), dict(add), g.ui(t)
    )


def constitution(prev: GovActionState | None, n: int = 1) -> NewConstitution:
    from vibe.cardano.ledger.eras.conway.governance.procedures import Anchor, Constitution

    return NewConstitution(
        None if prev is None else pid(prev), Constitution(Anchor(f"c{n}", bytes(32)), None)
    )


def hard_fork(prev: GovActionState | None = None, major: int = POST + 1) -> HardForkInitiation:
    return HardForkInitiation(None if prev is None else pid(prev), ProtVer(major, 0))


def tw(*pairs: tuple[AccountAddress, int]) -> TreasuryWithdrawals:
    return TreasuryWithdrawals({a: Coin(c) for a, c in pairs}, None)


def fee(n: int) -> CoinPerByte:
    return CoinPerByte(CompactCoin(n))


def initial(major: int = POST, **kw: Any) -> World:
    """Imp's genesis committee (two members, threshold 1, expiry start + 15,
    ImpTest.hs:255-263) with hot keys registered (``registerInitialCommittee``,
    ImpTest.hs:380-387), and the Imp governance parameters (ImpTest.hs:272-300).
    """
    w = World(
        major=major, members={cold(1): 15, cold(2): 15}, hot={cold(1): hot(1), cold(2): hot(2)}
    )
    return dataclasses.replace(w, **kw)


CC = [hot(1), hot(2)]

# ---------------------------------------------------------------------------
# EnactSpec
# ---------------------------------------------------------------------------


def test_enact_treasury_withdrawals_modify_enact_state() -> None:
    """``Modify EnactState as expected`` (EnactSpec.hs:67-106)."""
    es = g.enact_state(treasury=1000)
    a1, a2 = acct(1), acct(2)
    es1 = enactment_transition(es, EnactSignal(g.gid(1), tw((a1, 666))))
    assert dict(es1.ens_withdrawals) == {a1.account_id.credential: Coin(666)}
    es2 = enactment_transition(es1, EnactSignal(g.gid(2), tw((a1, 111), (a2, 222))))
    assert dict(es2.ens_withdrawals) == {
        a1.account_id.credential: Coin(777),
        a2.account_id.credential: Coin(222),
    }
    assert es2.ens_treasury == Coin(1)


def _values_exceeding(rng: random.Random, val: int, n: int) -> list[int]:
    """``genValuesExceeding`` (EnactSpec.hs:182-188)."""
    pcts = [rng.randint(1, 100) for _ in range(n - 1)]
    tot = sum(pcts)
    amounts = [-((-x * val) // tot) for x in pcts]  # ceiling
    min_needed = max(0, val - sum(amounts) + 1)
    return [rng.randint(min_needed, val + 1), *amounts]


@pytest.mark.parametrize("seed", range(8))
@pytest.mark.parametrize(
    "limit", [None, 2**64 - 1], ids=["exceeding-treasury", "exceeding-word64"]
)
def test_enact_withdrawals_exceeding_in_a_single_proposal(seed: int, limit: int | None) -> None:
    """``Withdrawals exceeding treasury submitted in a single proposal`` (EnactSpec.hs:108-128)
    and ``... exceeding maxBound Word64 ...`` (EnactSpec.hs:130-138): nothing is withdrawn.
    """
    rng = random.Random(seed)
    treasury = 5_000_000
    vals = _values_exceeding(rng, treasury if limit is None else limit, rng.randint(1, 10))
    w = World(
        treasury=treasury, members={cold(1): 50}, hot={cold(1): hot(1)}, dreps={drep(1): 1_000_000}
    )
    p = prop(1, tw(*((acct(i), v) for i, v in enumerate(vals))), cc=[hot(1)], dreps=[drep(1)])
    rs = ratify(w, [p])
    assert enacted(rs) == []
    assert rs.rs_enact_state.ens_withdrawals == {}


@pytest.mark.parametrize("seed", range(8))
def test_enact_withdrawals_exceeding_in_several_proposals(seed: int) -> None:
    """``Withdrawals exceeding treasury submitted in several proposals within the same
    epoch`` (EnactSpec.hs:140-182): each is paid while the treasury covers it.
    """
    rng = random.Random(seed)
    treasury = 5_000_000
    vals = _values_exceeding(rng, treasury, rng.randint(1, 10))
    w = World(
        treasury=treasury, members={cold(1): 50}, hot={cold(1): hot(1)}, dreps={drep(1): 1_000_000}
    )
    props = [
        prop(i + 1, tw((acct(i), v)), cc=[hot(1)], dreps=[drep(1)]) for i, v in enumerate(vals)
    ]
    w2, _, _ = epochs(w, props, 1)
    expected = treasury
    for v in vals:
        if expected >= v:
            expected -= v
    assert w2.enact_state().ens_treasury == Coin(expected)


def test_enact_hard_fork_initiation() -> None:
    """``HardForkInitiation`` (EnactSpec.hs:199-243): 2/3 of the DReps and of the SPOs."""
    w = initial(
        pp={
            "cpp_d_rep_voting_thresholds": dataclasses.replace(
                g.IMP_DREP, dvt_hard_fork_initiation=g.ui(Fraction(2, 3))
            ),
            "cpp_pool_voting_thresholds": dataclasses.replace(
                g.IMP_POOL, pvt_hard_fork_initiation=g.ui(Fraction(2, 3))
            ),
        },
        pools={pool(0): 22_000_000, pool(1): 22_000_000, pool(2): 22_000_000},
        dreps={drep(1): 11_000_000, drep(2): 11_000_000},
    )
    hf = hard_fork()
    assert enacted(ratify(w, [prop(1, hf, cc=CC, dreps=[drep(1)], spos=[pool(1)])])) == []
    assert enacted(ratify(w, [prop(1, hf, cc=CC, dreps=[drep(1), drep(2)], spos=[pool(1)])])) == []
    p = prop(1, hf, cc=CC, dreps=[drep(1), drep(2)], spos=[pool(1), pool(2)])
    rs = ratify(w, [p])
    assert enacted(rs) == ids(p)
    assert rs.rs_enact_state.ens_cur_pparams.cpp_protocol_version == ProtVer(POST + 1, 0)
    assert rs.rs_enact_state.ens_prev_gov_action_ids.gr_hard_fork == pid(p)
    assert rs.rs_delayed


@pytest.mark.parametrize("major", [BOOT, POST])
def test_enact_hard_fork_without_drep_voting(major: int) -> None:
    """``HardForkInitiation without DRep voting`` (EnactSpec.hs:245-272)."""
    over: dict[str, Any] = {
        "cpp_pool_voting_thresholds": dataclasses.replace(
            g.IMP_POOL, pvt_hard_fork_initiation=g.ui(Fraction(2, 3))
        )
    }
    if major == POST:
        over["cpp_d_rep_voting_thresholds"] = dataclasses.replace(
            g.IMP_DREP, dvt_hard_fork_initiation=g.ui(0)
        )
    w = initial(
        major, pp=over, pools={pool(0): 22_000_000, pool(1): 22_000_000, pool(2): 22_000_000}
    )
    hf = hard_fork(major=major + 1)
    assert enacted(ratify(w, [prop(1, hf, cc=CC, spos=[pool(1)])])) == []
    p = prop(1, hf, cc=CC, spos=[pool(1), pool(2)])
    assert enacted(ratify(w, [p])) == ids(p)


def test_enact_future_pparams() -> None:
    """``futurePParams`` (EnactSpec.hs:271-291): a hard fork ratified at a boundary is
    predicted as the future parameters at the point of no return, and the next boundary
    makes it the protocol version.

    The Imp case submits the hard fork, has the committee and two of three equal pools
    vote yes (pool threshold 2/3, DRep threshold ``def``), then ``passEpoch``,
    ``advanceToPointOfNoReturn``, ``passEpoch``. Here the first ``passEpoch`` is the
    11.2.4 ledger's: the ``hard_fork`` ratify vector is the devnet state Haskell ticked
    into epoch 3, whose pulser ratified ``hf2`` (10 to 11, two of three pools yes). From
    it vibe's TICK does the rest: past the point of no return (on the devnet it is
    before the epoch's first slot, so the next slot) the prediction is solid and holds
    version 11 (Tick.hs:148-155, ``solidifyNextEpochPParams``), and the tick into epoch 4
    rotates it in (Epoch.hs:327, ``nextEpochPParams``) and runs HARDFORK.

    The vector's own pulser is Haskell's ``DRComplete`` and its future parameters are
    Haskell's forced prediction (the encoder forces both, Governance.hs:150-155). So that
    the hard fork comes from vibe's RATIFY, both are replaced first: the pulser by vibe's
    fresh ``DRPulsing`` over the same state (``setFreshDRepPulsingState``,
    Governance.hs:484-519, with ``rules.ratify.ratify_transition``) and the prediction by
    vibe's lazy ``predictFuturePParams`` over it (Governance.hs:300-327). The prediction
    the tick solidifies must equal Haskell's.
    """
    from vibe.cardano.ledger.core.state.governance import (
        DefinitePParamsUpdate,
        PotentialPParamsUpdate,
    )
    from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
        DRComplete,
        DRPulsing,
        fresh_drep_pulser,
    )
    from vibe.cardano.ledger.eras.conway.governance.state import predict_future_pparams
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
    from vibe.cardano.ledger.eras.shelley.api.validation import apply_tick_no_events

    from ..shelley._boundary import ROOT, devnet_globals
    from .test_hard_fork import _typed_with_versions

    vectors = ROOT / "tests/conformance/vectors/ledger/ratify/ticked.oracle.jsonl"
    rows = [json.loads(line) for line in vectors.read_text().splitlines()]
    row = next(r for r in rows if r["case"] == "hard_fork")
    nes = _typed_with_versions(
        nes_codec.decode_new_epoch_state(bytes.fromhex(row["nes_cbor"]), nes_codec.CONWAY)
    )
    assert (nes.nes_el, row["tick_slot"]) == (3, 1500)

    def gov(n: Any) -> Any:
        return n.nes_es.es_l_state.ls_utxo_state.utxos_gov_state

    assert gov(nes).cgs_cur_pparams.cpp_protocol_version == ProtVer(10, 0)
    haskell = gov(nes)
    assert isinstance(haskell.cgs_drep_pulsing_state, DRComplete)
    assert isinstance(haskell.cgs_future_pparams, PotentialPParamsUpdate)
    haskell_future = haskell.cgs_future_pparams.pparams
    assert haskell_future is not None
    es, ls = nes.nes_es, nes.nes_es.es_l_state
    pulser = fresh_drep_pulser(
        nes.nes_el,
        es.es_snapshots.ss_stake_mark_pool_distr,
        es,
        devnet_globals(1500),
        ratify_transition,
    )
    mine = predict_future_pparams(
        dataclasses.replace(
            haskell,
            cgs_drep_pulsing_state=DRPulsing(pulser),
            cgs_future_pparams=PotentialPParamsUpdate(None),
        )
    )
    us = dataclasses.replace(ls.ls_utxo_state, utxos_gov_state=mine)
    es = dataclasses.replace(es, es_l_state=dataclasses.replace(ls, ls_utxo_state=us))
    nes = dataclasses.replace(nes, nes_es=es)
    vrf_before = dict(ls.ls_cert_state.pstate.ps_vrf_key_hashes)
    # advanceToPointOfNoReturn: the solidified prediction is vibe's RATIFY's, and Haskell's
    solid = apply_tick_no_events(devnet_globals(1500), nes, 1501)
    future = gov(solid).cgs_future_pparams
    assert isinstance(future, DefinitePParamsUpdate)
    assert future.pparams == haskell_future
    assert future.pparams.cpp_protocol_version == ProtVer(11, 0)
    assert gov(solid).cgs_cur_pparams.cpp_protocol_version == ProtVer(10, 0)
    # passEpoch; getProtVer `shouldReturn` nextProtVer
    nxt = apply_tick_no_events(devnet_globals(1999), solid, 2000)
    assert nxt.nes_el == 4
    assert gov(nxt).cgs_cur_pparams.cpp_protocol_version == ProtVer(11, 0)
    # HARDFORK at major 11 ran (oldPopulateVRFKeyHashes, HardFork.hs:105-118)
    ps = nxt.nes_es.es_l_state.ls_cert_state.pstate
    added = len(ps.ps_stake_pools) + len(ps.ps_future_stake_pool_params)
    count = lambda m: sum(n.un_non_zero for n in m.values())  # noqa: E731
    assert added and count(ps.ps_vrf_key_hashes) == count(vrf_before) + added


def test_enact_no_confidence() -> None:
    """``NoConfidence`` (EnactSpec.hs:296-338): elect a committee, then remove it."""
    over = {
        "cpp_d_rep_voting_thresholds": dataclasses.replace(
            g.IMP_DREP, dvt_motion_no_confidence=g.ui(Fraction(1, 2))
        ),
        "cpp_pool_voting_thresholds": dataclasses.replace(
            g.IMP_POOL, pvt_committee_no_confidence=g.ui(Fraction(1, 2))
        ),
        "cpp_committee_max_term_length": EpochInterval(200),
    }
    w = initial(pp=over, dreps={drep(1): 1_000_000}, pools={pool(1): 42_000_000})
    elect = prop(
        1,
        uc(None, {cold(1), cold(2)}, {g.kcred(9, tag=2): 50}, Fraction(1, 2)),
        dreps=[drep(1)],
        spos=[pool(1)],
    )
    w, _, _ = epochs(w, [elect], 1)
    assert w.enact_state().ens_committee == Committee(
        {g.kcred(9, tag=2): 50}, g.ui(Fraction(1, 2))
    )
    nc = prop(2, NoConfidence(pid(elect)), dreps=[drep(1)], spos=[pool(1)])
    w, _, _ = epochs(w, [nc], 1)
    assert w.enact_state().ens_committee is None


def test_enact_constitution() -> None:
    """``Constitution`` (EnactSpec.hs:340-406), the RATIFY half: the pulser's ratify
    state has the constitution enacted.
    """
    w = initial(dreps={drep(1): 1_000_000})
    p = prop(1, constitution(None), cc=CC, dreps=[drep(1)])
    rs = ratify(w, [p])
    assert enacted(rs) == ids(p)
    assert rs.rs_enact_state.ens_constitution == p.gas_proposal_procedure.gov_action.constitution


def test_enact_higher_action_priority_wins() -> None:
    """``higher action priority wins`` (EnactSpec.hs:409-443)."""
    w = initial(dreps={drep(1): 1_000_000}, pools={pool(1): 1_000_000})
    v = {"dreps": [drep(1)], "spos": [pool(1)]}
    g1 = prop(1, uc(None, (), {g.kcred(9, tag=2): 30}, Fraction(1, 3)), **v)
    g2 = prop(2, NoConfidence(None), **v)
    g3 = prop(3, NoConfidence(None), **v)
    rs = ratify(w, [g1, g2, g3])
    assert enacted(rs) == ids(g2)
    assert rs.rs_enact_state.ens_prev_gov_action_ids.gr_committee == pid(g2)
    assert rs.rs_enact_state.ens_committee is None


def _min_fee_vals() -> tuple[int, int, int]:
    rng = random.Random(7)
    return rng.randint(30, 330), rng.randint(330, 660), rng.randint(660, 1000)


def _security_pc_world() -> World:
    return initial(
        pp={
            "cpp_pool_voting_thresholds": dataclasses.replace(
                g.IMP_POOL, pvt_p_p_security_group=g.ui(1)
            ),
            "cpp_d_rep_voting_thresholds": dataclasses.replace(
                g.IMP_DREP, dvt_p_p_economic_group=g.ui(0)
            ),
        },
        pools={pool(1): 42_000_000},
    )


def test_enact_same_priority_in_order_of_submission() -> None:
    """``proposals of same priority are enacted in order of submission`` (EnactSpec.hs:445-475)."""
    v1, v2, v3 = _min_fee_vals()
    v = {"cc": CC, "spos": [pool(1)]}
    p0 = prop(1, pc(None, cpp_tx_fee_per_byte=fee(v1)), **v)
    p1 = prop(2, pc(p0, cpp_tx_fee_per_byte=fee(v2)), **v)
    p2 = prop(3, pc(p1, cpp_tx_fee_per_byte=fee(v3)), **v)
    rs = ratify(_security_pc_world(), [p0, p1, p2])
    assert enacted(rs) == ids(p0, p1, p2)
    assert rs.rs_enact_state.ens_prev_gov_action_ids.gr_pparam_update == pid(p2)
    assert rs.rs_enact_state.ens_cur_pparams.cpp_tx_fee_per_byte == fee(v3)


def test_enact_only_the_first_action_of_a_transaction() -> None:
    """``only the first action of a transaction gets enacted`` (EnactSpec.hs:477-532)."""
    v1, v2, v3 = _min_fee_vals()
    v = {"cc": CC, "spos": [pool(1)]}
    props = [
        prop(1, pc(None, cpp_tx_fee_per_byte=fee(x)), idx=i, **v)
        for i, x in enumerate((v1, v2, v3))
    ]
    rs = ratify(_security_pc_world(), props)
    assert enacted(rs) == ids(props[0])
    assert rs.rs_enact_state.ens_cur_pparams.cpp_tx_fee_per_byte == fee(v1)


def test_enact_update_committee_with_lengthy_lifetime() -> None:
    """``Enact UpdateCommitee with lengthy lifetime`` (EnactSpec.hs:535-556): a member past
    ``committeeMaxTermLength`` waits until its term fits (``validCommitteeTerm``).
    """
    w = World(members={}, dreps={drep(1): 1_000_000}, pools={pool(1): 42_000_000}, epoch=4)
    new = g.kcred(9, tag=2)
    p = prop(
        1,
        uc(None, (), {new: 4 + 20 + 2}, Fraction(1, 2)),
        dreps=[drep(1)],
        spos=[pool(1)],
        proposed_in=4,
    )
    w, rest, rss = epochs(w, [p], 3)
    assert [enacted(rs) for rs in rss] == [[], [], ids(p)]
    assert new in w.enact_state().ens_committee.committee_members


def test_enact_cc_re_election_and_removal() -> None:
    """``CC re-election`` (EnactSpec.hs:558-604), the ENACT half: re-adding a member updates
    its term, a removal removes it, a third election adds it back (resignation is the
    committee state's, which ENACT does not touch).
    """
    w = World(members={}, dreps={drep(1): 1_000_000}, pools={pool(1): 42_000_000})
    c = g.kcred(9, tag=2)
    v = {"dreps": [drep(1)], "spos": [pool(1)]}
    add = prop(1, uc(None, (), {c: 10}, Fraction(1, 2)), **v)
    w, _, _ = epochs(w, [add], 2)
    readd = prop(2, uc(add, (), {c: 20}, Fraction(1, 2)), **v)
    w, _, _ = epochs(w, [readd], 2)
    assert w.enact_state().ens_committee.committee_members == {c: 20}
    remove = prop(3, uc(readd, {c}, {}, Fraction(1, 2)), **v)
    w, _, _ = epochs(w, [remove], 2)
    assert w.enact_state().ens_committee.committee_members == {}
    again = prop(4, uc(remove, (), {c: 20}, Fraction(1, 2)), **v)
    w, _, _ = epochs(w, [again], 2)
    assert w.enact_state().ens_committee.committee_members == {c: 20}


def test_enact_removing_cc_with_update_committee() -> None:
    """``Removing CC with UpdateCommittee``: ``Non registered`` (EnactSpec.hs:607-624) and
    ``Registered`` (EnactSpec.hs:626-653): the result is ``(initial \\\\ removed) ∪ added``.
    """
    w = initial(dreps={drep(1): 1_000_000}, pools={pool(1): 42_000_000})
    v = {"dreps": [drep(1)], "spos": [pool(1)]}
    rs = ratify(w, [prop(1, uc(None, {cold(1), cold(2)}, {}, Fraction(1, 2)), **v)])
    assert rs.rs_enact_state.ens_committee.committee_members == {}
    new = {g.kcred(9, tag=2): 7, g.kcred(10, tag=2): 8}
    rs = ratify(w, [prop(2, uc(None, {cold(2)}, new, Fraction(1, 2)), **v)])
    assert set(rs.rs_enact_state.ens_committee.committee_members) == {cold(1), *new}


# ---------------------------------------------------------------------------
# RatifySpec
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("major", [BOOT, POST])
def test_many_cold_credentials_on_one_hot_credential(major: int) -> None:
    """``Many CC Cold Credentials map to the same Hot Credential act as many votes``
    (RatifySpec.hs:52-69).
    """
    w = initial(major, dreps={drep(1): 50_000_000})
    p = prop(
        1,
        pc(None, cpp_d_rep_deposit=CompactCoin(5_000_000)),
        cc=[hot(1)],
        dreps=[drep(1)] if major == POST else [],
    )
    assert enacted(ratify(w, [p])) == []
    w2 = dataclasses.replace(w, hot={cold(1): hot(1), cold(2): hot(1)})
    assert enacted(ratify(w2, [p])) == ids(p)


@pytest.mark.parametrize("major", [BOOT, POST])
def test_hard_fork_with_less_than_minimal_committee_size(major: int) -> None:
    """``Hard Fork can still be initiated with less than minimal committee size``
    (RatifySpec.hs:75-98).
    """
    w = initial(major, pp={"cpp_committee_min_size": 2}, pools={pool(1): 3_000_000_000})
    w = dataclasses.replace(w, hot={cold(1): None, cold(2): hot(2)})  # one member resigned
    p = prop(1, hard_fork(major=major + 1), cc=[hot(2)], spos=[pool(1)])
    st = RatifyState(w.enact_state(), (), frozenset(), False)
    assert committee_accepted(w.env(), st, p) == (major == BOOT)


def _expired_cc(major: int = POST) -> World:
    """``expireCommitteeMembers`` (RatifySpec.hs:104-113): ``committeeMaxTermLength``
    epochs later the genesis members (expiry 15) are expired.
    """
    return initial(major, epoch=20, pools={pool(1): 1_000_000_000})


@pytest.mark.parametrize("major", [BOOT, POST])
def test_when_cc_expired_spos_alone_cannot_hard_fork(major: int) -> None:
    """``When CC expired``: ``SPOs alone can't enact hard-fork`` (RatifySpec.hs:115-129)."""
    p = prop(1, hard_fork(major=major + 1), cc=CC, spos=[pool(1)], proposed_in=20)
    assert enacted(ratify(_expired_cc(major), [p])) == []


@pytest.mark.parametrize("major", [BOOT, POST])
def test_when_cc_expired_spos_alone_cannot_change_security_group(major: int) -> None:
    """``SPOs alone can't enact security group parameter change`` (RatifySpec.hs:130-145)."""
    p = prop(
        1,
        pc(
            None,
            cpp_min_fee_ref_script_cost_per_byte=NonNegativeInterval.bound_rational(
                Fraction(25, 2)
            ),
        ),
        spos=[pool(1)],
        proposed_in=20,
    )
    assert enacted(ratify(_expired_cc(major), [p])) == []


@pytest.mark.parametrize("kind", ["no-confidence", "update-committee"])
def test_when_cc_expired_committee_proposals_pass(kind: str) -> None:
    """``Committee proposals pass`` (RatifySpec.hs:146-164): ``setupActiveInactiveCCMembers
    1 1`` then a committee action voted by the DRep and the SPO.
    """
    w = World(
        pp={"cpp_committee_min_size": 2, "cpp_committee_max_term_length": EpochInterval(50)},
        members={cold(1): 50, cold(2): 50},
        hot={cold(1): hot(1)},
        prev=GovRelation(None, None, pid(prop(9, NoConfidence(None))), None),
        dreps={drep(1): 2_000_000_000},
        pools={pool(1): 2_000_000_000},
    )
    parent = pid(prop(9, NoConfidence(None)))
    action = (
        NoConfidence(parent)
        if kind == "no-confidence"
        else UpdateCommittee(parent, frozenset(), {}, g.ui(0))
    )
    p = prop(1, action, dreps=[drep(1)], spos=[pool(1)])
    assert enacted(ratify(w, [p])) == ids(p)


def _threshold_zero(w: World) -> World:
    return dataclasses.replace(w, threshold=Fraction(0))


@pytest.mark.parametrize("major", [BOOT, POST])
def test_cc_threshold_zero_spos_alone_hard_fork_during_bootstrap(major: int) -> None:
    """``When CC threshold is 0``: ``SPOs alone can enact hard-fork during bootstrap``
    (RatifySpec.hs:177-196).
    """
    w = _threshold_zero(initial(major, pools={pool(1): 1_000_000_000}))
    p = prop(1, hard_fork(major=major + 1), spos=[pool(1)])
    assert enacted(ratify(w, [p])) == (ids(p) if major == BOOT else [])


@pytest.mark.parametrize("major", [BOOT, POST])
def test_cc_threshold_zero_spos_alone_security_group_during_bootstrap(major: int) -> None:
    """``SPOs alone can enact security group parameter change during bootstrap``
    (RatifySpec.hs:197-219).
    """
    w = _threshold_zero(initial(major, pools={pool(1): 1_000_000_000}))
    v = NonNegativeInterval.bound_rational(Fraction(25, 2))
    p = prop(1, pc(None, cpp_min_fee_ref_script_cost_per_byte=v), spos=[pool(1)])
    rs = ratify(w, [p])
    if major == BOOT:
        assert enacted(rs) == ids(p)
        assert rs.rs_enact_state.ens_cur_pparams.cpp_min_fee_ref_script_cost_per_byte == v
    else:
        assert enacted(rs) == []


def _drep_constitution_zero(**pp: Any) -> dict[str, Any]:
    return {
        "cpp_d_rep_voting_thresholds": dataclasses.replace(
            g.IMP_DREP, dvt_update_to_constitution=g.ui(0)
        ),
        **pp,
    }


@pytest.mark.parametrize(
    ("min_size", "cc_threshold", "passes"),
    [(2, 0, False), (0, 0, True), (0, 1, False)],
    ids=[
        "min-size-2-below-min-size-RatifySpec-221",
        "min-size-0-some-active-RatifySpec-298",
        "cc-threshold-1-min-size-0-RatifySpec-330",
    ],
)
def test_constitution_with_active_and_inactive_members(
    min_size: int, cc_threshold: int, passes: bool
) -> None:
    """``setupActiveInactiveCCMembers 1 1`` (one member with a hot key, one without):
    ``Constitution cannot be changed if active committee size is below min size``
    (RatifySpec.hs:221-235), ``... can be changed if the commitee is inactive but has some
    active members`` (:298-313), ``... cannot be changed if min committee size is 0``
    with threshold 1 (RatifySpec.hs:330-345).
    """
    w = World(
        pp=_drep_constitution_zero(
            cpp_committee_min_size=min_size, cpp_committee_max_term_length=EpochInterval(50)
        ),
        members={cold(1): 50, cold(2): 50},
        threshold=Fraction(cc_threshold),
        hot={cold(1): hot(1)},
    )
    p = prop(1, constitution(None))
    assert enacted(ratify(w, [p])) == (ids(p) if passes else [])


@pytest.mark.parametrize(
    ("hot_keys", "cc_votes", "passes"),
    [
        (False, {}, False),
        (True, {}, True),
        (True, {hot(1): YES, hot(2): NO}, True),
        (True, {hot(1): NO, hot(2): NO}, True),
    ],
    ids=[
        "no-hot-keys-RatifySpec-236",
        "active-no-votes-RatifySpec-256",
        "regardless-1-RatifySpec-275",
        "regardless-2-RatifySpec-275",
    ],
)
def test_constitution_with_zero_threshold_and_min_size_two(
    hot_keys: bool, cc_votes: dict[Any, Vote], passes: bool
) -> None:
    """``When min size is not 0``, threshold 0: ``... cannot be changed if committee is not
    active because it doesn't have registered hot credentials`` (RatifySpec.hs:236-255),
    ``... can be changed when an active committee doesn't vote`` (:256-274), ``... regardless
    of active committee votes`` (:275-296).
    """
    w = _threshold_zero(initial(pp={"cpp_committee_min_size": 2}, dreps={drep(1): 1_000_000_000}))
    if not hot_keys:
        w = dataclasses.replace(w, hot={})
    p = prop(1, constitution(None), cc=cc_votes, dreps=[drep(1)])
    assert enacted(ratify(w, [p])) == (ids(p) if passes else [])


def test_constitution_with_no_active_members_and_min_size_zero() -> None:
    """``Constitution can be changed if there are no active members`` (RatifySpec.hs:314-328)."""
    w = _threshold_zero(initial(pp=_drep_constitution_zero(cpp_committee_min_size=0)))
    w = dataclasses.replace(w, hot={})
    p = prop(1, constitution(None))
    assert enacted(ratify(w, [p])) == ids(p)


@pytest.mark.parametrize("how", ["expired", "resigned"])
def test_expired_and_resigned_members_are_discounted(how: str) -> None:
    """``Expired and resigned committee members are discounted from quorum``: ``Expired``
    (RatifySpec.hs:352-383), ``Resigned`` (RatifySpec.hs:384-421). Two members, threshold 1/2, min
    size 2; one votes yes: accepted, then not once the other is expired or resigned.
    """
    w = World(
        pp={"cpp_committee_min_size": 2},
        members={cold(1): 10, cold(2): 4},
        threshold=Fraction(1, 2),
        hot={cold(1): hot(1), cold(2): hot(2)},
        epoch=4,
    )
    p = prop(1, constitution(None), cc=[hot(1)], proposed_in=4)
    st = RatifyState(w.enact_state(), (), frozenset(), False)
    assert committee_accepted(w.env(), st, p)
    w2 = (
        dataclasses.replace(w, epoch=5)
        if how == "expired"
        else dataclasses.replace(w, hot={cold(1): hot(1), cold(2): None})
    )
    assert not committee_accepted(
        w2.env(), RatifyState(w2.enact_state(), (), frozenset(), False), p
    )


def _with_drep_threshold(w: World, **kw: Any) -> World:
    es = w.enact_state()
    pp = es.ens_cur_pparams
    pp2 = dataclasses.replace(
        pp,
        cpp_d_rep_voting_thresholds=dataclasses.replace(
            pp.cpp_d_rep_voting_thresholds, **{k: g.ui(v) for k, v in kw.items()}
        ),
    )
    return dataclasses.replace(w, es=dataclasses.replace(es, ens_cur_pparams=pp2))


def _with_pool_threshold(w: World, **kw: Any) -> World:
    es = w.enact_state()
    pp = es.ens_cur_pparams
    pp2 = dataclasses.replace(
        pp,
        cpp_pool_voting_thresholds=dataclasses.replace(
            pp.cpp_pool_voting_thresholds, **{k: g.ui(v) for k, v in kw.items()}
        ),
    )
    return dataclasses.replace(w, es=dataclasses.replace(es, ens_cur_pparams=pp2))


def _st(w: World) -> RatifyState:
    return RatifyState(w.enact_state(), (), frozenset(), False)


def test_param_change_drep_threshold_affects_in_flight_proposals() -> None:
    """``ParameterChange affects existing proposals``, ``DRep``: ``Increasing the threshold
    prevents ...`` (RatifySpec.hs:465-475) and ``Decreasing the threshold ratifies ...``
    (RatifySpec.hs:476-499). ``electBasicCommittee``'s DRep has 1 ada and does not vote on the child.
    """
    child = prop(
        2,
        uc(prop(1, NoConfidence(None)), (), {g.kcred(9, tag=2): 5}, Fraction(3, 4)),
        dreps=[drep(2)],
    )
    w = World(dreps={drep(1): 1_000_000, drep(2): 1_000_000})
    assert drep_accepted(
        _with_drep_threshold(w, dvt_committee_normal=Fraction(1, 2)).env(),
        _st(_with_drep_threshold(w, dvt_committee_normal=Fraction(1, 2))),
        child,
    )
    w65 = _with_drep_threshold(w, dvt_committee_normal=Fraction(65, 100))
    assert not drep_accepted(w65.env(), _st(w65), child)
    w3 = World(dreps={drep(1): 1_000_000, drep(2): 3_000_000})
    w100 = _with_drep_threshold(w3, dvt_committee_normal=Fraction(1))
    assert not drep_accepted(w100.env(), _st(w100), child)
    w65 = _with_drep_threshold(w3, dvt_committee_normal=Fraction(65, 100))
    assert drep_accepted(w65.env(), _st(w65), child)


def test_param_change_spo_threshold_affects_in_flight_proposals() -> None:
    """``ParameterChange affects existing proposals``, ``SPO`` (RatifySpec.hs:519-557):
    ``electBasicCommittee``'s pool (1 ada) does not vote; pool 1 yes, pool 2 no.
    """
    child = prop(
        2,
        uc(prop(1, NoConfidence(None)), (), {g.kcred(9, tag=2): 5}, Fraction(3, 4)),
        spos={pool(1): YES, pool(2): NO},
    )
    w = World(pools={pool(0): 1_000_000, pool(1): 2_000_000, pool(2): 1_000_000})
    w50 = _with_pool_threshold(w, pvt_committee_normal=Fraction(1, 2))
    assert spo_accepted(w50.env(), _st(w50), child)
    w65 = _with_pool_threshold(w, pvt_committee_normal=Fraction(65, 100))
    assert not spo_accepted(w65.env(), _st(w65), child)
    w = World(pools={pool(0): 1_000_000, pool(1): 4_000_000, pool(2): 1_000_000})
    w100 = _with_pool_threshold(w, pvt_committee_normal=Fraction(1))
    assert not spo_accepted(w100.env(), _st(w100), child)
    w65 = _with_pool_threshold(w, pvt_committee_normal=Fraction(65, 100))
    assert spo_accepted(w65.env(), _st(w65), child)


def test_parent_parameter_change_prevents_its_child() -> None:
    """``A parent ParameterChange proposal can prevent its child from being enacted``
    (RatifySpec.hs:559-599): the parent raises the governance-group threshold to 90%,
    which the child (half the DRep stake) no longer meets once the parent is enacted.
    """
    base = dataclasses.replace(g.IMP_DREP, dvt_p_p_gov_group=g.ui(Fraction(1, 2)))
    w = initial(
        pp={"cpp_d_rep_voting_thresholds": base}, dreps={drep(1): 1_000_000, drep(2): 1_000_000}
    )
    parent = prop(
        1,
        pc(
            None,
            cpp_d_rep_voting_thresholds=dataclasses.replace(
                base, dvt_p_p_gov_group=g.ui(Fraction(90, 100))
            ),
        ),
        cc=CC,
        dreps=[drep(1)],
    )
    child = prop(
        2,
        pc(
            parent,
            cpp_d_rep_voting_thresholds=dataclasses.replace(
                base, dvt_p_p_gov_group=g.ui(Fraction(75, 100))
            ),
        ),
        cc=CC,
        dreps=[drep(1)],
    )
    assert drep_accepted(w.env(), _st(w), child)
    rs = ratify(w, [parent, child])
    assert enacted(rs) == ids(parent)
    assert not drep_accepted(w.env(), rs, child)


def test_committee_min_size_increase_blocks_treasury_withdrawal() -> None:
    """``TreasuryWithdrawal fails to ratify due to an increase in CommitteeMinSize``
    (RatifySpec.hs:606-632): the parameter change has priority, so the withdrawal sees
    min size 3 against a committee of two.
    """
    w = initial(pp={"cpp_committee_min_size": 2}, dreps={drep(1): 1_000_000}, treasury=50_000_000)
    t = prop(1, tw((acct(1), 7_000_000)), cc=CC, dreps=[drep(1)])
    assert committee_accepted(w.env(), _st(w), t)
    p = prop(2, pc(None, cpp_committee_min_size=3), cc=CC, dreps=[drep(1)])
    rs = ratify(w, [t, p])
    assert enacted(rs) == ids(p)
    assert not committee_accepted(w.env(), rs, t)


def test_committee_min_size_decrease_lets_treasury_withdrawal_pass() -> None:
    """``TreasuryWithdrawal ratifies due to a decrease in CommitteeMinSize``
    (RatifySpec.hs:633-665): min size 2 against one member, then a second member is
    elected and has a hot key.
    """
    w = World(
        pp={"cpp_committee_min_size": 2},
        members={cold(1): 10},
        threshold=Fraction(1, 2),
        hot={cold(1): hot(1)},
        dreps={drep(1): 1_000_000},
        pools={pool(1): 42_000_000},
        treasury=9_000_000,
    )
    t = prop(1, tw((acct(1), 7_000_000)), cc=[hot(1)], dreps=[drep(1)])
    assert enacted(ratify(w, [t])) == []
    add = prop(2, uc(None, (), {cold(2): 10}, Fraction(1, 2)), dreps=[drep(1)], spos=[pool(1)])
    w2, _, _ = epochs(w, [add], 1)
    w2 = dataclasses.replace(w2, hot={cold(1): hot(1), cold(2): hot(2)})
    w3, _, rss = epochs(w2, [t], 1)
    assert enacted(rss[0]) == ids(t)
    assert w3.enact_state().ens_treasury == Coin(2_000_000)


@pytest.mark.parametrize("major", [BOOT, POST])
def test_counting_of_spo_votes_for_hard_fork(major: int) -> None:
    """``Counting of SPO votes``, ``HardForkInitiation`` (RatifySpec.hs:668-703): four
    equal pools, threshold 1/2; one yes is 1/4, two yes are 1/2.
    """
    over: dict[str, Any] = {
        "cpp_pool_voting_thresholds": dataclasses.replace(
            g.IMP_POOL, pvt_hard_fork_initiation=g.ui(Fraction(1, 2))
        )
    }
    if major == POST:
        over["cpp_d_rep_voting_thresholds"] = dataclasses.replace(
            g.IMP_DREP, dvt_hard_fork_initiation=g.ui(0)
        )
    w = initial(major, pp=over, pools={pool(i): 100_000_000 for i in range(4)})
    hf = hard_fork(major=major + 1)
    one = prop(1, hf, cc=CC, spos=[pool(0)])
    assert not spo_accepted(w.env(), _st(w), one)
    assert enacted(ratify(w, [one])) == []
    two = prop(1, hf, cc=CC, spos=[pool(0), pool(1)])
    assert spo_accepted(w.env(), _st(w), two)
    assert enacted(ratify(w, [two])) == ids(two)


def test_spo_needs_to_vote_on_security_relevant_parameter_changes() -> None:
    """``SPO needs to vote on security-relevant parameter changes`` (RatifySpec.hs:708-762)."""
    w = initial(dreps={drep(1): 1_000_000}, pools={pool(1): 42_000_000})
    thresholds = dataclasses.replace(g.IMP_POOL, pvt_p_p_security_group=g.ui(Fraction(1, 2)))
    p0 = prop(
        1,
        pc(None, cpp_pool_voting_thresholds=thresholds, cpp_gov_action_lifetime=EpochInterval(15)),
        cc=CC,
        dreps=[drep(1)],
    )
    w, _, rss = epochs(w, [p0], 1)
    assert enacted(rss[0]) == ids(p0)
    assert (
        w.enact_state().ens_cur_pparams.cpp_pool_voting_thresholds.pvt_p_p_security_group
        == g.ui(Fraction(1, 2))
    )
    fee_pc = pc(p0, cpp_tx_fee_per_byte=fee(1000))
    assert enacted(ratify(w, [prop(2, fee_pc, cc=CC, dreps=[drep(1)])])) == []
    p1 = prop(2, fee_pc, cc=CC, dreps=[drep(1)], spos=[pool(1)])
    rs = ratify(w, [p1])
    assert enacted(rs) == ids(p1)
    assert rs.rs_enact_state.ens_cur_pparams.cpp_tx_fee_per_byte == fee(1000)


def test_accepted_ratio_with_default_dreps() -> None:
    """``Predefined DReps``, ``acceptedRatio with default DReps`` (RatifySpec.hs:949-977)."""
    p = prop(1, pc(None, cpp_tx_fee_per_byte=fee(1000)), dreps=[drep(1)])
    nc = prop(2, NoConfidence(None), dreps=[drep(1)])
    w = World(dreps={drep(1): 1_000_000, drep(2): 1_000_000})
    assert drep_accepted_ratio(
        w.env(), p.gas_drep_votes, p.gas_proposal_procedure.gov_action
    ) == Fraction(1, 2)
    w = World(dreps={drep(1): 1_000_000, drep(2): 1_000_000, DRepAlwaysNoConfidence(): 1_000_000})
    assert drep_accepted_ratio(
        w.env(), p.gas_drep_votes, p.gas_proposal_procedure.gov_action
    ) == Fraction(1, 3)
    w = World(
        dreps={
            drep(1): 1_000_000,
            DRepAlwaysAbstain(): 1_000_000,
            DRepAlwaysNoConfidence(): 1_000_000,
        }
    )
    assert drep_accepted_ratio(
        w.env(), p.gas_drep_votes, p.gas_proposal_procedure.gov_action
    ) == Fraction(1, 2)
    assert (
        drep_accepted_ratio(w.env(), nc.gas_drep_votes, nc.gas_proposal_procedure.gov_action) == 1
    )


def test_always_no_confidence() -> None:
    """``AlwaysNoConfidence`` (RatifySpec.hs:978-1010)."""
    v = {"dreps": {drep(1): YES, drep(3): NO}, "spos": [pool(1)]}
    nc = prop(2, NoConfidence(None), **v)
    w = World(
        members={cold(1): 10},
        threshold=Fraction(1, 2),
        hot={cold(1): hot(1)},
        pools={pool(1): 42_000_000},
    )
    for dreps in (
        {drep(1): 1_000_000, drep(2): 1_000_000, drep(3): 1_000_000},
        {drep(1): 1_000_000, drep(3): 1_000_000},  # drep2 unregistered: a tie
    ):
        w1 = dataclasses.replace(w, dreps=dreps)
        assert not drep_accepted(w1.env(), _st(w1), nc)
    w2 = dataclasses.replace(
        w, dreps={drep(1): 1_000_000, drep(3): 1_000_000, DRepAlwaysNoConfidence(): 1_000_000}
    )
    assert drep_accepted(w2.env(), _st(w2), nc)
    assert ratify(w2, [nc]).rs_enact_state.ens_committee is None


def test_always_abstain() -> None:
    """``AlwaysAbstain`` (RatifySpec.hs:1011-1041)."""
    w = World(
        members={cold(1): 10}, threshold=Fraction(1, 2), hot={cold(1): hot(1)}, treasury=5_000_000
    )
    t = prop(1, tw((acct(1), 5_000_000)), cc=[hot(1)], dreps={drep(1): YES, drep(2): NO})
    w1 = dataclasses.replace(w, dreps={drep(1): 1_000_000, drep(2): 1_000_000})
    assert enacted(ratify(w1, [t])) == []
    w2 = dataclasses.replace(w, dreps={drep(1): 1_000_000, DRepAlwaysAbstain(): 1_000_000})
    w3, _, rss = epochs(w2, [t], 1)
    assert enacted(rss[0]) == ids(t)
    assert w3.enact_state().ens_treasury == Coin(0)


def test_always_no_confidence_is_sufficient_to_pass_no_confidence() -> None:
    """``DRepAlwaysNoConfidence is sufficient to pass NoConfidence`` (RatifySpec.hs:1042-1056):
    DRep threshold 1, the AlwaysNoConfidence stake plus the one yes DRep is all of it.
    """
    over = {
        "cpp_pool_voting_thresholds": dataclasses.replace(
            g.IMP_POOL, pvt_motion_no_confidence=g.ui(0)
        ),
        "cpp_d_rep_voting_thresholds": dataclasses.replace(
            g.IMP_DREP, dvt_motion_no_confidence=g.ui(1)
        ),
    }
    w = World(
        pp=over,
        members={cold(1): 10},
        threshold=Fraction(1, 2),
        hot={cold(1): hot(1)},
        dreps={drep(1): 1_000_000, DRepAlwaysNoConfidence(): 300},
        pools={pool(1): 1_000_000},
    )
    nc = prop(1, NoConfidence(None), dreps=[drep(1)])
    assert enacted(ratify(w, [nc])) == ids(nc)


def _basic() -> World:
    """``electBasicCommittee`` (ImpTest.hs:1358-1399): one member, threshold 1/2, a
    1-ada DRep and a 1-ada pool, plus the case's 1-ada pool.
    """
    return World(
        members={cold(1): 10},
        threshold=Fraction(1, 2),
        hot={cold(1): hot(1)},
        dreps={drep(1): 1_000_000},
        pools={pool(0): 1_000_000, pool(1): 1_000_000},
    )


def test_interaction_motion_of_no_confidence() -> None:
    """``Motion of no-confidence`` (RatifySpec.hs:1285-1299)."""
    w = _basic()
    nc = prop(1, NoConfidence(None), dreps=[drep(1)], spos={pool(1): NO})
    assert drep_accepted(w.env(), _st(w), nc)
    assert not spo_accepted(w.env(), _st(w), nc)
    assert enacted(ratify(w, [nc])) == []


def test_interaction_update_committee_normal_state() -> None:
    """``Update committee - normal state`` (RatifySpec.hs:1300-1317)."""
    w = _basic()
    u = prop(1, uc(None, (), {}, Fraction(1, 100)), dreps=[drep(1)], spos={pool(1): NO})
    assert drep_accepted(w.env(), _st(w), u)
    assert not spo_accepted(w.env(), _st(w), u)
    assert enacted(ratify(w, [u])) == []


def test_interaction_hard_fork_initiation() -> None:
    """``Hard-fork initiation`` (RatifySpec.hs:1318-1335)."""
    w = initial(dreps={drep(1): 1_000_000}, pools={pool(1): 1_000_000})
    assert enacted(ratify(w, [prop(1, hard_fork(), cc=CC, spos=[pool(1)])])) == []
    p = prop(1, hard_fork(), cc=CC, spos=[pool(1)], dreps=[drep(1)])
    assert enacted(ratify(w, [p])) == ids(p)


def test_interaction_zero_thresholds_ratify_automatically() -> None:
    """``A governance action is automatically ratified if threshold is set to 0 for all
    related governance bodies`` (RatifySpec.hs:1336-1360).
    """
    over = {
        "cpp_pool_voting_thresholds": dataclasses.replace(
            g.IMP_POOL, pvt_motion_no_confidence=g.ui(0)
        ),
        "cpp_d_rep_voting_thresholds": dataclasses.replace(
            g.IMP_DREP, dvt_motion_no_confidence=g.ui(0)
        ),
    }
    w = dataclasses.replace(_basic(), pp=over)
    nc = prop(1, NoConfidence(None))
    st = _st(w)
    assert drep_accepted(w.env(), st, nc) and spo_accepted(w.env(), st, nc)
    assert committee_accepted(w.env(), st, nc)
    assert ratify(w, [nc]).rs_enact_state.ens_committee is None


def _spo_ratio(w: World, p: GovActionState) -> Fraction:
    return spo_accepted_ratio(w.env(), p, w.enact_state().ens_cur_pparams.cpp_protocol_version)


def test_spo_default_votes_during_bootstrap() -> None:
    """``SPO default votes``, ``During bootstrap phase``: ``Default vote is Abstain in
    general`` (RatifySpec.hs:1364-1405), ``HardForkInitiation - default vote is No``
    (RatifySpec.hs:1406-1440).
    """
    w = World(major=BOOT, pools={pool(1): 1_000_000, pool(2): 1_000_000, pool(3): 1_000_000})
    p = pc(
        None,
        cpp_min_fee_ref_script_cost_per_byte=NonNegativeInterval.bound_rational(Fraction(25, 2)),
    )
    assert _spo_ratio(w, prop(1, p)) == 0
    assert _spo_ratio(w, prop(1, p, spos=[pool(1)])) == 1
    assert _spo_ratio(w, prop(1, p, spos={pool(1): YES, pool(2): NO})) == Fraction(1, 2)
    assert _spo_ratio(w, prop(1, p, spos={pool(1): YES, pool(2): NO, pool(3): YES})) == Fraction(
        2, 3
    )
    hf = hard_fork(major=BOOT + 1)
    assert _spo_ratio(w, prop(2, hf)) == 0
    assert _spo_ratio(w, prop(2, hf, spos=[pool(1)])) == Fraction(1, 3)
    assert _spo_ratio(w, prop(2, hf, spos={pool(1): YES, pool(2): ABSTAIN})) == Fraction(1, 2)


def test_spo_default_votes_after_bootstrap() -> None:
    """``After bootstrap phase``: ``Default vote is No in general`` (RatifySpec.hs:1442-1475),
    ``HardForkInitiation - default vote is No`` (RatifySpec.hs:1476-1529), ``Staking address
    delegated to AlwaysNoConfidence`` (RatifySpec.hs:1530-1561), ``... to AlwaysAbstain``
    (RatifySpec.hs:1562-1607).
    """
    w = World(pools={pool(1): 1_000_000, pool(2): 1_000_000, pool(3): 1_000_000})
    u = uc(None, (), {g.kcred(9, tag=2): 5}, Fraction(1, 2))
    assert _spo_ratio(w, prop(1, u)) == 0
    assert _spo_ratio(w, prop(1, u, spos=[pool(1)])) == Fraction(1, 3)
    assert _spo_ratio(w, prop(1, u, spos={pool(1): YES, pool(2): ABSTAIN})) == Fraction(1, 2)
    w2 = World(pools={pool(1): 1_000_000, pool(2): 1_000_000})
    hf = hard_fork()
    assert _spo_ratio(w2, prop(2, hf)) == 0
    assert _spo_ratio(w2, prop(2, hf, spos=[pool(2)])) == Fraction(1, 2)
    w2a = dataclasses.replace(w2, pool_drep={pool(1): DRepAlwaysAbstain()})
    assert _spo_ratio(w2a, prop(2, hf, spos=[pool(2)])) == Fraction(1, 2)
    assert _spo_ratio(w2a, prop(2, hf, spos={pool(2): YES, pool(1): ABSTAIN})) == 1
    nc = NoConfidence(None)
    w1 = World(pools={pool(1): 1_000_000})
    assert _spo_ratio(w1, prop(3, nc)) == 0
    assert (
        _spo_ratio(
            dataclasses.replace(w1, pool_drep={pool(1): DRepAlwaysNoConfidence()}), prop(3, nc)
        )
        == 1
    )
    assert _spo_ratio(w2, prop(3, nc, spos=[pool(2)])) == Fraction(1, 2)
    assert (
        _spo_ratio(
            dataclasses.replace(w2, pool_drep={pool(1): DRepAlwaysAbstain()}),
            prop(3, nc, spos=[pool(2)]),
        )
        == 1
    )


def test_delaying_action_delays_its_child() -> None:
    """``A delaying action delays its child even when both ere proposed and ratified in
    the same epoch`` (RatifySpec.hs:1610-1639).
    """
    w = initial(dreps={drep(1): 1_000_000})
    v = {"cc": CC, "dreps": [drep(1)]}
    g0 = prop(1, constitution(None, 0), **v)
    g1 = prop(2, constitution(g0, 1), **v)
    g2 = prop(3, constitution(g1, 2), **v)
    g3 = prop(4, constitution(g2, 3), **v)
    _, rest, rss = epochs(w, [g0, g1, g2, g3], 4)
    assert [enacted(rs) for rs in rss] == [ids(g0), ids(g1), ids(g2), ids(g3)]
    assert rest == []


def test_delaying_action_delays_all_other_actions() -> None:
    """``A delaying action delays all other actions even when all of them may be ratified
    in the same epoch`` (RatifySpec.hs:1640-1681).
    """
    w = initial(dreps={drep(1): 1_000_000})
    v = {"cc": CC, "dreps": [drep(1)]}
    p0 = prop(1, pc(None, cpp_d_rep_deposit=CompactCoin(1_000_000)), **v)
    p1 = prop(2, pc(p0, cpp_d_rep_deposit=CompactCoin(1_000_001)), **v)
    p2 = prop(3, pc(p1, cpp_d_rep_deposit=CompactCoin(1_000_002)), **v)
    c0 = prop(4, constitution(None, 0), **v)
    c1 = prop(5, constitution(c0, 1), **v)
    _, rest, rss = epochs(w, [p0, p1, p2, c0, c1], 3)
    assert [enacted(rs) for rs in rss] == [ids(c0), ids(c1), ids(p0, p1, p2)]
    assert rest == []


def test_action_expires_when_delayed_enough_same_lineage() -> None:
    """``An action expires when delayed enough even after being ratified``, ``Same
    lineage`` (RatifySpec.hs:1685-1717; disabled in conformance, formal spec issue 923).
    """
    w = initial(pp={"cpp_gov_action_lifetime": EpochInterval(2)}, dreps={drep(1): 1_000_000})
    v = {"cc": CC, "dreps": [drep(1)], "lifetime": 2}
    g0 = prop(1, constitution(None, 0), **v)
    g1 = prop(2, constitution(g0, 1), **v)
    g2 = prop(3, constitution(g1, 2), **v)
    g3 = prop(4, constitution(g2, 3), **v)
    # proposed in epoch 0; the pulsers run in epochs 1, 2, 3, 4
    w = dataclasses.replace(w, epoch=1)
    _, rest, rss = epochs(w, [g0, g1, g2, g3], 4)
    assert [enacted(rs) for rs in rss] == [ids(g0), ids(g1), ids(g2), []]
    assert rss[2].rs_expired == frozenset({g3.gas_id})
    assert rest == []


def test_action_expires_when_delayed_enough_other_lineage() -> None:
    """``Other lineage`` (RatifySpec.hs:1718-1757; disabled in conformance, issue 923)."""
    w = initial(pp={"cpp_gov_action_lifetime": EpochInterval(2)}, dreps={drep(1): 1_000_000})
    v = {"cc": CC, "dreps": [drep(1)], "lifetime": 2}
    p0 = prop(1, pc(None, cpp_d_rep_deposit=CompactCoin(1_000_000)), **v)
    p1 = prop(2, pc(p0, cpp_d_rep_deposit=CompactCoin(1_000_001)), **v)
    p2 = prop(3, pc(p1, cpp_d_rep_deposit=CompactCoin(1_000_002)), **v)
    c0 = prop(4, constitution(None, 0), **v)
    c1 = prop(5, constitution(c0, 1), **v)
    c2 = prop(6, constitution(c1, 2), **v)
    w = dataclasses.replace(w, epoch=1)
    w2, rest, rss = epochs(w, [p0, p1, p2, c0, c1, c2], 4)
    assert [enacted(rs) for rs in rss] == [ids(c0), ids(c1), ids(c2), []]
    assert rss[2].rs_expired == frozenset(ids(p0, p1, p2))
    assert w2.enact_state().ens_prev_gov_action_ids.gr_pparam_update is None
    assert rest == []


def test_committee_update_delayed_while_expiry_exceeds_max_term() -> None:
    """``proposals to update the committee get delayed if the expiration exceeds the max
    term`` (RatifySpec.hs:1758-1827).
    """
    w = initial(dreps={drep(1): 1_000_000}, pools={pool(1): 42_000_000})
    c3, c4 = g.kcred(9, tag=2), g.kcred(10, tag=2)
    members = {c3: 0 + 20 + 7, c4: 0 + 20}
    elect = prop(1, uc(None, (), members, Fraction(1, 2)), dreps=[drep(1)], spos=[pool(1)])
    k = prop(2, constitution(None), cc=CC, dreps=[drep(1)])
    w2, rest, rss = epochs(w, [elect, k], 1)
    assert enacted(rss[0]) == ids(k)
    assert rest == [elect]
    w3, _, rss = epochs(w2, rest, 7)
    assert [enacted(rs) for rs in rss] == [[]] * 6 + [ids(elect)]
    assert set(w3.enact_state().ens_committee.committee_members) >= {c3, c4}


# ---------------------------------------------------------------------------
# Rule-level cases no Imp spec isolates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("elected", [True, False], ids=["elected", "no-committee"])
def test_update_committee_threshold_depends_on_an_elected_committee(elected: bool) -> None:
    """``UpdateCommittee`` uses ``CommitteeNormal`` with a committee and
    ``CommitteeNoConfidence`` without (Internal.hs:403-407 for the pools, :529-533 for the
    DReps). Normal 1/2, no-confidence 1: half the stake passes only with a committee.
    """
    over = {
        "cpp_pool_voting_thresholds": dataclasses.replace(
            g.IMP_POOL,
            pvt_committee_normal=g.ui(Fraction(1, 2)),
            pvt_committee_no_confidence=g.ui(1),
        ),
        "cpp_d_rep_voting_thresholds": dataclasses.replace(
            g.IMP_DREP,
            dvt_committee_normal=g.ui(Fraction(1, 2)),
            dvt_committee_no_confidence=g.ui(1),
        ),
    }
    w = World(
        pp=over,
        members={cold(1): 10} if elected else None,
        pools={pool(1): 1_000_000, pool(2): 1_000_000},
        dreps={drep(1): 1_000_000, drep(2): 1_000_000},
    )
    u = prop(1, uc(None, (), {cold(3): 10}, Fraction(1, 2)), spos=[pool(1)], dreps=[drep(1)])
    assert spo_accepted(w.env(), _st(w), u) == elected
    assert drep_accepted(w.env(), _st(w), u) == elected
