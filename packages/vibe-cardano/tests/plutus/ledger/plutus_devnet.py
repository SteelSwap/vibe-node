"""The live Plutus battery on the devnet (module 5.10, VNODE-571): its input and vibe's side.

The derived-snapshot battery (:mod:`.test_phase2_haskell`) sends phase-2
transactions to the 11.2.4 ledger oracle's ``applyTx``. This module is the same
check against the devnet's two Haskell nodes themselves: the stdlib runner
``infra/devnet/scripts/plutus_battery.py`` (run by ``plutus_battery.sh`` through
``devnet-run``) builds each transaction with ``cardano-cli conway transaction
build-raw``/``sign`` on real UTxO, sends it to ``haskell-node-1`` as a raw N2C
``MsgSubmitTx`` and records the node's answer. vibe-node takes no part; the nodes
are the oracle.

Two halves live here:

* :func:`battery_input`, the runner's committed input
  (``infra/devnet/scripts/plutus_battery_cases.json``): the scripts, exported from
  :mod:`.phase2_cases` (plus the deep ``NamedDeBruijn`` failures below) as flat
  bytes, and one row per transaction. Regenerate it with
  ``cd packages/vibe-cardano && uv run python -m tests.plutus.ledger.plutus_devnet``;
  ``test_plutus_devnet_haskell.py`` checks the committed file is this output.
* :func:`vibe_answer`, vibe's answer for a frozen transaction: UTXOW's
  ``MalformedScriptWitnesses`` scripts (``is_valid_plutus``), then phase 2
  (``collect_plutus_scripts_with_context``, ``eval_plutus_scripts``), on the
  funding transaction's outputs (the resolved UTxO) and the frozen protocol
  parameters.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import cbor2

from vibe.cardano.core_types import TxIn, TxOut
from vibe.cardano.ledger.core.plutus.evaluate import CollectErrors, Fails, Passes
from vibe.cardano.ledger.core.plutus.language import (
    Language,
    Plutus,
    PlutusBinary,
    is_valid_plutus,
)
from vibe.cardano.ledger.eras.alonzo.plutus.collect import (
    collect_plutus_scripts_with_context,
    eval_plutus_scripts,
)
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

from . import phase2_cases as C
from . import phase2_fixture as F

ROOT = F.ROOT
INPUT = ROOT / "infra/devnet/scripts/plutus_battery_cases.json"
VECTORS = ROOT / "tests/conformance/vectors/ledger/plutus-devnet"

V1, V2, V3 = C.V1, C.V2, C.V3

#: Failing V3 scripts whose ``EvaluationError`` cause is a deep ``NamedDeBruijn``
#: term (flat scripts decode to ``NamedDeBruijn`` names, printed ``i!<index>``,
#: plutus-core PlutusCore/DeBruijn/Internal.hs:162-165): nested binders, a cause
#: past 80 columns, constants of several types substituted into a closure by
#: discharge, ``constr``/``case``, a builtin applied to a lambda, and 16 nested
#: applications (``layoutSmart`` indentation).
_LAMS = "".join(f"(lam a{i} " for i in range(12))
_APPS = "[" * 11 + " a0" + "".join(f" a{i}]" for i in range(1, 12))
DEEP = {
    "force_nested_lambdas": f"(lam ctx (force {_LAMS}{_APPS}{')' * 12}))",
    "force_wide_body": (
        "(lam ctx (force (lam x [[(builtin appendByteString) [[(builtin appendByteString) "
        f"(con bytestring #{'ab' * 40})] (con bytestring #{'cd' * 40})]] "
        "[(builtin sha2_256) x]])))"
    ),
    "force_closure_env": (
        "(lam ctx [(lam a [(lam b (force (lam c [[a b] [c (con (list integer) "
        f"[{', '.join(str(i) for i in range(1, 21))}])]]))) "
        "(con data (Constr 0 [I 1, B #00ff, List [I 2, Map [(I 3, B #)]]]))]) "
        f"(con bytestring #{'ee' * 48})])"
    ),
    "force_constr_case": (
        "(lam ctx (force (lam x (case (constr 1 x (constr 0 (con integer 1) (con unit ())) "
        "(lam y y)) (lam p (lam q (lam r p))) (lam p (lam q (lam r [r q])))))))"
    ),
    "builtin_term_argument": (
        "(lam ctx [[(builtin addInteger) (lam a (lam b [[a b] (con (list bytestring) "
        f"[#{'01' * 20}, #{'02' * 20}, #{'03' * 20}])]))] (con integer 1)])"
    ),
    "force_deep_application": (
        "(lam ctx (force (lam f (lam g " + "[f " * 16 + "g" + "]" * 16 + "))))"
    ),
}
DEEP_SCRIPTS = {name: F.Script.from_uplc(V3, f"(program 1.1.0 {b})") for name, b in DEEP.items()}

SCRIPTS: dict[str, F.Script] = {
    "v1_always": C.ALWAYS[V1],
    "v2_always": C.ALWAYS[V2],
    "v3_always": C.ALWAYS[V3],
    "v1_mint": C.MINT_ALWAYS[V1],
    "v2_mint_integer": C.MINT_ALWAYS[V2],
    "v3_fail": C.V3_FAIL,
    "v3_integer": C.V3_INTEGER,
    "work": C.WORK,
    "v2_cons_256": C.V2_CONS_256,
    "serialise_64": C.SERIALISE_64,
    "serialise_65": C.SERIALISE_65,
    "ecdsa_65": C.ECDSA_65,
    **{f"batch6_{n}": s for n, s in C.BATCH6_SCRIPTS.items()},
    **{f"ndb_{n}": s for n, s in DEEP_SCRIPTS.items()},
}


@dataclass(frozen=True)
class LiveCase:
    """One transaction of the live battery.

    ``spend``: the script guards an output of the funding transaction that the
    case spends (with the datum ``42``, a datum hash for V1/V2, inline for V3);
    otherwise it mints one token. ``expect`` is Haskell's verdict on the derived
    snapshot (:data:`.test_phase2_haskell.CASES`), or the UTXOW rule for the
    batch-6 scripts at PV 10; the frozen verdict is the node's own.
    """

    label: str
    script: str
    expect: str  # "accept" or "reject"
    spend: bool = False
    is_valid: bool = True
    budget: str = "default"  # "default", "exact", "steps" (one short), "mem" (one short)
    phase: str = "P1"
    note: str = ""


CASES: tuple[LiveCase, ...] = (
    LiveCase("v1_spend_passes", "v1_always", "accept", spend=True),
    LiveCase("v2_spend_passes", "v2_always", "accept", spend=True),
    LiveCase("v3_spend_passes", "v3_always", "accept", spend=True),
    LiveCase("v3_spend_fails_is_valid_true", "v3_fail", "reject", spend=True),
    LiveCase("v1_mint_passes", "v1_mint", "accept"),
    LiveCase("v2_mint_returns_integer_passes", "v2_mint_integer", "accept"),
    LiveCase("v3_mint_passes", "v3_always", "accept"),
    LiveCase("v3_fails_is_valid_true", "v3_fail", "reject"),
    LiveCase(
        "v3_fails_is_valid_false",
        "v3_fail",
        "accept",
        is_valid=False,
        note="accepted with is_valid false: the collateral is taken, the inputs stay",
    ),
    LiveCase("budget_exact_passes", "work", "accept", budget="exact"),
    LiveCase("budget_one_step_short", "work", "reject", budget="steps"),
    LiveCase("budget_one_memory_unit_short", "work", "reject", budget="mem"),
    LiveCase("v3_non_unit_return", "v3_integer", "reject"),
    LiveCase("serialise_data_64_bytes", "serialise_64", "accept"),
    LiveCase("serialise_data_65_bytes", "serialise_65", "accept"),
    LiveCase("ecdsa_65_byte_key", "ecdsa_65", "reject"),
    LiveCase("v2_cons_bytestring_256_pv10", "v2_cons_256", "accept"),
    *(
        LiveCase(
            f"batch6_{n}_pv10",
            f"batch6_{n}",
            "reject",
            note="UTXOW MalformedScriptWitnesses: batch 6 is not available before PV 11",
        )
        for n in C.BATCH6_SCRIPTS
    ),
    *(LiveCase(f"ndb_{n}", f"ndb_{n}", "reject") for n in DEEP),
)


def exact_budget() -> tuple[int, int]:
    """Vibe's counting-mode budget of ``WORK`` (it ignores its context): ``(mem, steps)``."""
    return C.exact_budget(F.offline_snapshot(C.outputs()), C.WORK)


