"""The full preview history against Haskell: plan module m7.1.12's C2 gate (VNODE-534).

Walks a preview ImmutableDB written by a Haskell node, chunk by chunk, and checks
every block with vibe's strict codecs against what Haskell wrote and what Haskell's
tools say about it. Closes the gate of LTX-16 and SER-15 (rework plan §4.4).

Per chunk (``<n>.chunk``, ``<n>.primary``, ``<n>.secondary``), with vibe's ImmutableDB
index code (:mod:`vibe.cardano.storage.immutable_db`, M7.2.1):

* the primary index's filled slots are the secondary index's entries, in order, at
  the relative slot of each entry's slot (``Primary.filledSlots``, ``offsetOfSlot``;
  ``chunkSlotForRegularBlock``, ImmutableDB/Chunks/Layout.hs:192-204);
* each entry's block (``Secondary.Entry``, Impl/Index/Secondary.hs:60-104; the block
  size from the next entry's offset, ``readAllEntries`` :232-315) has the entry's
  CRC-32 (``checksum``, what ``validate-all-blocks`` checks);
* the block decodes with the strict disk codec: the hard-fork ``decodeDisk`` of
  ``CardanoBlock`` (ouroboros-consensus-cardano SerialiseDisk.hs:52-58, Node.hs:181-207)
  running the era's ``DecCBOR (Annotator (Block h era))`` at ``eraProtVerLow``
  (:func:`vibe.cardano.serialization.cardano_block.decode_disk_block_strict`,
  :func:`vibe.cardano.ledger.eras.block.decode_block` with every era's registered
  transaction part decoders);
* the header's slice, offset and size are the entry's and ``getHfcBinaryBlockInfo``'s
  (Node.hs:224-248, Shelley/Ledger/Block.hs:329-338), its hash (``headerHash``,
  Praos Header.hs:171-175, TPraos ``bhHash`` BHeader.hs:282-284) is the entry's, its
  slot is the entry's, and its ``hbPrev`` is the previous block's hash;
* ``verifyBlockIntegrity`` holds (Shelley/Ledger/Integrity.hs:15-22: the KES
  signature, Protocol/Praos.hs:80-96 for Babbage and Conway, Protocol/TPraos.hs:79-98
  for Alonzo, then ``blockMatchesHeader``: the body hash and size);
* the block re-encodes (``encodeDiskHfcBlock``, Node.hs:159-180, over the memoized
  header and the body's segments) to the bytes Haskell wrote;
* every transaction: its TxId is Blake2b-256 of the body's original slice (``txIdTx``,
  cardano-ledger-core Core.hs:671-675) and the typed transaction's; each typed part's
  original bytes are its slice, and the typed transaction's ``toCBORForMempoolSubmission``
  is ``[body, wits, flag, aux / null]`` over the slices (``alonzoSegwitTx``,
  Alonzo/BlockBody/Internal.hs:294-309); its size is ``sizeTxF`` (``sizeAlonzoTxF``,
  Alonzo/Tx.hs:377-385) and its output count ``length (outputsTxBodyL)``;
* every output of a pre-Conway transaction (M7.1.15, VNODE-561): each item of the
  body's key 1 and its key 16 (Babbage's collateral return) is the decoded output's
  original bytes, and decodes on its own with the era's output decoder at the era's
  ``eraProtVerLow`` to an equal output with those original bytes (Alonzo's
  ``AlonzoTxOut``, eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxOut.hs ``DecCBOR
  (AlonzoTxOut era)``; Babbage's ``decodeBabbageTxOut``, Babbage/TxOut.hs:555-616). Its
  datum hash, inline datum and reference script are the ones its bytes spell
  (:func:`tx_out_shape`). Haskell keeps each output's bytes (``Sized``/``MemoBytes``),
  so the outputs' bytes are a slice of the body Haskell hashed for the TxId.

Haskell's side is ``db-analyser`` 11.2.4 (ouroboros-consensus 88ae3dbc
``Cardano/Tools/DBAnalyser/Analysis.hs``: ``--show-slot-block-no`` :321-333,
``--count-tx-outputs`` :335-356, ``--show-block-header-size`` :358-385,
``--show-block-txs-size`` :387-407; the trace lines :247-300, the dispatch :116-119; ``HasAnalysis`` for the
Shelley-based blocks ``Block/Shelley.hs``:52-61) over the same chunks, and the pinned
ledger oracle for TxIds (op ``decode`` kind ``tx``). Both sides reduce to the same
normal form, so their digests compare:

* listing: ``blockNo\\tslot\\theaderHash\\n`` per block;
* tuples: ``blockNo\\tslot\\ttxs\\ttxBytes\\toutputs\\theaderSize\\tblockSize\\n`` per
  block (``txBytes`` the sum of ``sizeTxF``);
* TxIds: ``txId\\n`` per transaction, in chain order.

Pre-Conway eras also get a ``txouts`` row (vibe only; db-analyser prints no outputs):
the counts of outputs, collateral returns, array and map forms, datum hashes, inline
datums and reference scripts, the outputs' bytes, and the SHA-256 of every output's
original bytes concatenated in chain order (each transaction's key-1 items, then its
key 16).

Each is a SHA-256 per era (by disk tag; db-analyser prints no era, so its rows are
split at the first slot of each era as the walk found it) and over the whole chain.

The same rows are also split by the major of the protocol version each header
announces (``hbProtVer`` of the Praos ``HeaderBody``,
vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs;
``bprotver`` of the TPraos ``BHBody``; ``pvMajor`` of ``ProtVer``, BaseTypes.hs:212): preview went through the van Rossem hard fork (protocol version 11)
inside Conway in May 2026, and the majors interleave for about twenty epochs around
it (a node announces its own software's version), so the split is per block, not per
slot. db-analyser prints no protocol version either; its rows are bucketed with the
walk's ``blockNo`` to major map, so a block the walk did not decode lands in no major
and every digest of that split differs. The whole-chain digests do not depend on
either split.

Usage::

    python -m vibe.tools.oracle.preview_history --immutable DIR --haskell DIR [--jobs N]
        [--oracle-sample] [--check]
    python -m vibe.tools.oracle.preview_history --immutable DIR --pre-conway [--jobs N] [--check]

``--pre-conway`` (M7.1.15's gate, VNODE-561) walks only the blocks of the pre-Conway
disk tags (the chunks up to the first one that starts in Conway) and compares their
era rows, the ``txout`` check count, their blocks per header protocol-version major
and the DB's era-change chunks with the frozen summary; without ``--check`` it writes
the era rows and the ``txout`` count into it. The per-major split is held to the frozen
full walk's (whose per-major rows equal db-analyser's rows bucketed by the walk's own
majors: db-analyser prints no protocol version), so a major with no pre-Conway block
there, such as 11 and 12 of the PV 11 preview tail, has none in the walk either.

``--haskell`` names the db-analyser outputs (``show-slot-block-no.txt``,
``count-tx-outputs.txt``, ``show-block-header-size.txt``, ``show-block-txs-size.txt``,
``image_id.txt``). Without ``--check`` it writes :data:`SUMMARY` (and with
``--oracle-sample`` the oracle sample :data:`SAMPLE` and :data:`SAMPLE_META`); with
``--check`` it compares a fresh run with them.
"""

from __future__ import annotations

import argparse
import array
import functools
import hashlib
import json
import re
import sys
import time
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[6]
OUT_DIR = REPO / "tests/conformance/vectors/serialization/preview-history"
SUMMARY = OUT_DIR / "summary.json"
SAMPLE = OUT_DIR / "oracle_sample.jsonl"
SAMPLE_META = OUT_DIR / "oracle_sample.meta.json"
SUMMARY_META = OUT_DIR / "summary.meta.json"
GENESIS = REPO / "infra/preview-deploy/haskell-preview/config/shelley-genesis.json"

PROVENANCE = (
    "a preview ImmutableDB, chunks 00000-30474: written by a 10.x Haskell node up to slot "
    "89,771,093 and by a cardano-node 11.2.4 after it; ImmutableDB tip slot 131,648,911 hash "
    "c7a517e1d4c573e30473b619975c47a36e3bd8975bf4741cf4bf1672ced970b7, block 4,998,032"
)

