"""Decode-edge probes against the ledger oracle's decode op (module m7.0.8c, audit gap G3).

The cases (``tests/conformance/vectors/oracle-decode/edges/cases.jsonl.gz``,
:mod:`vibe.tools.oracle.decode_edge_vectors`) are the four G3 probes (redeemer
record length, wire-113; address header and network nibble, wire-104; nested
duplicate metadata keys, wire-109; a tag-258 IsValid set, blocks-body-12) and the
generic structural sweep of the audit's section 4.1 over every corpus kind
Haskell accepted, with and without re-signing, and the hard-fork envelope's era
index and edits. Both directions are checked: vibe accepting what Haskell
refuses, and vibe refusing what Haskell accepts (a chain split once a Haskell
pool forges the bytes).

What runs now:

* the committed inputs are the generator's, byte for byte (Antithesis
  determinism: a case depends only on the seed, the committed corpus and the
  vendored goldens), and the manifest names them;
* the re-signing reproduces every signable base exactly (Ed25519 is
  deterministic, so the key map and the signing are the generator's);
* each probe has the shape its name says.

The comparison runs vibe's production decoders (the node's LocalTxSubmission
codec on a ``MsgSubmitTx`` frame, Conway's registered ``GenTx`` payload decoder,
the strict block decoder block-fetch and the ChainDB register) against the pinned
oracle's answers (``answers.jsonl.gz``, frozen once with the e7 ledger oracle;
``meta.json`` names the image): the verdict both ways and the TxId on every
request, the failure offset on every refused ``GenTx`` and the whole failure text
of an envelope or block refusal (all agree). The text of a transaction's own
failure is the pycardano fork's, so that comparison is a strict xfail (VNODE-686,
``divergences/serialization.toml``). Each disagreement is a conformance finding,
registered as a strict xfail with a gap entry. Over node-to-node the node's
TxSubmission2 codec (``decode_node_to_node_gentx``, over a ``MsgReplyTxs`` frame) is
compared with Haskell's own N2N answers (``n2n-answers.jsonl.gz``, the oracle's
``gentx`` kind, ``decodeNodeToNode`` at ``CardanoNodeToNodeVersion2``; the N2C answers
are not reused): the verdict, the TxId, every offset and every envelope text agree.

Haskell sites: Alonzo ``TxWits.hs:569-614`` (redeemers), cardano-ledger-core
``Address.hs:459-475, 554-561, 655-700, 919-955`` (addresses and account
addresses), ``Metadata.hs:154-215`` (metadata), Alonzo
``BlockBody/Internal.hs:214-255`` (the IsValid segment), ouroboros-consensus
``SerialiseNodeToClient.hs:362-385`` (the ``GenTx`` envelope at
``CardanoNodeToClientVersion19``); paths under ``vendor/`` at the pinned commits.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import pytest

from vibe.tools.conformance.mutations import encode, parse
from vibe.tools.oracle import decode_edge_vectors as dev

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[2]
CASES = dev.load_cases()
MANIFEST = json.loads(dev.MANIFEST.read_text())
BY_ID = {r["id"]: r for r in CASES}


def _chunks() -> dict[str, list[dict]]:
    """Cases per comparison test: one per group, the structural sweep one per kind."""
    out: dict[str, list[dict]] = defaultdict(list)
    for r in CASES:
        key = f"structural/{r['base']}" if r["group"] == "structural" else r["group"]
        out[key].append(r)
    return dict(out)


CHUNKS = _chunks()


# ---------------------------------------------------------------------------
# The inputs
# ---------------------------------------------------------------------------


def test_the_inputs_are_the_generators() -> None:
    """Rebuilding gives the committed cases byte for byte, and the manifest's counts."""
    rows, manifest = dev.build()
    assert dev.gzip_jsonl(rows) == dev.CASES.read_bytes()
    manifest["cases_sha256"] = MANIFEST["cases_sha256"]
    assert manifest == MANIFEST


def test_the_manifest_names_the_cases() -> None:
    assert hashlib.sha256(dev.CASES.read_bytes()).hexdigest() == MANIFEST["cases_sha256"]
    assert MANIFEST["cases"] == len(CASES) == len(BY_ID)
    assert MANIFEST["requests"] == sum(len(dev.requests_of(r)) for r in CASES)
    assert set(MANIFEST["by_group"]) == set(dev.GROUPS)
    for path, sha in MANIFEST["sources"].items():
        assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == sha, path


