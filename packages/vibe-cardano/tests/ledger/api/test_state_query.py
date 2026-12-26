"""Golden: the 24 cardano-ledger-api Conway query goldens, answered from a ``NewEpochState``.

Haskell writes each golden with ``cborGoldenSpec`` at Conway's ``eraProtVerHigh`` = 11:
the CBOR of the list of example *results* of one ``query*`` function
(vendor/cardano-ledger/libs/cardano-ledger-api/test/Test/Cardano/Ledger/Api/State/QuerySpec.hs:92-151;
vendor/cardano-ledger/libs/cardano-ledger-binary/testlib/Test/Cardano/Ledger/Binary/Golden.hs:139-200).
The examples are in
vendor/cardano-ledger/libs/cardano-ledger-api/testlib/Test/Cardano/Ledger/Api/State/Query/Examples.hs
(``E`` below), built from the Shelley and Conway testlib examples (``haskell_examples``).

For each golden this module builds, per example, a ``NewEpochState`` holding the
transcribed values where the Haskell query reads them, runs our query function on it,
and encodes the list of answers with ``ledger.api.query_codec``: the bytes must equal
the golden. So both the query (which field it reads, how it filters and derives) and the
result codec are checked. Two examples are values no ``NewEpochState`` can produce through
their query (see ``test_query_pool_state`` and ``test_query_drep_delegations``); for those
the golden is checked against the transcribed value and the query against the closest
reachable state. The ``DecCBOR`` side is checked by decoding every golden and re-encoding it.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from fractions import Fraction
from ipaddress import IPv4Address
from types import MappingProxyType, SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full, decode_list
from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.api import query_codec as q
from vibe.cardano.ledger.api import state_query as sq
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.address import AccountId
from vibe.cardano.ledger.core.base_types import (
    BlocksMade,
    DnsName,
    Network,
    NonZero,
    Port,
    ProtVer,
)
from vibe.cardano.ledger.core.coin import Coin, CompactCoin, DeltaCoin
from vibe.cardano.ledger.core.keys import GenDelegs
from vibe.cardano.ledger.core.state.cert_state import (
    CommitteeHotCredential,
    CommitteeMemberResigned,
    CommitteeState,
    DState,
    InstantaneousRewards,
    PState,
)
from vibe.cardano.ledger.core.state.chain_account import ChainAccountState
from vibe.cardano.ledger.core.state.governance import (
    DefinitePParamsUpdate,
    NoPParamsUpdate,
    PotentialPParamsUpdate,
)
from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake, PoolDistr
from vibe.cardano.ledger.core.state.snapshots import (
    ActiveStake,
    SnapShot,
    StakePoolSnapShot,
    empty_snap_shots,
)
from vibe.cardano.ledger.core.state.stake_pool import (
    MultiHostName,
    SingleHostAddr,
    SingleHostName,
    mk_stake_pool_state,
)
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.eras.conway._transition import empty_conway_gov_state
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
    DRComplete,
    DRPulsing,
    PulsingSnapshot,
)
from vibe.cardano.ledger.eras.conway.governance.enact import RatifyState
from vibe.cardano.ledger.eras.conway.governance.procedures import Constitution, GovActionId, Vote
from vibe.cardano.ledger.eras.conway.governance.proposals import GovActionState
from vibe.cardano.ledger.eras.conway.governance.state import Committee, DefaultVote
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.ledger.eras.conway.rules.certs import update_dormant_drep_expiry
from vibe.cardano.ledger.eras.conway.state.account import ConwayAccounts, ConwayAccountState
from vibe.cardano.ledger.eras.conway.state.cert_state import ConwayCertState
from vibe.cardano.ledger.eras.conway.state.stake import ConwayInstantStake
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState, VState
from vibe.cardano.ledger.eras.conway.tx_cert import (
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
    DRepKeyHash,
    DRepScriptHash,
)
from vibe.cardano.ledger.eras.shelley.ledger_state import (
    EpochState,
    LedgerState,
    NewEpochState,
    UTxOState,
)
from vibe.cardano.ledger.eras.shelley.pool_rank import NonMyopic

from .haskell_examples import (
    EXAMPLE_ANCHOR,
    EXAMPLE_POOL_DISTR,
    EXAMPLE_PROPOSAL_PROCEDURE,
    EXAMPLE_PROPOSAL_PROCEDURE_HARD_FORK,
    EXAMPLE_PROPOSAL_PROCEDURE_NEW_CONSTITUTION,
    EXAMPLE_PROPOSAL_PROCEDURE_NO_CONFIDENCE,
    EXAMPLE_PROPOSAL_PROCEDURE_TREASURY,
    EXAMPLE_PROPOSAL_PROCEDURE_UPDATE_COMMITTEE,
    EXAMPLE_STAKE_POOL_PARAMS,
    EXAMPLE_VRF,
    QUERIES,
    example_pparams,
    example_pparams_update_max_bb_size,
    example_proposal_procedure_parameter_change,
    key,
    mk_dummy_safe_hash,
    mk_key_hash,
    mk_script_hash,
    script,
    unit,
)

pytestmark = pytest.mark.golden

if not QUERIES.is_dir():
    pytest.skip("vendor/cardano-ledger not checked out", allow_module_level=True)

W64 = 1 << 64
NONE: frozenset[Any] = frozenset()


# ---------------------------------------------------------------------------
# ``def :: NewEpochState ConwayEra`` and setters
# ---------------------------------------------------------------------------


def _def_cert_state() -> ConwayCertState:
    """``def :: ConwayCertState``: ``VState def def 0``, empty ``PState``, ``DState def``."""
    return ConwayCertState(
        VState({}, CommitteeState(MappingProxyType({})), 0),
        PState({}, {}, {}, {}),
        DState(
            ConwayAccounts({}),
            MappingProxyType({}),
            GenDelegs(MappingProxyType({})),
            InstantaneousRewards({}, {}, DeltaCoin(0), DeltaCoin(0)),
        ),
    )


def def_nes() -> NewEpochState:
    """``def :: NewEpochState era`` (the NES the Haskell query specs start from,
    QuerySpec.hs:187): epoch 0, empty states, ``def`` gov state (``DRComplete def def``),
    ``PoolDistr mempty 1``.
    """
    return NewEpochState(
        nes_el=0,
        nes_bprev=BlocksMade(),
        nes_bcur=BlocksMade(),
        nes_es=EpochState(
            es_chain_account_state=ChainAccountState(Coin(0), Coin(0)),
            es_l_state=LedgerState(
                ls_utxo_state=UTxOState(
                    UTxO(MappingProxyType({})),
                    Coin(0),
                    Coin(0),
                    empty_conway_gov_state(),
                    ConwayInstantStake({}),
                    Coin(0),
                ),
                ls_cert_state=_def_cert_state(),
            ),
            es_snapshots=empty_snap_shots(),
            es_non_myopic=NonMyopic(MappingProxyType({}), Coin(0)),
        ),
        nes_ru=None,
        nes_pd=PoolDistr(MappingProxyType({}), NonZero(Coin(1))),
        stashed_avvm_addresses=None,
    )


def with_es(nes: NewEpochState, **kw: Any) -> NewEpochState:
    return dataclasses.replace(nes, nes_es=dataclasses.replace(nes.nes_es, **kw))


def with_ls(nes: NewEpochState, **kw: Any) -> NewEpochState:
    return with_es(nes, es_l_state=dataclasses.replace(nes.nes_es.es_l_state, **kw))


def with_utxo_state(nes: NewEpochState, **kw: Any) -> NewEpochState:
    ls = nes.nes_es.es_l_state
    return with_ls(nes, ls_utxo_state=dataclasses.replace(ls.ls_utxo_state, **kw))


def with_gov(nes: NewEpochState, **kw: Any) -> NewEpochState:
    gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    return with_utxo_state(nes, utxos_gov_state=dataclasses.replace(gov, **kw))


def with_cert(nes: NewEpochState, **kw: Any) -> NewEpochState:
    return with_ls(
        nes, ls_cert_state=dataclasses.replace(nes.nes_es.es_l_state.ls_cert_state, **kw)
    )


def with_accounts(
    nes: NewEpochState, accounts: Mapping[Credential, ConwayAccountState]
) -> NewEpochState:
    ds = nes.nes_es.es_l_state.ls_cert_state.dstate
    return with_cert(
        nes, conway_cert_d_state=dataclasses.replace(ds, ds_accounts=ConwayAccounts(accounts))
    )


def with_vstate(nes: NewEpochState, **kw: Any) -> NewEpochState:
    vs = nes.nes_es.es_l_state.ls_cert_state.vstate
    return with_cert(nes, conway_cert_v_state=dataclasses.replace(vs, **kw))


def with_pstate(nes: NewEpochState, **kw: Any) -> NewEpochState:
    ps = nes.nes_es.es_l_state.ls_cert_state.pstate
    return with_cert(nes, conway_cert_p_state=dataclasses.replace(ps, **kw))


def account(
    balance: int = 0, deposit: int = 2_000_000, pool: KeyHash | None = None, drep: Any = None
) -> ConwayAccountState:
    return ConwayAccountState(CompactCoin(balance), CompactCoin(deposit), pool, drep)


def def_ratify_state() -> RatifyState:
    """``def :: RatifyState era``: ``RatifyState def mempty mempty False``."""
    state = empty_conway_gov_state().cgs_drep_pulsing_state
    assert isinstance(state, DRComplete)
    return state.ratify_state


def completed(
    nes: NewEpochState, snap: PulsingSnapshot | None = None, rs: RatifyState | None = None
) -> NewEpochState:
    """The gov state's pulser set to ``DRComplete snap rs`` (``def`` for each omitted)."""
    return with_gov(
        nes,
        cgs_drep_pulsing_state=DRComplete(
            PulsingSnapshot() if snap is None else snap, def_ratify_state() if rs is None else rs
        ),
    )


