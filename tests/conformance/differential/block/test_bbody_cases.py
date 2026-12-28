"""Intra-block double spends, block ex-units and the UTXO tail: vibe against Haskell (m7.4.22, M7.4.6).

VNODE-522's acceptance: "tampered-body, excess-ExUnits and intra-block double-spend
blocks are rejected by vibe and by the 11.2.4 oracle" with the same
``BlockTransitionError``. The tampered bodies are the m7.0.11a ``body_indefinite`` and
``foreign_body`` cases (test_bbody_differential.py, test_block_differential.py). The
other two are :mod:`vibe.tools.conformance.bbody_cases`'s: blocks of the frozen 11.2.4
transaction chain with their transactions twice over, or with redeemer units raised to
``maxBlockExUnits`` and past it, or (M7.4.6) block 2's PlutusV3 transaction failing two
neighbouring checks of ``babbageUtxoValidation``'s tail, their headers kept, judged by
the pinned e7 image's ``apply_block`` (tests/conformance/vectors/block/bbody-cases).

vibe replays the chain from the same db-analyser snapshot through
:class:`~vibe.tools.conformance.blockdiff.LibraryExtLedgerSink` (the LedgerDB forker's
restricted tables, ``tickThenApply`` through the HFC, the real Conway BBODY and LEDGERS)
and applies each case to its own state after the case's parent. Agreement is:

* the error path down to the era error, and every failure of the
  ``BlockTransitionError`` in Haskell's order, constructor by constructor
  (:func:`~vibe.tools.conformance.blockdiff.compare_verdicts`);
* BBODY's own failures (``TooManyExUnits``, ``InvalidBodyHashBBODY``,
  ``WrongBlockBodySizeBBODY``) as Haskell's ``Show`` text, payload included;
* every ``BadInputsUTxO`` with Haskell's inputs;
* every failure's payload: each hash and number of Haskell's ``Show`` text, in order, is
  vibe's (:func:`test_vibe_failure_payloads_are_haskells`). The oracle answers in
  ``Show`` text only: ``BlockTransitionError`` itself has no ``EncCBOR``
  (Shelley/API/Validation.hs:231-252), though its failures have one
  (Conway/Rules/Bbody.hs:132-145), so the payloads stand in for the card's bytes.
"""

from __future__ import annotations

import dataclasses
import enum
import functools
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.conformance import bbody_cases as bc
from vibe.tools.conformance.blockdiff import (
    BlockCase,
    LibraryExtLedgerSink,
    _block_transition_error,
    compare_verdicts,
    haskell_failures,
)

pytestmark = pytest.mark.conformance

META = json.loads(bc.META.read_text())
CASES = bc.load()


#: The e7 image's pins (m7.0.11c; infra/ledger-oracle/README.md, "Pinned image").
E7 = {
    "sha256:47a3d1a8243b86be85a667e4cd2ee9d50016db488ff852fb62c06473e1246b6c",  # arm64
    "sha256:13c243d8bf7c334fb74b3a3196ac60eb4b3259dd5f3eb4ba84c41db9aa0964a8",
    "sha256:b6c7702c35b4dc253ff974958ed79f6a4be684693264bb46e2522add2fc8c173",  # amd64
    "sha256:38c9e803aa90c5fea4cd11e2c82fe64fe43262618dde805b7f447c275f0cbb49",
}


def test_meta_is_the_pinned_image_and_the_case_list() -> None:
    assert META["oracle"]["image_id"] in E7
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    assert META["cases"] == len(CASES) == len(bc.case_list())
    assert [(c.kind, c.block) for c in CASES] == bc.case_list()
    assert all(c.parent == c.block - 1 and c.mode == "validate" for c in CASES)
    # frozen from this generator: change it and the verdicts are re-frozen
    assert META["sources_sha256"] == hashlib.sha256(Path(bc.__file__).read_bytes()).hexdigest()


def test_cases_are_the_frozen_bytes() -> None:
    blocks = bc.chain()
    for c in CASES:
        raw = bc.case_bytes(blocks, c.kind, c.block)
        assert hashlib.sha256(raw).hexdigest() == c.block_sha256, c.case_id
        # the header is the chain's own: only the ledger can reject the block
        b = blocks[c.block]
        assert raw[: b.header_offset + b.header_size] == b.raw[: b.header_offset + b.header_size]


def test_the_ex_units_cases_sit_at_and_past_the_limit() -> None:
    blocks = bc.chain()
    b = blocks[bc.EX_UNITS_BLOCK]
    mem, steps = bc.MAX_BLOCK_EX_UNITS
    at = bc.case_bytes(blocks, "ex_units_mem_at_limit", b.index)
    over = bc.case_bytes(blocks, "ex_units_mem_over", b.index)

    def total(raw: bytes) -> tuple[int, int]:
        return bc.block_ex_units(_with_raw(b, raw))

    assert total(at)[0] == mem and total(over)[0] == mem + 1
    assert total(bc.case_bytes(blocks, "ex_units_steps_over", b.index))[1] > steps


