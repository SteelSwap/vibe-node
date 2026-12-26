"""Conway transactions decode as the 11.2.4 node decodes them (m7.1.11: SER-10, PLU-M3).

The decoder under test is ``decode_conway_tx`` (``eras/conway/tx.py``): the pycardano
fork's ``Tx.from_cbor`` at the decoder's version (design D-I1) under vibe's view, with
``tx_id`` (``txIdTx``), ``size`` (``sizeAlonzoTxF``), ``aux_data_hash``
(``hashTxAuxData``) and ``to_cbor`` (``toCBORForMempoolSubmission``) over the original
bytes, and the typed body (``ConwayTxBodyRaw``) with vibe's certificate, vote and
proposal decoders (m7.1.9) and the fork's outputs as ``SizedTxOut`` (m7.1.8).

Evidence, every row decoded at Conway's ``eraProtVerLow`` (9):

* ``../../golden/conway_tx.oracle.jsonl``: the pinned 11.2.4 ledger oracle's verdict
  on the review's probe encodings, the transaction forms, the ``PlutusCore.Data``
  rules in each place a transaction holds data (PLU-M3), a seeded Hypothesis corpus of
  1000 mutations of Haskell-written transactions, and the 418 Conway transactions of
  the preview chunks 30380-30382. Regenerate with
  ``python -m vibe.tools.oracle.conway_tx_vectors`` (``--check`` compares);
* the pycardano fork's 1500 frozen 11.2.4 verdicts (the Conway rows; the pre-Conway
  ones are M7.1.15's);
* m7.1.6's 151 oracle rows on witness sets and bodies (data, scripts, datum options),
  wrapped in a transaction;
* the Conway ``GenTx``/``GenTxId`` consensus goldens.

An accepted row must give Haskell's TxId, its re-encoding (and so ``sizeTxF``: the same
items without the flag, ``toCBORForSizeComputation``, Alonzo/Tx.hs:485-496) and its
auxiliary-data hash. A refused row must be refused; the offset and text are the
fork's (held off, text only: docs/development/milestones.md, S1/S3/S5).

Rows the pinned fork still gets wrong are strict xfails in
``tests/conformance/divergences/serialization.toml`` (the VNODE-686 repin deletes
them).
"""

from __future__ import annotations

import hashlib
import json
import re
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full
from vibe.cardano.binary.decoding import (
    ERA_PROT_VER_LOW,
    DecoderError,
    DecoderErrorDeserialiseFailure,
    Version,
)
from vibe.cardano.core_types import MultiAsset, Tx, TxId, original_cbor
from vibe.cardano.ledger.core.address import AccountAddress
from vibe.cardano.ledger.eras.conway import tx as conway_tx
from vibe.cardano.ledger.eras.conway import tx_body as conway_tx_body
from vibe.cardano.ledger.eras.conway.governance.procedures import VotingProcedures
from vibe.cardano.ledger.eras.conway.tx import (
    ConwayTx,
    decode_conway_gen_tx_id_payload,
    decode_conway_gen_tx_payload,
    decode_conway_tx,
)
from vibe.cardano.ledger.eras.conway.tx_out import SizedTxOut
from vibe.tools.oracle import conway_tx_vectors as vectors

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

TESTS = Path(__file__).resolve().parents[3]
REPO = TESTS.parents[2]
VECTORS = TESTS / "ledger/golden/conway_tx.oracle.jsonl"
META = json.loads((TESTS / "ledger/golden/conway_tx.oracle.meta.json").read_text())
ROWS = [json.loads(line) for line in VECTORS.read_text().splitlines() if line]
PROBES = [r for r in ROWS if r["group"] == "probe"]
MUTATION_ROWS = [r for r in ROWS if r["group"] == "mutation"]
PREVIEW_ROWS = [r for r in ROWS if r["group"] == "preview"]
WITNESS_ROWS = [r for r in ROWS if r["group"] == "witness"]  # M7.1.10b: test_tx_wits.py
SCRIPT_ROWS_FILE = TESTS / "ledger/golden/plutus_data_scripts.oracle.jsonl"
SCRIPT_ROWS = [json.loads(line) for line in SCRIPT_ROWS_FILE.read_text().splitlines() if line]
FORK_VECTORS = vectors.FORK_VECTORS
N2N_GOLDEN = (
    REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    "/CardanoNodeToNodeVersion2"
)
CONWAY = ERA_PROT_VER_LOW["Conway"]
PINNED_IMAGE = "sha256:04ad95cf9927c106081debb205aef13eafb5d07d161f9b4778f1af704d723f85"
# The witness group (M7.1.10b) was asked of the e4 image (e3 plus decoders; same decode op).
WITNESS_IMAGE = "sha256:0d75268a21b0d6b1be8c1976c1e2716e454c3d78e5931f2dcd16845bba9ab30f"


