"""Plutus phase 2 (UTXOS) through the 11.2.4 ledger's ``applyTx``, at PV 10 and PV 11, frozen.

Module m7.4.9b (VNODE-497; findings LTX-5, LTX-12, PLU-1, PLU-M1). The evidence that
vibe's UTXOS, with the real phase-2 evaluator, judges Plutus transactions as Haskell
does: which ``IsValid`` flag a script verdict must carry, what an ``IsValid False``
transaction does to the UTxO (collateral spent, collateral return created), and the
``CollectErrors`` the context collection gives.

The set-up state is module m7.4.9a's (:mod:`vibe.tools.oracle.utxos_vectors`): the
devnet-conway snapshot (tests/conformance/vectors/ledger/devnet-conway/, tip slot 1349)
edited by :func:`vibe.tools.oracle.deleg_pool_vectors.setup_nes` at the protocol
version, with three outputs of the ``pay`` key at ``FUND_TXID``: the funding output
``#0``, and two collateral outputs, ``#1`` (10 ADA) and ``#2`` (2 ADA). It is built once
per protocol version (10.0 and 11.0), and once more per version with the PlutusV1 cost
model removed from the current parameters (``no-v1-cost-model``: the only way to reach
``NoCostModel``, Alonzo/Plutus/Evaluate.hs:158). The ledger oracle ticks each state to
the mempool's slot (1350) and applies each case's transaction to it, independently
(``applyTx``, ``WhetherToIntervene = Intervene``).

Every transaction spends ``#0``, mints one token of ``vibe`` under each of its Plutus
minting policies (``PlutusPurpose`` ``ConwayMinting``, redeemer ``I 0`` with
:data:`~vibe.tools.oracle.utxos_vectors.SCRIPT_EX_UNITS`), pays the tokens and 2 ADA to
the ``pay`` key and the change back, and pledges collateral from ``#1`` or ``#2``. No
validity interval: the TxInfo's ``POSIXTimeRange`` is ``always``, so the epoch info and
system start are never read. The scripts (:data:`SCRIPTS`) are flat-encoded UPLC
programs: one that returns unit and one that errors, per language. The cases
(:data:`CASES`) cover:

* a failing script with ``IsValid True``: ``ValidationTagMismatch Phase2Valid
  (FailedUnexpectedly …)`` (Babbage/Rules/Utxos.hs:139-155, ``expectScriptsToPass``);
* a failing script with ``IsValid False``: accepted, the collateral spent, the
  collateral return created at ``TxIn txId (length outputs)``
  (``Babbage.updateUTxOState``, Babbage/Rules/Utxo.hs:464-500), with and without a
  collateral return and with and without a declared total collateral;
* a passing script with ``IsValid False``: ``ValidationTagMismatch Phase2Invalid
  PassedUnexpectedly`` (Utxos.hs:193-215, ``babbageEvalScriptsTxInvalid``);
* a passing script with ``IsValid True``: accepted, the body's inputs and outputs;
* Plutus V1, V2 and V3 scripts for each of the above;
* ``CollectErrors``: a policy with no redeemer (``NoRedeemer``, with UTXOW's
  ``MissingRedeemers``) and a missing cost model (``NoCostModel PlutusV1``, under both
  flags); and a policy whose script is not attached, where 11.2.4's collection drops
  the unresolved script (``resolveNeededPlutusScriptsWithPurpose``,
  Alonzo/Plutus/Evaluate.hs:83-119) so only UTXOW's ``MissingScriptWitnessesUTXOW``
  remains: ``NoWitness`` is never built at the pin.

Frozen under tests/conformance/vectors/ledger/utxos-phase2/: one ``pre.<setup>.nes.cbor``
per set-up state (the ticked state's ``NewEpochState``), ``cases.jsonl`` (per case and
protocol version: the transaction, the verdict, the ``ApplyTxErr`` CBOR and text, and
for an accepted case the post state's six ``UTxOState`` fields as bytes, the UTxO diff
(consumed inputs, produced entries) and the fee pot, deposit pot and donation) and
``meta.json`` (the oracle image, the files' SHA-256). The offline test
tests/conformance/test_utxos_phase2_matches_haskell.py runs vibe's UTXOW, UTXO and
UTXOS library path on the same states.

Usage (needs the oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.utxos_phase2_vectors --run     # compute and freeze
    python -m vibe.tools.oracle.utxos_phase2_vectors --check   # recompute, compare bytes
    python -m vibe.tools.oracle.utxos_phase2_vectors --check --set review

A second set, ``--set review`` (:data:`REVIEW_CASES`, added by the m7.4.9b review),
frozen under tests/conformance/vectors/ledger/utxos-phase2-review/ over the same set-up
states: two failing scripts under ``IsValid True`` (the order of ``FailedUnexpectedly``),
and an earlier UTXOW failure (no vkey witness) with a failing script, a passing
script under ``IsValid False`` and a missing cost model, where ``whenFailureFree``
skips the evaluation and the collect check still reports; and two ``CollectErrors``
orders (``merge`` computes nothing after the first failure, and conses every
``NoRedeemer`` in front).
"""