def _with_raw(b: Any, raw: bytes) -> Any:
    import dataclasses

    return dataclasses.replace(b, raw=raw)


# ---------------------------------------------------------------------------
# Haskell's verdicts: what the transcribed Imp specs say
# ---------------------------------------------------------------------------


def _tops(c: BlockCase) -> tuple[str, ...]:
    return haskell_failures(c.haskell.err_text or "")


def test_haskell_rejects_every_double_spend_in_ledgers_then_bbody() -> None:
    """Shelley/Imp/BbodySpec.hs:58-69 (``LedgersFailure``): the copies fail, ``BadInputsUTxO``
    among their failures (the originals consumed the inputs); BBODY's hash and size close
    the list (Shelley/Rules/Bbody.hs:251-294).
    """
    for c in (c for c in CASES if c.kind == "double_spend"):
        assert not c.haskell.accepted
        assert c.haskell.err_path[:2] == ("ExtValidationErrorLedger", "HardForkLedgerErrorFromEra")
        tops = _tops(c)
        assert tops[-2].startswith("InvalidBodyHashBBODY"), c.case_id
        assert tops[-1].startswith("WrongBlockBodySizeBBODY"), c.case_id
        assert all(t.startswith("LedgersFailure") for t in tops[:-2]), c.case_id
        assert any("BadInputsUTxO" in t for t in tops), c.case_id


def test_haskell_too_many_ex_units_is_strictly_over_the_limit() -> None:
    """Alonzo/Imp/BbodySpec.hs:94-122 (``enforces ppMaxBlockExUnits``): ``TooManyExUnits``
    only past the limit (``pointWiseExUnits (<=)``), first in the list, before LEDGERS's
    failures (Alonzo/Rules/Bbody.hs:196-217).
    """
    by = {c.kind: c for c in CASES if c.block == bc.EX_UNITS_BLOCK}
    assert not any(t.startswith("TooManyExUnits") for t in _tops(by["ex_units_mem_at_limit"]))
    for kind in ("ex_units_mem_over", "ex_units_steps_over"):
        tops = _tops(by[kind])
        assert tops[0].startswith("TooManyExUnits"), kind
        assert sum(t.startswith("TooManyExUnits") for t in tops) == 1


def _utxo_leaf(top: str) -> str | None:
    """The UTXO failure a LEDGERS failure's ``Show`` text ends in, if it is one."""
    m = re.search(r"\(UtxoFailure \((\w+)", top)
    return m.group(1) if m else None


def test_the_utxo_tail_cases_are_utxo_order_cases_block_cases() -> None:
    from vibe.tools.conformance import utxo_order_cases as uoc

    assert list(bc.UTXO_TAIL_KINDS) == list(uoc.BLOCK_TAIL_CASES)
    blocks = bc.chain()
    for kind in bc.UTXO_TAIL_KINDS:
        assert bc.case_bytes(blocks, kind, 2) == uoc.block_tail_case(kind, blocks[2])


@pytest.mark.parametrize("kind", bc.UTXO_TAIL_KINDS)
def test_haskell_orders_the_tail_of_babbage_utxo_validation(kind: str) -> None:
    """M7.4.6: Babbage Rules/Utxo.hs:416-427 runs ``validateWrongNetworkInTxBody``,
    ``validateMaxTxSizeUTxO``, ``validateExUnitsTooBigUTxO`` and
    ``validateTooManyCollateralInputs`` in that order. Each case's transaction fails two
    neighbouring ones, and Haskell's ``apply_block`` answer holds both, the later check's
    failure listed first: on the block path Haskell lists UTXO's failures last check
    first (``BadInputsUTxO``, the rule's first check, comes after both in the
    ex-units/collateral case; the amd64 e7 build's answer, m7.4.6).
    :func:`test_vibe_gives_haskells_block_transition_error` then holds vibe to that order,
    failure by failure, so a reordering of either pair in vibe fails it.
    """
    from vibe.tools.conformance import utxo_order_cases as uoc

    (c,) = [c for c in CASES if c.kind == kind]
    assert not c.haskell.accepted
    assert c.haskell.err_path[:2] == ("ExtValidationErrorLedger", "HardForkLedgerErrorFromEra")
    leaves = [_utxo_leaf(t) for t in _tops(c)]
    first, second = uoc.BLOCK_TAIL_CASES[kind][1]
    assert leaves.count(first) == leaves.count(second) == 1, leaves
    assert leaves.index(second) < leaves.index(first), leaves


# ---------------------------------------------------------------------------
# vibe against Haskell
# ---------------------------------------------------------------------------


