"""Inputs of the state-query vectors: Conway ``NewEpochState``s and the queries asked of them.

``infra/ledger-oracle/scripts/gen-query-vectors.sh`` runs this module to write the
requests, has Haskell's own query functions answer them (``query-vectors``,
infra/ledger-oracle/README.md, "State-query vectors"), and stores states, requests and
answers in ``tests/conformance/vectors/ledger/state_query/query.json``.
``test_query_vectors`` rebuilds the same states here, checks that they encode to the
stored bytes (so Haskell answered for these very states) and requires vibe's answers to
equal Haskell's.

The states are deterministic (one ``random.Random`` seed, lists and sorted keys only, so
``PYTHONHASHSEED`` does not matter). Some are aimed at the branches Haskell decides:
the PV 11 change of ``queryStakeSnapshots`` (delegator count against stake, the
``Word64`` sum), ``updateDormantDRepExpiry`` at ``expiry + dormant == epoch`` and its
wrap, committee terms ending this epoch, and the non-myopic pledge check at pledge ==
owners' stake. The rest are random within the ranges Haskell decodes. No state holds
proposals: encoding a ``GovActionState`` waits for m7.1.4's ``serialise_account_address``.

``poolsByTotalStakeFraction`` (``GetStakeDistribution2``, M7.4.20b) is asked of every
state at the default ``maxLovelaceSupply``. The non-myopic states and three states of
its own (no active stake; pools with delegators but no stake; stake delegated to an
unregistered pool or held by an unregistered credential) are also asked at supplies
that make the total stake 0 (the ``%?`` branch), 1, equal to the active stake, and -1
(reserves above the supply: unreachable on a chain, but Haskell answers it). These
cases are appended after every earlier draw, so the earlier states and requests are
unchanged.

Usage (from packages/vibe-cardano): ``python -m tests.ledger.api.query_vector_cases DIR``
writes ``DIR/requests.txt`` (one exporter request per line) and ``DIR/layout.json``.
"""

from __future__ import annotations

import dataclasses
import json
import random
import struct
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from vibe.cardano.binary.encoder import Encoder, encode_set
from vibe.cardano.core_types import Credential
from vibe.cardano.ledger.api import query_codec as q
from vibe.cardano.ledger.api import state_query as sq
from vibe.cardano.ledger.core.address import AccountId
from vibe.cardano.ledger.core.base_types import (
    DnsName,
    Network,
    NonNegativeInterval,
    NonZero,
    ProtVer,
)
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import key_hash_obj
from vibe.cardano.ledger.core.state.cert_state import (
    CommitteeHotCredential,
    CommitteeMemberResigned,
    CommitteeState,
)
from vibe.cardano.ledger.core.state.chain_account import ChainAccountState
from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake, PoolDistr
from vibe.cardano.ledger.core.state.snapshots import (
    ActiveStake,
    SnapShot,
    StakePoolSnapShot,
    empty_snap_shots,
)
from vibe.cardano.ledger.core.state.stake_pool import SingleHostName, mk_stake_pool_state
from vibe.cardano.ledger.core.state_codec import (
    cred_ord,
    enc_credential,
    enc_drep,
    enc_pool_distr,
)
from vibe.cardano.ledger.eras.conway.governance._wire import drep_key
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import PulsingSnapshot
from vibe.cardano.ledger.eras.conway.governance.state import Committee
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.ledger.eras.conway.state.stake import ConwayInstantStake
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
from vibe.cardano.ledger.eras.conway.tx_cert import (
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
    DRepKeyHash,
    DRepScriptHash,
)
from vibe.cardano.ledger.eras.shelley import pool_rank as pr
from vibe.cardano.ledger.eras.shelley.api import wallet
from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState, encode_new_epoch_state
from vibe.cardano.ledger.eras.shelley.pool_rank import NonMyopic

from .haskell_examples import (
    EXAMPLE_ANCHOR,
    EXAMPLE_STAKE_POOL_PARAMS,
    EXAMPLE_VRF,
    key,
    mk_key_hash,
    mk_script_hash,
    script,
    unit,
)
from .test_state_query import (
    account,
    completed,
    def_nes,
    def_ratify_state,
    with_accounts,
    with_es,
    with_gov,
    with_pstate,
    with_utxo_state,
    with_vstate,
)