def _ex_units(case: LiveCase, exact: tuple[int, int]) -> list[int]:
    mem, steps = exact
    return {
        "default": list(C.EX),
        "exact": [mem, steps],
        "steps": [mem, steps - 1],
        "mem": [mem - 1, steps],
    }[case.budget]


def battery_input() -> dict:
    """The runner's input: every script's flat bytes and hash, and the cases in order."""
    exact = exact_budget()
    return {
        "generated_by": "cd packages/vibe-cardano && uv run python -m tests.plutus.ledger.plutus_devnet",
        "datum_cbor": cbor2.dumps(42).hex(),
        "redeemer_cbor": cbor2.dumps(0).hex(),
        "fee": C.FEE,
        "key_coin": 100 * F.ADA,
        "collateral_coin": 10 * F.ADA,
        "script_coin": C.SCRIPT_COIN,
        "exact_budget_work": list(exact),
        "scripts": {
            name: {"language": s.language.name, "flat": s.binary.hex(), "hash": s.hash.hex()}
            for name, s in SCRIPTS.items()
        },
        "cases": [
            {
                "label": c.label,
                "phase": c.phase,
                "script": c.script,
                "spend": c.spend,
                "is_valid": c.is_valid,
                "ex_units": _ex_units(c, exact),
                "expect": c.expect,
                "note": c.note,
            }
            for c in CASES
        ],
    }


