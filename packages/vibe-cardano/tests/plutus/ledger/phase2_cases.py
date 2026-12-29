"""Shared phase-2 scripts and transactions for the 5.10 tests (no test here).

The scripts are written in plutus-core 1.71 text and flattened with the uplc fork's
tooling (test only). The UTxO is the one every derived snapshot carries
(:mod:`.phase2_fixture`): a key output, a collateral output, five script outputs
(V1/V2 with a datum hash, V3 with an inline datum) and three key outputs holding
reference scripts (the always-succeeding V2 and V3 ones and ``V3_FAIL``). :func:`tx` builds a
transaction that is valid apart from its scripts: it spends the key output and the
named script outputs, mints one token per minting script, pays the rest back to the
key, and carries every script (or a reference input to it), the datum and one
redeemer per script.
"""

from __future__ import annotations

import calendar
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from fractions import Fraction

from vibe.cardano.core_types import (
    Budget,
    PlutusInteger,
    PlutusLedgerLanguage,
    TxIn,
    VerboseMode,
    evaluate_script_counting,
    param_names,
)
from vibe.cardano.ledger.core.plutus.cost_models import get_cost_model_evaluation_context
from vibe.cardano.ledger.core.plutus.language import Language, legacy_plutus_args_to_data
from vibe.cardano.ledger.eras.alonzo.plutus.collect import collect_plutus_scripts_with_context

from . import phase2_fixture as F

V1, V2, V3 = Language.PlutusV1, Language.PlutusV2, Language.PlutusV3
SPEND, MINT, CERT = 0, 1, 2
EX = (2_000_000, 1_000_000_000)
FEE = 2 * F.ADA
SCRIPT_COIN = 5 * F.ADA
DATUM = PlutusInteger(42)
UNIT = PlutusInteger(0)

#: The devnet's time parameters (shelley-genesis.json): 500-slot epochs of 0.1 s.
SYSTEM_START = Fraction(calendar.timegm(time.strptime("2026-12-22T01:04:47", "%Y-%m-%dT%H:%M:%S")))


def epoch_info() -> object:
    from vibe.cardano.consensus.blockchain_time import slot_length_from_sec
    from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info

    return fixed_epoch_info(500, slot_length_from_sec(Fraction(1, 10)))


def _s(lang: Language, body: str) -> F.Script:
    version = "1.1.0" if lang == V3 else "1.0.0"
    return F.Script.from_uplc(lang, f"(program {version} {body})")


def _v3_unit_after(expr: str) -> F.Script:
    """A V3 script that evaluates ``expr`` (strictly) and returns unit."""
    return _s(V3, f"(lam ctx [(lam x (con unit ())) {expr}])")


def _v3_check(expr: str) -> F.Script:
    """A V3 script that returns unit when the boolean ``expr`` is true and fails otherwise."""
    return _s(
        V3,
        f"(lam ctx (force [[[(force (builtin ifThenElse)) {expr}] (delay (con unit ()))] (delay (error))]))",
    )


# --- scripts ------------------------------------------------------------------------

