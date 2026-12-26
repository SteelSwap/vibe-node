"""Freeze Haskell's verdicts on Conway blocks and their transaction parts (plan module m7.1.12b).

Four groups of rows, each decoded by the pinned 11.2.4 ledger oracle
(infra/ledger-oracle, op ``decode``):

* ``chain``: every Conway block of the Haskell-written preview ImmutableDB chunks
  30380-30382, as stored (kind ``disk-block``: the hard-fork ``decodeDisk`` of
  ``CardanoBlock``, which runs ``DecCBOR (Annotator (Block h ConwayEra))`` at
  ``eraProtVerLow`` = 9; ouroboros-consensus SerialiseDisk.hs:52-58), with the
  block's header hash, and each of its transactions reassembled as ``[body, wits,
  flag, aux / null]`` (kind ``tx``) with its ``txIdTx``.
* ``golden``: the same for the consensus golden ``disk/Block_Conway``
  (``Test.Consensus.Shelley.Examples``; one transaction).
* ``mutation``: tx-part mutations inside real Conway blocks (kind ``disk-block``):
  each changes one transaction part (its body, witness set or auxiliary data) and
  rebuilds the segment around it with the base's own head style, so Haskell's
  verdict is the part decoder's: ``DecCBOR (Annotator (TxBody TopTx ConwayEra))``,
  ``(TxWits ConwayEra)`` or ``(TxAuxData ConwayEra)`` inside
  ``DecCBOR (Annotator (AlonzoBlockBody era))``
  (cardano-ledger eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:212-255).
  The block's header is left alone: its body hash no longer matches, which the
  decoder does not check (``blockMatchesHeader`` is the ChainDB's, m7.3.8c).
* ``part-mutation`` (M7.1.10c, LTX-3's block-body half): M7.1.10b's mutation classes
  placed inside the same real transactions, built the same way
  (:func:`part_check_mutations`): native scripts at ``Int`` / ``Word64`` bounds and
  2000 / 15,000 deep at witness key 1, in the auxiliary data and in a reference script
  of an added output; ``WitVKey`` and ``BootstrapWitness`` fields as indefinite-length
  bytes; the auxiliary data under tags 258, 260 and 55799; tag 55799 around the
  witness set. Haskell's verdict is the witness-set decoder's
  (``DecCBOR (Annotator (AlonzoTxWitsRaw era))``, Alonzo/TxWits.hs:619-729; the
  ``Timelock`` decoder, Allegra/Scripts.hs:246-287; ``WitVKey``,
  Keys/WitVKey.hs:106-110), the auxiliary data's or the body's inside the block.

The structural body mutations (index ranges, counts, list heads) are m7.1.12a's
(``block_body_vectors``). Rows keep the SHA-256 of their bytes; :func:`cases`
rebuilds them from the fixture. Usage (needs a pinned image)::

    python -m vibe.tools.oracle.conway_block_vectors          # write the vectors
    python -m vibe.tools.oracle.conway_block_vectors --check  # compare with the oracle
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

from vibe.tools.oracle.block_body_vectors import (
    _container,
    _head,
    _int,
    _item_end,
    _split_block,
)
from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    LedgerOracleError,
    SubprocessLedgerOracle,
    image_id,
    require_freezable,
)

REPO = Path(__file__).resolve().parents[6]
IMMUTABLE = REPO / "packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable"
GOLDEN_DISK = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk/Block_Conway"
)
OUT_DIR = REPO / "packages/vibe-cardano/tests/ledger/eras/golden"
OUT = OUT_DIR / "conway_block.oracle.jsonl"
META = OUT_DIR / "conway_block.oracle.meta.json"

PREVIEW_CHUNKS = (30380, 30381, 30382)
CONWAY_TAG = 7
_TRUE, _FALSE, _NULL = b"\xf5", b"\xf4", b"\xf6"
_SET_TAG = b"\xd9\x01\x02"


# ---------------------------------------------------------------------------
# The chain
# ---------------------------------------------------------------------------


def chain_blocks() -> Iterator[tuple[str, bytes]]:
    """``(id, disk bytes)`` of each Conway block of the preview chunks, in chain order."""
    for chunk in PREVIEW_CHUNKS:
        data = (IMMUTABLE / f"{chunk:05d}.chunk").read_bytes()
        sec = (IMMUTABLE / f"{chunk:05d}.secondary").read_bytes()
        offs = [int.from_bytes(sec[i : i + 8]) for i in range(0, len(sec), 56)] + [len(data)]
        for i, (a, b) in enumerate(zip(offs, offs[1:], strict=False)):
            if data[a] == 0x82 and data[a + 1] == CONWAY_TAG:
                yield f"{chunk:05d}/{i}", data[a:b]


def _segments(disk: bytes) -> tuple[bytes, list[bytes]]:
    assert disk[:2] == bytes([0x82, CONWAY_TAG]), disk[:2].hex()
    return _split_block(disk[2:])


def block_txs(disk: bytes) -> list[bytes]:
    """The block's transactions, each reassembled as ``[body, wits, flag, aux / null]``."""
    _, segs = _segments(disk)
    _, bodies = _container(segs[0])
    _, wits = _container(segs[1])
    _, aux_kv = _container(segs[2])
    _, invalid = _container(segs[3])
    aux = {_uint(aux_kv[i]): aux_kv[i + 1] for i in range(0, len(aux_kv), 2)}
    bad = {_uint(x) for x in invalid}
    return [
        b"\x84" + b + w + (_FALSE if t in bad else _TRUE) + aux.get(t, _NULL)
        for t, (b, w) in enumerate(zip(bodies, wits, strict=True))
    ]