# ---------------------------------------------------------------------------
# Golden comparison
# ---------------------------------------------------------------------------


def golden(name: str) -> bytes:
    return (QUERIES / f"{name}.cbor").read_bytes()


def encode_results(results: Sequence[Any], enc: Callable[[Enc, Any], None]) -> bytes:
    """``serialize 11 [x]``: ``encodeList`` of the results (``EncCBOR [a]``)."""
    e = Enc(11)
    e.list_(results, enc)
    return e.result()


def assert_golden(name: str, results: Sequence[Any], enc: Callable[[Enc, Any], None]) -> None:
    assert encode_results(results, enc) == golden(name), name


# ---------------------------------------------------------------------------
# One test per golden, in Examples.hs order
# ---------------------------------------------------------------------------


def test_query_constitution() -> None:
    """``queryConstitutionExamples`` (E:121-131): the gov state's constitution."""
    cs = [
        Constitution(EXAMPLE_ANCHOR, mk_script_hash(1)),
        Constitution(EXAMPLE_ANCHOR, None),
    ]
    results = [sq.query_constitution(with_gov(def_nes(), cgs_constitution=c)) for c in cs]
    assert_golden("queryConstitution", results, q.enc_constitution)


def test_query_current_epoch_no() -> None:
    """``queryCurrentEpochNoExamples`` (E:133-138): ``nesEL``, up to ``maxBound``."""
    results = [
        sq.query_current_epoch_no(dataclasses.replace(def_nes(), nes_el=n))
        for n in (0, 500, W64 - 1)
    ]
    assert_golden("queryCurrentEpochNo", results, q.enc_epoch_no)


def test_query_current_pparams() -> None:
    """``queryCurrentPParamsExamples = [def, examplePParams]`` (E:140-141)."""
    pp = example_pparams()
    # The fields Conway's example sets (Conway/Examples.hs:348-383), transcribed.
    assert pp.cpp_committee_min_size == 7
    assert pp.cpp_committee_max_term_length.un_epoch_interval == 73
    assert pp.cpp_gov_action_lifetime.un_epoch_interval == 6
    assert pp.cpp_gov_action_deposit == CompactCoin(100_000_000_000)
    assert pp.cpp_d_rep_deposit == CompactCoin(500_000_000)
    assert pp.cpp_d_rep_activity.un_epoch_interval == 20
    assert pp.cpp_min_fee_ref_script_cost_per_byte.unbound_rational() == 15
    results = [
        sq.query_current_pparams(with_gov(def_nes(), cgs_cur_pparams=p))
        for p in (ConwayPParams.empty(), pp)
    ]
    assert_golden("queryCurrentPParams", results, q.enc_pparams)


