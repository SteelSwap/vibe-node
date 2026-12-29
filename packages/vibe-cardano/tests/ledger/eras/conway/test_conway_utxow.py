"""M7.4.8: Conway's UTXOW rule decides the witness checks as Haskell does, and encodes them alike.

Evidence:

* the frozen apply_tx corpus (500 devnet transactions judged by cardano-node 11.2.4,
  ``tests/conformance/vectors/ledger/apply_tx.jsonl``): each transaction the ledger judged
  (``applyTx``) is run through :class:`UTXOW` against the UTxO the mempool held before it
  (the start snapshot, then every accepted transaction's inputs removed and outputs
  added). The UTXOW failures vibe returns, other than the UTXO sub-rule's, are the
  ``ConwayUtxowFailure`` items of the frozen ``err_cbor`` in order and byte for byte
  (``bad_signature``, ``missing_witness``, ``wrong_signer``), and none for the others;
* the frozen mutation corpus (``tests/conformance/differential/tx/vectors/
  mutations.jsonl.gz``, judged by the 11.2.4 ledger oracle): the same comparison for every
  mutant the ledger judged, against the state before its base transaction
  (``InvalidWitnessesUTXOW`` of a changed body, ``MissingVKeyWitnessesUTXOW`` of an added
  pool registration, ``MissingTxBodyMetadataHash``, ``PPViewHashesDontMatch`` and
  ``ExtraRedeemers`` of an out-of-range redeemer);
* hand-checked encodings of every constructor from the ``Sum``/``ToGroup``/``To`` coders
  (cardano-ledger 8af7a3a9 Conway/Rules/Utxow.hs:230-256), and the helpers' rules
  transcribed from the Imp ``UtxowSpec`` of the Shelley, Alonzo, Babbage and Conway
  testlibs.

UTXOW runs as LEDGER runs it (Conway/Rules/Ledger.hs:439-451): ``Shelley.UtxoEnv slot pp
certState`` with the certificate state before CERTS, the ``UTxOState`` (without the
proposals GOV puts into it, Ledger.hs:433-435: no UTXOW, UTXO or UTXOS check reads them,
and only the failures are compared), and the ``AlonzoStAnnTx`` of ``mkStAnnTx`` (``mkAlonzoStAnnTx ei sysStart pp utxo mempty tx``,
Alonzo.hs:127-170; Shelley/API/Mempool.hs ``defaultApplyTxWithValidation``), with the
devnet ``Globals`` the node's ledger has (``txdiff.devnet_globals``). Its sub-rule is the
real ``EraRule "UTXO"`` (``trans @(EraRule "UTXO" era)``, Babbage/Rules/Utxow.hs:406), so
the comparison covers every ``ConwayUtxowFailure`` item, the ``UtxoFailure`` ones too. The
state each transaction is judged on is the library MEMPOOL's, threaded through the corpus's
accepted transactions (the UTxO and the certificate state as Haskell's mempool holds them,
consensus Mempool/Update.hs:342-347). M7.4.21 moved these tests off their stand-in UTXO.
"""

from __future__ import annotations

import ast
import dataclasses
import gzip
import hashlib
import json
import zlib
from functools import cache
from typing import Any

import pytest
from nacl.signing import SigningKey

from vibe.cardano.binary.decoding import Decoder, Version, decode_full_decoder
from vibe.cardano.binary.encoder import Encoder, serialize
from vibe.cardano.core_types import BootstrapWitness, TxId, TxIn, WitVKey
from vibe.cardano.ledger.core.address import (
    AccountAddress,
    AccountId,
    BootstrapAddress,
    bootstrap_key_hash,
)
from vibe.cardano.ledger.core.base_types import Mismatch, Network, ProtVer
from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
from vibe.cardano.ledger.core.keys import bootstrap_wit_key_hash, hash_key
from vibe.cardano.ledger.core.plutus.language import Language, Plutus, PlutusBinary
from vibe.cardano.ledger.core.rules.validation_mode import LBL_STATIC
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.core.tx_out import (
    DatumHash,
    InlineDatum,
    NativeScript,
    mk_tx_out,
)
from vibe.cardano.ledger.eras.allegra.scripts import (
    ValidityInterval,
    dec_timelock,
    mk_require_signature,
    mk_time_start,
)
from vibe.cardano.ledger.eras.alonzo.rules import utxow as A
from vibe.cardano.ledger.eras.alonzo.script_integrity import mk_script_integrity
from vibe.cardano.ledger.eras.alonzo.scripts import (
    PlutusScript,
    TimelockScript,
    hash_script,
    mk_plutus_script,
)
from vibe.cardano.ledger.eras.alonzo.tx_aux_data import (
    alonzo_tx_aux_data_plutus_scripts,
    validate_alonzo_tx_aux_data,
)
from vibe.cardano.ledger.eras.alonzo.tx_wits import alonzo_tx_wits_fields
from vibe.cardano.ledger.eras.babbage.rules import utxow as B
from vibe.cardano.ledger.eras.babbage.utxo import (
    get_babbage_scripts_provided,
    get_babbage_supplemental_data_hashes,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    DRepVoter,
    StakePoolVoter,
    VotingProcedures,
)
from vibe.cardano.ledger.eras.conway.rules import utxo as U
from vibe.cardano.ledger.eras.conway.rules import utxow as W
from vibe.cardano.ledger.eras.conway.rules.ledger import conway_mk_st_ann_tx
from vibe.cardano.ledger.eras.conway.scripts import (
    AsIxItem,
    ConwayPurposeAsIxItem,
    ConwayPurposeTag,
)
from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx
from vibe.cardano.ledger.eras.conway.tx_body import ConwayTxBodyRaw
from vibe.cardano.ledger.eras.conway.tx_cert import (
    ConwayRegCert,
    ConwayUnRegCert,
    RegPool,
    RetirePool,
)
from vibe.cardano.ledger.eras.conway.utxo import (
    get_conway_scripts_needed,
    get_conway_wits_vkey_needed,
    spending_scripts_needed,
    withdrawing_scripts_needed,
)
from vibe.cardano.ledger.eras.shelley.ledger_state import decode_new_epoch_state
from vibe.cardano.ledger.eras.shelley.rules import utxow as S
from vibe.cardano.ledger.eras.shelley.rules.utxo import UtxoEnv
from vibe.cardano.ledger.small_steps import (
    GLOBAL_ASSERTION_POLICY,
    TRC,
    VALIDATE_ALL,
    ApplySTSOpts,
    EventPolicy,
    ValidateSuchThat,
    apply_sts_opts,
)