ALWAYS = {
    V1: _s(V1, "(lam d (lam r (lam ctx (con unit ()))))"),
    V2: _s(V2, "(lam d (lam r (lam ctx (con unit ()))))"),
    V3: _s(V3, "(lam ctx (con unit ()))"),
}
MINT_ALWAYS = {
    V1: _s(V1, "(lam r (lam ctx (con unit ())))"),
    V2: _s(V2, "(lam r (lam ctx (con integer 7)))"),  # V1/V2 ignore the result
    V3: ALWAYS[V3],
}
V3_FAIL = _s(V3, "(lam ctx (error))")
V3_FAIL_B = _s(V3, "(lam ctx [(lam x (error)) (con integer 1)])")
V3_INTEGER = _s(V3, "(lam ctx (con integer 1))")
WORK = _v3_unit_after("[[(builtin addInteger) (con integer 1)] (con integer 2)]")
CONS_256 = "[[(builtin consByteString) (con integer 256)] (con bytestring #)]"
V2_CONS_256 = _s(V2, f"(lam r (lam ctx {CONS_256}))")
V3_CONS_256 = _v3_unit_after(CONS_256)
B64 = "ab" * 64
B65 = "ab" * 65
SERIALISE_64 = _v3_check(
    f"[[(builtin equalsByteString) [(builtin serialiseData) (con data (B #{B64}))]] "
    f"(con bytestring #5840{B64})]"
)
SERIALISE_65 = _v3_check(
    f"[[(builtin equalsByteString) [(builtin serialiseData) (con data (B #{B65}))]] "
    f"(con bytestring #5f5840{B64}41abff)]"
)
ECDSA_65 = _v3_unit_after(
    "[[[(builtin verifyEcdsaSecp256k1Signature) (con bytestring #04" + "11" * 64 + ")] "
    "(con bytestring #" + "00" * 32 + ")] (con bytestring #" + "22" * 64 + ")]"
)
ED25519_31 = _v3_unit_after(
    "[[[(builtin verifyEd25519Signature) (con bytestring #" + "11" * 31 + ")] "
    "(con bytestring #)] (con bytestring #" + "22" * 64 + ")]"
)
G1 = (
    "97f1d3a73197d7942695638c4fa9ac0fc3688c4f9774b905a14e3a3f171bac58"
    "6c55e83ff97a1aeffb3af00adb22c6bb"
)
G2 = (
    "93e02b6052719f607dacd3a088274f65596bd0d09920b61ab5da61bbdc7f5049"
    "334cf11213945d57e5ac7d055d042b7e024aa2b2f08f0a91260805272dc51051"
    "c6e47ad4fa403b02b4510b647ae3d1770bac0326a805bbefd48056c8c121bdb8"
)
VALUE = "(con value [(#aa, [(#01, 5)])])"
#: One use of each builtin of batch 6 (flat tags 87-100), enabled at van Rossem (PV 11).
BATCH6 = {
    "expModInteger": "[[[(builtin expModInteger) (con integer 2)] (con integer 10)] (con integer 7)]",
    "dropList": "[[(force (builtin dropList)) (con integer 1)] (con (list integer) [1, 2])]",
    "lengthOfArray": "[(force (builtin lengthOfArray)) (con (array integer) [1, 2])]",
    "listToArray": "[(force (builtin listToArray)) (con (list integer) [1])]",
    "indexArray": "[[(force (builtin indexArray)) (con (array integer) [1, 2])] (con integer 0)]",
    "bls12_381_G1_multiScalarMul": (
        "[[(builtin bls12_381_G1_multiScalarMul) (con (list integer) [2])] "
        f"[[(force (builtin mkCons)) [(builtin bls12_381_G1_uncompress) (con bytestring #{G1})]] "
        "(con (list bls12_381_G1_element) [])]]"
    ),
    "bls12_381_G2_multiScalarMul": (
        "[[(builtin bls12_381_G2_multiScalarMul) (con (list integer) [2])] "
        f"[[(force (builtin mkCons)) [(builtin bls12_381_G2_uncompress) (con bytestring #{G2})]] "
        "(con (list bls12_381_G2_element) [])]]"
    ),
    "insertCoin": "[[[[(builtin insertCoin) (con bytestring #aa)] (con bytestring #01)] (con integer 1)] (con value [])]",
    "lookupCoin": f"[[[(builtin lookupCoin) (con bytestring #aa)] (con bytestring #01)] {VALUE}]",
    "unionValue": f"[[(builtin unionValue) {VALUE}] {VALUE}]",
    "valueContains": f"[[(builtin valueContains) {VALUE}] (con value [])]",
    "valueData": f"[(builtin valueData) {VALUE}]",
    "unValueData": "[(builtin unValueData) (con data (Map [(B #aa, Map [(B #01, I 5)])]))]",
    "scaleValue": f"[[(builtin scaleValue) (con integer 2)] {VALUE}]",
}
BATCH6_SCRIPTS = {name: _v3_unit_after(expr) for name, expr in BATCH6.items()}