SEED = 20261225
W64 = 1 << 64
MAX_SUPPLY = 45_000_000_000_000_000
VERSION = 11  # Conway's eraProtVerHigh: the exporter's DecCBOR/EncCBOR version


@dataclass(frozen=True, slots=True)
class Case:
    """One request: ``query`` over ``states[state]`` with hex-CBOR ``args``; ``ours`` answers it."""

    state: int
    query: str
    args: tuple[str, ...]
    ours: Callable[[NewEpochState], str]


@dataclass(frozen=True, slots=True)
class Built:
    states: list[NewEpochState]
    cases: list[Case]
    percentile: list[tuple[float, ...]]


# -- argument encodings (the exporter decodes them with DecCBOR at version 11) ----------


def _uniq(s: Sequence[Any]) -> list[Any]:
    """A set's elements once each (Haskell's set decoder rejects duplicates)."""
    return list(dict.fromkeys(s))


def _hex(f: Callable[[Encoder], None]) -> str:
    e = Encoder(VERSION)
    f(e)
    return e.result().hex()


def _creds(s: Sequence[Credential]) -> str:
    return _hex(lambda e: encode_set(e, enc_credential, _uniq(s), key=cred_ord))


def _dreps(s: Sequence[Any]) -> str:
    return _hex(lambda e: encode_set(e, enc_drep, _uniq(s), key=drep_key))


def _key_hashes(s: Sequence[bytes]) -> str:
    return _hex(lambda e: encode_set(e, lambda e, x: e.encode_bytes(x), _uniq(s)))


def _statuses(s: Sequence[sq.MemberStatus]) -> str:
    return _hex(lambda e: encode_set(e, lambda e, x: e.encode_word(int(x)), _uniq(s), key=int))


def _either_key(k: Coin | Credential) -> tuple[int, Any]:
    return (0, k.un_coin) if isinstance(k, Coin) else (1, cred_ord(k))


def _either_set(s: Sequence[Coin | Credential]) -> str:
    def one(e: Encoder, k: Coin | Credential) -> None:
        e.encode_list_len(2)
        if isinstance(k, Coin):
            e.encode_word(0)
            e.encode_word(k.un_coin)
        else:
            e.encode_word(1)
            enc_credential(e, k)

    return _hex(lambda e: encode_set(e, one, _uniq(s), key=_either_key))


def f32_bits(x: float) -> str:
    return format(struct.unpack("<I", struct.pack("<f", x))[0], "x")


def f64_bits(x: float) -> str:
    return format(struct.unpack("<Q", struct.pack("<d", x))[0], "x")


# -- state building blocks ---------------------------------------------------------------


class _Gen:
    def __init__(self, seed: int) -> None:
        self.r = random.Random(seed)

    def cred(self, lo: int = 0, hi: int = 12) -> Credential:
        n = self.r.randint(lo, hi)
        return key(n) if self.r.random() < 0.5 else script(n)

    def drep(self) -> Any:
        x = self.r.random()
        if x < 0.4:
            return DRepKeyHash(mk_key_hash(self.r.randint(0, 8)))
        if x < 0.7:
            return DRepScriptHash(mk_script_hash(self.r.randint(0, 8)))
        return DRepAlwaysAbstain() if x < 0.85 else DRepAlwaysNoConfidence()

    def pool_id(self) -> bytes:
        return mk_key_hash(100 + self.r.randint(0, 8))

    def spp(self, pid: bytes) -> Any:
        relays = tuple(
            SingleHostName(None, DnsName(f"r{i}.example"))
            for i in range(self.r.choice([0, 0, 1, 2]))
        )
        return dataclasses.replace(
            EXAMPLE_STAKE_POOL_PARAMS,
            spp_id=pid,
            spp_pledge=Coin(self.r.choice([0, self.r.randint(0, 10**12)])),
            spp_cost=Coin(self.r.choice([0, 340_000_000, self.r.randint(0, 10**10)])),
            spp_margin=unit(self.r.randint(0, 10), 10),
            spp_relays=relays,
            spp_owners=frozenset(),
        )

    def pool_snap(self, stake: int, delegators: int) -> StakePoolSnapShot:
        return StakePoolSnapShot(
            CompactCoin(stake),
            Fraction(0),
            frozenset(),
            Coin(0),
            EXAMPLE_VRF,
            None,
            Coin(0),
            Coin(0),
            unit(self.r.randint(0, 10), 10),
            delegators,
            AccountId(key(0)),
        )

    def snapshot(self) -> SnapShot:
        # The total is not stored: Haskell's decoder recomputes it from the (here empty)
        # active stake, so 1 (``nonZeroOr`` 1) is the only consistent value.
        pools = {}
        for _ in range(self.r.randint(0, 6)):
            stake = self.r.choice([0, 0, 1, self.r.randint(0, 10**12), W64 - 1])
            delegators = self.r.choice([0, 0, 1, self.r.randint(0, 50)])
            pools[self.pool_id()] = self.pool_snap(stake, delegators)
        return SnapShot(ActiveStake({}), NonZero(Coin(1)), pools)

    def committee(self, epoch: int) -> Committee | None:
        if self.r.random() < 0.25:
            return None
        members = {
            self.cred(20, 30): self.r.choice(
                [0, epoch, epoch + 1, max(0, epoch - 1), self.r.randint(0, 600)]
            )
            for _ in range(self.r.randint(0, 5))
        }
        return Committee(members, unit(self.r.randint(0, 3), 3))