@functools.cache
def _vibe_verdicts() -> dict[str, Any]:
    """Vibe's answer for every case, each on vibe's own state after the case's parent."""
    blocks = bc.chain()
    sink = LibraryExtLedgerSink(bc.CHAIN / "env/configuration.yaml")
    state = sink.load_state(bc.CHAIN / "snapshot" / bc.START_SNAPSHOT)
    out: dict[str, Any] = {}
    last = max(c.block for c in CASES)
    for b in blocks[1 : last + 1]:
        for c in CASES:
            if c.parent == b.index - 1:
                out[c.case_id] = sink.apply(state, bc.case_bytes(blocks, c.kind, c.block), c.mode)
        step = sink.apply(state, b.raw, "validate")
        assert step.accepted, f"vibe rejects the chain's own block {b.index}: {step.err_text}"
        state = step.state
    return out


@pytest.mark.parametrize("case_id", [c.case_id for c in CASES])
def test_vibe_gives_haskells_block_transition_error(case_id: str) -> None:
    c = next(c for c in CASES if c.case_id == case_id)
    v = _vibe_verdicts()[case_id]
    assert compare_verdicts(c.haskell, v) is None, compare_verdicts(c.haskell, v)


def _show_ex_units(eu: Any) -> str:
    return (
        f"WrapExUnits {{unWrapExUnits = ExUnits' {{exUnitsMem' = {eu.mem}, "
        f"exUnitsSteps' = {eu.steps}}}}}"
    )


def _show_bbody(f: Any) -> str | None:
    """Haskell's derived ``Show`` of BBODY's own failures; ``None`` for a LEDGERS failure."""
    name = type(f).__name__
    m = getattr(f, "mismatch", None)
    if name == "InvalidBodyHashBBODY":
        return (
            f'InvalidBodyHashBBODY Mismatch (RelEQ) {{supplied: "{bytes(m.supplied).hex()}", '
            f'expected: "{bytes(m.expected).hex()}"}}'
        )
    if name == "WrongBlockBodySizeBBODY":
        return (
            f"WrongBlockBodySizeBBODY Mismatch (RelEQ) {{supplied: {m.supplied}, "
            f"expected: {m.expected}}}"
        )
    if name == "TooManyExUnits":
        return (
            f"TooManyExUnits Mismatch (RelLTEQ) {{supplied: "
            f"{_show_ex_units(m.supplied.un_ord_ex_units)}, expected: "
            f"{_show_ex_units(m.expected.un_ord_ex_units)}}}"
        )
    return None


@pytest.mark.parametrize("case_id", [c.case_id for c in CASES])
def test_vibe_bbody_failures_are_haskells_text(case_id: str) -> None:
    c = next(c for c in CASES if c.case_id == case_id)
    v = _vibe_verdicts()[case_id]
    bte = _block_transition_error(_raise(v))
    tops = _tops(c)
    assert len(bte.failures) == len(tops)
    own = 0
    for f, t in zip(bte.failures, tops, strict=True):
        s = _show_bbody(f)
        if s is not None:
            assert s == t, (s, t)
            own += 1
    assert own >= 1


_TXIN = re.compile(
    r'TxIn \(TxId \{unTxId = SafeHash "([0-9a-f]{64})"\}\) \(TxIx \{unTxIx = (\d+)\}\)'
)


def _bad_inputs(f: Any) -> frozenset[tuple[str, int]] | None:
    """The inputs of a ``BadInputsUTxO`` at the bottom of a vibe failure, else ``None``."""
    cur = f
    for _ in range(8):
        if type(cur).__name__ == "BadInputsUTxO":
            return frozenset((bytes(i.transaction_id).hex(), int(i.index)) for i in cur.ins)
        cur = getattr(cur, "failure", None) or getattr(cur, "error", None)
        if cur is None:
            return None
    return None


@pytest.mark.parametrize("case_id", [c.case_id for c in CASES if c.kind == "double_spend"])
def test_vibe_bad_inputs_are_haskells(case_id: str) -> None:
    c = next(c for c in CASES if c.case_id == case_id)
    bte = _block_transition_error(_raise(_vibe_verdicts()[case_id]))
    n = 0
    for f, t in zip(bte.failures, _tops(c), strict=True):
        got = _bad_inputs(f)
        if "BadInputsUTxO" in t:
            assert got == frozenset((h, int(ix)) for h, ix in _TXIN.findall(t)), t
            n += 1
        else:
            assert got is None
    assert n >= 1


def _raise(v: Any) -> BaseException:
    """The ``ExtValidationError`` behind a rejected :class:`VibeVerdict`, re-raised by the sink."""
    assert not v.accepted
    return v.exception


_FEE = re.compile(
    r"FeeTooSmallUTxO Mismatch \(RelGTEQ\) \{supplied: Coin (\d+), expected: Coin (\d+)\}"
)


