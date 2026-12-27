"""Real preview headers, as Haskell nodes wrote and accepted them, decode and verify.

Three Haskell-written sources, all in the repository:

* ``../fixtures/preview_headers.json``: 100 Conway headers from a Haskell
  node's preview ImmutableDB (10 blocks from each of 10 chunks), each with its
  hash from the ImmutableDB secondary index;
* ``tests/fixtures/haskell-db/preview/immutable/3038{0,1,2}``: three complete
  Conway chunks written by cardano-node 11.2.4, with their secondary indexes
  (block offset, header offset and size, header hash);
* ``tests/fixtures/praos/preview/headers_*.cbor``: every header of three slot
  ranges (Babbage epoch 200, Conway epochs 1038 and 1039) cut out of an
  ImmutableDB, a chain segment each.

For every header vibe must give the Haskell header hash
(``headerHash``, from the original bytes) and size, decode at the era's
``eraProtVerLow``, and its :func:`signable_representation` must be the
message the pool's KES key signed: ``verifySignedKES`` with the OCert hot key
at ``kesPeriod slot - c_0`` verifies over it (``doValidateKESSignature``,
ouroboros-consensus Praos.hs:626-645), as do the OCert cold signature over
``ocertToSignable`` and ``proofToHash`` of the VRF proof. Haskell accepted
every one of these headers, so each check is a verdict it has already given.

The whole preview history (rework plan §4.4, module m7.1.12's C2 gate, VNODE-534):
``tests/conformance/vectors/serialization/preview-history/`` freezes a walk of every
block of a preview ImmutableDB (chunks 00000-30474, through the van Rossem hard fork
to protocol version 11) next to db-analyser 11.2.4's listing and per-block counts over
the same chunks, per era and per header protocol-version major, and the e4 ledger
oracle's TxIds on a stratified sample. The offline tests compare those; with ``VIBE_PREVIEW_IMMUTABLE``
set, :func:`test_full_preview_history` walks the DB again.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, kes_verify
from vibe.cardano.crypto.ocert import verify_ocert_cold_sig
from vibe.cardano.crypto.vrf import vrf_proof_to_hash
from vibe.cardano.protocol.praos.header import (
    Header,
    decode_header,
    header_hash,
    header_size,
    kes_period,
    mk_header,
    signable_representation,
)
from vibe.tools.conformance.divergences import PendingEvidence

from . import header_corpus as hc

pytestmark = [pytest.mark.serialization, pytest.mark.golden]

TESTS = Path(__file__).resolve().parents[2]
PREVIEW = json.loads((TESTS / "protocol/fixtures/preview_headers.json").read_text())
IMMUTABLE = TESTS / "fixtures/haskell-db/preview/immutable"
PRAOS = TESTS / "fixtures/praos/preview"
GENESIS = json.loads(
    (hc.REPO / "infra/preview-deploy/haskell-preview/config/shelley-genesis.json").read_text()
)
SLOTS_PER_KES_PERIOD = GENESIS["slotsPerKESPeriod"]
CONWAY = ERA_PROT_VER_LOW["Conway"]
BABBAGE = ERA_PROT_VER_LOW["Babbage"]


def _check_crypto(h: Header) -> None:
    body = h.body
    oc = body.ocert
    t = kes_period(body.slot_no, SLOTS_PER_KES_PERIOD) - oc.kes_period
    msg = signable_representation(body)
    assert kes_verify(oc.vk_hot, CARDANO_KES_DEPTH, t, h.sig, msg)
    assert not kes_verify(oc.vk_hot, CARDANO_KES_DEPTH, t + 1, h.sig, msg)
    assert verify_ocert_cold_sig(body.issuer_vk, oc)
    assert vrf_proof_to_hash(body.vrf_res.proof) == body.vrf_res.output


def _check_bytes(h: Header, raw: bytes) -> None:
    # Haskell wrote these canonically: the KES message is the body slice, and
    # vibe's encoder rebuilds the header byte for byte.
    body_raw, _ = hc.items(raw)
    assert signable_representation(h.body) == body_raw
    assert mk_header(h.body, h.sig) == h


def test_preview_fixture_size() -> None:
    assert len(PREVIEW["headers"]) == 100
    assert PREVIEW["slots_per_kes_period"] == SLOTS_PER_KES_PERIOD


@pytest.mark.parametrize(
    "row", PREVIEW["headers"], ids=[str(r["slot"]) for r in PREVIEW["headers"]]
)
def test_preview_header(row: dict[str, object]) -> None:
    raw = bytes.fromhex(str(row["header"]))
    h = decode_full(CONWAY, "Header", decode_header, raw)
    assert header_hash(h).hex() == row["hash"]
    assert header_size(h) == len(raw)
    assert h.body.slot_no == row["slot"]
    _check_bytes(h, raw)
    _check_crypto(h)


def _chunk_headers(chunk: int) -> list[tuple[bytes, bytes, int]]:
    """``(header bytes, index hash, index header size)`` per secondary entry."""
    data = (IMMUTABLE / f"{chunk:05d}.chunk").read_bytes()
    sec = (IMMUTABLE / f"{chunk:05d}.secondary").read_bytes()
    assert len(sec) % 56 == 0
    out = []
    for i in range(0, len(sec), 56):
        e = sec[i : i + 56]  # Secondary.Entry (Secondary.hs:60-104)
        block_offset = int.from_bytes(e[0:8])
        header_offset = int.from_bytes(e[8:10])
        size = int.from_bytes(e[10:12])
        start = block_offset + header_offset
        assert data[block_offset : block_offset + 2] == b"\x82\x07"  # Conway disk tag
        out.append((data[start : start + size], e[16:48], size))
    return out


@pytest.mark.parametrize("chunk", [30380, 30381, 30382])
def test_immutable_db_chunk(chunk: int) -> None:
    """Every header of a Haskell-written chunk hashes to its secondary-index hash."""
    entries = _chunk_headers(chunk)
    assert entries
    for raw, index_hash, size in entries:
        h = decode_full(CONWAY, "Header", decode_header, raw)
        assert header_hash(h) == index_hash
        assert header_size(h) == size
        _check_bytes(h, raw)
        _check_crypto(h)


def _segment(name: str) -> list[bytes]:
    data = (PRAOS / name).read_bytes()
    out, i = [], 0
    while i < len(data):
        j = hc.skip(data, i)
        out.append(data[i:j])
        i = j
    return out


# The era comes from the hard-fork history (the README: Babbage epoch 200,
# Conway epochs 1038-1039), never from the header: ``hbProtVer`` is the
# forging node's version, so Babbage-era blocks here already carry 9.
SEGMENTS = {
    "headers_17331829_17340524.cbor": BABBAGE,
    "headers_89735035_89743744.cbor": CONWAY,
    "headers_89765263_89771093.cbor": CONWAY,
}


@pytest.mark.parametrize("name", list(SEGMENTS))
def test_chain_segment(name: str) -> None:
    """A run of consecutive headers: each one's ``hbPrev`` is the previous one's hash."""
    raws = _segment(name)
    assert len(raws) > 50
    prev: bytes | None = None
    for raw in raws:
        h = decode_full(SEGMENTS[name], "Header", decode_header, raw)
        assert header_hash(h) == hashlib.blake2b(raw, digest_size=32).digest()
        if prev is not None:
            assert h.body.prev_hash == prev
        prev = header_hash(h)
        _check_bytes(h, raw)
        _check_crypto(h)


def test_tampered_header_fails() -> None:
    """One flipped bit in the body or in the OCert signature fails its check."""
    raw = bytes.fromhex(str(PREVIEW["headers"][0]["header"]))
    h = decode_full(CONWAY, "Header", decode_header, raw)
    body = h.body
    t = kes_period(body.slot_no, SLOTS_PER_KES_PERIOD) - body.ocert.kes_period
    msg = bytearray(signable_representation(body))
    msg[-1] ^= 1
    assert not kes_verify(body.ocert.vk_hot, CARDANO_KES_DEPTH, t, h.sig, bytes(msg))
    from dataclasses import replace

    bad = replace(body.ocert, sigma=bytes([body.ocert.sigma[0] ^ 1]) + body.ocert.sigma[1:])
    assert not verify_ocert_cold_sig(body.issuer_vk, bad)


def test_kes_period_is_slot_division() -> None:
    """``kesPeriod`` (OCert.hs:129-134): integer division; zero slots per period is an error."""
    assert kes_period(SLOTS_PER_KES_PERIOD - 1, SLOTS_PER_KES_PERIOD) == 0
    assert kes_period(SLOTS_PER_KES_PERIOD, SLOTS_PER_KES_PERIOD) == 1
    with pytest.raises(ValueError, match="set to zero"):
        kes_period(1, 0)


# ---------------------------------------------------------------------------
# The full preview history (module m7.1.12's C2 gate, VNODE-534)
# ---------------------------------------------------------------------------

HISTORY = hc.REPO / "tests/conformance/vectors/serialization/preview-history"
SUMMARY = json.loads((HISTORY / "summary.json").read_text())
SAMPLE = [json.loads(x) for x in (HISTORY / "oracle_sample.jsonl").read_text().splitlines()]
SAMPLE_META = json.loads((HISTORY / "oracle_sample.meta.json").read_text())
PREVIEW_IMMUTABLE = os.environ.get("VIBE_PREVIEW_IMMUTABLE")
needs_preview_db = pytest.mark.skipif(
    not PREVIEW_IMMUTABLE,
    reason="VNODE-534 (m7.1.12 C2 gate): set VIBE_PREVIEW_IMMUTABLE to the immutable/ directory "
    "of the preview ImmutableDB the frozen summary was taken from (chunks 00000-30474)",
)
#: Every check :func:`vibe.tools.oracle.preview_history.walk_chunk` counts once per block.
PER_BLOCK_CHECKS = (
    "crc",
    "decode",
    "header-slice",
    "header-hash",
    "slot",
    "integrity",
    "reencode",
)


#: The two Haskell-accepted preview blocks the walk refuses (the M7.1.12 PV 11 tail,
#: wave R2): each carries one transaction whose metadata nests lists about 16,050 and
#: 4,000 deep. The pycardano fork's metadata decode (``serialization._normalize_immutable``
#: and ``metadata._check_metadatum``) recurses once per level and stops at Python's
#: recursion limit; Haskell's ``decodeMetadatum`` has no depth bound, and the e4 oracle
#: decodes both transactions with these TxIds. Held off: milestones, S1/S3/S5, wave R2.
#: ``blockNo: (chunk, offset, slot, header hash, the deep transaction's TxId)``.
DEEP_METADATA_BLOCKS = {
    4821137: (
        29411,
        28594,
        127055999,
        "e5a2152e974d69023be7e7bb8e96141e65d28c2473836285ef06f4575833cb87",
        "ede279c9cf7f9d4bb909f03ae06af5afedada6aaa9ca305c2cd6df3a4fd179e5",
    ),
    4821415: (
        29412,
        1121521,
        127062625,
        "1b5ef922899e26ed1a0f9f450e669d0aaea714d63f7341a2d3910d62cd2710c7",
        "bf46b72495aeaa95cfaf93714d8818527ce018baaa2789b16f1b0990a6ca15b9",
    ),
}


def test_preview_history_summary_is_db_analysers() -> None:
    """The frozen walk equals db-analyser 11.2.4 on every counter and digest, per era,
    except for the two deep-metadata blocks it refuses (:data:`DEEP_METADATA_BLOCKS`).

    Offline: both halves were frozen from the same chunks (the vibe walk and the four
    db-analyser streams; ``python -m vibe.tools.oracle.preview_history``). Alonzo and
    Babbage agree in full; Conway and the whole chain differ by exactly those two blocks
    (db-analyser's rows of them land in no protocol-version major, because the walk
    decoded no header for them), and every other block passed every check.
    """
    from vibe.tools.oracle import preview_history as ph

    s = SUMMARY
    vibe, hs = s["vibe"], s["haskell"]
    assert s["chunks"] == {"count": 30475, "first": 0, "last": 30474}
    assert s["protocol_magic_id"] == 2
    assert sorted(vibe["eras"]) == ["Alonzo", "Babbage", "Conway"]
    # The immutable tip is db-analyser's last block and vibe's.
    assert s["tip"] == hs["tip"]
    assert (vibe["total"]["last_slot"], vibe["total"]["last_hash"]) == (
        hs["tip"]["slot"],
        hs["tip"]["hash"],
    )
    # Every disagreement is the two refused blocks': the Conway and whole-chain rows, and
    # db-analyser's rows of no major. Every major's own row agrees (no ``PV<n>.`` line).
    bad = ph.disagreements(s)
    kinds = {b.split(":")[0].split(".")[0] for b in bad}
    assert bad and kinds == {
        "Conway",
        "total",
        "PV unknown",
        "protocol versions ['6', '7', '8', '9', '10', '11', '12'] != ['6', '7', '8', '9', '10', '11', '12', 'unknown']",
    }, bad
    gone = hs["protocol_versions"]["unknown"]
    assert (gone["blocks"], gone["first_block_no"], gone["last_block_no"]) == (
        2,
        *sorted(DEEP_METADATA_BLOCKS),
    )
    for where in ("total",):
        for key in ("blocks", "txs", "outputs", "tx_bytes"):
            assert hs[where][key] - vibe[where][key] == gone[key], (where, key)
    for key in ("blocks", "txs", "outputs", "tx_bytes"):
        assert hs["eras"]["Conway"][key] - vibe["eras"]["Conway"][key] == gone[key], key
    for era in ("Alonzo", "Babbage"):
        for key in COMPARED_KEYS:
            assert vibe["eras"][era][key] == hs["eras"][era][key], (era, key)
    fails = vibe["eras"]["Conway"]["failures"]
    assert vibe["total"]["decode_failures"] == vibe["eras"]["Conway"]["decode_failures"] == 2
    assert [(f["chunk"], f["offset"], f["kind"]) for f in fails] == [
        (c, o, "tx-part-Conway") for c, o, *_ in DEEP_METADATA_BLOCKS.values()
    ]
    assert all("maximum recursion depth exceeded" in f["error"] for f in fails)
    for era in ("Alonzo", "Babbage"):
        assert vibe["eras"][era]["decode_failures"] == 0 and vibe["eras"][era]["failures"] == []
    blocks = vibe["total"]["blocks"]
    checks = vibe["checks"]
    assert checks["crc"] == blocks + 2  # the two refused blocks' CRCs hold
    for name in PER_BLOCK_CHECKS[1:]:
        assert checks[name] == blocks, name
    assert checks["tx"] == vibe["total"]["txs"]
    # Each refused block's successor names it as hbPrev: those two links break.
    assert checks["link"] == blocks - 2 and checks["link-break"] == 2
    assert [b.split(" prev ")[1] for b in vibe["link_breaks"]] == [
        h for *_, h, _tx in DEEP_METADATA_BLOCKS.values()
    ]
    assert checks["primary-index"] == s["chunks"]["count"]
    # The eras follow each other on the chain, in order.
    order = [vibe["eras"][e] for e in ("Alonzo", "Babbage", "Conway")]
    for a, b in zip(order, order[1:], strict=False):
        assert a["last_block_no"] + 1 == b["first_block_no"]
        assert a["last_slot"] < b["first_slot"]


def test_preview_history_gate_holds() -> None:
    """The C2 gate: 0 refusals and every counter and digest equal to db-analyser's.

    A strict xfail (``tests/conformance/divergences/serialization.toml``) while vibe
    refuses the two deep-metadata blocks; it passes once the summary is re-frozen with
    the fork's metadata decode made iterative.
    """
    from vibe.tools.oracle import preview_history as ph

    assert ph.disagreements(SUMMARY) == []
    assert SUMMARY["vibe"]["total"]["decode_failures"] == 0


DEEP_METADATA_TXS = [
    json.loads(x) for x in (HISTORY / "deep_metadata_txs.oracle.jsonl").read_text().splitlines()
]


def _vibe_decodes(label: str, dec, data: bytes):  # type: ignore[no-untyped-def]
    from vibe.cardano.binary.decoding import DecoderError

    try:
        return decode_full(ERA_PROT_VER_LOW["Conway"], label, dec, data)
    except DecoderError as e:
        refusal = f"vibe refuses a {label} Haskell decodes: {e}"
    # Raised without the DecoderError's chain: its cause is a RecursionError about 1,000
    # frames deep, and pytest's report of that chain (``recursionindex`` compares every
    # pair of frames' locals) took 75 to over 300 seconds per test, past pytest-timeout,
    # which then ends the whole session with an INTERNALERROR.
    raise AssertionError(refusal)


@pytest.mark.parametrize("row", DEEP_METADATA_TXS, ids=[r["id"] for r in DEEP_METADATA_TXS])
def test_deep_metadata_transaction_decodes_as_haskells(row: dict[str, object]) -> None:
    """The deep-metadata transactions of :data:`DEEP_METADATA_BLOCKS` (offline).

    The e4 oracle decodes each one (``decode`` kind ``tx``) with its TxId and re-encodes
    it to its bytes; vibe's whole-transaction decoder and the block body's
    auxiliary-data part decoder must take it too. A strict xfail (divergence registry)
    while the pycardano fork's metadata decode recurses once per nesting level.
    """
    from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx, decode_conway_tx_aux_data

    tx = bytes.fromhex(str(row["tx"]))
    haskell = row["haskell"]
    assert isinstance(haskell, dict) and haskell["ok"] and haskell["reencode"]
    assert hashlib.blake2b(_tx_body_slice(tx), digest_size=32).hexdigest() == haskell["txid"]
    assert DEEP_METADATA_BLOCKS[int(str(row["block_no"]))][4] == haskell["txid"]
    t = _vibe_decodes("Tx", decode_conway_tx, tx)
    assert t.tx_id().hex() == haskell["txid"]
    assert t.to_cbor() == tx
    _vibe_decodes("TxAuxData", decode_conway_tx_aux_data, _tx_aux_slice(tx))


def _tx_items(tx: bytes) -> list[bytes]:
    """``[body, wits, flag, aux]`` of a transaction's bytes (no vibe decoder; iterative)."""
    from vibe.cardano.serialization.cardano_block import cbor_item_end

    assert tx[0] == 0x84
    out, at = [], 1
    for _ in range(4):
        end = cbor_item_end(tx, at)
        out.append(tx[at:end])
        at = end
    assert at == len(tx)
    return out


