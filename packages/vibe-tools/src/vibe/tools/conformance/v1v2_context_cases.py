"""PlutusV1/V2 transaction-context errors as corpus cases (module M7.5.9d, VNODE-571).

The conformance audit's gap G6: seven ``ContextError`` outcomes of the V1/V2 script
context had no Haskell answer (rows tx-utxo-31b, 31c, 31h, 31i, 31k, 31l, 31m), and the
order of 31i against 31j and 31k was open. These cases are signed Conway transactions
on the gate corpus's derived devnet states (PV 10 and 11,
:func:`vibe.tools.conformance.tx_corpus.derive_snapshot`), built with its keys and
planted outputs (:mod:`vibe.tools.conformance.tx_corpus_gen`), each carrying a PlutusV1
or PlutusV2 script (a few PlutusV3 ones are contrasts). Haskell judges them with the
pinned ledger oracle's ``applyTx`` (e7), as for
:mod:`vibe.tools.conformance.scripts_provided_cases`; vibe's mempool is compared on the
frozen answers (``tests/conformance/differential/tx/test_v1v2_context_haskell.py``).

Haskell sites (cardano-ledger 8af7a3a9, ``eras/<era>/impl/src/Cardano/Ledger/<Era>/``):

* ``Conway/TxInfo.hs:375-404`` ``guardConwayFeaturesForPlutusV1V2``, run first by both
  V1/V2 ``toPlutusTxInfo`` (:420-454, :457-494): non-empty voting procedures (31j),
  proposals (31k), a non-zero donation (31l), a current treasury value (31m), in that
  order;
* then the validity interval, the inputs and the reference inputs
  (``Alonzo/Plutus/TxInfo.hs:321`` ``transLookupTxOut``, 31b), the outputs (V1:
  ``Conway/TxInfo.hs:340``; V2/V3: ``Babbage/TxInfo.hs:156``; a Byron address is 31c),
  the certificates (``Alonzo/Plutus/TxInfo.hs:460`` ``transTxCertCommon``, 31h);
* only after the ``TxInfo``, ``mkPlutusWithContext`` (``Alonzo/Plutus/TxInfo.hs:115-130``)
  translates the script's own purpose (``transPlutusPurpose``, :478, 31i). A voting or
  proposing purpose needs a voting procedure or a proposal in the same body, so by this
  reading 31i is never the answer for V1/V2: the guard (31j/31k) answers first. The
  ``*_script_drep_vote*`` and ``*_script_proposal`` cases put that reading to Haskell.

Each case is valid apart from what its name says (and what that drags in: an unknown
input is also ``BadInputsUTxO``; a script DRep that is not registered is also a GOV
failure; a proposal policy that is not the constitution's guardrail is
``InvalidPolicyHash``). Haskell's verdict, not the name, is the expected answer.

Two steps, so the inputs can be reviewed before any Haskell runs:

* ``--write-inputs`` writes :data:`CASES` (one row per case, no verdict) and
  :data:`INPUTS_META` (the manifest: seed, sources, the corpus pre-states the cases
  are judged on). ``--check-inputs`` rebuilds them and compares bytes (no oracle).
* ``--freeze`` (needs the pinned image, infra/ledger-oracle/README.md) runs every case
  through ``applyTx`` at PV 10 and 11 and writes :data:`ANSWERS` and :data:`META`;
  ``--check`` recomputes the answers and compares bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from vibe.tools.conformance import tx_corpus, tx_corpus_gen
from vibe.tools.conformance import tx_corpus_gen as g
from vibe.tools.conformance.mutations import Item, array, bstr, cmap, encode, tag, uint

__all__ = [
    "ANSWERS",
    "CASES",
    "IMAGE",
    "INPUTS_META",
    "META",
    "SCRIPTS",
    "Case",
    "build",
    "byron_address",
    "cases",
    "input_rows",
    "names",
]

REPO = tx_corpus.REPO
OUT = REPO / "tests/conformance/vectors/ledger/v1v2-context"
#: The inputs: one row per case (``n``, ``name``, ``lang``, ``rows``, ``haskell``, ``cbor``).
CASES = OUT / "cases.jsonl"
#: The inputs' manifest (no verdict, no image: nothing Haskell wrote).
INPUTS_META = OUT / "inputs.meta.json"
#: Haskell's answers per case and PV, written by ``--freeze``.
ANSWERS = OUT / "answers.jsonl"
#: The answers' provenance (the oracle image ID), written by ``--freeze``.
META = OUT / "meta.json"
IMAGE = "vibe-node/ledger-oracle:11.2.4-e7"
MODULE = "m7.5.9d"
CARD = "VNODE-571"

#: Always-succeeding scripts (``PlutusBinary``: the CBOR byte string of the flat program),
#: the ones packages/vibe-cardano/tests/plutus/ledger/phase2_cases.py flattens with the
#: uplc fork (the live V3 reject battery uses the same bytes). Two arguments for V1/V2
#: (redeemer, context: minting, certifying, voting, proposing), one for V3.
SCRIPTS: dict[str, bytes] = {
    # (program 1.0.0 (lam r (lam ctx (con unit ()))))
    "PlutusV1": bytes.fromhex("46010000224981"),
    # (program 1.0.0 (lam r (lam ctx (con integer 7))))
    "PlutusV2": bytes.fromhex("4701000022480381"),
    # (program 1.1.0 (lam ctx (con unit ())))
    "PlutusV3": bytes.fromhex("450101002499"),
}
#: ``hashScript``'s language tag and the witness-set key of each language (Alonzo
#: ``TxWits.hs``: 3 V1, 6 V2, 7 V3).
LANG_TAG = {"PlutusV1": 1, "PlutusV2": 2, "PlutusV3": 3}
WITNESS_KEY = {"PlutusV1": 3, "PlutusV2": 6, "PlutusV3": 7}
#: The redeemer tags (Conway ``PlutusPurpose`` ``AsIx``): mint 1, cert 2, vote 4, propose 5.
MINT, CERT, VOTE, PROPOSE = 1, 2, 4, 5
#: Every redeemer's budget: far above what the scripts use, far below ``maxTxExUnits``.
EXUNITS = (1_000_000, 500_000_000)
#: The token every minting case mints.
TOKEN = b"v1v2ctx"
#: An input no transaction produced (``TranslationLogicMissingInput``, ``BadInputsUTxO``).
UNKNOWN_TXID = hashlib.blake2b(b"vibe-m7.5.9d/unknown", digest_size=32).digest()
#: The devnet's network magic (``shelley-genesis.json``), carried by the Byron address.
DEVNET_MAGIC = 42


def script_hash(lang: str) -> bytes:
    return g.script_hash(SCRIPTS[lang], LANG_TAG[lang])


def byron_address(name: str, magic: int = DEVNET_MAGIC) -> bytes:
    """A Byron (bootstrap) address on the testnet ``magic``.

    ``[tag 24 (bytes payload), crc32 payload]`` with ``payload = [root, attributes, 0]``
    (cardano-ledger byron ``Address.hs``: the root is Blake2b-224 here, the address type
    0 is ``ATVerKey``; attribute 2 is the network magic, its value the CBOR of the
    ``Word32``). Nobody holds its key: the case only pays to it.
    """
    root = hashlib.blake2b(b"vibe-m7.5.9d/byron/" + name.encode(), digest_size=28).digest()
    attrs = cmap([(uint(2), bstr(encode(uint(magic))))])
    payload = encode(array([bstr(root), attrs, uint(0)]))
    return encode(array([tag(24, bstr(payload)), uint(zlib.crc32(payload))]))


def scred(lang: str) -> Item:
    """``[1, script hash]``: the script credential of ``lang``'s script."""
    return array([uint(1), bstr(script_hash(lang))])