def dumps_input(data: dict) -> str:
    return json.dumps(data, indent=1, sort_keys=True) + "\n"


# --- vibe's answer on a frozen transaction --------------------------------------------


def tx_outputs(tx_bytes: bytes) -> list[bytes]:
    """The raw bytes of each output of a Conway transaction (body key 1), in order."""
    body = F._children(tx_bytes, 0)[0]
    kids = F._children(tx_bytes, body)
    for k, v in zip(kids[::2], kids[1::2], strict=True):
        if tx_bytes[k] == 0x01:
            return [tx_bytes[o : F._skip(tx_bytes, o)] for o in F._children(tx_bytes, v)]
    raise ValueError("no outputs")


def resolved_utxo(funding_txid: str, funding_cbor: bytes) -> dict[TxIn, TxOut]:
    """The funding transaction's outputs: the UTxO every battery transaction spends from."""
    tid = bytes.fromhex(funding_txid)
    return {
        F.decode_tx_in_bytes(tid, ix): F._wire(raw)
        for ix, raw in enumerate(tx_outputs(funding_cbor))
    }


def pparams_from_json(pp_json: Mapping) -> ConwayPParams:
    """The frozen ``query protocol-parameters`` answer (the ledger's ``ToJSON (PParams era)``)."""
    return ConwayPParams.from_json(dict(pp_json))


@dataclass
class VibeAnswer:
    """What vibe says about one transaction."""

    accepted: bool
    malformed: list[bytes] = field(default_factory=list)  # UTXOW MalformedScriptWitnesses
    collect: CollectErrors | None = None
    result: Passes | Fails | None = None


def witness_scripts(tx_bytes: bytes) -> list[Plutus]:
    """The Plutus scripts of the witness set (keys 3, 6, 7 for V1, V2, V3), in order."""
    wits = cbor2.loads(tx_bytes)[1]
    out = []
    for key, lang in ((3, Language.PlutusV1), (6, Language.PlutusV2), (7, Language.PlutusV3)):
        items = wits.get(key)
        if items is None:
            continue
        if isinstance(items, cbor2.CBORTag):
            items = items.value
        out += [Plutus(lang, PlutusBinary(bytes(b))) for b in items]
    return out


def vibe_answer(tx_bytes: bytes, pparams: ConwayPParams, utxo: Mapping[TxIn, TxOut]) -> VibeAnswer:
    """UTXOW's script well-formedness, then phase 2, as Haskell orders them.

    ``validateScriptsWellFormed`` (Babbage/Rules/Utxow.hs, Conway's UTXOW) runs
    before UTXOS; a malformed witness script fails the transaction there and no
    script runs. Otherwise phase 2: the scripts' outcome must match ``is_valid``.
    """
    pv = int(pparams.cpp_protocol_version.major)
    malformed = [
        bytes.fromhex(_hash_hex(p))
        for p in witness_scripts(tx_bytes)
        if not is_valid_plutus(pv, p)
    ]
    if malformed:
        return VibeAnswer(False, malformed=malformed)
    is_valid = cbor2.loads(tx_bytes)[2]
    collected = collect_plutus_scripts_with_context(
        C.epoch_info(), C.SYSTEM_START, pparams, F.facade_tx(tx_bytes), dict(utxo)
    )
    if isinstance(collected, CollectErrors):
        return VibeAnswer(False, collect=collected)
    result = eval_plutus_scripts(collected)
    return VibeAnswer(isinstance(result, Passes) == is_valid, result=result)


