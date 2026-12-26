"""M7.4.7: native scripts are judged against the validity interval exactly as ``evalTimelock``.

No 11.2.4 oracle op evaluates a timelock, so the evidence is the Haskell source itself
(cardano-ledger 8af7a3a9, eras/allegra/impl/src/Cardano/Ledger/Allegra/Scripts.hs,
``Scripts.hs`` below):

* truth tables transcribed from ``lteNegInfty``, ``ltePosInfty``, ``evalTimelock`` and
  ``inInterval`` (Scripts.hs:491-533);
* a differential test against :func:`_haskell_go`, a line-by-line recursive
  transcription of ``evalTimelock``'s ``go`` and ``isValidMOf``, over every native
  script the frozen 11.2.4 oracle table accepted (``../../golden/plutus_data_scripts
  .oracle.jsonl``) and over generated scripts (Hypothesis, derandomized).

LTX-11: the old evaluator compared the time locks with the current slot. Here there is
no slot argument at all: ``RequireTimeStart`` without a lower bound and
``RequireTimeExpire`` without an upper bound fail whatever the slot.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, DecoderErrorDeserialiseFailure, Version
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.eras.allegra.scripts import (
    Timelock,
    TimelockAllOf,
    TimelockAnyOf,
    TimelockMOf,
    TimelockSignature,
    TimelockTimeExpire,
    TimelockTimeStart,
    ValidityInterval,
    dec_timelock,
    eval_timelock,
    in_interval,
    lte_neg_infty,
    lte_pos_infty,
    mk_require_all_of,
    mk_require_any_of,
    mk_require_m_of,
    mk_require_signature,
    mk_time_expire,
    mk_time_start,
)
from vibe.cardano.ledger.eras.allegra.tx import validate_timelock

GOLDEN = Path(__file__).parents[2] / "golden" / "plutus_data_scripts.oracle.jsonl"
ROWS = [json.loads(line) for line in GOLDEN.read_text().splitlines() if line]
V = ERA_PROT_VER_LOW["Allegra"]
K1, K2, K3 = (KeyHash(bytes([i]) * 28) for i in (1, 2, 3))
OPEN = ValidityInterval(None, None)


def _haskell_go(vhks: frozenset, vi: ValidityInterval, t: Timelock) -> bool:
    """``evalTimelock vhks (ValidityInterval txStart txExp) = go`` (Scripts.hs:507-521), recursively."""
    tx_start, tx_exp = vi.invalid_before, vi.invalid_hereafter

    def go(t: Timelock) -> bool:
        match t.raw:
            case TimelockTimeStart(slot=s):
                return lte_neg_infty(s, tx_start)
            case TimelockTimeExpire(slot=s):
                return lte_pos_infty(tx_exp, s)
            case TimelockSignature(key_hash=h):
                return h in vhks
            case TimelockAllOf(scripts=xs):
                return all(go(x) for x in xs)
            case TimelockAnyOf(scripts=xs):
                return any(go(x) for x in xs)
            case TimelockMOf(m=m, scripts=xs):
                return is_valid_m_of(m, list(xs))
        raise AssertionError

    def is_valid_m_of(n: int, xs: list[Timelock]) -> bool:
        if not xs:
            return n <= 0
        return n <= 0 or (is_valid_m_of(n - 1, xs[1:]) if go(xs[0]) else is_valid_m_of(n, xs[1:]))

    return go(t)


# ---------------------------------------------------------------------------
# Truth tables (Scripts.hs:491-533)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("i", "j", "want"),
    [(5, None, False), (5, 4, False), (5, 5, True), (5, 6, True), (0, 0, True)],
)
def test_lte_neg_infty(i: int, j: int | None, want: bool) -> None:
    """``lteNegInfty _ SNothing = False; lteNegInfty i (SJust j) = i <= j`` (Scripts.hs:491-494)."""
    assert lte_neg_infty(i, j) is want


@pytest.mark.parametrize(
    ("i", "j", "want"),
    [(None, 5, False), (6, 5, False), (5, 5, True), (4, 5, True)],
)
def test_lte_pos_infty(i: int | None, j: int, want: bool) -> None:
    """``ltePosInfty SNothing _ = False; ltePosInfty (SJust i) j = i <= j`` (Scripts.hs:496-499)."""
    assert lte_pos_infty(i, j) is want


@pytest.mark.parametrize(
    ("lock", "vi", "want"),
    [
        # RequireTimeStart lockStart -> lockStart `lteNegInfty` txStart
        (mk_time_start(V, 100), ValidityInterval(None, None), False),
        (mk_time_start(V, 100), ValidityInterval(None, 10_000), False),
        (mk_time_start(V, 100), ValidityInterval(99, None), False),
        (mk_time_start(V, 100), ValidityInterval(100, None), True),
        (mk_time_start(V, 100), ValidityInterval(101, 102), True),
        # RequireTimeExpire lockExp -> txExp `ltePosInfty` lockExp
        (mk_time_expire(V, 100), ValidityInterval(None, None), False),
        (mk_time_expire(V, 100), ValidityInterval(0, None), False),
        (mk_time_expire(V, 100), ValidityInterval(None, 101), False),
        (mk_time_expire(V, 100), ValidityInterval(None, 100), True),
        (mk_time_expire(V, 100), ValidityInterval(5, 6), True),
    ],
)
def test_time_locks_use_the_validity_interval(
    lock: Timelock, vi: ValidityInterval, want: bool
) -> None:
    """A missing bound fails the lock: the interval is all that is compared (LTX-11)."""
    assert eval_timelock(frozenset(), vi, lock) is want


def test_signature_and_combinators() -> None:
    """``RequireSignature``, ``RequireAllOf``/``AnyOf`` (``all``/``any``) and ``RequireMOf``."""
    s1, s2, s3 = (mk_require_signature(V, k) for k in (K1, K2, K3))
    w = frozenset({K1, K3})
    assert eval_timelock(w, OPEN, s1) and not eval_timelock(w, OPEN, s2)
    assert eval_timelock(w, OPEN, mk_require_all_of(V, ()))  # all [] = True
    assert not eval_timelock(w, OPEN, mk_require_any_of(V, ()))  # any [] = False
    assert eval_timelock(w, OPEN, mk_require_all_of(V, (s1, s3)))
    assert not eval_timelock(w, OPEN, mk_require_all_of(V, (s1, s2, s3)))
    assert eval_timelock(w, OPEN, mk_require_any_of(V, (s2, s3)))
    assert not eval_timelock(w, OPEN, mk_require_any_of(V, (s2,)))
    # isValidMOf: n <= 0 holds at once, even with no scripts; more than are valid fails.
    for m, want in [(-(2**63), True), (-1, True), (0, True), (1, True), (2, True), (3, False)]:
        assert eval_timelock(w, OPEN, mk_require_m_of(V, m, (s1, s2, s3))) is want, m
    assert eval_timelock(w, OPEN, mk_require_m_of(V, 0, ()))
    assert not eval_timelock(w, OPEN, mk_require_m_of(V, 1, ()))
    assert not eval_timelock(w, OPEN, mk_require_m_of(V, 2**63 - 1, (s1, s3)))


def test_nested_scripts_are_judged_against_the_same_interval() -> None:
    """A time lock deep inside combinators sees the transaction's interval."""
    vi = ValidityInterval(50, 60)
    t = mk_require_all_of(
        V,
        (
            mk_require_any_of(V, (mk_time_start(V, 51), mk_time_start(V, 50))),
            mk_require_m_of(V, 1, (mk_time_expire(V, 59), mk_time_expire(V, 60))),
        ),
    )
    assert eval_timelock(frozenset(), vi, t)
    assert not eval_timelock(frozenset(), ValidityInterval(49, 60), t)
    assert not eval_timelock(frozenset(), ValidityInterval(50, 61), t)