def test_every_accepted_corpus_kind_is_swept() -> None:
    """Each kind Haskell accepted (its frozen ``applyTx`` stages) has structural cases."""
    stages = {
        pv: {
            v["n"]: v["stage"]
            for v in map(json.loads, gzip.open(dev.CORPUS / pv / "verdicts.jsonl.gz", "rt"))
        }
        for pv in ("pv10", "pv11")
    }
    for kind, n in MANIFEST["accepted_kinds"].items():
        assert "accepted" in (stages["pv10"][n], stages["pv11"][n]), kind
        assert any(r["base"] == kind for r in CHUNKS[f"structural/{kind}"])
    assert len(MANIFEST["accepted_kinds"]) == len({k for k in MANIFEST["structural_selection"]})


def test_resigning_reproduces_every_signable_base() -> None:
    signable = [k for k, s in MANIFEST["structural_selection"].items() if s["signable"]]
    assert len(signable) >= 80
    for kind in signable:
        base = dev._base(kind)
        assert dev.resign(base) == base, kind


def test_resigned_cases_carry_valid_signatures() -> None:
    """A re-signed case's vkey witnesses sign its own body (``txIdTx``), for the first 300."""
    from vibe.cardano.crypto.dsign import ed25519_verify

    rows = [r for r in CASES if r["resigned"] and r["group"] == "structural"][:300]
    assert len(rows) == 300
    for r in rows:
        top = parse(bytes.fromhex(r["cbor"]))
        txid = hashlib.blake2b(encode(top.children[0]), digest_size=32).digest()
        vk = next(v for k, v in top.children[1].pairs() if k.major == 0 and k.arg == 0)
        for w in (vk.children[0] if vk.major == 6 else vk).children:
            assert ed25519_verify(w.children[0].payload, txid, w.children[1].payload), r["id"]


def test_redeemer_probes_have_their_record_lengths() -> None:
    for r in CHUNKS["redeemer"]:
        label = r["id"].removeprefix("redeemer/")
        wits = parse(bytes.fromhex(r["cbor"])).children[1]
        red = next(v for k, v in wits.pairs() if k.arg == 5)
        if label.startswith("list_entry_len_"):
            assert len(red.children[0].children) == int(label.rsplit("_", 1)[1]), label
        if label in ("map_key_len_1", "map_key_len_3"):
            assert len(red.children[0].children) == int(label[-1]), label
        if label in ("map_value_len_1", "map_value_len_3"):
            assert len(red.children[1].children) == int(label[-1]), label


def test_address_probes_cover_every_header_byte() -> None:
    headers: dict[str, set[int]] = defaultdict(set)
    for r in CHUNKS["address"]:
        _, site, which = r["id"].split("/")
        headers[site].add(int(which.split("_")[1], 16))
    for site in ("output_legacy", "output_map", "withdrawal"):
        assert headers[site] == set(range(256)), site
    for site in (
        "collateral_return",
        "pool_reward_account",
        "proposal_return",
        "treasury_withdrawal",
    ):
        assert headers[site] == set(range(16)), site


def test_isvalid_probes_tag_the_segment() -> None:
    rows = [r for r in CHUNKS["isvalid"] if r["id"].endswith("/tag258_first")]
    assert len(rows) == 6  # every Alonzo-and-later base block
    for r in rows:
        blk = parse(bytes.fromhex(r["cbor"]))
        seg = blk.children[4]
        assert (seg.major, seg.arg) == (6, 258), r["id"]


def test_every_tx_case_is_also_asked_as_a_gentx() -> None:
    for r in CASES:
        names = [n for n, _ in dev.requests_of(r)]
        if r["kind"] == "tx":
            assert names == ["tx", "n2c-gentx"], r["id"]
        else:
            assert names == [r["kind"]], r["id"]


# ---------------------------------------------------------------------------
# vibe against Haskell, through the node's own decoders
# ---------------------------------------------------------------------------

#: Haskell's frozen answers, one per (case, request).
ANSWERS: dict[tuple[str, str], dict] = {
    (a["id"], a["request"]): a for a in map(json.loads, gzip.open(dev.ANSWERS, "rt"))
}

META = json.loads(dev.META.read_text())


