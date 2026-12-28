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

import calendar
import json
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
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


def exact_budget(pparams: ConwayPParams | None = None) -> tuple[int, int]:
    """Vibe's counting-mode budget of ``WORK`` (it ignores its context): ``(mem, steps)``.

    Under the derived snapshot's protocol parameters, or ``pparams`` (a run's), so a
    live run can show that its one-short cases sit on the boundary of its own cost
    model.
    """
    snap = F.offline_snapshot(C.outputs())
    if pparams is not None:
        snap = F.Snapshot(snap.path, pparams, snap.utxo)
    return C.exact_budget(snap, C.WORK)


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


def vibe_answer(
    tx_bytes: bytes,
    pparams: ConwayPParams,
    utxo: Mapping[TxIn, TxOut],
    timing: tuple[object, object] | None = None,
) -> VibeAnswer:
    """UTXOW's script well-formedness, then phase 2, as Haskell orders them.

    ``validateScriptsWellFormed`` (Babbage/Rules/Utxow.hs, Conway's UTXOW) runs
    before UTXOS; a malformed witness script fails the transaction there and no
    script runs. Otherwise phase 2: the scripts' outcome must match ``is_valid``.
    ``timing`` is ``(epoch_info, system_start)`` for the TxInfo's validity
    interval: a run's own genesis (:meth:`Run.timing`), else the derived snapshot's.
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
    epoch_info, system_start = timing if timing is not None else (C.epoch_info(), C.SYSTEM_START)
    collected = collect_plutus_scripts_with_context(
        epoch_info,
        system_start,
        pparams,
        F.conway_tx(tx_bytes),
        F.Snapshot(Path(), pparams, dict(utxo)).state_utxo,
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
#: paths (its scratch directory as ``<work>``), and the freezer refuses a record that
#: holds one of these anyway.
_FORBIDDEN = ("/Users/", "/home/", "/private/", "/root/", "/tmp/", "~/")
#: A dotted IPv4 address (the ``cli_version`` record, a release's four-part version,
#: is not scanned).
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
_REVISION = re.compile(r"[0-9a-f]{40}")
ANSWERED = ("MsgAcceptTx", "MsgRejectTx")


def _loads(text: str) -> dict:
    """One record, its non-integral numbers as exact ``Decimal``.

    The preflight's ``pparams`` are ``cardano-cli query protocol-parameters``
    JSON, which :meth:`ConwayPParams.from_json` reads as aeson does: a number is
    a ``Scientific`` (``_aeson.loads``), never a binary float.
    """
    return json.loads(text, parse_float=Decimal)


def _dumps(v: object) -> str:
    """Compact JSON text of a record with sorted keys, its ``Decimal``s written exactly."""
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, Mapping):
        return "{" + ",".join(f"{json.dumps(k)}:{_dumps(v[k])}" for k in sorted(v)) + "}"
    if isinstance(v, (list, tuple)):
        return "[" + ",".join(_dumps(x) for x in v) + "]"
    return json.dumps(v)


def parse_console(text: str) -> list[dict]:
    """The ``BATTERY <json>`` records of a run's console, in order (other lines ignored)."""
    out = []
    for line in text.splitlines():
        line = line.rstrip("\r")
        at = line.find("BATTERY {")
        if at >= 0:
            out.append(_loads(line[at + len("BATTERY ") :]))
    return out


def reason_failures(reason_hex: str) -> tuple[int, list]:
    """A ``MsgRejectTx`` reason: ``[[era, failures]]`` (the HFC's ``ApplyTxErr`` on N2C,
    era 6 is Conway; ``failures`` the ``ConwayLedgerPredFailure`` list).
    """
    ((era, failures),) = cbor2.loads(bytes.fromhex(reason_hex))
    return era, list(failures)