from ._apply_tx_rows import (
    CONWAY,
    META,
    REPO,
    ROWS,
    decode,
    ledger_failures,
    raw,
    snapshot_pparams,
)

PP = snapshot_pparams()
SLOT = META["mempool_start"]["slot"]
MUTATIONS = (
    REPO / "tests" / "conformance" / "differential" / "tx" / "vectors" / "mutations.jsonl.gz"
)
OPTS = ApplySTSOpts(GLOBAL_ASSERTION_POLICY, VALIDATE_ALL, EventPolicy.EVENT_POLICY_DISCARD)
#: ``CONWAY_MEMPOOL_FAILURE``: ``ConwayMempoolFailure``'s tag in ``ConwayLedgerPredFailure``;
#: the MEMPOOL rule refused the transaction before LEDGER ran UTXOW.
_MEMPOOL_FAILURE = 7


@cache
def _mempool_start() -> tuple[Any, Any, Any]:
    """The globals, ``LedgerEnv`` and ``LedgerState`` the mempool starts from: the ticked
    ``NewEpochState`` at ``S + 1`` (``mkMempoolEnv``/``mkMempoolState``,
    Shelley/API/Mempool.hs:363-385) and the devnet ``Globals`` with the HFC summary's epoch
    info (horizon slot 2000), as ``test_ledger_apply_tx_vectors`` runs the MEMPOOL.
    """
    from vibe.cardano.ledger.api import mempool
    from vibe.tools.conformance.txdiff import devnet_globals

    nes = decode_new_epoch_state(bytes.fromhex(META["mempool_start"]["nes_cbor"]))
    return devnet_globals(), mempool.mk_mempool_env(nes, SLOT), mempool.mk_mempool_state(nes)


def _hand_state(utxo: dict[TxIn, Any]) -> Any:
    """The mempool's starting ``LedgerState`` with ``utxo`` as its UTxO."""
    _, _, ls = _mempool_start()
    us = dataclasses.replace(ls.ls_utxo_state, utxos_utxo=UTxO(utxo))
    return dataclasses.replace(ls, ls_utxo_state=us)


def _decode_tx(cbor: bytes) -> Any:
    return decode_full_decoder(CONWAY, "Tx", decode_conway_tx, cbor)


def _run_utxow(ls: Any, cbor: bytes, opts: ApplySTSOpts = OPTS) -> tuple[Any, list[Any]]:
    """UTXOW on ``cbor`` against the ledger state ``ls``, as LEDGER runs it
    (Conway/Rules/Ledger.hs:439-451): the decoded transaction and the failures.
    """
    g, env, _ = _mempool_start()
    tx = _decode_tx(cbor)
    us = ls.ls_utxo_state
    pp = env.ledger_pp
    ann = conway_mk_st_ann_tx(g.epoch_info, g.system_start, pp, us.utxos_utxo, {}, tx)
    ctx = TRC(UtxoEnv(env.ledger_slot_no, pp, ls.ls_cert_state), us, ann)
    _, failures = apply_sts_opts(W.UTXOW, opts, ctx, g)
    return tx, failures


def _utxow_items(err_cbor_hex: str, with_utxo: bool = False) -> tuple[list[bytes], set[int]]:
    """The frozen ``ConwayUtxowFailure`` items (without the ``UtxoFailure`` ones unless
    ``with_utxo``), and the tags of the other ``ConwayLedgerPredFailure`` items.
    """
    items: list[bytes] = []
    other: set[int] = set()
    for item in ledger_failures(err_cbor_hex):

        def peel(d: Decoder) -> tuple[int, bytes | None]:
            d.decode_list_len_of(2)
            tag = d.decode_word()
            if tag != 1:
                d.skip_term()  # type: ignore[attr-defined]
                return tag, None
            return tag, raw(d)

        tag, utxow = decode(item, peel)
        if utxow is None:
            other.add(tag)
        elif with_utxo or utxow[1] != 0:  # [0, utxo]: the UTXO sub-rule's
            items.append(utxow)
    return items, other


def _encoded(failures: list[Any], with_utxo: bool = False) -> list[bytes]:
    return [
        serialize(CONWAY, f) for f in failures if with_utxo or not isinstance(f, W.UtxoFailure)
    ]


@dataclasses.dataclass(frozen=True)
class Judged:
    """One judged transaction: vibe's and Haskell's ``ConwayUtxowFailure`` items, without
    the ``UtxoFailure`` ones (``got``, ``want``) and with them (``got_all``, ``want_all``).
    """

    kind: str
    n: int
    got: list[bytes]
    want: list[bytes]
    got_all: list[bytes]
    want_all: list[bytes]


@cache
def _corpus() -> tuple[dict[int, Any], list[Judged]]:
    """Thread the corpus through the library MEMPOOL: the ``LedgerState`` before each row,
    and the UTXOW items of every judged row.
    """
    from vibe.cardano.ledger.api import mempool

    g, env, state = _mempool_start()
    pre: dict[int, Any] = {}
    judged = []
    for r in ROWS:
        n = int(r["n"])
        pre[n] = state
        if not r["accepted"] and r["stage"] != "applyTx":
            continue  # refused by the decoder or by txMeasure: UTXOW never ran
        cbor = bytes.fromhex(r["cbor"])
        _, failures = _run_utxow(state, cbor)
        expected: list[bytes] = []
        expected_all: list[bytes] = []
        if not r["accepted"]:
            expected, other = _utxow_items(r["err_cbor"])
            if _MEMPOOL_FAILURE in other:
                continue
            expected_all, _ = _utxow_items(r["err_cbor"], with_utxo=True)
        judged.append(
            Judged(
                r["kind"],
                n,
                _encoded(failures),
                expected,
                _encoded(failures, with_utxo=True),
                expected_all,
            )
        )
        if r["accepted"]:
            got = mempool.apply_tx_with_full_validation(g, env, state, _decode_tx(cbor))
            assert not isinstance(got, mempool.ApplyTxError), n
            state = got[0]
    return pre, judged


def _haskell(r: dict[str, Any]) -> dict[str, Any]:
    h = r["haskell"]
    return h if isinstance(h, dict) else ast.literal_eval(h)


@cache
def _mutations() -> list[dict[str, Any]]:
    with gzip.open(MUTATIONS, "rt") as f:
        return [json.loads(x) for x in f if x.strip()]


def _corpus_kinds() -> list[str]:
    return sorted({r["kind"] for r in ROWS if r["accepted"] or r["stage"] == "applyTx"})