def _uint(item: bytes) -> int:
    ai = item[0] & 0x1F
    assert item[0] >> 5 == 0, item.hex()
    return ai if ai < 24 else int.from_bytes(item[1 : 1 + (1 << (ai - 24))], "big")


# ---------------------------------------------------------------------------
# Segment and part editing (bytes spelled out; no vibe decoder involved)
# ---------------------------------------------------------------------------


def _is_indef(seg: bytes) -> bool:
    return seg[0] & 0x1F == 31


def _rebuild(seg: bytes, items: list[bytes]) -> bytes:
    """A list or map segment with ``items`` (a map's alternating), in ``seg``'s head style."""
    major = seg[0] >> 5
    if _is_indef(seg):
        return bytes([major << 5 | 31]) + b"".join(items) + b"\xff"
    n = len(items) // 2 if major == 5 else len(items)
    return _head(major, n) + b"".join(items)


def _pairs(m: bytes) -> list[tuple[bytes, bytes]]:
    _, kv = _container(m)
    return [(kv[i], kv[i + 1]) for i in range(0, len(kv), 2)]


def _with_pairs(m: bytes, pairs: list[tuple[bytes, bytes]]) -> bytes:
    return _rebuild(m, [x for kv in pairs for x in kv])


def _set_key(m: bytes, key: int, value: bytes) -> bytes:
    """``m`` with ``key`` set to ``value`` (replaced in place, or appended)."""
    k = _int(key)
    pairs = _pairs(m)
    if any(pk == k for pk, _ in pairs):
        return _with_pairs(m, [(pk, value if pk == k else pv) for pk, pv in pairs])
    return _with_pairs(m, [*pairs, (k, value)])


def _drop_key(m: bytes, key: int) -> bytes:
    return _with_pairs(m, [(pk, pv) for pk, pv in _pairs(m) if pk != _int(key)])


def _dup_key(m: bytes, key: int) -> bytes:
    pairs = _pairs(m)
    hit = [p for p in pairs if p[0] == _int(key)]
    assert hit, f"no key {key}"
    return _with_pairs(m, [*pairs, hit[0]])


def _non_minimal_uint(v: int) -> bytes:
    return b"\x1b" + v.to_bytes(8, "big")


def _vkey_list(wits: bytes) -> tuple[bytes, list[bytes]]:
    """The vkey witnesses (key 0): their optional set tag and the elements."""
    value = dict(_pairs(wits))[_int(0)]
    prefix = _SET_TAG if value.startswith(_SET_TAG) else b""
    _, elems = _container(value[len(prefix) :])
    return prefix, elems


def _with_vkeys(wits: bytes, elems: list[bytes], prefix: bytes) -> bytes:
    old = dict(_pairs(wits))[_int(0)]
    inner = old[len(prefix) :]
    return _set_key(wits, 0, prefix + _rebuild(inner, elems))


def _edit_first_vkey(wits: bytes, edit: Callable[[bytes, bytes], list[bytes]]) -> bytes:
    prefix, elems = _vkey_list(wits)
    _, (vkey, sig) = _container(elems[0])
    return _with_vkeys(wits, [_list_of(edit(vkey, sig)), *elems[1:]], prefix)