# ---------------------------------------------------------------------------
# Language views and the script integrity hash
# ---------------------------------------------------------------------------


@cache
def _views() -> dict[str, Any]:
    """Each language's ``getLanguageView`` of the corpus state's ``PParams``.

    Raises if the PV 11 state would give another view: the same bytes are judged at both.
    """
    from vibe.cardano.ledger.core.plutus.cost_models import get_language_view
    from vibe.cardano.ledger.core.plutus.language import Language
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state

    pp = cur_pparams_epoch_state(tx_corpus.setup_state(10)[0].nes_es)
    out = {}
    for name in SCRIPTS:
        lang = Language[name]
        view = get_language_view(10, pp.cpp_cost_models, lang)
        if get_language_view(11, pp.cpp_cost_models, lang) != view:
            raise ValueError(f"the {name} language view depends on the protocol version")
        out[name] = view
    return out


def _integrity(d: g.Draft, langs: Sequence[str]) -> bytes:
    """``hashScriptIntegrity`` of the draft's redeemers and the views of ``langs``."""
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.eras.alonzo.script_integrity import hash_script_integrity

    views = _views()
    return bytes(
        hash_script_integrity(
            None if d.redeemers is None else encode(d.redeemers),
            None,
            [views[x] for x in sorted(set(langs))],
            era_version=Version(9),
        )
    )


# ---------------------------------------------------------------------------
# Drafts
# ---------------------------------------------------------------------------