def _mutation_kinds() -> list[str]:
    return sorted({r["kind"] for r in _mutations() if _haskell(r)["stage"] != "undecodable"})


# ---------------------------------------------------------------------------
# The frozen corpora
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", _corpus_kinds())
def test_corpus_utxow_failures_equal_haskell(kind: str) -> None:
    _, judged = _corpus()
    rows = [j for j in judged if j.kind == kind]
    for j in rows:
        assert [g.hex() for g in j.got] == [w.hex() for w in j.want], j.n
        assert [g.hex() for g in j.got_all] == [w.hex() for w in j.want_all], j.n
    if kind in ("bad_signature", "missing_witness", "wrong_signer"):
        assert rows and all(j.want for j in rows)


def test_corpus_counts() -> None:
    _, judged = _corpus()
    assert len(judged) == 413
    assert sum(1 for j in judged if j.want) == 70
    # The rows whose UTXOW failures hold UTXO's: compared byte for byte since M7.4.21.
    assert sum(1 for j in judged if len(j.want_all) > len(j.want)) == 125


@pytest.mark.parametrize("kind", _mutation_kinds())
def test_mutation_utxow_failures_equal_haskell(kind: str) -> None:
    pre, _ = _corpus()
    compared = 0
    for r in _mutations():
        h = _haskell(r)
        if r["kind"] != kind or h["mempool_stage"] not in (None, "applyTx"):
            continue  # txMeasurePhase1 (oversize_over_limit) refuses before the ledger
        want: list[bytes] = []
        want_all: list[bytes] = []
        if h["err_cbor"]:
            want, other = _utxow_items(h["err_cbor"])
            if _MEMPOOL_FAILURE in other:
                continue
            want_all, _ = _utxow_items(h["err_cbor"], with_utxo=True)
        _, failures = _run_utxow(pre[int(r["base_n"])], bytes.fromhex(r["cbor"]))
        assert [g.hex() for g in _encoded(failures)] == [w.hex() for w in want], r["n"]
        got_all = _encoded(failures, with_utxo=True)
        assert [g.hex() for g in got_all] == [w.hex() for w in want_all], r["n"]
        compared += 1
    if kind not in ("missing_input", "oversize_over_limit"):
        assert compared == 12


def test_static_checks_are_skipped_when_static_labels_are() -> None:
    """``runTestOnSignal``: ``ValidateSuchThat (notElem lblStatic)`` skips the signature check."""
    pre, _ = _corpus()
    row = next(r for r in ROWS if r["kind"] == "bad_signature")
    opts = ApplySTSOpts(
        GLOBAL_ASSERTION_POLICY,
        ValidateSuchThat(lambda labels: LBL_STATIC not in labels),
        EventPolicy.EVENT_POLICY_DISCARD,
    )
    _, all_checks = _run_utxow(pre[int(row["n"])], bytes.fromhex(row["cbor"]))
    _, no_static = _run_utxow(pre[int(row["n"])], bytes.fromhex(row["cbor"]), opts)
    assert [type(f) for f in all_checks] == [W.InvalidWitnessesUTXOW]
    assert list(no_static) == []


# ---------------------------------------------------------------------------
# CBOR (Utxow.hs:230-256)
# ---------------------------------------------------------------------------

H28 = b"\x1c" * 28
H32 = b"\x20" * 32
SET1_28 = "d9010281581c" + H28.hex()
SET1_32 = "d90102815820" + H32.hex()
TXIN = TxIn(TxId(b"\xaa" * 32), 1)  # type: ignore[arg-type]
TXIN_HEX = "825820" + "aa" * 32 + "01"
NO = Mismatch(H32, b"\x21" * 32)


@pytest.mark.parametrize(
    ("failure", "hex_"),
    [
        (W.UtxoFailure(U.BadInputsUTxO(frozenset({TXIN}))), "82008201d9010281" + TXIN_HEX),
        (W.InvalidWitnessesUTXOW((b"\x01" * 32,)), "820181" + "5820" + "01" * 32),
        (W.MissingVKeyWitnessesUTXOW(frozenset({H28})), "8202" + SET1_28),
        (W.MissingScriptWitnessesUTXOW(frozenset({H28})), "8203" + SET1_28),
        (W.ScriptWitnessNotValidatingUTXOW(frozenset({H28})), "8204" + SET1_28),
        (W.MissingTxBodyMetadataHash(H32), "82055820" + H32.hex()),
        (W.MissingTxMetadata(H32), "82065820" + H32.hex()),
        (W.ConflictingMetadataHash(NO), "8307" + "5820" + H32.hex() + "5820" + "21" * 32),
        (W.InvalidMetadata(), "8108"),
        (W.ExtraneousScriptWitnessesUTXOW(frozenset({H28})), "8209" + SET1_28),
        (
            W.MissingRedeemers((((0, TXIN), H28),)),
            "820a81" + "82" + "8200" + TXIN_HEX + "581c" + H28.hex(),
        ),
        (
            W.MissingRedeemers((((1, H28), H28),)),
            "820a81" + "82" + "8201581c" + H28.hex() + "581c" + H28.hex(),
        ),
        (W.MissingRequiredDatums(frozenset({H32}), frozenset()), "830b" + SET1_32 + "d9010280"),
        (
            W.NotAllowedSupplementalDatums(frozenset({H32}), frozenset()),
            "830c" + SET1_32 + "d9010280",
        ),
        (W.PPViewHashesDontMatch(Mismatch(None, H32)), "830d80815820" + H32.hex()),
        (W.PPViewHashesDontMatch(Mismatch(H32, None)), "830d81582020" + "20" * 31 + "80"),
        (W.UnspendableUTxONoDatumHash(frozenset({TXIN})), "820ed9010281" + TXIN_HEX),
        (W.ExtraRedeemers(((0, 5), (2, 300))), "820f82820005820219012c"),
        (W.MalformedScriptWitnesses(frozenset({H28})), "8210" + SET1_28),
        (W.MalformedReferenceScripts(frozenset({H28})), "8211" + SET1_28),
        (
            W.ScriptIntegrityHashMismatch(Mismatch(H32, None), b"\xab"),
            "8312" + "82" + "815820" + H32.hex() + "80" + "8141ab",
        ),
    ],
)
def test_encoding(failure: Any, hex_: str) -> None:
    assert serialize(CONWAY, failure).hex() == hex_


def test_constructor_tags_are_in_haskell_order() -> None:
    assert [c.TAG for c in W._CONWAY_FAILURES] == list(range(19))


