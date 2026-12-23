"""vibe's hard-fork history replays every Haskell-exported case with Haskell's answer.

Plan module 3.4 (Plane VNODE-507). The vectors under
``tests/conformance/vectors/consensus/hfc-history/`` were computed by
ouroboros-consensus 5.5.0.0 (cardano-node 11.2.4) in the ``hfc-history``
exporter (``vibe.tools.oracle.hfc_history``; ``infra/ledger-oracle/README.md``,
"HFC history vectors"); the offline loader test is
``test_hfc_history_vectors.py`` next to this file. Each file is replayed
against ``vibe.cardano.consensus.hardfork.history``:

* ``summary``, ``summarize``, ``network``: the summary bytes decode and
  re-encode byte for byte (``Serialise (Summary xs)``, Summary.hs:630);
  ``invariant_summary`` holds exactly when ``invariantSummary`` does; for
  ``summarize`` and ``network`` the shape's ``EraParams`` re-encode byte for
  byte and :func:`summarize` of the same tip, shape and transitions gives
  the same bytes; then every query at every exported argument gives
  Haskell's answer, its era index (``runQueryEraIndexed``) and
  ``PastHorizonException`` at the same arguments, and so do the
  ``summary_to_epoch_info`` functions;
* ``invariant``: moved summaries decode and re-encode, and
  ``invariant_summary`` fails exactly when ``invariantSummary`` does, with
  the same message text around the values (the values are printed with
  Python's ``repr``, not Haskell's ``show``: docs/specs/gaps/consensus.md);
* ``codec``: every decoder accepts exactly the inputs Haskell's accepts,
  re-encodes them as Haskell does and leaves the same trailing bytes.

Every case of every file runs, no sampling; the case counts are asserted so a
truncated file fails.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoding import DecoderError
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.consensus.blockchain_time import RelativeTime
from vibe.cardano.consensus.hardfork.history import (
    PastHorizonException,
    Qry,
    Shape,
    Summary,
    Transitions,
    epoch_to_size,
    epoch_to_slot,
    epoch_to_slot_,
    invariant_summary,
    run_query_era_indexed,
    slot_to_epoch,
    slot_to_epoch_,
    slot_to_genesis_window,
    slot_to_slot_length,
    slot_to_wallclock,
    summarize,
    summary_to_epoch_info,
    wallclock_to_slot,
)
from vibe.cardano.consensus.hardfork.history import era_params as ep
from vibe.cardano.consensus.hardfork.history import summary as sm

pytestmark = [pytest.mark.conformance, pytest.mark.golden]

VECTORS = Path(__file__).resolve().parents[1] / "vectors" / "consensus" / "hfc-history"
CASE_COUNTS = {"summary": 300, "summarize": 200, "invariant": 600, "network": 6, "codec": 77}
PS = 10**12


def _cases(name: str) -> list[dict[str, Any]]:
    lines = (VECTORS / f"{name}.jsonl").read_text().splitlines()
    assert len(lines) == CASE_COUNTS[name], name
    return [json.loads(line) for line in lines]


def _ps(x: Fraction) -> int:
    v = x * PS
    assert v.denominator == 1, x
    return v.numerator


def _answer(q: Qry[Any], s: Summary, f: Callable[[Any], Any]) -> Any:
    try:
        era, value = run_query_era_indexed(q, s)
    except PastHorizonException:
        return None
    return [era, f(value)]


def _epoch_info(f: Callable[[], Any], g: Callable[[Any], Any]) -> Any:
    try:
        return g(f())
    except PastHorizonException:
        return None


def _decode(case: dict[str, Any]) -> Summary:
    s = sm.decode_summary(bytes.fromhex(case["summary"]), case["n_eras"])
    assert sm.encode_summary(s).hex() == case["summary"]
    return s


def _ident(v: Any) -> Any:
    return v


def _replay_queries(case: dict[str, Any], s: Summary) -> list[tuple[str, Any, Any]]:
    """Every (row kind, Haskell's row, vibe's row) that differs."""
    ei = summary_to_epoch_info(s)
    bad: list[tuple[str, Any, Any]] = []
    for row in case["slots"]:
        slot = row[0]
        mine = [
            slot,
            _answer(slot_to_epoch(slot), s, list),
            _answer(slot_to_epoch_(slot), s, list),
            _answer(slot_to_wallclock(slot), s, lambda v: [_ps(v[0].seconds), _ps(v[1].seconds)]),
            _answer(slot_to_slot_length(slot), s, lambda v: _ps(v.seconds)),
            _answer(slot_to_genesis_window(slot), s, _ident),
            _epoch_info(lambda: ei.epoch_info_epoch(slot), _ident),
            _epoch_info(
                lambda: ei.epoch_info_slot_to_relative_time(slot), lambda v: _ps(v.seconds)
            ),
            _epoch_info(lambda: ei.epoch_info_slot_length(slot), lambda v: _ps(v.seconds)),
        ]
        if mine != row:
            bad.append(("slot", row, mine))
    for row in case["epochs"]:
        epoch = row[0]
        mine = [
            epoch,
            _answer(epoch_to_slot(epoch), s, list),
            _answer(epoch_to_slot_(epoch), s, _ident),
            _answer(epoch_to_size(epoch), s, _ident),
            _epoch_info(lambda: ei.epoch_info_first(epoch), _ident),
            _epoch_info(lambda: ei.epoch_info_size(epoch), _ident),
        ]
        if mine != row:
            bad.append(("epoch", row, mine))
    for row in case["times"]:
        t = RelativeTime(Fraction(row[0], PS))
        mine = [
            row[0],
            _answer(wallclock_to_slot(t), s, lambda v: [v[0], _ps(v[1]), _ps(v[2])]),
        ]
        if mine != row:
            bad.append(("time", row, mine))
    return bad


def _replay_summary_case(case: dict[str, Any]) -> list[Any]:
    s = _decode(case)
    bad: list[Any] = []
    if (invariant_summary(s) is None) != (case["invariant"] is None):
        bad.append(("invariant", case["invariant"], invariant_summary(s)))
    if "shape" in case:
        params = [ep.decode_era_params(bytes.fromhex(h)) for h in case["shape"]]
        for h, p in zip(case["shape"], params, strict=True):
            if ep.encode_era_params(p).hex() != h:
                bad.append(("shape", h, ep.encode_era_params(p).hex()))
        got = summarize(
            case["ledger_tip"], Shape(tuple(params)), Transitions(tuple(case["transitions"]))
        )
        if sm.encode_summary(got).hex() != case["summary"]:
            bad.append(("summarize", case["summary"], sm.encode_summary(got).hex()))
    return bad + _replay_queries(case, s)


@pytest.mark.parametrize("name", ["summary", "summarize", "network"])
def test_summaries_and_queries_match_haskell(name: str) -> None:
    failures = []
    for i, case in enumerate(_cases(name)):
        bad = _replay_summary_case(case)
        if bad:
            failures.append((i, case.get("seed", case.get("name")), bad[:3]))
    assert not failures, failures[:5]


#: The literal parts of ``invariantSummary``'s messages (Summary.hs:487-567),
#: between which Haskell ``show``s values and vibe prints ``repr``s.
_INVARIANT_TEXT = (
    "Bounds don't line up: end of previous era ",
    " /= start of current era ",
    "Unbounded non-final era",
    "Empty era",
    "Invalid final boundSlot in ",
    " (INV-1b)",
    "Invalid final boundTime in ",
    " (INV-2b)",
    "Invalid Peras round length ",
    " (Peras round length does not divide epoch size)",
)


def _invariant_text(msg: str) -> list[str]:
    return [t for t in _INVARIANT_TEXT if t in msg]


def test_invariant_verdicts_match_haskell() -> None:
    cases = _cases("invariant")
    failures = []
    for i, case in enumerate(cases):
        mine = invariant_summary(_decode(case))
        theirs = case["invariant"]
        if (mine is None) != (theirs is None) or (
            mine is not None and _invariant_text(mine) != _invariant_text(theirs)
        ):
            failures.append((i, case["seed"], case["mutation"], theirs, mine))
    assert not failures, failures[:5]
    assert sum(c["invariant"] is not None for c in cases) > 100


_CODECS: dict[str, tuple[Callable[[CborReader], Any], Callable[[bytearray, Any], None]]] = {
    "bound": (sm.decode_bound_from, sm.encode_bound_into),
    "safe_zone": (ep.decode_safe_zone_from, ep.encode_safe_zone_into),
    "era_params": (ep.decode_era_params_from, ep.encode_era_params_into),
    "era_end": (sm.decode_era_end_from, sm.encode_era_end_into),
    "era_summary": (sm.decode_era_summary_from, sm.encode_era_summary_into),
    "summary_1": (lambda r: sm.decode_summary_from(r, 1), sm.encode_summary_into),
    "summary_2": (lambda r: sm.decode_summary_from(r, 2), sm.encode_summary_into),
    "summary_7": (lambda r: sm.decode_summary_from(r, 7), sm.encode_summary_into),
}


def test_codec_verdicts_match_haskell() -> None:
    failures = []
    for case in _cases("codec"):
        decode, encode = _CODECS[case["type"]]
        data = bytes.fromhex(case["input"])
        reader = CborReader(data)
        try:
            value = decode(reader)
        except DecoderError:
            got: tuple[Any, ...] = (False, None, None)
        else:
            buf = bytearray()
            encode(buf, value)
            got = (True, bytes(buf).hex(), data[reader.offset() :].hex())
        want = (case["ok"], case["reencode"], case["leftover"])
        if got != want:
            failures.append((case["type"], case["input"], want, got))
    assert not failures, failures


def test_whole_input_decoders_match_deserialise_or_fail() -> None:
    """``decode_summary`` / ``decode_era_params`` mirror ``deserialiseOrFail``.

    Haskell's whole-input decode accepts exactly what the decoder accepts and
    ignores trailing bytes (``whole_ok``), so a trailing ``00`` is no error.
    """
    whole: dict[str, Callable[[bytes], Any]] = {
        "era_params": ep.decode_era_params,
        "summary_1": lambda b: sm.decode_summary(b, 1),
        "summary_2": lambda b: sm.decode_summary(b, 2),
        "summary_7": lambda b: sm.decode_summary(b, 7),
    }
    failures = []
    for case in _cases("codec"):
        if case["type"] not in whole:
            continue
        try:
            whole[case["type"]](bytes.fromhex(case["input"]))
        except DecoderError:
            ok = False
        else:
            ok = True
        if ok != case["whole_ok"]:
            failures.append((case["type"], case["input"], case["whole_ok"], ok))
    assert not failures, failures
    assert any(c["whole_ok"] and c["leftover"] for c in _cases("codec"))