def _scripted(
    rng: Any,
    ctx: tx_corpus_gen.Ctx,
    lang: str,
    purposes: Sequence[tuple[int, int]],
    *,
    mint: bool = True,
) -> g.Draft:
    """One planted key input, a payment, ``lang``'s script in the witnesses, one redeemer
    per ``(tag, index)`` in ``purposes`` (plus the mint's when ``mint``), key collateral
    and the integrity hash. Callers add the field the case is about, then the hash is
    recomputed by :func:`_seal` (it does not cover the body).
    """
    d = g.base(rng, ctx, n_in=1, n_out=1)
    script = SCRIPTS[lang]
    d.wits_extra[WITNESS_KEY[lang]] = g.set_of([bstr(script)])
    ptrs = list(purposes)
    if mint:
        d.mint = {script_hash(lang): {TOKEN: 1}}
        ptrs.insert(0, (MINT, 0))
    mem, steps = EXUNITS
    d.redeemers = cmap(
        [
            (array([uint(t), uint(ix)]), array([uint(0), array([uint(mem), uint(steps)])]))
            for t, ix in sorted(ptrs)
        ]
    )
    d.exunits = (mem * len(ptrs), steps * len(ptrs))
    taken = {i for i in d.inputs if isinstance(i, int)}
    coll = rng.choice([ix for ix in g.KEY_UTXOS if ix not in taken])
    d.fields[13] = g.set_of([g.pin(coll)])
    d.signers.add(g.PLANTED[coll].owner)  # type: ignore[arg-type]
    _seal(d, [lang])
    return d


def _seal(d: g.Draft, langs: Sequence[str]) -> None:
    d.fields[11] = bstr(_integrity(d, langs))


def _sorted_inputs(d: g.Draft, extra: Sequence[Item]) -> None:
    """Add ``extra`` inputs and keep the input set in ``TxIn`` order.

    Planted inputs stay indices, so the change output still counts their coin.
    """

    def key(i: int | Item) -> tuple[bytes, int]:
        it = g.pin(i) if isinstance(i, int) else i
        return (it.children[0].payload, it.children[1].arg)  # type: ignore[return-value]

    d.inputs = sorted([*d.inputs, *extra], key=key)


def _unknown_in() -> Item:
    return array([bstr(UNKNOWN_TXID), uint(0)])


def _byron_out(ctx: tx_corpus_gen.Ctx) -> Item:
    out = g.out_legacy(byron_address("pay"), 0)
    return g.out_legacy(byron_address("pay"), g.min_ada(out, ctx) + 1_000_000)


def _drep_vote(d: g.Draft, ix: int = 0) -> None:
    """``d1`` votes on the seeded action ``G<ix>`` (registered DRep, live action)."""
    d.fields[19] = g._votes([(g._voter("drep", "d1"), g.gaid(ix), 1, None)])
    d.signers.add("d1")


def _info_proposal(rng: Any, d: g.Draft, ctx: tx_corpus_gen.Ctx) -> None:
    d.fields[20] = g.set_of([g._proposal(rng, ctx, array([uint(6)]))])
    d.produced += ctx.gov_deposit


def _donation(d: g.Draft, amount: int = 1_000_000) -> None:
    d.fields[22] = uint(amount)
    d.produced += amount


def _treasury(d: g.Draft, ctx: tx_corpus_gen.Ctx) -> None:
    d.fields[21] = uint(ctx.treasury)


def _certs(d: g.Draft, certs: Sequence[Item]) -> None:
    d.fields[4] = g.set_of(list(certs))


def _drep_reg_key(rng: Any, d: g.Draft, ctx: tx_corpus_gen.Ctx) -> Item:
    k = g._fresh(rng, "dr")
    d.signers.add(k)
    d.produced += ctx.drep_deposit
    return array([uint(16), g.kcred(k), uint(ctx.drep_deposit), g.simple(0xF6)])


def _vote_deleg_s1(d: g.Draft) -> Item:
    d.signers.add("s1")
    return array([uint(9), g.kcred("s1"), g.drep_key("d1")])


def _reg_deposit_key(rng: Any, d: g.Draft, ctx: tx_corpus_gen.Ctx) -> Item:
    k = g._fresh(rng)
    d.signers.add(k)
    d.produced += ctx.key_deposit
    return array([uint(7), g.kcred(k), uint(ctx.key_deposit)])


def _legacy_reg_key(rng: Any, d: g.Draft, ctx: tx_corpus_gen.Ctx) -> Item:
    k = g._fresh(rng)
    d.produced += ctx.key_deposit
    return array([uint(0), g.kcred(k)])


# ---------------------------------------------------------------------------
# The cases
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Case:
    """One case: its audit rows, the Haskell site it aims at, and the draft builder.

    ``lang`` is the script language whose context is built; ``what`` says what the
    bytes hold (not what Haskell answers: the frozen answer says that).
    """

    name: str
    lang: str
    rows: tuple[str, ...]
    haskell: str
    what: str
    draft: Callable[[Any, tx_corpus_gen.Ctx], g.Draft]