def test_missing_redeemers_of_a_certificate_writes_the_certificate() -> None:
    """``[2, cert]``: the certificate through ``EncCBOR (ConwayTxCert era)`` (m7.1.9). Its
    bytes against Haskell's ``ApplyTxError``: test_scripts_needed_oracle.py.
    """
    from vibe.cardano.ledger.eras.conway.tx_cert import ConwayRegDRep

    cert = ConwayRegDRep(script_hash_obj(H28), 1_000_000, None)
    assert serialize(CONWAY, W.MissingRedeemers((((2, cert), H28),))).hex() == (
        "820a81"
        + "82"
        + "8202"
        + "8410"
        + "8201581c"
        + H28.hex()
        + "1a000f4240f6"
        + "581c"
        + H28.hex()
    )


def test_injections() -> None:
    """``shelleyTo``/``alonzoTo``/``babbageToConwayUtxowPredFailure`` keep the fields."""
    assert W.inject_failure(S.InvalidMetadata()) == W.InvalidMetadata()
    assert W.inject_failure(S.MissingTxMetadata(H32)) == W.MissingTxMetadata(H32)
    assert W.inject_failure(A.ExtraRedeemers(((0, 1),))) == W.ExtraRedeemers(((0, 1),))
    wrapped = A.ShelleyInAlonzoUtxowPredFailure(S.InvalidMetadata())
    assert W.inject_failure(B.AlonzoInBabbageUtxowPredFailure(wrapped)) == W.InvalidMetadata()
    assert W.inject_failure(
        B.MalformedScriptWitnesses(frozenset({H28}))
    ) == W.MalformedScriptWitnesses(frozenset({H28}))
    with pytest.raises(AssertionError, match="MIR has been removed"):
        W.inject_failure(S.MIRInsufficientGenesisSigsUTXOW(frozenset()))


def test_utxo_sub_rule_is_conway_utxo() -> None:
    """``Embed (UTXO era) (UTXOW era)`` (Conway/Rules/Utxow.hs:212-224): UTXOW's sub-rule is
    Conway's UTXO, and its failures are wrapped in ``UtxoFailure``.
    """
    assert W.utxo_rule() is U.UTXO
    assert W.UTXOW.wrap_failed(U.UTXO, U.BadInputsUTxO(frozenset({TXIN}))) == W.UtxoFailure(
        U.BadInputsUTxO(frozenset({TXIN}))
    )


# ---------------------------------------------------------------------------
# Witnesses: Set semantics, signatures, bootstrap (Shelley UtxowSpec)
# ---------------------------------------------------------------------------

SK1 = SigningKey(b"\x01" * 32)
SK2 = SigningKey(b"\x02" * 32)
BODY_HASH = hashlib.blake2b(b"body", digest_size=32).digest()


def _vkw(sk: SigningKey, msg: bytes = BODY_HASH) -> WitVKey:
    return WitVKey.from_primitive([bytes(sk.verify_key), sk.sign(msg).signature])


def _boot(sk: SigningKey, msg: bytes = BODY_HASH, attrs: bytes = b"\xa0") -> BootstrapWitness:
    sig = sk.sign(msg).signature
    return BootstrapWitness.from_primitive([bytes(sk.verify_key), sig, b"\x33" * 32, attrs])


def _wits_bytes(vkeys: list[WitVKey] = (), boots: list[BootstrapWitness] = ()) -> bytes:  # type: ignore[assignment]
    e = Encoder(CONWAY)
    e.encode_map_len(int(bool(vkeys)) + int(bool(boots)))
    if vkeys:
        e.encode_word(0)
        e.encode_list_len(len(vkeys))
        for w in vkeys:
            e.encode_list_len(2)
            e.encode_bytes(w.vkey.payload)
            e.encode_bytes(w.signature)
    if boots:
        e.encode_word(2)
        e.encode_list_len(len(boots))
        for b in boots:
            e.encode_list_len(4)
            e.encode_bytes(b.vkey.payload)
            e.encode_bytes(b.signature)
            e.encode_bytes(b.chain_code)
            e.encode_bytes(b.attributes)
    return e.result()


def test_vkey_witnesses_are_a_set_ordered_by_key_hash_then_signature_hash() -> None:
    """``Ord (WitVKey kr)``: key hash, then ``hashTxBodySignature`` (WitVKey.hs:71-80);
    ``Set.fromList`` collapses an exact repeat.
    """
    a, b = _vkw(SK1), _vkw(SK1, b"other")
    c = _vkw(SK2)
    f = alonzo_tx_wits_fields(_wits_bytes([c, a, b, a]), CONWAY)
    sig_hash = lambda w: hashlib.blake2b(w.signature, digest_size=32).digest()  # noqa: E731
    want = sorted([a, b, c], key=lambda w: (hash_key(w.vkey.payload), sig_hash(w)))
    assert [(w.vkey.payload, w.signature) for w in f.addr_tx_wits] == [
        (w.vkey.payload, w.signature) for w in want
    ]


def test_bootstrap_witnesses_keep_one_per_byron_root() -> None:
    """``Ord BootstrapWitness`` compares the key hash only (Bootstrap.hs:115-116): the last stays."""
    good, bad = _boot(SK1), _boot(SK1, b"other")
    f = alonzo_tx_wits_fields(_wits_bytes(boots=[good, bad]), CONWAY)
    assert [b.signature for b in f.boot_addr_tx_wits] == [bad.signature]
    assert S.validate_verified_wits(BODY_HASH, f) == [
        S.InvalidWitnessesUTXOW((bytes(SK1.verify_key),))
    ]


def test_invalid_witnesses_lists_vkeys_then_bootstrap_keys() -> None:
    """``validateVerifiedWits`` (Shelley/Rules/Utxow.hs:402-418); the Shelley Imp spec's
    bootstrap ``InvalidWitnessesUTXOW`` (a witness over another body hash).
    """
    f = alonzo_tx_wits_fields(
        _wits_bytes([_vkw(SK2, b"x"), _vkw(SK1)], [_boot(SK1, b"y")]), CONWAY
    )
    assert S.validate_verified_wits(BODY_HASH, f) == [
        S.InvalidWitnessesUTXOW((bytes(SK2.verify_key), bytes(SK1.verify_key)))
    ]
    ok = alonzo_tx_wits_fields(_wits_bytes([_vkw(SK1)], [_boot(SK2)]), CONWAY)
    assert S.validate_verified_wits(BODY_HASH, ok) == []