def test_query_constitution_hash() -> None:
    """``queryConstitutionHashExamples`` (E:143-148): the constitution anchor's data hash."""
    results = [
        sq.query_constitution_hash(
            with_gov(
                def_nes(),
                cgs_constitution=Constitution(
                    dataclasses.replace(EXAMPLE_ANCHOR, data_hash=mk_dummy_safe_hash(n)), None
                ),
            )
        )
        for n in (0, 1, 42)
    ]
    assert_golden("queryConstitutionHash", results, q.enc_constitution_hash)


def test_query_accounts_deposits() -> None:
    """``queryAccountsDepositsExamples`` (E:150-157): every registered account's deposit."""
    accounts = {
        key(1): account(balance=7, deposit=2_000_000, pool=mk_key_hash(10)),
        script(2): account(deposit=0),
    }
    nes = with_accounts(def_nes(), accounts)
    results = [sq.query_accounts_deposits(def_nes(), NONE), sq.query_accounts_deposits(nes, NONE)]
    assert_golden("queryAccountsDeposits", results, q.enc_accounts_deposits)
    # restrictKeys when credentials are given; unregistered ones are absent.
    assert sq.query_accounts_deposits(nes, {script(2), key(3)}) == {script(2): Coin(0)}


def test_query_chain_account_state() -> None:
    """``queryChainAccountStateExamples`` (E:159-169)."""
    from vibe.cardano.ledger.core.state_codec import enc_chain_account_state

    states = [
        ChainAccountState(Coin(0), Coin(0)),
        ChainAccountState(Coin(1_500_000_000_000_000), Coin(8_000_000_000_000_000)),
    ]
    results = [
        sq.query_chain_account_state(with_es(def_nes(), es_chain_account_state=s)) for s in states
    ]
    assert_golden("queryChainAccountState", results, enc_chain_account_state)


def committee_nes() -> NewEpochState:
    """A state whose committee query gives the second example (E:178-229).

    Epoch 150; the current committee (threshold 2/3) is K1 until 200, K2 until 100, K4
    until 300 and K5 until 250; the committee state authorizes K11 for K1 and S50 for K5,
    and holds the resignations of S3 (with the example anchor) and K4 (without); the next
    epoch's committee (the finished pulser's ratify state) keeps K1 until 200, moves K4 to
    350 and K5 to 150, adds S3 and drops K2. So K1 is active with no change, K2 expired
    and to be removed, S3 unrecognized and to be enacted, K4's term adjusted to 350 and K5
    expiring (its next term ends this epoch).
    """
    nes = dataclasses.replace(def_nes(), nes_el=150)
    nes = with_gov(
        nes,
        cgs_committee=Committee({key(1): 200, key(2): 100, key(4): 300, key(5): 250}, unit(2, 3)),
    )
    nes = with_vstate(
        nes,
        vs_committee_state=CommitteeState(
            {
                key(1): CommitteeHotCredential(key(11)),
                script(3): CommitteeMemberResigned(EXAMPLE_ANCHOR),
                key(4): CommitteeMemberResigned(None),
                key(5): CommitteeHotCredential(script(50)),
            }
        ),
    )
    nxt = dataclasses.replace(
        def_ratify_state(),
        rs_enact_state=dataclasses.replace(
            def_ratify_state().rs_enact_state,
            ens_committee=Committee(
                {key(1): 200, script(3): 7, key(4): 350, key(5): 150}, unit(1, 2)
            ),
        ),
    )
    return completed(nes, rs=nxt)


def test_query_committee_members_state() -> None:
    """``queryCommitteeMembersStateExamples`` (E:171-230)."""
    results = [
        sq.query_committee_members_state(NONE, NONE, NONE, def_nes()),
        sq.query_committee_members_state(NONE, NONE, NONE, committee_nes()),
    ]
    assert_golden("queryCommitteeMembersState", results, q.enc_committee_members_state)


def test_query_committee_members_state_filters() -> None:
    """The three filters (Query.hs:324-349): cold keys, hot keys, statuses."""
    nes = committee_nes()
    full = sq.query_committee_members_state(NONE, NONE, NONE, nes).cs_committee
    cold = sq.query_committee_members_state({key(2), script(3)}, NONE, NONE, nes)
    assert set(cold.cs_committee) == {key(2), script(3)}
    hot = sq.query_committee_members_state(NONE, {script(50)}, NONE, nes)
    assert set(hot.cs_committee) == {key(5)}
    active = sq.query_committee_members_state(NONE, NONE, {sq.MemberStatus.ACTIVE}, nes)
    assert set(active.cs_committee) == {key(1), key(4), key(5)}
    assert all(full[k] == v for k, v in active.cs_committee.items())
    # Without Unrecognized in the filter only current members are looked at.
    unrec = sq.query_committee_members_state(NONE, NONE, {sq.MemberStatus.UNRECOGNIZED}, nes)
    assert set(unrec.cs_committee) == {script(3)}


def test_query_committee_members_state_runs_ratify_only_when_haskell_does() -> None:
    """``nextComMembers`` is a lazy binding (Query.hs:319): Haskell finishes the pulser (runs
    RATIFY) only if a member is built or the ``Unrecognized`` branch asks for its keys.

    With a still-pulsing pulser that cannot finish here (a stand-in that raises), an
    ``Active``-only query of a state with no current committee member answers without
    finishing it, as in Haskell; one with a member has to finish it.
    """

    class Unfinishable:
        def __getattr__(self, name: str) -> Any:
            raise NotImplementedError("unfinishable pulser")

    pulsing = with_gov(
        dataclasses.replace(def_nes(), nes_el=10),
        cgs_drep_pulsing_state=DRPulsing(Unfinishable()),  # type: ignore[arg-type]
    )
    active = {sq.MemberStatus.ACTIVE}
    empty = sq.query_committee_members_state(NONE, NONE, active, pulsing)
    assert empty.cs_committee == {} and empty.cs_epoch_no == 10
    with_member = with_gov(pulsing, cgs_committee=Committee({key(1): 20}, unit(1, 2)))
    with pytest.raises(NotImplementedError, match="unfinishable pulser"):
        sq.query_committee_members_state(NONE, NONE, active, with_member)
    with pytest.raises(NotImplementedError, match="unfinishable pulser"):
        sq.query_committee_members_state(NONE, NONE, NONE, pulsing)


