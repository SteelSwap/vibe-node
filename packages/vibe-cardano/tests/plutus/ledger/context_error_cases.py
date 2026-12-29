"""Haskell's own ``ContextError``, through ``applyTx`` on a derived snapshot (no test here).

Modules 5.9a and 5.9b check the ``ContextError`` cases of ``toPlutusTxInfo`` against the
Haskell source. This module gets Haskell's own answer for some of them, by the route
module 5.10 takes for its ``BadTranslation`` cases (:mod:`.phase2_fixture`): each
transaction is valid apart from its script context, and the pinned 11.2.4 ledger
oracle runs the mempool's ``applyTx`` on it, on a snapshot derived from the devnet's.
UTXOS (Babbage/Rules/Utxos.hs:130-160) runs ``collectPlutusScriptsWithContext`` only
when nothing earlier failed, so a rejection is ``CollectErrors [BadTranslation e]``
alone, and ``e`` is Haskell's ``ConwayContextError``.

Decided by the coordinator on 2026-12-27 (VNODE-555, VNODE-564): this route, not a new
``plutus.tx_info`` oracle operation.

The answers are frozen in :data:`VECTORS` (``cases.jsonl`` and ``meta.json``, which names
the pinned image) by::

    cd packages/vibe-cardano && uv run python -m tests.plutus.ledger.context_error_cases freeze

and the tests (``test_context_error_live`` of ``test_txinfo_v1v2.py`` and
``test_txinfo_v3.py``) check that vibe's translation gives the same verdict and the
same error, constructor and payload, decoded from Haskell's bytes (vibe's own
``ContextError`` encoder is held for M7.8.10). The derived snapshots and the
transactions are rebuilt and compared byte for byte with the frozen ones first, so a
change to :mod:`.phase2_cases` cannot leave a stale answer behind.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import cbor2

from vibe.cardano.core_types import TxIn
from vibe.cardano.ledger.core.plutus.evaluate import BadTranslation, CollectErrors, Passes
from vibe.cardano.ledger.core.plutus.tx_info import TxOutFromInput, TxOutFromOutput
from vibe.cardano.ledger.eras.alonzo.plutus.collect import (
    collect_plutus_scripts_with_context,
    eval_plutus_scripts,
)
from vibe.cardano.ledger.eras.babbage import tx_info as babbage
from vibe.cardano.ledger.eras.conway import tx_info as conway

from . import phase2_cases as C
from . import phase2_fixture as F
from .phase2_cases import DATUM, MINT_ALWAYS, SPEND_SCRIPT, V1, Use

VECTORS = F.ROOT / "tests/conformance/vectors/ledger/context_error"
VECTORS_REL = "tests/conformance/vectors/ledger/context_error/cases.jsonl"


@dataclass(frozen=True)
class Case:
    variant: str
    build: Callable[[F.Snapshot], bytes]
    #: Haskell's verdict, written down so that an agreeing but wrong pair still fails.
    accepted: bool
    #: The module whose ``test_context_error_live`` checks the case.
    module: str


def _v1_mint(**kw: object) -> Callable[[F.Snapshot], bytes]:
    return lambda snap: C.tx(snap, [Use(MINT_ALWAYS[V1])], **kw)  # type: ignore[arg-type]


def _spend_also_referenced(name: str) -> Callable[[F.Snapshot], bytes]:
    return lambda snap: C.tx(snap, [Use(SPEND_SCRIPT[name], spend=name, also_referenced=True)])


CASES: dict[str, Case] = {
    # Conway's V1 toPlutusTxInfo (Conway/TxInfo.hs:420-454) runs transTxInInfoV1
    # (:344-357, transTxOutV1 :327-341) on the reference inputs and drops the result:
    # a plain reference input passes, and so does one holding a reference script
    # (Conway's transTxOutV1 has no ReferenceScriptsNotSupported, Babbage's :112-128
    # does); one holding an inline datum is BabbageContextError (InlineDatumsNotSupported
    # (TxOutFromInput _)). The card's single V1 case is split in two (coordinator,
    # 2026-12-27).
    "v1_mint_with_plain_reference_input": Case(
        "pv10", _v1_mint(extra_reference_inputs=[C.COLL_IN]), True, "v1v2"
    ),
    "v1_mint_with_reference_script_reference_input": Case(
        "pv10",
        _v1_mint(extra_reference_inputs=[C.REF_IN[C.ALWAYS[C.V2].hash]]),
        True,
        "v1v2",
    ),
    "v1_mint_with_inline_datum_reference_input": Case(
        "pv10", _v1_mint(extra_reference_inputs=[C.SPEND_IN["v3"]]), False, "v1v2"
    ),
    # The transaction's own output with an inline datum: TxOutFromOutput.
    "v1_mint_with_inline_datum_output": Case(
        "pv10",
        _v1_mint(
            extra_outputs=[(F.tx_out(F.KEY.address, 2 * F.ADA, inline_datum=DATUM), 2 * F.ADA)]
        ),
        False,
        "v1v2",
    ),
    # PV 11 (Conway/TxInfo.hs:512, :825-836): V3 refuses a reference input that is also
    # spent; V2 has no such check, and UTXO's own rule stops at PV 10
    # (Babbage/Rules/Utxo.hs:222-228).
    "v3_spend_input_also_referenced_pv11": Case("pv11", _spend_also_referenced("v3"), False, "v3"),
    "v2_spend_input_also_referenced_pv11": Case("pv11", _spend_also_referenced("v2"), True, "v3"),
}


# --- the derived snapshots -------------------------------------------------------------


def snapshot(base: Path, variant: str) -> F.Snapshot:
    pv, cms = C.VARIANTS[variant]
    return F.write_snapshot(
        base / variant,
        C.outputs(),
        protocol_version=pv,
        cost_models=None if cms is None else cms(),
    )


def snapshot_digests(snap: F.Snapshot) -> dict[str, str]:
    return {
        name: hashlib.sha256(snap.path.joinpath(name).read_bytes()).hexdigest()
        for name in ("state", "tables", "meta")
    }


# --- vibe's side -----------------------------------------------------------------------


@dataclass
class Vibe:
    accepted: bool
    #: ``BadTranslation``'s ``ContextError``, or ``None``.
    context_error: object | None
    result: object


def vibe(snap: F.Snapshot, tx: bytes) -> Vibe:
    """Vibe's collect and evaluate (UTXOS's phase 2) on ``tx``."""
    collected = collect_plutus_scripts_with_context(
        C.epoch_info(), C.SYSTEM_START, snap.pparams, F.conway_tx(tx), snap.state_utxo
    )
    if isinstance(collected, CollectErrors):
        (err,) = collected.errors
        assert isinstance(err, BadTranslation), collected
        return Vibe(False, err.error, collected)
    result = eval_plutus_scripts(collected)
    return Vibe(isinstance(result, Passes) == cbor2.loads(tx)[2], None, result)


def _txin(t: TxIn) -> list[object]:
    return [bytes(t.transaction_id), int(t.index)]


def _source(s: object) -> list[object]:
    """``TxOutSource`` (Plutus/TxInfo.hs:98-102): tag 0 ``TxOutFromInput``, 1 ``TxOutFromOutput``."""
    if isinstance(s, TxOutFromInput):
        return [0, _txin(s.tx_in)]
    assert isinstance(s, TxOutFromOutput), s
    return [1, s.tx_ix]


def expected_cbor(err: object) -> list[object]:
    """Vibe's ``ConwayContextError`` as the CBOR structure Haskell's ``EncCBOR`` writes.

    Only the constructors these cases reach; vibe's own byte encoder is held for M7.8.10.
    """
    tag = conway.CONWAY_CONTEXT_ERROR_TAGS[type(err)]
    if isinstance(err, conway.BabbageContextError):
        inner = err.error
        assert isinstance(inner, babbage.InlineDatumsNotSupported), inner
        return [tag, [babbage.BABBAGE_CONTEXT_ERROR_TAGS[type(inner)], _source(inner.source)]]
    assert isinstance(err, conway.ReferenceInputsNotDisjointFromInputs), err
    return [tag, [_txin(t) for t in err.common]]


# --- Haskell's side --------------------------------------------------------------------


def utxos_failure(err_cbor: bytes) -> list:
    """The one ``UtxosFailure`` of the hard-fork ``ApplyTxErr``; anything else fails.

    ``[6 (Conway), [ConwayUtxowFailure 1 [UtxoFailure 0 [UtxosFailure 0 x]]]]``.
    """
    era, failures = cbor2.loads(err_cbor)[0]
    assert era == 6, era
    assert len(failures) == 1, failures
    ((tag1, (tag2, (tag3, utxos))),) = failures
    assert (tag1, tag2, tag3) == (1, 0, 0), failures
    return utxos


def haskell_context_error(err_cbor: bytes) -> list:
    """``CollectErrors [BadTranslation e]`` alone: ``e`` decoded, as CBOR structure."""
    utxos = utxos_failure(err_cbor)
    assert utxos[0] == 1, utxos  # CollectErrors
    assert len(utxos[1]) == 1, utxos
    ((ctag, ctx_err),) = utxos[1]
    assert ctag == 3, utxos  # BadTranslation
    return _lists(ctx_err)


def _lists(x: object) -> object:
    if isinstance(x, (list, tuple)):
        return [_lists(y) for y in x]
    if isinstance(x, cbor2.CBORTag) and x.tag == 258:
        return [_lists(y) for y in x.value]
    return x


def frozen() -> dict[str, dict]:
    rows = [json.loads(x) for x in (VECTORS / "cases.jsonl").read_text().splitlines()]
    return {r["case"]: r for r in rows}


def frozen_meta() -> dict:
    return json.loads((VECTORS / "meta.json").read_text())


def check_case(name: str, row: dict, snap: F.Snapshot) -> None:
    """Vibe against one frozen (or live) Haskell answer."""
    case = CASES[name]
    tx = bytes.fromhex(row["tx"])
    assert row["accepted"] is case.accepted, (name, row.get("era_err_text"))
    got = vibe(snap, tx)
    assert got.accepted is row["accepted"], (name, got.accepted, got.context_error)
    if row["accepted"]:
        n_redeemers = len(cbor2.loads(tx)[1].get(5, {}))
        assert len(got.result.pwcs) == n_redeemers, name  # type: ignore[union-attr]
        return
    assert got.context_error is not None, name
    assert expected_cbor(got.context_error) == haskell_context_error(
        bytes.fromhex(row["err_cbor"])
    ), name


def check_module(module: str, base: Path) -> list[str]:
    """Rebuild every frozen case of ``module`` and compare vibe with Haskell's answer."""
    meta = frozen_meta()
    rows = frozen()
    names = sorted(n for n, c in CASES.items() if c.module == module)
    assert names and set(names) <= set(rows), (names, sorted(rows))
    snaps: dict[str, F.Snapshot] = {}
    for name in names:
        variant = CASES[name].variant
        if variant not in snaps:
            snaps[variant] = snapshot(base, variant)
            assert snapshot_digests(snaps[variant]) == meta["snapshots"][variant], variant
        row = rows[name]
        assert row["variant"] == variant, name
        assert CASES[name].build(snaps[variant]).hex() == row["tx"], f"{name}: re-freeze"
        check_case(name, row, snaps[variant])
    return names


