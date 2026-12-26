"""VNODE-98/97: candidate representations for the hot value types, at 1M instances.

Types (fields as Haskell keeps them; see the report for the Haskell records):

* ``txin``: ``TxIn !TxId !TxIx`` (libs/cardano-ledger-core/src/Cardano/Ledger/TxIn.hs:70-71).
* ``txout``: ``BabbageTxOut`` compact constructors (eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs),
  six fields: constructor tag, compact address, coin, packed multi-asset, datum, script.
* ``credential``: ``Credential`` (libs/cardano-ledger-core/src/Cardano/Ledger/Credential.hs), the account key.
* ``account``: ``ConwayAccountState`` balance, deposit, pool, DRep
  (eras/conway/impl/src/Cardano/Ledger/Conway/State/Account.hs:60-80).
* ``header``: an ImmutableDB secondary-index ``Entry`` (one per block; ouroboros-consensus
  Storage/ImmutableDB/Impl/Index/Secondary.hs), the per-block resident entry.

Candidates: ``tuple``, ``namedtuple``, ``dataclass`` (frozen, slots), ``attrs`` (frozen,
slots), ``msgspec`` (Struct frozen, array_like), ``msgspec_nogc`` (same, gc=False),
``packed`` (a ``bytes`` subclass with ``__slots__ = ()`` and property accessors over the
Haskell byte layout), ``bytes`` (plain ``bytes`` over the same layout, fields read by
module-level functions: a ``bytes`` subclass is a heap type, so CPython gives it a GC
header and tracks every instance; plain ``bytes`` is untracked), ``pycardano`` (the
pycardano fork's class where it has one: since m7.1.4 ``txin`` and ``credential`` are the
fork's lean types as vibe holds them, through ``vibe.cardano.core_types``, which loads
libsecp256k1 through uplc, so set ``PYSECP_SO`` if it is not on the library path;
``txout`` is the facade's ``TxOut`` since m7.1.8, decoded from the output's wire bytes as
vibe holds a transaction's outputs, original bytes included), ``pydantic`` (reference
row only, if importable).

Every (type, candidate) runs in a fresh interpreter. Memory: RSS delta of building N
instances from the wire bytes (no tracemalloc), then the tracemalloc delta of a second
build. Both exclude the source bytes and the list that holds the instances.
tracemalloc reports the bytes *requested*; pymalloc hands out blocks rounded up to 16
bytes, so ``footprint_bytes_per_instance`` (from a tracemalloc snapshot of a 200k
build, every allocation rounded up to 16) is the allocator's real cost. The GC columns
count the instances' cyclic-GC-tracked objects and time one full ``gc.collect()`` with
all N instances alive (what every full collection costs the node while they are
resident).

Run::

    uv run --group benchmark python benchmarks/value_types/value_types.py --db <haskell db dir> [-n 1000000]
"""

from __future__ import annotations

import argparse
import collections
import gc
import operator
import os
import random
import sys
import tempfile
import time
import tracemalloc
from dataclasses import make_dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent

from _common import (  # noqa: E402
    best_ns,
    emit,
    peak_rss_bytes,
    rss_bytes,
    run_child,
    write_results,
)
from _mempack import _datum, _sbs, read_tx_out, tx_out_coin, write_tx_out  # noqa: E402
from _preview_db import (  # noqa: E402
    chunk_numbers,
    db_path,
    iter_tables,
    latest_snapshot,
)

TYPES = ("txin", "txout", "credential", "account", "header")
CANDIDATES = (
    "tuple",
    "namedtuple",
    "dataclass",
    "attrs",
    "msgspec",
    "msgspec_nogc",
    "packed",
    "bytes",
    "pycardano",
    "pydantic",
)

FIELDS = {
    "txin": ("tx_id", "index"),
    "txout": ("tag", "address", "coin", "multi_asset", "datum", "script"),
    "credential": ("tag", "hash"),
    "account": ("balance", "deposit", "pool", "drep"),
    "header": ("block_offset", "header_offset", "header_size", "checksum", "hash", "slot"),
}
HOT_FIELD = {
    "txin": "index",
    "txout": "coin",
    "credential": "hash",
    "account": "balance",
    "header": "slot",
}
KEY_TYPES = {"txin", "credential"}