def _byron_address(root: bytes) -> bytes:
    """A Byron address ``[#6.24(bytes [root, {}, 0]), crc32]`` (Byron Common/Address.hs)."""
    payload = bytes([0x83, 0x58, 0x1C]) + root + bytes([0xA0, 0x00])
    e = Encoder(Version(1))
    e.encode_list_len(2)
    e.encode_tag(24)
    e.encode_bytes(payload)
    e.encode_word32(zlib.crc32(payload))
    return e.result()


def _body(**kw: Any) -> ConwayTxBodyRaw:
    fields = {
        "spend_inputs": frozenset(),
        "collateral_inputs": frozenset(),
        "reference_inputs": frozenset(),
        "outputs": (),
        "collateral_return": None,
        "total_collateral": None,
        "certs": (),
        "withdrawals": {},
        "fee": 0,
        "invalid_before": None,
        "invalid_hereafter": None,
        "req_signer_hashes": frozenset(),
        "mint": {},
        "script_integrity_hash": None,
        "aux_data_hash": None,
        "network_id": None,
        "voting_procedures": VotingProcedures({}),
        "proposal_procedures": (),
        "current_treasury_value": None,
        "treasury_donation": 0,
    }
    fields.update(kw)
    return ConwayTxBodyRaw(**fields)


def _enterprise(cred_hash: bytes, script: bool = False) -> bytes:
    return bytes([0x70 if script else 0x60]) + cred_hash


def test_bootstrap_input_needs_its_byron_root_witness() -> None:
    """``inputAuthors``: ``AddrBootstrap`` → ``bootstrapKeyHash`` (Shelley/UTxO.hs:217-226,
    CRYPTO-8); the Shelley Imp spec's valid bootstrap witness satisfies it.
    """
    w = _boot(SK1)
    root = bytes(bootstrap_wit_key_hash(w))
    addr = _byron_address(root)
    assert bootstrap_key_hash(BootstrapAddress(addr)) == root
    utxo = UTxO({TXIN: mk_tx_out(addr, 2_000_000)})
    needed = get_conway_wits_vkey_needed(utxo, _body(spend_inputs=frozenset({TXIN})))
    assert needed == frozenset({root})
    f = alonzo_tx_wits_fields(_wits_bytes(boots=[w]), CONWAY)
    assert S.validate_needed_witnesses(W.key_hash_witnesses_tx_wits(f), needed) == []
    assert S.validate_needed_witnesses(frozenset(), needed) == [
        S.MissingVKeyWitnessesUTXOW(frozenset({root}))
    ]


def test_needed_witnesses_cover_certificates_owners_withdrawals_and_voters() -> None:
    """``getConwayWitsVKeyNeeded`` (Conway/UTxO.hs:172-194, CRYPTO-M3), and the Conway Imp
    spec's "SPO vote but no witness" (``MissingVKeyWitnessesUTXOW {spoKh}``).
    """
    pay, coll, stake, owner, op, drep, spo, req = (bytes([i]) * 28 for i in range(1, 9))
    txin_c = TxIn(TxId(b"\xcc" * 32), 0)  # type: ignore[arg-type]
    utxo = UTxO(
        {
            TXIN: mk_tx_out(_enterprise(pay), 2_000_000),
            txin_c: mk_tx_out(_enterprise(coll), 2_000_000),
        }
    )
    spp = dataclasses.make_dataclass("P", ["spp_id", "spp_owners"])(op, frozenset({owner}))
    body = _body(
        spend_inputs=frozenset({TXIN}),
        collateral_inputs=frozenset({txin_c}),
        certs=(
            ConwayRegCert(key_hash_obj(b"\x77" * 28), None),  # no deposit: no witness
            ConwayUnRegCert(key_hash_obj(stake), None),
            RegPool(spp),  # type: ignore[arg-type]
        ),
        withdrawals={AccountAddress(Network.TESTNET, AccountId(key_hash_obj(stake))): 0},
        req_signer_hashes=frozenset({req}),
        voting_procedures=VotingProcedures(
            {DRepVoter(key_hash_obj(drep)): {}, StakePoolVoter(spo): {}}  # type: ignore[arg-type]
        ),
    )
    assert get_conway_wits_vkey_needed(utxo, body) == frozenset(
        {pay, coll, stake, owner, op, drep, spo, req}
    )
    spo_only = _body(voting_procedures=VotingProcedures({StakePoolVoter(spo): {}}))  # type: ignore[arg-type]
    assert S.validate_needed_witnesses(
        frozenset(), get_conway_wits_vkey_needed(utxo, spo_only)
    ) == [S.MissingVKeyWitnessesUTXOW(frozenset({spo}))]
    retire = _body(certs=(RetirePool(op, 3),))
    assert get_conway_wits_vkey_needed(utxo, retire) == frozenset({op})


# ---------------------------------------------------------------------------
# Metadata (Shelley UtxowSpec) and auxiliary-data scripts
# ---------------------------------------------------------------------------


def test_validate_metadata() -> None:
    """The four cases of ``validateMetadata`` (Shelley/Rules/Utxow.hs:438-454)."""
    h1, h2 = b"\x01" * 32, b"\x02" * 32
    assert S.validate_metadata(None, None, True) == []
    assert S.validate_metadata(None, h1, True) == [S.MissingTxBodyMetadataHash(h1)]
    assert S.validate_metadata(h1, None, True) == [S.MissingTxMetadata(h1)]
    assert S.validate_metadata(h1, h1, True) == []
    assert S.validate_metadata(h2, h1, False) == [
        S.ConflictingMetadataHash(Mismatch(h2, h1)),
        S.InvalidMetadata(),
    ]


def test_aux_data_plutus_scripts_must_deserialise() -> None:
    """``validateAlonzoTxAuxData``: a native script is always valid, a Plutus one must decode."""
    shelley = bytes.fromhex("a10101")  # {1: 1}: metadata only
    assert alonzo_tx_aux_data_plutus_scripts(shelley, CONWAY) == []
    assert validate_alonzo_tx_aux_data({}, 10, shelley, CONWAY)
    alonzo = bytes.fromhex("d90103a1038141ff")  # 259 {3: [h'ff']}: a malformed PlutusV2 script
    scripts = alonzo_tx_aux_data_plutus_scripts(alonzo, CONWAY)
    assert [(s.language, s.binary.original_bytes) for s in scripts] == [
        (Language.PlutusV2, b"\xff")
    ]
    assert not validate_alonzo_tx_aux_data({}, 10, alonzo, CONWAY)


# ---------------------------------------------------------------------------
# Scripts and datums (Alonzo and Babbage UtxowSpec)
# ---------------------------------------------------------------------------

