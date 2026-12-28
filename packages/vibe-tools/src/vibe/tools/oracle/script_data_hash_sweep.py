"""The real-chain ``script_data_hash`` sweep over the preview chunks 30380-30382 (M7.1.10b).

Every Plutus transaction of the fixture chunks (epoch 1519, after the PV 11 hard fork)
was accepted by the Haskell node in a block, so the ``script_data_hash`` its body carries
(key 11) is the hash Haskell's ``mkScriptIntegrity`` computed for it. Vibe recomputes it
with ``mk_script_integrity_tx`` (conway/rules/utxow.py) from

* the languages of the needed scripts (``st_ann_tx_fields``: ``getConwayScriptsNeeded``,
  ``getBabbageScriptsProvided`` with the reference scripts of the spent and reference
  inputs), and
* the cost models and protocol version of epoch 1519's ``PParams``.

Both come from Haskell, frozen here:

* ``pparams.cbor``: the 11.2.4 ledger oracle's ``digests`` -> ``pparams_cbor``
  (``curPParamsEpochStateL`` at ``eraProtVerLow``, infra/ledger-oracle/src/LedgerOracle/
  Ledger.hs ``digestNes``) of a db-analyser 11.2.4 snapshot taken at the first block of
  epoch 1519 (``--store-ledger 131241600``).
* ``utxo.jsonl``: the outputs the transactions spend, use as collateral or reference,
  each as its MemPack ``TxOut`` bytes, read from the ``tables`` file of a db-analyser
  11.2.4 snapshot taken at the last block before the chunks (``decode_snapshot_tables``,
  consensus/shelley/snapshot_codec.py). The read is Haskell's UTxO: the SHA-256 and size
  of the whole decoded UTxO in the ledger's ``EncCBOR (UTxO ConwayEra)``
  (:func:`utxo_digest`) equal the oracle's ``utxo_sha256`` and ``utxo_size`` of the same
  snapshot. Inputs created inside the chunks come from the blocks' own outputs and are
  not frozen.

Run (both snapshots on disk, the e4 oracle image local; see the README of the vectors)::

    python -m vibe.tools.oracle.script_data_hash_sweep --digests answers.json \
        --utxo-snapshot <dir>/131241582_db-analyser --pparams-snapshot <dir>/131241693_db-analyser \
        --config infra/preview-deploy/haskell-preview/config/config.json \
        --image vibe-node/ledger-oracle:11.2.4-e4
    python -m vibe.tools.oracle.script_data_hash_sweep --freeze answers.json \
        --utxo-snapshot <dir>/131241582_db-analyser --pparams-snapshot <dir>/131241693_db-analyser
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[6]
IMMUTABLE = REPO / "packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable"
CHUNKS = (30380, 30381, 30382)
VECTORS = REPO / "tests/conformance/vectors/ledger/preview-epoch-1519-script-data-hash"
CONWAY_PROT_VER_LOW = 9
_MAP_THRESHOLD = 23  # variableMapLenEncoding (cardano-ledger-binary Encoder.hs:436-443)


# ---------------------------------------------------------------------------
# The fixture's transactions, with their blocks
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ChunkTx:
    """One Conway transaction of the fixture chunks, as ``[body, wits, valid, aux]``."""

    chunk: int
    block_no: int
    slot: int
    header_pv: tuple[int, int]  # the header's hbProtVer (major, minor)
    index: int  # position in the block
    raw: bytes


def chunk_txs(immutable: Path = IMMUTABLE, chunks: Iterable[int] = CHUNKS) -> Iterator[ChunkTx]:
    """Every Conway transaction of ``chunks``, in chain order (the secondary index's).

    The same slicing as ``conway_tx_vectors._chunk_txs``; the block number, slot and
    ``hbProtVer`` come from the header body (Conway CDDL ``header_body``: fields 0, 1 and
    9).
    """
    import cbor2

    from vibe.cardano.testing.tx_walk import _items, _pairs, _skip, _uint

    for chunk in chunks:
        data = (immutable / f"{chunk:05d}.chunk").read_bytes()
        sec = (immutable / f"{chunk:05d}.secondary").read_bytes()
        for i in range(0, len(sec), 56):
            off = int.from_bytes(sec[i : i + 8])
            if data[off] != 0x82 or data[off + 1] != 7:
                continue
            parts, _ = _items(data, off + 2)
            hb = cbor2.loads(data[parts[0] : _skip(data, parts[0])])[0]
            bodies, _ = _items(data, parts[1])
            wits, _ = _items(data, parts[2])
            aux = {_uint(data, k): data[v : _skip(data, v)] for k, v in _pairs(data, parts[3])}
            invalid = {_uint(data, p) for p in _items(data, parts[4])[0]}
            for t, (b, w) in enumerate(zip(bodies, wits, strict=True)):
                raw = (
                    b"\x84"
                    + data[b : _skip(data, b)]
                    + data[w : _skip(data, w)]
                    + (b"\xf4" if t in invalid else b"\xf5")
                    + aux.get(t, b"\xf6")
                )
                yield ChunkTx(chunk, hb[0], hb[1], (hb[9][0], hb[9][1]), t, raw)


def decode_tx(raw: bytes) -> Any:
    """``decodeFull`` of a Conway ``Tx`` at ``eraProtVerLow`` (9)."""
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx

    return decode_full(Version(CONWAY_PROT_VER_LOW), "Tx", decode_conway_tx, raw)


def is_plutus(tx: Any) -> bool:
    """Whether the witness set carries redeemers (the 184 of the 418)."""
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.core_types import original_cbor
    from vibe.cardano.ledger.eras.alonzo.script_integrity import witness_script_data

    raw = original_cbor(tx.wits)
    assert raw is not None
    return witness_script_data(raw, Version(CONWAY_PROT_VER_LOW)).redeemers is not None


def produced(tx: Any) -> dict[Any, Any]:
    """The outputs a transaction adds to the UTxO, as compact ``TxOut`` values.

    ``txouts`` of the body when it is phase-2 valid; the collateral return at index
    ``length outputs`` otherwise (Babbage ``collOuts``, Babbage/Collateral.hs).
    """
    from vibe.cardano.core_types import TxIn
    from vibe.cardano.ledger.core.tx_out import tx_out_from_wire

    body = tx.body.raw
    txid = tx.tx_id()
    if tx.is_valid:
        return {TxIn(txid, i): tx_out_from_wire(o.value) for i, o in enumerate(body.outputs)}
    if body.collateral_return is None:
        return {}
    return {TxIn(txid, len(body.outputs)): tx_out_from_wire(body.collateral_return.value)}


def wanted_inputs(txs: Iterable[ChunkTx]) -> tuple[set[Any], int]:
    """The spending, collateral and reference inputs of the Plutus transactions that the
    chunks do not create before them, and how many Plutus transactions there are.
    """
    created: set[Any] = set()
    wanted: set[Any] = set()
    plutus = 0
    for ct in txs:
        tx = decode_tx(ct.raw)
        if is_plutus(tx):
            plutus += 1
            body = tx.body.raw
            for txin in body.spend_inputs | body.collateral_inputs | body.reference_inputs:
                if txin not in created:
                    wanted.add(txin)
        created.update(produced(tx))
    return wanted, plutus


@dataclass(frozen=True)
class SweepRow:
    """One Plutus transaction: what the body carries and what vibe computes."""

    tx: ChunkTx
    txid: str
    languages: tuple[int, ...]
    supplied: str | None  # the body's key 11
    computed: str | None  # hashScriptIntegrity of mkScriptIntegrity, or None
    failures: tuple[Any, ...]  # checkScriptIntegrityHash at the ledger's protocol version


def sweep(
    utxo: Mapping[Any, Any], pp: Any, txs: Iterable[ChunkTx] | None = None
) -> list[SweepRow]:
    """``mkScriptIntegrity`` of every Plutus transaction of the chunks, in chain order.

    ``utxo`` holds the frozen outputs; the outputs each transaction produces are added
    before the next one is swept, so an input created inside the chunks resolves to the
    block's own output.
    """
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.eras.alonzo.rules.utxow import check_script_integrity_hash
    from vibe.cardano.ledger.eras.conway.rules.utxow import (
        mk_script_integrity_tx,
        st_ann_tx_fields,
    )

    live = dict(utxo)
    rows: list[SweepRow] = []
    pv_major = pp.cpp_protocol_version.major
    for ct in chunk_txs() if txs is None else txs:
        tx = decode_tx(ct.raw)
        if is_plutus(tx):
            _, _, langs = st_ann_tx_fields(UTxO(live), tx)
            si = mk_script_integrity_tx(pp, tx, langs)
            supplied = tx.body.raw.script_integrity_hash
            computed = (
                None
                if si is None
                else hashlib.blake2b(si.original_bytes, digest_size=32).hexdigest()
            )
            rows.append(
                SweepRow(
                    ct,
                    bytes(tx.tx_id()).hex(),
                    tuple(sorted(int(x) for x in langs)),
                    None if supplied is None else bytes(supplied).hex(),
                    computed,
                    tuple(check_script_integrity_hash(supplied, si, pv_major)),
                )
            )
        live.update(produced(tx))
    return rows


def frozen_utxo(vectors: Path = VECTORS) -> dict[Any, Any]:
    """``utxo.jsonl``: the frozen outputs, as compact ``TxOut`` values."""
    from vibe.cardano.core_types import TxIn
    from vibe.cardano.ledger.core.tx_out import CompactTxOut

    out: dict[Any, Any] = {}
    for line in (vectors / "utxo.jsonl").read_text().splitlines():
        row = json.loads(line)
        txid, ix = row["txin"].split("#")
        out[TxIn(bytes.fromhex(txid), int(ix))] = CompactTxOut.from_mempack(
            bytes.fromhex(row["txout_mempack"])
        )
    return out


def frozen_pparams(vectors: Path = VECTORS) -> Any:
    """``pparams.cbor``: Haskell's ``PParams`` of epoch 1519, decoded at version 9."""
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

    return ConwayPParams.from_cbor((vectors / "pparams.cbor").read_bytes(), CONWAY_PROT_VER_LOW)


# ---------------------------------------------------------------------------
# EncCBOR (UTxO ConwayEra) of the compact outputs (for the oracle's utxo_sha256)
# ---------------------------------------------------------------------------


def _head(major: int, n: int) -> bytes:
    """A CBOR head with the shortest argument (cborg's encoders)."""
    mt = major << 5
    if n < 24:
        return bytes([mt | n])
    if n < 0x100:
        return bytes([mt | 24, n])
    if n < 0x10000:
        return bytes([mt | 25]) + n.to_bytes(2, "big")
    if n < 0x100000000:
        return bytes([mt | 26]) + n.to_bytes(4, "big")
    return bytes([mt | 27]) + n.to_bytes(8, "big")


def _bstr(b: bytes) -> bytes:
    return _head(2, len(b)) + b


def _map_open(n: int) -> bytes:
    return _head(5, n) if n <= _MAP_THRESHOLD else b"\xbf"


def _map_close(n: int) -> bytes:
    return b"" if n <= _MAP_THRESHOLD else b"\xff"


def _multi_asset(n: int, rep: bytes) -> dict[bytes, dict[bytes, int]]:
    """``from`` of a ``CompactValueMultiAsset`` (Mary/Value.hs:763-818): the triples, the
    asset-name lengths from the next greater name offset (or the end of ``rep``).
    """
    raw = [
        (
            int.from_bytes(rep[8 * n + 2 * i : 8 * n + 2 * i + 2], "little"),
            int.from_bytes(rep[10 * n + 2 * i : 10 * n + 2 * i + 2], "little"),
            int.from_bytes(rep[8 * i : 8 * i + 8], "little"),
        )
        for i in range(n)
    ]
    ixs = list(dict.fromkeys(a for _, a, _ in raw))  # nubOrd, first occurrence order
    ends = dict(zip(ixs, [*ixs[1:], len(rep)], strict=True))
    out: dict[bytes, dict[bytes, int]] = {}
    for p, a, q in raw:
        pid, name = rep[p : p + 28], rep[a : ends[a]]
        assets = out.setdefault(pid, {})
        assets[name] = assets.get(name, 0) + q  # valueFromList: insertWith (+)
    return {pid: {k: v for k, v in m.items() if v != 0} for pid, m in out.items()}


def _enc_value(coin: int, ma: Mapping[bytes, Mapping[bytes, int]]) -> bytes:
    """``EncCBOR MaryValue`` (Mary/Value.hs:354-362): the coin, or ``[coin, multiasset]``;
    the maps in ``Ord PolicyID`` / ``Ord AssetName`` order (bytes, lexicographic).
    """
    if not ma:
        return _head(0, coin)
    out = bytearray(b"\x82" + _head(0, coin) + _map_open(len(ma)))
    for pid in sorted(ma):
        assets = ma[pid]
        out += _bstr(pid) + _map_open(len(assets))
        for name in sorted(assets):
            q = assets[name]
            out += _bstr(name) + (_head(0, q) if q >= 0 else _head(1, -1 - q))
        out += _map_close(len(assets))
    out += _map_close(len(ma))
    return bytes(out)


def enc_tx_out(out: Any) -> bytes:
    """``EncCBOR (BabbageTxOut ConwayEra)`` of a compact output (Babbage/TxOut.hs:506-511,
    586-601): ``[addr, value]`` (tags 0, 2), ``[addr, value, datum hash]`` (1, 3), else the
    map ``{0: addr, 1: value, ? 2: datum, ? 3: #6.24(bytes .cbor script)}``.

    The datum is ``[0, hash]`` or ``[1, #6.24(bytes)]`` (``EncCBOR Datum``,
    Plutus/Data.hs:217-218, 297-301); the script ``[0, timelock]`` (its memoized bytes) or
    ``[lang + 1, bytes]`` (``encodeScript``, Alonzo/Scripts.hs:723-726), nested with
    ``encodeNestedCbor``.
    """
    from vibe.cardano.ledger.core.mempack import Unpacker
    from vibe.cardano.ledger.core.tx_out import DatumHash, InlineDatum, NativeScript

    tag = out.tag
    addr = _bstr(out.compact_addr())
    if tag in (2, 3):
        value = _head(0, out.coin())
    else:
        u = Unpacker(out.packed)
        u.tag()
        u.short_bytes()
        vt = u.tag()
        coin = u.var_len(64, "Word64")
        if vt == 0:
            value = _head(0, coin)
        else:
            n = u.var_len(32, "Word32")
            value = _enc_value(coin, _multi_asset(n, u.short_bytes()))
    if tag in (0, 2):
        return b"\x82" + addr + value
    datum = out.datum()
    if tag in (1, 3):
        assert isinstance(datum, DatumHash)
        return b"\x83" + addr + value + _bstr(datum.data_hash)
    fields = [b"\x00" + addr, b"\x01" + value]
    if isinstance(datum, DatumHash):
        fields.append(b"\x02\x82\x00" + _bstr(datum.data_hash))
    elif isinstance(datum, InlineDatum):
        fields.append(b"\x02\x82\x01\xd8\x18" + _bstr(datum.binary_data))
    script = out.reference_script()
    if script is not None:
        if isinstance(script, NativeScript):
            inner = b"\x82\x00" + script.script_bytes
        else:
            inner = b"\x82" + _head(0, script.language + 1) + _bstr(script.script_bytes)
        fields.append(b"\x03\xd8\x18" + _bstr(inner))
    return _head(5, len(fields)) + b"".join(fields)


def utxo_digest(entries: Iterable[tuple[Any, Any]], size: int) -> str:
    """SHA-256 of ``serialize' eraProtVerLow (UTxO m)``: ``encodeMap`` of ``[txid, ix]`` to
    ``TxOut`` in ``Ord TxIn`` order (``entries`` must be sorted; ``size`` entries).
    """
    h = hashlib.sha256(_map_open(size))
    for k, v in entries:
        h.update(b"\x82" + _bstr(bytes(k.transaction_id)) + _head(0, k.index) + enc_tx_out(v))
    h.update(_map_close(size))
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Freezing
# ---------------------------------------------------------------------------


def read_snapshot_utxo(snapshot: Path) -> dict[Any, Any]:
    """The ``tables`` file of an 11.2.4 snapshot, read with ``decode_snapshot_tables``."""
    from vibe.cardano.consensus.ledger.tables import iter_tables
    from vibe.cardano.consensus.shelley import snapshot_codec as sc

    ext = sc.decode_snapshot_state((snapshot / "state").read_bytes())
    tables = sc.decode_snapshot_tables(ext.ledger_state, (snapshot / "tables").read_bytes())
    return dict(iter_tables(tables))


#: GHC RTS options for the oracle on a preview-sized ledger: compact the old generation
#: and cap the heap. ``digests`` encodes the whole UTxO and ``ExtLedgerState``; without
#: these options the e4 image grew past 5.2 GiB inside ``digests`` of epoch 1519 and was
#: killed for memory (2.8 GiB after ``load_snapshot``); with them it peaked at 7.3 GiB
#: and answered. The binary is linked with ``-rtsopts`` (infra/ledger-oracle/ledger-oracle.cabal).
ORACLE_RTS = "-c -M6500m"


def oracle_digests(
    image: str, config: Path, snapshots: Iterable[Path], rts: str = ORACLE_RTS
) -> dict[str, dict]:
    """``load_snapshot`` then ``digests`` of each snapshot, with the pinned oracle image.

    The image is checked as ``SubprocessLedgerOracle`` checks it (``require_pinned``) and
    run by its ID, with ``GHCRTS`` set to ``rts``.
    """
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle, require_pinned

    snapshots = list(snapshots)
    iid = require_pinned(image)
    mounts = sorted({str(p.parent) for p in snapshots} | {str(config.parent)})
    volumes = [x for m in mounts for x in ("-v", f"{m}:{m}:ro")]
    command = ["docker", "run", "--rm", "-i", "--network", "none", "-e", f"GHCRTS={rts}"]
    command += [*volumes, iid, "serve"]
    out: dict[str, dict] = {}
    with SubprocessLedgerOracle(command=command) as oracle:
        for snap in snapshots:
            sid = oracle.load_snapshot(str(snap), str(config))
            d = oracle.digests_detailed(sid)
            keys = ("era", "epoch", "tip_slot", "tip_hash", "utxo_sha256", "utxo_size")
            out[snap.name] = {k: d[k] for k in (*keys, "pparams_cbor") if k in d}
            oracle.drop_state(sid)
    out["image_id"] = {"id": iid, "ghcrts": rts}
    return out


def freeze(
    utxo_snapshot: Path,
    pparams_snapshot: Path,
    digests: Mapping[str, Any],
    out_dir: Path = VECTORS,
) -> dict[str, Any]:
    """Write ``pparams.cbor``, ``utxo.jsonl`` and ``summary.json`` (see the module doc).

    ``digests`` is :func:`oracle_digests`' answer for the two snapshots. Refuses to freeze
    unless the decoded UTxO of ``utxo_snapshot`` is the oracle's (SHA-256 and size) and
    holds every input the sweep needs.
    """
    utxo = read_snapshot_utxo(utxo_snapshot)
    keys = sorted(utxo, key=lambda t: (bytes(t.transaction_id), t.index))
    mine = utxo_digest(((k, utxo[k]) for k in keys), len(keys))
    want = digests[utxo_snapshot.name]
    if (mine, len(keys)) != (want["utxo_sha256"], want["utxo_size"]):
        raise SystemExit(
            f"the decoded UTxO is not Haskell's: sha256 {mine} size {len(keys)}, "
            f"oracle {want['utxo_sha256']} size {want['utxo_size']}"
        )
    txs = list(chunk_txs())
    wanted, plutus = wanted_inputs(txs)
    missing = sorted(f"{bytes(t.transaction_id).hex()}#{t.index}" for t in wanted if t not in utxo)
    if missing:
        raise SystemExit(f"inputs not in the snapshot UTxO: {missing}")
    out_dir.mkdir(parents=True, exist_ok=True)
    pp = bytes.fromhex(digests[pparams_snapshot.name]["pparams_cbor"])
    (out_dir / "pparams.cbor").write_bytes(pp)
    rows = sorted(wanted, key=lambda t: (bytes(t.transaction_id), t.index))
    (out_dir / "utxo.jsonl").write_text(
        "".join(
            json.dumps(
                {
                    "txin": f"{bytes(t.transaction_id).hex()}#{t.index}",
                    "txout_mempack": utxo[t].packed.hex(),
                }
            )
            + "\n"
            for t in rows
        )
    )

    def meta(snap: Path) -> dict[str, Any]:
        return {"name": snap.name} | {
            k: v for k, v in digests[snap.name].items() if k != "pparams_cbor"
        }

    summary = {
        "utxo_snapshot": meta(utxo_snapshot) | {"vibe_utxo_sha256": mine},
        "pparams_snapshot": meta(pparams_snapshot)
        | {"pparams_sha256": hashlib.sha256(pp).hexdigest()},
        "oracle_image_id": digests["image_id"]["id"],
        "oracle_ghcrts": digests["image_id"].get("ghcrts"),
        "chunks": list(CHUNKS),
        "conway_txs": len(txs),
        "plutus_txs": plutus,
        "frozen_tx_outs": len(rows),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    (out_dir / "meta.json").write_text(
        json.dumps(record(summary), indent=2, sort_keys=True) + "\n"
    )
    return summary


def record(summary: Mapping[str, Any]) -> dict[str, Any]:
    """``meta.json``: the oracle image ``summary.json`` names, and the files (m7.0.15b).

    The evidence gate reads image IDs from records. The pparams are the oracle's answer;
    the UTxO rows are vibe's read of a db-analyser snapshot, frozen only when its digest
    is the oracle's.
    """
    return {
        "what": "the provenance record of this directory: the ledger oracle that answered "
        "load_snapshot and digests for both snapshots, copied from summary.json",
        "oracle": {"image_id": summary["oracle_image_id"], "ops": ["load_snapshot", "digests"]},
        "generator": "python -m vibe.tools.oracle.script_data_hash_sweep",
        "covers": ["pparams.cbor", "summary.json", "utxo.jsonl"],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--digests", type=Path, help="ask the oracle; write its answers here")
    mode.add_argument("--freeze", type=Path, help="freeze the vectors from these answers")
    ap.add_argument("--utxo-snapshot", type=Path, required=True)
    ap.add_argument("--pparams-snapshot", type=Path, required=True)
    ap.add_argument("--config", type=Path, help="the preview node config.json (--digests)")
    ap.add_argument("--image", help="the ledger oracle image (--digests)")
    ap.add_argument("--out", type=Path, default=VECTORS)
    a = ap.parse_args(argv)
    if a.digests is not None:
        if a.config is None or a.image is None:
            ap.error("--digests needs --config and --image")
        d = oracle_digests(a.image, a.config, [a.utxo_snapshot, a.pparams_snapshot])
        a.digests.write_text(json.dumps(d, indent=2, sort_keys=True) + "\n")
        return 0
    s = freeze(a.utxo_snapshot, a.pparams_snapshot, json.loads(a.freeze.read_text()), a.out)
    json.dump(s, sys.stdout, indent=2, sort_keys=True)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