def _hash_hex(p: Plutus) -> str:
    from vibe.cardano.ledger.core.plutus.language import hash_plutus_script

    return bytes(hash_plutus_script(p)).hex()


# --- the console of a run, and the comparison ------------------------------------------

#: Host-side text never belongs in a frozen record: the runner prints only container
#: paths, and the freezer refuses a record that holds one of these anyway.
_FORBIDDEN = ("/Users/", "/home/", "/private/", "~/")


def parse_console(text: str) -> list[dict]:
    """The ``BATTERY <json>`` records of a run's console, in order (other lines ignored)."""
    out = []
    for line in text.splitlines():
        line = line.rstrip("\r")
        at = line.find("BATTERY {")
        if at >= 0:
            out.append(json.loads(line[at + len("BATTERY ") :]))
    return out


def _utxos_failure(failures: list) -> list | None:
    """``[ConwayUtxowFailure [UtxoFailure [UtxosFailure x]]]`` -> ``x`` (else ``None``)."""
    if len(failures) != 1:
        return None
    try:
        ((t1, (t2, (t3, x))),) = failures
    except TypeError, ValueError:
        return None
    return x if (t1, t2, t3) == (1, 0, 0) else None


def _malformed(failures: list) -> list[bytes] | None:
    """``[ConwayUtxowFailure (MalformedScriptWitnesses hashes)]`` (Conway/Rules/Utxow.hs:254)."""
    if len(failures) != 1:
        return None
    t1, inner = failures[0]
    if t1 != 1 or inner[0] != 16:
        return None
    hashes = inner[1].value if isinstance(inner[1], cbor2.CBORTag) else inner[1]
    return sorted(bytes(h) for h in hashes)


def script_data_hash_agrees(tx_bytes: bytes, pparams: ConwayPParams) -> bool:
    """Vibe's ``hashScriptIntegrity`` of the transaction equals its body's key 11.

    The redeemer and datum bytes are the witness set's own (M7.1.10a's
    :func:`~vibe.cardano.ledger.eras.alonzo.script_integrity.witness_script_data`),
    the language views 5.8's over the languages of the witness scripts.
    """
    from vibe.cardano.ledger.core.plutus.cost_models import get_language_view
    from vibe.cardano.ledger.eras.alonzo.script_integrity import (
        hash_script_integrity,
        tx_witness_set_bytes,
        witness_script_data,
    )

    body = cbor2.loads(tx_bytes)[0]
    wsd = witness_script_data(tx_witness_set_bytes(tx_bytes, F.CONWAY), F.CONWAY)
    pv = int(pparams.cpp_protocol_version.major)
    langs = {p.language for p in witness_scripts(tx_bytes)}
    views = [get_language_view(pv, pparams.cpp_cost_models, lang) for lang in langs]
    ours = hash_script_integrity(wsd.redeemers, wsd.datums, views, era_version=F.CONWAY)
    return bytes(ours) == bytes(body[11])