def _require(path: Path) -> Path:
    if not path.exists():
        pytest.fail(f"{path.relative_to(REPO)} is missing: run `git submodule update --init`")
    return path


def _decode(raw: bytes, version: int = int(CONWAY)) -> ConwayTx:
    return decode_full(Version(version), "Tx", decode_conway_tx, raw)


def _verdict(raw: bytes, version: int = int(CONWAY)) -> tuple[bool, Any]:
    try:
        return True, _decode(raw, version)
    except DecoderError as e:
        return False, e


def _b2b(raw: bytes) -> str:
    return hashlib.blake2b(raw, digest_size=32).hexdigest()


def _check_accepted(tx: ConwayTx, want: dict) -> None:
    """TxId, re-encoding, ``sizeTxF`` and the auxiliary-data hash are Haskell's.

    Plain comparisons, not ``assert`` on expressions holding ``tx``: pytest would
    render the transaction (a deep datum takes minutes) for every failing mutant.
    """
    reencode = tx.to_cbor()
    if "reencode" in want:
        same_bytes = reencode.hex() == want["reencode"]
        haskell_len = len(want["reencode"]) // 2
    else:
        same_bytes = (len(reencode), _b2b(reencode)) == (
            want["reencode_len"],
            want["reencode_blake2b"],
        )
        haskell_len = want["reencode_len"]
    aux = tx.aux_data_hash()
    got = {
        "txid": tx.tx_id().hex(),
        "reencode": same_bytes,
        # ``toCBORForSizeComputation``: a 3-item head of the same width, no flag byte.
        "size": tx.size(),
        "aux_hash": None if aux is None else bytes(aux).hex(),
    }
    expected = {
        "txid": want["txid"],
        "reencode": True,
        "size": haskell_len - 1,
        "aux_hash": want.get("aux_hash"),
    }
    if got != expected:
        diff = {k: (got[k], expected[k]) for k in got if got[k] != expected[k]}
        raise AssertionError(f"differs from Haskell (vibe, haskell): {diff}")


def _check_row(raw: bytes, want: dict) -> None:
    ok, got = _verdict(raw)
    if ok != want["ok"]:
        raise AssertionError(
            f"vibe refuses, Haskell accepts: {got}"
            if want["ok"]
            else f"vibe accepts, Haskell refuses: {want['error']}"
        )
    if ok:
        _check_accepted(got, want)


# --- 1. the frozen oracle rows ----------------------------------------------------------


def test_the_vectors_are_the_pinned_oracles() -> None:
    assert META["oracle"]["image_id"] == PINNED_IMAGE
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    assert len(ROWS) == META["rows"]
    assert len(MUTATION_ROWS) == META["mutations"] == vectors.MUTATIONS
    assert len(PREVIEW_ROWS) == META["preview"] == 418
    assert len(WITNESS_ROWS) == META["witness"]
    assert META["witness_oracle"]["image_id"] == WITNESS_IMAGE
    assert META["witness_oracle"]["target"] == "cardano-node 11.2.4"
    assert [r["case"] for r in ROWS] == list(range(len(ROWS)))
    assert {r["version"] for r in ROWS} == {9}


def test_the_frozen_probes_are_the_generators() -> None:
    """The probe encodings are what the generator builds today. (The mutations are read
    from their frozen patches: a Hypothesis draw depends on the imported modules.)
    """
    probes = vectors.probe_cases() + vectors.plutus_data_cases()
    assert [(r["name"], r["cbor"]) for r in PROBES] == [(n, raw.hex()) for n, raw in probes]
    assert len({r["name"] for r in PROBES}) == len(PROBES)