#: The Shelley-based disk tags (``encodeDiskHfcBlock``, Node.hs:159-180: era index + 1).
ERA_OF_TAG = {2: "Shelley", 3: "Allegra", 4: "Mary", 5: "Alonzo", 6: "Babbage", 7: "Conway"}
ORACLE_ERA = {"Alonzo": "alonzo", "Babbage": "babbage", "Conway": "conway"}

#: Who owns a disagreement found here (the module brief's verdict table).
OWNER = {
    "decode-block": "M7.1.12 (block body) / M7.1.5, M7.1.5b (header)",
    "tx-part-Conway": "M7.1.12 (Conway tx parts, this module)",
    "tx-part-pre-Conway": "M7.1.15 (pre-Conway tx parts)",
    "header": "M7.1.5 / M7.1.5b",
    "integrity": "M7.3.8",
    "index": "M7.2.1 (ImmutableDB index)",
    "reencode": "M7.1.12",
    "tx": "M7.1.12 (Conway) / M7.1.15 (pre-Conway)",
}

FAILURES_KEPT = 20

#: The pre-Conway disk tags (Shelley to Babbage): M7.1.15's eras (preview has 5 and 6).
PRE_CONWAY_TAGS = frozenset({2, 3, 4, 5, 6})
CONWAY_TAG = 7
OWNER["txout"] = "M7.1.15 (pre-Conway TxOut)"

#: The counters of a ``txouts`` row, in their order in the summary.
TXOUT_COUNTS = (
    "outputs",
    "collateral_returns",
    "array_form",
    "map_form",
    "datum_hashes",
    "inline_datums",
    "ref_scripts",
    "bytes",
)


# ---------------------------------------------------------------------------
# One chunk
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class BlockRow:
    """What the walk keeps of one block (the digests' normal form plus the linkage)."""

    tag: int
    block_no: int
    slot: int
    hash: str
    prev: str | None
    txs: int
    tx_bytes: int
    outputs: int
    header_size: int
    block_size: int
    txids: list[str] = field(default_factory=list)
    #: The major of the header's protocol version (``pvMajor`` of ``hbProtVer``).
    major: int = -1


@dataclass(slots=True)
class ChunkResult:
    chunk: int
    rows: list[BlockRow]
    failures: list[dict[str, Any]]
    checks: dict[str, int]
    seconds: dict[int, float]
    nbytes: dict[int, int]
    sample: list[dict[str, Any]]
    decode_seconds: dict[int, float] = field(default_factory=dict)
    #: Per pre-Conway tag: the :data:`TXOUT_COUNTS` and the outputs' bytes, in order.
    txouts: dict[int, tuple[dict[str, int], bytearray]] = field(default_factory=dict)
    #: The per-block checks (and ``tx``, ``txout``) again, per header protocol major.
    major_checks: dict[int, dict[str, int]] = field(default_factory=dict)


_setup_done = False


def _setup() -> None:
    """Install the strict block decoders (every era's part decoders register at import)."""
    global _setup_done
    if _setup_done:
        return
    from vibe.cardano.ledger.eras import block as lb

    lb.register_block_decoders()
    _setup_done = True


def _typed_txs(era: str, body: Any) -> tuple[Any, ...]:
    """``abbTxs`` of an Alonzo-family body decoded with the era's part decoders."""
    if era == "Conway":
        from vibe.cardano.ledger.eras.conway.block_body import conway_block_txs

        return conway_block_txs(body)
    from vibe.cardano.ledger.eras.alonzo.tx import AlonzoTx

    return body.typed_txs(lambda b, w, v, a: AlonzoTx(era, b, w, v, a))


def _outputs(era: str, tx: Any) -> int:
    """``length (tx ^. bodyTxL . outputsTxBodyL)`` (Block/Shelley.hs:52-56)."""
    if era == "Conway":
        return len(tx.body.raw.outputs)
    return len(tx.body.tx_body.outputs or ())


def tx_out_shape(raw: bytes) -> tuple[bool, bool, bool, bool]:
    """``(map form, datum hash, inline datum, reference script)`` as an output's bytes spell them.

    Bytes only, no vibe decoder: the array form is ``[address, value, ? datum hash]``
    (``AlonzoTxOut``; Babbage's legacy form), the map form has key 2 ``[0, hash]`` or
    ``[1, tag24 data]`` (``DecCBOR (Datum era)``, Babbage/TxOut.hs:555-616) and key 3
    the reference script.
    """
    from vibe.cardano.testing.tx_walk import _items, _pairs, _uint

    if raw[0] >> 5 == 4:
        return False, len(_items(raw, 0)[0]) == 3, False, False
    dh = inline = ref = False
    for k, v in _pairs(raw, 0):
        key = _uint(raw, k)
        if key == 2:
            # ``[0, hash]`` or ``[1, data]``: a one-byte list head, then the summand.
            dh, inline = raw[v + 1] == 0, raw[v + 1] == 1
        elif key == 3:
            ref = True
    return True, dh, inline, ref


def body_tx_out_slices(body: bytes) -> tuple[list[bytes], bytes | None]:
    """A body's outputs (the items of key 1) and its collateral return (key 16), as slices."""
    from vibe.cardano.testing.tx_walk import _items, _pairs, _skip, _uint

    outs: list[bytes] = []
    ret = None
    for k, v in _pairs(body, 0):
        key = _uint(body, k)
        if key == 1:
            outs = [body[i : _skip(body, i)] for i in _items(body, v)[0]]
        elif key == 16:
            ret = body[v : _skip(body, v)]
    return outs, ret


def check_tx_outs(era: str, tx: Any, counts: dict[str, int], out_bytes: bytearray) -> list[str]:
    """Check every output of a pre-Conway transaction; returns what differs (empty: none).

    Each output (key 1's items, then the collateral return) is the decoded output's
    original bytes; decoded on its own at the era's ``eraProtVerLow``
    (:func:`vibe.cardano.ledger.eras.conway.tx_out.decode_tx_out_bytes`) it is an equal
    output with the same original bytes; its datum hash, inline datum and reference
    script are the ones :func:`tx_out_shape` reads from the bytes. Adds to ``counts``
    and appends each output's bytes to ``out_bytes``.
    """
    from vibe.cardano.core_types import original_cbor
    from vibe.cardano.ledger.eras import block as lb
    from vibe.cardano.ledger.eras.conway.tx_out import decode_tx_out_bytes

    version = int(lb.era_version(era))
    tb = tx.body.tx_body
    outs, ret = body_tx_out_slices(tx.body.original_bytes())
    decoded = list(tb.outputs or ())
    slices = list(outs)
    returned = getattr(tb, "collateral_return", None)
    if ret is not None or returned is not None:
        slices.append(ret)
        decoded.append(returned)
    bad: list[str] = []
    if len(outs) != len(tb.outputs or ()) or len(slices) != len(decoded):
        return [f"{len(slices)} output slices, {len(decoded)} decoded outputs"]
    for j, (raw, out) in enumerate(zip(slices, decoded, strict=True)):
        what = "collateral return" if j >= len(outs) else f"output {j}"
        if raw is None or out is None:
            bad.append(f"{what}: only one of the slice and the decoded output")
            continue
        alone = decode_tx_out_bytes(raw, version)
        shape = tx_out_shape(raw)
        typed = (out.datum_hash is not None, out.datum is not None, out.script is not None)
        if original_cbor(out) != raw or original_cbor(alone) != raw or alone != out:
            bad.append(f"{what}: original bytes or standalone decode differ")
        elif typed != shape[1:]:
            bad.append(f"{what}: datum hash, inline datum, script {typed} != bytes {shape[1:]}")
        counts["collateral_returns" if j >= len(outs) else "outputs"] += 1
        counts["map_form" if shape[0] else "array_form"] += 1
        counts["datum_hashes"] += shape[1]
        counts["inline_datums"] += shape[2]
        counts["ref_scripts"] += shape[3]
        counts["bytes"] += len(raw)
        out_bytes += raw
    return bad