def compare_case(row: dict, pparams: ConwayPParams, utxo: Mapping[TxIn, TxOut]) -> list[str]:
    """Every way vibe's answer differs from the node's on one case (empty: they agree).

    Accepted: vibe accepts, and its script integrity hash is the body's. Rejected:
    vibe rejects for the same reason, compared part by part as
    :mod:`.test_phase2_haskell` does (the ``MalformedScriptWitnesses`` hashes; the
    ``ValidationTagMismatch`` direction; per ``PlutusFailure``, the debug blob
    byte for byte and the text's header lines, ``show`` of the evaluation error
    with its ``NamedDeBruijn`` cause included; the ``pretty pwcArgs`` tail is
    M7.8.10's).
    """
    import base64

    from vibe.cardano.ledger.core.plutus.evaluate import (
        encode_plutus_with_context,
        script_failure_header_lines,
    )

    tx = bytes.fromhex(row["cbor"])
    vibe = vibe_answer(tx, pparams, utxo)
    outcome = row["outcome"]
    if outcome == "MsgAcceptTx":
        bad = [] if vibe.accepted else ["Haskell accepted, vibe rejected"]
        if not script_data_hash_agrees(tx, pparams):
            bad.append("script_data_hash differs")
        return bad
    if outcome != "MsgRejectTx":
        return [f"node outcome {outcome}"]
    if vibe.accepted:
        return ["Haskell rejected, vibe accepted"]
    ((era, failures),) = cbor2.loads(bytes.fromhex(row["node"]["reason_hex"]))
    if era != 6:
        return [f"era {era}"]
    malformed = _malformed(failures)
    if malformed is not None or vibe.malformed:
        if malformed != sorted(vibe.malformed):
            return [f"MalformedScriptWitnesses: Haskell {malformed}, vibe {vibe.malformed}"]
        return []
    utxos = _utxos_failure(failures)
    if utxos is None:
        return [f"not a UTXOS failure: {failures!r}"[:300]]
    if vibe.collect is not None:
        return [] if utxos[0] == 1 else ["Haskell ran the scripts, vibe failed collecting"]
    if utxos[0] != 0:
        return ["Haskell failed collecting, vibe ran the scripts"]
    _, is_valid, description = utxos
    if not is_valid:
        return [] if description == [0] else ["is_valid false: not PassedUnexpectedly"]
    if not isinstance(vibe.result, Fails):
        return ["Haskell FailedUnexpectedly, vibe passed"]
    tag, descriptions = description
    if tag != 1 or len(descriptions) != len(vibe.result.failures):
        return ["FailedUnexpectedly: failure count differs"]
    bad = []
    for i, ((ftag, text, b64), failure) in enumerate(
        zip(descriptions, vibe.result.failures, strict=True)
    ):
        if ftag != 1:
            bad.append(f"failure {i}: not PlutusFailure")
            continue
        if base64.b64decode(b64) != encode_plutus_with_context(failure.plutus):
            bad.append(f"failure {i}: PlutusWithContext bytes differ")
        header = "\n".join(script_failure_header_lines(failure)) + "\n"
        if not text.startswith(header):
            bad.append(f"failure {i}: PlutusFailure header text differs")
    return bad


@dataclass
class Run:
    """A run's records, split by kind."""

    records: list[dict]

    def one(self, kind: str) -> dict:
        (r,) = [r for r in self.records if r.get("kind") == kind]
        return r

    @property
    def cases(self) -> list[dict]:
        return [r for r in self.records if r.get("kind") == "case"]

    def pparams(self) -> ConwayPParams:
        return pparams_from_json(self.one("preflight")["pparams"])

    def utxo(self) -> dict[TxIn, TxOut]:
        f = self.one("funding")
        return resolved_utxo(f["txid"], bytes.fromhex(f["cbor"]))


def compare_run(run: Run) -> dict[str, list[str]]:
    """``label -> disagreements`` for every case the node answered."""
    pparams, utxo = run.pparams(), run.utxo()
    return {
        r["label"]: compare_case(r, pparams, utxo)
        for r in run.cases
        if r.get("outcome") in ("MsgAcceptTx", "MsgRejectTx")
    }


def freeze(console: Path, out: Path = VECTORS) -> None:
    """Write a run's records to the vector folder, with ``battery.meta.json``."""
    run = Run(parse_console(console.read_text()))
    blob = json.dumps(run.records)
    for word in _FORBIDDEN:
        if word in blob:
            raise SystemExit(f"refusing to freeze: a record holds {word!r}")
    images = run.one("images")
    out.mkdir(parents=True, exist_ok=True)
    keep = [r for r in run.records if r.get("kind") != "images"]
    (out / "battery.jsonl").write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in keep))
    meta = {
        "what": "the 5.10 live Plutus battery (VNODE-571): haskell-node-1's answers, raw N2C",
        "devnet": {
            "script": "infra/devnet/scripts/plutus_battery.sh",
            "profile": images["profile"],
            "commit": images["revision"],
            "haskell_oracle_image_id": images["haskell_oracle_image_id"],
            "devnet_init_image_id": images["devnet_init_image_id"],
        },
        "regenerate": [
            "infra/devnet/devnet-run --purpose '5.10 Plutus devnet battery' --duration 30m "
            "--profile conway -- infra/devnet/scripts/plutus_battery.sh 2>&1 | tee run.console",
            "cd packages/vibe-cardano && uv run python -m tests.plutus.ledger.plutus_devnet "
            "freeze run.console",
        ],
        "outcomes": {
            o: sum(1 for r in run.cases if r.get("outcome") == o)
            for o in sorted({str(r.get("outcome")) for r in run.cases})
        },
    }
    (out / "battery.meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")


def main(argv: list[str] | None = None) -> int:
    import sys

    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["freeze"]:
        freeze(Path(args[1]))
        print(f"froze {VECTORS.relative_to(ROOT)}")
        return 0
    INPUT.write_text(dumps_input(battery_input()))
    print(f"wrote {INPUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