def _frozen_inputs() -> list[bytes]:
    bases = _mutation_bases()
    txs = list(vectors._chunk_txs())
    out = []
    for r in ROWS:
        if r["group"] in ("probe", "witness"):
            out.append(bytes.fromhex(r["cbor"]))
        elif r["group"] == "mutation":
            out.append(vectors.apply_patch(bases[r["base"]], r["patch"]))
        else:
            out.append(txs[len(out) - len(PROBES) - len(MUTATION_ROWS)])
    return out


@pytest.mark.oracle
def test_frozen_vectors_are_the_live_oracles() -> None:
    """The live pinned oracle still gives every frozen answer (skips without the image).

    The witness group was frozen from the e4 image; e3 and e4 share the ``decode`` op,
    so either image gives the same answers.
    """
    from vibe.tools.oracle.ledger import (
        DEFAULT_IMAGE,
        SubprocessLedgerOracle,
        image_available,
        image_id,
        is_pinned,
    )

    if not image_available(DEFAULT_IMAGE) or not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"pinned ledger oracle image {DEFAULT_IMAGE} is not available")
    inputs = _frozen_inputs()
    with SubprocessLedgerOracle() as oracle:
        answers = [
            vectors._ask(oracle, raw)
            if r["group"] == "probe"
            else vectors._compact(vectors._ask(oracle, raw))
            for r, raw in zip(ROWS, inputs, strict=True)
        ]
    assert answers == [r["haskell"] for r in ROWS]


def test_the_probes_cover_the_review() -> None:
    """The review's probe encodings (VNODE-526) are all there, with Haskell's verdicts."""
    verdict = {r["name"]: r["haskell"]["ok"] for r in PROBES}
    for name, ok in {
        "trailing byte": False,
        "duplicate key 2 (fee)": False,
        "key 6 (update)": False,
        "empty certificates (4)": False,
        "empty withdrawals (5)": False,
        "empty mint (9)": False,
        "empty voting procedures (19)": False,
        "empty proposals (20)": False,
        "donation 0 (22)": False,
        "missing fee": False,
        "3-element tx": True,
        "5-element tx": False,
        "indefinite body": True,
        "non-minimal fee": True,
        "vkey witness 63-byte signature": False,
        "inline datum bytes 65": False,
        "witness datum bytes indefinite chunk 65": False,
        "redeemer list bignum 2 of 65 bytes": False,
        "redeemer map list nested 15000": True,
    }.items():
        assert verdict[name] is ok, name


@pytest.mark.parametrize("row", PROBES, ids=lambda r: r["name"])
def test_probe_verdict_is_haskells(row: dict) -> None:
    _check_row(bytes.fromhex(row["cbor"]), row["haskell"])


@cache
def _mutation_bases() -> list[bytes]:
    bases = vectors.mutation_bases()
    assert [[n, _b2b(raw)] for n, raw in bases] == META["mutation_bases"]
    return [raw for _, raw in bases]


def test_the_mutation_corpus_has_both_verdicts() -> None:
    accepted = sum(r["haskell"]["ok"] for r in MUTATION_ROWS)
    assert 300 < accepted < 700, accepted
    assert {r["base"] for r in MUTATION_ROWS} == set(range(len(_mutation_bases())))


@pytest.mark.parametrize("row", MUTATION_ROWS, ids=lambda r: f"case{r['case']}")
def test_mutation_verdict_is_haskells(row: dict) -> None:
    """1000 seeded Hypothesis mutations of Haskell-written transactions."""
    _check_row(vectors.apply_patch(_mutation_bases()[row["base"]], row["patch"]), row["haskell"])


def test_the_preview_transactions_are_haskells() -> None:
    """Every Conway transaction of the preview chunks 30380-30382: TxId, size, aux hash."""
    txs = list(vectors._chunk_txs())
    assert len(txs) == len(PREVIEW_ROWS) == 418
    with_aux = 0
    for raw, r in zip(txs, PREVIEW_ROWS, strict=True):
        assert r["haskell"]["ok"]
        _check_row(raw, r["haskell"])
        with_aux += "aux_hash" in r["haskell"]
    assert with_aux > 0


