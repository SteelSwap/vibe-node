"""Conway UTXOS (m7.4.9a): the failure ADTs and their CBOR, the rule's branches, the seam.

Haskell (cardano-ledger 8af7a3a9): Conway/Rules/Utxos.hs (``ConwayUtxosPredFailure``
:53-65 and :110-120, ``utxosTransition`` :214-231), Alonzo/Rules/Utxos.hs
(``FailureDescription`` :259-290, ``TagMismatchDescription`` :292-308,
``AlonzoUtxosPredFailure`` :323-371, ``when2Phase`` :411-418), Babbage/Rules/Utxos.hs
(``expectScriptsToPass`` :130-155, ``babbageEvalScriptsTxInvalid`` :192-222).

The CBOR expectations are derived by hand from the ``Sum`` coders cited. The rule's
script verdicts here come from a stub evaluator: these tests check the structure, never a
script verdict (the Haskell evidence is tests/conformance/test_utxos_matches_haskell.py).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import TxId, TxIn
from vibe.cardano.ledger.core.plutus.evaluate import (
    CollectErrors as CollectResult,
)
from vibe.cardano.ledger.core.plutus.evaluate import (
    Fails,
    NoCostModel,
    Passes,
    ScriptFailure,
)
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.core.tx_out import mk_tx_out
from vibe.cardano.ledger.eras.alonzo.plutus import evaluate as seam
from vibe.cardano.ledger.eras.alonzo.rules import utxos as alonzo
from vibe.cardano.ledger.eras.alonzo.rules.utxo import UtxosEvent
from vibe.cardano.ledger.eras.babbage.collateral import coll_outs, mk_collateral_tx_in
from vibe.cardano.ledger.eras.conway.rules import utxos as conway
from vibe.cardano.ledger.eras.conway.rules.utxo import (
    UTXO,
    UtxosFailure,
    update_treasury_donation,
)
from vibe.cardano.ledger.small_steps import (
    GLOBAL_ASSERTION_POLICY,
    STS,
    TRC,
    ApplySTSOpts,
    EventPolicy,
    STSFailures,
    ValidateAll,
    ValidateSuchThat,
    apply_sts_opts_either,
)

V9 = Version(9)


def _cbor(x: Any) -> str:
    e = Encoder(V9)
    x.enc_cbor(e)
    return e.result().hex()


# -- the ADTs and their CBOR ----------------------------------------------------------


def test_tag_mismatch_descriptions() -> None:
    assert _cbor(alonzo.PassedUnexpectedly()) == "8100"  # Sum PassedUnexpectedly 0
    pf = alonzo.PlutusFailure("boom", b"QUJD")
    # Sum PlutusFailure 1 !> To s !> To b: [1, "boom", h'51554a44']
    assert _cbor(pf) == "8301" + "64626f6f6d" + "4451554a44"
    # Sum FailedUnexpectedly 1 !> To (NonEmpty): [1, [desc]]
    assert _cbor(alonzo.FailedUnexpectedly((pf,))) == "8201" + "81" + _cbor(pf)
    with pytest.raises(ValueError, match="NonEmpty"):
        alonzo.FailedUnexpectedly(())


def test_validation_tag_mismatch_is_tag_0_with_a_bool() -> None:
    for cls in (alonzo.ValidationTagMismatch, conway.ValidationTagMismatch):
        assert _cbor(cls(False, alonzo.PassedUnexpectedly())) == "8300f48100"
        assert _cbor(cls(True, alonzo.PassedUnexpectedly())) == "8300f58100"
    assert conway.CollectErrors.TAG == alonzo.CollectErrors.TAG == 1
    assert alonzo.UpdateFailure.TAG == 2
    with pytest.raises(ValueError, match="NonEmpty"):
        conway.CollectErrors(())


def test_utxos_failure_wraps_a_utxos_failure_at_tag_0() -> None:
    f = conway.ValidationTagMismatch(False, alonzo.PassedUnexpectedly())
    assert _cbor(UtxosFailure(f)) == "8200" + "8300f48100"


def test_alonzo_failures_inject_into_conway() -> None:
    d = alonzo.PassedUnexpectedly()
    assert conway.alonzo_to_conway_utxos_pred_failure(
        alonzo.ValidationTagMismatch(True, d)
    ) == conway.ValidationTagMismatch(True, d)
    errs = (NoCostModel(Language.PlutusV3),)
    assert conway.alonzo_to_conway_utxos_pred_failure(
        alonzo.CollectErrors(errs)
    ) == conway.CollectErrors(errs)
    with pytest.raises(TypeError, match="PPUP"):
        conway.alonzo_to_conway_utxos_pred_failure(alonzo.UpdateFailure(None))
    assert conway.alonzo_to_conway_utxos_event(
        alonzo.FailedPlutusScriptsEvent(("p",))
    ) == conway.FailedPlutusScriptsEvent(("p",))
    with pytest.raises(TypeError, match="PPUP"):
        conway.alonzo_to_conway_utxos_event(alonzo.AlonzoPpupToUtxosEvent(None))


# -- the rule ---------------------------------------------------------------------------


class _Evaluator:
    """Answers ``eval_plutus_scripts`` with one fixed result; records its calls."""

    def __init__(self, result: Any) -> None:
        self.result = result
        self.calls: list[tuple[Any, ...]] = []

    def collect_plutus_scripts_with_context(self, *_a: object) -> Any:
        raise AssertionError("the rule reads the annotation, not the collector")

    def eval_plutus_scripts(self, pwcs: Any) -> Any:
        self.calls.append(tuple(pwcs))
        return self.result


def _st_ann_tx(is_valid: bool, swc: Any) -> Any:
    return SimpleNamespace(tx=SimpleNamespace(is_valid=is_valid), plutus_scripts_with_context=swc)


def _run(st_ann_tx: Any, validation: Any = None) -> Any:
    opts = ApplySTSOpts(
        GLOBAL_ASSERTION_POLICY, validation or ValidateAll(), EventPolicy.EVENT_POLICY_RETURN
    )
    return apply_sts_opts_either(conway.UTXOS, opts, TRC(None, None, st_ann_tx))


@pytest.fixture
def evaluator(monkeypatch: pytest.MonkeyPatch) -> Any:
    def install(result: Any) -> _Evaluator:
        ev = _Evaluator(result)
        monkeypatch.setattr(seam, "PHASE2", ev)
        return ev

    return install


def test_valid_tx_without_scripts_passes_quietly(evaluator: Any) -> None:
    ev = evaluator(Passes())
    assert _run(_st_ann_tx(True, ())) == (None, ())
    assert ev.calls == [()]


def test_valid_tx_whose_scripts_pass_emits_the_success_event(evaluator: Any) -> None:
    evaluator(Passes(("pwc1", "pwc2")))  # type: ignore[arg-type]
    assert _run(_st_ann_tx(True, ("pwc1", "pwc2"))) == (
        None,
        (conway.SuccessfulPlutusScriptsEvent(("pwc1", "pwc2")),),
    )


def test_valid_tx_whose_script_fails_is_a_tag_mismatch(
    evaluator: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import vibe.cardano.ledger.core.plutus.evaluate as contract

    monkeypatch.setattr(contract, "encode_plutus_with_context", lambda pwc: b"\x01" + pwc)
    evaluator(Fails(("ok",), (ScriptFailure("bad", b"\x02"),)))  # type: ignore[arg-type]
    got = _run(_st_ann_tx(True, ("ok", "bad")))
    assert isinstance(got, STSFailures)
    # B64.encode of the PlutusWithContext bytes 0x0102.
    desc = alonzo.FailedUnexpectedly((alonzo.PlutusFailure("bad", b"AQI="),))
    assert got.failures == (conway.ValidationTagMismatch(True, desc),)


def test_collect_errors_fail_first_and_skip_evaluation(evaluator: Any) -> None:
    ev = evaluator(Passes())
    errs = (NoCostModel(Language.PlutusV2), NoCostModel(Language.PlutusV3))
    for flag in (True, False):
        got = _run(_st_ann_tx(flag, CollectResult(errs)))
        assert isinstance(got, STSFailures)
        assert got.failures == (conway.CollectErrors(errs),)
    assert ev.calls == []  # whenFailureFree (and forM_ over a Left)


def test_invalid_tx_whose_scripts_pass_is_passed_unexpectedly(evaluator: Any) -> None:
    for swc in ((), ("pwc",)):
        evaluator(Passes(swc))  # type: ignore[arg-type]
        got = _run(_st_ann_tx(False, swc))
        assert isinstance(got, STSFailures)
        assert got.failures == (conway.ValidationTagMismatch(False, alonzo.PassedUnexpectedly()),)


def test_invalid_tx_whose_scripts_fail_emits_both_events(evaluator: Any) -> None:
    evaluator(Fails(("ok",), (ScriptFailure("bad", "badpwc"),)))  # type: ignore[arg-type]
    assert _run(_st_ann_tx(False, ("ok", "badpwc"))) == (
        None,
        (
            conway.SuccessfulPlutusScriptsEvent(("ok",)),
            conway.FailedPlutusScriptsEvent(("badpwc",)),
        ),
    )
    evaluator(Fails((), (ScriptFailure("bad", "badpwc"),)))  # type: ignore[arg-type]
    assert _run(_st_ann_tx(False, ("badpwc",))) == (
        None,
        (conway.FailedPlutusScriptsEvent(("badpwc",)),),
    )


def test_revalidation_skips_the_2phase_check_but_not_the_collect_check(evaluator: Any) -> None:
    """``ValidateSuchThat (notElem lblStatic)`` (``internalReapplyValidatedTx``)."""
    ev = evaluator(Passes())
    no_static = ValidateSuchThat(lambda labels: alonzo.LBL_STATIC not in labels)
    assert _run(_st_ann_tx(False, ()), no_static) == (None, ())
    assert ev.calls == []
    errs = (NoCostModel(Language.PlutusV3),)
    got = _run(_st_ann_tx(True, CollectResult(errs)), no_static)
    assert isinstance(got, STSFailures) and got.failures == (conway.CollectErrors(errs),)


def test_utxo_embeds_utxos() -> None:
    f = conway.ValidationTagMismatch(False, alonzo.PassedUnexpectedly())
    assert UTXO.wrap_failed(conway.UTXOS, f) == UtxosFailure(f)
    ev = conway.FailedPlutusScriptsEvent(("p",))
    assert UTXO.wrap_event(conway.UTXOS, ev) == UtxosEvent(ev)
    assert conway.embed_utxos_failure(f) == UtxosFailure(f)
    assert conway.embed_utxos_event(ev) == UtxosEvent(ev)
    with pytest.raises(TypeError, match="no Embed"):
        UTXO.wrap_failed(STS, f)


def test_treasury_donation_counts_only_for_a_valid_tx() -> None:
    utxos = SimpleNamespace(utxos_donation=None)
    tx = SimpleNamespace(is_valid=False, body=None)
    assert update_treasury_donation(tx, utxos) is utxos


# -- the seam -----------------------------------------------------------------------------


def _tx(*, v3: list[bytes] | None = None, spend=(), ref=()) -> Any:  # type: ignore[no-untyped-def]
    wits = SimpleNamespace(plutus_v1_script=None, plutus_v2_script=None, plutus_v3_script=v3)
    raw = SimpleNamespace(spend_inputs=frozenset(spend), reference_inputs=frozenset(ref))
    return SimpleNamespace(wits=wits, body=SimpleNamespace(raw=raw))


ADDR = b"\x60" + b"\x11" * 28
IN0 = TxIn(TxId(b"\xaa" * 32), 0)
IN1 = TxIn(TxId(b"\xaa" * 32), 1)


def test_pending_evaluator_is_exact_without_plutus_scripts() -> None:
    ev = seam.PendingPlutusEvaluator()
    utxo = UTxO({IN0: mk_tx_out(ADDR, 5_000_000)})
    assert ev.collect_plutus_scripts_with_context(None, None, None, _tx(spend=[IN0]), utxo) == ()
    assert ev.eval_plutus_scripts(()) == Passes()


def test_pending_evaluator_raises_for_any_plutus_script() -> None:
    ev = seam.PendingPlutusEvaluator()
    with pytest.raises(NotImplementedError, match="m7.4.9b"):
        ev.collect_plutus_scripts_with_context(None, None, None, _tx(v3=[b"\x01"]), UTxO({}))
    with pytest.raises(NotImplementedError, match="m7.4.9b"):
        ev.eval_plutus_scripts(("pwc",))  # type: ignore[arg-type]


def test_a_reference_script_input_counts_as_providing_a_script() -> None:
    from vibe.cardano.ledger.core.tx_out import PlutusScript

    out = mk_tx_out(ADDR, 5_000_000, script=PlutusScript(2, bytes.fromhex("4401010061")))
    assert out.tag == 5
    utxo = UTxO({IN0: mk_tx_out(ADDR, 5_000_000), IN1: out})
    ev = seam.PendingPlutusEvaluator()
    for tx in (_tx(spend=[IN1]), _tx(spend=[IN0], ref=[IN1])):
        with pytest.raises(NotImplementedError, match="m7.4.9b"):
            ev.collect_plutus_scripts_with_context(None, None, None, tx, utxo)


def test_a_native_reference_script_provides_no_plutus_script() -> None:
    """A ``TimelockScript`` reference never enters ``plutusScriptsProvided``.

    ``resolveNeededPlutusScriptsWithPurpose`` keeps only the provided scripts that are
    Plutus (Alonzo/UTxO.hs:431-460), so a transaction whose only reference scripts are
    native resolves none: ``Right []``, not the m7.4.9b stop. Regression for the m7.4.21
    corpus kinds ``ref_script_small``, ``ref_scripts_under_limit``, ``ref_fee_exact`` and
    ``ref_fee_minus_one``, which raised before the seam read the script's language.
    """
    from vibe.cardano.ledger.core.tx_out import NativeScript

    native = bytes.fromhex("8200581c") + b"\x11" * 28  # [0, keyhash] (script_pubkey)
    out = mk_tx_out(ADDR, 5_000_000, script=NativeScript(native))
    assert out.tag == 5
    assert out.reference_script() == NativeScript(native)
    utxo = UTxO({IN0: mk_tx_out(ADDR, 5_000_000), IN1: out})
    ev = seam.PendingPlutusEvaluator()
    for tx in (_tx(spend=[IN1]), _tx(spend=[IN0], ref=[IN1])):
        assert not seam.provides_plutus_scripts(tx, utxo)
        assert ev.collect_plutus_scripts_with_context(None, None, None, tx, utxo) == ()


# -- collateral --------------------------------------------------------------------------


def test_the_collateral_return_takes_the_index_after_the_outputs() -> None:
    body = SimpleNamespace(
        tx_id=lambda: TxId(b"\xbb" * 32), raw=SimpleNamespace(outputs=(1, 2, 3))
    )
    assert mk_collateral_tx_in(body) == TxIn(TxId(b"\xbb" * 32), 3)
    big = SimpleNamespace(
        tx_id=lambda: TxId(b"\xbb" * 32), raw=SimpleNamespace(outputs=range(70_000))
    )
    assert mk_collateral_tx_in(big) == TxIn(TxId(b"\xbb" * 32), 2**16 - 1)  # maxBound
    no_return = SimpleNamespace(raw=SimpleNamespace(collateral_return=None))
    assert coll_outs(no_return) == UTxO({})


# -- adversarial review: the branches the frozen vectors cannot reach ----------------------


class _FailingUtxo(UTXO):
    """A UTXO whose validation step fails, then runs UTXOS (``conwayUtxoTransition``'s order).

    ``trans`` hands UTXOS ``isFailing = Failing`` (Extended.hs:721-731), so its
    ``whenFailureFree`` skips evaluation (Extended.hs:701-715).
    """

    @classmethod
    def transition_rules(cls) -> Any:
        def rule(r: Any) -> None:
            r.fail_because("validation failed")
            r.trans(conway.UTXOS, TRC(None, None, r.judgment_context().signal))

        return (rule,)


@pytest.mark.parametrize("flag", [True, False])
def test_utxos_after_a_failed_validation_does_not_evaluate(evaluator: Any, flag: bool) -> None:
    ev = evaluator(Passes())
    opts = ApplySTSOpts(GLOBAL_ASSERTION_POLICY, ValidateAll(), EventPolicy.EVENT_POLICY_RETURN)
    got = apply_sts_opts_either(_FailingUtxo, opts, TRC(None, None, _st_ann_tx(flag, ("pwc",))))
    assert isinstance(got, STSFailures)
    assert got.failures == ("validation failed",)  # no ValidationTagMismatch after it
    assert ev.calls == []


def test_revalidation_skips_the_2phase_check_of_a_valid_tx(evaluator: Any) -> None:
    """``when2Phase`` guards ``expectScriptsToPass`` too (Babbage/Rules/Utxos.hs:143-145)."""
    ev = evaluator(Fails((), (ScriptFailure("bad", b"\x02"),)))  # type: ignore[arg-type]
    no_static = ValidateSuchThat(lambda labels: alonzo.LBL_STATIC not in labels)
    assert _run(_st_ann_tx(True, ("bad",)), no_static) == (None, ())
    assert ev.calls == []


def test_a_plutus_v1_witness_script_reaches_the_seam() -> None:
    wits = SimpleNamespace(
        plutus_v1_script=[b"\x01"], plutus_v2_script=None, plutus_v3_script=None
    )
    raw = SimpleNamespace(spend_inputs=frozenset(), reference_inputs=frozenset())
    tx = SimpleNamespace(wits=wits, body=SimpleNamespace(raw=raw))
    with pytest.raises(NotImplementedError, match="m7.4.9b"):
        seam.PendingPlutusEvaluator().collect_plutus_scripts_with_context(
            None, None, None, tx, UTxO({})
        )
    wits.plutus_v1_script, wits.plutus_v2_script = None, [b"\x01"]
    with pytest.raises(NotImplementedError, match="m7.4.9b"):
        seam.PendingPlutusEvaluator().collect_plutus_scripts_with_context(
            None, None, None, tx, UTxO({})
        )


def test_txouts_indexes_at_most_the_word16_range(monkeypatch: pytest.MonkeyPatch) -> None:
    """``zip outputs [minBound ..]`` over ``TxIx = Word16``: 65 536 outputs at most, the last
    at 65 535 (State/UTxO.hs:146-158).
    """
    import vibe.cardano.ledger.core.tx_out as tx_out
    from vibe.cardano.ledger.core.state.utxo import txouts

    monkeypatch.setattr(tx_out, "tx_out_from_wire", lambda v: v)
    tid = TxId(b"\xcc" * 32)
    body = SimpleNamespace(
        tx_id=lambda: tid,
        raw=SimpleNamespace(outputs=[SimpleNamespace(value=i) for i in range(2**16 + 3)]),
    )
    got = txouts(body).un_utxo
    assert len(got) == 2**16
    assert got[TxIn(tid, 2**16 - 1)] == 2**16 - 1
    assert TxIn(tid, 0) in got


def test_refunds_after_a_same_tx_unregistration_use_the_stored_deposit() -> None:
    """``shelleyTotalRefundsTxCerts`` (Shelley/TxCert.hs:692-720): ``reg c; unreg c; unreg c``
    refunds the key deposit once (``Set.delete``), then ``lookupDeposit c``.
    """
    from vibe.cardano.core_types import KeyHash
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.credential import key_hash_obj
    from vibe.cardano.ledger.eras.conway.tx_cert import (
        ConwayRegCert,
        ConwayRegDelegCert,
        ConwayUnRegCert,
        DelegStake,
        shelley_total_deposits_tx_certs,
        shelley_total_refunds_tx_certs,
    )

    c = key_hash_obj(KeyHash(b"\x01" * 28))
    pp = SimpleNamespace(
        cpp_key_deposit=SimpleNamespace(un_compact_coin=400_000),
        cpp_pool_deposit=SimpleNamespace(un_compact_coin=0),
    )
    certs = (ConwayRegCert(c, None), ConwayUnRegCert(c, None), ConwayUnRegCert(c, None))
    assert shelley_total_refunds_tx_certs(pp, lambda _c: None, certs) == Coin(400_000)
    assert shelley_total_refunds_tx_certs(pp, lambda _c: Coin(7), certs) == Coin(400_007)
    # RegDepositDelegTxCert is a registration in both folds (Conway/TxCert.hs:138-142).
    rd = ConwayRegDelegCert(c, DelegStake(KeyHash(b"\x02" * 28)), 400_000)
    assert shelley_total_deposits_tx_certs(pp, lambda _p: False, (rd,)) == Coin(400_000)
    assert shelley_total_refunds_tx_certs(
        pp, lambda _c: Coin(9), (rd, ConwayUnRegCert(c, 400_000))
    ) == Coin(400_000)
