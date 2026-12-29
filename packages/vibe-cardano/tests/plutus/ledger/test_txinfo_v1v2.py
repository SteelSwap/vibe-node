"""vibe's PlutusV1/V2 ``TxInfo`` agrees with cardano-ledger 8af7a3a9 (the 11.2.4 ledger), module 5.9a.

Three acceptance checks, all against Haskell:

1. **Byte identity on the ledger's own goldens.** For every PlutusV1/V2
   ``TranslationInstance`` of cardano-ledger's Conway ``translations.cbor`` (40 V1,
   34 V2) vibe builds the ``TxInfo`` from the instance's transaction and UTxO
   (``toPlutusTxInfo``, Conway/TxInfo.hs:419-494) and its ``toData`` bytes must equal
   Haskell's: ``serialise (toData tiResult)`` from the pinned 11.2.4 oracle's
   ``plutus.tx_info_to_data``. The frozen answers are the uplc fork's
   ``tests/golden/ledger_api_v1v2_1.71.0.0.golden.json`` (pinned image id; each
   answer's ``request_sha256`` is checked against the instance's ``tiResult``), and
   the live oracle re-answers when the image is present. The Babbage golden's 100
   instances (47 V1, 53 V2) are checked the same way with Babbage's translation
   (Babbage/TxInfo.hs:353-427); 90 of them carry genesis-delegation or MIR
   certificates, which the facade decodes since the M7.1.4e repin onto the pycardano
   fork's main (``transTxCert``: ``DCertGenesis``, ``DCertMir``).
2. **The V1 restrictions give Haskell's ``ContextError``.** Babbage's V1 refuses
   reference inputs, reference scripts, inline datums and Byron addresses, in that
   order (Babbage/TxInfo.hs:112-128, 353-384); Conway's V1 refuses inline datums and
   Byron addresses but not reference scripts, translates (and so checks) the
   reference inputs, and first refuses Conway's own fields
   (Conway/TxInfo.hs:326-454). The Babbage instances and the Conway V2 instances are translated as V1, and the error
   must be the one the Haskell source gives for that transaction.
3. **plutus-ledger-api parses what vibe builds.** Every ``ScriptContext`` vibe builds
   from the goldens, and mutations of it, get Haskell's ``fromBuiltinData`` verdict
   (``plutus.ledger_api_from_data``), frozen by
   ``python -m vibe.tools.oracle.script_context_vectors`` and re-asked live; the
   facade's ``ledger_api_v1``/``ledger_api_v2`` ``from_data`` must agree.

The errors of check 2 are compared with the Haskell source's order and values on
the goldens' transactions. Haskell's own ``ContextError`` is checked too, for the
Conway V1 reference-input and inline-datum cases (``test_context_error_live``): the
pinned 11.2.4 ledger oracle's ``applyTx`` answers on a snapshot derived from the
devnet's, frozen by :mod:`.context_error_cases` (the route the coordinator chose on
2026-12-27 for VNODE-555, instead of a ``plutus.tx_info`` oracle operation).
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterator
from functools import cache
from pathlib import Path

import pytest

from vibe.cardano.core_types import (
    Tx,
    TxIn,
    decode_data,
    encode_data,
    ledger_api_v1,
    ledger_api_v2,
)
from vibe.cardano.ledger.core.address import AddrBootstrap
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.core.plutus.tx_info import TxOutFromInput, TxOutFromOutput
from vibe.cardano.ledger.eras.alonzo.plutus import tx_info as alonzo
from vibe.cardano.ledger.eras.babbage import tx_info as babbage
from vibe.cardano.ledger.eras.conway import tx_info as conway
from vibe.cardano.ledger.eras.conway.tx_info_v1v2 import CONWAY_ERA
from vibe.cardano.ledger.eras.conway.tx_out import decode_tx_out_bytes
from vibe.tools.oracle import script_context_vectors as scv
from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    SubprocessLedgerOracle,
    image_available,
    image_id,
    is_pinned,
)

from . import context_error_cases as CE
from .translation_instance import (
    ERA_PROT_VER_HIGH,
    Instance,
    golden,
    instance,
    ledger_tx_info,
    rewrite_tx,
)

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

ROOT = Path(__file__).resolve().parents[5]


@cache
def _fork_golden() -> dict:
    """The uplc fork's frozen ``tx_info_to_data`` answers (read on first use)."""
    return json.loads(
        (ROOT / "vendor/uplc/tests/golden/ledger_api_v1v2_1.71.0.0.golden.json").read_text()
    )