def test_query_spo_stake_distr() -> None:
    """``querySPOStakeDistrExamples`` (E:232-240): the finished pulser's ``psPoolDistr``."""
    distr = {
        mk_key_hash(1): CompactCoin(1_000_000_000),
        mk_key_hash(2): CompactCoin(0),
        mk_key_hash(3): CompactCoin(50),
    }
    nes = completed(def_nes(), PulsingSnapshot(ps_pool_distr=distr))
    results = [sq.query_spo_stake_distr(def_nes(), NONE), sq.query_spo_stake_distr(nes, NONE)]
    assert_golden("querySPOStakeDistr", results, q.enc_spo_stake_distr)
    assert sq.query_spo_stake_distr(nes, {mk_key_hash(3), mk_key_hash(9)}) == {
        mk_key_hash(3): Coin(50)
    }


def test_query_set_snapshot_stake_pool_distr() -> None:
    """``querySetSnapshotStakePoolDistrExamples`` (E:242-272): ``nesPd``; no BLS key before
    Dijkstra (E:274-278).
    """
    third = PoolDistr(
        {
            mk_key_hash(1): IndividualPoolStake(
                Fraction(1, 4), CompactCoin(1_000_000_000), EXAMPLE_VRF, None
            ),
            mk_key_hash(2): IndividualPoolStake(
                Fraction(3, 8), CompactCoin(5_000_000_000), EXAMPLE_VRF, None
            ),
        },
        NonZero(Coin(6_000_000_000)),
    )
    pds = [PoolDistr({}, NonZero(Coin(1))), EXAMPLE_POOL_DISTR, third]
    results = [
        sq.query_set_snapshot_stake_pool_distr(dataclasses.replace(def_nes(), nes_pd=pd), NONE)
        for pd in pds
    ]
    assert_golden("querySetSnapshotStakePoolDistr", results, q.enc_query_result_pool_distr)
    one = sq.query_set_snapshot_stake_pool_distr(
        dataclasses.replace(def_nes(), nes_pd=third), {mk_key_hash(2)}
    )
    assert set(one.qrpd_distr) == {mk_key_hash(2)}
    assert one.qrpd_total_active_stake == NonZero(Coin(6_000_000_000))


def _stake_pool_state(spp: Any, owner_delegators: frozenset[Credential] = NONE) -> Any:
    return mk_stake_pool_state(0, CompactCoin(500_000_000), owner_delegators, spp)


def test_query_stake_pool_default_vote() -> None:
    """``queryStakePoolDefaultVoteExamples`` (E:280-285): from the pool's reward account."""
    p_abstain, p_no_conf, p_drep = mk_key_hash(21), mk_key_hash(22), mk_key_hash(23)

    def pool(owner: Credential) -> Any:
        spp = dataclasses.replace(
            EXAMPLE_STAKE_POOL_PARAMS,
            spp_account_address=dataclasses.replace(
                EXAMPLE_STAKE_POOL_PARAMS.spp_account_address, account_id=AccountId(owner)
            ),
        )
        return _stake_pool_state(spp)

    nes = with_pstate(
        def_nes(),
        ps_stake_pools={
            p_abstain: pool(key(31)),
            p_no_conf: pool(script(32)),
            p_drep: pool(key(33)),
        },
    )
    nes = with_accounts(
        nes,
        {
            key(31): account(drep=DRepAlwaysAbstain()),
            script(32): account(drep=DRepAlwaysNoConfidence()),
            key(33): account(drep=DRepKeyHash(mk_key_hash(40))),
        },
    )
    results = [
        sq.query_stake_pool_default_vote(nes, mk_key_hash(99)),  # unregistered: DefaultNo
        sq.query_stake_pool_default_vote(nes, p_abstain),
        sq.query_stake_pool_default_vote(nes, p_no_conf),
    ]
    assert_golden("queryStakePoolDefaultVote", results, q.enc_default_vote)
    assert sq.query_stake_pool_default_vote(nes, p_drep) is DefaultVote.DEFAULT_NO


def test_query_stake_pool_delegs_and_rewards() -> None:
    """``queryStakePoolDelegsAndRewardsExamples`` (E:287-301)."""
    nes = with_accounts(
        def_nes(),
        {
            key(1): account(balance=1_000_000, pool=mk_key_hash(10)),
            script(2): account(balance=0, pool=mk_key_hash(20)),
            key(3): account(balance=9),  # not asked for
        },
    )
    results = [
        sq.query_stake_pool_delegs_and_rewards(nes, NONE),  # no "empty means all" here
        sq.query_stake_pool_delegs_and_rewards(nes, {key(1), script(2), key(4)}),
    ]
    assert_golden("queryStakePoolDelegsAndRewards", results, q.enc_stake_pool_delegs_and_rewards)
    delegs, rewards = sq.query_stake_pool_delegs_and_rewards(
        with_accounts(def_nes(), {key(5): account(balance=3)}), {key(5)}
    )
    assert delegs == {} and rewards == {key(5): Coin(3)}