def _list_of(items: list[bytes]) -> bytes:
    return _head(4, len(items)) + b"".join(items)


def _bstr(b: bytes) -> bytes:
    return _head(2, len(b)) + b


def _sig_of_length(n: int) -> Callable[[bytes, bytes], list[bytes]]:
    def edit(vkey: bytes, sig: bytes) -> list[bytes]:
        raw = sig[_item_end(sig, 0) - 64 :]
        assert len(raw) == 64
        return [vkey, _bstr((raw + raw)[:n])]

    return edit


def _trailing_item(vkey: bytes, sig: bytes) -> list[bytes]:
    return [vkey, sig, _int(0)]


def _has_vkeys(wits: bytes) -> bool:
    return any(k == _int(0) for k, _ in _pairs(wits))


# Each part mutation: (name, part, edit, applies). ``part`` is 0 (body), 1 (wits) or
# 2 (aux, ``None`` when the transaction has none).
_PartEdit = tuple[str, int, Callable[[bytes | None], bytes], Callable[[bytes | None], bool]]

_ALWAYS = lambda _p: True  # noqa: E731
_VKEYS = lambda p: p is not None and _has_vkeys(p)  # noqa: E731

PART_MUTATIONS: list[_PartEdit] = [
    # --- the body (ConwayTxBodyRaw, B:182-269)
    ("body_dup_key", 0, lambda b: _dup_key(b, 2), _ALWAYS),
    ("body_key_6", 0, lambda b: _set_key(b, 6, _list_of([b"\xa0", _int(0)])), _ALWAYS),
    ("body_empty_certs", 0, lambda b: _set_key(b, 4, _list_of([])), _ALWAYS),
    ("body_empty_certs_tagged", 0, lambda b: _set_key(b, 4, _SET_TAG + _list_of([])), _ALWAYS),
    ("body_non_minimal_fee", 0, lambda b: _set_key(b, 2, _non_minimal_uint(_fee(b))), _ALWAYS),
    ("body_missing_fee", 0, lambda b: _drop_key(b, 2), _ALWAYS),
    ("body_indefinite", 0, lambda b: b"\xbf" + b"".join(_flat(b)) + b"\xff", _ALWAYS),
    ("body_not_a_map", 0, lambda _b: _list_of([]), _ALWAYS),
    # --- the witness set (AlonzoTxWits, W:619-729)
    ("wits_sig_63", 1, lambda w: _edit_first_vkey(w, _sig_of_length(63)), _VKEYS),
    ("wits_sig_65", 1, lambda w: _edit_first_vkey(w, _sig_of_length(65)), _VKEYS),
    ("wits_vkey_trailing_item", 1, lambda w: _edit_first_vkey(w, _trailing_item), _VKEYS),
    ("wits_dup_key", 1, lambda w: _dup_key(w, 0), _VKEYS),
    ("wits_empty_vkeys", 1, lambda w: _set_key(w, 0, _list_of([])), _ALWAYS),
    ("wits_unknown_key", 1, lambda w: _set_key(w, 8, _list_of([])), _ALWAYS),
    (
        "wits_vkey_repeated",
        1,
        lambda w: _with_vkeys(w, [*_vkey_list(w)[1], _vkey_list(w)[1][0]], _vkey_list(w)[0]),
        _VKEYS,
    ),
    # --- the auxiliary data (AlonzoTxAuxData, X:215-340)
    ("aux_metadata_ok", 2, lambda _a: b"\xa1\x00\x00", _ALWAYS),
    ("aux_metadata_text_65", 2, lambda _a: b"\xa1\x00\x78\x41" + b"a" * 65, _ALWAYS),
    ("aux_not_metadata", 2, lambda _a: _int(0), _ALWAYS),
    ("aux_alonzo_empty", 2, lambda _a: b"\xd9\x01\x03\xa0", _ALWAYS),
    ("aux_alonzo_unknown_key", 2, lambda _a: b"\xd9\x01\x03\xa1\x09\x80", _ALWAYS),
]