_CASES: dict[str, Case] = {}

_GUARD = "eras/conway/impl/src/Cardano/Ledger/Conway/TxInfo.hs:375-404"
_LOOKUP = "eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Plutus/TxInfo.hs:321"
_BYRON_V1 = "eras/conway/impl/src/Cardano/Ledger/Conway/TxInfo.hs:340"
_BYRON_V2 = "eras/babbage/impl/src/Cardano/Ledger/Babbage/TxInfo.hs:156"
_CERT = "eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Plutus/TxInfo.hs:460"
_PURPOSE = "eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Plutus/TxInfo.hs:478"
_V1V2_INFO = "eras/conway/impl/src/Cardano/Ledger/Conway/TxInfo.hs:420-494"


def _add(
    name: str, lang: str, rows: Sequence[str], haskell: str, what: str
) -> Callable[[Callable[[Any, tx_corpus_gen.Ctx], g.Draft]], Callable[..., g.Draft]]:
    def reg(fn: Callable[[Any, tx_corpus_gen.Ctx], g.Draft]) -> Callable[..., g.Draft]:
        if name in _CASES:
            raise ValueError(f"duplicate case {name}")
        _CASES[name] = Case(name, lang, tuple(rows), haskell, what, fn)
        return fn

    return reg


def _register_all() -> None:  # noqa: C901, PLR0915 (one registration block per row)
    v12 = ("PlutusV1", "PlutusV2")
    vv = {"PlutusV1": "v1", "PlutusV2": "v2", "PlutusV3": "v3"}

    # --- valid neighbours: the scripts and the drafts work ------------------------------
    for lang in (*v12, "PlutusV3"):

        @_add(
            f"{vv[lang]}_mint",
            lang,
            (),
            _V1V2_INFO,
            f"a {lang} always-succeeding mint, nothing else (the valid neighbour)",
        )
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            return _scripted(rng, ctx, lang, ())

    # --- 31j-31m: one Conway-only body field next to a V1/V2 mint -----------------------
    for lang in v12:

        @_add(f"{vv[lang]}_mint_drep_vote", lang, ("tx-utxo-31j",), _GUARD, "d1 votes on G0")
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            d = _scripted(rng, ctx, lang, ())
            _drep_vote(d)
            return d

        @_add(
            f"{vv[lang]}_mint_info_proposal",
            lang,
            ("tx-utxo-31k",),
            _GUARD,
            "an InfoAction proposal with its deposit, returned to s1",
        )
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            d = _scripted(rng, ctx, lang, ())
            _info_proposal(rng, d, ctx)
            return d

        @_add(
            f"{vv[lang]}_mint_donation",
            lang,
            ("tx-utxo-31l",),
            _GUARD,
            "a treasury donation of 1 ada, balanced",
        )
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            d = _scripted(rng, ctx, lang, ())
            _donation(d)
            return d

        @_add(
            f"{vv[lang]}_mint_current_treasury",
            lang,
            ("tx-utxo-31m",),
            _GUARD,
            "the current treasury value, stated correctly",
        )
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            d = _scripted(rng, ctx, lang, ())
            _treasury(d, ctx)
            return d

        @_add(
            f"{vv[lang]}_mint_all_four_fields",
            lang,
            ("tx-utxo-31j", "tx-utxo-31k", "tx-utxo-31l", "tx-utxo-31m"),
            _GUARD,
            "a vote, a proposal, a donation and the treasury value: the guard's order",
        )
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            d = _scripted(rng, ctx, lang, ())
            _drep_vote(d)
            _info_proposal(rng, d, ctx)
            _donation(d)
            _treasury(d, ctx)
            return d

    @_add(
        "v2_mint_proposal_and_donation",
        "PlutusV2",
        ("tx-utxo-31k", "tx-utxo-31l"),
        _GUARD,
        "a proposal and a donation: the guard's order",
    )
    def _(rng: Any, ctx: tx_corpus_gen.Ctx) -> g.Draft:
        d = _scripted(rng, ctx, "PlutusV2", ())
        _info_proposal(rng, d, ctx)
        _donation(d)
        return d

    @_add(
        "v2_mint_donation_and_current_treasury",
        "PlutusV2",
        ("tx-utxo-31l", "tx-utxo-31m"),
        _GUARD,
        "a donation and the treasury value: the guard's order",
    )
    def _(rng: Any, ctx: tx_corpus_gen.Ctx) -> g.Draft:
        d = _scripted(rng, ctx, "PlutusV2", ())
        _donation(d)
        _treasury(d, ctx)
        return d

    @_add(
        "v3_mint_drep_vote",
        "PlutusV3",
        (),
        "eras/conway/impl/src/Cardano/Ledger/Conway/TxInfo.hs:497-547",
        "d1 votes on G0 next to a V3 mint (V3 has no guard: the contrast)",
    )
    def _(rng: Any, ctx: tx_corpus_gen.Ctx) -> g.Draft:
        d = _scripted(rng, ctx, "PlutusV3", ())
        _drep_vote(d)
        return d

    # --- 31i against 31j/31k: a V1/V2 script for a voting or proposing purpose ----------
    for lang in v12:

        @_add(
            f"{vv[lang]}_script_drep_vote",
            lang,
            ("tx-utxo-31i", "tx-utxo-31j"),
            f"{_PURPOSE}; {_GUARD}",
            "the script's (unregistered) DRep votes on G0, redeemer Voting 0; no mint",
        )
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            d = _scripted(rng, ctx, lang, [(VOTE, 0)], mint=False)
            voter = array([uint(3), bstr(script_hash(lang))])
            d.fields[19] = g._votes([(voter, g.gaid(0), 1, None)])
            return d

        @_add(
            f"{vv[lang]}_script_drep_registers_and_votes",
            lang,
            ("tx-utxo-31i", "tx-utxo-31j", "tx-utxo-31h"),
            f"{_PURPOSE}; {_GUARD}; {_CERT}",
            "the script's DRep registers (cert, redeemer Cert 0) and votes on G0 "
            "(redeemer Voting 0) in one transaction; no mint",
        )
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            d = _scripted(rng, ctx, lang, [(CERT, 0), (VOTE, 0)], mint=False)
            _certs(d, [array([uint(16), scred(lang), uint(ctx.drep_deposit), g.simple(0xF6)])])
            d.produced += ctx.drep_deposit
            voter = array([uint(3), bstr(script_hash(lang))])
            d.fields[19] = g._votes([(voter, g.gaid(0), 1, None)])
            return d

        @_add(
            f"{vv[lang]}_script_proposal",
            lang,
            ("tx-utxo-31i", "tx-utxo-31k"),
            f"{_PURPOSE}; {_GUARD}",
            "a treasury withdrawal to s1 whose policy is the script (not the constitution's "
            "guardrail), redeemer Proposing 0; no mint",
        )
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            d = _scripted(rng, ctx, lang, [(PROPOSE, 0)], mint=False)
            action = array(
                [
                    uint(2),
                    cmap([(bstr(g.reward_account("s1")), uint(1_000_000))]),
                    bstr(script_hash(lang)),
                ]
            )
            d.fields[20] = g.set_of([g._proposal(rng, ctx, action)])
            d.produced += ctx.gov_deposit
            return d

    # --- 31b: an input or reference input not in the UTxO --------------------------------
    for lang in (*v12, "PlutusV3"):

        @_add(
            f"{vv[lang]}_mint_unknown_input",
            lang,
            ("tx-utxo-31b", "tx-utxo-02"),
            _LOOKUP,
            "a second spending input naming a transaction that does not exist",
        )
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            d = _scripted(rng, ctx, lang, ())
            _sorted_inputs(d, [_unknown_in()])
            return d

        @_add(
            f"{vv[lang]}_mint_unknown_reference_input",
            lang,
            ("tx-utxo-31b", "tx-utxo-02"),
            _LOOKUP,
            "a reference input naming a transaction that does not exist",
        )
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            d = _scripted(rng, ctx, lang, ())
            d.fields[18] = g.set_of([_unknown_in()])
            return d

    # --- 31c: a Byron address in the context ----------------------------------------------
    @_add(
        "byron_output_no_script",
        "none",
        (),
        "eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/Utxo.hs:407",
        "a payment to the Byron address with no script (the address's valid neighbour)",
    )
    def _(rng: Any, ctx: tx_corpus_gen.Ctx) -> g.Draft:
        d = g.base(rng, ctx, n_in=1, n_out=0)
        d.outputs.append(_byron_out(ctx))
        return d

    for lang in (*v12, "PlutusV3"):

        @_add(
            f"{vv[lang]}_mint_byron_output",
            lang,
            ("tx-utxo-31c",),
            _BYRON_V1 if lang == "PlutusV1" else _BYRON_V2,
            "an output to a Byron address (TxOutFromOutput 0)",
        )
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            d = _scripted(rng, ctx, lang, ())
            d.outputs = [_byron_out(ctx)]
            return d

    # --- 31h: a certificate V1/V2 cannot translate ----------------------------------------
    for lang in v12:

        @_add(
            f"{vv[lang]}_mint_drep_reg_cert",
            lang,
            ("tx-utxo-31h",),
            _CERT,
            "a fresh key DRep registers (tag 16)",
        )
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            d = _scripted(rng, ctx, lang, ())
            _certs(d, [_drep_reg_key(rng, d, ctx)])
            return d

        @_add(
            f"{vv[lang]}_mint_vote_deleg_cert",
            lang,
            ("tx-utxo-31h",),
            _CERT,
            "s1 delegates its vote to d1 (tag 9)",
        )
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            d = _scripted(rng, ctx, lang, ())
            _certs(d, [_vote_deleg_s1(d)])
            return d

        @_add(
            f"{vv[lang]}_mint_reg_deposit_cert",
            lang,
            (),
            "eras/conway/impl/src/Cardano/Ledger/Conway/TxInfo.hs:406-417",
            "a fresh key registers with its deposit (tag 7, translated by transTxCertV1V2)",
        )
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            d = _scripted(rng, ctx, lang, ())
            _certs(d, [_reg_deposit_key(rng, d, ctx)])
            return d

        @_add(
            f"{vv[lang]}_mint_legacy_reg_cert",
            lang,
            (),
            "eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Plutus/TxInfo.hs:446-449",
            "a fresh key registers with the legacy tag 0 (RegTxCert, translated)",
        )
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            d = _scripted(rng, ctx, lang, ())
            _certs(d, [_legacy_reg_key(rng, d, ctx)])
            return d

        @_add(
            f"{vv[lang]}_mint_reg_cert_then_drep_reg_cert",
            lang,
            ("tx-utxo-31h",),
            _CERT,
            "a translatable tag 7 then a Conway-only tag 16: the first failing one is named",
        )
        def _(rng: Any, ctx: tx_corpus_gen.Ctx, lang: str = lang) -> g.Draft:
            d = _scripted(rng, ctx, lang, ())
            _certs(d, [_reg_deposit_key(rng, d, ctx), _drep_reg_key(rng, d, ctx)])
            return d

    @_add(
        "v2_script_stake_reg_deposit",
        "PlutusV2",
        (),
        "eras/conway/impl/src/Cardano/Ledger/Conway/TxInfo.hs:406-417",
        "the script's stake credential registers with its deposit (tag 7), redeemer "
        "Cert 0; no mint",
    )
    def _(rng: Any, ctx: tx_corpus_gen.Ctx) -> g.Draft:
        d = _scripted(rng, ctx, "PlutusV2", [(CERT, 0)], mint=False)
        _certs(d, [array([uint(7), scred("PlutusV2"), uint(ctx.key_deposit)])])
        d.produced += ctx.key_deposit
        return d

    @_add(
        "v2_script_drep_reg",
        "PlutusV2",
        ("tx-utxo-31h",),
        _CERT,
        "the script's DRep registers (tag 16), redeemer Cert 0; no mint",
    )
    def _(rng: Any, ctx: tx_corpus_gen.Ctx) -> g.Draft:
        d = _scripted(rng, ctx, "PlutusV2", [(CERT, 0)], mint=False)
        _certs(d, [array([uint(16), scred("PlutusV2"), uint(ctx.drep_deposit), g.simple(0xF6)])])
        d.produced += ctx.drep_deposit
        return d

    @_add(
        "v3_mint_drep_reg_cert",
        "PlutusV3",
        (),
        "eras/conway/impl/src/Cardano/Ledger/Conway/TxInfo.hs:572-607",
        "a fresh key DRep registers next to a V3 mint (V3 translates it: the contrast)",
    )
    def _(rng: Any, ctx: tx_corpus_gen.Ctx) -> g.Draft:
        d = _scripted(rng, ctx, "PlutusV3", ())
        _certs(d, [_drep_reg_key(rng, d, ctx)])
        return d

    # --- the order inside toPlutusTxInfo -------------------------------------------------
    @_add(
        "v1_mint_drep_vote_and_unknown_input",
        "PlutusV1",
        ("tx-utxo-31j", "tx-utxo-31b"),
        f"{_V1V2_INFO}; {_GUARD}",
        "a vote and an unknown spending input: the guard runs before the inputs",
    )
    def _(rng: Any, ctx: tx_corpus_gen.Ctx) -> g.Draft:
        d = _scripted(rng, ctx, "PlutusV1", ())
        _drep_vote(d)
        _sorted_inputs(d, [_unknown_in()])
        return d

    @_add(
        "v2_mint_unknown_input_and_byron_output",
        "PlutusV2",
        ("tx-utxo-31b", "tx-utxo-31c"),
        _V1V2_INFO,
        "an unknown spending input and a Byron output: inputs before outputs",
    )
    def _(rng: Any, ctx: tx_corpus_gen.Ctx) -> g.Draft:
        d = _scripted(rng, ctx, "PlutusV2", ())
        _sorted_inputs(d, [_unknown_in()])
        d.outputs = [_byron_out(ctx)]
        return d

    @_add(
        "v2_mint_byron_output_and_drep_reg_cert",
        "PlutusV2",
        ("tx-utxo-31c", "tx-utxo-31h"),
        _V1V2_INFO,
        "a Byron output and a Conway-only certificate: outputs before certificates",
    )
    def _(rng: Any, ctx: tx_corpus_gen.Ctx) -> g.Draft:
        d = _scripted(rng, ctx, "PlutusV2", ())
        d.outputs = [_byron_out(ctx)]
        _certs(d, [_drep_reg_key(rng, d, ctx)])
        return d

    @_add(
        "v1_mint_unknown_reference_input_and_byron_output",
        "PlutusV1",
        ("tx-utxo-31b", "tx-utxo-31c"),
        _V1V2_INFO,
        "an unknown reference input and a Byron output: reference inputs before outputs",
    )
    def _(rng: Any, ctx: tx_corpus_gen.Ctx) -> g.Draft:
        d = _scripted(rng, ctx, "PlutusV1", ())
        d.fields[18] = g.set_of([_unknown_in()])
        d.outputs = [_byron_out(ctx)]
        return d