def _snapshots(mark: SnapShot, set_: SnapShot, go: SnapShot) -> Any:
    empty = empty_snap_shots()
    return dataclasses.replace(
        empty,
        ss_stake_mark=dataclasses.replace(empty.ss_stake_mark, ms_snap_shot=mark),
        ss_stake_set=dataclasses.replace(empty.ss_stake_set, ss_snap_shot=set_),
        ss_stake_go=dataclasses.replace(empty.ss_stake_go, gs_snap_shot=go),
    )


def _pparams(major: int, n_opt: int = 500, a0: Fraction = Fraction(3, 10)) -> ConwayPParams:
    a = NonNegativeInterval.bound_rational(a0)
    assert a is not None
    return dataclasses.replace(
        ConwayPParams.empty(), cpp_protocol_version=ProtVer(major, 0), cpp_n_opt=n_opt, cpp_a0=a
    )


def _general_state(g: _Gen) -> NewEpochState:
    """A random state for every query but the non-myopic one."""
    r = g.r
    nes = dataclasses.replace(def_nes(), nes_el=r.choice([0, 1, 50, 150, 300, r.randint(0, 1000)]))
    pools = sorted({g.pool_id() for _ in range(r.randint(0, 6))})
    ps = {
        p: mk_stake_pool_state(0, CompactCoin(500_000_000), frozenset(), g.spp(p)) for p in pools
    }
    fut = {p: g.spp(p) for p in pools if r.random() < 0.3}
    ret = {p: r.randint(0, 500) for p in pools if r.random() < 0.3}
    nes = with_pstate(nes, ps_stake_pools=ps, ps_future_stake_pool_params=fut, ps_retiring=ret)
    accts = {}
    for _ in range(r.randint(0, 10)):
        accts[g.cred()] = account(
            balance=r.choice([0, r.randint(0, 10**9)]),
            deposit=r.choice([0, 2_000_000]),
            pool=r.choice([None, g.pool_id()]),
            drep=r.choice([None, g.drep()]),
        )
    nes = with_accounts(nes, accts)
    dreps = {}
    for _ in range(r.randint(0, 6)):
        c = g.cred(0, 8)
        delegs = [g.cred() for _ in range(r.randint(0, 4))]
        dreps[c] = DRepState(
            r.choice([0, 1, 49, 50, 51, r.randint(0, 400), W64 - 1, W64 - 5]),
            r.choice([None, EXAMPLE_ANCHOR]),
            CompactCoin(r.randint(0, 10**9)),
            frozenset(delegs),
        )
    cstate: dict[Credential, Any] = {}
    for _ in range(r.randint(0, 5)):
        cold = g.cred(20, 30)
        cstate[cold] = (
            CommitteeHotCredential(g.cred(40, 45))
            if r.random() < 0.6
            else CommitteeMemberResigned(r.choice([None, EXAMPLE_ANCHOR]))
        )
    nes = with_vstate(
        nes,
        vs_dreps=dreps,
        vs_num_dormant_epochs=r.choice([0, 0, 1, 10, 500, W64 - 1]),
        vs_committee_state=CommitteeState(cstate),
    )
    nes = with_es(nes, es_snapshots=_snapshots(g.snapshot(), g.snapshot(), g.snapshot()))
    pp = _pparams(
        r.choice([9, 10, 11]),
        r.choice([0, 1, 2, 3, 500]),
        Fraction(r.randint(0, 5), r.randint(1, 5)),
    )
    nes = with_gov(nes, cgs_cur_pparams=pp, cgs_committee=g.committee(nes.nes_el))
    base = def_ratify_state()
    nxt = dataclasses.replace(
        base,
        rs_enact_state=dataclasses.replace(
            base.rs_enact_state, ens_committee=g.committee(nes.nes_el)
        ),
    )
    drep_distr = {g.drep(): CompactCoin(r.randint(0, 10**10)) for _ in range(r.randint(0, 5))}
    pool_distr = {g.pool_id(): CompactCoin(r.randint(0, 10**10)) for _ in range(r.randint(0, 5))}
    nes = completed(nes, PulsingSnapshot(ps_drep_distr=drep_distr, ps_pool_distr=pool_distr), nxt)
    inst = {}
    for c in [*accts, *(g.cred() for _ in range(r.randint(0, 4)))]:
        if r.random() < 0.7:
            inst[c] = CompactCoin(r.choice([0, r.randint(1, 10**12), W64 - 1]))
    nes = with_utxo_state(nes, utxos_instant_stake=ConwayInstantStake(inst))
    pd = {
        p: IndividualPoolStake(
            Fraction(r.randint(0, 8), 8), CompactCoin(r.randint(0, 10**9)), EXAMPLE_VRF, None
        )
        for p in [*pools, g.pool_id()]
        if r.random() < 0.7
    }
    nes = dataclasses.replace(nes, nes_pd=PoolDistr(pd, NonZero(Coin(r.randint(1, 10**12)))))
    return with_es(
        nes,
        es_chain_account_state=ChainAccountState(
            Coin(r.randint(0, 10**15)), Coin(r.randint(0, MAX_SUPPLY))
        ),
    )