# ---------------------------------------------------------------------------
# The part checks' mutations inside a block (M7.1.10c, LTX-3 block-body half)
# ---------------------------------------------------------------------------
#
# The wave K integration made the block's witness-set and auxiliary-data part
# decoders run vibe's second decode over the part's bytes (``tx_wits.check_tx_wits``,
# ``tx._check_aux_native_scripts``), and the body's part decoder already ran
# ``tx_out.check_native_script_ref``. These rows give Haskell's block-level verdict on
# M7.1.10b's mutation classes, each placed inside a real Conway transaction:
#
# * native scripts (``DecCBOR (Annotator (Timelock era))``, Allegra/Scripts.hs:246-287:
#   ``RequireMOf``'s count is ``Int``, a slot is ``Word64``) at witness key 1
#   (``nativeScriptsDecoder``, Alonzo/TxWits.hs:701-716), in the auxiliary data (the
#   Alonzo map's key 1 for a transaction with tag-259 data, the Allegra pair otherwise;
#   Alonzo/TxAuxData.hs:215-340) and in a reference script of an added output;
# * the ``WitVKey`` fields (``decodeRecordNamed "WitVKey" (const 2)`` of two
#   ``decodeFixedSized``, Keys/WitVKey.hs:106-110) and the ``BootstrapWitness`` fields
#   (Keys/Bootstrap.hs:109-113) as indefinite-length byte strings;
# * the auxiliary data's head: tag 259 is the one tag Haskell takes (``TagD 259``);
# * tag 55799 around the witness set.

_SELF_DESCRIBE = 55799