# --- the UTxO the derived snapshots share --------------------------------------------

KEY_IN = F.tx_in(1)
COLL_IN = F.tx_in(2)
SPEND_IN = {name: F.tx_in(10 + i) for i, name in enumerate(("v1", "v2", "v3", "fail_a", "fail_b"))}
SPEND_SCRIPT = {
    "v1": ALWAYS[V1],
    "v2": ALWAYS[V2],
    "v3": ALWAYS[V3],
    "fail_a": V3_FAIL,
    "fail_b": V3_FAIL_B,
}


#: Key outputs holding a reference script each, keyed by the script's hash.
REF_SCRIPTS = (ALWAYS[V2], ALWAYS[V3], V3_FAIL)
REF_IN = {script.hash: F.tx_in(20 + i) for i, script in enumerate(REF_SCRIPTS)}


def outputs() -> dict:
    out = {
        KEY_IN: F.tx_out(F.KEY.address, 100 * F.ADA),
        COLL_IN: F.tx_out(F.KEY.address, 10 * F.ADA),
    }
    for script in REF_SCRIPTS:
        out[REF_IN[script.hash]] = F.tx_out(F.KEY.address, 10 * F.ADA, script_ref=script)
    for name, txin in SPEND_IN.items():
        script = SPEND_SCRIPT[name]
        if script.language == V3:
            out[txin] = F.tx_out(script.address, SCRIPT_COIN, inline_datum=DATUM)
        else:
            out[txin] = F.tx_out(script.address, SCRIPT_COIN, datum_hash=F.hash_data(DATUM))
    return out


def v3_params(**changes: int) -> list[int]:
    """The full 369-parameter V3 cost model of plutus 1.71 (variant E, PV 11), with changes."""
    from uplc.cost_model import default_cost_model_params_for_variant
    from uplc.semantics import BuiltinSemanticsVariant

    defaults = default_cost_model_params_for_variant(BuiltinSemanticsVariant.E)
    names = param_names(PlutusLedgerLanguage.PlutusV3)
    for k in changes:
        assert k in names, k
    return [changes.get(n, defaults[n]) for n in names]


def devnet_v3_cheaper_add() -> list[int]:
    """The devnet's own V3 parameters with ``addInteger``'s CPU intercept lowered."""
    params = list(F.original_pparams().cpp_cost_models.valid[V3].params)
    i = param_names(PlutusLedgerLanguage.PlutusV3).index("addInteger-cpu-arguments-intercept")
    params[i] = 1_000
    return params


#: Protocol-parameter variants of the snapshot: (major protocol version, cost models).
VARIANTS: dict[str, tuple[int | None, Callable[[], dict] | None]] = {
    "pv10": (None, None),
    "pv11": (11, lambda: {V3: v3_params()}),
    "no_v1": (None, lambda: {V1: None}),
    "cheaper_add": (None, lambda: {V3: devnet_v3_cheaper_add()}),
}


# --- building transactions -----------------------------------------------------------


@dataclass
class Use:
    """One script the transaction runs: spend ``name``'s output, or mint with ``script``."""

    script: F.Script
    spend: str | None = None
    ex_units: tuple[int, int] = EX
    #: ``False`` leaves the script without a redeemer (UTXOW's ``MissingRedeemers``).
    redeemer: bool = True
    #: The script comes from the reference script of :data:`REF_IN`'s output, not the
    #: witnesses (``getBabbageScriptsProvided``, Babbage/UTxO.hs:136-166): that output
    #: is a reference input or, with :attr:`holder_spent`, a spent input.
    via_reference: bool = False
    holder_spent: bool = False
    #: Certify instead of mint: register the script's stake credential with the key
    #: deposit (``ConwayRegCert cred (SJust deposit)``, which needs the script's
    #: witness, Conway/TxCert.hs:808-830).
    certify: bool = False
    #: The spent script output is also a reference input (PV 11: the V3 translation's
    #: ``checkReferenceInputsNotDisjointFromInputs``, Conway/TxInfo.hs:512).
    also_referenced: bool = False


