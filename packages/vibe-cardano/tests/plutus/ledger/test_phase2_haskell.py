"""Phase 2 on real transactions: vibe's collect and evaluate against cardano-node 11.2.4's ``applyTx``.

Each case is a signed Conway transaction that is valid apart from its scripts, sent
to the pinned 11.2.4 ledger oracle (``apply_tx`` on a snapshot derived from the
devnet's, :mod:`.phase2_fixture`) and to vibe's
:func:`~vibe.cardano.ledger.eras.alonzo.plutus.collect.collect_plutus_scripts_with_context`
and :func:`~vibe.cardano.ledger.eras.alonzo.plutus.collect.eval_plutus_scripts`.
Haskell runs the whole ``LEDGER`` rule; UTXOS (Babbage/Rules/Utxos.hs:130-160,
``expectScriptsToPass``, used by Conway) evaluates the scripts only when nothing
earlier failed, so every rejection must be the UTXOS failure alone, and is compared
part by part:

* the verdict: accepted when the scripts' outcome matches ``is_valid``;
* ``CollectErrors``: the errors, in order (``NoCostModel`` byte for byte; the
  payload of ``BadTranslation`` is the ``ContextError`` encoder held for M7.8.10,
  so only its constructor);
* ``ValidationTagMismatch _ (FailedUnexpectedly fs)``: per failure, in order, the
  ``PlutusFailure`` bytes (base64 of ``serialize' pwc``) equal vibe's
  :func:`~vibe.cardano.ledger.core.plutus.evaluate.encode_plutus_with_context`,
  and the text starts with vibe's
  :func:`~vibe.cardano.ledger.core.plutus.evaluate.script_failure_header_lines`
  (the rest is ``pretty pwcArgs``, held for M7.8.10).

The protocol version and the cost models are the snapshot's ``PParams``: a cost-model
change is two snapshots, the protocol parameters before and after the change is
enacted. Enacting it through governance (proposal, votes, ratification at the epoch
boundary) needs keys the devnet snapshot was made without, so that path is held
(``VNODE-571`` oracle-op spec).
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import cbor2
import pytest

from vibe.cardano.ledger.core.plutus.evaluate import (
    BadTranslation,
    CollectErrors,
    Fails,
    NoCostModel,
    Passes,
    encode_collect_error,
    encode_plutus_with_context,
    script_failure_header_lines,
)
from vibe.cardano.ledger.eras.alonzo.plutus.collect import (
    collect_plutus_scripts_with_context,
    eval_plutus_scripts,
)
from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    SubprocessLedgerOracle,
    image_available,
    image_id,
    is_pinned,
)

from . import phase2_cases as C
from . import phase2_fixture as F
from .phase2_cases import (
    ALWAYS,
    BATCH6_SCRIPTS,
    DATUM,
    ECDSA_65,
    ED25519_31,
    MINT_ALWAYS,
    SERIALISE_64,
    SERIALISE_65,
    SPEND_SCRIPT,
    SYSTEM_START,
    V1,
    V2,
    V2_CONS_256,
    V3,
    V3_CONS_256,
    V3_FAIL,
    V3_FAIL_B,
    V3_INTEGER,
    VARIANTS,
    WORK,
    Use,
)

pytestmark = pytest.mark.oracle


@dataclass
class Case:
    variant: str
    build: Callable[[F.Snapshot], bytes]
    #: Haskell's verdict, written down so that an agreeing but wrong pair still fails.
    accepted: bool


def _mint(script: F.Script, **kw) -> Callable[[F.Snapshot], bytes]:
    return lambda snap: C.tx(snap, [Use(script)], **kw)


def _spend(name: str, **kw) -> Callable[[F.Snapshot], bytes]:
    return lambda snap: C.tx(snap, [Use(SPEND_SCRIPT[name], spend=name)], **kw)


def _short(which: str) -> Callable[[F.Snapshot], bytes]:
    def build(snap: F.Snapshot) -> bytes:
        mem, steps = C.exact_budget(snap, WORK)
        ex = {
            "exact": (mem, steps),
            "steps": (mem, steps - 1),
            "mem": (mem - 1, steps),
        }[which]
        return C.tx(snap, [Use(WORK, ex_units=ex)])

    return build


CASES: dict[str, Case] = {
    "v1_spend_passes": Case("pv10", _spend("v1"), True),
    "v2_spend_passes": Case("pv10", _spend("v2"), True),
    "v3_spend_passes": Case("pv10", _spend("v3"), True),
    "v1_mint_passes": Case("pv10", _mint(MINT_ALWAYS[V1]), True),
    "v2_mint_returns_integer_passes": Case("pv10", _mint(MINT_ALWAYS[V2]), True),
    "v3_mint_passes": Case("pv10", _mint(MINT_ALWAYS[V3]), True),
    "v3_fails_is_valid_true": Case("pv10", _mint(V3_FAIL), False),
    "v3_fails_is_valid_false": Case("pv10", _mint(V3_FAIL, is_valid=False), True),
    "v3_passes_is_valid_false": Case("pv10", _mint(MINT_ALWAYS[V3], is_valid=False), False),
    "v3_spend_fails_is_valid_true": Case("pv10", _spend("fail_a"), False),
    "three_failures_in_order": Case(
        "pv10",
        lambda snap: C.tx(
            snap,
            [
                Use(V3_FAIL, spend="fail_a"),
                Use(V3_FAIL_B, spend="fail_b"),
                Use(V3_INTEGER),
            ],
        ),
        False,
    ),
    "pass_and_fail_mixed": Case(
        "pv10",
        lambda snap: C.tx(snap, [Use(ALWAYS[V2], spend="v2"), Use(V3_FAIL)]),
        False,
    ),
    "budget_exact_passes": Case("pv10", _short("exact"), True),
    "budget_one_step_short": Case("pv10", _short("steps"), False),
    "budget_one_memory_unit_short": Case("pv10", _short("mem"), False),
    "v3_non_unit_return": Case("pv10", _mint(V3_INTEGER), False),
    "v3_non_unit_return_is_valid_false": Case("pv10", _mint(V3_INTEGER, is_valid=False), True),
    "v2_cons_bytestring_256_pv10": Case("pv10", _mint(V2_CONS_256), True),
    "v2_cons_bytestring_256_pv11": Case("pv11", _mint(V2_CONS_256), True),
    "v3_cons_bytestring_256_pv11": Case("pv11", _mint(V3_CONS_256), False),
    "serialise_data_64_bytes": Case("pv10", _mint(SERIALISE_64), True),
    "serialise_data_65_bytes": Case("pv10", _mint(SERIALISE_65), True),
    "ecdsa_65_byte_key": Case("pv10", _mint(ECDSA_65), False),
    "ed25519_31_byte_key": Case("pv10", _mint(ED25519_31), False),
    "no_cost_model": Case("no_v1", _mint(MINT_ALWAYS[V1]), False),
    "no_cost_model_is_valid_false": Case("no_v1", _mint(MINT_ALWAYS[V1], is_valid=False), False),
    "bad_translation_v1_inline_datum": Case(
        "pv10",
        _mint(
            MINT_ALWAYS[V1],
            extra_outputs=[(F.tx_out(F.KEY.address, 2 * F.ADA, inline_datum=DATUM), 2 * F.ADA)],
        ),
        False,
    ),
    # Scripts from reference inputs (getBabbageScriptsProvided): spent and minted.
    "v2_spend_via_reference_script": Case(
        "pv10",
        lambda snap: C.tx(snap, [Use(SPEND_SCRIPT["v2"], spend="v2", via_reference=True)]),
        True,
    ),
    "v3_spend_via_reference_script": Case(
        "pv10",
        lambda snap: C.tx(snap, [Use(SPEND_SCRIPT["v3"], spend="v3", via_reference=True)]),
        True,
    ),
    "v3_mint_via_reference_script": Case(
        "pv10", lambda snap: C.tx(snap, [Use(MINT_ALWAYS[V3], via_reference=True)]), True
    ),
    "v3_mint_via_reference_script_fails": Case(
        "pv10", lambda snap: C.tx(snap, [Use(V3_FAIL, via_reference=True)]), False
    ),
    "v3_mint_via_reference_script_on_a_spent_input_fails": Case(
        "pv10",
        lambda snap: C.tx(snap, [Use(V3_FAIL, via_reference=True, holder_spent=True)]),
        False,
    ),
    # A certifying script: a stake registration with a deposit needs its witness.
    "v3_certifying_reg_deposit_passes": Case(
        "pv10", lambda snap: C.tx(snap, [Use(ALWAYS[V3], certify=True)]), True
    ),
    "v3_certifying_reg_deposit_fails": Case(
        "pv10", lambda snap: C.tx(snap, [Use(V3_FAIL, certify=True)]), False
    ),
    # PV 11 (Conway/TxInfo.hs:512): a V3 script's TxInfo refuses a reference input that
    # is also spent (BadTranslation ReferenceInputsNotDisjointFromInputs); V1/V2 have no
    # such check, and UTXO's own disjointness rule stops at PV 10 (Babbage/Rules/Utxo.hs:222-228).
    "v3_spent_input_also_referenced_pv11": Case(
        "pv11",
        lambda snap: C.tx(snap, [Use(SPEND_SCRIPT["v3"], spend="v3", also_referenced=True)]),
        False,
    ),
    "v2_spent_input_also_referenced_pv11": Case(
        "pv11",
        lambda snap: C.tx(snap, [Use(SPEND_SCRIPT["v2"], spend="v2", also_referenced=True)]),
        True,
    ),
    **{
        f"batch6_{name}_pv11": Case("pv11", _mint(script), True)
        for name, script in BATCH6_SCRIPTS.items()
    },
}


def _cost_model_change(which: str) -> Case:
    """``WORK`` with the ex units it needs under the cheaper model, before and after."""

    def build(snap: F.Snapshot) -> bytes:
        cheap = _ENV.snapshot("cheaper_add") if _ENV is not None else snap
        ex = C.exact_budget(cheap, WORK)
        return C.tx(snap, [Use(WORK, ex_units=ex)])

    return Case("pv10" if which == "before" else "cheaper_add", build, which == "after")


CASES["cost_model_change_before"] = _cost_model_change("before")
CASES["cost_model_change_after"] = _cost_model_change("after")


# --- the oracle and the snapshots ------------------------------------------------------


class Env:
    def __init__(self, oracle: SubprocessLedgerOracle, base: Path) -> None:
        self.oracle = oracle
        self.base = base
        self._snaps: dict[str, F.Snapshot] = {}
        self._states: dict[str, str] = {}

    def snapshot(self, variant: str) -> F.Snapshot:
        if variant not in self._snaps:
            pv, cms = VARIANTS[variant]
            self._snaps[variant] = F.write_snapshot(
                self.base / variant,
                C.outputs(),
                protocol_version=pv,
                cost_models=None if cms is None else cms(),
            )
        return self._snaps[variant]

    def state(self, variant: str) -> str:
        if variant not in self._states:
            snap = self.snapshot(variant)
            loaded = self.oracle.load_snapshot(str(snap.path), str(F.CONFIG.resolve()))
            self._states[variant] = self.oracle.tick(loaded)
        return self._states[variant]


_ENV: Env | None = None


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Env]:
    global _ENV
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(f"ledger oracle image {DEFAULT_IMAGE} is not built")
    if not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"{DEFAULT_IMAGE} is not a pinned build")
    base = tmp_path_factory.mktemp("phase2")
    with SubprocessLedgerOracle(mounts=[str(base), str(F.DEVNET.resolve())]) as o:
        if "apply_tx" not in o.version().get("ops", ()):  # type: ignore[operator]
            pytest.skip(f"{DEFAULT_IMAGE} predates apply_tx (m7.0.10)")
        _ENV = Env(o, base)
        yield _ENV
        _ENV = None


# --- the comparison --------------------------------------------------------------------


@dataclass
class Vibe:
    accepted: bool
    collect: CollectErrors | None
    result: object


def _vibe(snap: F.Snapshot, tx: bytes) -> Vibe:
    is_valid = cbor2.loads(tx)[2]
    collected = collect_plutus_scripts_with_context(
        C.epoch_info(), SYSTEM_START, snap.pparams, F.conway_tx(tx), snap.state_utxo
    )
    if isinstance(collected, CollectErrors):
        return Vibe(False, collected, None)
    result = eval_plutus_scripts(collected)
    return Vibe(isinstance(result, Passes) == is_valid, None, result)


def _utxos_failure(err_cbor: bytes) -> list:
    """The one ``UtxosFailure`` of the hard-fork ``ApplyTxErr``; anything else fails the test.

    ``[6 (Conway), [ConwayUtxowFailure 1 [UtxoFailure 0 [UtxosFailure 0 x]]]]``.
    """
    era, failures = cbor2.loads(err_cbor)[0]
    assert era == 6, era
    assert len(failures) == 1, failures
    ((tag1, (tag2, (tag3, utxos))),) = failures
    assert (tag1, tag2, tag3) == (1, 0, 0), failures
    return utxos


@pytest.mark.parametrize("name", sorted(CASES))
def test_phase2_verdict_and_failure_match_haskell(env: Env, name: str) -> None:
    case = CASES[name]
    snap = env.snapshot(case.variant)
    tx = case.build(snap)
    answer = env.oracle.apply_tx_detailed(env.state(case.variant), tx)
    vibe = _vibe(snap, tx)
    assert answer.accepted is case.accepted, (answer.stage, answer.era_err_text)
    assert vibe.accepted is answer.accepted
    if answer.accepted:
        # Not vacuous: an accepted transaction has a script for every redeemer (UTXOW's
        # ExtraRedeemers), so vibe must have collected and run that many.
        n_redeemers = len(cbor2.loads(tx)[1].get(5, {}))
        ran = len(vibe.result.pwcs)  # type: ignore[union-attr]
        if isinstance(vibe.result, Fails):
            ran += len(vibe.result.failures)
        assert ran == n_redeemers, (ran, n_redeemers)
        return
    assert answer.err_cbor is not None
    utxos = _utxos_failure(answer.err_cbor)
    if vibe.collect is not None:
        assert utxos[0] == 1, utxos  # CollectErrors
        haskell = utxos[1]
        assert len(haskell) == len(vibe.collect.errors)
        for h, v in zip(haskell, vibe.collect.errors, strict=True):
            if isinstance(v, BadTranslation):
                assert h[0] == 3, h  # the ContextError payload encoder is held (M7.8.10)
            else:
                assert isinstance(v, NoCostModel)
                assert h == cbor2.loads(encode_collect_error(v)), h
        return
    assert utxos[0] == 0, utxos  # ValidationTagMismatch
    _, is_valid, description = utxos
    assert is_valid is cbor2.loads(tx)[2]
    if not is_valid:
        assert description == [0]  # PassedUnexpectedly
        assert isinstance(vibe.result, Passes)
        return
    assert isinstance(vibe.result, Fails)
    tag, descriptions = description
    assert tag == 1  # FailedUnexpectedly
    assert len(descriptions) == len(vibe.result.failures)
    for (ftag, text, b64), failure in zip(descriptions, vibe.result.failures, strict=True):
        assert ftag == 1  # PlutusFailure
        assert base64.b64decode(b64) == encode_plutus_with_context(failure.plutus)
        assert b64 == base64.b64encode(encode_plutus_with_context(failure.plutus))
        header = "\n".join(script_failure_header_lines(failure)) + "\n"
        assert text.startswith(header), (text[: len(header) + 200], header)


def test_every_failure_kind_is_covered() -> None:
    """Not vacuous: the battery holds passes, both tag mismatches and both collect errors."""
    assert sum(c.accepted for c in CASES.values()) >= 10
    assert len(BATCH6_SCRIPTS) == 14
    names = set(CASES)
    for needed in (
        "v3_fails_is_valid_true",
        "v3_passes_is_valid_false",
        "no_cost_model",
        "bad_translation_v1_inline_datum",
        "budget_one_step_short",
        "cost_model_change_after",
        "v3_mint_via_reference_script_fails",
        "v3_mint_via_reference_script_on_a_spent_input_fails",
        "v3_certifying_reg_deposit_fails",
        "v3_spent_input_also_referenced_pv11",
        "v2_spent_input_also_referenced_pv11",
    ):
        assert needed in names


@pytest.mark.skip(
    reason="VNODE-571: a cost-model ParameterChange enacted through governance needs the "
    "devnet's DRep and committee keys and an op that crosses the epoch boundary after "
    "applying transactions (oracle-op spec governance.enact); cost_model_change_before and "
    "cost_model_change_after check both ends with two derived snapshots"
)
def test_cost_model_change_through_governance() -> None:
    """Proposal, votes, enactment, then a script affordable only under the new cost model."""
