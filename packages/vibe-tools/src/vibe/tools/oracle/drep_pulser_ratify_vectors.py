"""Freeze Haskell's RATIFY over voting stake the DRep pulser builds (plan module m7.4.16b, VNODE-662).

The route and the shared world are RATIFY's (``ratify_vectors``): the Conway devnet's
db-analyser snapshot at slot 1349 (epoch 2), edited, loaded into the 11.2.4 ledger oracle
(``load_snapshot``), ticked to slot 1500 (``tick``: TICK, NEWEPOCH, EPOCH; EPOCH ends with
``setFreshDRepPulsingState``, Conway/Rules/Epoch.hs:376) and read back (``digests`` with
``nes``). The encoder finishes the fresh pulser (``finishDRepPulser``: ``computeDRepDistr``
over every account, then RATIFY; DRepPulser.hs:388-430, 468-472), so the answered
``DRComplete`` holds Haskell's ``RatifyState`` over the pulser's own distributions.

The cases are the conway Imp ``Active voting stake`` claims (Imp/RatifySpec.hs:764-1283)
as single states whose outcome sits exactly on a threshold: UTxO (instant) stake,
reward-account balances and proposal deposits returned to an account all count as that
account's DRep's and pool's voting stake. Each margin is exact, so missing any one part,
or counting one twice, flips the outcome.

* ``drep_active_stake``: five treasury withdrawals (DRep threshold 51%, the committee
  votes yes, SPOs do not vote on withdrawals). Each one is voted yes by one new DRep
  whose single delegator holds 51M ada as instant stake only (``tw_u``), as balance only
  (``tw_r``), as deposits only (``tw_p``, one ``InfoAction`` returning there), as a third
  of each (``tw_all``, two deposits); ``tw_low`` the same minus one lovelace of deposit.
  A DRep ``N`` votes no with 49M ada less the 1000 ada of ``AlwaysNoConfidence`` stake
  (which counts as no), every other DRep abstains, so the ratio is ``x / (x + 49M ada)``
  and exactly 51M ada passes (``>=``, Ratify.hs:229-239). An account delegated to an
  unregistered DRep gets a deposit too (it counts for nothing, ledger #4772).
* ``spo_active_stake``: a security-group parameter change (SPO threshold 51%) the first
  devnet pool votes yes on, the second no, the third abstains, so the ratio is
  ``S0 / (S0 + S1)`` (Ratify.hs:197-227). The first pool's delegators add instant stake,
  a balance (both through SNAP's stake snapshot) and a returned deposit (only through
  the pulser, ``addToPoolDistr``, DRepPulser.hs:221-229), the second's instant stake and
  a deposit, to give ``S0 = 51M`` and ``S1 = 49M`` ada exactly; a child change that the
  third pool votes no on fails. ``spo_active_stake_low``: the first pool's deposit one
  lovelace less, so nothing passes.

* ``spo_default_abstain``: the second devnet pool's reward account is delegated to
  ``AlwaysAbstain``, so after bootstrap its non-vote abstains (``defaultStakePoolVote``,
  Governance.hs:564-581, read from the pulser's ``reAccounts`` and ``reStakePools``;
  ``spoAcceptedRatio``, Ratify.hs:197-227). With 5M ada more on each of the first two
  pools, a security-group change the first pool votes yes on and the third no passes
  at about 57%; counted as ``no`` the second pool's stake would sink it to about 36%.
* ``ratify_priority_order``: the pulser's ``runConwayRatify`` sorts the proposals by
  ``actionPriority`` before RATIFY (``reorderActions``, DRepPulser.hs:375-386;
  Governance/Internal.hs:540-550). Four proposals that each pass alone are submitted in
  reverse priority: a treasury withdrawal, a parameter change, a committee update and a
  no-confidence motion. Haskell ratifies the motion first, which delays the rest, so it
  is the only one enacted; RATIFY over the submission order would enact the first three
  instead (Imp ``higher action priority wins``, EnactSpec.hs:409-443, through the
  pulser).

Forty more accounts without delegations make the pulse size 2 (``numAccounts / 4k``,
Governance.hs:495), so the pulser's chunking runs too.

The devnet pools' own stake after the epoch-3 reward update (``BASE_STAKE``) is read
from the ticked RATIFY vectors (``tests/conformance/vectors/ledger/ratify``); the offline
test checks it in these states.

Usage (needs a pinned oracle image)::

    python -m vibe.tools.oracle.drep_pulser_ratify_vectors          # write
    python -m vibe.tools.oracle.drep_pulser_ratify_vectors --check  # compare
"""

