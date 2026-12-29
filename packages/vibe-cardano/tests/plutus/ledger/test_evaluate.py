"""``Cardano.Ledger.Plutus.Evaluate`` (module 5.10): evaluation, the debug blob, the failure header.

Haskell: cardano-ledger-core ``Plutus/Evaluate.hs`` at the 11.2.4 pin 8af7a3a9.
The end-to-end agreement with Haskell's ``applyTx`` is
``test_phase2_haskell.py``; this file pins the pieces:

* ``transExUnits`` saturates each component at ``maxBound :: SatInt``;
* the ``PlutusWithContext`` CBOR round-trips, decodes at its own protocol version and
  fails where ``FromCBOR`` fails;
* evaluation uses only the cost model's own evaluation context, never uplc's
  defaults (``tools.eval``'s cost models and budget);
* a Python exception that is not a plutus evaluation failure propagates;
* a negative cost-model parameter gives Haskell's budget and verdict (live oracle);
* CRYPTO-17: the Ed25519 length checks hold under ``python -O``.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator

import pytest

from vibe.cardano.core_types import (
    Budget,
    CostModelApplyError,
    EvaluationError,
    PlutusInteger,
    PlutusLedgerLanguage,
)
from vibe.cardano.ledger.core.plutus.cost_models import (
    get_cost_model_evaluation_context,
    mk_cost_model_lazy,
)
from vibe.cardano.ledger.core.plutus.evaluate import (
    MAX_SAT_INT,
    Fails,
    Passes,
    PlutusWithContext,
    ScriptFailure,
    decode_plutus_with_context,
    encode_plutus_with_context,
    evaluate_plutus_with_context,
    run_plutus_script,
    run_plutus_script_with_logs,
    script_failure_header_lines,
    script_failure_message,
    trans_ex_units,
)
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits
from vibe.cardano.ledger.core.plutus.language import (
    Language,
    Plutus,
    PlutusBinary,
    PlutusV3Args,
    decode_plutus_runnable,
)
from vibe.cardano.ledger.eras.alonzo.plutus.collect import collect_plutus_scripts_with_context
from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    LedgerOracleError,
    SubprocessLedgerOracle,
    image_available,
    image_id,
    is_pinned,
)

from . import phase2_cases as H
from . import phase2_fixture as F

V1, V2, V3 = Language.PlutusV1, Language.PlutusV2, Language.PlutusV3


def _collect(uses: list[H.Use], **kw) -> tuple[PlutusWithContext, ...]:
    snap = F.offline_snapshot(H.outputs())
    tx = H.tx(snap, uses, **kw)
    got = collect_plutus_scripts_with_context(
        H.epoch_info(), H.SYSTEM_START, snap.pparams, F.conway_tx(tx), snap.state_utxo
    )
    assert isinstance(got, tuple), got
    return got


def _eval_module() -> object:
    """The fork module behind the facade's ``evaluate_script_restricting`` (to patch it)."""
    from vibe.cardano.core_types import evaluate_script_restricting

    return sys.modules[evaluate_script_restricting.__module__]


# --- transExUnits ------------------------------------------------------------------


def test_trans_ex_units_swaps_to_cpu_memory_and_saturates() -> None:
    assert trans_ex_units(ExUnits(mem=3, steps=5)) == Budget(5, 3)
    big = 2**64 + 7
    assert trans_ex_units(ExUnits(mem=big, steps=1)) == Budget(1, MAX_SAT_INT)
    assert trans_ex_units(ExUnits(mem=1, steps=big)) == Budget(MAX_SAT_INT, 1)
    assert MAX_SAT_INT == 2**63 - 1


# --- the PlutusWithContext CBOR ----------------------------------------------------


@pytest.mark.parametrize(
    "uses",
    [
        [H.Use(H.ALWAYS[V1], spend="v1")],  # LegacyPlutusArgs3
        [H.Use(H.MINT_ALWAYS[V2])],  # LegacyPlutusArgs2
        [H.Use(H.ALWAYS[V3], spend="v3")],  # PlutusV3Args
    ],
    ids=["v1-spend", "v2-mint", "v3-spend"],
)
def test_plutus_with_context_round_trips(uses: list[H.Use]) -> None:
    (pwc,) = _collect(uses)
    raw = encode_plutus_with_context(pwc)
    back = decode_plutus_with_context(raw)
    assert encode_plutus_with_context(back) == raw
    assert (back.protocol_version, back.args, back.ex_units, back.cost_model) == (
        pwc.protocol_version,
        pwc.args,
        pwc.ex_units,
        pwc.cost_model,
    )
    assert back.script.plutus == pwc.script.plutus
    assert back.script_hash == pwc.script_hash
    assert raw[0] == 0x85  # encodeListLen 5