def _tx_body_slice(tx: bytes) -> bytes:
    return _tx_items(tx)[0]


def _tx_aux_slice(tx: bytes) -> bytes:
    return _tx_items(tx)[3]


#: The van Rossem hard fork on preview: the first header announcing protocol version 11,
#: the last one announcing 10 and the first one announcing 12 (the majors interleave).
PV_EDGES = {
    "first 11": (
        4200964,
        109853590,
        "4c7dd0a5b34c250a0fd7f9f5354dca2315ff1d8d8127e244292145cc0da9c4ae",
    ),
    "last 10": (
        4372303,
        114562573,
        "b1ee2a239d915981b43d4b47debea946f9da9e2e7d01b576c184f643921255d4",
    ),
    "first 12": (
        4259486,
        111472002,
        "990f4404b5d4004ddd0cf111a82a8fa3b2a48286015d07228af05b6446a5431d",
    ),
}


def test_preview_history_protocol_versions_are_db_analysers() -> None:
    """The walk split by header protocol-version major equals db-analyser's rows bucketed
    by the walk's ``blockNo`` to major map, on every counter and digest (offline).

    Every block of every major passed every check, with no failure, and the majors
    partition the chain: their counters add up to the whole chain's. Majors 10 to 12
    are Conway's only; 11 begins at the block the van Rossem tail starts with.
    """
    s = SUMMARY
    vp, hp = dict(s["vibe"]["protocol_versions"]), dict(s["haskell"]["protocol_versions"])
    # The two refused blocks (:data:`DEEP_METADATA_BLOCKS`) have no major.
    assert vp.pop("unknown") == {"decode_failures": 2}
    assert hp.pop("unknown")["blocks"] == 2
    assert sorted(vp, key=int) == sorted(hp, key=int)
    assert {"10", "11", "12"} <= set(vp)
    for m, row in vp.items():
        for key in (*COMPARED_KEYS, "first_hash", "first_epoch", "last_epoch"):
            assert row[key] == hp[m][key], (m, key)
        assert row["decode_failures"] == 0
        for name in PER_BLOCK_CHECKS:
            assert row["checks"][name] == row["blocks"], (m, name)
        assert row["checks"].get("tx", 0) == row["txs"], m
        # The refused blocks' successors are major 11's: their links break.
        breaks = 2 if m == "11" else 0
        assert row["checks"].get("link") == row["blocks"] - breaks, m
        assert row["checks"].get("link-break", 0) == breaks, m
        assert sum(row["eras"].values()) == row["blocks"]
    for key in ("blocks", "txs", "outputs", "tx_bytes"):
        assert sum(r[key] for r in vp.values()) == s["vibe"]["total"][key], key
    # Majors 11 and 12 are Conway's only; 10 began in Babbage (headers of nodes running
    # newer software).
    for m in ("11", "12"):
        assert list(vp[m]["eras"]) == ["Conway"], m
    first11, last10, first12 = PV_EDGES.values()
    assert (vp["11"]["first_block_no"], vp["11"]["first_slot"], vp["11"]["first_hash"]) == first11
    assert (vp["10"]["last_block_no"], vp["10"]["last_slot"], vp["10"]["last_hash"]) == last10
    assert (vp["12"]["first_block_no"], vp["12"]["first_slot"], vp["12"]["first_hash"]) == first12
    assert (vp["11"]["first_epoch"], vp["10"]["last_epoch"], vp["12"]["first_epoch"]) == (
        1271,
        1325,
        1290,
    )
    # The oracle sample has protocol-version 10 and 11 strata.
    by_major = s["oracle_sample"]["rows_by_major"]
    assert by_major == s["vibe_sample"]["rows_by_major"]
    assert by_major["10"] > 0 and by_major["11"] > 0
    assert sum(by_major.values()) == s["oracle_sample"]["rows"]


