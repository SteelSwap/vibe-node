"""A needed script provided by a spent output's reference script, judged by Haskell (M7.4.8).

LTX-10's held row (M7.4.8, VNODE-478): ``getBabbageScriptsProvided`` takes the
reference scripts of the outputs both the reference inputs and the *spending* inputs
point at (``referenceInputs ∪ inputs``, cardano-ledger 8af7a3a9
eras/babbage/impl/src/Cardano/Ledger/Babbage/UTxO.hs:136-148), then ``Map.union`` with
the witnessed scripts. No frozen transaction took a needed script from an output it
spends, so a mutant of vibe's ``get_babbage_scripts_provided`` that dropped the spending
inputs survived.

Evidence: ``tests/conformance/vectors/ledger/scripts-provided`` holds four signed
transactions (:mod:`vibe.tools.conformance.scripts_provided_cases`) judged by the pinned
11.2.4 ledger oracle (e7, ``applyTx``) on the gate corpus's derived devnet states at PV 10
and 11: a PlutusV3 spend and a native mint whose script is only in a spent planted
output's reference script, the mint with that output a reference input instead, and the
mint with the script nowhere. vibe's mempool (the gate sink, the corpus's frozen
pre-state) must give Haskell's stage, TxId and ``ApplyTxError`` bytes on each, and the
spending-input mutant must lose the Plutus spend (see :data:`SPENT_INPUT_CASES`).
"""

from __future__ import annotations

import functools
import json
from typing import Any

import pytest

from vibe.tools.conformance import scripts_provided_cases as spc
from vibe.tools.conformance import tx_corpus

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

PVS = tx_corpus.PVS
_W = "ConwayUtxowFailure."

#: Haskell's failure classes per case (``None``: accepted), as the frozen rows hold them.
EXPECTED: dict[str, list[str] | None] = {
    "plutus-spend-script-from-spent-input": None,
    "mint-script-from-spent-input": None,
    "mint-script-from-reference-input": None,
    "mint-script-missing": [_W + "MissingScriptWitnessesUTXOW"],
}

#: The case a provided-set without the spending inputs' reference scripts gets wrong. The
#: native mint from a spent input is no witness of it: UTXOW's missing-script check reads
#: its own ``getReferenceScripts utxo (referenceInputs ∪ inputs)`` (``sRefs``, Babbage
#: Rules/Utxow.hs:354-369, vibe ``babbage_utxow_transition``), and a native script that is
#: not in ``ScriptsProvided`` is only not evaluated (``validateFailedBabbageScripts``),
#: so Haskell with the same mutant accepts it too. A Plutus script has to be found to run.
SPENT_INPUT_CASES = ("plutus-spend-script-from-spent-input",)


@functools.cache
def _rows() -> tuple[dict[str, Any], ...]:
    return tuple(spc.load())


@functools.cache
def _sink(pv: int) -> tx_corpus.CorpusLibrarySink:
    s = tx_corpus.CorpusLibrarySink(pv)
    s.prepare((), ())
    return s


def _judge(name: str, pv: int) -> Any:
    row = {r["name"]: r for r in _rows()}[name]
    return _sink(pv).judge({"cbor": row["cbor"], "base_n": None})


def test_cases_are_the_frozen_bytes_on_the_corpus_state() -> None:
    """The builders regenerate every frozen transaction, judged on the gate corpus's
    pre-states (the ``pre_nes_sha256`` of each version) by the e7 image.
    """
    rows = _rows()
    assert [r["name"] for r in rows] == spc.names() == list(EXPECTED)
    for r in rows:
        assert spc.build(r["name"]).hex() == r["cbor"], r["name"]
    meta = json.loads(spc.META.read_text())
    corpus = json.loads(tx_corpus.META.read_text())["states"]
    for pv in PVS:
        assert meta["states"][f"pv{pv}"]["pre_nes_sha256"] == corpus[f"pv{pv}"]["pre_nes_sha256"]
    assert meta["oracle"]["image_id"].startswith("sha256:47a3d1a8")  # e7


@pytest.mark.parametrize("pv", PVS)
def test_haskell_classes(pv: int) -> None:
    """Haskell's verdict on every case is the one this module pins."""
    for r in _rows():
        h = r[f"pv{pv}"]
        assert h["classes"] == EXPECTED[r["name"]], (r["name"], h)
        want = "accepted" if EXPECTED[r["name"]] is None else "ledger_reject"
        assert h["stage"] == want and h["mempool_stage"] in (None, "applyTx"), r["name"]


@pytest.mark.parametrize("pv", PVS)
@pytest.mark.parametrize("name", list(EXPECTED))
def test_vibe_gives_haskells_verdict_and_bytes(name: str, pv: int) -> None:
    """The vibe ``applyTx`` gives Haskell's stage, TxId and ``ApplyTxError`` bytes."""
    h = {r["name"]: r for r in _rows()}[name][f"pv{pv}"]
    got = _judge(name, pv)
    assert got.stage.value == h["stage"]
    assert got.txid is not None and got.txid.hex() == h["txid"]
    assert (None if got.err_cbor is None else got.err_cbor.hex()) == h["err"]


@pytest.mark.parametrize("pv", PVS)
def test_the_spending_input_mutant_is_killed(pv: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """``get_babbage_scripts_provided`` over the reference inputs alone (the surviving mutant
    of the wave R2 review) rejects the Plutus spend Haskell accepts, and only it.
    """
    from vibe.cardano.ledger.eras.babbage import utxo as babbage_utxo

    real = babbage_utxo.get_babbage_scripts_provided

    def mutant(utxo: Any, spend_inputs: Any, reference_inputs: Any, wits: Any) -> Any:
        return real(utxo, (), reference_inputs, wits)

    monkeypatch.setattr(babbage_utxo, "get_babbage_scripts_provided", mutant)
    wrong = []
    for r in _rows():
        h = r[f"pv{pv}"]
        if _judge(r["name"], pv).stage.value != h["stage"]:
            wrong.append(r["name"])
    assert tuple(wrong) == SPENT_INPUT_CASES