# --- 2. the fork's frozen verdicts and m7.1.6's rows -----------------------------------


def test_the_fork_verdicts_agree() -> None:
    """The pycardano fork's 2778 frozen 11.2.4 verdicts: every Conway row agrees.

    1500 to the fork's PR #16; PRs #18 and #19 (fork main, M7.1.4e and M7.1.4d)
    appended 1278, 248 of them Conway rows (the rest are M7.1.15's, in
    ``test_pre_conway_tx.py``).
    """
    rows = json.loads(_require(FORK_VECTORS).read_text())["vectors"]
    assert len(rows) == 2778
    seen = {"accepted": 0, "refused": 0, "pre-conway": 0}
    for v in rows:
        version = v.get("protocol_version", 10)
        if version < 9:  # Shelley to Babbage: M7.1.15
            seen["pre-conway"] += 1
            continue
        ok, got = _verdict(bytes.fromhex(v["cbor"]), version)
        assert ok == (v["haskell_ok"] in (True, "True")), (v["name"], got)
        if ok:
            assert got.tx_id().hex() == v["haskell_txid"], v["name"]
        seen["accepted" if ok else "refused"] += 1
    assert seen == {"accepted": 427, "refused": 1144, "pre-conway": 1207}, seen


def _script_rows() -> list[dict]:
    rows = []
    for r in SCRIPT_ROWS:
        version = r["protocol_version"][0] if r["protocol_version"] else 9
        if r["era"] == "conway" and version <= 11:
            rows.append(r)
    return rows


@pytest.mark.parametrize("row", _script_rows(), ids=lambda r: r["id"])
def test_m7_1_6_rows_inside_a_transaction(row: dict) -> None:
    """m7.1.6's witness-set and body rows, wrapped in a transaction: Haskell's verdict.

    The witness set or body is the transaction's only unusual part, so the transaction
    verdict is the row's (``witnesses``/``txbody`` kinds of the same oracle).
    """
    raw = bytes.fromhex(row["cbor"])
    if row["kind"] == "witnesses":
        tx = vectors.arr(vectors.body(), raw, vectors.TRUE, vectors.NULL)
    else:
        tx = vectors.arr(raw, vectors.cmap(), vectors.TRUE, vectors.NULL)
    version = row["protocol_version"][0] if row["protocol_version"] else 9
    try:
        ok, got = _verdict(tx, version)
    except RecursionError as e:
        ok, got = False, e
    if ok != row["ok"]:
        raise AssertionError(
            f"vibe refuses, Haskell accepts: {got!r}"
            if row["ok"]
            else f"vibe accepts, Haskell refuses: {row['error']}"
        )


# --- 3. the functions over the original bytes ------------------------------------------


def _golden_tx() -> tuple[bytes, ConwayTx]:
    raw = _require(REPO / "vendor/cardano-ledger/eras/conway/impl/golden/tx.cbor").read_bytes()
    return raw, _decode(raw)


def _items(raw: bytes) -> list[bytes]:
    d = VersionedDecoder(raw, CONWAY)
    n = d.decode_list_len()
    out = []
    for _ in range(n):
        _, item = d.with_slice(lambda d: d.skip_well_formed())  # type: ignore[attr-defined]
        out.append(item)
    return out


def test_tx_id_size_and_aux_hash_are_over_the_original_bytes() -> None:
    """``txIdTx``, ``sizeAlonzoTxF`` and ``hashTxAuxData`` of the Conway golden."""
    raw, tx = _golden_tx()
    body, wits, flag, aux = _items(raw)
    assert flag == b"\xf5" and tx.is_valid
    assert tx.tx_id() == TxId(hashlib.blake2b(body, digest_size=32).digest())
    assert tx.body.original_bytes() == body
    assert tx.size() == 1 + len(body) + len(wits) + len(aux) == len(raw) - 1
    assert bytes(tx.aux_data_hash()) == hashlib.blake2b(aux, digest_size=32).digest()  # type: ignore[arg-type]
    assert tx.to_cbor() == raw