@cache
def _context_golden() -> dict:
    """The frozen ``fromBuiltinData`` verdicts (read on first use)."""
    return json.loads(
        (Path(__file__).parent / "golden" / "script_context_from_data.golden.json").read_text()
    )


def _v1v2(era: str) -> list[Instance]:
    return [i for i in golden(era) if i.language in (Language.PlutusV1, Language.PlutusV2)]


def _translatable() -> list[Instance]:
    return _v1v2("conway") + [i for i in _v1v2("babbage") if i.tx is not None]


def _translatable_id(i: Instance) -> str:
    return f"{i.key}-{i.version}"


# Collection keeps only the keys and ids of the translatable instances; the tests
# resolve each instance from the shared cache, which is dropped here and at teardown.
_TRANSLATABLE_KEYS = [i.key for i in _translatable()]
_TRANSLATABLE_IDS = [_translatable_id(i) for i in _translatable()]
golden.cache_clear()


@pytest.fixture(scope="module", autouse=True)
def _release_module_caches() -> Iterator[None]:
    """Drop the decoded goldens, the context cases and the JSON goldens at module end."""
    yield
    golden.cache_clear()
    _context_cases.cache_clear()
    _fork_golden.cache_clear()
    _context_golden.cache_clear()


def _translate(inst: Instance, lti: object | None = None, lang: Language | None = None) -> object:
    """Vibe's ``toPlutusTxInfo`` for the instance: the ``TxInfo`` or the ``ContextError``."""
    lti = ledger_tx_info(inst) if lti is None else lti
    lang = inst.language if lang is None else lang
    if inst.era == "conway":
        return conway.to_plutus_tx_info(lang, lti)
    f = babbage.babbage_tx_info_v1 if lang == Language.PlutusV1 else babbage.babbage_tx_info_v2
    return f(lti)


def _case_sha(inst: Instance) -> str:
    """The fork recorder's ``request_sha256`` of the instance's ``tx_info_to_data`` case."""
    case = {"version": inst.version, "tx_info": inst.result.hex()}
    return hashlib.sha256(json.dumps(case, sort_keys=True).encode()).hexdigest()


# --- the goldens -----------------------------------------------------------------------


def test_golden_counts_and_pins() -> None:
    """The instance counts this module's evidence rests on, and the frozen answers' image."""
    counts = Counter((i.era, i.version) for e in ("babbage", "conway") for i in golden(e))
    assert counts == {
        ("babbage", "PV1"): 47,
        ("babbage", "PV2"): 53,
        ("conway", "PV1"): 40,
        ("conway", "PV2"): 34,
        ("conway", "PV3"): 26,
    }
    decodable = Counter(i.version for i in _v1v2("babbage") if i.tx is not None)
    assert decodable == {"PV1": 47, "PV2": 53}
    assert all(i.tx is not None for i in golden("conway"))
    assert is_pinned(_fork_golden()["oracle_image"]), _fork_golden()["oracle_image"]
    assert is_pinned(_context_golden()["oracle"]["image_id"]), _context_golden()["oracle"]
    for inst in _v1v2("babbage") + _v1v2("conway"):
        rec = _fork_golden()["tx_info"][inst.key]
        assert rec["request_sha256"] == _case_sha(inst), inst.key
        assert rec["answer"]["ok"] and rec["answer"]["version"] == inst.version, inst.key


# --- acceptance 1: byte identity --------------------------------------------------------


@pytest.mark.parametrize("key", _TRANSLATABLE_KEYS, ids=_TRANSLATABLE_IDS)
def test_tx_info_bytes_match_haskell(key: str) -> None:
    """Vibe's ``TxInfo`` ``toData`` bytes are Haskell's ``serialise (toData tiResult)``."""
    inst = instance(key)
    info = _translate(inst)
    assert hasattr(info, "to_data"), info
    expected = ledger_api_v1.TxInfo if inst.language == Language.PlutusV1 else ledger_api_v2.TxInfo
    assert type(info) is expected
    got = encode_data(info.to_data()).hex()
    assert got == _fork_golden()["tx_info"][inst.key]["answer"]["data"]