def test_query_stake_pool_relays() -> None:
    """``queryStakePoolRelaysExamples`` (E:303-333): the pools of ``nesPd`` with relays, current
    relays first and then the pending re-registration's.
    """
    relays_1 = (
        SingleHostAddr(
            Port(3001),
            IPv4Address(bytes([192, 168, 1, 1])),
            EXAMPLE_STAKE_POOL_PARAMS.spp_relays[0].ipv6,  # toIPv6 [0x2001, 0xdb8, 0, .., 1]
        ),
        SingleHostName(Port(3001), DnsName("pool-1.relay.example")),
    )
    relays_2 = (
        SingleHostAddr(None, IPv4Address(bytes([10, 0, 0, 5])), None),
        MultiHostName(DnsName("_relay._tcp.pool-2.example")),
    )
    k1, k2, k3 = mk_key_hash(1), mk_key_hash(2), mk_key_hash(3)

    def ips(r: Fraction) -> IndividualPoolStake:
        return IndividualPoolStake(r, CompactCoin(1), EXAMPLE_VRF, None)

    nes = dataclasses.replace(
        def_nes(),
        nes_pd=PoolDistr(
            {k1: ips(Fraction(1, 4)), k2: ips(Fraction(3, 8)), k3: ips(Fraction(1, 8))},
            NonZero(Coin(8)),
        ),
    )
    with_relays = lambda rs: dataclasses.replace(EXAMPLE_STAKE_POOL_PARAMS, spp_relays=rs)  # noqa: E731
    nes = with_pstate(
        nes,
        ps_stake_pools={
            k1: _stake_pool_state(with_relays(relays_1[:1])),
            k2: _stake_pool_state(with_relays(relays_2)),
            k3: _stake_pool_state(with_relays(())),  # no relay: left out
        },
        ps_future_stake_pool_params={k1: with_relays(relays_1[1:])},
    )
    results = [sq.query_stake_pool_relays(def_nes()), sq.query_stake_pool_relays(nes)]
    assert_golden("queryStakePoolRelays", results, q.enc_stake_pool_relays)


def test_query_drep_delegatees() -> None:
    """``queryDRepDelegateesExamples`` (E:335-344): accounts without a DRep are left out."""
    nes = with_accounts(
        def_nes(),
        {
            key(1): account(drep=DRepKeyHash(mk_key_hash(10))),
            script(2): account(drep=DRepScriptHash(mk_script_hash(20))),
            key(3): account(drep=DRepAlwaysAbstain()),
            key(4): account(drep=DRepAlwaysNoConfidence()),
            key(5): account(pool=mk_key_hash(7)),
        },
    )
    results = [sq.query_drep_delegatees(def_nes(), NONE), sq.query_drep_delegatees(nes, NONE)]
    assert_golden("queryDRepDelegatees", results, q.enc_drep_delegatees)
    assert sq.query_drep_delegatees(nes, {key(3), key(5)}) == {key(3): DRepAlwaysAbstain()}


def test_query_drep_delegations() -> None:
    """``queryDRepDelegationsExamples`` (E:346-358).

    The second example maps ``DRepAlwaysNoConfidence`` to the empty set. No state gives
    that through ``queryDRepDelegations``: the predefined DReps are answered by folding the
    accounts with ``Map.insertWith``, which only ever adds a delegator (Query.hs:226-236).
    So the golden is checked with that entry added to the query's answer, and the query
    is checked on the other three.
    """
    k1, s2 = DRepKeyHash(mk_key_hash(1)), DRepScriptHash(mk_script_hash(2))
    nes = with_accounts(
        def_nes(),
        {
            key(10): account(drep=k1),
            script(11): account(drep=k1),
            key(20): account(drep=s2),
            key(30): account(drep=DRepAlwaysAbstain()),
            key(40): account(pool=mk_key_hash(1)),
        },
    )
    answer = sq.query_drep_delegations(nes, NONE)
    assert answer == {
        k1: frozenset({key(10), script(11)}),
        s2: frozenset({key(20)}),
        DRepAlwaysAbstain(): frozenset({key(30)}),
    }
    results = [
        sq.query_drep_delegations(def_nes(), NONE),
        {**answer, DRepAlwaysNoConfidence(): NONE},
    ]
    assert_golden("queryDRepDelegations", results, q.enc_drep_delegations)
    # Only credentials asked: the registered DReps' ``drepDelegs`` (Query.hs:219-221).
    registered = with_vstate(
        nes,
        vs_dreps={
            key(1): DRepState(5, None, CompactCoin(0), frozenset({key(10), script(11)})),
            script(2): DRepState(5, None, CompactCoin(0), frozenset({key(20)})),
        },
    )
    assert sq.query_drep_delegations(registered, {k1, DRepKeyHash(mk_key_hash(9))}) == {
        k1: frozenset({key(10), script(11)})
    }
    # A predefined DRep among them: the account fold, filtered to the requested ones.
    assert sq.query_drep_delegations(registered, {s2, DRepAlwaysAbstain()}) == {
        s2: frozenset({key(20)}),
        DRepAlwaysAbstain(): frozenset({key(30)}),
    }


def test_query_drep_stake_distr() -> None:
    """``queryDRepStakeDistrExamples`` (E:360-369): the finished pulser's ``psDRepDistr``."""
    distr = {
        DRepKeyHash(mk_key_hash(1)): CompactCoin(1_000_000_000),
        DRepScriptHash(mk_script_hash(2)): CompactCoin(0),
        DRepAlwaysAbstain(): CompactCoin(50),
        DRepAlwaysNoConfidence(): CompactCoin(100),
    }
    nes = completed(def_nes(), PulsingSnapshot(ps_drep_distr=distr))
    results = [sq.query_drep_stake_distr(def_nes(), NONE), sq.query_drep_stake_distr(nes, NONE)]
    assert_golden("queryDRepStakeDistr", results, q.enc_drep_stake_distr)


def test_query_drep_state() -> None:
    """``queryDRepStateExamples`` (E:371-394), reached through ``updateDormantDRepExpiry``.

    10 dormant epochs at epoch 50: K1's stored expiry 90 becomes 100; S2's 0 + 10 is
    before the current epoch, so it stays 0 (Certs.hs:301-307).
    """
    stored = {
        key(1): DRepState(90, EXAMPLE_ANCHOR, CompactCoin(500_000_000), NONE),
        script(2): DRepState(0, None, CompactCoin(0), NONE),
    }
    nes = with_vstate(
        dataclasses.replace(def_nes(), nes_el=50), vs_dreps=stored, vs_num_dormant_epochs=10
    )
    results = [sq.query_drep_state(def_nes(), NONE), sq.query_drep_state(nes, NONE)]
    assert_golden("queryDRepState", results, q.enc_drep_state_map)
    assert sq.query_drep_state(nes, {script(2)}) == {script(2): stored[script(2)]}
    # No dormant epochs: the stored states as they are.
    plain = with_vstate(nes, vs_num_dormant_epochs=0)
    assert sq.query_drep_state(plain, NONE)[key(1)].drep_expiry == 90