#: The counters and digests both halves give (``preview_history.COMPARED``).
COMPARED_KEYS = (
    "blocks",
    "txs",
    "outputs",
    "tx_bytes",
    "first_slot",
    "last_slot",
    "first_block_no",
    "last_block_no",
    "last_hash",
    "listing_sha256",
    "tuples_sha256",
)


def test_preview_history_summary_catches_a_difference() -> None:
    """Mutation: one changed digest, counter or tip is a new disagreement.

    The frozen summary already disagrees (the two deep-metadata blocks), so each
    mutant must add a line of its own, naming the changed key, to those.
    """
    import copy

    from vibe.tools.oracle import preview_history as ph

    assert ph.COMPARED == COMPARED_KEYS
    base = set(ph.disagreements(SUMMARY))
    for path in (
        ("vibe", "eras", "Conway", "listing_sha256"),
        ("haskell", "eras", "Babbage", "tuples_sha256"),
        ("vibe", "eras", "Alonzo", "tx_bytes"),
        ("vibe", "total", "last_hash"),
        ("vibe", "protocol_versions", "11", "first_hash"),
        ("haskell", "protocol_versions", "10", "tuples_sha256"),
        ("vibe", "protocol_versions", "12", "blocks"),
    ):
        s = copy.deepcopy(SUMMARY)
        d = s
        for k in path[:-1]:
            d = d[k]
        d[path[-1]] = 0 if isinstance(d[path[-1]], int) else "00" * 32
        new = set(ph.disagreements(s)) - base
        assert new and all(path[-1] in b for b in new), (path, new)
    # A block the walk could not decode has no major: db-analyser's row lands in none.
    s = copy.deepcopy(SUMMARY)
    s["haskell"]["protocol_versions"]["unknown"] = s["haskell"]["protocol_versions"].pop("12")
    assert set(ph.disagreements(s)) - base