# --- the oracle ------------------------------------------------------------------------


def ask(base: Path) -> tuple[str, dict[str, dict], dict[str, dict[str, str]]]:
    """Every case's answer from the pinned ledger oracle: ``(image id, rows, snapshot digests)``."""
    from vibe.tools.oracle.ledger import (
        DEFAULT_IMAGE,
        SubprocessLedgerOracle,
        image_available,
        image_id,
        is_pinned,
    )

    if not image_available(DEFAULT_IMAGE):
        raise LookupError(f"ledger oracle image {DEFAULT_IMAGE} is not built")
    iid = image_id(DEFAULT_IMAGE)
    if not is_pinned(iid):
        raise LookupError(f"{DEFAULT_IMAGE} is not a pinned build")
    rows: dict[str, dict] = {}
    digests: dict[str, dict[str, str]] = {}
    with SubprocessLedgerOracle(mounts=[str(base), str(F.DEVNET.resolve())]) as o:
        if "apply_tx" not in o.version().get("ops", ()):  # type: ignore[operator]
            raise LookupError(f"{DEFAULT_IMAGE} predates apply_tx (m7.0.10)")
        states: dict[str, str] = {}
        snaps: dict[str, F.Snapshot] = {}
        for name, case in CASES.items():
            v = case.variant
            if v not in snaps:
                snaps[v] = snapshot(base, v)
                digests[v] = snapshot_digests(snaps[v])
                loaded = o.load_snapshot(str(snaps[v].path), str(F.CONFIG.resolve()))
                states[v] = o.tick(loaded)
            tx = case.build(snaps[v])
            a = o.apply_tx_detailed(states[v], tx)
            rows[name] = {
                "case": name,
                "variant": v,
                "tx": tx.hex(),
                "accepted": a.accepted,
                "stage": a.stage,
                "era_err_text": a.era_err_text,
                "err_cbor": None if a.err_cbor is None else a.err_cbor.hex(),
            }
    return str(iid), rows, digests