# -- real data -------------------------------------------------------------------


def _load_tables(db: Path, n: int, part: str) -> list[bytes]:
    out = []
    for k, v in iter_tables(latest_snapshot(db)):
        out.append(bytes(k if part == "k" else v))
        if len(out) >= n:
            break
    return out


def _account_shapes(db: Path) -> list[tuple]:
    """(balance, deposit, has_pool, drep_kind) of every account in the snapshot."""
    from vibe.cardano.serialization import legacy_cbor

    state = legacy_cbor.loads((latest_snapshot(db) / "state").read_bytes())
    nes = state[1][0][-1][1][1][1]
    dstate = nes[3][1][0][2]
    shapes = []
    for (_tag, _h), v in dstate[0][0].items():
        bal, dep = v[0][0] if v[0] else (0, 0)
        drep = v[3][0][0] if v[3] else None
        shapes.append((bal, dep, bool(v[2]), drep))
    return shapes


def load_wire(kind: str, db: Path, n: int) -> list[bytes]:
    """N wire values: the Haskell byte layout of each type (MemPack, packed record or
    secondary-index entry), taken from (or, for accounts, sampled from) real data.
    """
    if kind == "txin":
        return _load_tables(db, n, "k")
    if kind == "txout":
        return _load_tables(db, n, "v")
    if kind == "header":
        out: list[bytes] = []
        for c in reversed(chunk_numbers(db)):
            sec = (db / "immutable" / f"{c:05d}.secondary").read_bytes()
            out.extend(sec[j : j + 56] for j in range(0, len(sec), 56))
            if len(out) >= n:
                break
        return out[:n]
    rng = random.Random(20261222)
    shapes = _account_shapes(db)
    if kind == "credential":
        tags = [
            0 if s else 1 for s in (rng.random() < 0.845 for _ in range(n))
        ]  # preview key/script mix
        return [bytes([t]) + rng.randbytes(28) for t in tags]
    pools = [rng.randbytes(28) for _ in range(3000)]
    dreps = [rng.randbytes(28) for _ in range(1500)]
    out = []
    for _ in range(n):
        bal, dep, has_pool, drep = rng.choice(shapes)
        out.append(
            pack_account(
                bal,
                dep,
                rng.choice(pools) if has_pool else None,
                None if drep is None else (drep, rng.choice(dreps) if drep in (0, 1) else None),
            )
        )
    return out


# -- the Haskell byte layouts behind the packed candidate ------------------------


def parse_txin(w: bytes) -> tuple:
    return (w[:32], int.from_bytes(w[32:34], "little"))


def unparse_txin(f: tuple) -> bytes:
    return f[0] + f[1].to_bytes(2, "little")


def parse_cred(w: bytes) -> tuple:
    return (w[0], w[1:29])


def unparse_cred(f: tuple) -> bytes:
    return bytes([f[0]]) + f[1]


def pack_account(balance: int, deposit: int, pool: bytes | None, drep: tuple | None) -> bytes:
    """Fixed 75-byte record: balance u64, deposit u64, pool flag + 28, DRep kind + 28.

    DRep kind 0 key / 1 script / 2 always-abstain / 3 no-confidence (the CBOR tags of
    ``DRep``, libs/cardano-ledger-core/src/Cardano/Ledger/DRep.hs); 0xFF for none.
    """
    return (
        balance.to_bytes(8, "little")
        + deposit.to_bytes(8, "little")
        + (b"\x01" + pool if pool is not None else b"\x00" + bytes(28))
        + (bytes([drep[0]]) + (drep[1] or bytes(28)) if drep is not None else b"\xff" + bytes(28))
    )


def parse_account(w: bytes) -> tuple:
    pool = w[17:45] if w[16] else None
    k = w[45]
    drep = None if k == 0xFF else (k, w[46:74] if k in (0, 1) else None)
    return (int.from_bytes(w[0:8], "little"), int.from_bytes(w[8:16], "little"), pool, drep)


def unparse_account(f: tuple) -> bytes:
    return pack_account(*f)