V2 = mk_plutus_script("Conway", Plutus(Language.PlutusV2, PlutusBinary(b"\x01\x02\x03")))
V3 = mk_plutus_script("Conway", Plutus(Language.PlutusV3, PlutusBinary(b"\x01\x02\x04")))
SH2, SH3 = bytes(hash_script(V2)), bytes(hash_script(V3))
DATUM_HASH = b"\xdd" * 32


def _spend(txin: TxIn, sh: bytes) -> tuple[ConwayPurposeAsIxItem, bytes]:
    return ConwayPurposeAsIxItem(ConwayPurposeTag.SPENDING, AsIxItem(0, txin)), sh


def test_redeemers_must_be_exact() -> None:
    """``hasExactSetOfRedeemers`` (Alonzo/Rules/Utxow.hs:251-274): the Alonzo Imp spec's
    ``MissingRedeemers`` and "Extra Redeemer"; a native script needs none.
    """
    needed = [_spend(TXIN, SH2)]
    provided = {SH2: V2}
    assert A.has_exact_set_of_redeemers([(0, 0)], provided, needed) == []
    assert A.has_exact_set_of_redeemers([], provided, needed) == [
        A.MissingRedeemers((((0, TXIN), SH2),))
    ]
    assert A.has_exact_set_of_redeemers([(0, 0), (1, 0)], provided, needed) == [
        A.ExtraRedeemers(((1, 0),))
    ]
    native = TimelockScript(mk_require_signature(CONWAY, b"\x01" * 28))  # type: ignore[arg-type]
    nh = bytes(hash_script(native))
    assert A.has_exact_set_of_redeemers([], {nh: native}, [_spend(TXIN, nh)]) == []


def test_required_datums() -> None:
    """``missingRequiredDatums`` (Alonzo/Rules/Utxow.hs:222-246): the Alonzo Imp spec's
    ``UnspendableUTxONoDatumHash``, ``MissingRequiredDatums`` and
    ``NotAllowedSupplementalDatums``; CIP-0069 (no datum needed from PlutusV3); the
    Babbage Imp spec's "Inline datum with redundant datum witness".
    """
    t1, t2, t3, t4 = (TxIn(TxId(bytes([i]) * 32), 0) for i in range(1, 5))  # type: ignore[arg-type]
    utxo = UTxO(
        {
            t1: mk_tx_out(_enterprise(SH2, script=True), 2_000_000),  # V2, no datum
            t2: mk_tx_out(_enterprise(SH3, script=True), 2_000_000),  # V3, no datum: fine
            t3: mk_tx_out(_enterprise(SH2, script=True), 2_000_000, datum=DatumHash(DATUM_HASH)),
            t4: mk_tx_out(_enterprise(SH2, script=True), 2_000_000, datum=InlineDatum(b"\x01")),
        }
    )
    provided = {SH2: V2, SH3: V3}
    extra = b"\xee" * 32
    assert A.missing_required_datums(
        provided, utxo, {t1, t2, t3, t4}, frozenset({extra}), frozenset()
    ) == [
        A.UnspendableUTxONoDatumHash(frozenset({t1})),
        A.MissingRequiredDatums(frozenset({DATUM_HASH}), frozenset({extra})),
        A.NotAllowedSupplementalDatums(frozenset({extra}), frozenset()),
    ]
    assert (
        A.missing_required_datums(
            provided, utxo, {t3}, frozenset({DATUM_HASH, extra}), frozenset({extra})
        )
        == []
    )
    assert A.missing_required_datums(provided, utxo, {t4}, frozenset({extra}), frozenset()) == [
        A.NotAllowedSupplementalDatums(frozenset({extra}), frozenset())
    ]


def test_supplemental_datums_are_output_and_reference_datum_hashes() -> None:
    """``getBabbageSupplementalDataHashes``: the Babbage Imp spec's "Reference input with data
    hash"; an inline datum is no datum hash ("No such thing as a reference datum").
    """
    t1, t2 = (TxIn(TxId(bytes([i]) * 32), 0) for i in range(5, 7))  # type: ignore[arg-type]
    base = bytes([0x00]) + b"\x0a" * 28 + b"\x0b" * 28  # a base address: the DataHash32 layout
    utxo = UTxO(
        {
            t1: mk_tx_out(base, 2_000_000, datum=DatumHash(DATUM_HASH)),
            t2: mk_tx_out(_enterprise(b"\x0a" * 28), 2_000_000, datum=InlineDatum(b"\x01")),
        }
    )
    assert utxo.un_utxo[t1].tag == 3
    assert get_babbage_supplemental_data_hashes(utxo, [], {t1, t2}) == frozenset({DATUM_HASH})


def test_reference_scripts_are_provided_and_need_no_witness() -> None:
    """``babbageMissingScripts`` (Babbage/Rules/Utxow.hs:208-223) and
    ``getBabbageScriptsProvided``: the Babbage Imp spec's "Native reference scripts must not
    be witnessed" and "Inline datum and ref script and redundant script witness".
    """
    from vibe.cardano.ledger.core.tx_out import PlutusScript as CompactPlutus

    t1 = TxIn(TxId(b"\x07" * 32), 0)  # type: ignore[arg-type]
    utxo = UTxO(
        {
            t1: mk_tx_out(
                _enterprise(b"\x0a" * 28), 2_000_000, script=CompactPlutus(1, b"\x01\x02\x03")
            )
        }
    )
    provided = get_babbage_scripts_provided(utxo, frozenset(), frozenset({t1}), {})
    assert set(provided) == {SH2}
    refs = frozenset(provided)
    assert B.babbage_missing_scripts(frozenset({SH2}), refs, frozenset()) == []
    assert B.babbage_missing_scripts(frozenset({SH2}), refs, frozenset({SH2})) == [
        S.ExtraneousScriptWitnessesUTXOW(frozenset({SH2}))
    ]
    assert B.babbage_missing_scripts(frozenset({SH3}), frozenset(), frozenset({SH2})) == [
        S.ExtraneousScriptWitnessesUTXOW(frozenset({SH2})),
        S.MissingScriptWitnessesUTXOW(frozenset({SH3})),
    ]


