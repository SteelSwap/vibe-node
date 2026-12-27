"""vibe's Plutus script path agrees with plutus-ledger-api 1.71.0.0 (the 11.2.4 ledger oracle).

The ledger reaches plutus-ledger-api through three calls, each ported in the
uplc fork (module 5.7, theeldermillenial/uplc#18) and reached through the
core-types facade:

* ``decodePlutusRunnable`` (cardano-ledger-core Plutus/Language.hs:474-478,
  the instances at :526-527, :546-547, :566-567) is ``deserialiseScript``:
  :func:`~vibe.cardano.ledger.core.plutus.language.decode_plutus_runnable`;
* ``mkCostModel`` / ``getCostModelEvaluationContext`` (CostModels.hs:344-368)
  run ``mkEvaluationContext``:
  :func:`~vibe.cardano.ledger.core.plutus.cost_models.mk_cost_model_lazy` and
  :func:`~vibe.cardano.ledger.core.plutus.cost_models.get_cost_model_evaluation_context`;
* ``evaluatePlutusRunnable`` / ``evaluatePlutusRunnableBudget`` (Language.hs:528-535
  and the V2/V3 instances) are ``evaluateScriptRestricting`` /
  ``evaluateScriptCounting`` of the decoded script with that context: the
  facade's ``evaluate_script_restricting`` / ``evaluate_script_counting``.

Haskell's answers come from the ``plutus.*`` operations of the ledger oracle
(``infra/ledger-oracle``, ``LedgerOracle.Plutus``):

* the frozen ``ledger_api_1.71.0.0.golden.json`` the uplc fork recorded from
  the pinned m7.5.7 image (``vendor/uplc/tests/golden``; its ``image_id`` must
  be one of ``vibe.tools.oracle.ledger.PINNED_IMAGES``): 51 decode cases, the
  plutus-conformance ``.flat`` corpus for PlutusV1-V3 at protocol versions 9,
  10 and 11, 14 cost-model cases and 39 evaluations;
* the live oracle (the pinned m7.5.7r image, when it is built): the same
  cases again, plus the V2-accepts / V3-rejects pair of a script that returns
  an integer (``processLogsAndErrors``, Eval.hs:306-323; PLU-8).

The ledger evaluates ``PlutusV4`` scripts with the PlutusV3 functions
(Language.hs:587-596), so the golden's ``PlutusV4`` rows, which call
plutus-ledger-api's ``PlutusV4`` directly, are not ledger-path cases and are
left to the fork's own suite.

Texts: ``show`` of the ``ScriptDecodeError`` and the ``EvaluationError`` is
compared exactly. A flat failure inside ``CBORDeserialiseError`` embeds
``show`` of flat's ``DecodeException``, whose ``Env`` holds memory addresses
that change from run to run, so there the ``Env`` is normalised and the
constructor, offset and message are compared (``docs/specs/gaps/plutus.md``,
"flat failure text inside ``CBORDeserialiseError`` is not reproducible").
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from pathlib import Path

import cbor2
import pytest
from uplc.pretty.hshow import show_string

from vibe.cardano.core_types import (
    Budget,
    CostModelApplyError,
    EvaluationContext,
    ScriptDecodeError,
    ScriptForEvaluation,
    VerboseMode,
    decode_data,
    evaluate_script_counting,
    evaluate_script_restricting,
)
from vibe.cardano.ledger.core.plutus.cost_models import (
    get_cost_model_evaluation_context,
    mk_cost_model_lazy,
)
from vibe.cardano.ledger.core.plutus.language import (
    Language,
    Plutus,
    PlutusBinary,
    decode_plutus_runnable,
)
from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    SubprocessLedgerOracle,
    image_available,
    image_id,
    is_pinned,
)

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

ROOT = Path(__file__).resolve().parents[4]
FORK_TESTS = ROOT / "vendor" / "uplc" / "tests"
GOLDEN_PATH = FORK_TESTS / "golden" / "ledger_api_1.71.0.0.golden.json"
GOLDEN = json.loads(GOLDEN_PATH.read_text())

#: The ledger languages whose ``decodePlutusRunnable`` calls ``deserialiseScript`` of the same language.
LEDGER_LANGUAGES = ("PlutusV1", "PlutusV2", "PlutusV3")

# The ``Env`` of a flat ``DecodeException`` (``(Ptr, S {currPtr, usedBits})``).
_ENV = re.compile(r"\(0x[0-9a-f]+,S \{currPtr = 0x[0-9a-f]+, usedBits = \d+\}\)")
_ENV_NORM = "(<ptr>,S {currPtr = <ptr>, usedBits = <n>})"


def _ledger_cases(group: str) -> dict[str, dict]:
    return {n: e for n, e in GOLDEN[group].items() if e["request"]["ll"] in LEDGER_LANGUAGES}


DESERIALISE = _ledger_cases("deserialise")
CONTEXTS = _ledger_cases("contexts")
EVALUATE = _ledger_cases("evaluate")


def _show_decode_error(e: ScriptDecodeError) -> str:
    """``show`` of the error, a flat failure in Haskell's shape with the ``Env`` normalised.

    uplc's CBOR layer fails only with ``EndOfInput`` / ``ExpectedBytes``, so an
    ``OtherReason`` is a flat failure (``fromRightM (fail . show)``,
    SerialiseViaFlat.hs:28-32): ``NotEnoughSpace Env``, ``TooMuchSpace Env``
    or ``BadEncoding Env String`` (plutus-core ``PlutusCore.Flat.Decoder.Types``).
    """
    info = getattr(e, "info", None)
    if e.kind != "CBORDeserialiseError" or type(info.reason).__name__ != "OtherReason":
        return e.show()
    msg = info.reason.message
    if msg == "Not enough space":
        flat = f"NotEnoughSpace {_ENV_NORM}"
    elif msg == "Too much space":
        flat = f"TooMuchSpace {_ENV_NORM}"
    else:
        flat = f"BadEncoding {_ENV_NORM} {show_string(msg)}"
    return (
        f"CBORDeserialiseError (DeserialiseFailureInfo {{dfOffset = {info.offset}, "
        f"dfReason = OtherReason {show_string(flat)}}})"
    )


def _decode(ll: str, pv: int, script: bytes) -> object:
    """``decodePlutusRunnable pv (Plutus script)``'s result: a ``ScriptForEvaluation`` or the error."""
    return decode_plutus_runnable(pv, Plutus(Language[ll], PlutusBinary(script))).decoded