def parse_header(w: bytes) -> tuple:
    return (
        int.from_bytes(w[0:8], "big"),
        int.from_bytes(w[8:10], "big"),
        int.from_bytes(w[10:12], "big"),
        int.from_bytes(w[12:16], "big"),
        w[16:48],
        int.from_bytes(w[48:56], "big"),
    )


def unparse_header(f: tuple) -> bytes:
    return (
        f[0].to_bytes(8, "big")
        + f[1].to_bytes(2, "big")
        + f[2].to_bytes(2, "big")
        + f[3].to_bytes(4, "big")
        + f[4]
        + f[5].to_bytes(8, "big")
    )


PARSE = {
    "txin": parse_txin,
    "txout": lambda w: tuple(read_tx_out(w)),
    "credential": parse_cred,
    "account": parse_account,
    "header": parse_header,
}
UNPARSE = {
    "txin": unparse_txin,
    "txout": write_tx_out,
    "credential": unparse_cred,
    "account": unparse_account,
    "header": unparse_header,
}

# Packed accessors: property per field, computed from the bytes.
PACKED_ACCESSORS: dict[str, dict[str, Any]] = {
    "txin": {
        "tx_id": lambda s: s[:32],
        "index": lambda s: int.from_bytes(s[32:34], "little"),
    },
    "txout": {
        "tag": lambda s: s[0],
        "address": lambda s: read_tx_out(s).address,
        "coin": tx_out_coin,
        "multi_asset": lambda s: read_tx_out(s).multi_asset,
        "datum": lambda s: read_tx_out(s).datum,
        "script": lambda s: read_tx_out(s).script,
    },
    "credential": {"tag": lambda s: s[0], "hash": lambda s: s[1:29]},
    "account": {
        "balance": lambda s: int.from_bytes(s[0:8], "little"),
        "deposit": lambda s: int.from_bytes(s[8:16], "little"),
        "pool": lambda s: s[17:45] if s[16] else None,
        "drep": lambda s: parse_account(s)[3],
    },
    "header": {
        "block_offset": lambda s: int.from_bytes(s[0:8], "big"),
        "header_offset": lambda s: int.from_bytes(s[8:10], "big"),
        "header_size": lambda s: int.from_bytes(s[10:12], "big"),
        "checksum": lambda s: int.from_bytes(s[12:16], "big"),
        "hash": lambda s: s[16:48],
        "slot": lambda s: int.from_bytes(s[48:56], "big"),
    },
}


# -- CBOR round trips (vibe.cardano.binary decoder, legacy_cbor encoder: decision B2) --


def _cbor_codec(kind: str):
    """(encode fields -> CBOR, decode CBOR -> fields) or None where CBOR does not apply.

    txin ``[txid, ix]`` (TxIn.hs:124-136); credential ``[tag, hash]`` (Credential.hs);
    account ``[balance, deposit, pool / null, drep / null]`` (Conway/State/Account.hs:127-134).
    """
    if kind not in ("txin", "credential", "account"):
        return None
    from vibe.cardano.binary.decoder import VersionedDecoder, decode_null_maybe
    from vibe.cardano.binary.decoding import mk_version
    from vibe.cardano.serialization import legacy_cbor

    v = mk_version(10)
    dumps = legacy_cbor.dumps

    if kind == "txin":

        def enc(f):
            return dumps([f[0], f[1]])

        def dec(b):
            d = VersionedDecoder(b, v)
            d.decode_list_len_of(2)
            return (d.decode_bytes(), d.decode_word16())

    elif kind == "credential":

        def enc(f):
            return dumps([f[0], f[1]])

        def dec(b):
            d = VersionedDecoder(b, v)
            d.decode_list_len_of(2)
            return (d.decode_word8(), d.decode_bytes())

    else:

        def _drep_enc(dr):
            if dr is None:
                return None
            return [dr[0], dr[1]] if dr[0] in (0, 1) else [dr[0]]

        def enc(f):
            return dumps([f[0], f[1], f[2], _drep_enc(f[3])])

        def _drep(d):
            n = d.decode_list_len()
            k = d.decode_word8()
            return (k, d.decode_bytes() if n == 2 else None)

        def dec(b):
            d = VersionedDecoder(b, v)
            d.decode_list_len_of(4)
            return (
                d.decode_word64(),
                d.decode_word64(),
                decode_null_maybe(d, lambda d: d.decode_bytes()),
                decode_null_maybe(d, _drep),
            )

    return enc, dec