def test_a_three_element_tx_encodes_with_the_flag() -> None:
    """Haskell writes ``[body, wits, true, aux]`` back, the flag included (T:530-566)."""
    b = vectors.body()
    raw = vectors.arr(b, vectors.cmap(), vectors.NULL)
    tx = _decode(raw)
    assert tx.is_valid
    assert tx.to_cbor() == vectors.arr(b, vectors.cmap(), vectors.TRUE, vectors.NULL)
    assert tx.size() == len(raw)
    assert tx.aux_data_hash() is None


def test_non_canonical_bytes_keep_their_hashes() -> None:
    """SER-10: a non-minimal fee, key and aux int, and a non-minimal native script:
    every hash is over the bytes as sent, none over a re-encoding.
    """
    body = (
        b"\xa3\x18\x00"
        + vectors.set258(vectors.TXIN)
        + vectors.uint(1)
        + vectors.arr(vectors.OUT_LEGACY)
        + vectors.uint(2)
        + b"\x1a\x00\x03\x0d\x40"
    )
    script = b"\x82\x18\x00" + vectors.bstr(vectors.h(0xB0))
    wits = vectors.cmap((vectors.uint(1), vectors.set258(script)))
    aux = vectors.cmap((vectors.uint(1), b"\x19\x00\x01"))
    raw = vectors.arr(body, wits, vectors.TRUE, aux)
    tx = _decode(raw)
    assert tx.tx_id() == TxId(hashlib.blake2b(body, digest_size=32).digest())
    assert bytes(tx.aux_data_hash()) == hashlib.blake2b(aux, digest_size=32).digest()  # type: ignore[arg-type]
    assert tx.to_cbor() == raw
    (native,) = tx.wits.native_scripts
    assert original_cbor(native) == script
    # ``hashScript`` = Blake2b-224 of the language tag (0) and the original bytes.
    from vibe.cardano.ledger.eras.allegra.scripts import dec_timelock
    from vibe.cardano.ledger.eras.alonzo.scripts import hash_script

    timelock = decode_full(CONWAY, "Timelock", dec_timelock, script)
    want = hashlib.blake2b(b"\x00" + script, digest_size=28).digest()
    assert bytes(hash_script(timelock)) == want == bytes(native.hash())


def test_the_typed_body_of_the_golden() -> None:
    """The ledger's view of the golden: vibe's certificates, votes and proposals, the
    fork's outputs with their original sizes, the rest from the fork's body.
    """
    _, tx = _golden_tx()
    raw = tx.body.raw
    fork = tx.tx.transaction_body
    assert len(raw.certs) == 19 and len(raw.voting_procedures.procedures) == 3
    assert len(raw.proposal_procedures) == 7
    assert all(isinstance(o, SizedTxOut) for o in raw.outputs)
    assert [o.size for o in raw.outputs] == [len(original_cbor(o)) for o in fork.outputs]  # type: ignore[arg-type]
    assert raw.fee == fork.fee and raw.spend_inputs == frozenset(fork.inputs)
    assert all(isinstance(k, AccountAddress) for k in raw.withdrawals)
    assert raw.treasury_donation == (fork.donation or 0)
    assert tx.body.memo.original_bytes is tx.body.original_bytes()


def test_absent_fields_take_haskells_defaults() -> None:
    """``basicConwayTxBodyRaw``: an empty mint, no votes or proposals, donation 0."""
    raw = _decode(vectors.tx()).body.raw
    assert raw.mint == MultiAsset() and raw.certs == () and raw.proposal_procedures == ()
    assert raw.voting_procedures == VotingProcedures({})
    assert raw.treasury_donation == 0 and raw.network_id is None
    assert raw.invalid_before is None and raw.invalid_hereafter is None


def test_failures_are_deserialise_failures_inside_the_input() -> None:
    """A refusal is ``DecoderErrorDeserialiseFailure`` at an offset of the input."""
    for raw in (vectors.tx() + b"\x00", vectors.arr(vectors.body(), vectors.cmap())):
        with pytest.raises(DecoderError):
            _decode(raw)
    raw = b"\x00" + vectors.tx(vectors.body((vectors.uint(6), vectors.uint(0))))
    d = VersionedDecoder(raw, CONWAY, offset=1)
    with pytest.raises(DecoderErrorDeserialiseFailure) as e:
        decode_conway_tx(d)
    assert e.value.offset == 1