def test_the_meta_names_the_answers() -> None:
    """The freeze's record: a pinned image, the file hashes and the answer counts.

    The evidence gate (``provenance.py``) checks only that ``meta.json`` names each
    file and a pinned image; this ties the bytes and the counts, so a swapped or
    partly re-frozen ``answers.jsonl.gz`` fails here.
    """
    from vibe.tools.oracle.ledger import is_pinned

    assert is_pinned(META["image_id"])
    assert (META["module"], META["op"], META["target"]) == (
        "m7.0.8c",
        "decode",
        "cardano-node 11.2.4",
    )
    for name, sha in META["files"].items():
        assert hashlib.sha256((dev.OUT_DIR / name).read_bytes()).hexdigest() == sha, name
    assert set(META["files"]) == {"cases.jsonl.gz", "manifest.json", "answers.jsonl.gz"}
    assert META["cases"] == len(CASES)
    assert META["answers"] == len(ANSWERS) == MANIFEST["requests"]
    assert set(ANSWERS) == {(r["id"], n) for r in CASES for n, _ in dev.requests_of(r)}
    oks = [a["ok"] for a in ANSWERS.values()]
    assert (META["accepted"], META["rejected"], META["exceptions"]) == (
        oks.count(True),
        oks.count(False),
        oks.count(None),
    )


#: ``MsgSubmitTx`` = ``[0, tx]``: the two bytes ahead of the ``GenTx`` in the frame the
#: node reads (``encodeLocalTxSubmission``, ouroboros-network
#: ``Protocol/LocalTxSubmission/Codec.hs:101-128``). A failure offset in the frame is
#: the ``GenTx``'s own offset plus these two bytes, as in cborg's incremental decode.
SUBMIT_TX = b"\x82\x00"

_OFFSET = re.compile(r"^DeserialiseFailure (\d+) ")


@dataclass(frozen=True)
class Verdict:
    """One decode answer.

    ``ok`` (with the TxId), ``reject`` (with the failure text) or ``exception``
    (vibe raised something that is not a decode failure).
    """

    outcome: str
    hash: str | None = None
    text: str | None = None


def _gentx_text(codec_text: str) -> str:
    """The codec failure's text with its offset taken back to the ``GenTx``'s first byte."""
    m = _OFFSET.match(codec_text)
    assert m, f"not cborg's DeserialiseFailure: {codec_text!r}"
    return f"DeserialiseFailure {int(m.group(1)) - len(SUBMIT_TX)} " + codec_text[m.end() :]