# -- candidate classes -------------------------------------------------------------


def _tuple_ctor(arity: int):
    names = ", ".join(f"a{i}" for i in range(arity))
    return eval(f"lambda {names}: ({names},)")  # noqa: S307 - fixed, generated source


def build_candidate(kind: str, cand: str):
    """(construct(*fields), from_wire(w), to_fields(obj), hot accessor, note)."""
    fields = FIELDS[kind]
    parse = PARSE[kind]
    getter = operator.attrgetter(*fields)
    name = f"{kind.capitalize()}_{cand}"
    note = ""
    if cand == "tuple":
        mk = _tuple_ctor(len(fields))
        return mk, lambda w: mk(*parse(w)), lambda o: o, f"[{fields.index(HOT_FIELD[kind])}]", note
    if cand == "namedtuple":
        cls = collections.namedtuple(name, fields)
    elif cand == "dataclass":
        cls = make_dataclass(name, fields, frozen=True, slots=True)
    elif cand == "attrs":
        import attrs

        cls = attrs.make_class(name, {f: attrs.field() for f in fields}, frozen=True, slots=True)
    elif cand in ("msgspec", "msgspec_nogc"):
        import msgspec

        cls = msgspec.defstruct(
            name, list(fields), frozen=True, array_like=True, gc=(cand == "msgspec")
        )
    elif cand == "pydantic":
        import pydantic

        cls = pydantic.create_model(
            name, __config__=pydantic.ConfigDict(frozen=True), **{f: (Any, ...) for f in fields}
        )
        return (
            lambda *a: cls(**dict(zip(fields, a, strict=True))),
            lambda w: cls(**dict(zip(fields, parse(w), strict=True))),
            getter,
            "." + HOT_FIELD[kind],
            "validation on (field type Any)",
        )
    elif cand == "packed":
        ns: dict[str, Any] = {"__slots__": ()}
        for f, fn in PACKED_ACCESSORS[kind].items():
            ns[f] = property(fn)
        cls = type(name, (bytes,), ns)
        unparse = UNPARSE[kind]
        return (
            lambda *a: cls(unparse(a)),
            cls,
            getter,
            "." + HOT_FIELD[kind],
            "bytes subclass over the Haskell byte layout",
        )
    elif cand == "bytes":
        acc = PACKED_ACCESSORS[kind]
        unparse = UNPARSE[kind]
        hot_fn = acc[HOT_FIELD[kind]]
        return (
            lambda *a: unparse(a),
            # a fresh copy, as a slice out of a larger buffer (a table file, a block) gives
            lambda w: memoryview(w).tobytes(),
            lambda o: tuple(f(o) for f in acc.values()),
            ("FN(o)", hot_fn),
            "plain bytes over the Haskell byte layout; fields by function",
        )
    elif cand == "pycardano":
        return _pycardano(kind)
    else:
        raise ValueError(cand)
    return cls, lambda w: cls(*parse(w)), getter, "." + HOT_FIELD[kind], note


def _cbor_head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, width in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * width):
            return bytes([major << 5 | ai]) + n.to_bytes(width, "big")
    raise ValueError(n)


def _cbor_bytes(b: bytes) -> bytes:
    return _cbor_head(2, len(b)) + b