def _fee_too_small(f: Any) -> tuple[int, int] | None:
    cur = f
    for _ in range(8):
        if type(cur).__name__ == "FeeTooSmallUTxO":
            return int(getattr(cur.supplied, "un_coin", cur.supplied)), int(
                getattr(cur.expected, "un_coin", cur.expected)
            )
        cur = getattr(cur, "failure", None) or getattr(cur, "error", None)
        if cur is None:
            return None
    return None


FEE_CASES = [c.case_id for c in CASES if "FeeTooSmallUTxO" in (c.haskell.err_text or "")]


def test_some_cases_have_a_fee_too_small() -> None:
    assert len(FEE_CASES) >= 2


@pytest.mark.parametrize("case_id", FEE_CASES)
def test_vibe_minimum_fee_on_the_block_path_is_haskells(case_id: str) -> None:
    """EVID-MISS-3: on the block path a transaction's minimum fee is taken over its real
    size (``getMinFeeTx``, its ``sizeTxF``; Shelley/Rules/Utxo.hs:461, 570-584): the raised
    units make each edited transaction's fee too small, and vibe's required fee is
    Haskell's, lovelace for lovelace.
    """
    c = next(c for c in CASES if c.case_id == case_id)
    bte = _block_transition_error(_raise(_vibe_verdicts()[case_id]))
    n = 0
    for f, t in zip(bte.failures, _tops(c), strict=True):
        want = _FEE.search(t)
        got = _fee_too_small(f)
        if want:
            assert got == (int(want.group(1)), int(want.group(2))), t
            n += 1
        else:
            assert got is None
    assert n >= 1


_ATOM = re.compile(
    r'"([0-9a-f]{8,})"'
    r'|(?<![0-9A-Za-z_."])(-?\d+)(?![0-9A-Za-z_."])'
    r"|\b(Conway(?:Spending|Minting|Certifying|Rewarding|Voting|Proposing))\b"
)
_PURPOSES = (
    "ConwaySpending",
    "ConwayMinting",
    "ConwayCertifying",
    "ConwayRewarding",
    "ConwayVoting",
    "ConwayProposing",
)


def _haskell_atoms(text: str) -> list[Any]:
    """The hashes (quoted hex), numbers and redeemer purposes of a failure's ``Show`` text, in order."""
    return [
        m.group(1) or (int(m.group(2)) if m.group(2) is not None else m.group(3))
        for m in _ATOM.finditer(text)
    ]


def _vibe_atoms(o: Any) -> list[Any]:
    """The same atoms of a vibe failure, in field order; sets and maps in Haskell's ``Ord``
    order (``fromList`` prints them sorted), redeemer purposes by their ``Show`` name.
    """
    if o is None or isinstance(o, (bool, str, enum.Enum)):
        return []
    if isinstance(o, int):
        return [int(o)]
    if isinstance(o, (bytes, bytearray, memoryview)):
        return [bytes(o).hex()]
    name = type(o).__name__
    if name == "TransactionInput":
        return _vibe_atoms(o.transaction_id) + _vibe_atoms(o.index)
    if name == "StakeCredential":
        return _vibe_atoms(o.credential)
    if name in ("ExtraRedeemers", "MissingRedeemers"):
        return [a for tag, ix in o.purposes for a in [_PURPOSES[tag], *_vibe_atoms(ix)]]
    if dataclasses.is_dataclass(o):
        return [a for f in dataclasses.fields(o) for a in _vibe_atoms(getattr(o, f.name))]
    if isinstance(o, dict):
        return [a for k in sorted(o, key=_vibe_atoms) for a in _vibe_atoms(k) + _vibe_atoms(o[k])]
    if isinstance(o, (set, frozenset)):
        return [a for x in sorted(o, key=_vibe_atoms) for a in _vibe_atoms(x)]
    if isinstance(o, (list, tuple)):
        return [a for x in o for a in _vibe_atoms(x)]
    raise TypeError(f"no atoms for {name}")


@pytest.mark.parametrize("case_id", [c.case_id for c in CASES])
def test_vibe_failure_payloads_are_haskells(case_id: str) -> None:
    """Every failure's payload, LEDGERS's nested ones included: the hashes and numbers of
    Haskell's ``Show`` text (values, coins, collateral deltas, integrity hashes, redeemer
    purposes, credentials, ex-units, sizes), in order, are vibe's.
    """
    c = next(c for c in CASES if c.case_id == case_id)
    bte = _block_transition_error(_raise(_vibe_verdicts()[case_id]))
    tops = _tops(c)
    assert len(bte.failures) == len(tops)
    atoms = 0
    for f, t in zip(bte.failures, tops, strict=True):
        want = _haskell_atoms(t)
        assert _vibe_atoms(f) == want, t
        atoms += len(want)
    assert atoms > 0