_register_all()


def names() -> list[str]:
    return list(_CASES)


def case(name: str) -> Case:
    return _CASES[name]


def build(name: str, ctx: tx_corpus_gen.Ctx | None = None) -> bytes:
    """The bytes of case ``name``: a function of the generator's seed and the case name.

    The integrity hash is recomputed after the case's builder ran (it covers the
    redeemers and the language views, not the body).
    """
    c = ctx if ctx is not None else tx_corpus.context()
    k = _CASES[name]
    rng = g.case_rng(g.SEED, f"{MODULE}/{name}", 0)
    d = k.draft(rng, c)
    if 11 in d.fields:
        langs = sorted(lang for lang, key in WITNESS_KEY.items() if key in d.wits_extra)
        _seal(d, langs)
    return g.finish(d, c, rng)


def cases() -> list[dict[str, Any]]:
    """Every case as a corpus-style row (``generated`` family, judged on the ticked state)."""
    ctx = tx_corpus.context()
    return [
        {
            "n": n,
            "family": "generated",
            "cls": "v1v2_context",
            "kind": name,
            "index": 0,
            "base_n": None,
            "cbor": build(name, ctx).hex(),
        }
        for n, name in enumerate(names())
    ]


def input_rows() -> list[dict[str, Any]]:
    """The committed input rows: no verdict, the case's rows and Haskell site."""
    return [
        {
            "n": r["n"],
            "name": r["kind"],
            "lang": _CASES[r["kind"]].lang,
            "rows": list(_CASES[r["kind"]].rows),
            "haskell": _CASES[r["kind"]].haskell,
            "what": _CASES[r["kind"]].what,
            "cbor": r["cbor"],
        }
        for r in cases()
    ]