def _raw_parts_decode(raw: bytes, era: str) -> Any:
    """The block with its transaction parts kept as raw slices: tells a part failure apart."""
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.ledger.eras import block as lb

    def dec(d: Any) -> Any:
        d.decode_list_len()
        d.decode_word()
        return lb.decode_block(d, era)

    return decode_full(lb.era_version(era), "CardanoBlock", dec, raw)


def walk_chunk(
    immutable: Path,
    chunk: int,
    slots_per_kes_period: int,
    security_param: int,
    sample_policy: str = "none",
    tags: frozenset[int] | None = None,
) -> ChunkResult:
    """Check every block of one chunk; see the module docstring for the checks.

    ``sample_policy`` is ``"first"`` (keep the transactions of the first non-empty
    block for the oracle sample), ``"all"`` (every transaction) or ``"none"``. With
    ``tags``, the blocks of any other disk tag are skipped (not checked, no row).
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import serialize_encoding
    from vibe.cardano.consensus.shelley.block import mk_shelley_block, p_header_hash
    from vibe.cardano.consensus.shelley.integrity import verify_block_integrity
    from vibe.cardano.core_types import original_cbor
    from vibe.cardano.ledger.eras import block as lb
    from vibe.cardano.serialization import cardano_block as cb
    from vibe.cardano.storage.immutable_db import chunks, primary, secondary

    _setup()
    data = (immutable / f"{chunk:05d}.chunk").read_bytes()
    sec = (immutable / f"{chunk:05d}.secondary").read_bytes()
    pri = (immutable / f"{chunk:05d}.primary").read_bytes()
    info = chunks.cardano_chunk_info(security_param)
    entries = secondary.read_all_entries_in(sec, 0, chunk, lambda _e: False, len(data), False)
    checks: dict[str, int] = {}
    failures: list[dict[str, Any]] = []
    rows: list[BlockRow] = []
    seconds: dict[int, float] = {}
    nbytes: dict[int, int] = {}
    sample: list[dict[str, Any]] = []
    decode_seconds: dict[int, float] = {}
    txouts: dict[int, tuple[dict[str, int], bytearray]] = {}
    major_checks: dict[int, dict[str, int]] = {}
    # The current block's passed checks, credited to its header's major once it decodes.
    passed: list[str] = []
    major: int | None = None

    def ok(name: str, n: int = 1) -> None:
        checks[name] = checks.get(name, 0) + n
        passed.extend([name] * n)

    def fail(kind: str, at: int, what: str, era: str = "?") -> None:
        failures.append(
            {
                "chunk": chunk,
                "offset": at,
                "era": era,
                "kind": kind,
                "error": what[:300],
                "major": major,
            }
        )

    # The primary index: the filled slots are the entries, at their slots.
    index = primary.decode(chunk, pri)
    filled = primary.filled_slots(info, index)
    want = [
        chunks.chunk_slot_for_regular_block(info, w.without_block_size.block_or_ebb.slot)
        for w in entries
    ]
    if [r.index for r in filled] == [c.chunk_relative.index for c in want] and [
        primary.offset_of_slot(index, r) for r in filled
    ] == [i * secondary.ENTRY_SIZE for i in range(len(entries))]:
        ok("primary-index")
    else:
        fail("index", 0, "primary filled slots differ from the secondary entries")

    sampled_first = False
    # The Conway header majors whose first non-empty block this chunk has sampled.
    sampled_majors: set[int] = set()
    for w in entries:
        e = w.without_block_size
        raw = data[e.block_offset : e.block_offset + w.block_size]
        at = e.block_offset
        tag = raw[1] if len(raw) > 1 else -1
        if tags is not None and tag not in tags:
            continue
        era = ERA_OF_TAG.get(tag, f"tag{tag}")
        passed.clear()
        major = None
        t0 = time.perf_counter()
        if zlib.crc32(raw) == e.checksum:
            ok("crc")
        else:
            fail("index", at, "CRC-32 differs from the secondary entry", era)
        try:
            td = time.perf_counter()
            env, blk = decode_full(Version(0), "CardanoBlock", cb.decode_disk_block_strict, raw)
            decode_seconds[tag] = decode_seconds.get(tag, 0.0) + time.perf_counter() - td
            ok("decode")
        except Exception as exc:  # noqa: BLE001 - every failure is recorded, then classified
            try:
                _raw_parts_decode(raw, era)
                kind = "tx-part-Conway" if era == "Conway" else "tx-part-pre-Conway"
            except Exception:  # noqa: BLE001
                kind = "decode-block"
            fail(kind, at, f"{type(exc).__name__}: {exc}", era)
            continue
        hdr = blk.block_header
        hb = hdr.body
        major = int(hb.prot_ver.major)
        hraw = hdr.memo.original_bytes
        ho, hs = e.header_offset, e.header_size
        if raw[ho : ho + hs] == hraw and cb.binary_block_info(env) == (ho, hs):
            ok("header-slice")
        else:
            fail("header", at, f"header slice {ho},{hs} differs", era)
        hh = p_header_hash(hdr)
        if hh == e.header_hash == hashlib.blake2b(hraw, digest_size=32).digest():
            ok("header-hash")
        else:
            fail("header", at, f"header hash {hh.hex()} != index {e.header_hash.hex()}", era)
        if hb.slot_no == e.block_or_ebb.slot:
            ok("slot")
        else:
            fail("header", at, f"slot {hb.slot_no} != index {e.block_or_ebb.slot}", era)
        sblk = mk_shelley_block(blk)
        if verify_block_integrity(slots_per_kes_period, sblk):
            ok("integrity")
        else:
            fail("integrity", at, "verifyBlockIntegrity is False", era)
        body = blk.block_body
        re_enc = serialize_encoding(
            lb.era_version(era), lambda enc, b=blk: lb.encode_block(enc, b)
        )
        if bytes([0x82, tag]) + re_enc == raw and cb.encode_disk_block(env) == raw:
            ok("reencode")
        else:
            fail("reencode", at, "the re-encoded block differs from the written bytes", era)
        txids: list[str] = []
        tx_bytes = outputs = 0
        # The PV strata: in a sampled chunk, the first non-empty Conway block of each
        # header major, as well as the chunk's first non-empty block.
        take = sample_policy == "all" or (
            sample_policy == "first"
            and (not sampled_first or (tag == CONWAY_TAG and major not in sampled_majors))
        )
        try:
            txs = _typed_txs(era, body)
            flat = body.txs()
            for i, (tx, seg) in enumerate(zip(txs, flat, strict=True)):
                tid = bytes(tx.tx_id())
                slices = (seg.body, seg.wits, seg.aux_data)
                parts = (
                    tx.body.original_bytes(),
                    original_cbor(tx.wits),
                    None if tx.aux_data is None else original_cbor(tx.aux_data),
                )
                full = (
                    b"\x84"
                    + seg.body
                    + seg.wits
                    + (b"\xf5" if seg.is_valid else b"\xf4")
                    + (b"\xf6" if seg.aux_data is None else seg.aux_data)
                )
                good = (
                    tid == hashlib.blake2b(seg.body, digest_size=32).digest()
                    and parts == slices
                    and tx.to_cbor() == full
                    and tx.is_valid == seg.is_valid
                )
                if good:
                    ok("tx")
                else:
                    fail("tx", at, f"tx {i}: TxId, part slice or re-encoding differs", era)
                txids.append(tid.hex())
                tx_bytes += tx.size()
                outputs += _outputs(era, tx)
                if tag in PRE_CONWAY_TAGS:
                    counts, out_bytes = txouts.setdefault(
                        tag, (dict.fromkeys(TXOUT_COUNTS, 0), bytearray())
                    )
                    n0 = counts["outputs"] + counts["collateral_returns"]
                    for what in check_tx_outs(era, tx, counts, out_bytes):
                        fail("txout", at, f"tx {i}: {what}", era)
                    n1 = counts["outputs"] + counts["collateral_returns"]
                    ok("txout", n1 - n0)
                if take:
                    sample.append(
                        {
                            "id": f"{chunk:05d}/{len(rows)}/{i}",
                            "era": ORACLE_ERA[era],
                            "tx": tx_digest(full),
                            "txid": tid.hex(),
                            "reencode": reencode_mark(tx.to_cbor(), full),
                            "major": major,
                        }
                    )
            if txs and take:
                sampled_first = True
                if tag == CONWAY_TAG:
                    sampled_majors.add(major)
        except Exception as exc:  # noqa: BLE001
            kind = "tx-part-Conway" if era == "Conway" else "tx-part-pre-Conway"
            fail(kind, at, f"typed txs: {type(exc).__name__}: {exc}", era)
        prev = hb.prev_hash
        mc = major_checks.setdefault(major, {})
        for name in passed:
            mc[name] = mc.get(name, 0) + 1
        seconds[tag] = seconds.get(tag, 0.0) + time.perf_counter() - t0
        nbytes[tag] = nbytes.get(tag, 0) + len(raw)
        rows.append(
            BlockRow(
                tag,
                hb.block_no,
                hb.slot_no,
                hh.hex(),
                None if prev is None else bytes(prev).hex(),
                len(txids),
                tx_bytes,
                outputs,
                hs,
                w.block_size,
                txids,
                major,
            )
        )
    return ChunkResult(
        chunk,
        rows,
        failures,
        checks,
        seconds,
        nbytes,
        sample,
        decode_seconds,
        txouts,
        major_checks,
    )


def _walk_task(
    args: tuple[str, list[int], int, int, dict[int, str], frozenset[int] | None],
) -> list[ChunkResult]:
    imm, chunks_, spkp, k, policy, tags = args
    return [walk_chunk(Path(imm), c, spkp, k, policy.get(c, "none"), tags) for c in chunks_]


# ---------------------------------------------------------------------------
# The whole DB
# ---------------------------------------------------------------------------


def chunk_numbers(immutable: Path) -> list[int]:
    return sorted(int(p.stem) for p in immutable.glob("*.chunk"))


def genesis_params() -> tuple[int, int]:
    """``(slotsPerKESPeriod, securityParam)`` of the preview Shelley genesis."""
    g = json.loads(GENESIS.read_text())
    return g["slotsPerKESPeriod"], g["securityParam"]


def epoch_of_slot(slot: int) -> int:
    """The preview epoch of ``slot``: ``slot / epochLength`` of the Shelley genesis.

    Preview has no Byron epochs (it hard-forks through Alonzo at epoch 0), so every
    epoch has the Shelley genesis length from slot 0.
    """
    return slot // _epoch_length()


@functools.cache
def _epoch_length() -> int:
    return int(json.loads(GENESIS.read_text())["epochLength"])


@dataclass
class _TxOutAcc:
    """An era's ``txouts`` row: the counts, and the SHA-256 of the outputs' bytes in order."""

    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(TXOUT_COUNTS, 0))
    sha: Any = field(default_factory=hashlib.sha256)

    def add(self, counts: dict[str, int], raw: bytes) -> None:
        for k, n in counts.items():
            self.counts[k] += n
        self.sha.update(raw)

    def out(self) -> dict[str, Any]:
        return {**self.counts, "sha256": self.sha.hexdigest()}


@dataclass
class _EraAcc:
    blocks: int = 0
    txs: int = 0
    outputs: int = 0
    tx_bytes: int = 0
    first_slot: int | None = None
    last_slot: int | None = None
    first_block_no: int | None = None
    last_block_no: int | None = None
    last_hash: str | None = None
    first_hash: str | None = None
    listing: Any = field(default_factory=hashlib.sha256)
    tuples: Any = field(default_factory=hashlib.sha256)
    txids: Any = field(default_factory=hashlib.sha256)

    def add(self, block_no: int, slot: int, h: str, row: tuple[int, ...]) -> None:
        self.blocks += 1
        ntx, size, nout, _hs, _bs = row
        self.txs += ntx
        self.outputs += nout
        self.tx_bytes += size
        if self.first_slot is None:
            self.first_slot, self.first_block_no, self.first_hash = slot, block_no, h
        self.last_slot, self.last_block_no, self.last_hash = slot, block_no, h
        self.listing.update(f"{block_no}\t{slot}\t{h}\n".encode())
        self.tuples.update(("\t".join(map(str, (block_no, slot, *row))) + "\n").encode())

    def out(self, with_txids: bool = True, with_first: bool = False) -> dict[str, Any]:
        """The row; ``with_first`` adds the first block's hash and the first and last
        block's epochs (the protocol-version rows; the era rows stay as frozen).
        """
        d: dict[str, Any] = {
            "blocks": self.blocks,
            "txs": self.txs,
            "outputs": self.outputs,
            "tx_bytes": self.tx_bytes,
            "first_slot": self.first_slot,
            "last_slot": self.last_slot,
            "first_block_no": self.first_block_no,
            "last_block_no": self.last_block_no,
            "last_hash": self.last_hash,
            "listing_sha256": self.listing.hexdigest(),
            "tuples_sha256": self.tuples.hexdigest(),
        }
        if with_txids:
            d["txids_sha256"] = self.txids.hexdigest()
        if with_first:
            d["first_hash"] = self.first_hash
            d["first_epoch"] = None if self.first_slot is None else epoch_of_slot(self.first_slot)
            d["last_epoch"] = None if self.last_slot is None else epoch_of_slot(self.last_slot)
        return d


def walk(
    immutable: Path,
    jobs: int = 1,
    batch: int = 25,
    sample: bool = False,
    progress: Callable[[str], None] | None = None,
    tags: frozenset[int] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Walk every chunk; returns the vibe half of the summary and the sample rows.

    Chunks fan out over ``jobs`` processes in batches of ``batch``; the results are
    merged in chunk order, so the digests do not depend on ``jobs``. With ``sample``,
    the oracle sample's transactions are kept (:func:`sample_policy`). With ``tags``
    (disk tags, which never decrease along the chain), only the chunks up to the last
    one that starts with one of them are walked, and only those tags' blocks.

    Every row is also split by the header's protocol-version major
    (``protocol_versions``: the era row's counters and digests, the first block's hash
    and epoch, the blocks per era, the checks and the failures of that major). The
    result's ``majors`` maps each walked ``blockNo`` to its major (:data:`NO_MAJOR` where
    no block was walked), for :func:`haskell_summary`. With ``sample``, the chunks that
    hold the first or the last Conway block of each major are sampled whole
    (:func:`pv_transition_chunks`).
    """
    spkp, k = genesis_params()
    numbers = chunk_numbers(immutable)
    if tags is not None:
        numbers = chunks_up_to_tags(immutable, numbers, tags)
    policy = sample_policy(immutable, numbers) if sample else {}
    tasks = [
        (str(immutable), numbers[i : i + batch], spkp, k, policy, tags)
        for i in range(0, len(numbers), batch)
    ]
    eras: dict[str, _EraAcc] = {}
    txo: dict[str, _TxOutAcc] = {}
    total = _EraAcc()
    checks: dict[str, int] = {}
    failures: dict[str, list[dict[str, Any]]] = {}
    nfail: dict[str, int] = {}
    secs: dict[str, float] = {}
    dsecs: dict[str, float] = {}
    nbytes: dict[str, int] = {}
    rows_out: list[dict[str, Any]] = []
    prev_hash: str | None = None
    prev_block_no: int | None = None
    link_breaks: list[str] = []
    pvs: dict[int, _EraAcc] = {}
    pv_checks: dict[int, dict[str, int]] = {}
    pv_eras: dict[int, dict[str, int]] = {}
    pv_fail: dict[str, int] = {}
    majors = array.array("I")
    #: Per Conway major: the chunks of its first and its last block.
    conway_ends: dict[int, list[int]] = {}
    t0 = time.time()

    def merge(res: ChunkResult) -> None:
        nonlocal prev_hash, prev_block_no
        for name, n in res.checks.items():
            checks[name] = checks.get(name, 0) + n
        for m, mc in res.major_checks.items():
            into = pv_checks.setdefault(m, {})
            for name, n in mc.items():
                into[name] = into.get(name, 0) + n
        for f in res.failures:
            key = "unknown" if f.get("major") is None else str(f["major"])
            pv_fail[key] = pv_fail.get(key, 0) + 1
            nfail[f["era"]] = nfail.get(f["era"], 0) + 1
            kept = failures.setdefault(f["era"], [])
            if len(kept) < FAILURES_KEPT:
                kept.append(f)
        for tag, s in res.seconds.items():
            secs[ERA_OF_TAG[tag]] = secs.get(ERA_OF_TAG[tag], 0.0) + s
        for tag, s in res.decode_seconds.items():
            dsecs[ERA_OF_TAG[tag]] = dsecs.get(ERA_OF_TAG[tag], 0.0) + s
        for tag, n in res.nbytes.items():
            nbytes[ERA_OF_TAG[tag]] = nbytes.get(ERA_OF_TAG[tag], 0) + n
        for tag, (counts, raw) in res.txouts.items():
            txo.setdefault(ERA_OF_TAG[tag], _TxOutAcc()).add(counts, bytes(raw))
        for r in res.rows:
            era = ERA_OF_TAG[r.tag]
            acc = eras.setdefault(era, _EraAcc())
            tup = (r.txs, r.tx_bytes, r.outputs, r.header_size, r.block_size)
            acc.add(r.block_no, r.slot, r.hash, tup)
            total.add(r.block_no, r.slot, r.hash, tup)
            pv = pvs.setdefault(r.major, _EraAcc())
            pv.add(r.block_no, r.slot, r.hash, tup)
            by_era = pv_eras.setdefault(r.major, {})
            by_era[era] = by_era.get(era, 0) + 1
            if r.tag == CONWAY_TAG:
                ends = conway_ends.setdefault(r.major, [res.chunk, res.chunk])
                ends[1] = res.chunk
            if len(majors) <= r.block_no:
                majors.extend([NO_MAJOR] * (r.block_no + 1 - len(majors)))
            majors[r.block_no] = r.major
            for t in r.txids:
                acc.txids.update(f"{t}\n".encode())
                total.txids.update(f"{t}\n".encode())
                pv.txids.update(f"{t}\n".encode())
            # ``hbPrev`` and the block number chain the blocks (Origin before the first).
            if r.prev != prev_hash or (
                prev_block_no is not None and r.block_no != prev_block_no + 1
            ):
                if len(link_breaks) < FAILURES_KEPT:
                    link_breaks.append(f"{res.chunk:05d}: block {r.block_no} prev {r.prev}")
                checks["link-break"] = checks.get("link-break", 0) + 1
                name = "link-break"
            else:
                checks["link"] = checks.get("link", 0) + 1
                name = "link"
            mc = pv_checks.setdefault(r.major, {})
            mc[name] = mc.get(name, 0) + 1
            prev_hash, prev_block_no = r.hash, r.block_no
        rows_out.extend(res.sample)

    if jobs <= 1:
        for task in tasks:
            for res in _walk_task(task):
                merge(res)
    else:
        with ProcessPoolExecutor(jobs) as pool:
            for i, results in enumerate(pool.map(_walk_task, tasks)):
                for res in results:
                    merge(res)
                if progress and i % 40 == 0:
                    progress(f"{results[-1].chunk:05d} {time.time() - t0:.0f}s")
    if sample:
        # The PV strata: every transaction of the chunks where a Conway major starts or ends.
        whole = sorted(
            c for c in pv_transition_chunks(conway_ends) if policy.get(c, "none") != "all"
        )
        rows_out = [r for r in rows_out if int(r["id"].split("/")[0]) not in whole]
        for c in whole:
            rows_out.extend(walk_chunk(immutable, c, spkp, k, "all", tags).sample)
        rows_out.sort(key=lambda r: tuple(int(x) for x in r["id"].split("/")))
    for era in nfail:
        eras.setdefault(era, _EraAcc())
    summary = {
        "eras": {
            era: {
                **acc.out(),
                "decode_failures": nfail.get(era, 0),
                "failures": failures.get(era, []),
                **({"txouts": txo[era].out()} if era in txo else {}),
            }
            for era, acc in eras.items()
        },
        "total": {**total.out(), "decode_failures": sum(nfail.values())},
        "checks": dict(sorted(checks.items())),
        "link_breaks": link_breaks,
        "protocol_versions": {
            str(m): {
                **acc.out(with_first=True),
                "eras": dict(sorted(pv_eras[m].items())),
                "checks": dict(sorted(pv_checks.get(m, {}).items())),
                "decode_failures": pv_fail.get(str(m), 0),
            }
            for m, acc in sorted(pvs.items())
        },
    }
    if "unknown" in pv_fail:
        summary["protocol_versions"]["unknown"] = {"decode_failures": pv_fail["unknown"]}
    timing = {
        "wall_seconds": round(time.time() - t0, 1),
        "jobs": jobs,
        "walk_mb_per_s_per_process": {
            era: round(nbytes[era] / secs[era] / 1e6, 2) for era in secs if secs[era]
        },
        "decode_mb_per_s_per_process": {
            era: round(nbytes[era] / dsecs[era] / 1e6, 2) for era in dsecs if dsecs[era]
        },
        "bytes": nbytes,
    }
    return {"vibe": summary, "timing": timing, "majors": majors}, rows_out