def test_plutus_with_context_decoder_fails_where_haskell_fails() -> None:
    (pwc,) = _collect([H.Use(H.ALWAYS[V3], spend="v3")])
    raw = encode_plutus_with_context(pwc)
    with pytest.raises(Exception):
        decode_plutus_with_context(raw + b"\x00")  # decodeFull': leftover bytes
    with pytest.raises(Exception):
        decode_plutus_with_context(b"\x84" + raw[1:])  # wrong record length
    lang_at = raw.index(b"\x82\x02")  # [language 2, bytes]
    with pytest.raises(Exception):  # decodeEnumBounded: language 9
        decode_plutus_with_context(raw[:lang_at] + b"\x82\x09" + raw[lang_at + 2 :])


# --- evaluation ---------------------------------------------------------------------


def test_failure_header_lines_quote_the_script() -> None:
    (pwc,) = _collect([H.Use(H.V3_FAIL)])
    result = run_plutus_script(pwc)
    assert isinstance(result, Fails)
    (failure,) = result.failures
    assert isinstance(failure.error, EvaluationError)
    lines = script_failure_header_lines(failure)
    assert lines[0] == ""
    assert lines[1] == "The PlutusV3 script failed:"
    assert lines[4] == f'The script hash is:ScriptHash "{pwc.script_hash.hex()}"'
    assert lines[5].startswith("The plutus evaluation error is: CekError ")
    assert lines[6] == "The protocol version is: Version 10"
    with pytest.raises(NotImplementedError, match="M7.8.10"):
        script_failure_message(failure)  # the pretty pwcArgs part is held
    assert ScriptFailure("text", pwc).message == "text"  # the fakes' ready text


def test_run_plutus_script_is_quiet_and_passes() -> None:
    (pwc,) = _collect([H.Use(H.ALWAYS[V3], spend="v3")])
    logs, result = run_plutus_script_with_logs(pwc)
    assert logs == []
    assert result == Passes((pwc,))


def test_undecodable_script_is_a_codec_error_without_evaluation(monkeypatch) -> None:
    (pwc,) = _collect([H.Use(H.ALWAYS[V3], spend="v3")])
    bad = decode_plutus_runnable(10, Plutus(V3, PlutusBinary(b"\x41\x00")))
    pwc = PlutusWithContext(10, bad, pwc.args, pwc.ex_units, pwc.cost_model)

    def boom(*a, **k):  # noqa: ANN002, ANN003
        raise AssertionError("evaluated an undecodable script")

    import vibe.cardano.core_types as ct

    monkeypatch.setattr(ct, "evaluate_script_restricting", boom)
    logs, err = evaluate_plutus_with_context(False, pwc)
    assert logs == []
    assert type(err).__name__ == "CodecError"
    assert str(err).startswith("CodecError ")


def test_evaluation_uses_only_the_cost_models_context(monkeypatch) -> None:
    """No default eval: uplc's default cost models and budget are never reached.

    ``tools.eval`` runs with ``default_budget()`` and the default PlutusV3 cost models;
    the ledger path must get its machine parameters from the cost model's evaluation
    context (``mkEvaluationContext`` per language, ``cost_models_for_variant`` per
    protocol version) and its budget from the redeemer.
    """
    import uplc.cost_model as cm

    ev = _eval_module()

    (pwc,) = _collect([H.Use(H.WORK, ex_units=(10_000, 10_000_000))])
    ectx = get_cost_model_evaluation_context(pwc.cost_model)

    def forbidden(name: str):
        def f(*a, **k):  # noqa: ANN002, ANN003
            raise AssertionError(f"the ledger path reached uplc.cost_model.{name}")

        return f

    for name in dir(cm):
        if name.startswith("default_") and name not in (
            "default_cost_model_params_for_variant",  # cost_models_for_variant's base
        ):
            monkeypatch.setattr(cm, name, forbidden(name))
    seen = []
    real = ev.evaluate_term

    def spy(budget, pv, version, verbose, ctx, term):  # noqa: ANN001, ANN202
        seen.append((budget, ctx))
        return real(budget, pv, version, verbose, ctx, term)

    monkeypatch.setattr(ev, "evaluate_term", spy)
    assert run_plutus_script(pwc) == Passes((pwc,))
    ((budget, ctx),) = seen
    assert ctx is ectx
    assert budget == Budget(10_000_000, 10_000)