def _decode_mismatch(ll: str, pv: int, script: bytes, answer: dict) -> str | None:
    """None when vibe's ``decodePlutusRunnable`` gives Haskell's answer, else what differs."""
    got = _decode(ll, pv, script)
    if isinstance(got, ScriptDecodeError):
        if answer["ok"]:
            return f"Haskell accepts; vibe: {got.show()}"
        want = _ENV.sub(_ENV_NORM, answer["show"])
        if _show_decode_error(got) != want:
            return f"show: vibe {_show_decode_error(got)!r}, Haskell {want!r}"
        return None
    assert isinstance(got, ScriptForEvaluation)
    if not answer["ok"]:
        return f"Haskell rejects ({answer['show']}); vibe accepts"
    if list(got.program.version) != answer["plc_version"]:
        return f"plc version: vibe {got.program.version}, Haskell {answer['plc_version']}"
    return None


def _context(ll: str, params: list[int]) -> EvaluationContext:
    return get_cost_model_evaluation_context(mk_cost_model_lazy(Language[ll], params))


def _evaluate(request: dict) -> dict:
    """Vibe's ledger path on one ``plutus.evaluate_script`` request, in the oracle's answer shape."""
    ll, pv = request["ll"], request["pv"]
    decoded = _decode(ll, pv, bytes.fromhex(request["hex"]))
    if isinstance(decoded, ScriptDecodeError):
        return {"decoded": False, "decode_show": decoded.show()}
    ctx = _context(ll, request["params"])
    verbose = VerboseMode.Verbose if request["verbose"] else VerboseMode.Quiet
    args = [decode_data(bytes.fromhex(a)) for a in request["args"]]
    plc_ll = int(Language[ll])  # plutus-ledger-api's language index: the same constructors
    if request["budget"] is None:
        logs, res = evaluate_script_counting(plc_ll, pv, verbose, ctx, decoded, args)
    else:
        budget = Budget(*request["budget"])
        logs, res = evaluate_script_restricting(plc_ll, pv, verbose, ctx, budget, decoded, args)
    out: dict = {"decoded": True, "logs": logs}
    if isinstance(res, Budget):
        out |= {"ok": True, "budget": [res.cpu, res.memory]}
    else:
        out |= {"ok": False, "show": res.show()}
    return out