def test_tx_info_byte_identity_counts() -> None:
    """74 Conway and 100 Babbage instances are compared byte for byte (acceptance 1).

    10 Babbage ones before the M7.1.4e repin: the other 90 carry genesis-delegation or
    MIR certificates, which the pinned fork could not decode.
    """
    c = Counter((i.era, i.version) for i in _translatable())
    assert c == {
        ("conway", "PV1"): 40,
        ("conway", "PV2"): 34,
        ("babbage", "PV1"): 47,
        ("babbage", "PV2"): 53,
    }


@pytest.fixture(scope="module")
def oracle() -> Iterator[SubprocessLedgerOracle]:
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(f"ledger oracle image {DEFAULT_IMAGE} is not built")
    if not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"{DEFAULT_IMAGE} is not a pinned build")
    with SubprocessLedgerOracle() as o:
        ops = o.version().get("ops", ())
        if "plutus.tx_info_to_data" not in ops or "plutus.ledger_api_from_data" not in ops:
            pytest.skip(f"{DEFAULT_IMAGE} predates the plutus.* operations (m7.5.7r)")
        yield o


@pytest.mark.oracle
def test_tx_info_bytes_match_live_oracle(oracle: SubprocessLedgerOracle) -> None:
    """The live 11.2.4 oracle gives the frozen bytes, and vibe's, for all 174 instances."""
    n = 0
    for inst in _translatable():
        live = {k: v for k, v in oracle.plutus_tx_info_to_data(inst.result).items() if k != "id"}
        assert live == _fork_golden()["tx_info"][inst.key]["answer"], inst.key
        assert encode_data(_translate(inst).to_data()).hex() == live["data"], inst.key
        n += 1
    assert n == 174


# --- acceptance 2: the V1 restrictions --------------------------------------------------


def _tx(inst: Instance, drop: set[int] = frozenset(), add: dict | None = None) -> Tx:
    """The instance's transaction, rewritten; certificates dropped if the facade cannot decode it."""
    if inst.tx is None:
        drop = set(drop) | {4}
    if not drop and not add:
        return inst.tx  # type: ignore[return-value]
    v = ERA_PROT_VER_HIGH[inst.era]
    return Tx.from_cbor(rewrite_tx(inst.tx_bytes, v, drop, add), protocol_version=v)


def _lti(inst: Instance, tx: Tx, utxo: dict | None = None) -> object:
    base = ledger_tx_info(inst)
    return type(base)(
        prot_ver=base.prot_ver,
        epoch_info=base.epoch_info,
        system_start=base.system_start,
        utxo=inst.utxo if utxo is None else utxo,
        tx=tx,
        scripts_used={},
    )


def _is_byron(out: object, era_name: str) -> bool:
    era = babbage.BABBAGE_ERA if era_name == "babbage" else CONWAY_ERA
    return isinstance(alonzo.addr_tx_out(out, era), AddrBootstrap)  # type: ignore[arg-type]


def _expected_babbage_v1(tx: Tx, utxo: dict) -> object | None:
    """The ``BabbageContextError`` the Haskell source gives for a V1 translation, or ``None``.

    Babbage/TxInfo.hs:353-384: reference inputs (the whole set), then each input in
    ``Set`` order (missing: ``TranslationLogicMissingInput``; then ``transTxOutV1``:
    reference script, inline datum, Byron address), then each output by index.
    """
    body = tx.transaction_body
    refs = sorted(set(body.reference_inputs or ()))
    if refs:
        return babbage.ReferenceInputsNotSupported(tuple(refs))

    def out_error(src: object, out: object) -> object | None:
        if out.script is not None:  # type: ignore[attr-defined]
            return babbage.ReferenceScriptsNotSupported(src)
        if out.datum is not None:  # type: ignore[attr-defined]
            return babbage.InlineDatumsNotSupported(src)
        if _is_byron(out, "babbage"):
            return babbage.ByronTxOutInContext(src)
        return None

    for i in sorted(set(body.inputs)):
        if i not in utxo:
            return babbage.AlonzoContextError(alonzo.TranslationLogicMissingInput(i))
        e = out_error(TxOutFromInput(i), utxo[i])
        if e is not None:
            return e
    for ix, o in enumerate(body.outputs):
        e = out_error(TxOutFromOutput(ix), o)
        if e is not None:
            return e
    return None