def _non_myopic_state(g: _Gen) -> tuple[NewEpochState, list[Credential]]:
    """Registered pools with delegators and self-delegating owners, likelihoods for most."""
    r = g.r
    nes = def_nes()
    pools = [mk_key_hash(300 + j) for j in range(r.randint(1, 8))]
    ps, accts, inst = {}, {}, {}
    n = 0
    for j, p in enumerate(pools):
        owner = mk_key_hash(500 + j)
        delegs: list[Credential] = []
        for _ in range(r.randint(0, 4)):
            n += 1
            c = key(1000 + n) if r.random() < 0.6 else script(1000 + n)
            delegs.append(c)
            accts[c] = account(pool=p)
            inst[c] = CompactCoin(r.choice([r.randint(10**6, 10**13), r.randint(10**12, 10**15)]))
        owner_cred = key_hash_obj(owner)
        own_stake = r.randint(0, 10**12)
        if r.random() < 0.8:
            delegs.append(owner_cred)
            accts[owner_cred] = account(pool=p)
            inst[owner_cred] = CompactCoin(own_stake)
        spp = dataclasses.replace(
            g.spp(p),
            spp_owners=frozenset([owner]),
            spp_pledge=Coin(r.choice([0, own_stake, own_stake + 1, r.randint(0, 10**12)])),
        )
        ps[p] = mk_stake_pool_state(0, CompactCoin(500_000_000), frozenset(delegs), spp)
    nes = with_pstate(nes, ps_stake_pools=ps)
    nes = with_accounts(nes, accts)
    nes = with_utxo_state(nes, utxos_instant_stake=ConwayInstantStake(inst))
    pp = _pparams(
        10, r.choice([1, 2, 3, 5, 150, 500, 0]), Fraction(r.choice([0, 1, 3]), r.choice([1, 10]))
    )
    nes = with_gov(nes, cgs_cur_pparams=pp)
    lks = {
        p: pr.likelihood(r.randint(0, 40), r.uniform(1e-5, 0.05), 4320)
        for p in pools
        if r.random() < 0.8
    }
    if lks and r.random() < 0.5:
        first = next(iter(lks))
        lks[first] = pr.apply_decay(pr._f32(0.9), lks[first])
    nes = with_es(
        nes,
        es_non_myopic=NonMyopic(lks, Coin(r.randint(10**12, 10**14))),
        es_chain_account_state=ChainAccountState(
            Coin(10**15), Coin(r.choice([10**16, 13 * 10**15, MAX_SUPPLY]))
        ),
    )
    return nes, sorted(accts, key=cred_ord)