def _expected_evaluation(answer: dict) -> dict:
    if not answer["decoded"]:
        return {"decoded": False, "decode_show": answer["decode_show"]}
    out = {"decoded": True, "logs": answer["logs"], "ok": answer["ok"]}
    if answer["ok"]:
        out["budget"] = answer["budget"]
    else:
        out["show"] = answer["show"]
    return out


# --- the frozen golden -----------------------------------------------------------


def test_golden_was_recorded_from_a_pinned_oracle() -> None:
    """The golden's answers are the 11.2.4 oracle's, from an image vibe pins."""
    assert is_pinned(GOLDEN["image_id"]), GOLDEN["image_id"]
    # Not vacuous: the ledger-path selections are what the docstring says.
    assert (len(DESERIALISE), len(CONTEXTS), len(EVALUATE)) == (49, 11, 37)


@pytest.mark.parametrize("name", sorted(DESERIALISE))
def test_decode_plutus_runnable_matches_haskell(name: str) -> None:
    req, answer = DESERIALISE[name]["request"], DESERIALISE[name]["answer"]
    assert _decode_mismatch(req["ll"], req["pv"], bytes.fromhex(req["hex"]), answer) is None


def test_corpus_decodes_as_haskell() -> None:
    """Every plutus-conformance ``.flat`` file as a PlutusV1-V3 script at protocol versions 9-11."""
    bad = []
    for name, entry in GOLDEN["corpus"].items():
        req = entry["request"]
        flat = (FORK_TESTS / req["file"]).read_bytes()
        assert hashlib.sha256(flat).hexdigest() == req["sha256"], name
        script = cbor2.dumps(flat)  # ``serialise`` of a strict ByteString: one definite bytestring
        why = _decode_mismatch(req["ll"], req["pv"], script, entry["answer"])
        if why:
            bad.append(f"{name}: {why}")
    assert not bad, bad[:20]
    assert len(GOLDEN["corpus"]) == 8163


@pytest.mark.parametrize("name", sorted(CONTEXTS))
def test_cost_model_evaluation_context_matches_haskell(name: str) -> None:
    """``mkCostModelLazy`` then ``getCostModelEvaluationContext``: Haskell's verdict and error text."""
    req, answer = CONTEXTS[name]["request"], CONTEXTS[name]["answer"]
    try:
        ctx = _context(req["ll"], req["params"])
    except CostModelApplyError as e:
        assert not answer["ok"], f"Haskell accepts; vibe: {e.show()}"
        assert e.show() == answer["show"]
        return
    assert answer["ok"], f"Haskell rejects ({answer['show']}); vibe accepts"
    assert int(ctx.ledger_language) == int(Language[req["ll"]])


@pytest.mark.parametrize("name", sorted(EVALUATE))
def test_evaluation_matches_haskell(name: str) -> None:
    """Logs, budget and ``show`` of the ``EvaluationError`` (what ``PlutusFailure`` quotes)."""
    entry = EVALUATE[name]
    assert _evaluate(entry["request"]) == _expected_evaluation(entry["answer"])


# --- the live oracle -------------------------------------------------------------