def _expected_conway_v1(tx: Tx, utxo: dict) -> object | None:
    """The ``ConwayContextError`` the Haskell source gives for a V1 translation, or ``None``.

    Conway/TxInfo.hs:419-454 (no Conway-only field in these): each input, then each
    reference input (``mapM_ transTxInInfoV1``), then each output; ``transTxOutV1``
    (:326-341) refuses an inline datum, then a Byron address, not a reference script.
    """
    body = tx.transaction_body

    def out_error(src: object, out: object) -> object | None:
        if out.datum is not None:  # type: ignore[attr-defined]
            return conway.BabbageContextError(babbage.InlineDatumsNotSupported(src))
        if _is_byron(out, "conway"):
            return conway.BabbageContextError(babbage.ByronTxOutInContext(src))
        return None

    for i in sorted(set(body.inputs)) + sorted(set(body.reference_inputs or ())):
        if i not in utxo:
            return conway.BabbageContextError(
                babbage.AlonzoContextError(alonzo.TranslationLogicMissingInput(i))
            )
        e = out_error(TxOutFromInput(i), utxo[i])
        if e is not None:
            return e
    for ix, o in enumerate(body.outputs):
        e = out_error(TxOutFromOutput(ix), o)
        if e is not None:
            return e
    return None


def _kind(err: object) -> str:
    while type(err).__name__ in ("BabbageContextError", "AlonzoContextError") and hasattr(
        err, "error"
    ):
        err = err.error  # type: ignore[attr-defined]
    src = getattr(err, "source", None)
    return type(err).__name__ + (f"/{type(src).__name__}" if src is not None else "")


def _donor(era: str, inline: bool, script: bool) -> bytes:
    """The bytes of a golden output with (or without) an inline datum and a reference script."""
    from vibe.cardano.core_types import original_cbor

    for inst in _v1v2(era):
        if inst.tx is None:
            continue
        for o in inst.tx.transaction_body.outputs:
            if (o.datum is not None) == inline and (o.script is not None) == script:
                return original_cbor(o)  # type: ignore[return-value]
    raise AssertionError(f"no {era} output with inline={inline}, script={script}")


def _INLINE(era: str) -> bytes:
    return _donor(era, True, False)


def _REF_SCRIPT(era: str) -> bytes:
    return _donor(era, False, True)


def _outputs_plus(tx: Tx, extra: bytes) -> bytes:
    """The body's outputs (key 1) with one more output appended, as CBOR."""
    from vibe.cardano.core_types import original_cbor

    outs = list(tx.transaction_body.outputs)
    n = len(outs) + 1
    head = bytes([0x80 + n]) if n < 24 else bytes([0x98, n])
    return head + b"".join(original_cbor(o) for o in outs) + extra  # type: ignore[misc]


def _babbage_v1_cases() -> Iterator[tuple[str, Instance, Tx, dict]]:
    """Every Babbage V1/V2 instance as a V1 transaction: as is, without reference inputs,
    and with its first input missing from the UTxO.
    """
    for inst in _v1v2("babbage"):
        tx = _tx(inst)
        yield "as-is", inst, tx, inst.utxo
        if tx.transaction_body.reference_inputs:
            yield "no-ref-inputs", inst, _tx(inst, drop={18}), inst.utxo
        first = sorted(set(tx.transaction_body.inputs))[0]
        yield (
            "missing-input",
            inst,
            _tx(inst, drop={18}),
            {k: v for k, v in inst.utxo.items() if k != first},
        )
        if inst.language == Language.PlutusV1:
            for label, donor in (
                ("inline-datum-output", _INLINE),
                ("ref-script-output", _REF_SCRIPT),
            ):
                yield (
                    label,
                    inst,
                    _tx(inst, add={1: _outputs_plus(tx, donor("babbage"))}),
                    inst.utxo,
                )