def _wire_tx_out(address, coin, multi_asset, datum_hash, inline_datum, script) -> bytes:
    """The Conway map-form output (``{0: addr, 1: value, ? 2: datum, ? 3: script}``)."""
    value = _cbor_head(0, coin)
    if multi_asset:
        ma = _cbor_head(5, len(multi_asset))
        for pid, assets in sorted(multi_asset.items()):
            ma += _cbor_bytes(pid) + _cbor_head(5, len(assets))
            for name, q in sorted(assets.items()):
                ma += _cbor_bytes(name) + _cbor_head(0, q)
        value = b"\x82" + value + ma
    fields = [b"\x00" + _cbor_bytes(address), b"\x01" + value]
    if datum_hash is not None:
        fields.append(b"\x02\x82\x00" + _cbor_bytes(datum_hash))
    elif inline_datum is not None:
        fields.append(b"\x02\x82\x01\xd8\x18" + _cbor_bytes(inline_datum))
    if script is not None:  # MemPack AlonzoScript: 0 native, or 1 and the language
        if script[0] == 0:
            inner = b"\x82\x00" + _sbs(script, 1)[0]
        else:
            inner = b"\x82" + _cbor_head(0, script[1] + 1) + _cbor_bytes(_sbs(script, 2)[0])
        fields.append(b"\x03\xd8\x18" + _cbor_bytes(inner))
    return _cbor_head(5, len(fields)) + b"".join(fields)


def _pycardano(kind: str):
    if kind == "txin":
        from vibe.cardano.core_types import TxIn
        from vibe.cardano.ledger.core.tx_in import tx_in_id_bytes

        return (
            TxIn,
            lambda w: TxIn(w[:32], int.from_bytes(w[32:34], "little")),
            lambda o: (tx_in_id_bytes(o), o.index),
            ".index",
            "TxIn (the fork's TransactionInput, vibe.cardano.core_types)",
        )
    if kind == "credential":
        from vibe.cardano.ledger.core.credential import (
            credential_hash,
            is_script_hash_obj,
            key_hash_obj,
            script_hash_obj,
        )

        def mk(tag, h):
            return key_hash_obj(h) if tag == 0 else script_hash_obj(h)

        return (
            mk,
            lambda w: mk(w[0], w[1:29]),
            lambda o: (int(is_script_hash_obj(o)), credential_hash(o)),
            ".credential",
            "Credential (the fork's StakeCredential, vibe.cardano.core_types)",
        )
    if kind == "txout":
        from _mempack import address28, unpack_multi_asset

        from vibe.cardano.core_types import TxOut

        def mk(tag, address, coin, ma, datum, script):
            raw = address28(address) if tag in (2, 3) else address
            dh = datum if tag == 1 else None
            if tag == 3:  # DataHash32: four native-order Word64s (Alonzo/TxOut.hs:287-293)
                dh = b"".join(
                    int.from_bytes(datum[i : i + 8], "little").to_bytes(8, "big")
                    for i in range(0, 32, 8)
                )
            inline = datum if tag == 4 else None
            if tag == 5:  # the packed Datum: 0 none, 1 hash, 2 inline BinaryData
                body = _datum(datum, 0)[0]
                dh, inline = (body, None) if datum[0] == 1 else (None, body)
            ma_map = unpack_multi_asset(ma) if ma is not None else None
            wire = _wire_tx_out(raw, coin, ma_map, dh, inline, script)
            return TxOut.from_cbor(wire, protocol_version=9)

        return (
            mk,
            lambda w: mk(*read_tx_out(w)),
            None,
            ".amount",
            "TxOut (the fork's TransactionOutput, vibe.cardano.core_types), decoded from "
            "its wire bytes at version 9; address and multi-asset expanded",
        )
    return None


# -- child -------------------------------------------------------------------------


def write_wire(wire: list[bytes], path: Path) -> None:
    """Length-prefixed records, so a child can load them without decoding garbage."""
    with path.open("wb") as f:
        for w in wire:
            f.write(len(w).to_bytes(4, "little"))
            f.write(w)


def read_wire(path: Path) -> list[bytes]:
    data = path.read_bytes()  # one large allocation, returned to the OS on release
    out, i = [], 0
    while i < len(data):
        n = int.from_bytes(data[i : i + 4], "little")
        out.append(data[i + 4 : i + 4 + n])
        i += 4 + n
    del data
    return out