#: ``walk``'s ``majors`` entry for a block number no walked block has.
NO_MAJOR = 0xFFFFFFFF


def pv_transition_chunks(conway_ends: dict[int, list[int]]) -> set[int]:
    """The chunks holding the first or the last Conway block of each header major."""
    return {c for ends in conway_ends.values() for c in ends}


# ---------------------------------------------------------------------------
# The oracle sample
# ---------------------------------------------------------------------------


def _first_tag(immutable: Path, chunk: int) -> int:
    with (immutable / f"{chunk:05d}.chunk").open("rb") as f:
        return f.read(2)[1]


def _last_tag(immutable: Path, chunk: int) -> int:
    from vibe.cardano.storage.immutable_db import secondary

    sec = (immutable / f"{chunk:05d}.secondary").read_bytes()
    if not sec:
        return -1
    off = int.from_bytes(
        sec[len(sec) - secondary.ENTRY_SIZE : len(sec) - secondary.ENTRY_SIZE + 8]
    )
    with (immutable / f"{chunk:05d}.chunk").open("rb") as f:
        f.seek(off)
        return f.read(2)[1]


def chunks_up_to_tags(immutable: Path, numbers: list[int], tags: frozenset[int]) -> list[int]:
    """The chunks up to the last one whose first block has a tag in ``tags`` (an empty
    chunk is kept: it has no block to skip).
    """
    top = max(tags)
    out = []
    for c in numbers:
        with (immutable / f"{c:05d}.chunk").open("rb") as f:
            head = f.read(2)
        if len(head) == 2 and head[1] > top:
            break
        out.append(c)
    return out


