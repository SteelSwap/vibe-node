"""A small GOV world for the GOV rule tests: the state the Imp helpers build, and ``submit``.

The Imp tests (cardano-ledger 8af7a3a9,
eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/GovSpec.hs) build their state by
submitting transactions through the whole LEDGER rule. vibe's LEDGER is M7.4.21's, so
:class:`World` holds what those transactions leave that GOV reads (registered accounts,
DReps, pools, committee hot keys, the committee, the constitution's guardrails script
hash, the proposals) and :meth:`World.submit` runs vibe's GOV on one transaction's
typed proposals and votes, keeping the new proposals only when GOV accepts, as
``submitTx`` does.

Defaults are the Imp test's (Conway ImpTest.hs:285-300): ``govActionLifetime = 30``,
``govActionDeposit = 123``, network ``Testnet``.
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import (
    EpochInterval,
    Network,
    ProtVer,
    UnitInterval,
)
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.keys import KeyHash, ScriptHash
from vibe.cardano.ledger.core.state.cert_state import (
    CommitteeHotCredential,
    CommitteeMemberResigned,
    CommitteeState,
    DState,
    InstantaneousRewards,
    PState,
)
from vibe.cardano.ledger.core.tx_in import TxId
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    GovAction,
    GovActionId,
    ProposalProcedure,
    Vote,
    Voter,
    VotingProcedure,
    VotingProcedures,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    Proposals,
    empty_proposals,
    from_prev_gov_action_ids,
)
from vibe.cardano.ledger.eras.conway.governance.state import Committee
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.ledger.eras.conway.rules.gov import GOV, GovEnv, GovSignal
from vibe.cardano.ledger.eras.conway.state.account import ConwayAccounts, ConwayAccountState
from vibe.cardano.ledger.eras.conway.state.cert_state import ConwayCertState
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState, VState
from vibe.cardano.ledger.small_steps import (
    STS,
    TRC,
    VALIDATE_ALL,
    ApplySTSOpts,
    AssertionPolicy,
    EventPolicy,
    Rule,
    apply_sts_opts,
)

try:  # the lean core types (M7.1.4b) build credentials with functions
    from vibe.cardano.ledger.core.credential import (  # type: ignore[attr-defined]
        key_hash_obj as _key_cred,
    )
    from vibe.cardano.ledger.core.credential import (  # type: ignore[attr-defined]
        script_hash_obj as _script_cred,
    )
except ImportError:  # the record types on main
    from vibe.cardano.ledger.core.credential import KeyHashObj, ScriptHashObj

    def _key_cred(h: bytes) -> Any:
        return KeyHashObj(KeyHash(h))

    def _script_cred(h: bytes) -> Any:
        return ScriptHashObj(ScriptHash(h))


DEPOSIT = 123
LIFETIME = 30
ANCHOR = Anchor("https://vibe.example/anchor.json", b"\xaa" * 32)  # type: ignore[arg-type]
OPTS = ApplySTSOpts(AssertionPolicy.ASSERTIONS_OFF, VALIDATE_ALL, EventPolicy.EVENT_POLICY_RETURN)


def h28(tag: str) -> bytes:
    return hashlib.blake2b(tag.encode(), digest_size=28).digest()


def kh(tag: str) -> KeyHash:
    return KeyHash(h28("key/" + tag))


def cred(tag: str) -> Any:
    """A key-hash credential (``KeyHashObj <$> freshKeyHash``)."""
    return _key_cred(h28("key/" + tag))


def script_cred(tag: str) -> Any:
    return _script_cred(h28("script/" + tag))


def script_hash(tag: str) -> ScriptHash:
    return ScriptHash(h28("script/" + tag))


def acct(tag: str, network: Network = Network.TESTNET) -> AccountAddress:
    return AccountAddress(network, AccountId(cred(tag)))


def ppu(**fields: Any) -> Any:
    from vibe.cardano.ledger.eras.conway.pparams import PParamsUpdate

    return PParamsUpdate(**fields)


def unit(n: int, d: int) -> UnitInterval:
    u = UnitInterval.bound_rational(Fraction(n, d))
    assert u is not None
    return u


class LEDGER(STS):
    """The LEDGER level the Imp tests read failures at (``tryRunImpRule @"LEDGER"``).

    ``trans @GOV`` prepends GOV's failures one by one (Extended.hs:725-733), so at the
    LEDGER level they are in program order. ``injectFailure`` (``ConwayGovFailure``)
    is left out: the tests compare the GOV failures themselves.
    """

    name = "LEDGER"

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        return failure

    @classmethod
    def wrap_event(cls, sub: type[STS], event: Any) -> Any:
        return event

    @classmethod
    def transition_rules(cls) -> Sequence[Any]:
        def rule(r: Rule) -> Any:
            ctx = r.judgment_context()
            return r.trans(GOV, TRC(ctx.env, ctx.state, ctx.signal))

        return (rule,)


@dataclass(frozen=True)
class Base:
    """``Globals``' ``networkId`` (the only field GOV reads)."""

    network_id: Network = Network.TESTNET