def child(kind: str, cand: str, n_time: int, wire_path: Path) -> dict:
    built = build_candidate(kind, cand)
    if built is None:
        return {"type": kind, "candidate": cand, "skipped": "no such type in this library"}
    mk, from_wire, to_fields, hot, note = built
    wire = read_wire(wire_path)
    gc.collect()
    n = len(wire)
    parse = PARSE[kind]
    res: dict[str, Any] = {"type": kind, "candidate": cand, "n": n, "note": note}

    # 1. RSS delta, no tracemalloc
    out: list[Any] = [None] * n
    gc.collect()
    r0 = rss_bytes()
    p0 = peak_rss_bytes()
    for i, w in enumerate(wire):
        out[i] = from_wire(w)
    gc.collect()
    r1 = rss_bytes()
    res["rss_bytes_per_instance"] = round((r1 - r0) / n, 1)
    res["peak_rss_mb"] = round(max(peak_rss_bytes(), p0) / 2**20, 1)
    del out
    gc.collect()

    # 2. tracemalloc delta
    out = [None] * n
    gc.collect()
    tracemalloc.start()
    t0 = tracemalloc.get_traced_memory()[0]
    for i, w in enumerate(wire):
        out[i] = from_wire(w)
    t1 = tracemalloc.get_traced_memory()[0]
    tracemalloc.stop()
    res["traced_bytes_per_instance"] = round((t1 - t0) / n, 1)
    res["sys_getsizeof_shell"] = sys.getsizeof(out[0])

    # 2b. allocator footprint: every traced block rounded up to pymalloc's 16-byte
    # alignment (blocks over 512 B go to the system malloc, which also rounds to 16 here)
    m_fp = min(200_000, n)
    fp_out: list[Any] = [None] * m_fp
    gc.collect()
    tracemalloc.start()
    for i in range(m_fp):
        fp_out[i] = from_wire(wire[i])
    snap = tracemalloc.take_snapshot()
    tracemalloc.stop()
    req = fp = 0
    for t in snap.traces:
        req += t.size
        fp += (t.size + 15) & ~15
    del snap, fp_out
    res["footprint_bytes_per_instance"] = round(fp / m_fp, 1)
    res["footprint_sample_requested_bytes_per_instance"] = round(req / m_fp, 1)

    # 2c. cyclic GC: tracked objects per instance and one full collection's cost
    del out
    gc.collect()
    tracked0 = len(gc.get_objects())
    t_gc0 = time.perf_counter_ns()
    gc.collect()
    gc_base_ns = time.perf_counter_ns() - t_gc0
    out = [from_wire(w) for w in wire]
    gc.collect()
    res["gc_tracked_per_instance"] = round((len(gc.get_objects()) - tracked0 - 1) / n, 2)
    t_gc0 = time.perf_counter_ns()
    gc.collect()
    res["gc_full_collect_ms"] = round((time.perf_counter_ns() - t_gc0) / 1e6, 1)
    res["gc_full_collect_ms_empty"] = round(gc_base_ns / 1e6, 1)

    # 3. timings on a subset
    m = min(n_time, n)
    sub = wire[:m]
    fields = [parse(w) for w in sub]
    res["construct_from_fields_ns"] = best_ns(lambda: [mk(*f) for f in fields], m)
    res["construct_from_wire_ns"] = best_ns(lambda: [from_wire(w) for w in sub], m)
    objs = out[:m]
    if isinstance(hot, tuple):  # ("FN(o)", accessor function)
        code = compile(f"for o in objs: x = {hot[0]}", "<access>", "exec")
        env = {"objs": objs, "FN": hot[1]}
    else:
        code = compile(f"for o in objs: x = o{hot}", "<access>", "exec")
        env = {"objs": objs}
    res["field_access_ns"] = best_ns(lambda: exec(code, env), m)
    res["hot_field"] = HOT_FIELD[kind]

    # 4. dict keys (hash + eq): build, then look up with equal but distinct objects
    if kind in KEY_TYPES:
        try:
            other = [from_wire(bytes(w)) for w in sub]
            res["dict_insert_ns"] = best_ns(lambda: {o: None for o in objs}, m)
            d = {o: None for o in objs}
            res["dict_lookup_ns"] = best_ns(lambda: [d[o] for o in other], m)
        except TypeError as e:
            res["dict_insert_ns"] = f"unhashable: {e}"

    # 5. round trips
    unparse = UNPARSE[kind]
    if to_fields is not None:
        ok = all(unparse(tuple(to_fields(o))) == w for o, w in zip(objs[:1000], sub, strict=False))
        res["layout_roundtrip_ok"] = ok
        res["layout_roundtrip_ns"] = best_ns(
            lambda: [unparse(tuple(to_fields(from_wire(w)))) for w in sub], m
        )
        codec = _cbor_codec(kind)
        if codec is not None:
            enc, dec = codec
            cb = [enc(f) for f in fields]
            ok = all(enc(tuple(to_fields(mk(*dec(b))))) == b for b in cb[:1000])
            res["cbor_roundtrip_ok"] = ok
            res["cbor_roundtrip_ns"] = best_ns(
                lambda: [enc(tuple(to_fields(mk(*dec(b))))) for b in cb], m
            )
    return res