def tx(
    snap: F.Snapshot,
    uses: list[Use],
    *,
    is_valid: bool = True,
    extra_outputs: Sequence[tuple[bytes, int]] = (),
    extra_body: dict[int, object] | None = None,
    extra_reference_inputs: Sequence[TxIn] = (),
) -> bytes:
    spends = [u for u in uses if u.spend is not None]
    mints = [u for u in uses if u.spend is None and not u.certify]
    certifies = [u for u in uses if u.certify]
    deposit = int(snap.pparams.cpp_key_deposit.un_compact_coin)
    certs = [[7, [1, u.script.hash], deposit] for u in certifies]
    holders = [REF_IN[u.script.hash] for u in uses if u.via_reference and u.holder_spent]
    inputs = [KEY_IN] + [SPEND_IN[u.spend] for u in spends] + holders
    order = sorted(inputs, key=lambda t: (bytes(t.transaction_id), int(t.index)))
    policies = sorted({u.script.hash for u in mints})
    mint = {pid: {b"t": 1} for pid in policies}
    redeemers = (
        [
            F.Redeemer(SPEND, order.index(SPEND_IN[u.spend]), UNIT, u.ex_units)
            for u in spends
            if u.redeemer
        ]
        + [
            F.Redeemer(MINT, policies.index(u.script.hash), UNIT, u.ex_units)
            for u in mints
            if u.redeemer
        ]
        + [F.Redeemer(CERT, i, UNIT, u.ex_units) for i, u in enumerate(certifies) if u.redeemer]
    )
    datums = [DATUM] if any(u.script.language != V3 for u in spends) else []
    total = 100 * F.ADA + SCRIPT_COIN * len(spends) + 10 * F.ADA * len(holders)
    extra = list(extra_outputs)
    change = total - FEE - sum(c for _, c in extra) - deposit * len(certs)
    outs = [F.tx_out(F.KEY.address, change, multi_asset=mint or None)]
    outs += [raw for raw, _ in extra]
    scripts = list({u.script.hash: u.script for u in uses if not u.via_reference}.values())
    reference_inputs = [
        REF_IN[u.script.hash] for u in uses if u.via_reference and not u.holder_spent
    ]
    reference_inputs += [SPEND_IN[u.spend] for u in spends if u.also_referenced]
    reference_inputs += list(extra_reference_inputs)
    spec = F.TxSpec(
        inputs=inputs,
        outputs=outs,
        fee=FEE,
        collateral=[COLL_IN],
        mint=mint,
        scripts=scripts,
        datums=datums,
        redeemers=redeemers,
        is_valid=is_valid,
        reference_inputs=reference_inputs,
        extra_body={**({4: certs} if certs else {}), **dict(extra_body or {})},
        reference_script_languages={u.script.language for u in uses if u.via_reference},
    )
    return F.build_tx(spec, snap.pparams)


def exact_budget(snap: F.Snapshot, script: F.Script) -> tuple[int, int]:
    """Vibe's counting-mode budget of a script that ignores its context (``WORK``)."""
    built = tx(snap, [Use(script)])
    pwcs = collect_plutus_scripts_with_context(
        epoch_info(), SYSTEM_START, snap.pparams, F.conway_tx(built), snap.state_utxo
    )
    assert isinstance(pwcs, tuple), pwcs
    (pwc,) = pwcs
    _, spent = evaluate_script_counting(
        PlutusLedgerLanguage.PlutusV3,
        int(pwc.protocol_version),
        VerboseMode.Quiet,
        get_cost_model_evaluation_context(pwc.cost_model),
        pwc.script.decoded,
        legacy_plutus_args_to_data(pwc.args),
    )
    assert isinstance(spent, Budget), spent
    return spent.memory, spent.cpu
