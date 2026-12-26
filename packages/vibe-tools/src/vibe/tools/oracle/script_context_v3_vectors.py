"""Freeze Haskell's ``fromData`` verdicts on the V3 ScriptContexts vibe builds (m7.5.9b).

For every PlutusV3 ``TranslationInstance`` of cardano-ledger's Conway golden
(``vendor/cardano-ledger/eras/conway/impl/golden/translations.cbor``, 26 of 100),
vibe builds the single ``ScriptContext`` argument a V3 script receives
(``toPlutusV3Args``, Conway/TxInfo.hs:742-767): the instance's ``TxInfo``, a
redeemer and the ``ScriptInfo`` of a purpose. One context per purpose kind the
transaction has an item for (spending, minting, certifying, rewarding, voting,
proposing: the first item, ``redeemerPointerInverse`` at index 0), so every
``ScriptInfo`` constructor is asked. Each spending context, and mutations of it,
go to the pinned 11.2.4 ledger oracle's ``plutus.ledger_api_from_data``
(``fromBuiltinData``, plutus-ledger-api 1.71.0.0) at ``V3.ScriptContext``:

* ``ctx-as-v2``: the V3 context as a ``V2.ScriptContext`` (two fields, a V2
  ``TxInfo``: not one);
* ``ctx-index-1``, ``ctx-no-redeemer``: constructor 1; the V1/V2 two-field shape;
* ``info-extra-field``, ``info-short``: a ``TxInfo`` with 17 or 15 fields;
* ``txid-wrapped``: ``txInfoId`` as V1's ``Constr 0 [B id]``;
* ``fee-as-value``: the fee as a V1/V2 ``Value`` (PLU-11);
* ``script-info-as-purpose``: ``ScriptPurpose``'s ``Spending ref`` where
  ``SpendingScript ref datum`` belongs (PLU-11);
* ``script-info-index-6``: a ``ScriptInfo`` constructor out of range;
* ``mint-with-zero-ada``, ``donation-just-zero``: shapes the ledger never builds
  but plutus-ledger-api accepts (``MintValue`` and ``Maybe Lovelace`` have no check).

The answers (``{ok, parsed, data_sha256}``) are written with the oracle's image id;
``packages/vibe-cardano/tests/plutus/ledger/test_txinfo_v3.py`` rebuilds every case
and checks the recorded request hash.

Usage (needs the pinned image)::

    python -m vibe.tools.oracle.script_context_v3_vectors          # write the vectors
    python -m vibe.tools.oracle.script_context_v3_vectors --check  # compare with the oracle
"""

from __future__ import annotations

import argparse
import json
from collections import Counter

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable
from vibe.tools.oracle.script_context_vectors import (
    REPO,
    TESTS,
    _digest,
    _reader,
    _set,
    _with,
    request_sha256,
)

GOLDEN = TESTS / "golden" / "script_context_v3_from_data.golden.json"

#: The V3 ``TxInfo`` field positions (PlutusLedgerApi/V3/Contexts.hs:497-523).
FEE, MINT, TX_ID, DONATION = 3, 4, 11, 15


def script_contexts(inst: object, ledger_tx_info: object) -> dict[str, object]:
    """The V3 ``ScriptContext`` of each purpose kind the instance has an item for."""
    from vibe.cardano.core_types import PlutusInteger
    from vibe.cardano.ledger.core.plutus.language import Language
    from vibe.cardano.ledger.eras.alonzo.plutus import tx_info as alonzo
    from vibe.cardano.ledger.eras.alonzo.plutus.context import PlutusPurpose, PurposeTag
    from vibe.cardano.ledger.eras.conway import tx_info as conway
    from vibe.cardano.ledger.eras.conway.tx_info_v1v2 import CONWAY_ERA

    lti = ledger_tx_info(inst)  # type: ignore[operator]
    info = conway.to_plutus_tx_info(Language.PlutusV3, lti)
    tx = inst.tx  # type: ignore[attr-defined]
    body = tx.transaction_body
    rdmrs = alonzo.rdmrs_tx_wits(tx, CONWAY_ERA)
    redeemer = rdmrs[0][1][0] if rdmrs else PlutusInteger(0)
    out: dict[str, object] = {}
    for tag in PurposeTag:
        item = alonzo.redeemer_pointer_inverse(body, CONWAY_ERA, PlutusPurpose(tag, 0))
        if item is None:
            continue
        args = conway.to_plutus_args(Language.PlutusV3, lti, info, item, redeemer)
        out[tag.name.lower()] = args.script_context  # type: ignore[union-attr]
    return out