def _targeted_states() -> list[NewEpochState]:
    """States aimed at branches Haskell decides at a boundary."""
    g = _Gen(SEED + 1)
    k1, k2, k3, k4, k5 = (mk_key_hash(100 + i) for i in range(1, 6))
    out = []
    # queryStakeSnapshots: K1 has delegators but no stake, K2 stake but no delegators,
    # K3's stakes wrap to 0 as a Word64 sum, K4 is only in go, K5 sums to exactly 1.
    mark = SnapShot(
        ActiveStake({}),
        NonZero(Coin(1)),
        {
            k1: g.pool_snap(0, 3),
            k2: g.pool_snap(7, 0),
            k3: g.pool_snap(W64 - 1, 1),
            k5: g.pool_snap(W64 - 1, 0),
        },
    )
    set_ = SnapShot(
        ActiveStake({}), NonZero(Coin(1)), {k3: g.pool_snap(1, 1), k5: g.pool_snap(2, 0)}
    )
    go = SnapShot(ActiveStake({}), NonZero(Coin(1)), {k4: g.pool_snap(5, 1)})
    for major in (9, 10, 11):
        nes = with_es(def_nes(), es_snapshots=_snapshots(mark, set_, go))
        out.append(with_gov(nes, cgs_cur_pparams=_pparams(major)))
    # updateDormantDRepExpiry: expiry + dormant equal to, one below and one above the
    # epoch, and a Word64 wrap.
    dreps = {
        key(1): DRepState(40, None, CompactCoin(1), frozenset()),
        key(2): DRepState(39, None, CompactCoin(2), frozenset()),
        key(3): DRepState(41, EXAMPLE_ANCHOR, CompactCoin(3), frozenset()),
        script(4): DRepState(W64 - 5, None, CompactCoin(4), frozenset()),
    }
    for dormant in (10, 0, W64 - 1):
        nes = dataclasses.replace(def_nes(), nes_el=50)
        out.append(with_vstate(nes, vs_dreps=dreps, vs_num_dormant_epochs=dormant))
    # Committee terms at the epoch: ending now in both committees, ending now only in
    # the current one, adjusted to end now, expired last epoch, and unrecognized.
    epoch = 150
    cur = Committee(
        {key(21): epoch, key(22): epoch, key(23): 200, key(24): epoch - 1, key(25): 300},
        unit(2, 3),
    )
    nxt = Committee({key(21): epoch, key(22): 400, key(23): epoch, key(26): 10}, unit(1, 2))
    nes = with_gov(dataclasses.replace(def_nes(), nes_el=epoch), cgs_committee=cur)
    nes = with_vstate(
        nes,
        vs_committee_state=CommitteeState(
            {
                key(21): CommitteeHotCredential(key(41)),
                key(24): CommitteeMemberResigned(None),
                key(27): CommitteeHotCredential(key(42)),
            }
        ),
    )
    base = def_ratify_state()
    rs = dataclasses.replace(
        base, rs_enact_state=dataclasses.replace(base.rs_enact_state, ens_committee=nxt)
    )
    out.append(completed(nes, rs=rs))
    return out