def freeze(base: Path, out: Path = VECTORS) -> dict:
    """Ask the oracle, check vibe agrees on every case, and write the vectors."""
    iid, rows, digests = ask(base)
    snaps = {v: snapshot(base / "check", v) for v in digests}
    for name, row in rows.items():
        check_case(name, row, snaps[row["variant"]])
    out.mkdir(parents=True, exist_ok=True)
    lines = "".join(json.dumps(rows[n], sort_keys=True) + "\n" for n in CASES)
    (out / "cases.jsonl").write_text(lines)
    meta = {
        "what": "Haskell's ConwayContextError for 5.9a/5.9b's cases, through applyTx on a "
        "snapshot derived from the committed devnet one (VNODE-555, VNODE-564)",
        "oracle": {"image_id": iid, "target": "cardano-node 11.2.4", "op": "apply_tx"},
        "fixture": "tests/conformance/vectors/ledger/devnet-conway",
        "builder": "packages/vibe-cardano/tests/plutus/ledger/context_error_cases.py",
        "regenerate": "cd packages/vibe-cardano && uv run python -m "
        "tests.plutus.ledger.context_error_cases freeze",
        "snapshots": digests,
        "outcomes": {n: rows[n]["accepted"] for n in CASES},
        "sha256": {"cases.jsonl": hashlib.sha256(lines.encode()).hexdigest()},
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    return meta


def main(argv: list[str] | None = None) -> int:
    import tempfile

    args = sys.argv[1:] if argv is None else argv
    if args[:1] != ["freeze"]:
        print("usage: python -m tests.plutus.ledger.context_error_cases freeze")
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        meta = freeze(Path(tmp))
    print(f"froze {VECTORS.relative_to(F.ROOT)}: {meta['outcomes']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