def test_preview_history_oracle_sample_is_vibes() -> None:
    """The pinned oracle's TxIds and re-encodings on the sample are vibe's (offline).

    The rows were frozen from the e4 ledger oracle (op ``decode``, kind ``tx``, at
    ``eraProtVerLow``) over each sampled transaction reassembled from its block as
    ``alonzoSegwitTx`` does; vibe's walk gave the same normal form over the same
    transactions, decoded inside their blocks (``vibe_sample``).
    """
    from vibe.tools.oracle import preview_history as ph
    from vibe.tools.oracle.ledger import is_pinned

    assert is_pinned(SAMPLE_META["image_id"])
    assert SAMPLE_META["image"].endswith(":11.2.4-e4")
    assert SAMPLE_META["rows"] == len(SAMPLE) == SUMMARY["oracle_sample"]["rows"]
    assert all(r["ok"] for r in SAMPLE)
    # Haskell's canonical re-encoding of each memoized transaction is its own bytes.
    assert all(r["reencode"] is True for r in SAMPLE)
    assert {r["era"] for r in SAMPLE} == {"alonzo", "babbage", "conway"}
    assert SAMPLE_META["rows_by_major"] == SUMMARY["oracle_sample"]["rows_by_major"]
    assert SAMPLE_META["policy"] == ph.SAMPLE_POLICY
    digest = ph.sample_digest(SAMPLE)
    assert digest == SUMMARY["oracle_sample"]["sha256"] == SUMMARY["vibe_sample"]["sha256"]
    assert SUMMARY["vibe_sample"]["rows"] == len(SAMPLE)
    # Mutation: one wrong TxId changes the digest.
    bad = [dict(SAMPLE[0], txid="00" * 32), *SAMPLE[1:]]
    assert ph.sample_digest(bad) != digest