def _stake_distribution_states() -> list[NewEpochState]:
    """States aimed at ``poolsByTotalStakeFraction``'s inputs (M7.4.20b).

    0. Two pools with registered delegators but no instant stake at all: the total
       active stake is ``nonZeroOr`` 1, both pools are in the distribution with 0
       stake; a third pool has no delegators and is left out.
    1. Active stake far below the total: lovelace-sized stakes, a pool whose one
       delegator's account delegates elsewhere (in the distribution with 0 stake),
       stake delegated to an unregistered pool (in the total active stake only) and
       instant stake of an unregistered credential (dropped).
    2. One pool holding all the stake, with large stakes.
    """
    g = _Gen(SEED + 2)
    p1, p2, p3, p9 = (mk_key_hash(700 + i) for i in (1, 2, 3, 9))

    def pool(p: bytes, delegs: Sequence[Credential]) -> Any:
        return mk_stake_pool_state(0, CompactCoin(500_000_000), frozenset(delegs), g.spp(p))

    def state(
        pools: dict[bytes, Any],
        accts: dict[Credential, Any],
        inst: dict[Credential, int],
        reserves: int,
    ) -> NewEpochState:
        nes = with_pstate(def_nes(), ps_stake_pools=pools)
        nes = with_accounts(nes, accts)
        nes = with_utxo_state(
            nes,
            utxos_instant_stake=ConwayInstantStake({c: CompactCoin(v) for c, v in inst.items()}),
        )
        return with_es(nes, es_chain_account_state=ChainAccountState(Coin(10**15), Coin(reserves)))

    c = [key(800 + i) for i in range(4)] + [script(800 + i) for i in range(4, 8)]
    out = [
        state(
            {p1: pool(p1, c[:2]), p2: pool(p2, c[2:3]), p3: pool(p3, [])},
            {c[0]: account(pool=p1), c[1]: account(pool=p1), c[2]: account(pool=p2)},
            {},
            10**16,
        ),
        state(
            {p1: pool(p1, c[:2]), p2: pool(p2, [c[2], c[4]]), p3: pool(p3, [c[3]])},
            {
                c[0]: account(pool=p1),
                c[1]: account(pool=p1),
                c[2]: account(pool=p2),
                c[3]: account(pool=p1),
                c[4]: account(pool=p2),
                c[5]: account(pool=p9),
                c[6]: account(),
            },
            {
                c[0]: 1,
                c[1]: 10**6,
                c[2]: 3,
                c[3]: 7 * 10**5,
                c[4]: 0,
                c[5]: 10**9,
                c[6]: 5,
                c[7]: 10**12,
            },
            2 * 10**16,
        ),
        state(
            {p1: pool(p1, c[:3])},
            {c[0]: account(pool=p1), c[1]: account(pool=p1), c[2]: account(pool=p1)},
            {c[0]: 10**15, c[1]: 3 * 10**15 + 7, c[2]: 1},
            MAX_SUPPLY - 5 * 10**15,
        ),
    ]
    return out


def _total_stake_supplies(nes: NewEpochState) -> list[int]:
    """``maxLovelaceSupply`` values putting the total stake at 0, 1, the active stake and -1."""
    reserves = nes.nes_es.es_chain_account_state.cas_reserves.un_coin
    snap = wallet.current_snapshot(nes)
    active = snap.ss_total_active_stake.un_non_zero.un_coin
    return _uniq([reserves, reserves + 1, reserves + active, *([reserves - 1] * (reserves > 0))])