def _sources() -> dict[str, str]:
    return {
        str(Path(m.__file__).resolve().relative_to(REPO)): hashlib.sha256(  # type: ignore[arg-type]
            Path(m.__file__).read_bytes()  # type: ignore[arg-type]
        ).hexdigest()
        for m in (tx_corpus_gen, sys.modules[__name__])
    }


def _rows_bytes(rows: Sequence[dict[str, Any]]) -> bytes:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode()


def inputs_meta(data: bytes, n: int) -> dict[str, Any]:
    """The inputs' manifest. Names no image: Haskell has not seen these bytes yet."""
    frozen = json.loads(tx_corpus.META.read_text())["states"]
    return {
        "module": MODULE,
        "card": CARD,
        "what": (
            "inputs only: signed Conway transactions with PlutusV1/V2 scripts for the "
            "ContextError rows tx-utxo-31b/31c/31h/31i/31k/31l/31m (and 31j), to be judged "
            "by the pinned ledger oracle's applyTx at PV 10 and 11; no verdict"
        ),
        "cases": n,
        "cases_sha256": hashlib.sha256(data).hexdigest(),
        "covers": ["cases.jsonl"],
        "generator": {"seed": g.SEED, "sources_sha256": _sources()},
        "pre_state": "tests/conformance/differential/tx/corpus/pv<N>/pre.nes.cbor.gz",
        "states": {
            f"pv{pv}": {
                "protocol_version": [pv, 0],
                "pre_nes_sha256": frozen[f"pv{pv}"]["pre_nes_sha256"],
            }
            for pv in tx_corpus.PVS
        },
        "freeze": "python -m vibe.tools.conformance.v1v2_context_cases --freeze",
        "oracle_op": "apply_tx (intervene: true) on the ticked corpus state, plus decode",
        "oracle_tag": IMAGE,
    }