def _chunked(item: bytes) -> bytes:
    """A definite byte string ``item`` as two indefinite-length chunks (one if short)."""
    assert item[0] >> 5 == 2 and item[0] & 0x1F != 31, item[:1].hex()
    assert _item_end(item, 0) == len(item)
    raw = item[len(item) - _bstr_len(item) :]
    cut = max(1, len(raw) // 2)
    chunks = [raw[:cut], raw[cut:]] if len(raw) > 1 else [raw]
    return b"\x5f" + b"".join(_bstr(c) for c in chunks) + b"\xff"


def _bstr_len(item: bytes) -> int:
    ai = item[0] & 0x1F
    return ai if ai < 24 else int.from_bytes(item[1 : 1 + (1 << (ai - 24))], "big")


def _first_vkey(wits: bytes) -> tuple[bytes, bytes]:
    _, elems = _vkey_list(wits)
    _, (vkey, sig) = _container(elems[0])
    return vkey, sig


def _wits_native(timelock: bytes) -> Callable[[bytes | None], bytes]:
    return lambda w: _set_key(w, 1, _SET_TAG + _list_of([timelock]))  # type: ignore[arg-type]


_ALONZO_AUX_TAG = b"\xd9\x01\x03"


def _aux_native(timelock: bytes) -> Callable[[bytes | None], bytes]:
    """The transaction's auxiliary data with ``timelock`` among its native scripts."""

    def edit(a: bytes | None) -> bytes:
        if a is None:  # the Allegra pair [metadata, scripts]
            return _list_of([b"\xa0", _list_of([timelock])])
        assert a.startswith(_ALONZO_AUX_TAG), a[:3].hex()
        return _ALONZO_AUX_TAG + _set_key(a[3:], 1, _list_of([timelock]))

    return edit


def _out_ref(timelock: bytes) -> Callable[[bytes | None], bytes]:
    """The body with one more output, whose reference script is ``timelock``."""
    from vibe.tools.oracle.conway_tx_vectors import _script_ref_out

    def edit(b: bytes | None) -> bytes:
        assert b is not None
        outs = dict(_pairs(b))[_int(1)]
        _, items = _container(outs)
        return _set_key(b, 1, _rebuild(outs, [*items, _script_ref_out(timelock)]))

    return edit


def _aux_inner(a: bytes | None) -> bytes:
    """The Alonzo map of tag-259 auxiliary data, or ``{0: {}}`` for a transaction without."""
    if a is None:
        return b"\xa1\x00\xa0"
    assert a.startswith(_ALONZO_AUX_TAG), a[:3].hex()
    return a[3:]


def _tagged(n: int, x: bytes) -> bytes:
    return _head(6, n) + x


def _boot(edit: str) -> Callable[[bytes | None], bytes]:
    """Witness key 2 with one ``BootstrapWitness`` from the first vkey witness's key
    and signature (32-byte chain code, attributes ``{}``), one field chunked.
    """

    def go(w: bytes | None) -> bytes:
        assert w is not None
        vkey, sig = _first_vkey(w)
        fields = {"key": vkey, "sig": sig, "cc": _bstr(bytes(range(32))), "attrs": _bstr(b"\xa0")}
        if edit != "ok":
            fields[edit] = _chunked(fields[edit])
        return _set_key(w, 2, _SET_TAG + _list_of([_list_of(list(fields.values()))]))

    return go


def _vkey_field_chunked(i: int) -> Callable[[bytes | None], bytes]:
    def edit(vkey: bytes, sig: bytes) -> list[bytes]:
        fields = [vkey, sig]
        fields[i] = _chunked(fields[i])
        return fields

    return lambda w: _edit_first_vkey(w, edit)  # type: ignore[arg-type]


def _native_cases() -> list[tuple[str, bytes]]:
    """M7.1.10b's ``Timelock`` bounds (``conway_tx_vectors.native_script_cases``)."""
    from vibe.tools.oracle.conway_tx_vectors import native_script_cases

    keep = {
        "mof int max": "mof_int_max",
        "mof int max + 1": "mof_int_max_plus_1",
        "mof bignum": "mof_bignum",
        "start word64 max": "start_word64_max",
        "start negative": "start_negative",
        "expire word64 max + 1 (bignum)": "expire_bignum",
        "nested 2000": "nested_2000",
        "nested 15000": "nested_15000",
    }
    return [(keep[n], ts) for n, ts, _ in native_script_cases() if n in keep]


def part_check_mutations() -> list[_PartEdit]:
    """The ``part-mutation`` group's edits, in row order (M7.1.10c)."""
    out: list[_PartEdit] = []
    for name, ts in _native_cases():
        out += [
            (f"native_{name}_wits", 1, _wits_native(ts), _ALWAYS),
            (f"native_{name}_aux", 2, _aux_native(ts), _ALWAYS),
            (f"native_{name}_out_ref", 0, _out_ref(ts), _ALWAYS),
        ]
    out += [
        ("vkey_key_chunked", 1, _vkey_field_chunked(0), _VKEYS),
        ("vkey_sig_chunked", 1, _vkey_field_chunked(1), _VKEYS),
        ("boot_ok", 1, _boot("ok"), _VKEYS),
        *[(f"boot_{f}_chunked", 1, _boot(f), _VKEYS) for f in ("key", "sig", "cc", "attrs")],
        ("aux_tag_259", 2, lambda a: _tagged(259, _aux_inner(a)), _ALWAYS),
        ("aux_tag_258", 2, lambda a: _tagged(258, _aux_inner(a)), _ALWAYS),
        ("aux_tag_260", 2, lambda a: _tagged(260, _aux_inner(a)), _ALWAYS),
        ("aux_tag_55799_map", 2, lambda a: _tagged(_SELF_DESCRIBE, _aux_inner(a)), _ALWAYS),
        (
            "aux_tag_55799_tag_259",
            2,
            lambda a: _tagged(_SELF_DESCRIBE, _tagged(259, _aux_inner(a))),
            _ALWAYS,
        ),
        ("wits_tag_55799", 1, lambda w: _tagged(_SELF_DESCRIBE, w), _ALWAYS),  # type: ignore[arg-type]
    ]
    return out


def _flat(m: bytes) -> list[bytes]:
    return [x for kv in _pairs(m) for x in kv]


def _fee(body: bytes) -> int:
    return _uint(dict(_pairs(body))[_int(2)])


def mutate(disk: bytes, tx: int, part: int, edit: Callable[[bytes | None], bytes]) -> bytes:
    """``disk`` with transaction ``tx``'s ``part`` replaced by ``edit`` of it."""
    header, segs = _segments(disk)
    if part in (0, 1):
        _, items = _container(segs[part])
        items[tx] = edit(items[tx])
        segs[part] = _rebuild(segs[part], items)
    else:
        pairs = _pairs(segs[2])
        keys = [_uint(k) for k, _ in pairs]
        if tx in keys:
            i = keys.index(tx)
            pairs[i] = (pairs[i][0], edit(pairs[i][1]))
        else:
            pairs.append((_int(tx), edit(None)))
        segs[2] = _with_pairs(segs[2], pairs)
    return bytes([0x82, CONWAY_TAG]) + _head(4, 1 + len(segs)) + header + b"".join(segs)


def _parts(disk: bytes, tx: int) -> tuple[bytes, bytes, bytes | None]:
    _, segs = _segments(disk)
    aux = {_uint(k): v for k, v in _pairs(segs[2])}
    return _container(segs[0])[1][tx], _container(segs[1])[1][tx], aux.get(tx)


def bases() -> list[tuple[str, bytes, list[int]]]:
    """``(label, disk bytes, tx indices)``: the blocks the mutations start from (fixed choice).

    The first block with two or more transactions (its first and last), the first
    whose segments are indefinite-length (its first), and the first with
    auxiliary data (that transaction).
    """
    multi = indef = with_aux = None
    for bid, disk in chain_blocks():
        _, segs = _segments(disk)
        n = len(_container(segs[0])[1])
        if multi is None and n >= 2:
            multi = (f"multi/{bid}", disk, [0, n - 1])
        if indef is None and n >= 1 and _is_indef(segs[0]):
            indef = (f"indef/{bid}", disk, [0])
        if with_aux is None and _pairs(segs[2]):
            with_aux = (f"aux/{bid}", disk, [_uint(_pairs(segs[2])[0][0])])
    assert multi and indef and with_aux, (multi, indef, with_aux)
    return [multi, indef, with_aux]


def cases() -> list[dict]:
    """The rows to ask Haskell about: ``{id, group, kind, cbor}`` (``txs`` for chain rows)."""
    rows: list[dict] = []
    golden = GOLDEN_DISK.read_bytes()
    rows.append(
        {
            "id": "golden/disk/Block_Conway",
            "group": "golden",
            "cbor": golden.hex(),
            "txs": [t.hex() for t in block_txs(golden)],
        }
    )
    for bid, disk in chain_blocks():
        rows.append(
            {
                "id": f"chain/{bid}",
                "group": "chain",
                "cbor": disk.hex(),
                "txs": [t.hex() for t in block_txs(disk)],
            }
        )
    for label, disk, txs in bases():
        rows.append({"id": f"{label}/control", "group": "mutation", "cbor": disk.hex()})
        for tx in txs:
            parts = _parts(disk, tx)
            for name, part, edit, applies in PART_MUTATIONS:
                if not applies(parts[part]):
                    continue
                rows.append(
                    {
                        "id": f"{label}/tx{tx}/{name}",
                        "group": "mutation",
                        "cbor": mutate(disk, tx, part, edit).hex(),
                    }
                )
    checks = part_check_mutations()
    for label, disk, txs in bases():
        for tx in txs:
            parts = _parts(disk, tx)
            for name, part, edit, applies in checks:
                if not applies(parts[part]):
                    continue
                rows.append(
                    {
                        "id": f"{label}/tx{tx}/{name}",
                        "group": "part-mutation",
                        "cbor": mutate(disk, tx, part, edit).hex(),
                    }
                )
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids)), "duplicate case id"
    return rows