def build() -> Built:
    """Every state and request, in vector order."""
    g = _Gen(SEED)
    r = g.r
    states: list[NewEpochState] = []
    cases: list[Case] = []

    def add(
        state: int, query: str, args: Sequence[str], enc: Any, run: Callable[[Any], Any]
    ) -> None:
        def ours(nes: NewEpochState, enc: Any = enc, run: Callable[[Any], Any] = run) -> str:
            return _hex(lambda e: enc(e, run(nes)))

        cases.append(Case(state, query, tuple(args), ours))

    def general_cases(i: int, nes: NewEpochState) -> None:
        st = nes.nes_es.es_l_state
        accts = sorted(st.ls_cert_state.dstate.ds_accounts.accounts_map, key=cred_ord)
        dreps = sorted(st.ls_cert_state.vstate.vs_dreps, key=cred_ord)
        pools = sorted(st.ls_cert_state.pstate.ps_stake_pools)
        snap_pools = sorted(
            {
                p
                for s in (
                    nes.nes_es.es_snapshots.ss_stake_mark.ms_snap_shot,
                    nes.nes_es.es_snapshots.ss_stake_set.ss_snap_shot,
                    nes.nes_es.es_snapshots.ss_stake_go.gs_snap_shot,
                )
                for p in s.ss_stake_pools_snap_shot
            }
        )

        def subset(xs: Sequence[Any], p: float = 0.5) -> list[Any]:
            return [x for x in xs if r.random() < p]

        for _ in range(2):
            c = subset([*accts, g.cred(), g.cred()]) if r.random() < 0.7 else []
            fc = frozenset(c)
            add(
                i,
                "queryStakePoolDelegsAndRewards",
                [_creds(c)],
                q.enc_stake_pool_delegs_and_rewards,
                lambda n, fc=fc: sq.query_stake_pool_delegs_and_rewards(n, fc),
            )
            add(
                i,
                "queryAccountsDeposits",
                [_creds(c)],
                q.enc_accounts_deposits,
                lambda n, fc=fc: sq.query_accounts_deposits(n, fc),
            )
            add(
                i,
                "queryDRepDelegatees",
                [_creds(c)],
                q.enc_drep_delegatees,
                lambda n, fc=fc: sq.query_drep_delegatees(n, fc),
            )
            dc = subset([*dreps, g.cred(0, 8)]) if r.random() < 0.7 else []
            fd = frozenset(dc)
            add(
                i,
                "queryDRepState",
                [_creds(dc)],
                q.enc_drep_state_map,
                lambda n, fd=fd: sq.query_drep_state(n, fd),
            )
            add(
                i,
                "queryRegisteredDRepStakeDistr",
                [_creds(dc)],
                q.enc_registered_drep_stake_distr,
                lambda n, fd=fd: sq.query_registered_drep_stake_distr(n, fd),
            )
            ds = [g.drep() for _ in range(r.choice([0, 1, 2, 4]))]
            fs = frozenset(ds)
            add(
                i,
                "queryDRepDelegations",
                [_dreps(ds)],
                q.enc_drep_delegations,
                lambda n, fs=fs: sq.query_drep_delegations(n, fs),
            )
            add(
                i,
                "queryDRepStakeDistr",
                [_dreps(ds)],
                q.enc_drep_stake_distr,
                lambda n, fs=fs: sq.query_drep_stake_distr(n, fs),
            )
            pk = [g.pool_id() for _ in range(r.choice([0, 1, 3]))]
            fp = frozenset(pk)
            add(
                i,
                "querySPOStakeDistr",
                [_key_hashes(pk)],
                q.enc_spo_stake_distr,
                lambda n, fp=fp: sq.query_spo_stake_distr(n, fp),
            )
            add(
                i,
                "querySetSnapshotStakePoolDistr",
                [_key_hashes(pk)],
                q.enc_query_result_pool_distr,
                lambda n, fp=fp: sq.query_set_snapshot_stake_pool_distr(n, fp),
            )
            for net, network in (("0", Network.TESTNET), ("1", Network.MAINNET)):
                add(
                    i,
                    "queryPoolParameters",
                    [net, _key_hashes(pk)],
                    q.enc_pool_parameters,
                    lambda n, fp=fp, w=network: sq.query_pool_parameters(w, n, fp),
                )
                mp = None if r.random() < 0.4 else fp
                add(
                    i,
                    "queryPoolState",
                    [net, "N" if mp is None else _key_hashes(sorted(mp))],
                    q.enc_query_pool_state_result,
                    lambda n, mp=mp, w=network: sq.query_pool_state(n, mp, w),
                )
            sp = None if r.random() < 0.5 else sorted({*pk, *subset([*pools, *snap_pools])})
            add(
                i,
                "queryStakeSnapshots",
                ["N" if sp is None else _key_hashes(sp)],
                q.enc_stake_snapshots,
                lambda n, sp=sp: sq.query_stake_snapshots(
                    n, None if sp is None else frozenset(sp)
                ),
            )
            cold = subset([g.cred(20, 30) for _ in range(4)]) if r.random() < 0.5 else []
            hot = subset([g.cred(40, 45) for _ in range(3)], 0.6) if r.random() < 0.4 else []
            stat = subset(list(sq.MemberStatus)) if r.random() < 0.6 else []
            add(
                i,
                "queryCommitteeMembersState",
                [_creds(cold), _creds(hot), _statuses(stat)],
                q.enc_committee_members_state,
                lambda n, a=frozenset(cold), b=frozenset(hot), s=frozenset(stat): (
                    sq.query_committee_members_state(a, b, s, n)
                ),
            )
            kp = r.choice([*pools, g.pool_id()])
            add(
                i,
                "queryStakePoolDefaultVote",
                [_hex(lambda e, kp=kp: e.encode_bytes(kp))],
                q.enc_default_vote,
                lambda n, kp=kp: sq.query_stake_pool_default_vote(n, kp),
            )
        add(i, "queryStakePoolRelays", [], q.enc_stake_pool_relays, sq.query_stake_pool_relays)
        add(i, "queryFuturePParams", [], q.enc_future_pparams, sq.query_future_pparams)
        add(i, "queryCurrentEpochNo", [], q.enc_epoch_no, sq.query_current_epoch_no)
        add(
            i,
            "queryChainAccountState",
            [],
            q.enc_chain_account_state,
            sq.query_chain_account_state,
        )

    for nes in _targeted_states():
        states.append(nes)
        general_cases(len(states) - 1, nes)
    for _ in range(30):
        states.append(_general_state(g))
        general_cases(len(states) - 1, states[-1])
    for _ in range(30):
        nes, accts = _non_myopic_state(g)
        states.append(nes)
        i = len(states) - 1
        for _ in range(2):
            ks: list[Coin | Credential] = [
                Coin(r.choice([0, 10**6, 10**9, 10**12, 10**14])),
                *r.sample(accts, min(2, len(accts))),
                key(9999),
            ]
            fk = frozenset(ks)
            add(
                i,
                "queryNonMyopicMemberRewards",
                [format(MAX_SUPPLY, "x"), _either_set(ks)],
                q.enc_non_myopic_member_rewards,
                lambda n, fk=fk: sq.query_non_myopic_member_rewards(
                    SimpleNamespace(max_lovelace_supply=MAX_SUPPLY), n, fk
                ),
            )

    pct: list[tuple[float, ...]] = [(), (pr._f32(-3.5),), tuple([pr._f32(0.0)] * 100)]
    for _ in range(120):
        n = r.choice([1, 2, 50, 99, 100, 101, 130, r.randint(0, 130)])
        lo, hi = r.choice([(-1e3, 0.0), (-1e7, 1e7), (-50.0, 50.0), (-1e38, 1e38)])
        pct.append(tuple(pr._f32(r.uniform(lo, hi)) for _ in range(n)))
    for _ in range(40):
        lk = pr.likelihood(
            r.randint(0, 60), r.uniform(1e-7, 0.05), r.choice([432000, 86400, 4320, 100])
        )
        if r.random() < 0.5:
            lk = pr.apply_decay(pr._f32(r.uniform(0.0, 1.0)), lk)
        pct.append(lk)

    # poolsByTotalStakeFraction (M7.4.20b), after every earlier draw: every state at
    # MAX_SUPPLY, then the edge supplies of the non-myopic and the aimed states.
    nmm = range(len(states) - 30, len(states))
    states.extend(_stake_distribution_states())
    aimed = range(len(states) - 3, len(states))

    def stake_distribution(i: int, supply: int) -> None:
        add(
            i,
            "poolsByTotalStakeFraction",
            [format(supply, "x")],
            enc_pool_distr,
            lambda n, s=supply: wallet.pools_by_total_stake_fraction(
                SimpleNamespace(max_lovelace_supply=s), n
            ),
        )

    for i in range(len(states)):
        stake_distribution(i, MAX_SUPPLY)
    for i in [*nmm, *aimed]:
        for supply in _total_stake_supplies(states[i]):
            stake_distribution(i, supply)
    return Built(states, cases, pct)


def requests(b: Built, states_hex: Sequence[str]) -> list[str]:
    """The exporter's request lines: the queries, then the percentile cases."""
    lines = [" ".join([c.query, states_hex[c.state], *c.args]) for c in b.cases]
    lines += [" ".join(["pct", *(f32_bits(x) for x in lk)]) for lk in b.percentile]
    return lines


def main(out: Path) -> None:
    b = build()
    states_hex = [encode_new_epoch_state(s).hex() for s in b.states]
    out.mkdir(parents=True, exist_ok=True)
    (out / "requests.txt").write_text("\n".join(requests(b, states_hex)) + "\n")
    layout = {
        "states": states_hex,
        "cases": [{"state": c.state, "query": c.query, "args": list(c.args)} for c in b.cases],
        "percentile": [[f32_bits(x) for x in lk] for lk in b.percentile],
    }
    (out / "layout.json").write_text(json.dumps(layout))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
