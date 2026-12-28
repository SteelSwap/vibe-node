"""Babbage's Imp ``UtxosSpec`` in its Conway instance, transcribed (M7.4.9b).

Haskell: vendor/cardano-ledger/eras/babbage/impl/testlib/Test/Cardano/Ledger/Babbage/Imp/
UtxosSpec.hs at cardano-ledger 8af7a3a9. The spec runs for every era from Babbage on;
Conway's test suite runs it with Conway's rules. ``inBabbage`` (UtxosSpec.hs:71) is False
in Conway, so the PlutusV1 cases are the "succeeds" ones. The Babbage-era instance
(protocol versions 7 and 8) needs a Babbage-era translation, which is not ported (a
held-off row in docs/development/milestones.md).

The set-up, the scripts and the runners are the Conway transcription's
(``test_conway_utxos_spec_imp.py`` beside it): UTXOS with the real collect and
evaluate for a phase-2 verdict, and Conway's whole UTXO rule for the collateral check.
"""

from __future__ import annotations

import cbor2
import pytest

from vibe.cardano.ledger.core.coin import Coin, DeltaCoin
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.core.plutus.tx_info import TxOutFromOutput
from vibe.cardano.ledger.eras.babbage import tx_info as babbage_ti
from vibe.cardano.ledger.eras.conway import tx_info as conway_ti
from vibe.cardano.ledger.eras.conway.rules import utxo as U

from . import phase2_fixture as F
from . import test_conway_utxos_spec_imp as C

V1, V2, V3 = Language.PlutusV1, Language.PlutusV2, Language.PlutusV3


def test_v1_succeeds_with_a_reference_script() -> None:
    """A V1 spend whose transaction creates an output with a native reference script.

    UtxosSpec.hs:76-96: ``ReferenceScriptsNotSupported (TxOutFromOutput 0)`` in Babbage
    only; Conway's V1 translation ignores reference scripts.
    """
    out = C.native_ref_out(F.KEY.address, 5 * F.ADA)
    C.passes(C.SNAP, C.build(C.SNAP, [C.LOCKED_IN[V1][0]], outputs=(out,)))


def test_v1_succeeds_with_a_reference_input() -> None:
    """A V1 spend with a reference input (UtxosSpec.hs:98-115; Babbage only:
    ``ReferenceInputsNotSupported``).
    """
    tx = C.build(C.SNAP, [C.LOCKED_IN[V1][0]], reference_inputs=(C.NATIVE_LOCKED_IN,))
    C.passes(C.SNAP, tx)


@pytest.mark.parametrize("lang", C.LANGS, ids=lambda x: x.name)
def test_scripts_with_bootstrap_addresses_fail(lang: Language) -> None:
    """``ByronTxOutInContext (TxOutFromOutput 0)`` (UtxosSpec.hs:122-131).

    Haskell disables it in conformance only (formal-ledger-specifications issue 1280);
    the Imp test runs.
    """
    tx = C.build(C.SNAP, [C.LOCKED_IN[lang][0]], outputs=(C.byron_out(),))
    err = C.bad_translation(C.SNAP, tx)
    assert err == conway_ti.BabbageContextError(babbage_ti.ByronTxOutInContext(TxOutFromOutput(0)))


def test_v2_succeeds_with_same_tx_in_in_regular_and_reference_inputs() -> None:
    """PV 11: a V2 script spends an output the transaction also references (UtxosSpec.hs:134-150).

    Haskell runs it at PV <= 8 or >= 11 only; at PV 9 and 10 UTXO rejects the overlap.
    """
    snap = C.at_major(11)
    locked = C.INLINE_IN[V2]
    C.passes(snap, C.build(snap, [locked], reference_inputs=(locked,)))


def test_incorrect_collateral_total() -> None:
    """``IncorrectTotalCollateralField (DeltaCoin 3_000_000) (Coin 1_000_000)``
    (UtxosSpec.hs:152-178), through Conway's UTXO.

    A V2 script output with an inline datum is spent with a 5-ada collateral input, a
    2-ada collateral return and ``totalCollateral = 1`` ada: ``babbageUtxoValidation``'s
    ``feesOK`` (``validateTotalCollateral``, Babbage/Rules/Utxo.hs:231-256) reports the
    3-ada balance against the declared 1 ada, and nothing else fails. Haskell disables
    it in conformance only (formal-ledger-specifications issue 724).
    """
    locked = C.INLINE_IN[V2]
    tx = C.build(
        C.SNAP,
        [locked],
        collateral=(C.COLL_5_IN,),
        change=C.balancing_change(C.SNAP, [locked]),
        extra_body={16: cbor2.loads(F.tx_out(F.KEY.address, 2 * F.ADA)), 17: 1 * F.ADA},
    )
    C.utxo_fails(
        C.SNAP, tx, [U.IncorrectTotalCollateralField(DeltaCoin(3 * F.ADA), Coin(1 * F.ADA))]
    )