def test_update_dormant_drep_expiry_wraps_as_word64() -> None:
    """``binOpEpochNo (+)`` is ``Word64`` addition (Certs.hs:304)."""
    vs = VState({key(1): DRepState(W64 - 1, None, CompactCoin(0), NONE)}, CommitteeState({}), 2)
    out = update_dormant_drep_expiry(0, vs)
    assert out.vs_dreps[key(1)].drep_expiry == 1 and out.vs_num_dormant_epochs == 0


def example_ratify_state() -> RatifyState:
    """The second ``queryRatifyStateExamples`` entry (E:401-440)."""
    rs = def_ratify_state()
    enact = dataclasses.replace(
        rs.rs_enact_state,
        ens_committee=Committee({key(1): 200}, unit(1, 2)),
        ens_constitution=Constitution(EXAMPLE_ANCHOR, mk_script_hash(1)),
        ens_cur_pparams=example_pparams(),
        ens_prev_pparams=ConwayPParams.empty(),
        ens_treasury=Coin(1_000_000_000),
        ens_withdrawals={key(1): Coin(500_000_000), script(2): Coin(250_000_000)},
    )
    gas = GovActionState(_gid(1), {}, {}, {}, EXAMPLE_PROPOSAL_PROCEDURE, 100, 130)
    return RatifyState(enact, (gas,), frozenset({_gid(99)}), True)


def _gid(n: int) -> GovActionId:
    """``mkGid n = GovActionId (TxId (mkDummySafeHash n)) (GovActionIx 0)`` (E:443-447, 622-626)."""
    from vibe.cardano.core_types import TxId

    return GovActionId(TxId(mk_dummy_safe_hash(n)), 0)


def test_query_ratify_state() -> None:
    """``queryRatifyStateExamples = [def, ..]`` (E:396-447): the finished pulser's ratify state."""
    rs = example_ratify_state()
    results = [
        sq.query_ratify_state(def_nes()),
        sq.query_ratify_state(completed(def_nes(), rs=rs)),
    ]
    assert results == [def_ratify_state(), rs]
    assert_golden("queryRatifyState", results, q.enc_ratify_state)


def test_query_registered_drep_stake_distr() -> None:
    """``queryRegisteredDRepStakeDistrExamples`` (E:449-456): instant stake plus proposal
    deposits of each registered DRep's delegators.
    """
    nes = with_vstate(
        def_nes(),
        vs_dreps={
            key(1): DRepState(5, None, CompactCoin(0), frozenset({key(10), key(11)})),
            script(2): DRepState(5, None, CompactCoin(0), frozenset({key(12)})),  # no stake
        },
    )
    nes = with_utxo_state(
        nes,
        utxos_instant_stake=ConwayInstantStake(
            {key(10): CompactCoin(600_000_000), key(11): CompactCoin(400_000_000)}
        ),
    )
    results = [
        sq.query_registered_drep_stake_distr(def_nes(), NONE),
        sq.query_registered_drep_stake_distr(nes, NONE),
    ]
    assert_golden("queryRegisteredDRepStakeDistr", results, q.enc_registered_drep_stake_distr)


def test_query_registered_drep_stake_distr_adds_proposal_deposits() -> None:
    """``stakeAndDeposits`` (Query.hs:283-285): a delegator's instant stake ``<>`` the
    deposits of the proposals returning to it, either alone, or 0 with neither.

    No golden has proposals (the Haskell example state has none) and the Haskell vectors
    cannot hold any until m7.1.4, so this pins the deposit side by hand: K0 is the return
    account of two example proposals (1,000 ADA each) and has instant stake, K10 has only
    stake, K12 has neither.
    """
    from vibe.cardano.ledger.eras.conway.governance.proposals import empty_proposals

    props = example_proposals()
    one, two = props[0], props[2]
    assert one.gas_proposal_procedure.return_addr.account_id.credential == key(0)
    proposals = dataclasses.replace(empty_proposals(), p_props={one.gas_id: one, two.gas_id: two})
    nes = with_vstate(
        def_nes(),
        vs_dreps={
            key(1): DRepState(5, None, CompactCoin(0), frozenset({key(0), key(10)})),
            script(2): DRepState(5, None, CompactCoin(0), frozenset({key(12)})),
        },
    )
    nes = with_utxo_state(
        nes,
        utxos_instant_stake=ConwayInstantStake(
            {key(0): CompactCoin(7), key(10): CompactCoin(600_000_000)}
        ),
    )
    nes = with_gov(nes, cgs_proposals=proposals)
    assert sq.query_registered_drep_stake_distr(nes, NONE) == {
        key(1): Coin(7 + 2 * 1_000_000_000 + 600_000_000),
        script(2): Coin(0),
    }
    # Only the deposits: a delegator with no instant stake still counts its deposits.
    no_stake = with_utxo_state(nes, utxos_instant_stake=ConwayInstantStake({}))
    assert sq.query_registered_drep_stake_distr(no_stake, {key(1)}) == {
        key(1): Coin(2 * 1_000_000_000)
    }


def _pool_parameters_examples() -> dict[KeyHash, Any]:
    """The second ``queryPoolParametersExamples`` entry (E:458-486)."""
    ex = EXAMPLE_STAKE_POOL_PARAMS
    k99, k100 = mk_key_hash(99), mk_key_hash(100)
    return {
        ex.spp_id: ex,
        k99: dataclasses.replace(
            ex,
            spp_id=k99,
            spp_pledge=Coin(100_000_000),
            spp_cost=Coin(340_000_000),
            spp_relays=(
                SingleHostAddr(Port(3001), IPv4Address(bytes([10, 0, 0, 1])), None),
                MultiHostName(DnsName("_relay._tcp.pool-99.example")),
            ),
        ),
        k100: dataclasses.replace(
            ex, spp_id=k100, spp_pledge=Coin(0), spp_cost=Coin(170_000_000), spp_metadata=None
        ),
    }