def test_a_python_exception_propagates(monkeypatch) -> None:
    """A bug in the evaluator is never a failed script (``processLogsAndErrors``)."""
    ev = _eval_module()
    (pwc,) = _collect([H.Use(H.ALWAYS[V3], spend="v3")])
    real = ev.evaluate_term

    def broken(*a):  # noqa: ANN002, ANN202
        res = real(*a)
        res.value = RuntimeError("bug in the machine")
        return res

    monkeypatch.setattr(ev, "evaluate_term", broken)
    with pytest.raises(RuntimeError, match="bug in the machine"):
        run_plutus_script(pwc)


def test_ed25519_length_checks_hold_under_python_O() -> None:
    """CRYPTO-17: a 31-byte Ed25519 key fails the script even with assertions off.

    The pinned fork (since a87125d1) checks the lengths with explicit
    ``BuiltinEvaluationFailure`` raises (uplc#12 removed the ``assert`` statements,
    uplc#16 typed the failure), as ``verifyEd25519Signature`` does
    (PlutusCore/Crypto/Ed25519.hs:23-45).
    """
    code = (
        "from vibe.cardano.core_types import *\n"
        "from vibe.cardano.ledger.core.plutus.cost_models import *\n"
        "from vibe.cardano.ledger.core.plutus.language import *\n"
        "import sys\n"
        f"script = bytes.fromhex({H.ED25519_31.binary.hex()!r})\n"
        f"params = {list(F.original_pparams().cpp_cost_models.valid[V3].params)!r}\n"
        "r = decode_plutus_runnable(10, Plutus(Language.PlutusV3, PlutusBinary(script)))\n"
        "ectx = get_cost_model_evaluation_context(mk_cost_model_lazy(Language.PlutusV3, params))\n"
        "logs, res = evaluate_script_restricting(PlutusLedgerLanguage.PlutusV3, 10,\n"
        "    VerboseMode.Quiet, ectx, Budget(10**9, 10**7), r.decoded, [PlutusInteger(0)])\n"
        "print(sys.flags.optimize, type(res).__name__)\n"
    )
    out = subprocess.run(
        [sys.executable, "-O", "-c", code], capture_output=True, text=True, check=True
    ).stdout.split()
    assert out == ["1", "CekError"], out


# --- negative cost-model parameters against the live oracle --------------------------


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


def _devnet_v3() -> list[int]:
    return list(F.original_pparams().cpp_cost_models.valid[V3].params)


def _negative(**changes: int) -> list[int]:
    from vibe.cardano.core_types import param_names

    names = param_names(PlutusLedgerLanguage.PlutusV3)
    params = _devnet_v3()
    for k, v in changes.items():
        params[names.index(k)] = v
    return params


NEGATIVE = {
    "apply_cpu": _negative(**{"cekApplyCost-exBudgetCPU": -16_000}),
    "add_intercept": _negative(**{"addInteger-cpu-arguments-intercept": -100_788}),
    "add_memory": _negative(**{"addInteger-memory-arguments-intercept": -10_000}),
    "startup": _negative(
        **{"cekStartupCost-exBudgetCPU": -100, "cekStartupCost-exBudgetMemory": -100}
    ),
    "all_minus_one": [-1] * 251,
}


@pytest.mark.oracle
@pytest.mark.parametrize("name", sorted(NEGATIVE))
@pytest.mark.parametrize("budget", [(10_000_000_000, 14_000_000), (0, 0), (1, 1)])
def test_negative_cost_model_parameters_match_haskell(
    oracle: SubprocessLedgerOracle, name: str, budget: tuple[int, int]
) -> None:
    """``mkEvaluationContext`` takes ``Int64`` parameters; a negative cost is charged as is."""
    params = NEGATIVE[name]
    script = H.WORK.binary
    try:
        want = oracle.plutus_evaluate_script(
            "PlutusV3", 10, script, [b"\x00"], params, budget=budget
        )
    except LedgerOracleError:
        with pytest.raises(CostModelApplyError):
            get_cost_model_evaluation_context(mk_cost_model_lazy(V3, params))
        return
    cost_model = mk_cost_model_lazy(V3, params)
    runnable = decode_plutus_runnable(10, Plutus(V3, PlutusBinary(script)))
    pwc = PlutusWithContext(
        10, runnable, PlutusV3Args(PlutusInteger(0)), ExUnits(budget[1], budget[0]), cost_model
    )
    logs, got = evaluate_plutus_with_context(False, pwc)
    assert want["decoded"]
    if want["ok"]:
        assert isinstance(got, Budget), got
        assert [got.cpu, got.memory] == want["budget"]
    else:
        assert isinstance(got, EvaluationError), got
        assert got.show() == want["show"]
    assert logs == want["logs"]