from __future__ import annotations

import argparse
import dataclasses as dc
import hashlib
import json
import shutil
import sys
import tempfile
import zlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from vibe.tools.oracle import deleg_pool_vectors as dp
from vibe.tools.oracle import utxos_vectors as uv
from vibe.tools.oracle.deleg_pool_vectors import sign as dp_sign

REPO = dp.REPO
VECTORS = dp.LEDGER / "utxos-phase2"
META = VECTORS / "meta.json"
REVIEW_VECTORS = dp.LEDGER / "utxos-phase2-review"
PVS = (10, 11)
SETUPS = ("base", "no-v1-cost-model")
SLOT = 1350

#: ``(script language tag, PlutusBinary)``: the CBOR byte string around the flat program,
#: as ``uplc.tools.flatten`` writes it. The language tag is ``hashScript``'s prefix
#: (``PlutusV1`` 1, ``PlutusV2`` 2, ``PlutusV3`` 3; Cardano.Ledger.Plutus.Language).
#: V1 and V2 minting policies take two arguments (redeemer, context) and any result
#: passes; a V3 policy takes the context and must return ``()`` (``BuiltinUnit``).
SCRIPTS: dict[str, tuple[int, bytes]] = {
    # (program 1.0.0 (lam r (lam c (con unit ()))))
    "v1-pass": (1, bytes.fromhex("46010000224981")),
    # (program 1.0.0 (lam r (lam c (error))))
    "v1-fail": (1, bytes.fromhex("450100002261")),
    "v2-pass": (2, bytes.fromhex("46010000224981")),
    "v2-fail": (2, bytes.fromhex("450100002261")),
    # (program 1.1.0 (lam c (con unit ())))
    "v3-pass": (3, bytes.fromhex("450101002499")),
    # (program 1.1.0 (lam c (error)))
    "v3-fail": (3, bytes.fromhex("450101002601")),
    # (program 1.0.0 (lam c (con unit ()))): the M7.4.21 corpus's PlutusV3 script
    # (packages/vibe-tools/src/vibe/tools/conformance/tx_corpus_gen.py, PLUTUS_V3, on
    # m7.4.21-unit-corpus), a second passing V3 policy with another hash.
    "v3-pass-b": (3, bytes.fromhex("450100002499")),
}
#: Witness-set keys of the Plutus script lists (``AlonzoTxWits``, Alonzo/TxWits.hs:628-785).
_WITS_KEY = {1: 3, 2: 6, 3: 7}


def script_hash(name: str) -> bytes:
    """``hashScript``: Blake2b-224 of the language tag and the ``PlutusBinary``."""
    tag, binary = SCRIPTS[name]
    return hashlib.blake2b(bytes([tag]) + binary, digest_size=28).digest()