def test_failed_native_scripts_count_only_when_needed() -> None:
    """``validateFailedBabbageScripts`` (Babbage/Rules/Utxow.hs:226-244), the Alonzo Imp spec's
    "Phase 1 script failure": a needed native script that does not validate; an unneeded
    one is not judged.
    """
    late = TimelockScript(mk_time_start(CONWAY, 100))  # type: ignore[arg-type]
    lh = bytes(hash_script(late))
    vi = ValidityInterval(None, None)
    assert B.validate_failed_babbage_scripts({lh: late}, frozenset({lh}), [], vi) == [
        S.ScriptWitnessNotValidatingUTXOW(frozenset({lh}))
    ]
    assert B.validate_failed_babbage_scripts({lh: late}, frozenset(), [], vi) == []
    assert (
        B.validate_failed_babbage_scripts(
            {lh: late}, frozenset({lh}), [], ValidityInterval(100, None)
        )
        == []
    )


def test_malformed_scripts() -> None:
    """``validateScriptsWellFormedTxOuts`` (Babbage/Rules/Utxow.hs:269-291): a witness script
    that does not deserialise is ``MalformedScriptWitnesses``.
    """
    bad = mk_plutus_script("Conway", Plutus(Language.PlutusV2, PlutusBinary(b"\xff")))
    bh = bytes(hash_script(bad))
    assert B.validate_scripts_well_formed_tx_outs({}, 10, {bh: bad}, []) == [
        B.MalformedScriptWitnesses(frozenset({bh}))
    ]
    native = TimelockScript(mk_require_signature(CONWAY, b"\x01" * 28))  # type: ignore[arg-type]
    assert (
        B.validate_scripts_well_formed_tx_outs({}, 10, {bytes(hash_script(native)): native}, [])
        == []
    )


def test_scripts_needed_spending_and_withdrawing_indices() -> None:
    """``getSpendingScriptsNeeded`` and ``getWithdrawingScriptsNeeded`` (Alonzo/UTxO.hs:370-394):
    the index counts every input in ``Set`` order, a key-locked one too.
    """
    lo, hi = TxIn(TxId(b"\x01" * 32), 0), TxIn(TxId(b"\x02" * 32), 0)  # type: ignore[arg-type]
    utxo = UTxO(
        {
            lo: mk_tx_out(_enterprise(b"\x0a" * 28), 1),
            hi: mk_tx_out(_enterprise(SH2, script=True), 1),
        }
    )
    needed = spending_scripts_needed(utxo, {hi, lo})
    assert [(p.as_ix(), h) for p, h in needed] == [((0, 1), SH2)]
    acct = AccountAddress(Network.TESTNET, AccountId(script_hash_obj(SH3)))
    assert [(p.as_ix(), h) for p, h in withdrawing_scripts_needed({acct: 0})] == [((3, 0), SH3)]


# ---------------------------------------------------------------------------
# Script integrity (Conway and Alonzo UtxowSpec "PPViewHashesDontMatch")
# ---------------------------------------------------------------------------

#: ``{[0, 0]: [0, [0, 0]]}``: one spending redeemer, the map form.
REDEEMERS = bytes.fromhex("a182000082008200 00".replace(" ", ""))


def test_script_integrity_mismatch_before_and_from_pv11() -> None:
    """``checkScriptIntegrityHash`` (Alonzo/Rules/Utxow.hs:278-298): the Conway Imp spec's
    "Fails with PPViewHashesDontMatch before PV 11" and "...Informative after PV 11", and
    the Alonzo spec's "Missing" (no hash in the body).
    """
    si = mk_script_integrity(
        10, PP.cpp_cost_models, [Language.PlutusV2], REDEEMERS, None, era_version=CONWAY
    )
    assert si is not None
    computed = hashlib.blake2b(si.original_bytes, digest_size=32).digest()
    bad = b"\x99" * 32
    assert A.check_script_integrity_hash(computed, si, 10) == []
    assert A.check_script_integrity_hash(bad, si, 10) == [
        A.PPViewHashesDontMatch(Mismatch(bad, computed))
    ]
    assert A.check_script_integrity_hash(None, si, 10) == [
        A.PPViewHashesDontMatch(Mismatch(None, computed))
    ]
    assert A.check_script_integrity_hash(bad, si, 11) == [
        A.ScriptIntegrityHashMismatch(Mismatch(bad, computed), si.original_bytes)
    ]
    assert A.check_script_integrity_hash(bad, None, 10) == [
        A.PPViewHashesDontMatch(Mismatch(bad, None))
    ]
    assert ProtVer(10, 0) == PP.cpp_protocol_version


def test_plutus_languages_used_are_the_needed_provided_plutus_scripts() -> None:
    needed = [_spend(TXIN, SH2), _spend(TXIN, b"\x00" * 28)]
    assert W.plutus_languages_used(needed, {SH2: V2, SH3: V3}) == frozenset({Language.PlutusV2})
    assert isinstance(V2, PlutusScript)


# ---------------------------------------------------------------------------
# Review additions: scripts needed as a whole, check order inside one validator, and
# the transition on hand-built transactions (reference scripts, auxiliary data,
# malformed reference scripts, the static label)
# ---------------------------------------------------------------------------


def test_conway_scripts_needed_concatenates_in_haskell_order() -> None:
    """``getConwayScriptsNeeded`` (Conway/UTxO.hs:62-80): spending, withdrawing, certifying,
    minting, voting, then proposing, each part indexed on its own.
    """
    acct = AccountAddress(Network.TESTNET, AccountId(script_hash_obj(SH3)))
    body = _body(
        spend_inputs=frozenset({TXIN}),
        withdrawals={acct: 0},
        mint={SH2: {b"a": 1}},
        voting_procedures=VotingProcedures({DRepVoter(script_hash_obj(SH3)): {}}),  # type: ignore[dict-item]
    )
    utxo = UTxO({TXIN: mk_tx_out(_enterprise(SH2, script=True), 2_000_000)})
    got = [(p.as_ix(), bytes(h)) for p, h in get_conway_scripts_needed(utxo, body)]
    assert got == [((0, 0), SH2), ((3, 0), SH3), ((1, 0), SH2), ((4, 0), SH3)]


def test_extra_redeemers_come_before_missing_ones() -> None:
    """``hasExactSetOfRedeemers``: ``sequenceA_ [ExtraRedeemers, MissingRedeemers]``
    (Alonzo/Rules/Utxow.hs:270-273).
    """
    assert A.has_exact_set_of_redeemers([(1, 0)], {SH2: V2}, [_spend(TXIN, SH2)]) == [
        A.ExtraRedeemers(((1, 0),)),
        A.MissingRedeemers((((0, TXIN), SH2),)),
    ]


