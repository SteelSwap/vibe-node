"""Freeze Haskell's ``fromData`` verdicts on the V1/V2 ScriptContexts vibe builds (m7.5.9a).

For every PlutusV1/V2 ``TranslationInstance`` of cardano-ledger's Conway golden
(``vendor/cardano-ledger/eras/conway/impl/golden/translations.cbor``) and every
Babbage one the facade decodes, vibe builds the ``ScriptContext`` a script would
receive: the instance's ``TxInfo`` (``toPlutusTxInfo``) with the instance's purpose
(``redeemerPointerInverse``) translated (``toPlutusScriptPurpose``).
Each one, and mutations of it, are given to the pinned 11.2.4 ledger oracle's
``plutus.ledger_api_from_data`` (``fromBuiltinData``, plutus-ledger-api 1.71.0.0):

The purpose is the first redeemer's that points at an item (the instance's own
``tiPlutusPurpose`` is arbitrary: ``toPlutusTxInfoForPurpose`` ignores it), else the
first input's spending purpose. The cases:

* the context as its own type and as the other language's (a V2 context is no V1
  ``ScriptContext``: ``txInfoReferenceInputs`` shifts every field);
* the ``TxInfo`` alone;
* a ``ScriptContext`` with constructor 1, a ``TxInfo`` with a field more or a
  field less, a ``txInfoId`` as bare bytes, the fee as an integer, the purpose's
  constructor out of range, the mint with its zero-ADA entry removed (still a
  ``Value``: plutus-ledger-api does not check it).

The answers (``{ok, parsed, data_sha256}``: the SHA-256 of ``serialise (toData x)``
of the parsed value) are written with the oracle's image id; the
test (``packages/vibe-cardano/tests/plutus/ledger/test_txinfo_v1v2.py``) rebuilds
every case and checks the recorded request hash, so a change to vibe's translation
or to a mutation shows as a stale vector.

Usage (needs the pinned image)::

    python -m vibe.tools.oracle.script_context_vectors          # write the vectors
    python -m vibe.tools.oracle.script_context_vectors --check  # compare with the oracle
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
TESTS = REPO / "packages/vibe-cardano/tests/plutus/ledger"
GOLDEN = TESTS / "golden" / "script_context_from_data.golden.json"


def _reader() -> ModuleType:
    """The test package's ``translation_instance`` reader, loaded from its file."""
    spec = importlib.util.spec_from_file_location(
        "vibe_txinfo_translation_instance", TESTS / "translation_instance.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def script_context(inst: object, ledger_tx_info: Callable[[object], object]) -> object:
    """The vibe ``ScriptContext`` of an instance, or ``None`` when it cannot be built."""
    from vibe.cardano.core_types import ledger_api_v1, ledger_api_v2
    from vibe.cardano.ledger.eras.alonzo.plutus import tx_info as alonzo
    from vibe.cardano.ledger.eras.alonzo.plutus.context import (
        ContextFailure,
        PlutusPurpose,
        PurposeTag,
    )
    from vibe.cardano.ledger.eras.babbage import tx_info as babbage
    from vibe.cardano.ledger.eras.conway import tx_info as conway
    from vibe.cardano.ledger.eras.conway.tx_info_v1v2 import CONWAY_ERA

    lti = ledger_tx_info(inst)
    lang = int(inst.language)  # type: ignore[attr-defined]
    if inst.era == "conway":  # type: ignore[attr-defined]
        era = CONWAY_ERA
        info = conway.to_plutus_tx_info(inst.language, lti)  # type: ignore[attr-defined]
    else:
        era = babbage.BABBAGE_ERA
        info = (babbage.babbage_tx_info_v1 if lang == 0 else babbage.babbage_tx_info_v2)(lti)
    if not hasattr(info, "to_data"):
        return None
    tx = inst.tx  # type: ignore[attr-defined]
    body = tx.transaction_body

    def translate(item: object) -> object:
        try:
            if inst.era == "conway":  # type: ignore[attr-defined]
                return conway.to_plutus_script_purpose(inst.language, lti, item)  # type: ignore[attr-defined]
            return babbage.babbage_purpose(item)
        except ContextFailure as e:
            return e.error

    # The generator's ``tiPlutusPurpose`` is arbitrary (it is not used by
    # ``toPlutusTxInfoForPurpose``); take the first redeemer that points at an item
    # and translates, else the first input as a spending purpose.
    for ptr, _ in alonzo.rdmrs_tx_wits(tx, era):
        item = alonzo.redeemer_pointer_inverse(body, era, ptr)
        if item is not None:
            sp = translate(item)
            if hasattr(sp, "to_data"):
                break
    else:
        first = alonzo.inputs_tx_body(body)[0]
        sp = translate(PlutusPurpose(PurposeTag.SPENDING, 0, first))
    ns = ledger_api_v1 if lang == 0 else ledger_api_v2
    return ns.ScriptContext(info, sp)


def _with(c: object, fields: list) -> object:
    from vibe.cardano.core_types import PlutusConstr

    return PlutusConstr(c.constructor, list(fields))  # type: ignore[attr-defined]


def _set(c: object, i: int, v: object) -> object:
    fs = list(c.fields)  # type: ignore[attr-defined]
    fs[i] = v
    return _with(c, fs)


def mutations(ctx: object, lang: int) -> dict[str, tuple[str, object]]:
    """Named ``(type, Data)`` cases around one ``ScriptContext``'s ``Data``.

    The ``TxInfo`` field positions are V1's (``fee`` 2, ``mint`` 3, ``id`` 9) or V2's
    (``fee`` 3, ``mint`` 4, ``id`` 11) (PlutusLedgerApi.V1/V2.Contexts).
    """
    from vibe.cardano.core_types import PlutusConstr, PlutusInteger, PlutusMap

    own = "V1" if lang == 0 else "V2"
    other = "V2" if lang == 0 else "V1"
    d = ctx.to_data()  # type: ignore[attr-defined]
    info, purpose = d.fields
    fee, mint, tx_id = (2, 3, 9) if lang == 0 else (3, 4, 11)
    m = info.fields[mint]
    entries = list(m.items()) if isinstance(m, PlutusMap) else []
    no_ada = PlutusMap(tuple((k, v) for k, v in entries if k.value != b""))
    return {
        "ctx": (f"{own}.ScriptContext", d),
        "ctx-as-other": (f"{other}.ScriptContext", d),
        "info": (f"{own}.TxInfo", info),
        "info-as-other": (f"{other}.TxInfo", info),
        "ctx-index-1": (f"{own}.ScriptContext", PlutusConstr(1, list(d.fields))),
        "info-extra-field": (
            f"{own}.ScriptContext",
            _set(d, 0, _with(info, [*info.fields, PlutusInteger(7)])),
        ),
        "info-short": (f"{own}.ScriptContext", _set(d, 0, _with(info, info.fields[:-1]))),
        "txid-bare": (
            f"{own}.ScriptContext",
            _set(d, 0, _set(info, tx_id, info.fields[tx_id].fields[0])),
        ),
        "fee-as-integer": (f"{own}.ScriptContext", _set(d, 0, _set(info, fee, PlutusInteger(1)))),
        "purpose-index-4": (f"{own}.ScriptContext", _set(d, 1, PlutusConstr(4, purpose.fields))),
        "mint-without-zero-ada": (f"{own}.ScriptContext", _set(d, 0, _set(info, mint, no_ada))),
    }


def cases() -> dict[str, dict[str, str]]:
    """Every case: ``{"<era>/<index>/<mutation>": {"type": T, "data": hex}}``."""
    from vibe.cardano.core_types import encode_data

    reader = _reader()
    out: dict[str, dict[str, str]] = {}
    for era in ("babbage", "conway"):
        for inst in reader.read_golden(era):
            if int(inst.language) > 1 or inst.tx is None:
                continue
            ctx = script_context(inst, reader.ledger_tx_info)
            if ctx is None:
                continue
            for name, (type_name, d) in mutations(ctx, int(inst.language)).items():
                out[f"{inst.key}/{name}"] = {"type": type_name, "data": encode_data(d).hex()}
    return out


def request_sha256(case: dict[str, str]) -> str:
    """The SHA-256 of a case, as the golden stores it."""
    return hashlib.sha256(json.dumps(case, sort_keys=True).encode()).hexdigest()


def _digest(answer: dict[str, object]) -> dict[str, object]:
    """The answer with ``data`` (``serialise (toData x)``, up to tens of kB) as its SHA-256.

    The request ``id`` the oracle echoes is dropped.
    """
    out = {k: v for k, v in answer.items() if k not in ("data", "id")}
    if "data" in answer:
        out["data_sha256"] = hashlib.sha256(bytes.fromhex(str(answer["data"]))).hexdigest()
    return out


def run(oracle: SubprocessLedgerOracle) -> dict[str, dict[str, object]]:
    """Ask the oracle about every case."""
    return {
        name: {
            "request_sha256": request_sha256(case),
            "answer": _digest(
                oracle.plutus_ledger_api_from_data(case["type"], bytes.fromhex(case["data"]))
            ),
        }
        for name, case in cases().items()
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="compare with the committed vectors")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    args = p.parse_args(argv)
    with SubprocessLedgerOracle(image=args.image) as oracle:
        answers = run(oracle)
        golden = {
            "oracle": {"image_id": oracle.image_id, "target": oracle.version().get("target")},
            "regenerate": "python -m vibe.tools.oracle.script_context_vectors",
            "cases": answers,
        }
    text = json.dumps(golden, indent=0, sort_keys=True) + "\n"
    if args.check:
        same = GOLDEN.read_text() == text
        print("vectors match the oracle" if same else "vectors differ from the oracle")
        return 0 if same else 1
    require_freezable(golden["oracle"]["image_id"])
    GOLDEN.parent.mkdir(parents=True, exist_ok=True)
    GOLDEN.write_text(text)
    print(f"{len(answers)} cases written to {GOLDEN.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