def test_babbage_v1_restrictions_match_haskell() -> None:
    """Babbage's V1 ``toPlutusTxInfo`` gives the Haskell error, in Haskell's order (acceptance 2)."""
    kinds: Counter = Counter()
    ok = 0
    by_case = Counter()
    for label, inst, tx, utxo in _babbage_v1_cases():
        name = f"{inst.key}/{label}"
        got = babbage.babbage_tx_info_v1(_lti(inst, tx, utxo))
        want = _expected_babbage_v1(tx, utxo)
        if want is None:
            assert type(got) is ledger_api_v1.TxInfo, (name, got)
            ok += 1
        else:
            assert got == want, (name, got, want)
            kinds[_kind(got)] += 1
        by_case[label] += 1
    # The golden's 47 V1 instances translate as V1; the 53 V2 ones do not.
    assert ok == 47, ok
    assert by_case == {
        "as-is": 100,
        "no-ref-inputs": 50,
        "missing-input": 100,
        "inline-datum-output": 47,
        "ref-script-output": 47,
    }, by_case
    assert kinds == {
        "ReferenceInputsNotSupported": 50,
        "ReferenceScriptsNotSupported/TxOutFromInput": 50,
        "InlineDatumsNotSupported/TxOutFromInput": 3,
        "TranslationLogicMissingInput": 100,
        "InlineDatumsNotSupported/TxOutFromOutput": 47,
        "ReferenceScriptsNotSupported/TxOutFromOutput": 47,
    }, kinds


def test_conway_v1_restrictions_match_haskell() -> None:
    """Conway's V1 translation of the Conway V2 instances gives the Haskell error (acceptance 2)."""
    kinds: Counter = Counter()
    passed: Counter = Counter()
    n = 0
    for inst in _v1v2("conway"):
        tx = inst.tx
        assert tx is not None
        cases = [(inst.utxo, "as-is")]
        first = sorted(set(tx.transaction_body.inputs))[0]
        cases.append(({k: v for k, v in inst.utxo.items() if k != first}, "missing-input"))
        refs = sorted(set(tx.transaction_body.reference_inputs or ()))
        if refs:
            cases.append(({k: v for k, v in inst.utxo.items() if k != refs[0]}, "missing-ref"))
        txs = {label: tx for _, label in cases}
        if inst.language == Language.PlutusV1:
            for label, donor in (
                ("inline-datum-output", _INLINE),
                ("ref-script-output", _REF_SCRIPT),
            ):
                txs[label] = _tx(inst, add={1: _outputs_plus(tx, donor("conway"))})
                cases.append((inst.utxo, label))
        for utxo, label in cases:
            tx = txs[label]
            got = conway.to_plutus_tx_info(Language.PlutusV1, _lti(inst, tx, utxo))
            want = _expected_conway_v1(tx, utxo)
            if want is None:
                assert type(got) is ledger_api_v1.TxInfo, (inst.key, label, got)
                passed[label] += 1
            else:
                assert got == want, (inst.key, label, got, want)
                kinds[_kind(got)] += 1
            n += 1
    assert n == 301, n
    assert kinds == {
        "TranslationLogicMissingInput": 115,
        "InlineDatumsNotSupported/TxOutFromInput": 65,
        "InlineDatumsNotSupported/TxOutFromOutput": 41,
    }, kinds
    # The 40 V1 instances translate as they are, and with a reference-script output
    # appended: Conway's V1 has no reference-script check (Babbage's has).
    assert passed == {"as-is": 40, "ref-script-output": 40}, passed


def test_conway_v1_accepts_a_reference_script_babbage_v1_does_not() -> None:
    """Conway's ``transTxOutV1`` has no reference-script check; Babbage's has (mutation check)."""
    # A UTxO output with a reference script and no inline datum, from the Conway V2 instances.
    out = next(
        o
        for i in _v1v2("conway")
        for o in i.utxo.values()
        if o.script is not None and o.datum is None and not _is_byron(o, "conway")
    )
    inst = next(i for i in _v1v2("conway") if i.language == Language.PlutusV1)
    first = sorted(set(inst.tx.transaction_body.inputs))[0]  # type: ignore[union-attr]
    utxo = {**inst.utxo, first: out}
    got = conway.to_plutus_tx_info(Language.PlutusV1, _lti(inst, inst.tx, utxo))  # type: ignore[arg-type]
    assert type(got) is ledger_api_v1.TxInfo, got
    with pytest.raises(alonzo.ContextFailure) as e:
        babbage.trans_tx_in_info_v1(babbage.BABBAGE_ERA, utxo, first)
    assert e.value.error == babbage.ReferenceScriptsNotSupported(TxOutFromInput(first))


BYRON_ADDR = bytes.fromhex(
    "82d818582883581cd6d95f9cc9044efb899f1e4fef51835b2c8ad05fca99c03621f639fea102451a4170cb17001ad53fee4c"
)


def _byron_tx_out(era: str) -> object:
    raw = b"\x82\x58" + bytes([len(BYRON_ADDR)]) + BYRON_ADDR + b"\x1a\x00\x0f\x42\x40"
    return decode_tx_out_bytes(raw, ERA_PROT_VER_HIGH[era])