def mutations(ctx: object) -> dict[str, tuple[str, object]]:
    """Named ``(type, Data)`` cases around one spending ``ScriptContext``'s ``Data``."""
    from vibe.cardano.core_types import PlutusByteString, PlutusConstr, PlutusInteger, PlutusMap

    d = ctx.to_data()  # type: ignore[attr-defined]
    info, redeemer, script_info = d.fields
    fee = info.fields[FEE]
    ada = PlutusMap(((PlutusByteString(b""), PlutusMap(((PlutusByteString(b""), fee),))),))
    mint = info.fields[MINT]
    with_ada = PlutusMap(
        ((PlutusByteString(b""), PlutusMap(((PlutusByteString(b""), PlutusInteger(0)),))),)
        + tuple(mint.items())
    )
    as_purpose = PlutusConstr(1, [script_info.fields[0]])
    return {
        "ctx-as-v2": ("V2.ScriptContext", d),
        "ctx-index-1": ("V3.ScriptContext", PlutusConstr(1, list(d.fields))),
        "ctx-no-redeemer": ("V3.ScriptContext", _with(d, [info, script_info])),
        "info-extra-field": (
            "V3.ScriptContext",
            _set(d, 0, _with(info, [*info.fields, PlutusInteger(7)])),
        ),
        "info-short": ("V3.ScriptContext", _set(d, 0, _with(info, info.fields[:-1]))),
        "txid-wrapped": (
            "V3.ScriptContext",
            _set(d, 0, _set(info, TX_ID, PlutusConstr(0, [info.fields[TX_ID]]))),
        ),
        "fee-as-value": ("V3.ScriptContext", _set(d, 0, _set(info, FEE, ada))),
        "script-info-as-purpose": ("V3.ScriptContext", _set(d, 2, as_purpose)),
        "script-info-index-6": (
            "V3.ScriptContext",
            _set(d, 2, PlutusConstr(6, list(script_info.fields))),
        ),
        "mint-with-zero-ada": ("V3.ScriptContext", _set(d, 0, _set(info, MINT, with_ada))),
        "donation-just-zero": (
            "V3.ScriptContext",
            _set(d, 0, _set(info, DONATION, PlutusConstr(0, [PlutusInteger(0)]))),
        ),
    }


def cases() -> dict[str, dict[str, str]]:
    """Every case: ``{"conway/<index>/<purpose or mutation>": {"type": T, "data": hex}}``."""
    from vibe.cardano.core_types import encode_data

    reader = _reader()
    out: dict[str, dict[str, str]] = {}
    for inst in reader.read_golden("conway"):
        if int(inst.language) != 2:
            continue
        ctxs = script_contexts(inst, reader.ledger_tx_info)
        named = {k: ("V3.ScriptContext", c.to_data()) for k, c in ctxs.items()}  # type: ignore[attr-defined]
        named.update(mutations(ctxs["spending"]))
        for name, (type_name, d) in named.items():
            out[f"{inst.key}/{name}"] = {"type": type_name, "data": encode_data(d).hex()}
    return out


def verdicts(answers: dict[str, dict[str, object]]) -> dict[str, int]:
    """``"<suffix>:<parsed>"`` counts: the shape of the frozen answers."""
    c = Counter(f"{n.rsplit('/', 1)[1]}:{a['answer']['parsed']}" for n, a in answers.items())  # type: ignore[index]
    return dict(sorted(c.items()))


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
            "regenerate": "python -m vibe.tools.oracle.script_context_v3_vectors",
            "verdicts": verdicts(answers),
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