def _utxos_failure(failures: list) -> list | None:
    """``[ConwayUtxowFailure [UtxoFailure [UtxosFailure x]]]`` -> ``x`` (else ``None``).

    Tags: ``ConwayUtxowFailure`` 1 (Conway/Rules/Ledger.hs), ``UtxoFailure`` 0
    (Conway/Rules/Utxow.hs), ``UtxosFailure`` 0 (Conway/Rules/Utxo.hs).
    """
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
    try:
        t1, inner = failures[0]
        tag, hashes = inner
    except TypeError, ValueError:
        return None
    if t1 != 1 or tag != 16:
        return None
    hashes = hashes.value if isinstance(hashes, cbor2.CBORTag) else hashes
    return sorted(bytes(h) for h in hashes)


def script_data_hash_agrees(tx_bytes: bytes, pparams: ConwayPParams) -> bool:
    """Vibe's ``hashScriptIntegrity`` of the transaction equals its body's key 11.

    The redeemer and datum bytes are the witness set's own (M7.1.10a's
    :func:`~vibe.cardano.ledger.eras.alonzo.script_integrity.witness_script_data`),
    the language views 5.8's over the languages of the witness scripts. Offline
    (the transaction built by vibe's own fixture) this only exercises the hash
    path; against Haskell it means something only on a live run, where
    ``cardano-cli`` wrote key 11.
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


def _collect_disagreements(haskell: list, vibe: CollectErrors) -> list[str]:
    """``CollectErrors`` element by element, as :mod:`.test_phase2_haskell` compares them.

    ``EncCBOR (CollectError era)`` (Alonzo/Plutus/Context.hs): ``NoRedeemer`` 0,
    ``NoWitness`` 1, ``NoCostModel`` 2, ``BadTranslation`` 3. Byte for byte where
    vibe has the encoder; the constructor alone for the payloads held for M7.8.10
    (``BadTranslation``'s context error, purposes without an encoder).
    """
    from vibe.cardano.ledger.core.plutus.evaluate import (
        BadTranslation,
        NoCostModel,
        NoRedeemer,
        NoWitness,
        encode_collect_error,
    )

    tags = {NoRedeemer: 0, NoWitness: 1, NoCostModel: 2, BadTranslation: 3}
    if not isinstance(haskell, list) or len(haskell) != len(vibe.errors):
        return ["CollectErrors: the number of errors differs"]
    bad = []
    for i, (h, v) in enumerate(zip(haskell, vibe.errors, strict=True)):
        want = None
        if not isinstance(v, BadTranslation):
            try:
                want = cbor2.loads(encode_collect_error(v))
            except NotImplementedError:
                want = None
        if want is not None:
            if h != want:
                bad.append(f"CollectErrors {i}: Haskell {h!r}, vibe {want!r}"[:300])
        elif not (isinstance(h, list) and h[:1] == [tags[type(v)]]):
            bad.append(f"CollectErrors {i}: constructor differs ({type(v).__name__})")
    return bad


def compare_case(
    row: dict,
    pparams: ConwayPParams,
    utxo: Mapping[TxIn, TxOut],
    timing: tuple[object, object] | None = None,
) -> list[str]:
    """Every way vibe's answer differs from the node's on one case (empty: they agree).

    Accepted: vibe accepts, and its script integrity hash is the body's. Rejected:
    vibe rejects for the same reason, compared part by part as
    :mod:`.test_phase2_haskell` does (the ``MalformedScriptWitnesses`` hashes; the
    ``CollectErrors``; the ``ValidationTagMismatch`` direction; per
    ``PlutusFailure``, the debug blob byte for byte and the text's header lines,
    ``show`` of the evaluation error with its ``NamedDeBruijn`` cause included;
    the ``pretty pwcArgs`` tail is M7.8.10's). Any other node outcome is a
    disagreement: an unanswered case is never silently dropped.
    """
    import base64

    from vibe.cardano.ledger.core.plutus.evaluate import (
        encode_plutus_with_context,
        script_failure_header_lines,
    )

    tx = bytes.fromhex(row["cbor"])
    vibe = vibe_answer(tx, pparams, utxo, timing)
    outcome = row.get("outcome")
    if outcome == "MsgAcceptTx":
        bad = [] if vibe.accepted else ["Haskell accepted, vibe rejected"]
        if not script_data_hash_agrees(tx, pparams):
            bad.append("script_data_hash differs")
        return bad
    if outcome != "MsgRejectTx":
        return [f"node outcome {outcome}"]
    if vibe.accepted:
        return ["Haskell rejected, vibe accepted"]
    try:
        era, failures = reason_failures(row["node"]["reason_hex"])
    except (TypeError, ValueError, KeyError, cbor2.CBORDecodeError) as e:
        return [f"reason not [[era, failures]]: {e}"[:300]]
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
        if utxos[0] != 1:
            return ["Haskell ran the scripts, vibe failed collecting"]
        return _collect_disagreements(utxos[1], vibe.collect)
    if utxos[0] != 0:
        return ["Haskell failed collecting, vibe ran the scripts"]
    try:
        _, is_valid, description = utxos
    except ValueError:
        return [f"ValidationTagMismatch shape: {utxos!r}"[:300]]
    if is_valid is not cbor2.loads(tx)[2]:
        return ["ValidationTagMismatch: is_valid is not the transaction's"]
    if not is_valid:
        if description != [0]:
            return ["is_valid false: not PassedUnexpectedly"]
        return [] if isinstance(vibe.result, Passes) else ["PassedUnexpectedly, vibe failed"]
    if not isinstance(vibe.result, Fails):
        return ["Haskell FailedUnexpectedly, vibe passed"]
    try:
        tag, descriptions = description
    except TypeError, ValueError:
        return ["FailedUnexpectedly: shape"]
    if tag != 1 or len(descriptions) != len(vibe.result.failures):
        return ["FailedUnexpectedly: failure count differs"]
    bad = []
    for i, (fd, failure) in enumerate(zip(descriptions, vibe.result.failures, strict=True)):
        if not (isinstance(fd, list) and len(fd) == 3 and fd[0] == 1):
            bad.append(f"failure {i}: not PlutusFailure")
            continue
        _, text, b64 = fd
        if base64.b64decode(b64) != encode_plutus_with_context(failure.plutus):
            bad.append(f"failure {i}: PlutusWithContext bytes differ")
        header = "\n".join(script_failure_header_lines(failure)) + "\n"
        if not text.startswith(header):
            bad.append(f"failure {i}: PlutusFailure header text differs")
    return bad


def _posix(system_start: str) -> Fraction:
    """A genesis ``systemStart`` (``2026-12-22T01:04:47Z``) as POSIX seconds."""
    dt = datetime.fromisoformat(system_start.replace("Z", "+00:00"))
    return Fraction(calendar.timegm(dt.utctimetuple())) + Fraction(dt.microsecond, 10**6)


@dataclass
class Run:
    """A run's records, split by kind."""

    records: list[dict]

    def one(self, kind: str) -> dict:
        (r,) = [r for r in self.records if r.get("kind") == kind]
        return r

    def all(self, kind: str) -> list[dict]:
        return [r for r in self.records if r.get("kind") == kind]

    @property
    def cases(self) -> list[dict]:
        return self.all("case")

    def pparams(self) -> ConwayPParams:
        return pparams_from_json(self.one("preflight")["pparams"])

    def utxo(self) -> dict[TxIn, TxOut]:
        f = self.one("funding")
        return resolved_utxo(f["txid"], bytes.fromhex(f["cbor"]))

    def timing(self) -> tuple[object, object]:
        """``(epoch_info, system_start)`` of the run's own genesis (``/env/devnet.json``).

        The devnet is Conway from epoch 0 (``init_env.py``), so one epoch size and
        one slot length hold for all time, as ``fixedEpochInfo``.
        """
        from vibe.cardano.consensus.blockchain_time import SlotLength
        from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info

        d = self.one("preflight")["devnet"]
        slot = SlotLength(Fraction(str(d["slot_length"])))
        return fixed_epoch_info(int(d["epoch_length"]), slot), _posix(d["system_start"])


def _oracle_pinned(iid: object) -> bool:
    from vibe.tools.oracle.toolbox import PINNED_IMAGES

    return any(iid in (p.manifest_digest, p.config_digest) for p in PINNED_IMAGES)


def run_problems(run: Run, cases: tuple[LiveCase, ...] = CASES) -> list[str]:
    """Why a run's console is not complete, pinned evidence (empty: it is).

    One ``images`` record with ``sha256`` IDs, the oracle's one of
    :data:`vibe.tools.oracle.toolbox.PINNED_IMAGES`, and the shipped commit; the
    run's genesis timing; both nodes on one tip; ``cardano-cli`` agreeing with
    every script hash; the funding transaction in the ledger; one answered
    (``MsgAcceptTx`` or ``MsgRejectTx``) record per P1 case, nothing aborted, one
    ``done``; and for every accepted case its ``inclusion``: seen in the ledger,
    and for ``is_valid`` false the collateral gone with the key input still
    unspent (Alonzo UTXOS ``scriptsNo``: only the collateral is collected).
    """
    bad: list[str] = []
    kinds = Counter(r.get("kind") for r in run.records)
    for kind in ("images", "preflight", "tips_agree", "scripts", "funding", "done"):
        if kinds[kind] != 1:
            bad.append(f"{kinds[kind]} {kind} records, want 1")
    if kinds["aborted"]:
        bad.append("the run aborted")
    if bad:
        return bad
    images = run.one("images")
    for key in ("haskell_oracle_image_id", "devnet_init_image_id"):
        if not _IMAGE_ID.fullmatch(str(images.get(key))):
            bad.append(f"{key} is not a sha256 image ID: {images.get(key)!r}")
    if not _oracle_pinned(images.get("haskell_oracle_image_id")):
        bad.append("the oracle image is not one of the pinned 11.2.4 images")
    if not _REVISION.fullmatch(str(images.get("revision"))):
        bad.append(f"revision is not a commit: {images.get('revision')!r}")
    devnet = run.one("preflight").get("devnet") or {}
    if not {"system_start", "epoch_length", "slot_length"} <= set(devnet):
        bad.append("the preflight has no genesis timing")
    if run.one("tips_agree").get("agreed") is not True:
        bad.append("the nodes never agreed on a tip")
    if run.one("scripts").get("policy_id_mismatches") != {}:
        bad.append(
            f"cardano-cli policy ids differ: {run.one('scripts').get('policy_id_mismatches')}"
        )
    if run.one("funding").get("seen_at") is None:
        bad.append("the funding transaction was never seen in the ledger")
    want = [c for c in cases if c.phase == "P1"]
    by_label = Counter(r.get("label") for r in run.cases)
    for c in want:
        if by_label[c.label] != 1:
            bad.append(f"{c.label}: {by_label[c.label]} case records, want 1")
    for extra in sorted(set(by_label) - {c.label for c in want}, key=str):
        bad.append(f"{extra}: not a P1 case of the battery")
    for r in run.cases:
        if r.get("outcome") not in ANSWERED:
            bad.append(f"{r.get('label')}: not answered ({r.get('outcome')})")
    accepted = {r["label"] for r in run.cases if r.get("outcome") == "MsgAcceptTx"}
    inclusion = Counter(r.get("label") for r in run.all("inclusion"))
    is_valid = {c.label: c.is_valid for c in want}
    for label in sorted(accepted):
        if inclusion[label] != 1:
            bad.append(f"{label}: {inclusion[label]} inclusion records, want 1")
            continue
        (inc,) = [r for r in run.all("inclusion") if r.get("label") == label]
        if inc.get("seen_at") is None:
            bad.append(f"{label}: accepted but never seen in the ledger")
        if is_valid.get(label) is False and inc.get("key_input_still_unspent") is not True:
            bad.append(f"{label}: is_valid false but its key input was spent")
    for label in sorted(set(inclusion) - accepted, key=str):
        bad.append(f"{label}: an inclusion record for a case not accepted")
    return bad


def compare_run(run: Run) -> dict[str, list[str]]:
    """``label -> disagreements`` for every case record of the run (see :func:`run_problems`)."""
    pparams, utxo, timing = run.pparams(), run.utxo(), run.timing()
    return {r["label"]: compare_case(r, pparams, utxo, timing) for r in run.cases}


def _privacy_problems(records: list[dict]) -> list[str]:
    scanned = [
        {k: v for k, v in r.items() if k != "cli_version"} if r.get("kind") == "preflight" else r
        for r in records
    ]
    blob = _dumps(scanned)
    bad = [f"a record holds {w!r}" for w in _FORBIDDEN if w in blob]
    if m := _IPV4.search(blob):
        bad.append(f"a record holds an IPv4 address ({m.group(0)})")
    return bad


def freeze(console: Path, out: Path = VECTORS) -> None:
    """Write a complete, pinned run's records to the vector folder, with ``battery.meta.json``.

    Refuses a console inside the repository (the raw console names the devnet
    host), a run that :func:`run_problems` faults, and any record with host-side
    text. Run the privacy check on both files before committing them.
    """
    console = console.resolve()
    if console.is_relative_to(ROOT.resolve()):
        raise SystemExit("refusing to freeze: keep the raw console outside the repository")
    run = Run(parse_console(console.read_text()))
    problems = run_problems(run) + _privacy_problems(run.records)
    if problems:
        raise SystemExit("refusing to freeze:\n  " + "\n  ".join(problems))
    images = run.one("images")
    out.mkdir(parents=True, exist_ok=True)
    keep = [r for r in run.records if r.get("kind") != "images"]
    (out / "battery.jsonl").write_text("".join(_dumps(r) + "\n" for r in keep))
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
            f"--profile conway --ref {images['revision']} -- "
            "infra/devnet/scripts/plutus_battery.sh 2>&1 | tee <scratch>/run.console "
            "(a scratch directory outside the repository: the raw console names the host)",
            "cd packages/vibe-cardano && uv run python -m tests.plutus.ledger.plutus_devnet "
            "freeze <scratch>/run.console",
            "run the privacy check on battery.jsonl and battery.meta.json before committing",
        ],
        "outcomes": {
            o: sum(1 for r in run.cases if r.get("outcome") == o)
            for o in sorted({str(r.get("outcome")) for r in run.cases})
        },
    }
    (out / "battery.meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")


def load_frozen(out: Path = VECTORS) -> Run | None:
    """The frozen run of :func:`freeze` (``None`` before one is frozen).

    The ``images`` record, which :func:`freeze` moves into ``battery.meta.json``,
    is rebuilt from the meta, so :func:`run_problems` checks the frozen run as it
    checked the console.
    """
    if not (out / "battery.meta.json").is_file():
        return None
    devnet = json.loads((out / "battery.meta.json").read_text())["devnet"]
    images = {
        "kind": "images",
        "devnet_init_image_id": devnet["devnet_init_image_id"],
        "haskell_oracle_image_id": devnet["haskell_oracle_image_id"],
        "profile": devnet["profile"],
        "revision": devnet["commit"],
    }
    lines = (out / "battery.jsonl").read_text().splitlines()
    return Run([images, *(_loads(x) for x in lines if x)])


def live_run() -> Run | None:
    """The run the live tests compare.

    A console named by ``VIBE_DEVNET_PLUTUS_CONSOLE`` (a new run, before it is
    frozen), else the frozen run, else ``None``.
    """
    import os

    if path := os.environ.get("VIBE_DEVNET_PLUTUS_CONSOLE"):
        return Run(parse_console(Path(path).read_text()))
    return load_frozen()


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