SPREAD_KEYS = (
    "traced_bytes_per_instance",
    "footprint_bytes_per_instance",
    "rss_bytes_per_instance",
    "construct_from_wire_ns",
    "field_access_ns",
    "dict_lookup_ns",
    "gc_full_collect_ms",
)


def _median_row(runs: list[dict]) -> dict:
    """Median of every numeric field over the runs, with [min, max] of the key ones."""
    import statistics

    ok = [r for r in runs if "skipped" not in r and "error" not in r]
    if not ok:
        return runs[0]
    row = dict(ok[0])
    for k, v in ok[0].items():
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            vals = [r[k] for r in ok if isinstance(r.get(k), (int, float))]
            row[k] = round(statistics.median(vals), 1)
    row["runs"] = len(ok)
    row["spread"] = {
        k: [min(r[k] for r in ok), max(r[k] for r in ok)]
        for k in SPREAD_KEYS
        if all(isinstance(r.get(k), (int, float)) for r in ok)
    }
    return row


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db")
    ap.add_argument("-n", type=int, default=1_000_000)
    ap.add_argument("--time-n", type=int, default=200_000)
    ap.add_argument("--types", default=",".join(TYPES))
    ap.add_argument("--candidates", default=",".join(CANDIDATES))
    ap.add_argument(
        "--runs", type=int, default=3, help="fresh interpreters per (type, candidate); median kept"
    )
    ap.add_argument("--child", nargs=3, metavar=("TYPE", "CANDIDATE", "WIRE_FILE"))
    a = ap.parse_args()
    if a.child:
        try:
            emit(child(a.child[0], a.child[1], a.time_n, Path(a.child[2])))
        except ImportError as e:
            emit({"type": a.child[0], "candidate": a.child[1], "skipped": f"not importable: {e}"})
        return
    db = db_path(a.db)
    rows = []
    tmp = tempfile.TemporaryDirectory(prefix="vibe-bench-")
    for kind in a.types.split(","):
        wire_path = Path(tmp.name) / f"{kind}.bin"
        write_wire(load_wire(kind, db, a.n), wire_path)
        for cand in a.candidates.split(","):
            runs = [
                run_child(Path(__file__), [kind, cand, str(wire_path), "--time-n", str(a.time_n)])
                for _ in range(a.runs)
            ]
            r = _median_row(runs)
            r.setdefault("type", kind)
            r.setdefault("candidate", cand)
            rows.append(r)
            print(
                f"{kind:10s} {cand:13s} "
                + " ".join(
                    f"{k}={r[k]}"
                    for k in (
                        "traced_bytes_per_instance",
                        "footprint_bytes_per_instance",
                        "rss_bytes_per_instance",
                        "gc_tracked_per_instance",
                        "gc_full_collect_ms",
                        "construct_from_wire_ns",
                        "field_access_ns",
                        "dict_lookup_ns",
                        "cbor_roundtrip_ns",
                        "skipped",
                        "error",
                    )
                    if k in r
                ),
                flush=True,
            )
    path = write_results(
        "value_types",
        {
            "n": a.n,
            "time_n": a.time_n,
            "runs": a.runs,
            "source": "a preview Haskell node db (read-only)",
            "rows": rows,
        },
    )
    print(path)


if __name__ == "__main__":
    os.environ.setdefault("PYTHONHASHSEED", "0")
    main()