@pytest.mark.parametrize("era", ["babbage", "conway"])
def test_byron_input_is_byron_tx_out_in_context(era: str) -> None:
    """A Byron address in a spent output is ``ByronTxOutInContext`` in V1 and V2."""
    inst = next(i for i in _v1v2(era) if i.tx is not None and i.language == Language.PlutusV1)
    tx = inst.tx
    first = sorted(set(tx.transaction_body.inputs))[0]  # type: ignore[union-attr]
    utxo = {**inst.utxo, first: _byron_tx_out(era)}
    src = TxOutFromInput(first)
    for lang in (Language.PlutusV1, Language.PlutusV2):
        got = _translate(inst, _lti(inst, tx, utxo), lang)  # type: ignore[arg-type]
        inner = babbage.ByronTxOutInContext(src)
        assert got == (conway.BabbageContextError(inner) if era == "conway" else inner), got


# --- the Conway-only fields (guardConwayFeaturesForPlutusV1V2) ---------------------------

VOTES = bytes.fromhex(
    "a1"  # {voter:
    "8200581c"
    + "11"
    * 28  # CommitteeVoter (KeyHashObj h)
    + "a1"  # {gov action id:
    "825820"
    + "22" * 32
    + "00"  # [txid, 0]
    + "8201f6"  # [VoteYes, null]}}
)
PROPOSALS = bytes.fromhex(
    "d9010281"  # #6.258([
    "84"  # [deposit, return address, action, anchor]
    "1a000f4240"
    "581de0" + "33" * 28 + "8106"  # InfoAction
    "82" + "6f" + b"https://x.test/".hex() + "5820" + "44" * 32
)


@pytest.mark.parametrize(
    ("add", "expect"),
    [
        ({22: b"\x05"}, ("TreasuryDonationFieldNotSupported", 5)),
        ({21: b"\x07"}, ("CurrentTreasuryFieldNotSupported", 7)),
        ({19: VOTES}, ("VotingProceduresFieldNotSupported", None)),
        ({20: PROPOSALS}, ("ProposalProceduresFieldNotSupported", None)),
        ({19: VOTES, 22: b"\x05"}, ("VotingProceduresFieldNotSupported", None)),
        ({20: PROPOSALS, 21: b"\x07"}, ("ProposalProceduresFieldNotSupported", None)),
        ({21: b"\x07", 22: b"\x05"}, ("TreasuryDonationFieldNotSupported", 5)),
        ({19: VOTES, 20: PROPOSALS}, ("VotingProceduresFieldNotSupported", None)),
    ],
    ids=[
        "donation",
        "treasury",
        "votes",
        "proposals",
        "votes-before-donation",
        "proposals-before-treasury",
        "donation-before-treasury",
        "votes-before-proposals",
    ],
)
@pytest.mark.parametrize("lang", [Language.PlutusV1, Language.PlutusV2])
def test_conway_features_refused_in_order(add: dict, expect: tuple, lang: Language) -> None:
    """``guardConwayFeaturesForPlutusV1V2`` (Conway/TxInfo.hs:375-404): votes, proposals,
    donation, treasury, first one wins, before anything else is translated.
    """
    inst = _v1v2("conway")[0]
    tx = _tx(inst, add=add)
    # A missing input would fail later: the guard must come first.
    utxo: dict[TxIn, object] = {}
    got = conway.to_plutus_tx_info(lang, _lti(inst, tx, utxo))
    name, payload = expect
    assert type(got).__name__ == name, got
    if payload is not None:
        assert got.coin == payload  # type: ignore[attr-defined]
    if name == "VotingProceduresFieldNotSupported":
        assert len(got.voting_procedures.procedures) == 1  # type: ignore[attr-defined]
    if name == "ProposalProceduresFieldNotSupported":
        assert len(got.proposal_procedures) == 1  # type: ignore[attr-defined]
    assert conway.guard_conway_features_for_plutus_v1v2(_lti(inst, tx, utxo)) == got


def test_conway_guard_passes_the_goldens() -> None:
    """No golden V1/V2 instance carries a Conway-only field."""
    for inst in _v1v2("conway"):
        assert conway.guard_conway_features_for_plutus_v1v2(ledger_tx_info(inst)) is None