def test_version_12_is_upgrade_track() -> None:
    with pytest.raises(NotImplementedError, match="Dijkstra"):
        _decode(vectors.tx(), 12)


# --- 4. GenTx ------------------------------------------------------------------------


def test_the_gen_tx_golden_tx_id_is_gen_tx_id_conway() -> None:
    """``mkShelleyTx``: the TxId of ``GenTx_Conway`` is ``GenTxId_Conway``'s."""

    def ns(d: VersionedDecoder, f: Any) -> Any:
        d.decode_list_len_of(2)
        assert d.decode_word8() == 6  # Conway's NS index
        return f(d)

    gentx = _require(N2N_GOLDEN / "GenTx_Conway").read_bytes()
    gentxid = _require(N2N_GOLDEN / "GenTxId_Conway").read_bytes()
    tx_id, tx = decode_full(
        Version(0), "GenTx", lambda d: ns(d, decode_conway_gen_tx_payload), gentx
    )
    want = decode_full(
        Version(0), "GenTxId", lambda d: ns(d, decode_conway_gen_tx_id_payload), gentxid
    )
    assert tx_id == want == tx.tx_id()


def test_a_gen_tx_payload_must_be_consumed_in_full() -> None:
    inner = vectors.tx() + b"\x00"
    payload = vectors.tag(24, vectors.bstr(inner))
    with pytest.raises(DecoderError):
        decode_full(Version(0), "GenTx", decode_conway_gen_tx_payload, payload)


# --- 5. mutation checks: each key branch, broken on purpose ----------------------------


def _probe_failures() -> list[str]:
    bad = []
    for r in PROBES:
        try:
            _check_row(bytes.fromhex(r["cbor"]), r["haskell"])
        except AssertionError, RecursionError:
            bad.append(r["name"])
    return bad


def _baseline() -> set[str]:
    """Probe rows that fail unmutated (the pinned fork's strict xfails)."""
    return set(_probe_failures())


MUTANTS: dict[str, tuple[Any, str, Any, set[str]]] = {
    "slice with decodeTerm's rules": (
        conway_tx,
        "_slice",
        lambda d: d.with_slice(lambda d: d.skip_term()),
        {
            "witness datum bignum 2 indefinite 64+1",
            "redeemer list bignum 2 indefinite 64+1",
            "redeemer map bignum 2 indefinite 64+1",
        },
    ),
    "size counts the flag": (
        ConwayTx,
        "size",
        lambda self: len(self.to_cbor()),
        {"base", "3-element tx", "aux shelley metadata"},
    ),
    "a 3-element tx written back without the flag": (
        conway_tx,
        "_with_flag",
        lambda is_valid: b"",
        {"base", "3-element tx"},
    ),
    "the flag ignored": (
        conway_tx,
        "_flag_of",
        lambda tx: True,
        {"base, flag false"},
    ),
    "the aux hash over other bytes than the original": (
        conway_tx,
        "_aux_bytes_of",
        lambda aux: aux.to_cbor() + b"\x00",
        {"aux shelley metadata", "aux metadata non-minimal int"},
    ),
    "the TxId over other bytes than the body's": (
        conway_tx_body,
        "_body_bytes_of",
        lambda body: b"\x00" + original_cbor(body),  # type: ignore[operator]
        {"base", "non-minimal fee", "indefinite body"},
    ),
}


@pytest.mark.parametrize("mutant", list(MUTANTS))
def test_mutants_are_caught(mutant: str, monkeypatch: pytest.MonkeyPatch) -> None:
    baseline = _baseline()
    module, name, replacement, must_fail = MUTANTS[mutant]
    monkeypatch.setattr(module, name, replacement)
    caught = set(_probe_failures()) - baseline
    assert must_fail <= caught, sorted(caught)[:20]


def test_the_fork_tx_id_agrees_on_the_golden() -> None:
    """The facade ``Tx``'s own ``id`` (its memoized body bytes) is ``txIdTx``."""
    _, tx = _golden_tx()
    assert isinstance(tx.tx, Tx)
    assert bytes(tx.tx.id) == bytes(tx.tx_id())
    assert re.fullmatch(r"[0-9a-f]{64}", tx.tx_id().hex())