@pytest.mark.oracle  # the preview ImmutableDB is outside the repository (m7.0.15)
@needs_preview_db
def test_preview_history_oracle_sample_rebuilt_from_the_db() -> None:
    """With the DB: each sample row's bytes, and vibe's whole-transaction decoders on them."""
    from vibe.cardano.ledger.eras.alonzo.tx import decode_alonzo_era_tx
    from vibe.cardano.ledger.eras.babbage.tx import decode_babbage_era_tx
    from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx
    from vibe.tools.oracle import preview_history as ph

    decoders = {
        "alonzo": ("Alonzo", decode_alonzo_era_tx),
        "babbage": ("Babbage", decode_babbage_era_tx),
        "conway": ("Conway", decode_conway_tx),
    }
    n = 0
    for row, tx in ph.sample_bytes(Path(str(PREVIEW_IMMUTABLE)), SAMPLE):
        assert ph.tx_digest(tx) == row["tx"], row["id"]
        era, dec = decoders[row["era"]]
        t = decode_full(ERA_PROT_VER_LOW[era], "Tx", dec, tx)
        assert t.tx_id().hex() == row["txid"], row["id"]
        assert ph.reencode_mark(t.to_cbor(), tx) == row["reencode"], row["id"]
        n += 1
    assert n == len(SAMPLE)