def _languages(names: Sequence[str]) -> list[Any]:
    from vibe.cardano.ledger.core.plutus.language import Language

    return sorted({Language(SCRIPTS[n][0] - 1) for n in names})


def _redeemers(indices: Sequence[int]) -> bytes:
    """``{[1, ix]: [0, [mem, steps]]}``: mint redeemers ``I 0`` (the map format)."""
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder

    e = Encoder(Version(11))
    e.encode_map_len(len(indices))
    mem, steps = uv.SCRIPT_EX_UNITS
    for ix in indices:
        e.encode_list_len(2), e.encode_word(1), e.encode_word(ix)
        (
            e.encode_list_len(2),
            e.encode_word(0),
            e.encode_list_len(2),
            e.encode_word(mem),
            e.encode_word(steps),
        )
    return e.result()


def _script_data_hash(pp: Any, redeemers: bytes, langs: Sequence[Any]) -> bytes:
    """``hashScriptIntegrity`` of the redeemers, no datums and the languages' views
    (``mkScriptIntegrity``, Alonzo/Tx.hs:454-471; ``getLanguageView``,
    Alonzo/PParams.hs:554-573: a language without a cost model has a ``null`` view).
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.eras.alonzo.script_integrity import (
        get_language_view,
        hash_script_integrity,
    )

    views = [
        get_language_view(pp.cpp_protocol_version.major, pp.cpp_cost_models, la) for la in langs
    ]
    return bytes(hash_script_integrity(redeemers, None, views, era_version=Version(9)))


def build_tx(case: dict[str, Any], pp: Any) -> bytes:
    """A case's transaction: ``[body, wits, is_valid, null]``, signed by ``pay``.

    ``case`` keys: ``mints`` (script names, one token each), ``no_redeemer`` and
    ``unattached`` (script names among ``mints`` left without a redeemer, or without
    the script witness), ``collateral`` (indices of ``FUND_TXID`` outputs),
    ``collateral_return`` and ``total_collateral`` (coins or absent), ``is_valid``,
    and ``unsigned`` (no ``pay`` vkey witness: UTXOW's ``MissingVKeyWitnessesUTXOW``).
    Fee, output coin and budgets are module m7.4.9a's
    (:data:`~vibe.tools.oracle.utxos_vectors.SCRIPT_FEE`, ``OUT_COIN``).
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder

    mints = case["mints"]
    policies = sorted(script_hash(n) for n in mints)
    by_hash = {script_hash(n): n for n in mints}
    no_rdmr = set(case.get("no_redeemer", []))
    unattached = set(case.get("unattached", []))
    attached = [n for n in mints if n not in unattached]
    indices = [ix for ix, h in enumerate(policies) if by_hash[h] not in no_rdmr]
    redeemers = _redeemers(indices)
    fee = uv.SCRIPT_FEE
    change = dp.FUNDS - fee - uv.OUT_COIN

    def value(e: Encoder, coin: int) -> None:
        e.encode_list_len(2), e.encode_word(coin), e.encode_map_len(len(policies))
        for h in policies:
            e.encode_bytes(h), e.encode_map_len(1), e.encode_bytes(uv.ASSET), e.encode_word(1)

    b = Encoder(Version(11))
    fields: list[tuple[int, Any]] = [
        (
            0,
            lambda e: (
                e.encode_tag(258),
                e.encode_list_len(1),
                e.encode_list_len(2),
                e.encode_bytes(dp.FUND_TXID),
                e.encode_word(0),
            ),
        ),
        (
            1,
            lambda e: (
                e.encode_list_len(2),
                e.encode_list_len(2),
                e.encode_bytes(dp.pay_address()),
                e.encode_word(change),
                e.encode_list_len(2),
                e.encode_bytes(dp.pay_address()),
                value(e, uv.OUT_COIN),
            ),
        ),
        (2, lambda e: e.encode_word(fee)),
        (
            9,
            lambda e: (
                e.encode_map_len(len(policies)),
                *[
                    (
                        e.encode_bytes(h),
                        e.encode_map_len(1),
                        e.encode_bytes(uv.ASSET),
                        e.encode_word(1),
                    )
                    for h in policies
                ],
            ),
        ),
        (11, lambda e: e.encode_bytes(_script_data_hash(pp, redeemers, _languages(attached)))),
    ]
    coll = case["collateral"]
    fields.append(
        (
            13,
            lambda e: (
                e.encode_tag(258),
                e.encode_list_len(len(coll)),
                *[
                    (e.encode_list_len(2), e.encode_bytes(dp.FUND_TXID), e.encode_word(ix))
                    for ix in coll
                ],
            ),
        )
    )
    if case.get("collateral_return") is not None:
        fields.append(
            (
                16,
                lambda e: (
                    e.encode_list_len(2),
                    e.encode_bytes(dp.pay_address()),
                    e.encode_word(case["collateral_return"]),
                ),
            )
        )
    if case.get("total_collateral") is not None:
        fields.append((17, lambda e: e.encode_word(case["total_collateral"])))
    b.encode_map_len(len(fields))
    for k, enc in fields:
        b.encode_word(k)
        enc(b)
    body = b.result()
    txid = hashlib.blake2b(body, digest_size=32).digest()

    scripts_by_key: dict[int, list[bytes]] = {}
    for n in sorted(attached, key=script_hash):
        tag, binary = SCRIPTS[n]
        scripts_by_key.setdefault(_WITS_KEY[tag], []).append(binary)
    t = Encoder(Version(11))
    t.encode_list_len(4)
    t.encode_pre_encoded(body)
    wits: list[tuple[int, Any]] = [(5, lambda e: e.encode_pre_encoded(redeemers))]
    if not case.get("unsigned"):
        wits.append(
            (
                0,
                lambda e: (
                    e.encode_tag(258),
                    e.encode_list_len(1),
                    e.encode_list_len(2),
                    e.encode_bytes(dp.vkey("pay")),
                    e.encode_bytes(dp_sign("pay", txid)),
                ),
            )
        )
    for key, scripts in scripts_by_key.items():
        wits.append(
            (
                key,
                lambda e, s=scripts: (
                    e.encode_tag(258),
                    e.encode_list_len(len(s)),
                    *[e.encode_bytes(x) for x in s],
                ),
            )
        )
    wits.sort(key=lambda kv: kv[0])
    t.encode_map_len(len(wits))
    for k, enc in wits:
        t.encode_word(k)
        enc(t)
    t.encode_bool(case.get("is_valid", True)), t.encode_null()
    return t.result()


# -- the cases ------------------------------------------------------------------------------

_RET = {
    "collateral": [1],
    "collateral_return": uv.COLL_RETURN,
    "total_collateral": uv.COLL1 - uv.COLL_RETURN,
}
_PLAIN = {"collateral": [2]}


def _matrix(lang: str) -> list[tuple[str, dict[str, Any]]]:
    """The script verdict against the flag, for one language."""
    return [
        (f"{lang}-pass-valid", {"mints": [f"{lang}-pass"], "is_valid": True, **_PLAIN}),
        (f"{lang}-pass-invalid", {"mints": [f"{lang}-pass"], "is_valid": False, **_RET}),
        (f"{lang}-fail-valid", {"mints": [f"{lang}-fail"], "is_valid": True, **_RET}),
        (f"{lang}-fail-invalid", {"mints": [f"{lang}-fail"], "is_valid": False, **_RET}),
    ]


#: ``(name, setup, case)``.
CASES: list[tuple[str, str, dict[str, Any]]] = [
    *[(n, "base", c) for lang in ("v1", "v2", "v3") for n, c in _matrix(lang)],
    # The collateral shapes, under a failing V3 script and IsValid False.
    ("v3-fail-invalid-no-return", "base", {"mints": ["v3-fail"], "is_valid": False, **_PLAIN}),
    (
        "v3-fail-invalid-total-only",
        "base",
        {"mints": ["v3-fail"], "is_valid": False, "collateral": [2], "total_collateral": uv.COLL2},
    ),
    (
        "v3-fail-invalid-return-no-total",
        "base",
        {
            "mints": ["v3-fail"],
            "is_valid": False,
            "collateral": [1],
            "collateral_return": uv.COLL_RETURN,
        },
    ),
    # IsValid True: the collateral return is not created.
    ("v3-pass-valid-return", "base", {"mints": ["v3-pass"], "is_valid": True, **_RET}),
    # Two scripts, one failing: only the failing one is reported.
    ("v3-mixed-valid", "base", {"mints": ["v3-pass", "v3-fail"], "is_valid": True, **_RET}),
    # CollectErrors.
    (
        "c-no-redeemer",
        "base",
        {
            "mints": ["v3-pass", "v3-pass-b"],
            "no_redeemer": ["v3-pass-b"],
            "is_valid": True,
            **_RET,
        },
    ),
    (
        "c-unattached-script",
        "base",
        {"mints": ["v3-pass", "v3-pass-b"], "unattached": ["v3-pass-b"], "is_valid": True, **_RET},
    ),
    (
        "c-no-cost-model-valid",
        "no-v1-cost-model",
        {"mints": ["v1-pass"], "is_valid": True, **_RET},
    ),
    (
        "c-no-cost-model-invalid",
        "no-v1-cost-model",
        {"mints": ["v1-pass"], "is_valid": False, **_RET},
    ),
]


#: The second set, ``--set review`` (:data:`REVIEW_VECTORS`), added by the m7.4.9b
#: adversarial review: the cases whose difference the first set cannot see. Same set-up
#: states (the first set's ``pre.*.nes.cbor``, checked equal on every run), so it holds
#: only ``cases.jsonl`` and ``meta.json``.
REVIEW_CASES: list[tuple[str, str, dict[str, Any]]] = [
    # Two failing scripts: FailedUnexpectedly lists both,
    # in collection order (the minting policies' map order).
    (
        "v13-two-fail-valid",
        "base",
        {"mints": ["v1-fail", "v3-fail"], "is_valid": True, **_RET},
    ),
    # An earlier (UTXOW) failure: UTXOS's collect check still runs (a Predicate), but
    # the scripts are not evaluated (``when2Phase $ whenFailureFree``, Babbage/Rules/
    # Utxos.hs:145-146 and 208-209; small-steps passes isAlreadyFailing down, Extended.hs
    # runClause SubTrans), so no ValidationTagMismatch under either flag.
    (
        "w-unsigned-fail-valid",
        "base",
        {"mints": ["v3-fail"], "is_valid": True, "unsigned": True, **_RET},
    ),
    (
        "w-unsigned-pass-invalid",
        "base",
        {"mints": ["v3-pass"], "is_valid": False, "unsigned": True, **_RET},
    ),
    (
        "w-unsigned-no-cost-model",
        "no-v1-cost-model",
        {"mints": ["v1-pass"], "is_valid": True, "unsigned": True, **_RET},
    ),
    # ``merge`` (Alonzo/Plutus/Evaluate.hs:169-184) over two scripts. The needed order is
    # the policies' (v3-pass, v1-pass, v3-pass-b by hash). After a NoRedeemer nothing is
    # computed for a later script with a redeemer (no NoCostModel); a NoRedeemer after a
    # NoCostModel is consed in front of it.
    (
        "c-no-redeemer-then-no-cost-model",
        "no-v1-cost-model",
        {
            "mints": ["v3-pass", "v1-pass"],
            "no_redeemer": ["v3-pass"],
            "is_valid": True,
            **_RET,
        },
    ),
    (
        "c-no-cost-model-then-no-redeemer",
        "no-v1-cost-model",
        {
            "mints": ["v1-pass", "v3-pass-b"],
            "no_redeemer": ["v3-pass-b"],
            "is_valid": True,
            **_RET,
        },
    ),
]


# -- the set-up states ------------------------------------------------------------------------


def _drop_v1_cost_model(nes: Any) -> Any:
    """``nes`` with the PlutusV1 cost model removed from ``cgsCurPParams``."""
    from vibe.cardano.ledger.core.plutus.cost_models import CostModels
    from vibe.cardano.ledger.core.plutus.language import Language
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state

    es = nes.nes_es
    us = es.es_l_state.ls_utxo_state
    pp = cur_pparams_epoch_state(es)
    cms = pp.cpp_cost_models
    valid = {k: v for k, v in cms.valid.items() if k != Language.PlutusV1}
    pp2 = dc.replace(pp, cpp_cost_models=CostModels(valid=valid, unknown=cms.unknown))
    pp_bytes = pp2.to_cbor()
    if ConwayPParams.from_cbor(pp_bytes, 11) != pp2:
        raise ValueError("ConwayPParams does not round-trip")
    from vibe.tools.oracle.gov_state_edit import gov_state_bytes, gov_state_from_bytes

    raw = gov_state_bytes(us.utxos_gov_state)
    gov2 = gov_state_from_bytes(dp._splice_cur_pparams(raw, pp_bytes))
    ls2 = dc.replace(es.es_l_state, ls_utxo_state=dc.replace(us, utxos_gov_state=gov2))
    return dc.replace(nes, nes_es=dc.replace(es, es_l_state=ls2))


def write_setup_snapshot(src: Path, dst: Path, pv: int, setup: str) -> Path:
    """The set-up snapshot of ``setup`` at ``pv``.

    ``base`` is :func:`vibe.tools.oracle.deleg_pool_vectors.write_setup_snapshot` with
    m7.4.9a's collateral outputs. ``no-v1-cost-model`` is the same code with one more
    edit, copied from it (deleg_pool_vectors.py, ``write_setup_snapshot``): the state
    and tables files must round-trip, the checksum is recomputed.
    """
    extra = uv._extra_outputs("base")
    if setup == "base":
        return dp.write_setup_snapshot(src, dst, pv, extra)
    if setup != "no-v1-cost-model":
        raise ValueError(setup)
    from vibe.cardano.consensus.ledger.tables import InMemoryUTxOTables, iter_tables
    from vibe.cardano.consensus.shelley.snapshot_codec import (
        decode_snapshot_state,
        decode_snapshot_tables,
        encode_snapshot_state,
        encode_snapshot_tables,
    )
    from vibe.cardano.core_types import TxId, TxIn
    from vibe.cardano.ledger.core.tx_out import mk_tx_out

    data = (src / "state").read_bytes()
    st = decode_snapshot_state(data)
    if encode_snapshot_state(st) != data:
        raise ValueError(f"{src}: the state file does not round-trip")
    cur = st.ledger_state.current
    sls = cur.current_state
    nes = _drop_v1_cost_model(dp.setup_nes(sls.shelley_ledger_state, pv))
    sls2 = dc.replace(sls, shelley_ledger_state=nes)
    ledger = dc.replace(st.ledger_state, current=dc.replace(cur, current_state=sls2))
    new = encode_snapshot_state(dc.replace(st, ledger_state=ledger))
    tdata = (src / "tables").read_bytes()
    tables = decode_snapshot_tables(st.ledger_state, tdata)
    if encode_snapshot_tables(st.ledger_state, tables) != tdata:
        raise ValueError(f"{src}: the tables file does not round-trip")
    entries = dict(iter_tables(tables))
    entries[TxIn(TxId(dp.FUND_TXID), 0)] = mk_tx_out(dp.pay_address(), dp.FUNDS)
    for ix, (addr, coin) in enumerate(extra, start=1):
        entries[TxIn(TxId(dp.FUND_TXID), ix)] = mk_tx_out(addr, coin)
    tnew = encode_snapshot_tables(ledger, InMemoryUTxOTables(entries))
    out = dst / src.name
    out.mkdir(parents=True)
    (out / "state").write_bytes(new)
    (out / "tables").write_bytes(tnew)
    meta = json.loads((src / "meta").read_text())
    meta["checksum"] = zlib.crc32(f"{zlib.crc32(new)}{zlib.crc32(tnew)}".encode())
    (out / "meta").write_text(json.dumps(meta))
    return out


def pre_name(pv: int, setup: str) -> str:
    return f"pre.pv{pv}.{setup}.nes.cbor"


# -- the UTxO diff ----------------------------------------------------------------------------


def utxo_entries(utxo_field: bytes) -> dict[str, str]:
    """The ``UTxO`` field (``Map TxIn TxOut``, both MemPack'ed byte strings) as hex pairs."""
    import cbor2

    m = cbor2.loads(utxo_field)
    if not isinstance(m, dict):
        raise TypeError("the UTxO field is a map")
    return {bytes(k).hex(): bytes(v).hex() for k, v in m.items()}


def _coin(field: bytes) -> int:
    import cbor2

    v = cbor2.loads(field)
    if not isinstance(v, int):
        raise TypeError("a coin field is an integer")
    return v


def utxo_diff(pre_fields: Sequence[bytes], post_fields: Sequence[bytes]) -> dict[str, Any]:
    """Consumed inputs, produced entries, and the fee pot, deposit pot and donation after."""
    a, b = utxo_entries(pre_fields[0]), utxo_entries(post_fields[0])
    return {
        "consumed": sorted(k for k in a if k not in b),
        "produced": {k: v for k, v in sorted(b.items()) if a.get(k) != v},
        "fees": _coin(post_fields[2]),
        "deposited": _coin(post_fields[1]),
        "donation": _coin(post_fields[5]),
    }


# -- the oracle run ---------------------------------------------------------------------------


def compute(
    image: str | None = None,
    cases: list[tuple[str, str, dict[str, Any]]] | None = None,
) -> tuple[dict[str, bytes], list[dict[str, Any]], str, object]:
    """``(pre states by file name, rows, image id, target)`` of ``cases`` (default :data:`CASES`)."""
    if cases is None:
        cases = CASES
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle, require_freezable

    fixture = dp.FIXTURE
    snap = fixture / "snapshot" / json.loads((fixture / "chain.json").read_text())["snapshot"]
    cfg = str((fixture / "env/configuration.yaml").resolve())
    work = Path(tempfile.mkdtemp(prefix="vibe-utxos-phase2-"))
    kw = {} if image is None else {"image": image}
    pres: dict[str, bytes] = {}
    rows: list[dict[str, Any]] = []
    try:
        with SubprocessLedgerOracle(
            mounts=[str(fixture.resolve()), str(work.resolve())], **kw
        ) as oracle:
            for pv in PVS:
                for setup in SETUPS:
                    path = write_setup_snapshot(snap, work / f"pv{pv}-{setup}", pv, setup)
                    s = oracle.load_snapshot(str(path.resolve()), cfg)
                    t = oracle.tick(s)
                    pre = bytes.fromhex(str(oracle.digests_detailed(t, nes=True)["nes_cbor"]))
                    pres[pre_name(pv, setup)] = pre
                    pre_fields = uv.utxo_state_fields(pre)
                    pp = cur_pparams_epoch_state(
                        nes_codec.decode_new_epoch_state(pre, nes_codec.CONWAY).nes_es
                    )
                    for name, case_setup, case in cases:
                        if case_setup != setup:
                            continue
                        tx = build_tx(case, pp)
                        a = oracle.apply_tx_detailed(t, tx, intervene=True)
                        row: dict[str, Any] = {
                            "name": name,
                            "pv": pv,
                            "setup": setup,
                            "case": case,
                            "tx": tx.hex(),
                            "accepted": a.accepted,
                            "stage": a.stage,
                            "era_err_text": a.era_err_text,
                            "err_cbor": None if a.err_cbor is None else a.err_cbor.hex(),
                        }
                        if a.accepted:
                            assert a.state_id is not None
                            post = bytes.fromhex(
                                str(oracle.digests_detailed(a.state_id, nes=True)["nes_cbor"])
                            )
                            post_fields = uv.utxo_state_fields(post)
                            row["post_utxo_state"] = [f.hex() for f in post_fields]
                            row["diff"] = utxo_diff(pre_fields, post_fields)
                            oracle.drop_state(a.state_id)
                        rows.append(row)
                    oracle.drop_state(t)
                    oracle.drop_state(s)
            iid = oracle.image_id
            target = oracle.version().get("target")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return pres, rows, require_freezable(iid), target


#: ``--set``: the vector directory and its cases.
SETS: dict[str, tuple[Path, list[tuple[str, str, dict[str, Any]]]]] = {
    "base": (VECTORS, CASES),
    "review": (REVIEW_VECTORS, REVIEW_CASES),
}


def _rows_bytes(rows: list[dict[str, Any]]) -> bytes:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--run", action="store_true", help="compute every case and freeze it")
    g.add_argument("--check", action="store_true", help="recompute and compare with the vectors")
    p.add_argument("--image", help="oracle image (default: VIBE_LEDGER_ORACLE_IMAGE or the pin)")
    p.add_argument("--set", choices=sorted(SETS), default="base", help="the vector set")
    args = p.parse_args(argv)
    vectors, cases = SETS[args.set]
    pres, rows, iid, target = compute(args.image, cases)
    if args.set == "base":
        files = {**pres, "cases.jsonl": _rows_bytes(rows)}
    else:  # the review set reuses the first set's set-up states
        stale = [f for f, data in pres.items() if (VECTORS / f).read_bytes() != data]
        if stale:
            raise SystemExit(f"the set-up states differ from the first set's: {stale}")
        files = {"cases.jsonl": _rows_bytes(rows)}
    meta_path = vectors / "meta.json"
    if args.check:
        bad = [f for f, data in files.items() if (vectors / f).read_bytes() != data]
        meta = json.loads(meta_path.read_text())
        print(f"{len(rows)} rows; image {iid} (frozen with {meta['oracle']['image_id']})")
        if bad:
            print("differ:", *bad, sep="\n  ")
            return 1
        print("every vector agrees")
        return 0
    if vectors.exists():
        raise SystemExit(f"{vectors.relative_to(REPO)} exists: frozen vectors are never rewritten")
    vectors.mkdir(parents=True)
    for f, data in files.items():
        (vectors / f).write_bytes(data)
    summary = {
        f"pv{pv}": {
            "accepted": sum(r["accepted"] for r in rows if r["pv"] == pv),
            "rejected": sum(not r["accepted"] for r in rows if r["pv"] == pv),
        }
        for pv in PVS
    }
    meta = {
        "oracle": {"image_id": iid, "target": target},
        "fixture": str(dp.FIXTURE.relative_to(REPO)),
        "pvs": list(PVS),
        "setups": list(SETUPS),
        "slot": SLOT,
        "cases": [name for name, _, _ in cases],
        "summary": summary,
        "sha256": {f: hashlib.sha256(data).hexdigest() for f, data in files.items()},
    }
    if args.set != "base":
        meta["setup_states"] = {
            f: hashlib.sha256(data).hexdigest() for f, data in sorted(pres.items())
        }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    print(f"froze {len(rows)} rows into {vectors.relative_to(REPO)}: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