def _ask(oracle: SubprocessLedgerOracle, row: dict) -> dict:
    a = oracle.decode_detailed("disk-block", bytes.fromhex(row["cbor"]))
    out = {
        "id": row["id"],
        "group": row["group"],
        "ok": a.ok,
        "error": None if a.ok else a.error,
        "header_hash": a.hash.hex() if a.ok and a.hash else None,
        "cbor_sha256": hashlib.sha256(bytes.fromhex(row["cbor"])).hexdigest(),
    }
    if "txs" in row:
        txids = []
        for t in row["txs"]:
            ta = oracle.decode_detailed("tx", bytes.fromhex(t), era="conway")
            assert ta.ok and ta.hash is not None, (row["id"], ta.error)
            txids.append(ta.hash.hex())
        out["txids"] = txids
    return out


def _dumps(rows: list[dict]) -> str:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--check", action="store_true", help="compare the frozen rows with the oracle")
    args = p.parse_args(argv)
    corpus = cases()
    with SubprocessLedgerOracle() as oracle:
        answers = [_ask(oracle, r) for r in corpus]
    if args.check:
        if OUT.read_text() != _dumps(answers):
            print("frozen Conway block vectors differ from the oracle's answers", file=sys.stderr)
            return 1
        print(f"{len(answers)} rows agree with {DEFAULT_IMAGE}")
        return 0
    iid = require_freezable(image_id(DEFAULT_IMAGE))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT.write_text(_dumps(answers))
    META.write_text(
        json.dumps(
            {
                "image": DEFAULT_IMAGE,
                "image_id": iid,
                "rows": len(answers),
                "generator": "python -m vibe.tools.oracle.conway_block_vectors",
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    print(f"wrote {len(answers)} rows to {OUT.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except LedgerOracleError as e:
        print(e, file=sys.stderr)
        sys.exit(2)