def test_preview_history_every_txid_is_haskells() -> None:
    """Haskell's TxIds over the whole history equal vibe's ``txids_sha256``, per era."""
    if "oracle_full" not in SUMMARY:  # pending evidence (m7.0.15): runs once it is frozen
        raise PendingEvidence(
            "VNODE-534: block_txids oracle op not built (Haskell's TxId for every one of the "
            "history's transactions; the frozen sample covers the oracle_sample rows)"
        )
    oracle_full = SUMMARY["oracle_full"]
    for era, d in SUMMARY["vibe"]["eras"].items():
        assert oracle_full["eras"][era]["txids_sha256"] == d["txids_sha256"]


@pytest.mark.devnet
@pytest.mark.timeout(1800)  # a walk of the history takes minutes
@needs_preview_db
def test_full_preview_history() -> None:
    """Every preview block, checked by a fresh walk, equals the frozen walk.

    The walk (:mod:`vibe.tools.oracle.preview_history`) checks per block the primary and
    secondary index entries, the CRC, the strict decode with every era's part decoders,
    the header slice, size and hash against the index, the slot, ``verifyBlockIntegrity``
    and the byte-identical re-encoding, and per transaction its TxId, part slices and
    re-encoding. Its digests then equal the frozen ones, which equal db-analyser's
    (:func:`test_preview_history_summary_is_db_analysers`).
    """
    from vibe.tools.oracle import preview_history as ph

    result, rows = ph.walk(Path(str(PREVIEW_IMMUTABLE)), jobs=os.cpu_count() or 1, sample=True)
    vibe = result["vibe"]
    # Only the two deep-metadata blocks are refused (``test_preview_history_gate_holds``).
    assert vibe["total"]["decode_failures"] == len(DEEP_METADATA_BLOCKS), vibe["eras"]
    assert vibe == SUMMARY["vibe"]
    assert ph.sample_digest(rows) == SUMMARY["vibe_sample"]["sha256"]
    assert ph.sample_by_major(rows) == SUMMARY["vibe_sample"]["rows_by_major"]