#: ``(program 1.0.0 (con integer 1))`` and ``(program 1.1.0 (con integer 1))``.
INTEGER_100 = "46010000480081"
INTEGER_110 = "46010100480081"


@pytest.fixture(scope="module")
def oracle() -> Iterator[SubprocessLedgerOracle]:
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(f"ledger oracle image {DEFAULT_IMAGE} is not built")
    if not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"{DEFAULT_IMAGE} is not a pinned build")
    with SubprocessLedgerOracle() as o:
        if "plutus.evaluate_script" not in o.version().get("ops", ()):
            pytest.skip(f"{DEFAULT_IMAGE} predates the plutus.* operations (m7.5.7)")
        yield o


def _live_evaluate(oracle: SubprocessLedgerOracle, req: dict) -> dict:
    return oracle.plutus_evaluate_script(
        req["ll"],
        req["pv"],
        bytes.fromhex(req["hex"]),
        [bytes.fromhex(a) for a in req["args"]],
        req["params"],
        budget=None if req["budget"] is None else tuple(req["budget"]),
        verbose=req["verbose"],
    )


@pytest.mark.oracle
def test_live_decode_plutus_runnable(oracle: SubprocessLedgerOracle) -> None:
    bad = []
    for name, entry in sorted(DESERIALISE.items()):
        req = entry["request"]
        script = bytes.fromhex(req["hex"])
        answer = oracle.plutus_deserialise_script(req["ll"], req["pv"], script)
        why = _decode_mismatch(req["ll"], req["pv"], script, answer)
        if why:
            bad.append(f"{name}: {why}")
    assert not bad, bad


@pytest.mark.oracle
def test_live_cost_model_evaluation_context(oracle: SubprocessLedgerOracle) -> None:
    for name, entry in sorted(CONTEXTS.items()):
        req = entry["request"]
        answer = oracle.plutus_mk_evaluation_context(req["ll"], req["params"])
        try:
            _context(req["ll"], req["params"])
        except CostModelApplyError as e:
            assert not answer["ok"] and e.show() == answer["show"], name
            continue
        assert answer["ok"], name


@pytest.mark.oracle
def test_live_evaluation(oracle: SubprocessLedgerOracle) -> None:
    bad = []
    for name, entry in sorted(EVALUATE.items()):
        req = entry["request"]
        want = _expected_evaluation(_live_evaluate(oracle, req))
        got = _evaluate(req)
        if got != want:
            bad.append(f"{name}: vibe {got}, Haskell {want}")
    assert not bad, bad


@pytest.mark.oracle
@pytest.mark.parametrize(
    "ll, pv, script, ok",
    [
        ("PlutusV1", 10, INTEGER_100, True),
        ("PlutusV2", 10, INTEGER_100, True),
        ("PlutusV2", 11, INTEGER_110, True),
        ("PlutusV3", 10, INTEGER_110, False),
        ("PlutusV3", 11, INTEGER_100, False),
    ],
)
def test_live_v3_must_return_unit(
    oracle: SubprocessLedgerOracle, ll: str, pv: int, script: str, ok: bool
) -> None:
    """A script returning ``(con integer 1)`` passes as PlutusV1/V2 and is ``InvalidReturnValue`` as PlutusV3 (PLU-8)."""
    template = EVALUATE["v3_integer"]["request"]
    req = template | {"ll": ll, "pv": pv, "hex": script, "params": _params_for(ll)}
    want = _expected_evaluation(_live_evaluate(oracle, req))
    assert want["ok"] is ok
    if not ok:
        assert want["show"] == "InvalidReturnValue"
    assert _evaluate(req) == want


def _params_for(ll: str) -> list[int]:
    """The cost-model parameters the golden evaluates ``ll`` with (its ``*_integer`` / ``*_lambda`` rows)."""
    for entry in EVALUATE.values():
        if entry["request"]["ll"] == ll:
            return entry["request"]["params"]
    raise KeyError(ll)