@dataclass
class World:
    """The ledger state GOV reads, at protocol version ``pv``."""

    pv: int
    epoch: int = 10
    pp: ConwayPParams = field(init=False)
    accounts: dict[Any, ConwayAccountState] = field(default_factory=dict)
    dreps: dict[Any, DRepState] = field(default_factory=dict)
    pools: dict[KeyHash, Any] = field(default_factory=dict)
    committee_creds: dict[Any, Any] = field(default_factory=dict)
    committee: Committee | None = None
    guardrails: ScriptHash | None = None
    proposals: Proposals = field(default_factory=empty_proposals)
    txs: int = 0
    events: list[Any] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.pp = dataclasses.replace(
            ConwayPParams.empty(),
            cpp_protocol_version=ProtVer(self.pv, 0),
            cpp_gov_action_deposit=CompactCoin(DEPOSIT),
            cpp_gov_action_lifetime=EpochInterval(LIFETIME),
        )

    @property
    def bootstrap(self) -> bool:
        return self.pv == 9

    # -- what the Imp helpers register -------------------------------------------------

    def register_account(self, tag: str, network: Network = Network.TESTNET) -> AccountAddress:
        """``registerAccountAddress``: a registered account with no balance."""
        self.accounts[cred(tag)] = ConwayAccountState(CompactCoin(0), CompactCoin(0), None, None)
        return acct(tag, network)

    def register_drep(self, tag: str) -> Any:
        """``registerDRep`` / ``setupSingleDRep``: a registered DRep credential."""
        c = cred(tag)
        self.dreps[c] = DRepState(self.epoch + 100, None, CompactCoin(0), frozenset())
        return c

    def register_pool(self, tag: str) -> KeyHash:
        """``registerPool`` / ``setupPoolWithStake``: a registered pool id."""
        k = kh(tag)
        self.pools[k] = object()
        return k

    def register_initial_committee(self, n: int = 1) -> list[Any]:
        """``registerInitialCommittee``: elected members (cold keys) with authorized hot keys."""
        members = dict(self.committee.committee_members) if self.committee else {}
        hots = []
        for i in range(n):
            cold, hot = cred(f"cc-cold-{i}"), cred(f"cc-hot-{i}")
            members[cold] = self.epoch + 100
            self.committee_creds[cold] = CommitteeHotCredential(hot)
            hots.append(hot)
        self.committee = Committee(members, unit(1, 2))
        return hots

    def authorize_unelected(self, tag: str) -> Any:
        """A hot key authorized by a cold key that is not an elected member."""
        hot = cred(f"unelected-hot-{tag}")
        self.committee_creds[cred(f"unelected-cold-{tag}")] = CommitteeHotCredential(hot)
        return hot

    def resign(self, cold: Any) -> None:
        self.committee_creds[cold] = CommitteeMemberResigned(None)

    def enact_root(self, field_name: str, gaid: GovActionId | None) -> None:
        """Set the last enacted action of a purpose (what ENACT leaves; M7.4.17's)."""
        from vibe.cardano.ledger.eras.conway.governance.proposals import (
            to_prev_gov_action_ids,
        )

        prev = dataclasses.replace(
            to_prev_gov_action_ids(self.proposals.p_roots), **{field_name: gaid}
        )
        self.proposals = dataclasses.replace(
            self.proposals, p_roots=from_prev_gov_action_ids(prev)
        )

    # -- transactions ---------------------------------------------------------------------

    def cert_state(self) -> ConwayCertState:
        return ConwayCertState(
            VState(dict(self.dreps), CommitteeState(dict(self.committee_creds)), 0),
            PState({}, dict(self.pools), {}, {}),
            DState(
                ConwayAccounts(dict(self.accounts)),
                {},
                {},  # type: ignore[arg-type]
                InstantaneousRewards({}, {}, 0, 0),  # type: ignore[arg-type]
            ),
        )

    def proposal(
        self,
        action: GovAction,
        *,
        deposit: int | None = None,
        return_addr: AccountAddress | None = None,
        anchor: Anchor = ANCHOR,
    ) -> ProposalProcedure:
        """``mkProposal`` (a fresh registered return account) / ``mkProposalWithAccountAddress``."""
        if return_addr is None:
            self.txs += 1
            return_addr = self.register_account(f"return-{self.txs}")
        return ProposalProcedure(
            DEPOSIT if deposit is None else deposit, return_addr, action, anchor
        )

    def next_tx_id(self) -> TxId:
        self.txs += 1
        return TxId(hashlib.blake2b(f"tx-{self.txs}".encode(), digest_size=32).digest())  # type: ignore[arg-type]

    def submit(
        self,
        proposals: Sequence[ProposalProcedure] = (),
        votes: Mapping[Voter, Mapping[GovActionId, Vote]] | None = None,
        certs: Iterable[Any] = (),
        tx_id: TxId | None = None,
    ) -> tuple[TxId, list[Any]]:
        """GOV on one transaction; the proposals are kept only if it is accepted."""
        tx_id = self.next_tx_id() if tx_id is None else tx_id
        vps = VotingProcedures(
            {
                v: {g: VotingProcedure(vote, None) for g, vote in vs.items()}
                for v, vs in (votes or {}).items()
            }
        )
        env = GovEnv(
            tx_id, self.epoch, self.pp, self.guardrails, self.cert_state(), self.committee
        )
        sig = GovSignal(vps, tuple(proposals), tuple(certs))
        (st, failures), events = apply_sts_opts(
            LEDGER, OPTS, TRC(env, self.proposals, sig), Base()
        )
        if not failures:
            self.proposals = st
            self.events.extend(events)
        return tx_id, list(failures)

    def submit_ok(self, *a: Any, **kw: Any) -> TxId:
        tx_id, failures = self.submit(*a, **kw)
        assert failures == [], failures
        return tx_id

    def submit_gov_action(self, action: GovAction) -> GovActionId:
        """``submitGovAction``: one proposal, accepted; its id."""
        return GovActionId(self.submit_ok([self.proposal(action)]), 0)

    def vote(self, voter: Voter, gaid: GovActionId, vote: Vote = Vote.VOTE_YES) -> list[Any]:
        return self.submit(votes={voter: {gaid: vote}})[1]