def era_change_chunks(immutable: Path, numbers: list[int]) -> list[int]:
    """The chunks where the disk tag changes: within the chunk or from the previous one.

    A bisection over the first and last block's tag of each chunk (tags never decrease
    along the chain).
    """
    out: list[int] = []

    def go(lo: int, hi: int, tlo: int, thi: int) -> None:
        # numbers[lo] has first tag tlo, numbers[hi] last tag thi.
        if tlo == thi:
            return
        if hi - lo <= 1:
            for i in (lo, hi):
                c = numbers[i]
                if _first_tag(immutable, c) != _last_tag(immutable, c) or (
                    i > 0 and _last_tag(immutable, numbers[i - 1]) != _first_tag(immutable, c)
                ):
                    if c not in out:
                        out.append(c)
            return
        mid = (lo + hi) // 2
        go(lo, mid, tlo, _last_tag(immutable, numbers[mid]))
        go(mid, hi, _first_tag(immutable, numbers[mid]), thi)

    go(0, len(numbers) - 1, _first_tag(immutable, numbers[0]), _last_tag(immutable, numbers[-1]))
    return sorted(out)


def sample_policy(immutable: Path, numbers: list[int]) -> dict[int, str]:
    """The stratified sample: every transaction of the first non-empty block of every
    10th chunk, every transaction of the chunks where the era changes, and every
    transaction of the first era's chunks (preview's Alonzo has four).

    The protocol-version strata (:data:`SAMPLE_POLICY`) come on top, from the walk:
    :func:`walk_chunk` also takes the first non-empty Conway block of each header major
    in a ``"first"`` chunk, and :func:`walk` samples whole the chunks that hold a Conway
    major's first or last block. The pre-Conway rows stay those of the era policy
    (M7.1.15 freezes them).
    """
    policy = {c: "first" for c in numbers if c % 10 == 0}
    changes = era_change_chunks(immutable, numbers)
    for c in numbers:
        if changes and c <= changes[0]:
            policy[c] = "all"
    for c in changes:
        policy[c] = "all"
    return policy