# --- the walker's branches, on a Haskell-written chunk and its mutants ----------------


def _mini_db(
    tmp_path: Path,
    edit_blocks=None,  # type: ignore[no-untyped-def]
    edit_entries=None,  # type: ignore[no-untyped-def]
    edit_primary=None,  # type: ignore[no-untyped-def]
    chunk: int = 30380,
) -> Path:
    """A copy of fixture chunk ``chunk`` with its blocks or index entries edited.

    The chunk file and its secondary index are rebuilt from the (edited) blocks: each
    entry gets its block's offset, CRC-32 and header hash, as the ImmutableDB writes
    them (``appendBlock``, ImmutableDB/Impl.hs); ``edit_entries`` then changes them.
    """
    import zlib
    from dataclasses import replace

    from vibe.cardano.storage.immutable_db import secondary

    data = (IMMUTABLE / f"{chunk:05d}.chunk").read_bytes()
    sec = (IMMUTABLE / f"{chunk:05d}.secondary").read_bytes()
    pri = (IMMUTABLE / f"{chunk:05d}.primary").read_bytes()
    entries = [secondary.get_entry(sec, i, False) for i in range(0, len(sec), 56)]
    ends = [e.block_offset for e in entries[1:]] + [len(data)]
    blocks = [data[e.block_offset : end] for e, end in zip(entries, ends, strict=True)]
    if edit_blocks:
        blocks = edit_blocks(blocks, entries)
    out, off = [], 0
    for e, b in zip(entries, blocks, strict=True):
        h = b[e.header_offset : e.header_offset + e.header_size]
        digest = hashlib.blake2b(h, digest_size=32).digest()
        out.append(replace(e, block_offset=off, checksum=zlib.crc32(b), header_hash=digest))
        off += len(b)
    if edit_entries:
        out = edit_entries(out)
    imm = tmp_path / "immutable"
    imm.mkdir()
    (imm / f"{chunk:05d}.chunk").write_bytes(b"".join(blocks))
    (imm / f"{chunk:05d}.secondary").write_bytes(b"".join(secondary.put_entry(e) for e in out))
    (imm / f"{chunk:05d}.primary").write_bytes(edit_primary(pri) if edit_primary else pri)
    return imm


def _walk(imm: Path, chunk: int = 30380):  # type: ignore[no-untyped-def]
    from vibe.tools.oracle.preview_history import walk_chunk

    return walk_chunk(imm, chunk, SLOTS_PER_KES_PERIOD, GENESIS["securityParam"], "all")


def _first_with_txs(blocks: list[bytes]) -> int:
    from vibe.tools.oracle.preview_history import block_txs

    return next(i for i, b in enumerate(blocks) if block_txs(b))


def test_walker_on_a_haskell_chunk(tmp_path: Path) -> None:
    """The unedited chunk: every check passes, and the TxIds are the 1.12b oracle's."""
    from vibe.tools.oracle.conway_block_vectors import OUT as CONWAY_ROWS

    res = _walk(_mini_db(tmp_path))
    n = len(res.rows)
    assert n > 100 and res.failures == []
    assert res.checks["primary-index"] == 1
    for name in PER_BLOCK_CHECKS:
        assert res.checks[name] == n, name
    rows = [json.loads(x) for x in CONWAY_ROWS.read_text().splitlines()]
    oracle = [t for r in rows if r["id"].startswith("chain/30380/") for t in r["txids"]]
    assert [t for r in res.rows for t in r.txids] == oracle
    assert [s["txid"] for s in res.sample] == oracle
    assert all(s["reencode"] is True for s in res.sample)


def _kinds(res) -> set[str]:  # type: ignore[no-untyped-def]
    return {f["kind"] for f in res.failures}


def test_walker_catches_index_mutations(tmp_path: Path) -> None:
    from dataclasses import replace

    def hash0(es):  # type: ignore[no-untyped-def]
        return [replace(es[0], header_hash=bytes(32)), *es[1:]]

    def crc0(es):  # type: ignore[no-untyped-def]
        return [replace(es[0], checksum=es[0].checksum ^ 1), *es[1:]]

    def size0(es):  # type: ignore[no-untyped-def]
        return [replace(es[0], header_size=es[0].header_size - 1), *es[1:]]

    def shift(pri: bytes) -> bytes:  # one filled slot moves to the next slot
        from vibe.cardano.storage.immutable_db import primary

        idx = primary.decode(30380, pri)
        offs = list(idx.offsets)
        i = next(j for j in range(1, len(offs)) if offs[j] != offs[j - 1])
        offs[i] = offs[i - 1]  # slot i-1 empties, slot i takes its entry
        return primary.encode(primary.PrimaryIndex(30380, type(idx.offsets)("I", offs)))

    for k, (sub, kw) in enumerate(
        [
            ("hash", {"edit_entries": hash0}),
            ("crc", {"edit_entries": crc0}),
            ("size", {"edit_entries": size0}),
            ("primary", {"edit_primary": shift}),
        ]
    ):
        d = tmp_path / sub
        d.mkdir()
        res = _walk(_mini_db(d, **kw))
        want = "header" if k in (0, 2) else "index"
        assert want in _kinds(res), (sub, res.failures)