def test_deep_nesting_is_iterative() -> None:
    """50 000 nested ``RequireAnyOf`` evaluate without Python recursion."""
    raw = b"\x82\x02\x81" * 50_000 + b"\x82\x00\x58\x1c" + K1
    t = decode_full(V, "Timelock", dec_timelock, raw)
    assert eval_timelock(frozenset({K1}), OPEN, t)
    assert not eval_timelock(frozenset({K2}), OPEN, t)


@pytest.mark.parametrize(
    ("slot", "vi", "want"),
    [
        (7, ValidityInterval(None, None), True),
        (7, ValidityInterval(None, 8), True),
        (8, ValidityInterval(None, 8), False),
        (7, ValidityInterval(7, None), True),
        (6, ValidityInterval(7, None), False),
        (7, ValidityInterval(7, 8), True),
        (8, ValidityInterval(7, 8), False),
        (6, ValidityInterval(7, 8), False),
    ],
)
def test_in_interval(slot: int, vi: ValidityInterval, want: bool) -> None:
    """``inInterval``: ``bottom <= slot && slot < top`` (Scripts.hs:528-533)."""
    assert in_interval(slot, vi) is want


# ---------------------------------------------------------------------------
# Differential against the recursive transcription
# ---------------------------------------------------------------------------

_VIS = [
    ValidityInterval(None, None),
    ValidityInterval(0, None),
    ValidityInterval(None, 1),
    ValidityInterval(0, 1),
    ValidityInterval(1, 2),
    ValidityInterval(2**64 - 1, None),
    ValidityInterval(None, 2**64 - 1),
]