def _uint(item: bytes) -> int:
    ai = item[0] & 0x1F
    return ai if ai < 24 else int.from_bytes(item[1 : 1 + (1 << (ai - 24))], "big")


def block_txs(disk: bytes) -> list[bytes]:
    """An Alonzo-family block's transactions as ``[body, wits, flag, aux / null]``.

    Bytes only, no vibe decoder (``alonzoSegwitTx``, Alonzo/BlockBody/Internal.hs:294-309).
    """
    from vibe.tools.oracle.block_body_vectors import _container, _split_block

    assert disk[0] == 0x82 and disk[1] in (5, 6, 7), disk[:2].hex()
    _, segs = _split_block(disk[2:])
    _, bodies = _container(segs[0])
    _, wits = _container(segs[1])
    _, kv = _container(segs[2])
    _, invalid = _container(segs[3])
    aux = {_uint(kv[i]): kv[i + 1] for i in range(0, len(kv), 2)}
    bad = {_uint(x) for x in invalid}
    return [
        b"\x84" + b + w + (b"\xf4" if t in bad else b"\xf5") + aux.get(t, b"\xf6")
        for t, (b, w) in enumerate(zip(bodies, wits, strict=True))
    ]


def sample_bytes(immutable: Path, rows: list[dict[str, Any]]) -> Iterator[tuple[dict, bytes]]:
    """Each sample row with its transaction's bytes, rebuilt from the chunk files."""
    by_chunk: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        by_chunk.setdefault(int(r["id"].split("/")[0]), []).append(r)
    for chunk, rs in sorted(by_chunk.items()):
        data = (immutable / f"{chunk:05d}.chunk").read_bytes()
        sec = (immutable / f"{chunk:05d}.secondary").read_bytes()
        offs = [int.from_bytes(sec[i : i + 8]) for i in range(0, len(sec), 56)] + [len(data)]
        cache: dict[int, list[bytes]] = {}
        for r in rs:
            _, b, t = (int(x) for x in r["id"].split("/"))
            if b not in cache:
                cache[b] = block_txs(data[offs[b] : offs[b + 1]])
            yield r, cache[b][t]


def ask_oracle(items: Iterable[tuple[dict, bytes]], jobs: int = 4) -> list[dict[str, Any]]:
    """Haskell's answer for each sample transaction (op ``decode``, kind ``tx``).

    ``txIdTx`` from the oracle's hash of the original body bytes, and its canonical
    re-encoding; ``jobs`` oracle processes answer in parallel, in order.
    """
    import threading

    from vibe.tools.oracle.ledger import SubprocessLedgerOracle

    local = threading.local()
    oracles: list[SubprocessLedgerOracle] = []
    lock = threading.Lock()

    def ask(item: tuple[dict, bytes]) -> dict[str, Any]:
        row, tx = item
        if not hasattr(local, "o"):
            local.o = SubprocessLedgerOracle()
            local.o.__enter__()
            with lock:
                oracles.append(local.o)
        a = local.o.decode_detailed("tx", tx, era=row["era"])
        return {
            "id": row["id"],
            "era": row["era"],
            "tx": tx_digest(tx),
            "ok": a.ok,
            **({} if a.ok else {"error": a.error}),
            "txid": a.hash.hex() if a.ok and a.hash else None,
            "reencode": reencode_mark(a.canonical_reencode, tx) if a.ok else None,
        }

    try:
        with ThreadPoolExecutor(jobs) as pool:
            return list(pool.map(ask, items))
    finally:
        for o in oracles:
            o.__exit__(None, None, None)


def tx_digest(tx: bytes) -> str:
    """The first 16 bytes of the transaction's SHA-256, as hex (enough to tell the
    rebuilt bytes from any other; keeps the frozen sample small).
    """
    return hashlib.sha256(tx).hexdigest()[:32]


def reencode_mark(reencoded: bytes | None, tx: bytes) -> bool | str | None:
    """``True`` when the re-encoding is the transaction's own bytes, else its :func:`tx_digest`."""
    if reencoded is None:
        return None
    return True if reencoded == tx else tx_digest(reencoded)


def sample_digest(rows: Iterable[dict[str, Any]]) -> str:
    """SHA-256 over ``id\ttx\ttxid\treencode\n``: vibe's and Haskell's sample rows give
    the same digest when they agree on every transaction.
    """
    h = hashlib.sha256()
    for r in rows:
        h.update(f"{r['id']}\t{r['tx']}\t{r['txid']}\t{r['reencode']}\n".encode())
    return h.hexdigest()


# ---------------------------------------------------------------------------
# db-analyser
# ---------------------------------------------------------------------------

_SLOT_BLOCK = re.compile(r"BlockNo (\d+)\tSlotNo (\d+)\t([0-9a-f]{64})$")
_OUTPUTS = re.compile(r"BlockNo (\d+)\tSlotNo (\d+)\tcumulative: \d+\tcount: (\d+)$")
_HEADER = re.compile(r"BlockNo (\d+)\tSlotNo (\d+)\theader size: (\d+)\tblock size: (\d+)$")
_TXS = re.compile(
    r"SlotNo (\d+)\tNum txs in block = (\d+)\tTotal size of txs in block = SizeInBytes (\d+)$"
)
_TIP = re.compile(
    r"ImmutableDB tip: Point \(At \(Block \{blockPointSlot = SlotNo (\d+), "
    r"blockPointHash = ([0-9a-f]{64})\}\)\)"
)

ANALYSES = (
    "show-slot-block-no",
    "count-tx-outputs",
    "show-block-header-size",
    "show-block-txs-size",
)


def _matches(path: Path, rx: re.Pattern[str]) -> Iterator[tuple[str, ...]]:
    with path.open() as f:
        for line in f:
            m = rx.search(line.rstrip("\n"))
            if m:
                yield m.groups()


def _tip(path: Path) -> tuple[int, str] | None:
    """The ``ImmutableDB tip`` line db-analyser prints last (from the file's tail)."""
    with path.open("rb") as f:
        f.seek(max(0, path.stat().st_size - 4096))
        tail = f.read().decode(errors="replace")
    for line in tail.splitlines():
        m = _TIP.search(line)
        if m:
            return int(m.group(1)), m.group(2)
    return None


def haskell_rows(haskell: Path) -> Iterator[tuple[int, int, str, tuple[int, ...]]]:
    """``(blockNo, slot, hash, (txs, txBytes, outputs, headerSize, blockSize))`` per block,
    from the four db-analyser streams zipped in chain order (each one checked to be at
    the same block).
    """
    streams = zip(
        _matches(haskell / "show-slot-block-no.txt", _SLOT_BLOCK),
        _matches(haskell / "count-tx-outputs.txt", _OUTPUTS),
        _matches(haskell / "show-block-header-size.txt", _HEADER),
        _matches(haskell / "show-block-txs-size.txt", _TXS),
        strict=True,
    )
    for (bn, sl, h), (bn2, sl2, nout), (bn3, sl3, hs, bs), (sl4, ntx, size) in streams:
        if not (bn == bn2 == bn3 and sl == sl2 == sl3 == sl4):
            raise ValueError(f"db-analyser streams out of step at block {bn} slot {sl}")
        yield int(bn), int(sl), h, (int(ntx), int(size), int(nout), int(hs), int(bs))