def test_only_plutus_locked_inputs_need_a_datum() -> None:
    """``getInputDataHashesTxBody`` (Alonzo/UTxO.hs:264-283): an input locked by a native
    script, or by a script that is not provided, is never unspendable for want of a datum.
    """
    native = TimelockScript(mk_require_signature(CONWAY, b"\x01" * 28))  # type: ignore[arg-type]
    nh = bytes(hash_script(native))
    t1, t2 = (TxIn(TxId(bytes([i]) * 32), 0) for i in range(8, 10))  # type: ignore[arg-type]
    utxo = UTxO(
        {
            t1: mk_tx_out(_enterprise(nh, script=True), 2_000_000),
            t2: mk_tx_out(_enterprise(SH2, script=True), 2_000_000),
        }
    )
    assert A.missing_required_datums({nh: native}, utxo, {t1, t2}, frozenset(), frozenset()) == []


def test_withdrawal_needs_its_key_witness() -> None:
    """``wdrlAuthors`` (Shelley/UTxO.hs:228-234): a key-credential withdrawal alone needs
    that key.
    """
    wd = b"\x42" * 28
    body = _body(withdrawals={AccountAddress(Network.TESTNET, AccountId(key_hash_obj(wd))): 0})
    assert get_conway_wits_vkey_needed(UTxO({}), body) == frozenset({wd})


#: ``RequireAllOf []``: a native script that always validates.
ALL_OF = bytes.fromhex("820180")
ALL_OF_SH = bytes(
    hash_script(TimelockScript(decode_full_decoder(CONWAY, "Timelock", dec_timelock, ALL_OF)))
)
T_LOCKED = TxIn(TxId(b"\x11" * 32), 0)  # type: ignore[arg-type]
T_REF = TxIn(TxId(b"\x22" * 32), 0)  # type: ignore[arg-type]
HAND_UTXO = {
    T_LOCKED: mk_tx_out(_enterprise(ALL_OF_SH, script=True), 5_000_000),
    T_REF: mk_tx_out(_enterprise(b"\x0a" * 28), 5_000_000, script=NativeScript(ALL_OF)),
}
NO_STATIC = ApplySTSOpts(
    GLOBAL_ASSERTION_POLICY,
    ValidateSuchThat(lambda labels: LBL_STATIC not in labels),
    EventPolicy.EVENT_POLICY_DISCARD,
)


def _enc_txins(e: Encoder, txin: TxIn) -> None:
    e.encode_tag(258)
    e.encode_list_len(1)
    e.encode_list_len(2)
    e.encode_bytes(bytes(txin.transaction_id))
    e.encode_word(txin.index)


def _hand_tx(
    aux: bytes | None = None, ref_input: bool = True, script_ref: bytes | None = None
) -> bytes:
    """``[body, {}, true, aux]``: spends :data:`T_LOCKED`, optionally reads :data:`T_REF`
    (whose output carries the locking script), optionally with auxiliary data (and its
    hash in the body), and one output, carrying ``script_ref`` as its reference script
    when given (``#6.24(bytes .cbor script)``).
    """
    e = Encoder(CONWAY)
    e.encode_map_len(3 + (aux is not None) + ref_input)
    e.encode_word(0)
    _enc_txins(e, T_LOCKED)
    e.encode_word(1)
    e.encode_list_len(1)
    addr = _enterprise(b"\x0b" * 28)
    if script_ref is None:
        e.encode_list_len(2)
        e.encode_bytes(addr)
        e.encode_word(4_000_000)
    else:
        e.encode_map_len(3)
        e.encode_word(0)
        e.encode_bytes(addr)
        e.encode_word(1)
        e.encode_word(4_000_000)
        e.encode_word(3)
        e.encode_tag(24)
        e.encode_bytes(script_ref)
    e.encode_word(2)
    e.encode_word(1_000_000)
    if aux is not None:
        e.encode_word(7)
        e.encode_bytes(hashlib.blake2b(aux, digest_size=32).digest())
    if ref_input:
        e.encode_word(18)
        _enc_txins(e, T_REF)
    return b"\x84" + e.result() + b"\xa0\xf5" + (b"\xf6" if aux is None else aux)


def test_a_reference_input_script_needs_no_witness() -> None:
    """``babbageMissingScripts`` over ``getReferenceScripts utxo (referenceInputs ∪ inputs)``
    (Babbage/Rules/Utxow.hs:359-362): the Babbage Imp spec's reference-script cases.
    """
    _, failures = _run_utxow(_hand_state(HAND_UTXO), _hand_tx())
    assert list(failures) == []
    _, failures = _run_utxow(_hand_state(HAND_UTXO), _hand_tx(ref_input=False))
    assert list(failures) == [W.MissingScriptWitnessesUTXOW(frozenset({ALL_OF_SH}))]


def test_auxiliary_data_with_a_malformed_plutus_script_is_invalid_metadata() -> None:
    """``validateMetadata`` with ``validateAlonzoTxAuxData`` (Shelley/Rules/Utxow.hs:449-453):
    a hash that matches, but a Plutus script that does not deserialise; a static check.
    """
    bad = bytes.fromhex("d90103a1038141ff")  # 259 {3: [h'ff']}
    _, failures = _run_utxow(_hand_state(HAND_UTXO), _hand_tx(aux=bad))
    assert list(failures) == [W.InvalidMetadata()]
    _, failures = _run_utxow(_hand_state(HAND_UTXO), _hand_tx(aux=bad), NO_STATIC)
    assert list(failures) == []
    _, failures = _run_utxow(_hand_state(HAND_UTXO), _hand_tx(aux=bytes.fromhex("a10101")))
    assert list(failures) == []


def test_malformed_reference_script_in_an_output() -> None:
    """``validateScriptsWellFormed`` (Babbage/Rules/Utxow.hs:249-291, ``runTestOnSignal``
    at :396): an output's Plutus reference script that does not deserialise is
    ``MalformedReferenceScripts``, a static check; a native one is well formed.
    """
    bad = bytes.fromhex("820241ff")  # [2, h'ff']: a PlutusV2 script
    bh = bytes(
        hash_script(mk_plutus_script("Conway", Plutus(Language.PlutusV2, PlutusBinary(b"\xff"))))
    )
    _, failures = _run_utxow(_hand_state(HAND_UTXO), _hand_tx(script_ref=bad))
    assert list(failures) == [W.MalformedReferenceScripts(frozenset({bh}))]
    _, failures = _run_utxow(_hand_state(HAND_UTXO), _hand_tx(script_ref=bad), NO_STATIC)
    assert list(failures) == []
    _, failures = _run_utxow(
        _hand_state(HAND_UTXO), _hand_tx(script_ref=bytes.fromhex("8200") + ALL_OF)
    )
    assert list(failures) == []