def test_walker_catches_a_bad_signature(tmp_path: Path) -> None:
    """The last byte of a header's KES signature flipped (index rebuilt): integrity fails."""

    def flip(blocks, es):  # type: ignore[no-untyped-def]
        e = es[1]
        b = bytearray(blocks[1])
        b[e.header_offset + e.header_size - 1] ^= 1
        return [blocks[0], bytes(b), *blocks[2:]]

    res = _walk(_mini_db(tmp_path, edit_blocks=flip))
    assert [f["kind"] for f in res.failures] == ["integrity"]


def test_walker_classifies_a_conway_tx_part_failure(tmp_path: Path) -> None:
    """A tx body that is not a map: the strict decode fails and the raw-slice decode
    does not, so the failure is a Conway tx part's (this module's).
    """
    from vibe.tools.oracle.conway_block_vectors import _list_of, mutate

    def bad_body(blocks, _es):  # type: ignore[no-untyped-def]
        i = _first_with_txs(blocks)
        blocks = list(blocks)
        blocks[i] = mutate(blocks[i], 0, 0, lambda _b: _list_of([]))
        return blocks

    res = _walk(_mini_db(tmp_path, edit_blocks=bad_body))
    assert [f["kind"] for f in res.failures] == ["tx-part-Conway"]
    assert res.failures[0]["era"] == "Conway"


def test_walker_catches_wrong_answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutations of vibe's side: a wrong TxId, integrity verdict or re-encoding is caught."""
    from vibe.cardano.consensus.shelley import integrity
    from vibe.cardano.ledger.eras.conway.tx import ConwayTx
    from vibe.cardano.serialization import cardano_block as cb

    imm = _mini_db(tmp_path)
    for target, name, value, kind in (
        (ConwayTx, "tx_id", lambda _self: bytes(32), "tx"),
        (integrity, "verify_block_integrity", lambda *_a: False, "integrity"),
        (cb, "encode_disk_block", lambda _b: b"", "reencode"),
    ):
        with monkeypatch.context() as m:
            m.setattr(target, name, value)
            assert kind in _kinds(_walk(imm)), kind


def test_walker_catches_wrong_tx_parts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutations of the per-transaction check: a typed part whose original bytes are not
    its slice, or a re-encoding that is not ``[body, wits, flag, aux / null]`` over the
    slices, is a ``tx`` failure (each one alone; the TxId stays right).
    """
    from vibe.cardano import core_types
    from vibe.cardano.ledger.eras.conway.tx import ConwayTx

    imm = _mini_db(tmp_path)
    real = core_types.original_cbor
    for target, name, value in (
        (core_types, "original_cbor", lambda x: b"\x00" + real(x)),
        (ConwayTx, "to_cbor", lambda _self: b""),
    ):
        with monkeypatch.context() as m:
            m.setattr(target, name, value)
            assert "tx" in _kinds(_walk(imm)), name


def test_walker_catches_a_wrong_slot(tmp_path: Path) -> None:
    """An index entry whose slot is not the header's is a ``header`` failure."""
    from dataclasses import replace

    from vibe.cardano.storage.immutable_db.secondary import Block

    def slot1(es):  # type: ignore[no-untyped-def]
        e = es[1]
        return [es[0], replace(e, block_or_ebb=Block(e.block_or_ebb.slot + 1)), *es[2:]]

    res = _walk(_mini_db(tmp_path, edit_entries=slot1))
    assert any(f["kind"] == "header" and f["error"].startswith("slot") for f in res.failures)


def test_walker_catches_a_broken_link(tmp_path: Path) -> None:
    """``hbPrev`` chains the blocks: a header whose prev hash is not its predecessor's
    breaks two links (its own, and its successor's, whose prev is the old header hash).
    """
    from vibe.tools.oracle import preview_history as ph

    def prev(blocks, es):  # type: ignore[no-untyped-def]
        b = bytearray(blocks[2])
        at = bytes(b).index(es[1].header_hash, es[2].header_offset)
        b[at] ^= 1
        return [*blocks[:2], bytes(b), *blocks[3:]]

    walks = []
    for sub, kw in (("clean", {}), ("prev", {"edit_blocks": prev})):
        (tmp_path / sub).mkdir()
        walks.append(ph.walk(_mini_db(tmp_path / sub, **kw))[0]["vibe"])
    clean, bad = walks
    # The copy starts mid-chain: its first block's predecessor is not in it.
    assert clean["checks"]["link-break"] == 1 and len(clean["link_breaks"]) == 1
    assert bad["checks"]["link-break"] == 3 and len(bad["link_breaks"]) == 3
    assert bad["checks"]["link"] == clean["checks"]["link"] - 2
