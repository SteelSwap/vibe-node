"""The Imp ``UtxowSpec`` cases that run at Conway, transcribed (M7.4.8, VNODE-478).

Conway's Imp suite (cardano-ledger 8af7a3a9,
eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp.hs) runs the Shelley, Alonzo
and Babbage ``UTXOW`` specs at ``ConwayEra`` with its own (``alonzoToConwaySpec`` and
the Conway ``UtxowSpec``). Paths below are under vendor/cardano-ledger/eras/:

* Shelley: ``shelley/impl/testlib/Test/Cardano/Ledger/Shelley/Imp/UtxowSpec.hs``
  (``S`` below);
* Alonzo: ``alonzo/impl/testlib/Test/Cardano/Ledger/Alonzo/Imp/UtxowSpec/{Valid,Invalid}.hs``
  (``AV``, ``AI``);
* Babbage: ``babbage/impl/testlib/Test/Cardano/Ledger/Babbage/Imp/UtxowSpec/{Valid,Invalid}.hs``
  (``BV``, ``BI``);
* Conway: ``conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/UtxowSpec.hs`` (``C``);
* and Shelley ``PoolSpec``'s UTXOW case, "register a pool with an owner w/o a vkey
  witness" (:func:`test_shelley_pool_spec_owner_without_a_vkey_witness`).

Each test names its case and line. Every case is submitted to the Conway LEDGER rule
alone, as Imp's ``trySubmitTx`` does (``tryRunImpRule @"LEDGER"``), on the devnet mempool
state of :mod:`._imp` (slot 1350, protocol version 10 unless the case says otherwise), and
a failing case expects exactly Haskell's failures, in order, typed and as
``ConwayLedgerPredFailure`` CBOR (:func:`.test_utxo_spec_imp.ledger_fails`).

What differs from the Haskell set-up, none of it a verdict:

* Imp's ``fixupTx`` (fee, balance, redeemers, datums, script witnesses, integrity hash,
  signatures) is done by hand in :func:`mk`; where a case strips a part after the fix-up
  (``withPostFixup``), :func:`mk` leaves it out and recomputes what Imp recomputes
  (``fixupPPHash``, ``rederiveAddrTxWits``).
* The scripts. Haskell's ``Test.Cardano.Ledger.Plutus.Examples`` are compiled by PlutusTx
  and the vendor tree has no bytes for them; here they are UPLC scripts of the same
  language and shape (:data:`SUCCEEDS`, :data:`FAILS`): ``alwaysSucceedsWithDatum`` takes
  datum, redeemer and context in V1 and V2, ``alwaysSucceedsNoDatum`` redeemer and
  context; in V3 both take the context. ``redeemerSameAsDatum`` and ``evenDatum`` are
  used only where they pass (``redeemerSameAsDatum`` with datum and redeemer 3) or only
  for their hash; "Inline datum with a failing script" uses an always-failing script.
* ``arbitrary`` auxiliary data and hashes are fixed values; ``registerPool`` is a pool the
  devnet state already holds.

The seven ``disableInConformanceIt`` cases are transcribed too (wave V, at the end of this
file). ``disableInConformanceIt`` only drops the post-submit conformance hook
(Shelley/ImpTest.hs:836-842); the case still runs at Conway:

* the Bootstrap Witness cases, S :40 "Valid Witnesses" and :47 "InvalidWitnessesUTXOW",
  with a Byron key and its bootstrap address (:class:`ByronKey`);
* AV :102 "Validating MINT script" and :107 "Not validating MINT script"
  (``mkTokenMintingTx``, V1 to V3);
* BI :67 "MalformedScriptWitnesses" and :80 "MalformedReferenceScripts"
  (``malformedPlutus = PlutusBinary "invalid"``, Alonzo/ImpTest.hs:420-421; V2 and V3);
* BI :125 "Use a collateral output" (a phase-2 failure with a collateral return).

In these cases ``submitPhase2Invalid_`` is transcribed whole (:func:`submit_phase2_invalid`): the
``IsValid True`` failure, by constructor (its descriptions hold the script's own bytes),
then the ``IsValid False`` acceptance.

C "PPViewHashesDontMatchInformative after PV 11" is ``disableInConformanceIt`` too and is
transcribed (:func:`test_c_pp_view_hashes_dont_match` at PV 11).

Two Imp cases build a transaction the wire cannot carry, and each test says so: S "A
malformed metadatum does nothing" (a metadatum over 64 bytes does not decode) and the
duplicate certificates of AI "Multiple equal plutus-locked certs" and AV "Multiple
identical certificates" (an ``OSet`` drops them; on the wire they do not decode). The
rule's verdict on the value Imp submits is checked, and so is the decoder's rejection,
which is Haskell's.

``BadTranslation`` failures (BI :46-60, :98-112) are compared typed only: the
``ConwayContextError`` CBOR encoder is held for M7.8.10.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

import cbor2
import pytest

from vibe.cardano.core_types import PlutusByteString, PlutusData, PlutusInteger, TxIn, encode_data
from vibe.cardano.crypto.dsign import ed25519_derive_vk, ed25519_sign, gen_key_dsign
from vibe.cardano.ledger.core.base_types import Mismatch
from vibe.cardano.ledger.core.plutus.cost_models import encode_lang_views, get_language_view
from vibe.cardano.ledger.core.plutus.evaluate import BadTranslation, NoRedeemer
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.core.plutus.tx_info import TxOutFromInput
from vibe.cardano.ledger.eras.babbage.tx_info import (
    InlineDatumsNotSupported,
    RedeemerPointerPointsToNothing,
)
from vibe.cardano.ledger.eras.conway.rules import utxow as W
from vibe.cardano.ledger.eras.conway.rules.ledger import ConwayUtxowFailure
from vibe.cardano.ledger.eras.conway.rules.utxo import UtxosFailure
from vibe.cardano.ledger.eras.conway.rules.utxos import CollectErrors
from vibe.cardano.ledger.eras.conway.tx_info import BabbageContextError

from ._imp import Key, TxImp, cset, h32
from .test_utxo_spec_imp import ledger_accepts, ledger_fails, utxo_failure

if TYPE_CHECKING:
    from .....plutus.ledger import phase2_fixture as F

V1, V2, V3 = Language.PlutusV1, Language.PlutusV2, Language.PlutusV3
LANGS = (V1, V2, V3)
ADA = 1_000_000
FEE = 2 * ADA
EX = (2_000_000, 1_000_000_000)
SPEND, MINT, CERT, REWARD = 0, 1, 2, 3
DATUM = PlutusInteger(3)
"""``spendDatum`` of ``redeemerSameAsDatum`` (``PlutusArgs (P.I 3) (Just (P.I 3))``,
Alonzo/ImpTest.hs:405). The always-succeeding and always-failing scripts ignore their
datum and redeemer; where this file gives them this one, Imp's context has ``P.I 0``
(:402, :404), which changes bytes, not a verdict."""


def _fixture() -> Any:
    """``plutus/ledger/phase2_fixture``, imported when a test first needs it.

    Not at module level: with ``--import-mode=importlib`` and the default testpaths, the
    root ``tests/`` takes the name ``tests``, so ``tests.plutus`` is not importable yet
    when this file is collected (``test_utxo_spec_imp.py`` imports it the same way).
    """
    from .....plutus.ledger import phase2_fixture

    return phase2_fixture


def _s(lang: Language, body: str) -> F.Script:
    version = "1.1.0" if lang == V3 else "1.0.0"
    return _fixture().Script.from_uplc(lang, f"(program {version} {body})")


class _Scripts(Mapping[Language, "F.Script"]):
    """A language-to-script table, parsed on first use (see :func:`_fixture`)."""

    def __init__(self, bodies: dict[Language, str]) -> None:
        self._bodies = bodies
        self._built: dict[Language, F.Script] | None = None

    def _table(self) -> dict[Language, F.Script]:
        if self._built is None:
            self._built = {lang: _s(lang, body) for lang, body in self._bodies.items()}
        return self._built

    def __getitem__(self, lang: Language) -> F.Script:
        return self._table()[lang]

    def __iter__(self) -> Iterator[Language]:
        return iter(self._bodies)

    def __len__(self) -> int:
        return len(self._bodies)


#: ``alwaysSucceedsWithDatum`` (spending) and ``alwaysSucceedsNoDatum`` (other purposes).
SUCCEEDS = _Scripts(
    {
        V1: "(lam d (lam r (lam ctx (con unit ()))))",
        V2: "(lam d (lam r (lam ctx (con unit ()))))",
        V3: "(lam ctx (con unit ()))",
    }
)
SUCCEEDS_NO_DATUM = _Scripts(
    {
        V1: "(lam r (lam ctx (con unit ())))",
        V2: "(lam r (lam ctx (con unit ())))",
        V3: "(lam ctx (con unit ()))",  # alwaysSucceedsNoDatum is SUCCEEDS[V3] at V3
    }
)
#: ``alwaysFailsWithDatum`` and ``alwaysFailsNoDatum``.
FAILS = _Scripts(
    {
        V1: "(lam d (lam r (lam ctx (error))))",
        V2: "(lam d (lam r (lam ctx (error))))",
        V3: "(lam ctx (error))",
    }
)
FAILS_NO_DATUM = _Scripts(
    {
        V1: "(lam r (lam ctx (error)))",
        V2: "(lam r (lam ctx (error)))",
        V3: "(lam ctx (error))",  # alwaysFailsNoDatum is FAILS[V3] at V3
    }
)

lang_each = pytest.mark.parametrize("lang", LANGS, ids=lambda x: x.name)
babbage_lang_each = pytest.mark.parametrize("lang", (V2, V3), ids=lambda x: x.name)
_WITS_KEY = {V1: 3, V2: 6, V3: 7}
_LANG_TAG = {V1: 1, V2: 2, V3: 3}


# ---------------------------------------------------------------------------
# Building transactions (Imp's fixupTx by hand)
# ---------------------------------------------------------------------------


def native_hash(script: Any) -> bytes:
    """``hashScript`` of a native script: Blake2b-224 of tag 0 and its CBOR."""
    return hashlib.blake2b(b"\x00" + cbor2.dumps(script), digest_size=28).digest()


def hash_data(d: PlutusData) -> bytes:
    """Haskell's ``hashData``: Blake2b-256 of the datum's CBOR (the datum hash)."""
    return hashlib.blake2b(encode_data(d), digest_size=32).digest()


def script_addr(h: bytes) -> bytes:
    """``mkAddr scriptHash StakeRefNull`` on the testnet."""
    return b"\x70" + h


class ByronKey:
    """``freshBootstrapAddress`` (Shelley/ImpTest.hs:2071-2093): a Byron key pair and its
    ``AddrBootstrap``, attributes ``AddrAttributes Nothing (NetworkTestnet 0)`` (the
    generator's no-payload branch).

    The key is an ed25519 key and a chain code made from a counter; a bootstrap witness
    signs with plain ed25519, which is what ``verifyBootstrapWit`` checks
    (Keys/Bootstrap.hs:207-216). The address root is ``addressHash`` of ``[0, [0, xpub],
    attributes]`` (Byron Common/Address.hs ``makeAddress``), the preimage
    ``bootstrapWitKeyHash`` rebuilds from a witness (Bootstrap.hs:158-194).
    """

    def __init__(self, n: int) -> None:
        import zlib

        self.sk = gen_key_dsign(h32(b"m7.4.8-byron-%d" % n))
        self.vk = bytes(ed25519_derive_vk(self.sk))
        self.chain_code = h32(b"m7.4.8-byron-chain-code-%d" % n)
        attrs = {2: cbor2.dumps(0)}  # NetworkTestnet 0: key 2, the magic's CBOR
        self.attributes = cbor2.dumps(attrs)
        preimage = b"\x83\x00\x82\x00\x58\x40" + self.vk + self.chain_code + self.attributes
        root = hashlib.blake2b(hashlib.sha3_256(preimage).digest(), digest_size=28).digest()
        payload = cbor2.dumps([root, attrs, 0])
        self.address = cbor2.dumps([cbor2.CBORTag(24, payload), zlib.crc32(payload)])

    def witness(self, body_hash: bytes) -> list[bytes]:
        """``makeBootstrapWitness``: ``[vkey, signature, chain code, attributes]``."""
        return [self.vk, bytes(ed25519_sign(self.sk, body_hash)), self.chain_code, self.attributes]


def out(
    addr: bytes,
    coin: int,
    *,
    datum_hash: bytes | None = None,
    inline: PlutusData | None = None,
    ref: F.Script | Any | None = None,
    assets: dict[bytes, dict[bytes, int]] | None = None,
) -> Any:
    """A post-Alonzo map output; ``ref`` a Plutus script or a native one (a CBOR value)."""
    o: dict[int, Any] = {0: addr, 1: [coin, assets] if assets else coin}
    if datum_hash is not None:
        o[2] = [0, datum_hash]
    if inline is not None:
        o[2] = [1, cbor2.CBORTag(24, encode_data(inline))]
    if ref is not None:
        if isinstance(ref, _fixture().Script):
            inner = cbor2.dumps([_LANG_TAG[ref.language], ref.binary])
        else:
            inner = cbor2.dumps([0, ref])
        o[3] = cbor2.CBORTag(24, inner)
    return o


def coin_of(o: Any) -> int:
    v = o[1] if isinstance(o, dict) else o[1]
    return v[0] if isinstance(v, list) else v


def _set(items: Sequence[bytes]) -> bytes:
    """``#6.258([...])`` of pre-encoded items."""
    return b"\xd9\x01\x02" + _arr(items)


def _arr(items: Sequence[bytes]) -> bytes:
    n = len(items)
    head = bytes([0x80 | n]) if n < 24 else bytes([0x98, n])
    return head + b"".join(items)


def _map(items: Sequence[tuple[bytes, bytes]]) -> bytes:
    n = len(items)
    head = bytes([0xA0 | n]) if n < 24 else bytes([0xB8, n])
    return head + b"".join(k + v for k, v in items)


def _txins(ins: Sequence[TxIn]) -> bytes:
    srt = sorted(ins, key=lambda t: (bytes(t.transaction_id), int(t.index)))
    return _set([cbor2.dumps([bytes(t.transaction_id), int(t.index)]) for t in srt])


def order(ins: Sequence[TxIn]) -> list[TxIn]:
    """The inputs in ``Set TxIn`` order (a spending redeemer's index)."""
    return sorted(ins, key=lambda t: (bytes(t.transaction_id), int(t.index)))


AUTO: Any = object()


def integrity_preimage(
    imp: TxImp, rdmrs: bytes | None, dats: bytes | None, langs: set[Language]
) -> bytes | None:
    """The ``ScriptIntegrity`` bytes ``mkScriptIntegrity`` hashes (Alonzo/Tx.hs,
    ``hashScriptIntegrity``): ``None`` (``SNothing``) when the redeemers, the datums and
    the languages are all empty, else the redeemers' bytes (``a0`` when there are none),
    the datums' bytes (none when empty) and ``encodeLangViews``.
    """
    if rdmrs is None and dats is None and not langs:
        return None
    pp = imp.pparams
    pv = int(pp.cpp_protocol_version.major)
    views = encode_lang_views([get_language_view(pv, pp.cpp_cost_models, lg) for lg in langs])
    return (rdmrs or b"\xa0") + (dats or b"") + views


def mk(
    imp: TxImp,
    inputs: Sequence[TxIn],
    *,
    outputs: Sequence[Any] = (),
    fee: int = FEE,
    collateral: Sequence[TxIn] | None = None,
    collateral_return: Any = None,
    scripts: Sequence[F.Script] = (),
    native: Sequence[Any] = (),
    datums: Sequence[PlutusData] = (),
    redeemers: Sequence[tuple[int, int | TxIn, PlutusData, tuple[int, int]]] = (),
    langs: set[Language] | None = None,
    script_integrity: Any = AUTO,
    aux: bytes | None = None,
    aux_hash: Any = AUTO,
    reference_inputs: Sequence[TxIn] = (),
    certs: Sequence[Any] | None = None,
    withdrawals: dict[bytes, int] | None = None,
    mint: dict[bytes, dict[bytes, int]] | None = None,
    ttl: int | None = None,
    votes: Any = None,
    signers: Sequence[Key] = (),
    boot_signers: Sequence[ByronKey] = (),
    boot_wits: Sequence[Any] = (),
    sign_payer: bool = True,
    is_valid: bool = True,
    deposits: int = 0,
    refunds: int = 0,
    preimage: list[bytes | None] | None = None,
) -> bytes:
    """A transaction spending the payment key's fresh funds and ``inputs``, the change
    to the payment key; a spending redeemer may name its input instead of an index;
    collateral (a fresh 10-ada payment-key output) when it has
    redeemers; ``collateral_return`` an output (body key 16). ``boot_signers`` sign the body
    with bootstrap witnesses (``makeBootstrapWitness``), ``boot_wits`` are bootstrap
    witnesses as given. ``langs`` are the needed-and-provided Plutus languages of the integrity
    hash (default: those of ``scripts``); ``script_integrity`` overrides the hash and
    ``aux_hash`` the body's auxiliary-data hash (default: ``aux``'s); ``preimage``, when
    given, receives the ``ScriptIntegrity`` bytes of the computed hash.
    """
    fund = imp.fresh_funded_tx_in()
    ins = [fund, *inputs]
    utxo = imp.state.ls_utxo_state.utxos_utxo.un_utxo
    spent = sum(utxo[i].coin() for i in ins)
    withdrawn = sum((withdrawals or {}).values())
    change = spent + withdrawn + refunds - deposits - fee - sum(coin_of(o) for o in outputs)
    change_out: Any = [imp.address, change]
    body: list[tuple[int, bytes]] = [
        (0, _txins(ins)),
        (1, _arr([cbor2.dumps(o) for o in [*outputs, change_out]])),
        (2, cbor2.dumps(fee)),
    ]
    if ttl is not None:
        body.append((3, cbor2.dumps(ttl)))
    if certs is not None:
        body.append((4, cbor2.dumps(list(certs))))
    if withdrawals:
        body.append((5, cbor2.dumps(withdrawals)))
    if aux_hash is AUTO:
        aux_hash = None if aux is None else h32(aux)
    if aux_hash is not None:
        body.append((7, cbor2.dumps(aux_hash)))
    if mint:
        body.append((9, cbor2.dumps(mint)))
    srt = order(ins)
    keyed = [(t, srt.index(i) if isinstance(i, TxIn) else i, d, ex) for t, i, d, ex in redeemers]
    rdmrs = (
        _map(
            [
                (cbor2.dumps([tag, ix]), b"\x82" + encode_data(d) + cbor2.dumps(list(ex)))
                for tag, ix, d, ex in sorted(keyed, key=lambda r: (r[0], r[1]))
            ]
        )
        if redeemers
        else None
    )
    dats = _set([encode_data(d) for d in datums]) if datums else None
    pre = integrity_preimage(
        imp, rdmrs, dats, {s.language for s in scripts} if langs is None else langs
    )
    if preimage is not None:
        preimage.append(pre)
    if script_integrity is AUTO:
        script_integrity = None if pre is None else h32(pre)
    if script_integrity is not None:
        body.append((11, cbor2.dumps(script_integrity)))
    if collateral is None:
        collateral = [imp.add_output([imp.address, 10 * ADA])] if redeemers else []
    if collateral:
        body.append((13, _txins(collateral)))
    if collateral_return is not None:
        body.append((16, cbor2.dumps(collateral_return)))
    if reference_inputs:
        body.append((18, _txins(reference_inputs)))
    if votes is not None:
        body.append((19, cbor2.dumps(votes)))
    body_bytes = _map([(cbor2.dumps(k), v) for k, v in sorted(body)])
    bh = h32(body_bytes)
    keys = ([imp.payer] if sign_payer else []) + list(signers)
    wits: list[tuple[int, bytes]] = []
    if keys:
        wits.append((0, _set([cbor2.dumps(k.witness(bh)) for k in keys])))
    if native:
        wits.append((1, _set([cbor2.dumps(s) for s in native])))
    boots = [*boot_wits, *(k.witness(bh) for k in boot_signers)]
    if boots:
        wits.append((2, _set([cbor2.dumps(w) for w in boots])))
    by_key: dict[int, list[bytes]] = {}
    for s in scripts:
        by_key.setdefault(_WITS_KEY[s.language], []).append(cbor2.dumps(s.binary))
    if dats is not None:
        wits.append((4, dats))
    if rdmrs is not None:
        wits.append((5, rdmrs))
    wits += [(k, _set(v)) for k, v in by_key.items()]
    wits_bytes = _map([(cbor2.dumps(k), v) for k, v in sorted(wits)])
    return (
        b"\x84"
        + body_bytes
        + wits_bytes
        + (b"\xf5" if is_valid else b"\xf4")
        + (aux if aux is not None else b"\xf6")
    )


def produce(imp: TxImp, script: F.Script, *, datum: bool = True, coin: int = 20 * ADA) -> TxIn:
    """``produceScript``: an output locked by the script, with ``spendDatum``'s hash for a
    script that takes a datum (``fixupOutputDatums``).
    """
    return imp.add_output(
        out(script_addr(script.hash), coin, datum_hash=hash_data(DATUM) if datum else None)
    )


def utxow(f: Any) -> ConwayUtxowFailure:
    """``injectFailure`` of a ``ConwayUtxowPredFailure`` into LEDGER."""
    return ConwayUtxowFailure(f)


def ledger_fails_typed(imp: TxImp, cbor: bytes, expected: Sequence[Any]) -> None:
    """:func:`ledger_fails` without the CBOR: the ``ConwayContextError`` encoder is held for
    M7.8.10 (``encode_conway_context_error``), so a ``BadTranslation`` is compared typed.
    """
    from vibe.cardano.ledger.api import mempool

    before = imp.state
    got = imp.apply_ledger(cbor)
    assert isinstance(got, mempool.ApplyTxError), "LEDGER accepted the transaction"
    assert list(got.failures) == list(expected)
    assert imp.state is before


def collect(*errors: Any) -> ConwayUtxowFailure:
    """``injectFailure (CollectErrors [...])``: a UTXOS failure through UTXO and UTXOW."""
    return utxo_failure(UtxosFailure(CollectErrors(tuple(errors))))


# ---------------------------------------------------------------------------
# Shelley (S)
# ---------------------------------------------------------------------------

#: ``arbitrary @(TxAuxData era)``: a fixed metadata map (``{1: "vibe"}``), Shelley form.
AUX = cbor2.dumps({1: "vibe"})
AUX_HASH = h32(AUX)


def test_s_missing_vkey_witnesses() -> None:
    """S :67-79: alice's input without alice's witness."""
    imp = TxImp(10)
    alice = imp.fresh_key()
    txin = imp.add_output([alice.address(), 10 * ADA])
    tx = mk(imp, [txin])
    ledger_fails(imp, tx, [utxow(W.MissingVKeyWitnessesUTXOW(frozenset({alice.key_hash})))])
    ledger_accepts(imp, mk(imp, [txin], signers=[alice]))


def test_s_missing_script_witnesses() -> None:
    """S :81-91: a ``RequireSignature`` script's output, no script."""
    imp = TxImp(10)
    required = imp.fresh_key()
    script = [0, required.key_hash]
    sh = native_hash(script)
    txin = imp.add_output([script_addr(sh), 10 * ADA])
    ledger_fails(imp, mk(imp, [txin]), [utxow(W.MissingScriptWitnessesUTXOW(frozenset({sh})))])


def test_s_missing_tx_body_metadata_hash() -> None:
    """S :93-106: auxiliary data and no hash in the body."""
    imp = TxImp(10)
    tx = mk(imp, [], aux=AUX, aux_hash=None)
    ledger_fails(imp, tx, [utxow(W.MissingTxBodyMetadataHash(AUX_HASH))])


def test_s_missing_tx_metadata() -> None:
    """S :108-116: a hash in the body and no auxiliary data."""
    imp = TxImp(10)
    tx = mk(imp, [], aux_hash=AUX_HASH)
    ledger_fails(imp, tx, [utxow(W.MissingTxMetadata(AUX_HASH))])


def test_s_conflicting_metadata_hash() -> None:
    """S :118-131: ``Mismatch {supplied = wrong, expected = hashTxAuxData auxData}``."""
    imp = TxImp(10)
    wrong = b"\x42" * 32
    tx = mk(imp, [], aux=AUX, aux_hash=wrong)
    ledger_fails(imp, tx, [utxow(W.ConflictingMetadataHash(Mismatch(wrong, AUX_HASH)))])


def test_s_extraneous_script_witnesses() -> None:
    """S :133-146: an unneeded native script; from PV 6 only ``ExtraneousScriptWitnessesUTXOW``."""
    imp = TxImp(10)
    script = [0, imp.fresh_key().key_hash]
    tx = mk(imp, [], native=[script])
    ledger_fails(
        imp, tx, [utxow(W.ExtraneousScriptWitnessesUTXOW(frozenset({native_hash(script)})))]
    )


@pytest.mark.parametrize("size", [65, 1000])
@pytest.mark.parametrize("kind", ["bytes", "text"])
def test_s_a_malformed_metadatum_does_nothing(size: int, kind: str) -> None:
    """S :148-157 (``genInvalidMetadata``: 65 to 1000 bytes or characters).

    Imp submits the transaction as a value, so the rule sees the metadatum and
    ``validateTxAuxData`` (``validateAlonzoTxAuxData``, Alonzo/TxAuxData.hs:362-373)
    accepts it: only the auxiliary data's scripts are checked. On the wire the same
    transaction does not decode, in Haskell (``decodeMetadatum`` checks the sizes from
    decoder version 3, libs/cardano-ledger-core/src/Cardano/Ledger/Metadata.hs:154-179)
    or in vibe, so it never reaches the rule.
    """
    from vibe.cardano.binary.decoding import DecoderError, Version
    from vibe.cardano.ledger.eras.alonzo.tx_aux_data import validate_alonzo_tx_aux_data

    value: Any = b"\x07" * size if kind == "bytes" else "v" * size
    aux = cbor2.dumps({7: value})
    assert validate_alonzo_tx_aux_data({}, 10, aux, Version(9))
    imp = TxImp(10)
    with pytest.raises(DecoderError, match=r"\.size \(0\.\.64\)"):
        imp.decode(mk(imp, [], aux=aux))


# ---------------------------------------------------------------------------
# Alonzo, invalid transactions (AI)
# ---------------------------------------------------------------------------


def spend(txin: TxIn, data: PlutusData = DATUM, ex: tuple[int, int] = EX) -> Any:
    """``mkSpendingPurpose (AsItem txIn)``'s redeemer."""
    return (SPEND, txin, data, ex)


def plutus_spend(
    imp: TxImp, lang: Language, script: F.Script | None = None, **kw: Any
) -> tuple[TxIn, F.Script, bytes]:
    """``produceScript`` then a ``fixupTx``-ed spend of it: the script witness, the datum
    and the redeemer (``kw`` overrides any of them).
    """
    script = script or SUCCEEDS[lang]
    txin = produce(imp, script)
    args: dict[str, Any] = {"scripts": [script], "datums": [DATUM], "redeemers": [spend(txin)]}
    args.update(kw)
    return txin, script, mk(imp, [txin], **args)


def spending_purpose(txin: TxIn) -> Any:
    """``mkSpendingPurpose (AsItem txIn)`` as UTXOS's ``NoRedeemer`` carries it."""
    from vibe.cardano.ledger.eras.alonzo.plutus.context import PlutusPurpose, PurposeTag

    return PlutusPurpose(PurposeTag.SPENDING, None, txin)


def test_ai_phase_1_script_failure() -> None:
    """AI :58-65: a native ``RequireTimeStart 100`` script without a validity interval."""
    imp = TxImp(10)
    script = [4, 100]
    sh = native_hash(script)
    txin = imp.add_output([script_addr(sh), 10 * ADA])
    tx = mk(imp, [txin], native=[script])
    ledger_fails(imp, tx, [utxow(W.ScriptWitnessNotValidatingUTXOW(frozenset({sh})))])


@lang_each
def test_ai_missing_redeemers(lang: Language) -> None:
    """AI :75-87: the redeemers dropped (``fixupPPHash`` recomputes the hash)."""
    imp = TxImp(10)
    coll = imp.add_output([imp.address, 10 * ADA])
    txin, script, tx = plutus_spend(imp, lang, redeemers=[], collateral=[coll])
    ledger_fails(
        imp,
        tx,
        [
            utxow(W.MissingRedeemers((((SPEND, txin), script.hash),))),
            collect(NoRedeemer(spending_purpose(txin))),
        ],
    )


@lang_each
def test_ai_missing_required_datums(lang: Language) -> None:
    """AI :89-96: the datum dropped."""
    imp = TxImp(10)
    _, _, tx = plutus_spend(imp, lang, datums=[])
    ledger_fails(
        imp, tx, [utxow(W.MissingRequiredDatums(frozenset({hash_data(DATUM)}), frozenset()))]
    )


@lang_each
def test_ai_not_allowed_supplemental_datums(lang: Language) -> None:
    """AI :98-107: an extra datum ``P.I 30``."""
    imp = TxImp(10)
    extra = PlutusInteger(30)
    _, _, tx = plutus_spend(imp, lang, datums=[DATUM, extra])
    ledger_fails(
        imp,
        tx,
        [utxow(W.NotAllowedSupplementalDatums(frozenset({hash_data(extra)}), frozenset()))],
    )


@lang_each
def test_ai_invalid_metadata(lang: Language) -> None:
    """AI :109-122 (``disableInConformanceIt``): a malformed Plutus script in the auxiliary
    data (``malformedPlutus``) is ``InvalidMetadata``.
    """
    imp = TxImp(10)
    aux = cbor2.dumps(cbor2.CBORTag(259, {1 + _LANG_TAG[lang]: [b"invalid"]}))
    ledger_fails(imp, mk(imp, [], aux=aux), [utxow(W.InvalidMetadata())])


@lang_each
@pytest.mark.parametrize("bad", ["mismatched", "missing"])
def test_ai_pp_view_hashes_dont_match(lang: Language, bad: str) -> None:
    """AI :124-142 (``whenMajorVersionAtMost @10``): a wrong or a missing integrity hash;
    the expected one is the ``fixupTx``-ed transaction's.
    """
    imp = TxImp(10)
    supplied = b"\x13" * 32 if bad == "mismatched" else None
    pre: list[bytes | None] = []
    _, _, tx = plutus_spend(imp, lang, script_integrity=supplied, preimage=pre)
    (good,) = pre
    assert good is not None
    ledger_fails(imp, tx, [utxow(W.PPViewHashesDontMatch(Mismatch(supplied, h32(good))))])


@lang_each
def test_ai_unspendable_utxo_no_datum_hash(lang: Language) -> None:
    """AI :144-168: a script output without a datum hash. Before V3 the spend is
    ``UnspendableUTxONoDatumHash``; a V3 script may run without a datum, and the
    datum-expecting script fails (``submitPhase2Invalid_``: accepted with ``IsValid False``).
    """
    imp = TxImp(10)
    script = SUCCEEDS[lang] if lang != V3 else FAILS[V3]
    txin = produce(imp, script, datum=False)
    if lang != V3:
        tx = mk(imp, [txin], scripts=[script], redeemers=[spend(txin)])
        ledger_fails(imp, tx, [utxow(W.UnspendableUTxONoDatumHash(frozenset({txin})))])
    else:
        tx = mk(imp, [txin], scripts=[script], redeemers=[spend(txin)], is_valid=False)
        ledger_accepts(imp, tx)
        assert imp.utxo_has(txin)


@lang_each
def test_ai_missing_phase_2_script_witness(lang: Language) -> None:
    """AI :170-181: the script, datum and redeemer dropped and the hash reset."""
    imp = TxImp(10)
    coll = imp.add_output([imp.address, 10 * ADA])
    txin, script, tx = plutus_spend(
        imp, lang, scripts=[], datums=[], redeemers=[], collateral=[coll], langs=set()
    )
    ledger_fails(imp, tx, [utxow(W.MissingScriptWitnessesUTXOW(frozenset({script.hash})))])


@lang_each
def test_ai_redeemer_with_incorrect_purpose(lang: Language) -> None:
    """AI :183-203: a minting redeemer ``(P.I 32, ExUnits 0 0)`` instead of the spending one."""
    imp = TxImp(10)
    coll = imp.add_output([imp.address, 10 * ADA])
    txin, script, tx = plutus_spend(
        imp, lang, redeemers=[(MINT, 0, PlutusInteger(32), (0, 0))], collateral=[coll]
    )
    ledger_fails(
        imp,
        tx,
        [
            utxow(W.ExtraRedeemers(((MINT, 0),))),
            utxow(W.MissingRedeemers((((SPEND, txin), script.hash),))),
            collect(NoRedeemer(spending_purpose(txin))),
        ],
    )


@lang_each
def test_ai_missing_witness_for_collateral_input(lang: Language) -> None:
    """AI :205-221: a 3-ada collateral input of a fresh key, without its witness."""
    imp = TxImp(10)
    k = imp.fresh_key()
    coll = imp.add_output([k.address(), 3 * ADA])
    _, _, tx = plutus_spend(imp, lang, collateral=[coll])
    ledger_fails(imp, tx, [utxow(W.MissingVKeyWitnessesUTXOW(frozenset({k.key_hash})))])


@pytest.mark.parametrize(("tag", "ix"), [(MINT, 2), (SPEND, 99)], ids=["minting", "spending"])
def test_ai_extra_redeemer(tag: int, ix: int) -> None:
    """AI :224-245 (PlutusV1 only): an extra redeemer ``(P.I 442, ExUnits 443 444)``."""
    imp = TxImp(10)
    txin = produce(imp, SUCCEEDS[V1])
    extra = (tag, ix, PlutusInteger(442), (443, 444))
    tx = mk(imp, [txin], scripts=[SUCCEEDS[V1]], datums=[DATUM], redeemers=[spend(txin), extra])
    ledger_fails(imp, tx, [utxow(W.ExtraRedeemers(((tag, ix),)))])


def _pool(imp: TxImp) -> bytes:
    """``registerPool``: a pool of the devnet state (``elements $ Map.keys pools``)."""
    return bytes(next(iter(imp.cert_state.pstate.ps_stake_pools)))


def _key_deposit(imp: TxImp) -> int:
    return int(imp.pparams.cpp_key_deposit.un_compact_coin)


@lang_each
def test_ai_no_extra_redeemers_on_same_script_certificates(lang: Language) -> None:
    """AI :258-278: ``RegTxCert``, ``DelegStake`` and ``UnRegTxCert`` of one script
    credential need two redeemers, ``Certifying 1`` and ``Certifying 2``; accepted.
    """
    imp = TxImp(10)
    script = SUCCEEDS_NO_DATUM[lang]
    cred = [1, script.hash]
    certs = [[0, cred], [2, cred, _pool(imp)], [1, cred]]
    dep = _key_deposit(imp)
    tx = mk(
        imp,
        [],
        certs=certs,
        scripts=[script],
        redeemers=[(CERT, 1, DATUM, EX), (CERT, 2, DATUM, EX)],
        deposits=dep,
        refunds=dep,
    )
    ledger_accepts(imp, tx)


def test_ai_multiple_equal_plutus_locked_certs() -> None:
    """AI :280-300 (PlutusV1 only): ``certsTxBodyL <>~ [Reg, Deleg, Deleg]`` is an ``OSet``,
    so the transaction holds ``Reg`` and one ``Deleg`` (``snoc`` drops the duplicate,
    libs/cardano-data/src/Data/OSet/Strict.hs), and the redeemer ``Certifying 2`` points
    past them: ``ExtraRedeemers``. On the wire the three certificates do not decode, in
    Haskell (``decodeOSet`` is ``decodeSetLikeEnforceNoDuplicates``, OSet/Strict.hs:109-110)
    or in vibe.
    """
    from vibe.cardano.binary.decoding import DecoderError

    imp = TxImp(10)
    script = SUCCEEDS[V1]
    cred = [1, script.hash]
    pool = _pool(imp)
    r = (PlutusInteger(32), (15_000, 5_000_000))
    args: dict[str, Any] = {
        "scripts": [script],
        "redeemers": [(CERT, 1, *r), (CERT, 2, *r)],
        "deposits": _key_deposit(imp),
    }
    with pytest.raises(DecoderError, match="does not match the total count"):
        imp.decode(mk(imp, [], certs=[[0, cred], [2, cred, pool], [2, cred, pool]], **args))
    tx = mk(imp, [], certs=[[0, cred], [2, cred, pool]], **args)
    ledger_fails(imp, tx, [utxow(W.ExtraRedeemers(((CERT, 2),)))])


# ---------------------------------------------------------------------------
# Alonzo, valid transactions (AV)
# ---------------------------------------------------------------------------


def send(imp: TxImp, outputs: Sequence[Any]) -> list[TxIn]:
    """``submitTx`` of a transaction with these outputs; their ``TxIn`` (``txInAt i``)."""
    from vibe.cardano.core_types import TxId

    tx = mk(imp, [], outputs=outputs)
    ledger_accepts(imp, tx)
    tid = TxId(TxImp.tx_id(tx))
    return [TxIn(tid, i) for i in range(len(outputs))]


def register(imp: TxImp, script: F.Script) -> bytes:
    """``registerStakeCredentialNoDeposit``: a ``RegTxCert`` (no witness); the account's
    reward address.
    """
    ledger_accepts(imp, mk(imp, [], certs=[[0, [1, script.hash]]], deposits=_key_deposit(imp)))
    return b"\xf0" + script.hash


def test_av_non_script_output_with_datum() -> None:
    """AV :49-63: a key output with a datum hash is spent without the datum."""
    imp = TxImp(10)
    alice = imp.fresh_key()
    (txin,) = send(imp, [out(alice.address(), 5 * ADA, datum_hash=hash_data(PlutusInteger(123)))])
    ledger_accepts(imp, mk(imp, [txin], signers=[alice]))


@lang_each
def test_av_validating_spend_script(lang: Language) -> None:
    """AV :73-77."""
    imp = TxImp(10)
    ledger_accepts(imp, plutus_spend(imp, lang)[2])


@lang_each
def test_av_not_validating_spend_script(lang: Language) -> None:
    """AV :79-83: ``submitPhase2Invalid_``: accepted with ``IsValid False``; the input stays."""
    imp = TxImp(10)
    txin, _, tx = plutus_spend(imp, lang, FAILS[lang], is_valid=False)
    ledger_accepts(imp, tx)
    assert imp.utxo_has(txin)


@lang_each
def test_av_validating_cert_script(lang: Language) -> None:
    """AV :85-92: a spend and a registration of the script credential (``genRegTxCert``,
    here ``RegDepositTxCert``, which the script witnesses).
    """
    imp = TxImp(10)
    cert_script = SUCCEEDS_NO_DATUM[lang]
    txin = produce(imp, SUCCEEDS[lang])
    dep = _key_deposit(imp)
    tx = mk(
        imp,
        [txin],
        certs=[[7, [1, cert_script.hash], dep]],
        scripts=list({SUCCEEDS[lang], cert_script}),
        datums=[DATUM],
        redeemers=[spend(txin), (CERT, 0, DATUM, EX)],
        deposits=dep,
    )
    ledger_accepts(imp, tx)


@lang_each
def test_av_validating_withdrawal_script(lang: Language) -> None:
    """AV :94-98: a zero withdrawal from the script's account."""
    imp = TxImp(10)
    script = SUCCEEDS_NO_DATUM[lang]
    account = register(imp, script)
    tx = mk(
        imp, [], withdrawals={account: 0}, scripts=[script], redeemers=[(REWARD, 0, DATUM, EX)]
    )
    ledger_accepts(imp, tx)


@lang_each
def test_av_acceptable_supplementary_datum(lang: Language) -> None:
    """AV :110-129: the datum of a new script output in the witnesses."""
    imp = TxImp(10)
    datum = PlutusInteger(123)
    o = out(script_addr(SUCCEEDS[lang].hash), 5 * ADA, datum_hash=hash_data(datum))
    ledger_accepts(imp, mk(imp, [], outputs=[o], datums=[datum]))


@lang_each
def test_av_not_validating_cert_script(lang: Language) -> None:
    """AV :145-152: a failing spend with a ``RegTxCert`` (no witness needed)."""
    imp = TxImp(10)
    txin = produce(imp, FAILS[lang])
    tx = mk(
        imp,
        [txin],
        certs=[[0, [1, SUCCEEDS_NO_DATUM[lang].hash]]],
        deposits=_key_deposit(imp),
        scripts=[FAILS[lang]],
        datums=[DATUM],
        redeemers=[spend(txin)],
        is_valid=False,
    )
    ledger_accepts(imp, tx)


@lang_each
def test_av_not_validating_withdrawal_script(lang: Language) -> None:
    """AV :154-159."""
    imp = TxImp(10)
    script = FAILS_NO_DATUM[lang]
    account = register(imp, script)
    tx = mk(
        imp,
        [],
        withdrawals={account: 0},
        scripts=[script],
        redeemers=[(REWARD, 0, DATUM, EX)],
        is_valid=False,
    )
    ledger_accepts(imp, tx)


@lang_each
def test_av_validating_scripts_everywhere(lang: Language) -> None:
    """AV :162-196: a Plutus and a timelock script for an input, a policy, a withdrawal
    and an ``UnRegTxCert`` each, the upper bound ``slot + 1``.
    """
    imp = TxImp(10)
    slot = int(imp.env.ledger_slot_no)
    keys = [imp.fresh_key() for _ in range(3)]
    timelocks = [[1, [[0, k.key_hash], [5, slot + 100 + i]]] for i, k in enumerate(keys)]
    tl_hash = [native_hash(t) for t in timelocks]
    plutus, other = SUCCEEDS[lang], SUCCEEDS_NO_DATUM[lang]
    ins = [produce(imp, plutus), imp.add_output([script_addr(tl_hash[0]), 20 * ADA])]
    mint = {other.hash: {b"Test Asset": 7}, tl_hash[1]: {b"Test Asset": 9}}
    accounts = []
    for h in (other.hash, tl_hash[2]):
        ledger_accepts(imp, mk(imp, [], certs=[[0, [1, h]]], deposits=_key_deposit(imp)))
        accounts.append(b"\xf0" + h)
    policies = sorted(mint)
    owner = imp.fresh_key()
    o = out(owner.address(), 5 * ADA, assets=mint)
    redeemers = [
        spend(ins[0]),
        (MINT, policies.index(other.hash), DATUM, EX),
        (REWARD, sorted(accounts).index(b"\xf0" + other.hash), DATUM, EX),
        (CERT, 0, DATUM, EX),
    ]
    tx = mk(
        imp,
        ins,
        outputs=[o],
        mint=mint,
        withdrawals=dict.fromkeys(sorted(accounts), 0),
        certs=[[1, [1, other.hash]], [1, [1, tl_hash[2]]]],
        refunds=2 * _key_deposit(imp),
        ttl=slot + 1,
        scripts=list({plutus, other}),
        native=timelocks,
        datums=[DATUM],
        redeemers=redeemers,
        signers=keys,
    )
    ledger_accepts(imp, tx)


@lang_each
def test_av_multiple_identical_certificates(lang: Language) -> None:
    """AV :198-212: two identical ``UnRegTxCert``s are one in the ``OSet``; from PV 9
    accepted (on the wire the duplicate does not decode, see
    :func:`test_ai_multiple_equal_plutus_locked_certs`).
    """
    imp = TxImp(10)
    script = SUCCEEDS_NO_DATUM[lang]
    register(imp, script)
    tx = mk(
        imp,
        [],
        certs=[[1, [1, script.hash]]],
        refunds=_key_deposit(imp),
        scripts=[script],
        redeemers=[(CERT, 0, DATUM, EX)],
    )
    ledger_accepts(imp, tx)


# ---------------------------------------------------------------------------
# Babbage, invalid (BI) and valid (BV)
# ---------------------------------------------------------------------------

ABCDE = PlutusByteString(b"abcde")


def test_bi_inline_datum_with_plutus_v1() -> None:
    """BI :46-60: ``CollectErrors [BadTranslation (InlineDatumsNotSupported (TxOutFromInput txIn))]``."""
    imp = TxImp(10)
    script = SUCCEEDS[V1]
    (txin,) = send(imp, [out(script_addr(script.hash), 5 * ADA, inline=PlutusInteger(0))])
    tx = mk(imp, [txin], scripts=[script], redeemers=[spend(txin)])
    ledger_fails_typed(
        imp,
        tx,
        [
            collect(
                BadTranslation(BabbageContextError(InlineDatumsNotSupported(TxOutFromInput(txin))))
            )
        ],
    )


@babbage_lang_each
def test_bi_extra_redeemers_redeemer_pointer_points_to_nothing(lang: Language) -> None:
    """BI :98-112: a minting redeemer ``AsIx 2`` with no policy."""
    from vibe.cardano.ledger.eras.alonzo.plutus.context import PlutusPurpose, PurposeTag

    imp = TxImp(10)
    txin = produce(imp, SUCCEEDS[lang])
    tx = mk(
        imp,
        [txin],
        scripts=[SUCCEEDS[lang]],
        datums=[DATUM],
        redeemers=[spend(txin), (MINT, 2, PlutusInteger(5), (0, 0))],
    )
    prp = PlutusPurpose(PurposeTag.MINTING, 2, None)
    ledger_fails_typed(
        imp,
        tx,
        [
            utxow(W.ExtraRedeemers(((MINT, 2),))),
            collect(BadTranslation(BabbageContextError(RedeemerPointerPointsToNothing(prp)))),
        ],
    )


@babbage_lang_each
def test_bi_inline_datum_with_a_failing_script(lang: Language) -> None:
    """BI :114-122: ``evenDatum`` on the inline datum 1 fails: ``submitPhase2Invalid_``."""
    imp = TxImp(10)
    script = FAILS[lang]
    (txin,) = send(imp, [out(script_addr(script.hash), 5 * ADA, inline=PlutusInteger(1))])
    ledger_accepts(imp, mk(imp, [txin], scripts=[script], redeemers=[spend(txin)], is_valid=False))


@babbage_lang_each
def test_bi_inline_datum_and_ref_script_and_redundant_script_witness(lang: Language) -> None:
    """BI :150-176: the script both as a reference script and in the witnesses."""
    imp = TxImp(10)
    script = SUCCEEDS[lang]
    holder = imp.fresh_key()
    d_in, s_in = send(
        imp,
        [
            out(script_addr(script.hash), 5 * ADA, inline=ABCDE),
            out(holder.address(), 5 * ADA, ref=script),
        ],
    )
    tx = mk(imp, [d_in], reference_inputs=[s_in], scripts=[script], redeemers=[spend(d_in)])
    ledger_fails(imp, tx, [utxow(W.ExtraneousScriptWitnessesUTXOW(frozenset({script.hash})))])


@babbage_lang_each
def test_bi_inline_datum_with_redundant_datum_witness(lang: Language) -> None:
    """BI :178-196: a datum witness ``P.I 1`` for an inline-datum spend."""
    imp = TxImp(10)
    script = SUCCEEDS[lang]
    (txin,) = send(imp, [out(script_addr(script.hash), 5 * ADA, inline=ABCDE)])
    redundant = PlutusInteger(1)
    tx = mk(imp, [txin], scripts=[script], datums=[redundant], redeemers=[spend(txin)])
    ledger_fails(
        imp,
        tx,
        [utxow(W.NotAllowedSupplementalDatums(frozenset({hash_data(redundant)}), frozenset()))],
    )


@babbage_lang_each
def test_bi_no_such_thing_as_a_reference_datum(lang: Language) -> None:
    """BI :198-226: a reference input's inline datum does not witness a datum hash."""
    imp = TxImp(10)
    script = FAILS[lang]
    holder = imp.fresh_key()
    inline_in, hash_in = send(
        imp,
        [
            out(holder.address(), 5 * ADA, inline=ABCDE),
            out(script_addr(script.hash), 5 * ADA, datum_hash=hash_data(ABCDE)),
        ],
    )
    tx = mk(
        imp, [hash_in], reference_inputs=[inline_in], scripts=[script], redeemers=[spend(hash_in)]
    )
    ledger_fails(
        imp, tx, [utxow(W.MissingRequiredDatums(frozenset({hash_data(ABCDE)}), frozenset()))]
    )


NATIVE_ALWAYS_FAILS = [2, []]
"""``nativeAlwaysFails = RequireAnyOf []`` (Shelley Era.hs)."""
NATIVE_ALWAYS_SUCCEEDS = [1, []]
"""``nativeAlwaysSucceeds = RequireAllOf []``."""


def test_bv_native_reference_scripts_must_not_be_witnessed() -> None:
    """BV :36-50: a reference input holding ``nativeAlwaysFails``."""
    imp = TxImp(10)
    (ref_in,) = send(imp, [out(imp.fresh_key().address(), 5 * ADA, ref=NATIVE_ALWAYS_FAILS)])
    ledger_accepts(imp, mk(imp, [], reference_inputs=[ref_in]))


def test_bv_spend_native_script_output_with_reference_script() -> None:
    """BV :52-69."""
    imp = TxImp(10)
    sh = native_hash(NATIVE_ALWAYS_SUCCEEDS)
    locked, ref_in = send(
        imp,
        [
            out(script_addr(sh), 5 * ADA),
            out(imp.fresh_key().address(), 5 * ADA, ref=NATIVE_ALWAYS_SUCCEEDS),
        ],
    )
    ledger_accepts(imp, mk(imp, [locked], reference_inputs=[ref_in]))


@pytest.mark.parametrize("witness", [False, True], ids=["no_data_witness", "data_witness"])
def test_bv_reference_input_with_data_hash(witness: bool) -> None:
    """BV :71-91 and :93-116: a reference input with a datum hash, with or without the
    datum in the witnesses; both accepted.
    """
    imp = TxImp(10)
    k = imp.fresh_key()
    plain, hashed = send(
        imp, [out(k.address(), 5 * ADA), out(k.address(), 5 * ADA, datum_hash=hash_data(ABCDE))]
    )
    tx = mk(
        imp, [plain], reference_inputs=[hashed], signers=[k], datums=[ABCDE] if witness else ()
    )
    ledger_accepts(imp, tx)


@babbage_lang_each
def test_bv_with_an_inline_datum(lang: Language) -> None:
    """BV :120-132: a reference input to a script output with an inline datum."""
    imp = TxImp(10)
    (ref_in,) = send(
        imp, [out(script_addr(SUCCEEDS[lang].hash), 5 * ADA, inline=PlutusInteger(0))]
    )
    ledger_accepts(imp, mk(imp, [], reference_inputs=[ref_in]))


@babbage_lang_each
@pytest.mark.parametrize("inline", [False, True], ids=["datum_hash", "inline_datum"])
def test_bv_passed_as_a_reference_script(lang: Language, inline: bool) -> None:
    """BV :134-151 and :153-171: the spent script comes from a reference input; the
    output's datum is ``spendDatum``'s hash (``fixupOutputDatums``) or an inline ``P.I 0``.
    """
    imp = TxImp(10)
    script = SUCCEEDS[lang]
    datum: dict[str, Any] = (
        {"inline": PlutusInteger(0)} if inline else {"datum_hash": hash_data(DATUM)}
    )
    locked, ref_in = send(
        imp,
        [
            out(script_addr(script.hash), 5 * ADA, **datum),
            out(imp.fresh_key().address(), 5 * ADA, ref=script),
        ],
    )
    tx = mk(
        imp,
        [locked],
        reference_inputs=[ref_in],
        datums=() if inline else [DATUM],
        redeemers=[spend(locked)],
        langs={lang},
    )
    ledger_accepts(imp, tx)


@babbage_lang_each
def test_bv_use_a_reference_script_to_authorize_a_delegation_certificate(lang: Language) -> None:
    """BV :173-192: ``genRegTxCert`` (here ``RegDepositTxCert``) witnessed by a reference script."""
    imp = TxImp(10)
    script = SUCCEEDS_NO_DATUM[lang]
    k = imp.fresh_key()
    plain, ref_in = send(imp, [out(k.address(), 5 * ADA), out(k.address(), 5 * ADA, ref=script)])
    dep = _key_deposit(imp)
    tx = mk(
        imp,
        [plain],
        reference_inputs=[ref_in],
        certs=[[7, [1, script.hash], dep]],
        deposits=dep,
        redeemers=[(CERT, 0, DATUM, EX)],
        langs={lang},
        signers=[k],
    )
    ledger_accepts(imp, tx)


# ---------------------------------------------------------------------------
# Conway (C)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("pv", [10, 11])
@pytest.mark.parametrize("bad", ["mismatched", "missing"])
def test_c_pp_view_hashes_dont_match(pv: int, bad: str) -> None:
    """C :57-74 (``whenMajorVersionAtMost @10``: ``PPViewHashesDontMatch``) and :77-97
    (``disableInConformanceIt``, from PV 11: ``ScriptIntegrityHashMismatch`` with the
    ``ScriptIntegrity`` bytes, the redeemers, the datums and the PlutusV2 language view).
    ``setupBadPPViewHashTx`` (:129-151): ``coinsPerUTxOByte`` 1, a 1-ada output to
    ``alwaysSucceedsWithDatum`` V2 with a stake reference, spent.
    """
    from vibe.cardano.ledger.core.coin import CoinPerByte, CompactCoin

    imp = TxImp(pv)
    imp.set_pparams(cpp_coins_per_u_tx_o_byte=CoinPerByte(CompactCoin(1)))
    script = SUCCEEDS[V2]
    stake = imp.fresh_key()
    addr = b"\x10" + script.hash + stake.key_hash
    (txin,) = send(imp, [out(addr, 1 * ADA, datum_hash=hash_data(DATUM))])
    supplied = b"\x31" * 32 if bad == "mismatched" else None
    pre: list[bytes | None] = []
    tx = mk(
        imp,
        [txin],
        scripts=[script],
        datums=[DATUM],
        redeemers=[spend(txin)],
        script_integrity=supplied,
        preimage=pre,
    )
    (good,) = pre
    assert good is not None
    mismatch = Mismatch(supplied, h32(good))
    expected = (
        W.PPViewHashesDontMatch(mismatch)
        if pv <= 10
        else W.ScriptIntegrityHashMismatch(mismatch, good)
    )
    ledger_fails(imp, tx, [utxow(expected)])


def test_c_spo_vote_without_its_witness() -> None:
    """C :99-128: an SPO's vote on an ``InfoAction`` without the pool key's witness.
    The Imp test first votes with the witness; that set-up vote is left out.
    """
    from .....plutus.ledger.test_conway_utxos_spec_imp import GovImp
    from .test_utxo_spec_imp import _pool_reg

    gov = GovImp()
    imp = gov.imp
    proposal_tx = imp.tx(k20=[gov.proposal([6])], deposits=gov.deposit)
    ledger_accepts(imp, proposal_tx)
    gaid = [TxImp.tx_id(proposal_tx), 0]
    spo, reward = imp.fresh_key(), imp.fresh_key()
    pool_deposit = int(imp.pparams.cpp_pool_deposit.un_compact_coin)
    ledger_accepts(
        imp, mk(imp, [], certs=[_pool_reg(imp, spo, reward)], deposits=pool_deposit, signers=[spo])
    )
    votes = {(4, spo.key_hash): {tuple(gaid): [1, None]}}
    tx = mk(imp, [], votes=votes)
    ledger_fails(imp, tx, [utxow(W.MissingVKeyWitnessesUTXOW(frozenset({spo.key_hash})))])
    ledger_accepts(imp, mk(imp, [], votes=votes, signers=[spo]))


def test_shelley_pool_spec_owner_without_a_vkey_witness() -> None:
    """Shelley ``PoolSpec`` "register a pool with an owner w/o a vkey witness"
    (shelley/impl/testlib/Test/Cardano/Ledger/Shelley/Imp/PoolSpec.hs:79-96): the pool key
    signs, the owner does not; ``MissingVKeyWitnessesUTXOW {owner}``.
    """
    from .test_utxo_spec_imp import _pool_reg

    imp = TxImp(10)
    operator, owner, reward = imp.fresh_key(), imp.fresh_key(), imp.fresh_key()
    ledger_accepts(imp, mk(imp, [], certs=[[0, [0, reward.key_hash]]], deposits=_key_deposit(imp)))
    cert = _pool_reg(imp, operator, reward)
    cert[7] = cset([owner.key_hash])
    dep = int(imp.pparams.cpp_pool_deposit.un_compact_coin)
    tx = mk(imp, [], certs=[cert], deposits=dep, signers=[operator])
    ledger_fails(imp, tx, [utxow(W.MissingVKeyWitnessesUTXOW(frozenset({owner.key_hash})))])
    ledger_accepts(imp, mk(imp, [], certs=[cert], deposits=dep, signers=[operator, owner]))


# ---------------------------------------------------------------------------
# The ``disableInConformanceIt`` cases (wave V): each runs at Conway, only the
# post-submit conformance hook is off (Shelley/ImpTest.hs:836-842)
# ---------------------------------------------------------------------------


def test_s_bootstrap_valid_witnesses() -> None:
    """S :40-45 "Valid Witnesses": an output to a fresh bootstrap address, spent with the
    bootstrap witness ``fixupTx`` adds (``updateAddrTxWits``, Shelley/ImpTest.hs:1150-1177):
    ``submitTx_``, accepted by the whole LEDGER (UTXOW, UTXO).
    """
    imp = TxImp(10)
    alice = ByronKey(1)
    txin = imp.add_output([alice.address, 2 * ADA])
    ledger_accepts(imp, mk(imp, [txin], boot_signers=[alice]))
    assert not imp.utxo_has(txin)


def test_s_bootstrap_invalid_witnesses() -> None:
    """S :47-67 "InvalidWitnessesUTXOW": the bootstrap witness signs the hash of the body
    before ``fixupTx`` (only the input), so its signature fails:
    ``InvalidWitnessesUTXOW [aliceVKey]``.
    """
    imp = TxImp(10)
    alice = ByronKey(2)
    txin = imp.add_output([alice.address, 2 * ADA])
    unfixed = _map(
        [(cbor2.dumps(0), _txins([txin])), (cbor2.dumps(1), _arr([])), (cbor2.dumps(2), b"\x00")]
    )
    bad = alice.witness(h32(unfixed))
    tx = mk(imp, [txin], boot_wits=[bad])
    ledger_fails(imp, tx, [utxow(W.InvalidWitnessesUTXOW((alice.vk,)))])


def flip_is_valid(cbor: bytes) -> bytes:
    """The same transaction with ``IsValid False`` (``isPhase2ValidTxL .~ Phase2Invalid``):
    the flag is not in the body, so the TxId and the signatures stay.
    """
    from vibe.cardano.ledger.eras.alonzo.block_body import AlonzoSegWitTx

    p = AlonzoSegWitTx.from_tx_bytes(cbor)
    assert p.is_valid
    return b"\x84" + p.body + p.wits + b"\xf4" + (p.aux_data or b"\xf6")


def submit_phase2_invalid(imp: TxImp, cbor: bytes) -> None:
    """``submitPhase2Invalid_`` (Alonzo/ImpTest.hs:514-539): with ``IsValid True`` LEDGER
    fails with exactly one ``ValidationTagMismatch Phase2Valid (FailedUnexpectedly _)``
    (``impScriptPredicateFailure``); then the same transaction with ``IsValid False`` is
    accepted. The failure descriptions carry the script's own bytes and log, and the
    scripts here are not PlutusTx's (see the module docstring), so they are compared by
    constructor and count, not by text.
    """
    from vibe.cardano.ledger.api import mempool
    from vibe.cardano.ledger.eras.alonzo.rules.utxos import FailedUnexpectedly
    from vibe.cardano.ledger.eras.conway.rules.utxos import ValidationTagMismatch
    from vibe.cardano.ledger.eras.conway.rules.utxow import UtxoFailure

    before = imp.state
    got = imp.apply_ledger(cbor)
    assert isinstance(got, mempool.ApplyTxError), "a failing script passed"
    (f,) = got.failures
    assert isinstance(f, ConwayUtxowFailure) and isinstance(f.failure, UtxoFailure)
    assert isinstance(f.failure.failure, UtxosFailure)
    tag = f.failure.failure.failure
    assert isinstance(tag, ValidationTagMismatch) and tag.is_valid is True
    assert isinstance(tag.description, FailedUnexpectedly) and len(tag.description.failures) == 1
    assert imp.state is before
    ledger_accepts(imp, flip_is_valid(cbor))


TOKEN = b"vibe-token"
"""``mkTokenMintingTx``'s ``arbitrary`` asset name, fixed; its count is 7 (``choose (1, 10)``)."""
NO_DATUM_REDEEMER = PlutusInteger(0)
"""The redeemer of ``alwaysSucceedsNoDatum`` and ``alwaysFailsNoDatum`` in
``scriptTestContexts`` (``PlutusArgs (P.I 0) Nothing``, Alonzo/ImpTest.hs:401, :403)."""


def mint_tx(imp: TxImp, script: F.Script, **kw: Any) -> bytes:
    """``mkTokenMintingTx sh`` (Mary/ImpTest.hs:46-56), fixed up: 7 of one asset under the
    policy, sent to a fresh key address, the script and its minting redeemer added.
    """
    ma = {script.hash: {TOKEN: 7}}
    o = out(imp.fresh_key().address(), 5 * ADA, assets=ma)
    return mk(
        imp,
        [],
        outputs=[o],
        mint=ma,
        scripts=[script],
        redeemers=[(MINT, 0, NO_DATUM_REDEEMER, EX)],
        **kw,
    )


@lang_each
def test_av_validating_mint_script(lang: Language) -> None:
    """AV :102-103 "Validating MINT script": ``submitTx_`` of ``mkTokenMintingTx
    alwaysSucceedsNoDatumHash``, accepted; the tokens are in the new output.
    """
    from vibe.cardano.core_types import TxId

    imp = TxImp(10)
    tx = mint_tx(imp, SUCCEEDS_NO_DATUM[lang])
    ledger_accepts(imp, tx)
    minted = imp.state.ls_utxo_state.utxos_utxo.un_utxo[TxIn(TxId(TxImp.tx_id(tx)), 0)]
    policy = SUCCEEDS_NO_DATUM[lang].hash
    assert minted.value() == (5 * ADA, {bytes(policy): {TOKEN: 7}})


@lang_each
def test_av_not_validating_mint_script(lang: Language) -> None:
    """AV :107-108 "Not validating MINT script": ``submitPhase2Invalid_`` of
    ``mkTokenMintingTx alwaysFailsNoDatumHash``.
    """
    imp = TxImp(10)
    submit_phase2_invalid(imp, mint_tx(imp, FAILS_NO_DATUM[lang]))


def malformed(lang: Language) -> F.Script:
    """``malformedPlutus = Plutus (PlutusBinary "invalid")`` (Alonzo/ImpTest.hs:420-421)."""
    return _fixture().Script(lang, b"invalid")


MALFORMED_DATUM = PlutusInteger(7)
"""``malformedPlutus``'s ``scriptTestContexts`` entry: ``PlutusArgs (P.I 0) (Just (P.I 7))``
(Alonzo/ImpTest.hs:400): ``produceScript`` gives its output this datum's hash
(``fixupOutputDatums``) and ``fixupDatums`` adds the datum."""


@babbage_lang_each
def test_bi_malformed_script_witnesses(lang: Language) -> None:
    """BI :67-77 "MalformedScriptWitnesses": ``produceScript`` of the malformed script's hash,
    spent; ``fixupTx`` adds the script, the datum, the redeemer and collateral:
    ``MalformedScriptWitnesses {scriptHash}`` alone (UTXOS evaluates nothing once a
    failure is recorded, ``ifFailureFree``).
    """
    imp = TxImp(10)
    script = malformed(lang)
    txin = imp.add_output(
        out(script_addr(script.hash), 20 * ADA, datum_hash=hash_data(MALFORMED_DATUM))
    )
    tx = mk(
        imp,
        [txin],
        scripts=[script],
        datums=[MALFORMED_DATUM],
        redeemers=[(SPEND, txin, PlutusInteger(0), EX)],
    )
    ledger_fails(imp, tx, [utxow(W.MalformedScriptWitnesses(frozenset({script.hash})))])


@babbage_lang_each
def test_bi_malformed_reference_scripts(lang: Language) -> None:
    """BI :80-95 "MalformedReferenceScripts": an output to a fresh key address with the
    malformed script as its reference script: ``MalformedReferenceScripts {scriptHash}``.
    """
    imp = TxImp(10)
    script = malformed(lang)
    o = out(imp.fresh_key().address(), 5 * ADA, ref=script)
    ledger_fails(
        imp,
        mk(imp, [], outputs=[o]),
        [utxow(W.MalformedReferenceScripts(frozenset({script.hash})))],
    )


@babbage_lang_each
def test_bi_use_a_collateral_output(lang: Language) -> None:
    """BI :125-147 "Use a collateral output": ``alwaysFailsWithDatum`` locks an output with
    the datum hash of ``B "abcde"``; it is spent with a 5-ada collateral input and a 2-ada
    collateral return to the collateral's key (``freshKeyAddr_``; PV 10 is before 12), the
    datum in the witnesses: ``submitPhase2Invalid_``. The ``IsValid False`` transaction
    keeps the script input, consumes the collateral and puts the return at index
    ``length outputs`` (``impBabbageExpectTxSuccess``, Babbage/ImpTest.hs:104-121).
    """
    from vibe.cardano.core_types import TxId

    imp = TxImp(10)
    script = FAILS[lang]
    (txin,) = send(imp, [out(script_addr(script.hash), 5 * ADA, datum_hash=hash_data(ABCDE))])
    owner = imp.fresh_key()
    coll = imp.add_output([owner.address(), 5 * ADA])
    ret = [owner.address(), 2 * ADA]
    tx = mk(
        imp,
        [txin],
        scripts=[script],
        datums=[ABCDE],
        redeemers=[spend(txin, NO_DATUM_REDEEMER)],
        collateral=[coll],
        collateral_return=ret,
        signers=[owner],
    )
    submit_phase2_invalid(imp, tx)
    utxo = imp.state.ls_utxo_state.utxos_utxo.un_utxo
    assert txin in utxo and coll not in utxo
    returned = utxo[TxIn(TxId(TxImp.tx_id(tx)), 1)]  # one output: the change
    assert returned.coin() == 2 * ADA
    assert TxIn(TxId(TxImp.tx_id(tx)), 0) not in utxo