def haskell_summary(
    haskell: Path, era_first_slots: dict[str, int], majors: Any = ()
) -> dict[str, Any]:
    """The db-analyser half of the summary, split into eras at ``era_first_slots``, and
    into header protocol-version majors with ``majors`` (``walk``'s ``blockNo`` to major
    map; a block number it lacks goes to ``unknown``, which the walk never has).
    """
    bounds = sorted((s, e) for e, s in era_first_slots.items())
    eras: dict[str, _EraAcc] = {}
    pvs: dict[str, _EraAcc] = {}
    total = _EraAcc()
    last: tuple[int, int, str] | None = None
    i = 0
    for bn, sl, h, row in haskell_rows(haskell):
        while i + 1 < len(bounds) and sl >= bounds[i + 1][0]:
            i += 1
        eras.setdefault(bounds[i][1], _EraAcc()).add(bn, sl, h, row)
        m = majors[bn] if bn < len(majors) else NO_MAJOR
        pvs.setdefault("unknown" if m == NO_MAJOR else str(m), _EraAcc()).add(bn, sl, h, row)
        total.add(bn, sl, h, row)
        last = (bn, sl, h)
    tips = {a: _tip(haskell / f"{a}.txt") for a in ANALYSES}
    tip = tips["show-slot-block-no"]
    if any(t != tip for t in tips.values()):
        raise ValueError(f"db-analyser runs disagree on the tip: {tips}")
    if last is None or tip is None or (last[1], last[2]) != tip:
        raise ValueError(f"db-analyser's last block {last} is not its ImmutableDB tip {tip}")
    image = (haskell / "image_id.txt").read_text().strip()
    return {
        "tool": "db-analyser (cardano-node 11.2.4, ouroboros-consensus 88ae3dbc)",
        "image": "vibe-devnet-init:11.2.4",
        "image_id": image,
        "analyses": [f"--{a}" for a in ANALYSES],
        "tip": {"block_no": last[0], "slot": tip[0], "hash": tip[1]},
        "eras": {e: acc.out(with_txids=False) for e, acc in eras.items()},
        "total": total.out(with_txids=False),
        "protocol_versions": {
            m: acc.out(with_txids=False, with_first=True)
            for m, acc in sorted(pvs.items(), key=lambda kv: _major_key(kv[0]))
        },
    }


def _major_key(m: str) -> tuple[int, int]:
    return (1, 0) if m == "unknown" else (0, int(m))


# ---------------------------------------------------------------------------
# The frozen summary
# ---------------------------------------------------------------------------