def test_query_pool_parameters() -> None:
    """``queryPoolParametersExamples`` (E:458-486): ``stakePoolStateToStakePoolParams`` of the
    registered pools asked for (no "empty means all").
    """
    params = _pool_parameters_examples()
    nes = with_pstate(
        def_nes(), ps_stake_pools={k: _stake_pool_state(p) for k, p in params.items()}
    )
    results = [
        sq.query_pool_parameters(Network.TESTNET, nes, NONE),
        sq.query_pool_parameters(Network.TESTNET, nes, {*params, mk_key_hash(5)}),
    ]
    assert_golden("queryPoolParameters", results, q.enc_pool_parameters)


def test_query_pool_state() -> None:
    """``queryPoolStateExamples`` (E:488-513).

    The second example's deposits are keyed by ``mkKeyHash 1`` and ``mkKeyHash 99`` while its
    registered pools are ``sppId exampleStakePoolParams`` (the hash of ``mkDSIGNKeyPair 1``'s
    key, not ``mkKeyHash 1``) and ``mkKeyHash 99``. ``mkQueryPoolStateResult`` takes the
    deposits from the same pools as the parameters (Query.hs:501-510), so no state produces
    it; the golden is checked against the transcribed value, and the query against the same
    state with the deposit under the registered pool's id.
    """
    ex = EXAMPLE_STAKE_POOL_PARAMS
    k99, k100 = mk_key_hash(99), mk_key_hash(100)
    p99 = dataclasses.replace(ex, spp_id=k99)
    p100 = dataclasses.replace(ex, spp_id=k100)
    transcribed = sq.QueryPoolStateResult(
        {ex.spp_id: ex, k99: p99},
        {k100: p100},
        {k99: 250},
        {mk_key_hash(1): Coin(500_000_000), k99: Coin(500_000_000)},
    )
    empty = sq.query_pool_state(def_nes(), None, Network.TESTNET)
    assert_golden("queryPoolState", [empty, transcribed], q.enc_query_pool_state_result)
    nes = with_pstate(
        def_nes(),
        ps_stake_pools={ex.spp_id: _stake_pool_state(ex), k99: _stake_pool_state(p99)},
        ps_future_stake_pool_params={k100: p100},
        ps_retiring={k99: 250},
    )
    got = sq.query_pool_state(nes, None, Network.TESTNET)
    assert got == dataclasses.replace(
        transcribed, qpsr_deposits={ex.spp_id: Coin(500_000_000), k99: Coin(500_000_000)}
    )
    only = sq.query_pool_state(nes, {k99, k100}, Network.TESTNET)
    assert set(only.qpsr_stake_pool_params) == {k99} and set(
        only.qpsr_future_stake_pool_params
    ) == {k100}


def test_query_future_pparams() -> None:
    """``queryFuturePParamsExamples = [Nothing, Just def, Just examplePParams]`` (E:515-516)."""
    futures = [
        NoPParamsUpdate(),
        PotentialPParamsUpdate(ConwayPParams.empty()),
        DefinitePParamsUpdate(example_pparams()),
    ]
    results = [sq.query_future_pparams(with_gov(def_nes(), cgs_future_pparams=f)) for f in futures]
    assert_golden("queryFuturePParams", results, q.enc_future_pparams)
    assert (
        sq.query_future_pparams(
            with_gov(def_nes(), cgs_future_pparams=PotentialPParamsUpdate(None))
        )
        is None
    )


def test_query_gov_state() -> None:
    """``queryGovStateExamples`` (E:518-546)."""
    second = dataclasses.replace(
        empty_conway_gov_state(),
        cgs_committee=Committee({key(1): 200, key(2): 300, script(3): 250}, unit(2, 3)),
        cgs_constitution=Constitution(EXAMPLE_ANCHOR, mk_script_hash(1)),
        cgs_cur_pparams=example_pparams(),
        cgs_prev_pparams=ConwayPParams.empty(),
        cgs_future_pparams=DefinitePParamsUpdate(example_pparams()),
    )
    results = [
        sq.query_gov_state(def_nes()),
        sq.query_gov_state(with_utxo_state(def_nes(), utxos_gov_state=second)),
    ]
    assert_golden("queryGovState", results, q.enc_gov_state)


def example_proposals() -> tuple[GovActionState, ...]:
    """The second ``queryProposalsExamples`` entry (E:548-620)."""
    ppu = example_pparams_update_max_bb_size()
    assert ppu.cpp_max_b_b_size == 65536  # ppuMaxBBSizeL .~ SJust 65536 (C:280)
    assert ppu.cpp_committee_min_size == 7  # the Conway fields (C:416-421)
    assert ppu.cpp_d_rep_activity is not None and ppu.cpp_d_rep_activity.un_epoch_interval == 20
    return (
        GovActionState(_gid(1), {}, {}, {}, EXAMPLE_PROPOSAL_PROCEDURE, 100, 130),
        GovActionState(
            _gid(2),
            {key(1): Vote.VOTE_YES},
            {key(2): Vote.VOTE_NO},
            {mk_key_hash(3): Vote.ABSTAIN},
            EXAMPLE_PROPOSAL_PROCEDURE_HARD_FORK,
            50,
            80,
        ),
        GovActionState(_gid(3), {}, {}, {}, EXAMPLE_PROPOSAL_PROCEDURE_TREASURY, 60, 90),
        GovActionState(
            _gid(4),
            {},
            {key(4): Vote.ABSTAIN, script(5): Vote.VOTE_YES},
            {},
            EXAMPLE_PROPOSAL_PROCEDURE_NO_CONFIDENCE,
            70,
            100,
        ),
        GovActionState(_gid(5), {}, {}, {}, EXAMPLE_PROPOSAL_PROCEDURE_UPDATE_COMMITTEE, 80, 110),
        GovActionState(_gid(6), {}, {}, {}, EXAMPLE_PROPOSAL_PROCEDURE_NEW_CONSTITUTION, 90, 120),
        GovActionState(
            _gid(7),
            {key(11): Vote.VOTE_YES},
            {key(22): Vote.VOTE_YES},
            {mk_key_hash(33): Vote.VOTE_YES},
            example_proposal_procedure_parameter_change(ppu),
            100,
            130,
        ),
    )