# --- acceptance 3: plutus-ledger-api's fromData on vibe's contexts -----------------------


@cache
def _context_cases() -> dict[str, dict[str, str]]:
    return scv.cases()


def _vibe_from_data(type_name: str, data: bytes) -> object | None:
    ns_name, cls_name = type_name.split(".")
    ns = ledger_api_v1 if ns_name == "V1" else ledger_api_v2
    return getattr(ns, cls_name).from_data(decode_data(data))


def _verdict(parsed: object | None) -> dict[str, object]:
    if parsed is None:
        return {"ok": True, "parsed": False}
    data = encode_data(parsed.to_data())  # type: ignore[attr-defined]
    return {"ok": True, "parsed": True, "data_sha256": hashlib.sha256(data).hexdigest()}


def test_script_context_cases_are_current() -> None:
    """The frozen ``fromData`` cases are the ones vibe builds now (174 contexts, 11 cases each).

    84 contexts at the e3 freeze; the 90 Babbage contexts with genesis-delegation or MIR
    certificates were added from the e4 image after the M7.1.4e repin (the 924 earlier
    answers are unchanged).
    """
    cases = _context_cases()
    recorded = _context_golden()["cases"]
    assert set(cases) == set(recorded)
    assert len(cases) == 174 * 11
    for name, case in cases.items():
        assert recorded[name]["request_sha256"] == scv.request_sha256(case), name


def test_script_context_from_data_matches_haskell() -> None:
    """The facade's ``from_data`` gives Haskell's ``fromBuiltinData`` verdict on every case."""
    verdicts: Counter = Counter()
    for name, case in _context_cases().items():
        want = _context_golden()["cases"][name]["answer"]
        got = _verdict(_vibe_from_data(case["type"], bytes.fromhex(case["data"])))
        assert got == want, name
        verdicts[(name.rsplit("/", 1)[1], want["parsed"])] += 1
    # vibe's own contexts parse, as their own type only.
    assert verdicts[("ctx", True)] == 174 and verdicts[("ctx-as-other", False)] == 174
    assert verdicts[("info", True)] == 174 and verdicts[("info-as-other", False)] == 174


def test_script_context_round_trips() -> None:
    """``fromData`` of vibe's context re-encodes to the same bytes (Haskell's ``data_sha256``)."""
    for name, case in _context_cases().items():
        if not name.endswith("/ctx"):
            continue
        digest = hashlib.sha256(bytes.fromhex(case["data"])).hexdigest()
        assert _context_golden()["cases"][name]["answer"]["data_sha256"] == digest, name


@pytest.mark.oracle
def test_script_context_from_data_live(oracle: SubprocessLedgerOracle) -> None:
    """The live oracle gives the frozen verdicts."""
    for name, case in _context_cases().items():
        live = oracle.plutus_ledger_api_from_data(case["type"], bytes.fromhex(case["data"]))
        assert scv._digest(live) == _context_golden()["cases"][name]["answer"], name


def test_context_error_live(tmp_path: Path) -> None:
    """Haskell's own ``ContextError`` for Conway's V1 reference inputs and inline datums.

    Frozen ``applyTx`` answers of the pinned 11.2.4 ledger (:mod:`.context_error_cases`):
    a plain reference input and one holding a reference script pass (Conway's
    ``transTxOutV1``, Conway/TxInfo.hs:327-341, has no ``ReferenceScriptsNotSupported``),
    an inline datum in a reference input or in an output is ``BabbageContextError
    (InlineDatumsNotSupported (TxOutFromInput _ | TxOutFromOutput _))``.
    """
    assert CE.check_module("v1v2", tmp_path) == [
        "v1_mint_with_inline_datum_output",
        "v1_mint_with_inline_datum_reference_input",
        "v1_mint_with_plain_reference_input",
        "v1_mint_with_reference_script_reference_input",
    ]


@pytest.mark.oracle
def test_context_error_oracle_answers_as_frozen(tmp_path: Path) -> None:
    """The live oracle gives the frozen ``applyTx`` answers (re-asked when the image is here)."""
    try:
        _, rows, digests = CE.ask(tmp_path)
    except LookupError as e:
        pytest.skip(str(e))
    assert digests == CE.frozen_meta()["snapshots"]
    frozen = CE.frozen()
    for name, case in CE.CASES.items():
        if case.module == "v1v2":
            assert rows[name] == frozen[name], name