from __future__ import annotations

import argparse
import json
import sys
from fractions import Fraction
from typing import Any

from vibe.tools.oracle import ratify_vectors as rv
from vibe.tools.oracle.drep_pulser_vectors import _delegate, _snapshot_dir
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, require_freezable

OUT_DIR = rv.VECTORS / "drep-pulser-ratify"
OUT = OUT_DIR / "ticked.oracle.jsonl"
META = OUT_DIR / "ticked.oracle.meta.json"
M = 1_000_000 * rv.ADA  # one million ada
#: The devnet pools' stake in the epoch-3 mark snapshot (instant stake plus balance of
#: their one delegator after the reward update), in pool-id order.
BASE_STAKE = (15_006_477_169_296, 15_008_635_225_728, 15_007_556_197_512)
NO_CONFIDENCE = 1_000 * rv.ADA  # ``ratify_vectors``' ``AlwaysNoConfidence`` stake
FILLERS = 40


def kc(tag: str, i: int = 0) -> Any:
    return rv._kc(f"avs-{tag}", i)


# -- DReps ------------------------------------------------------------------------------

#: The new DReps: one per withdrawal, and ``N``, which votes no on all of them.
DREPS = {k: kc("drep", i) for i, k in enumerate(("u", "r", "p", "all", "low", "n"))}
#: Their delegators.
DREP_ACCTS = {k: kc("drep-acct", i) for i, k in enumerate(DREPS)}
UNREG_DREP_ACCT = kc("unreg-drep-acct")
THIRD = 17 * M


def _drep_of(c: Any) -> Any:
    from vibe.cardano.ledger.core.credential import credential_hash
    from vibe.cardano.ledger.eras.conway.tx_cert import DRepKeyHash

    return DRepKeyHash(credential_hash(c))


def _account(balance: int, pool: Any, drep: Any) -> Any:
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.eras.conway.state.account import ConwayAccountState

    return ConwayAccountState(CompactCoin(balance), CompactCoin(400_000), pool, drep)


def _fillers(parts: dict[str, Any]) -> None:
    for i in range(FILLERS):
        _delegate(parts, kc("filler", i), _account(0, None, None))


def _edit_drep(parts: dict[str, Any]) -> None:
    from vibe.cardano.ledger.core.coin import CompactCoin

    stake = {  # (instant, balance) per delegator; deposits come from the proposals
        "u": (51 * M, 0),
        "r": (0, 51 * M),
        "p": (0, 0),
        "all": (THIRD, THIRD),
        "low": (THIRD, THIRD),
        "n": (49 * M - NO_CONFIDENCE, 0),
    }
    for k, (instant, balance) in stake.items():
        c = DREP_ACCTS[k]
        _delegate(parts, c, _account(balance, None, _drep_of(DREPS[k])))
        if instant:
            parts["instant"][c] = CompactCoin(instant)
    _delegate(parts, UNREG_DREP_ACCT, _account(0, None, _drep_of(kc("unregistered-drep"))))
    _fillers(parts)


def _drep_proposals() -> list[Any]:
    from vibe.cardano.ledger.eras.conway.governance.procedures import Vote

    def tw(k: str) -> Any:
        votes = {DREPS[j]: Vote.ABSTAIN for j in DREPS}
        votes[DREPS[k]] = Vote.VOTE_YES
        votes[DREPS["n"]] = Vote.VOTE_NO
        return rv.P(
            f"avs-tw-{k}",
            rv._tw((0, rv.X, 1 * rv.ADA)),
            drep="aaa.",
            extra_drep_votes=votes,
        )

    def ia(name: str, deposit: int, to: Any) -> Any:
        return rv.P(name, rv._info(), cc="....", drep="....", deposit=deposit, return_to=to)

    return [
        *(tw(k) for k in ("u", "r", "p", "all", "low")),
        ia("avs-ia-p", 51 * M, DREP_ACCTS["p"]),
        ia("avs-ia-all-1", 8 * M, DREP_ACCTS["all"]),
        ia("avs-ia-all-2", 9 * M, DREP_ACCTS["all"]),
        ia("avs-ia-low", THIRD - 1, DREP_ACCTS["low"]),
        ia("avs-ia-unreg", 5 * M, UNREG_DREP_ACCT),
    ]


# -- pools ------------------------------------------------------------------------------