def load_inputs() -> list[dict[str, Any]]:
    return [json.loads(x) for x in CASES.read_text().splitlines() if x]


def load_answers() -> list[dict[str, Any]]:
    return [json.loads(x) for x in ANSWERS.read_text().splitlines() if x]


# ---------------------------------------------------------------------------
# Freezing (needs the pinned oracle image)
# ---------------------------------------------------------------------------


def compute(image: str, work: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Every committed input through ``applyTx`` at PV 10 and 11; ``(answers, meta)``.

    Refuses when the builders no longer give the committed inputs (re-run
    ``--write-inputs`` and review first).
    """
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle

    committed = load_inputs()
    rows = cases()
    if [(r["name"], r["cbor"]) for r in committed] != [(r["kind"], r["cbor"]) for r in rows]:
        raise ValueError("the builders do not give the committed inputs: --write-inputs first")
    out: list[dict[str, Any]] = [{"name": r["kind"]} for r in rows]
    states: dict[str, Any] = {}
    frozen = json.loads(tx_corpus.META.read_text())["states"]
    with SubprocessLedgerOracle(
        image=image, mounts=[str(tx_corpus.FIXTURE.resolve()), str(work.resolve())]
    ) as oracle:
        txids, gentx = tx_corpus.decodes(oracle, rows)
        for o, r in zip(out, rows, strict=True):
            o["gentx_decodes"] = gentx[r["n"]]
        for pv in tx_corpus.PVS:
            snap = tx_corpus.derive_snapshot(work, pv)
            verdicts, pre = tx_corpus.judge(oracle, snap, rows, txids)
            sha = hashlib.sha256(pre).hexdigest()
            if sha != frozen[f"pv{pv}"]["pre_nes_sha256"]:
                raise ValueError(f"pv{pv}: the ticked state is not the gate corpus's")
            for o, v in zip(out, verdicts, strict=True):
                o[f"pv{pv}"] = {k: x for k, x in v.items() if k not in ("n", "post_nes_sha256")}
            states[f"pv{pv}"] = {"protocol_version": [pv, 0], "pre_nes_sha256": sha}
        iid = oracle.image_id
        target = oracle.version().get("target")
    meta = {
        "module": MODULE,
        "card": CARD,
        "check": "python -m vibe.tools.conformance.v1v2_context_cases --check",
        "oracle": {"image_id": iid, "target": target, "op": "apply_tx"},
        "states": states,
        "inputs": "cases.jsonl",
        "inputs_sha256": hashlib.sha256(CASES.read_bytes()).hexdigest(),
        "covers": ["answers.jsonl"],
        "cases": len(out),
    }
    return out, meta


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    m = p.add_mutually_exclusive_group(required=True)
    m.add_argument("--write-inputs", action="store_true")
    m.add_argument("--check-inputs", action="store_true")
    m.add_argument("--freeze", action="store_true")
    m.add_argument("--check", action="store_true")
    p.add_argument("--image", default=os.environ.get("VIBE_LEDGER_ORACLE_IMAGE", IMAGE))
    args = p.parse_args(argv)
    if args.write_inputs or args.check_inputs:
        rows = input_rows()
        data = _rows_bytes(rows)
        meta = json.dumps(inputs_meta(data, len(rows)), indent=2, sort_keys=True) + "\n"
        if args.check_inputs:
            ok = CASES.read_bytes() == data and INPUTS_META.read_text() == meta
            print(f"{len(rows)} inputs {'match' if ok else 'DIFFER'}")
            return 0 if ok else 1
        OUT.mkdir(parents=True, exist_ok=True)
        CASES.write_bytes(data)
        INPUTS_META.write_text(meta)
        print(f"wrote {len(rows)} inputs")
        return 0
    from vibe.tools.oracle.ledger import require_freezable

    work = Path(tempfile.mkdtemp(prefix="vibe-m759d-"))
    try:
        answers, meta = compute(args.image, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    data = _rows_bytes(answers)
    if args.check:
        if ANSWERS.read_bytes() != data:
            print("the oracle's answers differ from the frozen rows", file=sys.stderr)
            return 1
        print(f"{len(answers)} rows match")
        return 0
    meta["oracle"]["image_id"] = require_freezable(meta["oracle"]["image_id"])
    meta["answers_sha256"] = hashlib.sha256(data).hexdigest()
    ANSWERS.write_bytes(data)
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(
        f"froze {len(answers)} cases x {len(tx_corpus.PVS)} PVs with {meta['oracle']['image_id']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