def vibe_verdict(request: str, data: bytes, era: str | None) -> Verdict:
    """The answer of vibe to one request, through the decoder the node runs for it.

    ``tx``: Conway's ``GenTx`` payload decoder (``decode_conway_tx``, the one
    :mod:`vibe.cardano.serialization.gentx` registers for index 6) over all the
    bytes at Conway's ``eraProtVerLow`` (9), as the oracle's ``decodeFullAnnotator``;
    the TxId on acceptance, ``show`` of the ``DecoderError`` on failure.

    ``n2c-gentx``: the node's LocalTxSubmission codec
    (:func:`vibe.cardano.mempool.node_ledger.node_codec_local_tx_submission`, what
    ``inbound_server`` runs) over the ``MsgSubmitTx`` frame that carries the bytes;
    the TxId on acceptance, the codec's ``DeserialiseFailure`` on failure.

    ``block``: the strict Shelley-based block decoder the node registers for
    block-fetch and the ChainDB (:func:`vibe.cardano.ledger.eras.block.register_block_decoders`,
    the era's transaction parts decoded) at the era's ``eraProtVerLow``, and the
    Alonzo body's transactions built (``alignedValidFlags``; Haskell forces the
    block value).
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import DecoderError, Version, show_decoder_error
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, block_tag_of_era
    from vibe.cardano.ledger.eras import block as lb
    from vibe.cardano.ledger.eras.alonzo.block_body import AlonzoBlockBody
    from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx
    from vibe.cardano.mempool.node_ledger import node_codec_local_tx_submission
    from vibe.cardano.network.node_to_client.local_tx_submission.type import (
        MsgSubmitTx,
        StIdle,
    )
    from vibe.cardano.serialization import cardano_block as cb
    from vibe.cardano.serialization import gentx
    from vibe.core.protocols.codec import CodecError

    try:
        if request == "tx":
            assert gentx._codec(CardanoEra.CONWAY).decode_payload is decode_conway_tx
            tx = decode_full(Version(9), "Tx", decode_conway_tx, data)
            return Verdict("ok", tx.tx_id().hex())
        if request == "n2c-gentx":
            msg, rest = node_codec_local_tx_submission().decode(StIdle, SUBMIT_TX + data)
            assert isinstance(msg, MsgSubmitTx) and rest == b""
            return Verdict("ok", bytes(msg.tx.tx_id).hex())
        assert era is not None
        name = era.capitalize()
        lb.register_block_decoders()
        dec = cb._BLOCK_DECODERS[block_tag_of_era(CardanoEra[era.upper()])]
        blk = decode_full(lb.era_version(name), "Block", dec, data)
        if isinstance(blk.block_body, AlonzoBlockBody):
            blk.block_body.txs()
        return Verdict("ok")
    except DecoderError as e:
        return Verdict("reject", text=show_decoder_error(e))
    except CodecError as e:
        return Verdict("reject", text=_gentx_text(str(e)))
    except Exception as e:  # noqa: BLE001 - a crash is its own verdict
        return Verdict("exception", text=f"{type(e).__name__}: {e}")


def _haskell(answer: dict) -> Verdict:
    if answer["ok"] is None:
        return Verdict("exception", text=answer["exception"])
    if answer["ok"]:
        return Verdict("ok", answer["hash"] if answer["request"] != "block" else None)
    return Verdict("reject", text=answer["error"])


def _offset(text: str) -> int | None:
    m = _OFFSET.match(text)
    return int(m.group(1)) if m else None


def _inside_tag24(request: str, payload: dict, want: Verdict) -> bool:
    """Haskell refused the ``GenTx`` inside its tag-24 transaction.

    ``fromSerialised`` (ouroboros-network ``Ouroboros/Network/Block.hs:475-486``)
    reports the transaction's own failure with ``fail`` once the tag-24 item is read,
    so Haskell's offset is then the end of the ``GenTx``.
    """
    return request == "n2c-gentx" and _offset(want.text or "") == len(payload["cbor"]) // 2


@pytest.mark.parametrize("chunk", sorted(CHUNKS))
def test_vibe_decodes_as_haskell(chunk: str) -> None:
    """Every request of the chunk, through the node's decoders, against Haskell's answer.

    * the verdict, both directions, and the TxId on acceptance;
    * ``n2c-gentx``: the failure offset on every refusal, and the whole text when
      the failure is the envelope's (``decodeNS``, tag 24, the byte string);
    * ``block``: the whole failure text.

    The text of a transaction's own failure (``tx``, and ``n2c-gentx`` inside tag 24)
    is :func:`test_transaction_failure_text_is_haskells`'s.
    """
    laxer, stricter, other = [], [], []
    for r in CHUNKS[chunk]:
        for request, payload in dev.requests_of(r):
            want = _haskell(ANSWERS[r["id"], request])
            got = vibe_verdict(request, bytes.fromhex(payload["cbor"]), r["era"])
            where = (r["id"], request)
            if want.outcome == "exception":
                # Haskell decoded the bytes and then failed to build the value
                # (block_body_vectors: alignedValidFlags); vibe must not accept them.
                if got.outcome == "ok":
                    laxer.append((*where, want.text))
                continue
            if got.outcome == "ok" and want.outcome == "reject":
                laxer.append(where)
            elif want.outcome == "ok" and got.outcome != "ok":
                stricter.append((*where, got.text))
            elif got.outcome != want.outcome or got.hash != want.hash:
                other.append((*where, got, want))
            elif want.outcome == "reject" and request == "n2c-gentx":
                assert got.text is not None and want.text is not None
                inner = _inside_tag24(request, payload, want)
                if _offset(got.text) != _offset(want.text) or (
                    not inner and got.text != want.text
                ):
                    other.append((*where, got.text, want.text))
            elif want.outcome == "reject" and request == "block" and got.text != want.text:
                other.append((*where, got.text, want.text))
    assert not (laxer or stricter or other), (
        f"vibe accepts what Haskell refuses: {laxer[:10]} ({len(laxer)}); "
        f"vibe refuses what Haskell accepts: {stricter[:10]} ({len(stricter)}); "
        f"other (TxId, crash, offset or envelope text): {other[:10]} ({len(other)})"
    )


@pytest.mark.parametrize(
    "case_id", ["era/corpus_valid/envelope_arity_1", "era/corpus_valid/envelope_arity_3"]
)
def test_codec_failure_is_cborgs_deserialise_failure(case_id: str) -> None:
    """The node's N2C codec reports an ``NS`` of the wrong size as Haskell does.

    ``decodeNS`` runs cardano-binary's ``enforceSize "decodeNS" 2``, whose
    ``matchSize`` raises ``cborError (DecoderErrorSizeMismatch ...)`` and
    ``cborError = fail . formatToString build`` (cardano-base at the pin,
    ``cardano-binary/src/Cardano/Binary/FromCBOR.hs:191-201, 639-640``;
    ouroboros-consensus ``HardFork/Combinator/AcrossEras.hs:80, 145-150``): a cborg
    ``DeserialiseFailure`` at the offset after the list head, its text shown with
    ``show``'s escapes. vibe's ``run_decoder`` gave the bare ``Buildable`` text with no
    offset and a raw newline (found by m7.0.8c, fixed there).
    """
    r = BY_ID[case_id]
    ((request, payload),) = dev.requests_of(r)
    want = ANSWERS[case_id, request]
    assert want["error"].startswith("DeserialiseFailure 1 ") and "\\n" in want["error"]
    got = vibe_verdict(request, bytes.fromhex(payload["cbor"]), r["era"])
    assert got == Verdict("reject", text=want["error"])


#: The transaction-failure text comparison, in shards that fit a CI test.
TEXT_SHARDS = 8


@pytest.mark.parametrize("shard", range(TEXT_SHARDS))
@pytest.mark.parametrize("request_kind", ["tx", "n2c-gentx"])
def test_transaction_failure_text_is_haskells(request_kind: str, shard: int) -> None:
    """A transaction's own decode failure: Haskell's whole text, offset included.

    ``tx``: ``DecoderErrorDeserialiseFailure "Tx" (DeserialiseFailure offset text)``;
    ``n2c-gentx``: the failure inside tag 24, ``DeserialiseFailure <end of the GenTx>
    text``. Text only, the verdicts and offsets agree (:func:`test_vibe_decodes_as_haskell`):
    the Conway decoder is the pycardano fork's (design D-I1), which tracks no offsets
    and words its failures its own way. Inside a ``GenTx`` the era-index edits also
    reach the pre-Conway decoders (vibe's era rules over the fork's parts): 504 rows,
    202 of them differ. Strict xfails (``divergences/serialization.toml``,
    VNODE-686), gaps "Conway transaction decode failures" and "a GenTx decode failure"
    in ``docs/specs/gaps/serialization.md``.
    """
    differ, same = [], 0
    for i, r in enumerate(CASES):
        if i % TEXT_SHARDS != shard:
            continue
        for request, payload in dev.requests_of(r):
            if request != request_kind:
                continue
            want = _haskell(ANSWERS[r["id"], request])
            if want.outcome != "reject":
                continue
            if request == "n2c-gentx" and not _inside_tag24(request, payload, want):
                continue
            got = vibe_verdict(request, bytes.fromhex(payload["cbor"]), r["era"])
            if got.text == want.text:
                same += 1
            else:
                differ.append((r["id"], got.text, want.text))
    assert not differ, (
        f"{len(differ)} {request_kind} failure texts differ from Haskell's ({same} agree): "
        f"{differ[:5]}"
    )


# ---------------------------------------------------------------------------
# Over node-to-node: TxSubmission2's GenTx decoder
# ---------------------------------------------------------------------------

#: Haskell's node-to-node answers (``--freeze-n2n``), one per (case, ``gentx``).
N2N_ANSWERS: dict[tuple[str, str], dict] = {
    (a["id"], a["request"]): a for a in map(json.loads, gzip.open(dev.N2N_ANSWERS, "rt"))
}

N2N_META = json.loads(dev.N2N_META.read_text())

#: ``MsgReplyTxs`` = ``[3, [_ tx, ... _]]`` with one transaction: the three bytes
#: ahead of the ``GenTx`` in the frame the node reads, and the break after it
#: (``encodeTxSubmission2``, ouroboros-network
#: ``Protocol/TxSubmission2/Codec.hs:352-356``; ``decodeListLenIndef`` at :433).
REPLY_TXS = b"\x82\x03\x9f"
BREAK = b"\xff"

#: The chunks that ask a ``GenTx`` (the ``isvalid`` blocks ask none).
N2N_CHUNKS = sorted(
    c for c, rows in CHUNKS.items() if any(r["gentx"] or r["kind"] == "n2c-gentx" for r in rows)
)


def test_the_n2n_meta_names_the_answers() -> None:
    """The N2N freeze's record: a pinned image, the file hashes, the counts, the kind.

    Every N2N question is one ``n2c-gentx`` question's bytes asked as ``gentx``; the
    frozen N2C answers are not reused for it.
    """
    from vibe.tools.oracle.ledger import is_pinned

    assert is_pinned(N2N_META["image_id"])
    assert (N2N_META["module"], N2N_META["op"], N2N_META["kind"], N2N_META["target"]) == (
        "m7.0.8c",
        "decode",
        "gentx",
        "cardano-node 11.2.4",
    )
    for name, sha in N2N_META["files"].items():
        assert hashlib.sha256((dev.OUT_DIR / name).read_bytes()).hexdigest() == sha, name
    assert set(N2N_META["files"]) == {"cases.jsonl.gz", "manifest.json", "n2n-answers.jsonl.gz"}
    want = {(r["id"], n) for r in CASES for n, _ in dev.n2n_requests_of(r)}
    assert set(N2N_ANSWERS) == want
    assert len(want) == sum(1 for k in ANSWERS if k[1] == "n2c-gentx")
    oks = [a["ok"] for a in N2N_ANSWERS.values()]
    assert (N2N_META["answers"], N2N_META["accepted"], N2N_META["rejected"]) == (
        len(oks),
        oks.count(True),
        oks.count(False),
    )
    assert N2N_META["exceptions"] == oks.count(None)


def vibe_n2n_verdict(data: bytes) -> Verdict:
    """The answer of vibe through the node's TxSubmission2 codec.

    ``cardano_codec_tx_submission2`` (``decode_node_to_node_gentx``) over a
    ``MsgReplyTxs`` frame that carries the bytes.

    The TxId on acceptance; on failure the codec's ``DeserialiseFailure`` with its
    offset taken back to the ``GenTx``'s first byte.
    """
    from vibe.cardano.network.txsubmission.cardano_codec import cardano_codec_tx_submission2
    from vibe.cardano.network.txsubmission.codec import MsgReplyTxs, TxSubmissionStateToken
    from vibe.core.protocols.codec import CodecError

    codec = cardano_codec_tx_submission2()
    try:
        msg, rest = codec.decode_in(TxSubmissionStateToken.StTxs, REPLY_TXS + data + BREAK)
        assert isinstance(msg, MsgReplyTxs) and len(msg.txs) == 1 and rest == b""
        return Verdict("ok", bytes(msg.txs[0].tx_id).hex())
    except CodecError as e:
        m = _OFFSET.match(str(e))
        assert m, f"not cborg's DeserialiseFailure: {e}"
        return Verdict(
            "reject",
            text=f"DeserialiseFailure {int(m.group(1)) - len(REPLY_TXS)} " + str(e)[m.end() :],
        )
    except Exception as e:  # noqa: BLE001 - a crash is its own verdict
        return Verdict("exception", text=f"{type(e).__name__}: {e}")


@pytest.mark.parametrize("chunk", N2N_CHUNKS)
def test_vibe_decodes_n2n_gentx_as_haskell(chunk: str) -> None:
    """Every ``GenTx`` of the chunk through TxSubmission2's decoder, against Haskell's
    ``decodeNodeToNode`` at ``CardanoNodeToNodeVersion2``.

    The verdict both ways, the TxId on acceptance, the failure offset on every
    refusal, and the whole text when the failure is the envelope's. A failure inside
    tag 24 is the transaction's own, whose text is the fork's
    (:func:`test_transaction_failure_text_is_haskells`, the same decoders).
    """
    laxer, stricter, other = [], [], []
    for r in CHUNKS[chunk]:
        for request, payload in dev.n2n_requests_of(r):
            want = _haskell(N2N_ANSWERS[r["id"], request])
            got = vibe_n2n_verdict(bytes.fromhex(payload["cbor"]))
            where = (r["id"], request)
            if want.outcome == "exception":
                if got.outcome == "ok":
                    laxer.append((*where, want.text))
                continue
            if got.outcome == "ok" and want.outcome == "reject":
                laxer.append(where)
            elif want.outcome == "ok" and got.outcome != "ok":
                stricter.append((*where, got.text))
            elif got.outcome != want.outcome or got.hash != want.hash:
                other.append((*where, got, want))
            elif want.outcome == "reject":
                assert got.text is not None and want.text is not None
                inner = _offset(want.text) == len(payload["cbor"]) // 2
                if _offset(got.text) != _offset(want.text) or (
                    not inner and got.text != want.text
                ):
                    other.append((*where, got.text, want.text))
    assert not (laxer or stricter or other), (
        f"vibe accepts what Haskell refuses: {laxer[:10]} ({len(laxer)}); "
        f"vibe refuses what Haskell accepts: {stricter[:10]} ({len(stricter)}); "
        f"other (TxId, crash, offset or envelope text): {other[:10]} ({len(other)})"
    )