POOL_ACCTS = {k: kc("pool-acct", i) for i, k in enumerate(("u0", "r0", "p0", "u1", "p1"))}
S0, S1 = 51 * M, 49 * M
R0 = D0 = D1 = 1 * M


def _pool_edit(parts: dict[str, Any]) -> None:
    from vibe.cardano.ledger.core.coin import CompactCoin

    p0, p1, _ = sorted(parts["pools"])
    for k, pool, balance, instant in (
        ("u0", p0, 0, S0 - BASE_STAKE[0] - R0 - D0),
        ("r0", p0, R0, 0),
        ("p0", p0, 0, 0),
        ("u1", p1, 0, S1 - BASE_STAKE[1] - D1),
        ("p1", p1, 0, 0),
    ):
        c = POOL_ACCTS[k]
        _delegate(parts, c, _account(balance, pool, None))
        if instant:
            parts["instant"][c] = CompactCoin(instant)
    _fillers(parts)


def _pool_proposals(d0: int) -> list[Any]:
    def ia(name: str, deposit: int, to: Any) -> Any:
        return rv.P(name, rv._info(), cc="....", drep="....", deposit=deposit, return_to=to)

    return [
        rv.P("avs-pc1", rv._pc(None, cpp_max_b_h_size=1_200), spo="yna"),
        rv.P("avs-pc2", rv._pc("avs-pc1", cpp_max_tx_size=20_000), spo="ynn"),
        ia("avs-ia-p0", d0, POOL_ACCTS["p0"]),
        ia("avs-ia-p1", D1, POOL_ACCTS["p1"]),
    ]


# -- a pool's default vote --------------------------------------------------------------

ABSTAIN_ACCTS = (kc("abstain-acct", 0), kc("abstain-acct", 1))


def _abstain_edit(parts: dict[str, Any]) -> None:
    """5M ada of instant stake more on each of the first two devnet pools."""
    from vibe.cardano.ledger.core.coin import CompactCoin

    p0, p1, _ = sorted(parts["pools"])
    for c, pool in zip(ABSTAIN_ACCTS, (p0, p1), strict=True):
        _delegate(parts, c, _account(0, pool, None))
        parts["instant"][c] = CompactCoin(5 * M)
    _fillers(parts)


# -- ratification order -----------------------------------------------------------------


def _priority_proposals() -> list[Any]:
    """Four proposals that each pass alone, in reverse ``actionPriority`` (Internal.hs:540-547)."""
    return [
        rv.P("avs-prio-tw", rv._tw((0, rv.X, 1 * rv.ADA))),
        rv.P("avs-prio-pc", rv._pc(None, cpp_key_deposit=rv._cc(500_000))),
        rv.P("avs-prio-uc", rv._uc(None, set(), {rv.M[8]: 40}, Fraction(1, 2)), spo="yy."),
        rv.P("avs-prio-nc", rv._nc(), cc="....", drep="yyy.", spo="yyy"),
    ]


CASES: dict[str, rv.Case] = {
    "drep_active_stake": rv.Case(
        _drep_proposals(),
        dreps=dict.fromkeys(DREPS.values(), 100),
        edit=_edit_drep,
        expect_enacted=[f"avs-tw-{k}" for k in ("u", "r", "p", "all")],
    ),
    "spo_active_stake": rv.Case(_pool_proposals(D0), edit=_pool_edit, expect_enacted=["avs-pc1"]),
    "spo_active_stake_low": rv.Case(_pool_proposals(D0 - 1), edit=_pool_edit),
    "spo_default_abstain": rv.Case(
        [rv.P("avs-abstain-pc", rv._pc(None, cpp_max_b_h_size=1_200), spo="y.n")],
        edit=_abstain_edit,
        expect_enacted=["avs-abstain-pc"],
    ),
    "ratify_priority_order": rv.Case(
        _priority_proposals(), edit=_fillers, expect_enacted=["avs-prio-nc"]
    ),
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="compare the frozen vectors")
    ap.add_argument("--image", default=DEFAULT_IMAGE)
    args = ap.parse_args(argv)
    rows, iid = rv.run(args.image, CASES)
    if args.check:
        frozen = [json.loads(line) for line in OUT.read_text().splitlines()]
        if frozen != rows:
            print("DRep pulser RATIFY vectors differ from the oracle", file=sys.stderr)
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
                "source_snapshot": str(_snapshot_dir().relative_to(rv.REPO)),
                "tick_slot": rv.TICK_SLOT,
                "cases": [r["case"] for r in rows],
                "generator": "python -m vibe.tools.oracle.drep_pulser_ratify_vectors",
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
