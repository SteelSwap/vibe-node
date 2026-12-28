"""M7.4.16 (VNODE-544): the DRep pulser against Haskell's ``DRepPulser``.

Haskell (cardano-ledger 8af7a3a9):
eras/conway/impl/src/Cardano/Ledger/Conway/Governance/DRepPulser.hs (``computeDRepDistr``
:200-242, ``Pulsable`` :292-316, ``finishDRepPulser`` :388-430, the high-level operations
:494-517), ``setFreshDRepPulsingState`` (.../Conway/Governance.hs:462-520),
``defaultStakePoolVote`` (.../Conway/Governance.hs:564-581) and the cardano-ledger-api
queries (libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query.hs:246-299).

* ``computeDRepDistr``'s cases, transcribed from its definition and comment (registered
  and unregistered DRep credentials, ledger #4772; the predefined DReps; pools outside the
  voting distribution; zero contributions; ``Word64`` wrapping; the voting total as a
  ``Coin``);
* the pulse size ``floor (max 1 (n % 4k))`` and the ``Pulsable`` state machine (``done``,
  the index reset, completion after the last chunk);
* deterministic Hypothesis properties: whatever the chunking and however many pulses ran,
  the finished distributions equal one fold over all accounts and an independent
  per-DRep / per-pool summation (the result is the same at every point Haskell exposes);
* the store path: a pulser over the frozen ``drep_pulser`` group pages by key (Q24) and
  equals the in-memory pulser;
* ``finishDRepPulser``'s RATIFY environment, state and signal (Q26: ``reAccounts`` is
  the ``DRepPulserAccount`` projection, read by ``defaultStakePoolVote``);
* the cardano-ledger-api goldens ``queryDRepStakeDistr`` and
  ``queryRegisteredDRepStakeDistr`` reproduced byte for byte from states whose pulser
  and registered DReps give the golden examples.
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import Credential, KeyHash, ScriptHash, TxId
from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import credential_hash, key_hash_obj, script_hash_obj
from vibe.cardano.ledger.core.state_codec import cred_ord
from vibe.cardano.ledger.eras.conway.governance import _wire as w
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
    DRComplete,
    DRepPulser,
    DRPulsing,
    OrderedAccounts,
    PulsingSnapshot,
    complete_drep_pulsing_state,
    compute_drep_distr,
    done,
    drep_pulse_size,
    extract_drep_pulsing_state,
    finish_drep_pulser,
    finish_pulsing_snapshot,
    ps_drep_distr_g,
    pulse,
    pulse_drep_pulsing_state,
)
from vibe.cardano.ledger.eras.conway.governance.enact import (
    RatifyState,
    VotingStakePoolDistr,
    reorder_actions,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    GovActionId,
    InfoAction,
    ProposalProcedure,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    GovActionState,
    empty_proposals,
    proposals_add_action,
)
from vibe.cardano.ledger.eras.conway.governance.state import (
    DefaultVote,
    default_stake_pool_vote,
)
from vibe.cardano.ledger.eras.conway.state.account import ConwayAccountState
from vibe.cardano.ledger.eras.conway.state.stake import ConwayInstantStake
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
from vibe.cardano.ledger.eras.conway.tx_cert import (
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
    DRepKeyHash,
    DRepScriptHash,
)

REPO = Path(__file__).resolve().parents[7]
QUERIES = REPO / "vendor/cardano-ledger/libs/cardano-ledger-api/golden/conway/cbor"
W64 = 1 << 64


def mk_hash(n: int) -> bytes:
    """``mkDummyHash @ADDRHASH n``: blake2b-224 of ``encCBOR n`` (Binary/Random.hs:49-50).

    ``mkKeyHash`` and ``mkScriptHash`` of Shelley/Examples.hs:570-574; small ``n`` only
    (one-byte CBOR).
    """
    assert 0 <= n < 24
    return hashlib.blake2b(bytes([n]), digest_size=28).digest()


def key_cred(n: int) -> Credential:
    return key_hash_obj(KeyHash(mk_hash(n)))


def script_cred(n: int) -> Credential:
    return script_hash_obj(ScriptHash(mk_hash(n)))


def acct(balance: int, pool: KeyHash | None = None, drep: Any = None) -> ConwayAccountState:
    return ConwayAccountState(CompactCoin(balance), CompactCoin(2_000_000), pool, drep)


def vspd(m: Mapping[KeyHash, int], total: int) -> VotingStakePoolDistr:
    return VotingStakePoolDistr(
        {k: CompactCoin(v) for k, v in m.items()}, unsafe_non_zero(Coin(total))
    )


def cc(m: Mapping[Any, int]) -> dict[Any, CompactCoin]:
    return {k: CompactCoin(v) for k, v in m.items()}


def coins(m: Mapping[Any, CompactCoin]) -> dict[Any, int]:
    return {k: v.un_compact_coin for k, v in m.items()}


def ordered(accounts: Mapping[Any, Any]) -> list[tuple[Any, Any]]:
    return sorted(accounts.items(), key=lambda kv: cred_ord(kv[0]))


def mk_pulser(
    accounts: Mapping[Any, ConwayAccountState],
    *,
    instant: Mapping[Any, int] | None = None,
    reg: Mapping[Any, Any] | None = None,
    deposits: Mapping[Any, int] | None = None,
    pools: VotingStakePoolDistr | None = None,
    size: int = 2,
    ratify: Any = None,
    proposals: tuple[GovActionState, ...] = (),
) -> DRepPulser:
    kw: dict[str, Any] = {} if ratify is None else {"dp_ratify": ratify}
    return DRepPulser(
        dp_pulse_size=size,
        dp_accounts=OrderedAccounts(accounts),
        dp_index=0,
        dp_instant_stake=ConwayInstantStake(cc(instant or {})),
        dp_voting_stake_pool_distr=pools or vspd({}, 1),
        dp_drep_distr={},
        dp_drep_state=dict(reg or {}),
        dp_current_epoch=7,
        dp_committee_state=SimpleNamespace(name="committee state"),  # type: ignore[arg-type]
        dp_enact_state=SimpleNamespace(name="enact state"),  # type: ignore[arg-type]
        dp_proposals=proposals,
        dp_proposal_deposits=cc(deposits or {}),
        dp_globals=SimpleNamespace(name="globals"),  # type: ignore[arg-type]
        dp_stake_pools={},
        **kw,
    )


def drep_state() -> DRepState:
    return DRepState(100, None, CompactCoin(500_000_000), frozenset())


POOL_A = KeyHash(mk_hash(20))
POOL_B = KeyHash(mk_hash(21))
POOL_UNREG = KeyHash(mk_hash(22))


# ---------------------------------------------------------------------------
# computeDRepDistr (DRepPulser.hs:200-242)
# ---------------------------------------------------------------------------


def test_compute_drep_distr_cases() -> None:
    """Each branch of ``addToDRepDistr``/``addToPoolDistr``, as Haskell defines them."""
    d_reg, d_reg_script, d_unreg = key_cred(1), script_cred(2), key_cred(3)
    accounts = {
        # registered key-hash DRep: instant stake + deposit + balance
        key_cred(10): acct(7, POOL_A, DRepKeyHash(credential_hash(d_reg))),
        # registered script DRep with nothing: inserted with 0 (``insertWith``)
        key_cred(11): acct(0, None, DRepScriptHash(credential_hash(d_reg_script))),
        # unregistered DRep credential: skipped (the membership check, ledger #4772)
        key_cred(12): acct(1_000, POOL_A, DRepKeyHash(credential_hash(d_unreg))),
        # predefined DReps need no registration
        key_cred(13): acct(50),
        key_cred(14): acct(40, POOL_UNREG, DRepAlwaysNoConfidence()),
        # no DRep delegation: nothing for DReps; its deposit still reaches its pool
        key_cred(15): acct(5, POOL_B),
        script_cred(16): acct(3, None, DRepAlwaysAbstain()),
    }
    accounts[key_cred(13)] = acct(50, None, DRepAlwaysAbstain())
    instant = cc({key_cred(10): 100, key_cred(12): 9, key_cred(14): 60, key_cred(19): 1})
    deposits = cc(
        {key_cred(10): 1_000, key_cred(12): 30, key_cred(14): 7, key_cred(15): 11, key_cred(18): 4}
    )
    reg = {d_reg: drep_state(), d_reg_script: drep_state()}
    pools = vspd({POOL_A: 500, POOL_B: 0}, 900)
    drep, pool = compute_drep_distr(
        instant, reg, deposits, pools, {DRepAlwaysAbstain(): CompactCoin(1)}, ordered(accounts)
    )
    assert coins(drep) == {
        DRepKeyHash(credential_hash(d_reg)): 100 + 1_000 + 7,
        DRepScriptHash(credential_hash(d_reg_script)): 0,
        DRepAlwaysAbstain(): 1 + 50 + 3,
        DRepAlwaysNoConfidence(): 60 + 7 + 40,
    }
    # POOL_A: the deposits of 10 and 12 (12's DRep is unregistered, its pool is not);
    # POOL_B: 15's; POOL_UNREG is not in the distribution, so 14's deposit is dropped
    assert coins(pool.vspd_individual_stake) == {POOL_A: 500 + 1_000 + 30, POOL_B: 11}
    assert pool.vspd_total_voting_stake.un_non_zero == Coin(900 + 1_000 + 30 + 11)
    # pure: the inputs are unchanged
    assert coins(pools.vspd_individual_stake) == {POOL_A: 500, POOL_B: 0}


def test_compute_drep_distr_wraps_word64_and_total_is_coin() -> None:
    """``CompactForm Coin`` sums are ``Sum Word64`` (Coin.hs:150-151); the total is ``Coin``."""
    near = W64 - 5
    accounts = {
        key_cred(1): acct(near, POOL_A, DRepAlwaysAbstain()),
        key_cred(2): acct(10, POOL_A, DRepAlwaysAbstain()),
    }
    deposits = cc({key_cred(1): near, key_cred(2): 9})
    drep, pool = compute_drep_distr(
        {}, {}, deposits, vspd({POOL_A: 3}, near), {}, ordered(accounts)
    )
    assert coins(drep) == {DRepAlwaysAbstain(): (near + near + 10 + 9) % W64}
    assert coins(pool.vspd_individual_stake) == {POOL_A: (3 + near + 9) % W64}
    assert pool.vspd_total_voting_stake.un_non_zero == Coin(near + near + 9)


def test_compute_drep_distr_untouched_pools_keep_the_record() -> None:
    accounts = {key_cred(1): acct(1, POOL_A, DRepAlwaysAbstain())}
    pools = vspd({POOL_A: 3}, 3)
    _drep, pool = compute_drep_distr({}, {}, {}, pools, {}, ordered(accounts))
    assert pool is pools


# ---------------------------------------------------------------------------
# pulse size and the Pulsable state machine
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("n", "k", "size"),
    [
        (0, 2160, 1),
        (1, 2160, 1),
        (8639, 2160, 1),
        (8640, 2160, 1),
        (17_279, 2160, 1),
        (17_280, 2160, 2),
        (1_300_000, 2160, 150),
        (61, 5, 3),
        (20, 5, 1),
        (19, 5, 1),
    ],
)
def test_pulse_size(n: int, k: int, size: int) -> None:
    """``floor (max 1 (fromIntegral n %. (4 * k)))`` (Governance.hs:497, 502)."""
    assert drep_pulse_size(n, k) == size


def _accounts(n: int) -> dict[Any, ConwayAccountState]:
    return {key_cred(i): acct(i + 1, None, DRepAlwaysAbstain()) for i in range(n)}


def test_pulsing_completes_after_the_last_chunk() -> None:
    """``pulseDRepPulsingState`` becomes ``DRComplete`` on the pulse that reaches the size."""
    seen: list[Any] = []

    def ratify(g: Any, env: Any, rs: Any, sig: Any) -> Any:
        seen.append(env)
        return dataclasses.replace(rs, rs_delayed=True)

    state: Any = DRPulsing(mk_pulser(_accounts(5), size=2, ratify=ratify))
    for want_index in (2, 4):
        state = pulse_drep_pulsing_state(state)
        assert isinstance(state, DRPulsing)
        assert state.pulser.dp_index == want_index
        assert not seen  # RATIFY runs only when it completes
    state = pulse_drep_pulsing_state(state)
    assert isinstance(state, DRComplete)
    assert coins(state.snapshot.ps_drep_distr) == {DRepAlwaysAbstain(): 1 + 2 + 3 + 4 + 5}
    assert state.ratify_state.rs_delayed and len(seen) == 1
    assert pulse_drep_pulsing_state(state) is state


def test_pulse_of_a_done_pulser_resets_the_index() -> None:
    """``pulseM`` of a done pulser is ``pulser {dpIndex = 0}`` (DRepPulser.hs:298)."""
    p = mk_pulser(_accounts(3), size=5)
    p = pulse(p)
    assert done(p) and p.dp_index == 5
    q = pulse(p)
    assert q.dp_index == 0 and not done(q) and q.dp_drep_distr == p.dp_drep_distr


def test_pulser_with_no_accounts_completes_on_the_first_pulse() -> None:
    state = pulse_drep_pulsing_state(
        DRPulsing(mk_pulser({}, size=1, ratify=lambda g, e, rs, s: rs))
    )
    assert isinstance(state, DRComplete) and state.snapshot.ps_drep_distr == {}


def test_finish_does_not_run_ratify_for_the_snapshot() -> None:
    """``fst . finishDRepPulser`` is lazy in the ratify state: ``psDRepDistrG`` and the
    snapshot never run RATIFY (here a rule that raises); ``finishDRepPulser`` does.
    """

    def boom(*_: Any) -> Any:
        raise RuntimeError("RATIFY ran")

    state = DRPulsing(mk_pulser(_accounts(4), size=1, ratify=boom))
    assert coins(ps_drep_distr_g(state)) == {DRepAlwaysAbstain(): 10}
    assert coins(finish_pulsing_snapshot(state).ps_drep_distr) == {DRepAlwaysAbstain(): 10}
    with pytest.raises(RuntimeError, match="RATIFY ran"):
        finish_drep_pulser(state)


# ---------------------------------------------------------------------------
# finishDRepPulser's RATIFY inputs (DRepPulser.hs:411-430)
# ---------------------------------------------------------------------------


def _gas(i: int, deposit: int, cred: Any, action: Any = None) -> GovActionState:
    return GovActionState(
        GovActionId(TxId(bytes([i]) * 32), 0),
        {},
        {},
        {},
        ProposalProcedure(
            Coin(deposit),
            AccountAddress(0, AccountId(cred)),
            action or InfoAction(),
            Anchor("", bytes(32)),
        ),
        3,
        9,
    )


def test_finish_builds_ratify_env_state_and_signal() -> None:
    captured: dict[str, Any] = {}

    def ratify(g: Any, env: Any, rs: Any, sig: Any) -> Any:
        captured.update(g=g, env=env, rs=rs, sig=sig)
        return rs

    props = (_gas(1, 4, key_cred(1)), _gas(2, 5, key_cred(2)))
    accounts = {
        key_cred(1): acct(10, POOL_A, DRepAlwaysNoConfidence()),
        key_cred(2): acct(20, POOL_A),
    }
    p = mk_pulser(
        accounts,
        deposits={key_cred(1): 4, key_cred(2): 5},
        pools=vspd({POOL_A: 100}, 100),
        ratify=ratify,
        proposals=props,
    )
    snap, rs = finish_drep_pulser(DRPulsing(p))
    env = captured["env"]
    assert coins(env.re_drep_distr) == {DRepAlwaysNoConfidence(): 14} == coins(snap.ps_drep_distr)
    assert coins(env.re_voting_stake_pool_distr.vspd_individual_stake) == {POOL_A: 109}
    assert env.re_voting_stake_pool_distr.vspd_total_voting_stake.un_non_zero == Coin(109)
    assert coins(snap.ps_pool_distr) == {POOL_A: 109}
    assert env.re_instant_stake is p.dp_instant_stake
    assert env.re_drep_state is p.dp_drep_state is snap.ps_drep_state
    assert env.re_accounts is p.dp_accounts
    assert (env.re_current_epoch, env.re_committee_state) == (7, p.dp_committee_state)
    assert env.re_stake_pools is p.dp_stake_pools
    assert captured["g"] is p.dp_globals
    assert captured["rs"] == RatifyState(p.dp_enact_state, (), frozenset(), False)
    assert tuple(captured["sig"].un_ratify_signal) == tuple(reorder_actions(props))
    assert snap.ps_proposals is props
    # completeDRepPulsingState and extractDRepPulsingState finish the same way
    done_state = complete_drep_pulsing_state(DRPulsing(p))
    assert isinstance(done_state, DRComplete) and done_state.snapshot == snap
    assert extract_drep_pulsing_state(DRPulsing(p)) == rs
    assert extract_drep_pulsing_state(done_state) is done_state.ratify_state


def test_re_accounts_projection_gives_default_stake_pool_vote() -> None:
    """Q26: ``reAccounts`` is the ``DRepPulserAccount`` projection; ``defaultStakePoolVote``
    (Governance.hs:564-581), its only reader, sees the same DRep delegations through it.
    """
    abstain, noconf, plain = key_cred(1), key_cred(2), key_cred(3)
    accounts = {
        abstain: acct(1, POOL_A, DRepAlwaysAbstain()),
        noconf: acct(1, None, DRepAlwaysNoConfidence()),
        plain: acct(1, None, DRepKeyHash(KeyHash(mk_hash(4)))),
    }
    proj = OrderedAccounts(accounts)

    def pool(cred: Any) -> Any:
        return SimpleNamespace(sps_account_id=AccountId(cred))

    pools = {
        KeyHash(mk_hash(5)): pool(abstain),
        KeyHash(mk_hash(6)): pool(noconf),
        KeyHash(mk_hash(7)): pool(plain),
        KeyHash(mk_hash(8)): pool(key_cred(9)),  # an unregistered reward account
    }
    want = {
        KeyHash(mk_hash(5)): DefaultVote.DEFAULT_ABSTAIN,
        KeyHash(mk_hash(6)): DefaultVote.DEFAULT_NO_CONFIDENCE,
        KeyHash(mk_hash(7)): DefaultVote.DEFAULT_NO,
        KeyHash(mk_hash(8)): DefaultVote.DEFAULT_NO,
        KeyHash(mk_hash(10)): DefaultVote.DEFAULT_NO,  # not a registered pool
    }
    for pid, vote in want.items():
        assert default_stake_pool_vote(pid, pools, proj) == vote
        assert default_stake_pool_vote(pid, pools, accounts) == vote


# ---------------------------------------------------------------------------
# Properties: every exposure equals the one fold (deterministic by seed)
# ---------------------------------------------------------------------------

_DREPS = [
    DRepAlwaysAbstain(),
    DRepAlwaysNoConfidence(),
    DRepKeyHash(KeyHash(mk_hash(1))),
    DRepKeyHash(KeyHash(mk_hash(2))),  # unregistered
    DRepScriptHash(ScriptHash(mk_hash(3))),
    None,
]
_POOLS = [POOL_A, POOL_B, POOL_UNREG, None]
_REG = {key_cred(1): drep_state(), script_cred(3): drep_state()}
_amount = st.one_of(st.integers(0, 1_000_000), st.integers(W64 - 1_000, W64 - 1))


@st.composite
def _worlds(draw: Any) -> dict[str, Any]:
    n = draw(st.integers(0, 40))
    creds = [key_cred(i % 24) if i < 24 else script_cred(i - 24) for i in range(n)]
    accounts = {
        c: acct(draw(_amount), draw(st.sampled_from(_POOLS)), draw(st.sampled_from(_DREPS)))
        for c in creds
    }
    pool_creds = [*creds, key_cred(23)]
    instant = {c: draw(st.integers(1, W64 - 1)) for c in pool_creds if draw(st.booleans())}
    deposits = {c: draw(_amount) for c in pool_creds if draw(st.booleans())}
    pools = {POOL_A: draw(_amount), POOL_B: draw(_amount)}
    return {
        "accounts": accounts,
        "instant": instant,
        "deposits": deposits,
        "pools": pools,
        "total": draw(st.integers(1, 3 * W64)),
        "size": draw(st.integers(1, 12)),
        "pulses": draw(st.integers(0, 50)),
    }


def _reference(world: dict[str, Any]) -> tuple[dict[Any, int], dict[Any, int], int]:
    """Per-DRep and per-pool sums written from the definition, not as a fold."""
    drep: dict[Any, int] = {}
    pool = dict(world["pools"])
    total = world["total"]
    for c, a in world["accounts"].items():
        s, dep = world["instant"].get(c), world["deposits"].get(c)
        d = a.drep_delegation
        eligible = d is not None and (
            isinstance(d, (DRepAlwaysAbstain, DRepAlwaysNoConfidence))
            or (
                key_hash_obj(d.key_hash)
                if isinstance(d, DRepKeyHash)
                else script_hash_obj(d.script_hash)
            )
            in _REG
        )
        if eligible:
            drep[d] = (drep.get(d, 0) + (s or 0) + (dep or 0) + a.balance.un_compact_coin) % W64
        if a.stake_pool_delegation in pool and dep is not None:
            pool[a.stake_pool_delegation] = (pool[a.stake_pool_delegation] + dep) % W64
            total += dep
    return drep, pool, total


def _world_pulser(world: dict[str, Any]) -> DRepPulser:
    return mk_pulser(
        world["accounts"],
        instant=world["instant"],
        reg=_REG,
        deposits=world["deposits"],
        pools=vspd(world["pools"], world["total"]),
        size=world["size"],
    )


@settings(max_examples=200, deadline=None, derandomize=True)
@given(_worlds())
def test_finished_result_is_independent_of_the_pulses(world: dict[str, Any]) -> None:
    want_drep, want_pool, want_total = _reference(world)
    p = _world_pulser(world)
    one_fold = compute_drep_distr(
        {k: CompactCoin(v) for k, v in world["instant"].items()},
        _REG,
        {k: CompactCoin(v) for k, v in world["deposits"].items()},
        p.dp_voting_stake_pool_distr,
        {},
        ordered(world["accounts"]),
    )
    assert coins(one_fold[0]) == want_drep
    assert coins(one_fold[1].vspd_individual_stake) == want_pool
    assert one_fold[1].vspd_total_voting_stake.un_non_zero == Coin(want_total)
    # one pulse per tick, whatever the tick count: every exposure is the same
    state: Any = DRPulsing(dataclasses.replace(p, dp_ratify=lambda g, e, rs, s: rs))
    for i in range(world["pulses"] + 1):
        snap = finish_pulsing_snapshot(state)
        assert coins(snap.ps_drep_distr) == want_drep, i
        assert coins(snap.ps_pool_distr) == want_pool, i
        state = pulse_drep_pulsing_state(state)
    n, size = len(world["accounts"]), world["size"]
    want_pulses = max(1, -(-n // size))  # ceiling; an empty pulser completes on pulse 1
    assert isinstance(state, DRComplete) == (world["pulses"] + 1 >= want_pulses)
    # the partial result after i pulses is the fold of the first i chunks
    q = p
    for _ in range(min(world["pulses"], 3)):
        if done(q):  # pulseM of a done pulser only resets dpIndex (tested above)
            break
        q = pulse(q)
        prefix = ordered(world["accounts"])[: q.dp_index]
        part = compute_drep_distr(
            {k: CompactCoin(v) for k, v in world["instant"].items()},
            _REG,
            {k: CompactCoin(v) for k, v in world["deposits"].items()},
            p.dp_voting_stake_pool_distr,
            {},
            prefix,
        )
        assert q.dp_drep_distr == part[0]
        assert q.dp_voting_stake_pool_distr == part[1]


# ---------------------------------------------------------------------------
# The cardano-ledger-api goldens (Query.hs:246-285, Examples.hs:360-458)
# ---------------------------------------------------------------------------

needs_vendor = pytest.mark.skipif(not QUERIES.is_dir(), reason="vendor/cardano-ledger missing")


def _nes(
    gov_pulsing: Any, *, dreps: Any = None, instant: Any = None, proposals: Any = None
) -> Any:
    gov = SimpleNamespace(
        cgs_drep_pulsing_state=gov_pulsing, cgs_proposals=proposals or empty_proposals()
    )
    utxo = SimpleNamespace(
        utxos_gov_state=gov, utxos_instant_stake=ConwayInstantStake(cc(instant or {}))
    )
    cert = SimpleNamespace(vstate=SimpleNamespace(vs_dreps=dreps or {}))
    return SimpleNamespace(
        nes_es=SimpleNamespace(es_l_state=SimpleNamespace(ls_utxo_state=utxo, ls_cert_state=cert))
    )


def _example_world() -> tuple[DRepPulser, dict[Any, DRepState], dict[Any, int], Any]:
    """A state whose pulser and registered DReps give the second golden examples.

    ``(DRepKeyHash (mkKeyHash 1), 1e9)``, ``(DRepScriptHash (mkScriptHash 2), 0)``,
    ``(DRepAlwaysAbstain, 50)``, ``(DRepAlwaysNoConfidence, 100)`` (Examples.hs:360-369);
    registered: ``(KeyHashObj (mkKeyHash 1), 1e9)``, ``(ScriptHashObj (mkScriptHash 2),
    0)`` (Examples.hs:449-456).
    """
    d1, d2 = key_cred(1), script_cred(2)
    a1, a2, a3, a4, a5 = key_cred(10), key_cred(11), key_cred(12), key_cred(13), key_cred(14)
    accounts = {
        a1: acct(0, POOL_A, DRepKeyHash(credential_hash(d1))),
        a2: acct(0, None, DRepScriptHash(credential_hash(d2))),
        a3: acct(20, None, DRepAlwaysAbstain()),
        a4: acct(40, POOL_B, DRepAlwaysNoConfidence()),
        a5: acct(77, None, DRepKeyHash(KeyHash(mk_hash(9)))),  # unregistered: no entry
    }
    instant = {a1: 600_000_000, a3: 30, a4: 59, a5: 3}
    deposits = {a1: 400_000_000, a4: 1}
    dreps = {
        d1: DRepState(100, None, CompactCoin(500_000_000), frozenset({a1})),
        d2: DRepState(0, None, CompactCoin(0), frozenset({a2})),
    }
    proposals = empty_proposals()
    proposals = proposals_add_action(_gas(1, 400_000_000, a1), proposals)
    proposals = proposals_add_action(_gas(2, 1, a4), proposals)
    assert proposals is not None
    p = mk_pulser(
        accounts,
        instant=instant,
        reg=dreps,
        deposits=deposits,
        pools=vspd({POOL_A: 5, POOL_B: 6}, 11),
        size=1,
    )
    return p, dreps, instant, proposals


def _query_golden(rows: list[Mapping[Any, Coin]], enc_key: Any, key: Any) -> bytes:
    e = Encoder(Version(11))
    e.encode_list_len(len(rows))
    out = e.result()
    for r in rows:
        out += w.enc_map(r, enc_key, lambda c: w.enc_coin(c), key)
    return out


@needs_vendor
def test_query_drep_stake_distr_golden() -> None:
    from vibe.cardano.ledger.api.state_query import query_drep_stake_distr

    p, dreps, instant, proposals = _example_world()
    empty = mk_pulser({}, size=1)
    rows = []
    for pulser, pulses in ((empty, 0), (p, 2)):
        state: Any = DRPulsing(pulser)
        for _ in range(pulses):  # part-way through the epoch: finished on demand
            state = DRPulsing(pulse(state.pulser))
        rows.append(query_drep_stake_distr(_nes(state), frozenset()))
    got = _query_golden(rows, w.enc_drep, w.drep_key)
    assert got == (QUERIES / "queryDRepStakeDistr.cbor").read_bytes()
    # ``restrictKeys`` when DReps are given
    nes = _nes(DRPulsing(p))
    assert query_drep_stake_distr(nes, frozenset({DRepAlwaysAbstain()})) == {
        DRepAlwaysAbstain(): Coin(50)
    }


@needs_vendor
def test_query_registered_drep_stake_distr_golden() -> None:
    from vibe.cardano.ledger.api.state_query import query_registered_drep_stake_distr

    _p, dreps, instant, proposals = _example_world()
    rows = [
        query_registered_drep_stake_distr(_nes(None), frozenset()),
        query_registered_drep_stake_distr(
            _nes(None, dreps=dreps, instant=instant, proposals=proposals), frozenset()
        ),
    ]
    got = _query_golden(rows, w.enc_credential, cred_ord)
    assert got == (QUERIES / "queryRegisteredDRepStakeDistr.cbor").read_bytes()
    one = query_registered_drep_stake_distr(
        _nes(None, dreps=dreps, instant=instant, proposals=proposals),
        frozenset({script_cred(2), key_cred(9)}),
    )
    assert one == {script_cred(2): Coin(0)}


@needs_vendor
def test_query_spo_stake_distr_from_the_pulser() -> None:
    """``querySPOStakeDistr``: ``psPoolDistr`` of the finished pulser (Query.hs:287-299)."""
    from vibe.cardano.ledger.api.state_query import query_spo_stake_distr

    p, *_ = _example_world()
    nes = _nes(DRPulsing(p))
    assert query_spo_stake_distr(nes, frozenset()) == {POOL_A: Coin(400_000_005), POOL_B: Coin(7)}
    assert query_spo_stake_distr(nes, frozenset({POOL_B})) == {POOL_B: Coin(7)}


def test_drcomplete_reads_its_snapshot() -> None:
    snap = PulsingSnapshot((), cc({DRepAlwaysAbstain(): 3}), {}, {})
    rs = RatifyState(SimpleNamespace(), (), frozenset(), False)  # type: ignore[arg-type]
    state = DRComplete(snap, rs)
    assert ps_drep_distr_g(state) is snap.ps_drep_distr
    assert finish_drep_pulser(state) == (snap, rs)
    assert complete_drep_pulsing_state(state) is state