def _oracle_scripts() -> list[tuple[str, Timelock]]:
    out = []
    for r in ROWS:
        if not r["id"].startswith(
            ("wits/timelock/", "wits/allegra/timelock/", "wits/dup/timelock_")
        ):
            continue
        for item in r["items"]:
            try:
                t = decode_full(
                    Version(r["decoder_version"]),
                    "Timelock",
                    dec_timelock,
                    bytes.fromhex(item["cbor"]),
                )
            except DecoderErrorDeserialiseFailure:
                assert not r["ok"]
                continue
            out.append((r["id"], t))
    return out


ORACLE_SCRIPTS = _oracle_scripts()


def test_the_oracle_table_has_scripts_of_every_constructor() -> None:
    kinds = {type(t.raw) for _, t in ORACLE_SCRIPTS}
    assert kinds == {
        TimelockSignature,
        TimelockAllOf,
        TimelockAnyOf,
        TimelockMOf,
        TimelockTimeStart,
        TimelockTimeExpire,
    }


@pytest.mark.parametrize(("rid", "t"), ORACLE_SCRIPTS, ids=[r for r, _ in ORACLE_SCRIPTS])
def test_oracle_scripts_evaluate_like_haskell_go(rid: str, t: Timelock) -> None:
    """Every native script Haskell decoded, under every interval and witness set below."""
    import sys

    keys = {r.key_hash for r in _signatures(t)}
    witness_sets = [frozenset(), frozenset(keys), frozenset(list(keys)[:1])]
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(limit, 20_000))  # the reference is recursive (nested_2000)
    try:
        for vhks in witness_sets:
            for vi in _VIS:
                assert eval_timelock(vhks, vi, t) == _haskell_go(vhks, vi, t), (rid, vi)
    finally:
        sys.setrecursionlimit(limit)


def _signatures(t: Timelock) -> list[TimelockSignature]:
    out, work = [], [t]
    while work:
        x = work.pop().raw
        if isinstance(x, TimelockSignature):
            out.append(x)
        elif isinstance(x, TimelockAllOf | TimelockAnyOf | TimelockMOf):
            work.extend(x.scripts)
    return out


_KEYS = [K1, K2, K3]
_slots = st.integers(min_value=0, max_value=20)
_leaf = st.one_of(
    st.sampled_from(_KEYS).map(lambda k: mk_require_signature(V, k)),
    _slots.map(lambda s: mk_time_start(V, s)),
    _slots.map(lambda s: mk_time_expire(V, s)),
)
_scripts = st.recursive(
    _leaf,
    lambda kids: st.one_of(
        st.lists(kids, max_size=4).map(lambda xs: mk_require_all_of(V, tuple(xs))),
        st.lists(kids, max_size=4).map(lambda xs: mk_require_any_of(V, tuple(xs))),
        st.tuples(st.integers(min_value=-2, max_value=5), st.lists(kids, max_size=4)).map(
            lambda p: mk_require_m_of(V, p[0], tuple(p[1]))
        ),
    ),
    max_leaves=30,
)
_bound = st.one_of(st.none(), _slots)


@settings(derandomize=True, database=None, max_examples=500, deadline=None)
@given(
    t=_scripts,
    vhks=st.frozensets(st.sampled_from(_KEYS)),
    vi=st.builds(ValidityInterval, _bound, _bound),
)
def test_generated_scripts_evaluate_like_haskell_go(
    t: Timelock, vhks: frozenset, vi: ValidityInterval
) -> None:
    assert eval_timelock(vhks, vi, t) == _haskell_go(vhks, vi, t)


# ---------------------------------------------------------------------------
# validateTimelock (Allegra/Tx.hs:108-114)
# ---------------------------------------------------------------------------


class _Wit:
    """A vkey witness stand-in: ``witVKeyHash`` is all ``validateTimelock`` reads."""

    def __init__(self, kh: KeyHash) -> None:
        self._kh = kh

    def key_hash(self) -> KeyHash:
        return self._kh


def test_validate_timelock_uses_the_vkey_witnesses_and_the_body_interval() -> None:
    t = mk_require_all_of(V, (mk_require_signature(V, K1), mk_time_expire(V, 10)))
    assert validate_timelock([_Wit(K1)], ValidityInterval(None, 10), t)  # type: ignore[list-item]
    assert not validate_timelock([_Wit(K2)], ValidityInterval(None, 10), t)  # type: ignore[list-item]
    assert not validate_timelock([_Wit(K1)], ValidityInterval(None, None), t)  # type: ignore[list-item]
    assert not validate_timelock([], ValidityInterval(None, 10), t)