def test_query_proposals() -> None:
    """``queryProposalsExamples`` (E:548-626): the pulser's proposals, in order."""
    props = example_proposals()
    nes = completed(def_nes(), PulsingSnapshot(ps_proposals=props))
    results = [sq.query_proposals(def_nes(), NONE), sq.query_proposals(nes, NONE)]
    assert results == [(), props]
    assert_golden("queryProposals", results, q.enc_proposals)


def test_query_proposals_reads_the_pulser() -> None:
    """``queryProposals`` reads the pulser's proposals, filtered by id (Query.hs:430-445)."""
    props = example_proposals()
    nes = completed(def_nes(), PulsingSnapshot(ps_proposals=props))
    assert sq.query_proposals(nes, NONE) == props
    assert sq.query_proposals(nes, {_gid(3), _gid(42)}) == (props[2],)
    # A pulsing pulser answers with its ``dpProposals`` (Query.hs:438).
    pulsing = with_gov(
        def_nes(), cgs_drep_pulsing_state=DRPulsing(SimpleNamespace(dp_proposals=props[:2]))
    )  # type: ignore[arg-type]
    assert sq.query_proposals(pulsing, NONE) == props[:2]


def _pool_snap(stake: int, delegators: int) -> StakePoolSnapShot:
    """A snapshot entry; the query reads only ``spssStake`` and ``spssNumDelegators``."""
    return StakePoolSnapShot(
        CompactCoin(stake),
        Fraction(0),
        NONE,
        Coin(0),
        EXAMPLE_VRF,
        None,
        Coin(0),
        Coin(0),
        unit(0, 1),
        delegators,
        AccountId(key(0)),
    )


def snapshots_nes(major: int) -> NewEpochState:
    """Mark/set/go snapshots giving the second ``queryStakeSnapshotsExamples`` entry (E:636-659).

    K2 is in the mark snapshot with no stake and no delegators; K3 is everywhere with no
    stake and no delegators, so neither selection keeps it.
    """
    k1, k2, k3 = mk_key_hash(1), mk_key_hash(2), mk_key_hash(3)
    empty = empty_snap_shots()

    def snap(total: int, pools: Mapping[KeyHash, StakePoolSnapShot]) -> SnapShot:
        return SnapShot(ActiveStake({}), NonZero(Coin(total)), pools)

    snaps = dataclasses.replace(
        empty,
        ss_stake_mark=dataclasses.replace(
            empty.ss_stake_mark,
            ms_snap_shot=snap(
                5_000_000_000,
                {k1: _pool_snap(1_000_000_000, 3), k2: _pool_snap(0, 0), k3: _pool_snap(0, 0)},
            ),
        ),
        ss_stake_set=dataclasses.replace(
            empty.ss_stake_set,
            ss_snap_shot=snap(
                4_500_000_000,
                {
                    k1: _pool_snap(900_000_000, 3),
                    k2: _pool_snap(500_000_000, 1),
                    k3: _pool_snap(0, 0),
                },
            ),
        ),
        ss_stake_go=dataclasses.replace(
            empty.ss_stake_go,
            gs_snap_shot=snap(
                4_000_000_000, {k1: _pool_snap(800_000_000, 2), k2: _pool_snap(250_000_000, 1)}
            ),
        ),
    )
    pp = dataclasses.replace(ConwayPParams.empty(), cpp_protocol_version=ProtVer(major, 0))
    return with_gov(with_es(def_nes(), es_snapshots=snaps), cgs_cur_pparams=pp)


@pytest.mark.parametrize("major", [9, 10, 11])
def test_query_stake_snapshots(major: int) -> None:
    """``queryStakeSnapshotsExamples`` (E:628-660), at both sides of the PV11 change
    (Query.hs:689-706): delegator count before 11, stake from 11.
    """
    results = [
        sq.query_stake_snapshots(def_nes(), None),
        sq.query_stake_snapshots(snapshots_nes(major), None),
    ]
    assert_golden("queryStakeSnapshots", results, q.enc_stake_snapshots)


def test_query_stake_snapshots_requested_pools() -> None:
    """Requested pools: kept with zeros before 11, dropped without stake from 11."""
    k1, k3, k9 = mk_key_hash(1), mk_key_hash(3), mk_key_hash(9)
    old = sq.query_stake_snapshots(snapshots_nes(10), {k1, k3, k9})
    assert set(old.ss_stake_snapshots) == {k1, k3, k9}
    assert old.ss_stake_snapshots[k9] == sq.StakeSnapshot(Coin(0), Coin(0), Coin(0))
    new = sq.query_stake_snapshots(snapshots_nes(11), {k1, k3, k9})
    assert set(new.ss_stake_snapshots) == {k1}


# ---------------------------------------------------------------------------
# DecCBOR: every golden decodes and re-encodes
# ---------------------------------------------------------------------------

#: The result codecs, by golden name (``queryNonMyopicMemberRewards`` has no ledger-api
#: golden; ``test_non_myopic`` checks it against the consensus one).
DECODE = {n: c for n, c in q.QUERY_RESULT_CODECS.items() if n != "queryNonMyopicMemberRewards"}


def test_every_golden_has_a_codec() -> None:
    assert sorted(p.stem for p in QUERIES.glob("*.cbor")) == sorted(DECODE)


@pytest.mark.parametrize("name", sorted(DECODE))
def test_query_result_decode_reencode(name: str) -> None:
    dec, enc = DECODE[name]
    data = golden(name)
    results = decode_full(11, name, lambda d: decode_list(d, dec), data)
    assert encode_results(results, enc) == data