#: The counters and digests both sides give, per era and in total.
COMPARED = (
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


def disagreements(summary: dict[str, Any]) -> list[str]:
    """Where the vibe half and the db-analyser half of a summary differ (empty: none)."""
    out = []
    v, h = summary["vibe"], summary["haskell"]
    if sorted(v["eras"]) != sorted(h["eras"]):
        out.append(f"eras {sorted(v['eras'])} != {sorted(h['eras'])}")
    for era in v["eras"]:
        for key in COMPARED:
            a, b = v["eras"][era].get(key), h["eras"].get(era, {}).get(key)
            if a != b:
                out.append(f"{era}.{key}: vibe {a} != db-analyser {b}")
    for key in COMPARED:
        if v["total"][key] != h["total"][key]:
            out.append(f"total.{key}: vibe {v['total'][key]} != db-analyser {h['total'][key]}")
    vp, hp = v.get("protocol_versions", {}), h.get("protocol_versions", {})
    walked = sorted((m for m in vp if m != "unknown"), key=_major_key)
    if "unknown" in vp:
        out.append(f"PV unknown: {vp['unknown']['decode_failures']} blocks of no major")
    if set(walked) != set(hp):
        out.append(f"protocol versions {walked} != {sorted(hp, key=_major_key)}")
    for m in walked:
        for key in (*COMPARED, "first_hash"):
            a, b = vp[m].get(key), hp.get(m, {}).get(key)
            if a != b:
                out.append(f"PV{m}.{key}: vibe {a} != db-analyser {b}")
    return out


#: The per-block checks :func:`walk_chunk` counts once per checked block.
PER_BLOCK_CHECKS = (
    "crc",
    "decode",
    "header-slice",
    "header-hash",
    "slot",
    "integrity",
    "reencode",
)
PRE_CONWAY_ERAS = frozenset(ERA_OF_TAG[t] for t in PRE_CONWAY_TAGS)


def pre_conway_by_major(summary: dict[str, Any]) -> dict[str, dict[str, int]]:
    """A summary vibe half's pre-Conway blocks per header protocol-version major and era
    (only the majors that have one; the ``unknown`` bucket has no era).
    """
    out: dict[str, dict[str, int]] = {}
    for m, row in summary.get("protocol_versions", {}).items():
        eras = {e: n for e, n in row.get("eras", {}).items() if e in PRE_CONWAY_ERAS}
        if eras:
            out[m] = eras
    return dict(sorted(out.items(), key=lambda kv: _major_key(kv[0])))


def pre_conway_differences(
    vibe: dict[str, Any], frozen: dict[str, Any], era_changes: list[int] | None = None
) -> list[str]:
    """Where a pre-Conway walk's vibe half differs from the frozen summary (empty: none).

    M7.1.15's gate (VNODE-561): the walk's era rows (counters, digests, failures and the
    ``txouts`` row) are the frozen ones, they agree with the frozen db-analyser half on
    every compared counter and digest, every block passed every check, the ``txout``
    check ran once per output and collateral return, and the walk's blocks per header
    protocol-version major are the frozen full walk's pre-Conway blocks of that major
    (:func:`pre_conway_by_major`). With ``era_changes`` (:func:`era_change_chunks` of the
    DB walked), they are the frozen ones too.
    """
    out: list[str] = []
    if era_changes is not None and era_changes != frozen["era_change_chunks"]:
        out.append(f"era-change chunks {era_changes} != frozen {frozen['era_change_chunks']}")
    got_pv, want_pv = pre_conway_by_major(vibe), pre_conway_by_major(frozen["vibe"])
    if got_pv != want_pv:
        out.append(f"pre-Conway blocks per major {got_pv} != frozen {want_pv}")
    if "unknown" in vibe.get("protocol_versions", {}):
        out.append(f"PV unknown: {vibe['protocol_versions']['unknown']} (no major)")
    fv, fh = frozen["vibe"], frozen["haskell"]
    want = sorted(e for e in fv["eras"] if e in PRE_CONWAY_ERAS)
    if sorted(vibe["eras"]) != want:
        out.append(f"eras {sorted(vibe['eras'])} != frozen {want}")
    for era, row in vibe["eras"].items():
        frozen_row = fv["eras"].get(era, {})
        for key in sorted(set(row) | set(frozen_row)):
            if row.get(key) != frozen_row.get(key):
                out.append(f"{era}.{key}: walk {row.get(key)} != frozen {frozen_row.get(key)}")
        for key in COMPARED:
            if row.get(key) != fh["eras"].get(era, {}).get(key):
                out.append(f"{era}.{key}: vibe {row.get(key)} != db-analyser")
        if row.get("decode_failures") or row.get("failures"):
            out.append(f"{era}: {row.get('decode_failures')} failures")
    checks = vibe["checks"]
    eras = vibe["eras"].values()
    blocks = sum(e["blocks"] for e in eras)
    for name in (*PER_BLOCK_CHECKS, "link"):
        if checks.get(name) != blocks:
            out.append(f"check {name}: {checks.get(name)} != {blocks} blocks")
    if checks.get("tx") != sum(e["txs"] for e in eras):
        out.append(f"check tx: {checks.get('tx')} != the transactions")
    n_out = sum(e["txouts"]["outputs"] + e["txouts"]["collateral_returns"] for e in eras)
    if checks.get("txout") != n_out or checks.get("txout") != fv["checks"].get("txout"):
        out.append(
            f"check txout: {checks.get('txout')} != {n_out} outputs (frozen "
            f"{fv['checks'].get('txout')})"
        )
    if vibe["link_breaks"]:
        out.append(f"link breaks: {vibe['link_breaks'][:3]}")
    return out


def build_summary(
    immutable: Path, haskell: Path, jobs: int, sample: bool, progress: Callable[[str], None]
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """``(summary, timing, vibe sample rows)`` from a fresh walk and the db-analyser outputs."""
    result, rows = walk(immutable, jobs=jobs, sample=sample, progress=progress)
    vibe = result["vibe"]
    firsts = {e: d["first_slot"] for e, d in vibe["eras"].items()}
    hs = haskell_summary(haskell, firsts, result["majors"])
    numbers = chunk_numbers(immutable)
    magic = immutable.parent / "protocolMagicId"
    summary = {
        "provenance": PROVENANCE,
        "protocol_magic_id": int(magic.read_text().strip()) if magic.exists() else None,
        "chunks": {"count": len(numbers), "first": numbers[0], "last": numbers[-1]},
        "tip": hs["tip"],
        "era_change_chunks": era_change_chunks(immutable, numbers),
        "vibe": vibe,
        "haskell": hs,
        "generator": "python -m vibe.tools.oracle.preview_history",
    }
    if sample:
        summary["vibe_sample"] = {
            "rows": len(rows),
            "sha256": sample_digest(rows),
            "rows_by_major": sample_by_major(rows),
        }
    return summary, result["timing"], rows


def sample_by_major(rows: Iterable[dict[str, Any]]) -> dict[str, int]:
    """The sample's rows per header protocol-version major of their block."""
    out: dict[str, int] = {}
    for r in rows:
        out[str(r["major"])] = out.get(str(r["major"]), 0) + 1
    return dict(sorted(out.items(), key=lambda kv: int(kv[0])))


#: How :func:`sample_policy` and :func:`walk` choose the oracle sample.
SAMPLE_POLICY = (
    "every tx of the first non-empty block of every 10th chunk and, in those chunks, of "
    "the first non-empty Conway block of each header protocol-version major; every tx of "
    "the chunks where the era changes, of the chunks that hold the first or the last "
    "Conway block of each major, and of the first era's chunks"
)


def _dumps(obj: Any) -> str:
    return json.dumps(obj, indent=1, sort_keys=True) + "\n"


def summary_record(summary: Mapping[str, Any]) -> dict[str, Any]:
    """``summary.meta.json``: the images ``summary.json`` names (the evidence gate, m7.0.15b).

    The gate reads image IDs from records, and ``summary.json`` keeps them under
    ``haskell`` and ``oracle_sample``; the record copies them and names the file.
    """
    record: dict[str, Any] = {
        "what": "the provenance record of summary.json: db-analyser's image for the haskell "
        "rows and the ledger oracle's for the oracle sample, copied from summary.json",
        "haskell": {k: summary["haskell"][k] for k in ("image", "image_id", "tool")},
        "generator": summary["generator"],
        "covers": ["summary.json"],
    }
    if "oracle_sample" in summary:
        record["oracle_sample"] = {k: summary["oracle_sample"][k] for k in ("image", "image_id")}
    return record


def _sample_lines(answers: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(a, sort_keys=True, separators=(",", ":")) + "\n" for a in answers)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--immutable", type=Path, required=True, help="the ImmutableDB's immutable/")
    p.add_argument("--haskell", type=Path, help="the db-analyser outputs (not with --pre-conway)")
    p.add_argument("--jobs", type=int, default=1)
    p.add_argument("--oracle-sample", action="store_true", help="ask the pinned oracle too")
    p.add_argument("--oracle-jobs", type=int, default=4)
    p.add_argument("--check", action="store_true", help="compare with the frozen files")
    p.add_argument(
        "--pre-conway",
        action="store_true",
        help="M7.1.15: walk the pre-Conway blocks only, against the frozen summary's rows",
    )
    args = p.parse_args(argv)

    def progress(msg: str) -> None:
        print(msg, file=sys.stderr, flush=True)

    if args.pre_conway:
        return _main_pre_conway(args.immutable, args.jobs, args.check, progress)
    if args.haskell is None:
        p.error("--haskell is required (except with --pre-conway)")

    summary, timing, rows = build_summary(
        args.immutable, args.haskell, args.jobs, args.oracle_sample, progress
    )
    print(json.dumps(timing, sort_keys=True), file=sys.stderr)
    answers: list[dict[str, Any]] = []
    if args.oracle_sample:
        from vibe.tools.oracle.ledger import DEFAULT_IMAGE, image_id

        t0 = time.time()
        answers = ask_oracle(sample_bytes(args.immutable, rows), jobs=args.oracle_jobs)
        progress(f"oracle: {len(answers)} txs in {time.time() - t0:.0f}s")
        summary["oracle_sample"] = {
            "image": DEFAULT_IMAGE,
            "image_id": image_id(DEFAULT_IMAGE),
            "rows": len(answers),
            "sha256": sample_digest(answers),
            "refused": sum(not a["ok"] for a in answers),
            "rows_by_major": sample_by_major(rows),
        }
    bad = disagreements(summary)
    if (
        args.oracle_sample
        and summary["oracle_sample"]["sha256"] != summary["vibe_sample"]["sha256"]
    ):
        mine = {r["id"]: r for r in rows}
        bad += [
            f"oracle sample {a['id']}: {a}"
            for a in answers
            if (a["txid"], a["reencode"]) != (mine[a["id"]]["txid"], mine[a["id"]]["reencode"])
        ][:20]
    if args.check:
        frozen = json.loads(SUMMARY.read_text())
        if not args.oracle_sample:
            frozen = {k: v for k, v in frozen.items() if k not in ("oracle_sample", "vibe_sample")}
        same = _dumps(summary) == _dumps(frozen)
        if args.oracle_sample:
            same = same and SAMPLE.read_text() == _sample_lines(answers)
        if not same:
            print("the walk or db-analyser differs from the frozen summary", file=sys.stderr)
            return 1
        print(f"summary agrees with {SUMMARY.relative_to(REPO)}; {len(bad)} disagreements")
        return 1 if bad else 0
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    SUMMARY.write_text(_dumps(summary))
    SUMMARY_META.write_text(_dumps(summary_record(summary)))
    if args.oracle_sample:
        from vibe.tools.oracle.ledger import DEFAULT_IMAGE, image_id, require_freezable

        iid = require_freezable(image_id(DEFAULT_IMAGE))
        SAMPLE.write_text(_sample_lines(answers))
        SAMPLE_META.write_text(
            _dumps(
                {
                    "image": DEFAULT_IMAGE,
                    "image_id": iid,
                    "rows": len(answers),
                    "rows_by_major": sample_by_major(rows),
                    "policy": SAMPLE_POLICY,
                    "row": "tx = first 16 bytes of the SHA-256 of [body, wits, flag, aux / null]; "
                    "reencode = true when the oracle's canonical re-encoding is those bytes",
                    "provenance": PROVENANCE,
                    "generator": "python -m vibe.tools.oracle.preview_history --oracle-sample",
                }
            )
        )
    print(f"wrote {SUMMARY.relative_to(REPO)}; {len(bad)} disagreements: {bad[:10]}")
    return 1 if bad else 0


def _main_pre_conway(
    immutable: Path, jobs: int, check: bool, progress: Callable[[str], None]
) -> int:
    """``--pre-conway``: walk the pre-Conway blocks; compare with (or write into) the summary."""
    result, _ = walk(immutable, jobs=jobs, progress=progress, tags=PRE_CONWAY_TAGS)
    print(json.dumps(result["timing"], sort_keys=True), file=sys.stderr)
    vibe = result["vibe"]
    changes = era_change_chunks(immutable, chunk_numbers(immutable))
    frozen = json.loads(SUMMARY.read_text())
    if not check:
        # The rows this walk owns: the pre-Conway eras and the ``txout`` check count.
        frozen["vibe"]["eras"].update(vibe["eras"])
        frozen["vibe"]["checks"]["txout"] = vibe["checks"].get("txout", 0)
        frozen["vibe"]["checks"] = dict(sorted(frozen["vibe"]["checks"].items()))
        SUMMARY.write_text(_dumps(frozen))
    bad = pre_conway_differences(vibe, frozen, changes)
    for line in bad[:20]:
        print(line, file=sys.stderr)
    eras = {
        e: (r["blocks"], r["txs"], r.get("txouts", {}).get("outputs"))
        for e, r in vibe["eras"].items()
    }
    print(f"pre-Conway (blocks, txs, outputs) {eras}")
    print(f"pre-Conway blocks per header major {pre_conway_by_major(vibe)}")
    print(f"era-change chunks {changes}; {len(bad)} differences")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
