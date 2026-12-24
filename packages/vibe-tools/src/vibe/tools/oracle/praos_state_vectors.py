"""Freeze Haskell's verdicts on mutated ``PraosState`` encodings (plan module m7.3.3).

The ``PraosState`` goldens show only well-formed bytes. These vectors show
which malformed or non-canonical encodings cardano-node 11.2.4 accepts, and
what it decodes them to, by letting the Haskell ledger oracle read a real
LedgerDB snapshot whose ``PraosState`` has been replaced:

1. take the devnet snapshot ``tests/conformance/vectors/ledger/devnet-conway``
   (written by db-analyser 11.2.4);
2. replace the ``PraosState`` bytes inside its ``HeaderState`` telescope
   (``instance Serialise PraosState``,
   vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos.hs:298-337);
3. recompute the snapshot ``checksum``, which is
   ``crcOfConcat (crc state) (crc tables)``: CRC-32 of the decimal text of the
   two CRC-32s (Ouroboros/Consensus/Util/CRC.hs:20-27; checked after decoding,
   V2/InMemory.hs:254-271);
4. ``load_snapshot``: a decode failure is Haskell's rejection (the
   ``DecoderError`` text is kept); on success ``digests`` returns
   ``praos_state_cbor``, Haskell's re-encoding of the state it decoded.

Every row records the mutated bytes, the verdict and Haskell's re-encoding;
the meta records the pinned oracle image ID. Usage (needs the pinned image)::

    python -m vibe.tools.oracle.praos_state_vectors          # write the vectors
    python -m vibe.tools.oracle.praos_state_vectors --check  # compare with the oracle
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import zlib
from pathlib import Path

from vibe.cardano.storage.ledger_db.snapshots import crc_of_concat
from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    LedgerOracleError,
    SubprocessLedgerOracle,
    require_freezable,
)
from vibe.tools.oracle.praos_preview_fixtures import praos_state_span

REPO = Path(__file__).resolve().parents[6]
SNAPSHOT_ROOT = REPO / "tests/conformance/vectors/ledger/devnet-conway"
GOLDEN = REPO / "packages/vibe-cardano/tests/consensus/golden"
OUT = GOLDEN / "praos_state_decode.oracle.jsonl"
META = GOLDEN / "praos_state_decode.oracle.meta.json"


# ---------------------------------------------------------------------------
# Byte-level helpers (no vibe decoder involved: the mutations are spelled out)
# ---------------------------------------------------------------------------


def _head(major: int, value: int, width: int | None = None) -> bytes:
    """A CBOR head; ``width`` forces a non-shortest argument size (1, 2, 4 or 8 bytes)."""
    if width is None:
        if value < 24:
            return bytes([major << 5 | value])
        width = 1 if value < 2**8 else 2 if value < 2**16 else 4 if value < 2**32 else 8
    ai = {1: 24, 2: 25, 4: 26, 8: 27}[width]
    return bytes([major << 5 | ai]) + value.to_bytes(width, "big")


def _uint(v: int, width: int | None = None) -> bytes:
    return _head(0, v, width)


def _bstr(b: bytes) -> bytes:
    return _head(2, len(b)) + b


def _nonce(h: bytes | None) -> bytes:
    return bytes([0x81, 0x00]) if h is None else bytes([0x82, 0x01]) + _bstr(h)


def _state(
    *,
    version: bytes = b"\x00",
    fields: list[bytes],
    outer: bytes = b"\x82",
    inner: bytes | None = None,
) -> bytes:
    inner = _head(4, len(fields)) if inner is None else inner
    return outer + version + inner + b"".join(fields)


def _praos_state_slice(data: bytes) -> tuple[int, int]:
    """``(start, end)`` of the ``PraosState`` in a v1 snapshot ``state`` file."""
    start, end, _, _ = praos_state_span(data)
    return start, end


def cases() -> list[dict]:
    """The mutations, built from the devnet snapshot's own counters and nonces."""
    # Field values of the devnet state (decoded here with plain slicing to stay
    # independent of the decoder under test): slot 1349, three counters, nonces.
    slot = 1349
    k = [bytes.fromhex(x) for x in _devnet_counter_keys()]
    counters_ok = [(k[0], 0), (k[1], 0), (k[2], 0)]
    n = _devnet_nonces()

    def counters(entries: list[tuple[bytes, bytes]], head: bytes | None = None) -> bytes:
        h = _head(5, len(entries)) if head is None else head
        return h + b"".join(kk + vv for kk, vv in entries)

    def std_counters() -> bytes:
        return counters([(_bstr(kk), _uint(v)) for kk, v in counters_ok])

    def nonces(*override: tuple[int, bytes]) -> list[bytes]:
        out = [_nonce(x) for x in n]
        for i, b in override:
            out[i] = b
        return out

    with_slot = bytes([0x82, 0x01]) + _uint(slot)

    def fields(slot_b: bytes = with_slot, ctr: bytes | None = None, ns: list[bytes] | None = None):
        return [slot_b, std_counters() if ctr is None else ctr, *(nonces() if ns is None else ns)]

    c: list[tuple[str, bytes]] = [
        ("control", _state(fields=fields())),
        # decodeVersion / encodeVersion
        ("version_1", _state(version=b"\x01", fields=fields())),
        ("version_word8_nonshortest", _state(version=b"\x18\x00", fields=fields())),
        ("version_256", _state(version=b"\x19\x01\x00", fields=fields())),
        ("versioned_indefinite", b"\x9f" + _state(fields=fields(), outer=b"") + b"\xff"),
        ("versioned_len_3", _state(outer=b"\x83", fields=fields()) + b"\x00"),
        # enforceSize "PraosState" 8
        ("fields_7", _state(fields=fields()[:7])),
        ("fields_9", _state(fields=[*fields(), _nonce(None)])),
        ("fields_indefinite", _state(inner=b"\x9f", fields=[*fields(), b"\xff"])),
        ("fields_len_nonshortest", _state(inner=b"\x98\x08", fields=fields())),
        # WithOrigin SlotNo (generic Serialise)
        ("slot_origin", _state(fields=fields(slot_b=b"\x81\x00"))),
        ("slot_nonshortest", _state(fields=fields(slot_b=b"\x82\x01" + _uint(slot, 8)))),
        ("slot_tag_nonshortest", _state(fields=fields(slot_b=b"\x82\x18\x01" + _uint(slot)))),
        ("slot_origin_with_field", _state(fields=fields(slot_b=b"\x82\x00" + _uint(slot)))),
        ("slot_at_without_field", _state(fields=fields(slot_b=b"\x81\x01"))),
        ("slot_bad_constructor", _state(fields=fields(slot_b=b"\x82\x02" + _uint(slot)))),
        ("slot_empty_list", _state(fields=fields(slot_b=b"\x80"))),
        ("slot_indefinite", _state(fields=fields(slot_b=b"\x9f\x01" + _uint(slot) + b"\xff"))),
        ("slot_bare_uint", _state(fields=fields(slot_b=_uint(slot)))),
        ("slot_max_word64", _state(fields=fields(slot_b=b"\x82\x01" + _uint(2**64 - 1)))),
        ("slot_negative", _state(fields=fields(slot_b=b"\x82\x01\x20"))),
        # Map (KeyHash BlockIssuer) Word64 (decodeMapSkel)
        ("counters_empty", _state(fields=fields(ctr=b"\xa0"))),
        (
            "counters_unsorted",
            _state(
                fields=fields(ctr=counters([(_bstr(k[1]), _uint(0)), (_bstr(k[0]), _uint(0))]))
            ),
        ),
        (
            "counters_duplicate",
            _state(
                fields=fields(ctr=counters([(_bstr(k[0]), _uint(0)), (_bstr(k[0]), _uint(1))]))
            ),
        ),
        (
            "counters_indefinite",
            _state(
                fields=fields(
                    ctr=counters([(_bstr(kk), _uint(v)) for kk, v in counters_ok], head=b"\xbf")
                    + b"\xff"
                )
            ),
        ),
        ("counters_key_27", _state(fields=fields(ctr=counters([(_bstr(k[0][:27]), _uint(0))])))),
        (
            "counters_key_29",
            _state(fields=fields(ctr=counters([(_bstr(k[0] + b"\x00"), _uint(0))]))),
        ),
        (
            "counters_key_indefinite_bytes",
            _state(
                fields=fields(
                    ctr=counters(
                        [(b"\x5f" + _bstr(k[0][:14]) + _bstr(k[0][14:]) + b"\xff", _uint(0))]
                    )
                )
            ),
        ),
        (
            "counters_value_nonshortest",
            _state(fields=fields(ctr=counters([(_bstr(k[0]), _uint(7, 8))]))),
        ),
        (
            "counters_value_max_word64",
            _state(fields=fields(ctr=counters([(_bstr(k[0]), _uint(2**64 - 1))]))),
        ),
        ("counters_value_negative", _state(fields=fields(ctr=counters([(_bstr(k[0]), b"\x20")])))),
        (
            "counters_value_bignum",
            _state(fields=fields(ctr=counters([(_bstr(k[0]), b"\xc2\x41\x01")]))),
        ),
        ("counters_as_list", _state(fields=fields(ctr=b"\x80"))),
        # Nonce (DecCBOR at the Shelley version)
        ("nonce_neutral_everywhere", _state(fields=fields(ns=[_nonce(None)] * 6))),
        (
            "nonce_indefinite_list",
            _state(
                fields=fields(ns=nonces((0, b"\x9f\x01" + _bstr(n[0] or b"\x00" * 32) + b"\xff")))
            ),
        ),
        ("nonce_neutral_indefinite_list", _state(fields=fields(ns=nonces((3, b"\x9f\x00\xff"))))),
        (
            "nonce_tag_nonshortest",
            _state(fields=fields(ns=nonces((0, b"\x82\x18\x01" + _bstr(n[0] or b"\x00" * 32))))),
        ),
        (
            "nonce_hash_31",
            _state(fields=fields(ns=nonces((0, b"\x82\x01" + _bstr(b"\x11" * 31))))),
        ),
        (
            "nonce_hash_33",
            _state(fields=fields(ns=nonces((0, b"\x82\x01" + _bstr(b"\x11" * 33))))),
        ),
        (
            "nonce_hash_indefinite_bytes",
            _state(
                fields=fields(
                    ns=nonces(
                        (0, b"\x82\x01\x5f" + _bstr(b"\x11" * 16) + _bstr(b"\x11" * 16) + b"\xff")
                    )
                )
            ),
        ),
        ("nonce_tag_2", _state(fields=fields(ns=nonces((0, b"\x81\x02"))))),
        ("nonce_neutral_with_field", _state(fields=fields(ns=nonces((3, b"\x82\x00\x00"))))),
        ("nonce_without_hash", _state(fields=fields(ns=nonces((0, b"\x81\x01"))))),
        ("nonce_empty_list", _state(fields=fields(ns=nonces((0, b"\x80"))))),
    ]
    if c[0][1] != _devnet_state():
        raise AssertionError("the control case must be the snapshot's own PraosState bytes")
    return [{"name": name, "cbor": b.hex()} for name, b in c]


def _devnet_state() -> bytes:
    data = (_snapshot_dir() / "state").read_bytes()
    s, e = _praos_state_slice(data)
    return data[s:e]


def _snapshot_dir() -> Path:
    return next((SNAPSHOT_ROOT / "snapshot").iterdir())


def _devnet_counter_keys() -> list[str]:
    from vibe.cardano.binary.reader import CborReader

    st = _devnet_state()
    r = CborReader(st)
    r.decode_list_len()
    r.decode_word()
    r.decode_list_len()
    r.skip_term()
    keys = []
    for _ in range(r.decode_map_len()):
        keys.append(r.decode_bytes().hex())
        r.decode_word()
    return keys


def _devnet_nonces() -> list[bytes | None]:
    from vibe.cardano.binary.reader import CborReader

    st = _devnet_state()
    r = CborReader(st)
    r.decode_list_len()
    r.decode_word()
    r.decode_list_len()
    r.skip_term()
    r.skip_term()
    out: list[bytes | None] = []
    for _ in range(6):
        if r.decode_list_len() == 1:
            r.decode_word()
            out.append(None)
        else:
            r.decode_word()
            out.append(r.decode_bytes())
    return out


def _mutated_snapshot(work: Path, name: str, praos_state: bytes) -> Path:
    src = _snapshot_dir()
    data = (src / "state").read_bytes()
    s, e = _praos_state_slice(data)
    new = data[:s] + praos_state + data[e:]
    tables = (src / "tables").read_bytes()
    slot = src.name.split("_", 1)[0]
    d = work / f"{slot}_{name}"
    d.mkdir(parents=True)
    (d / "state").write_bytes(new)
    shutil.copy(src / "tables", d / "tables")
    meta = json.loads((src / "meta").read_text())
    crc = crc_of_concat(zlib.crc32(new), zlib.crc32(tables))
    meta["checksum"] = crc
    (d / "meta").write_text(json.dumps(meta))
    return d


def run(image: str = DEFAULT_IMAGE) -> tuple[list[dict], str]:
    """Ask the oracle about every case; returns the rows and the image ID."""
    rows: list[dict] = []
    config = SNAPSHOT_ROOT / "env/configuration.yaml"
    with tempfile.TemporaryDirectory(prefix="vibe-praos-state-") as tmp:
        work = Path(tmp)
        paths = {
            c["name"]: _mutated_snapshot(work, c["name"], bytes.fromhex(c["cbor"]))
            for c in cases()
        }
        with SubprocessLedgerOracle(image=image, mounts=[str(work), str(SNAPSHOT_ROOT)]) as o:
            iid = o.image_id
            for c in cases():
                row = dict(c)
                try:
                    sid = o.load_snapshot(str(paths[c["name"]]), str(config))
                except LedgerOracleError as e:
                    row.update(accepted=False, haskell_reencoding=None, error_text=str(e))
                else:
                    d = o.digests_detailed(sid)
                    row.update(
                        accepted=True,
                        haskell_reencoding=str(d["praos_state_cbor"]),
                        error_text=None,
                    )
                    o.drop_state(sid)
                rows.append(row)
    assert iid is not None
    return rows, iid


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--check", action="store_true", help="compare the frozen vectors with the oracle"
    )
    ap.add_argument("--image", default=DEFAULT_IMAGE)
    args = ap.parse_args(argv)
    rows, iid = run(args.image)
    if args.check:
        frozen = [json.loads(line) for line in OUT.read_text().splitlines()]
        if frozen != rows:
            print("praos_state_decode vectors differ from the oracle", file=sys.stderr)
            return 1
        print(f"{len(rows)} vectors agree with the oracle ({iid})")
        return 0
    require_freezable(iid)
    GOLDEN.mkdir(parents=True, exist_ok=True)
    OUT.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    META.write_text(
        json.dumps(
            {
                "oracle": {"image_id": iid},
                "source_snapshot": str(_snapshot_dir().relative_to(REPO)),
                "cases": len(rows),
                "accepted": sum(r["accepted"] for r in rows),
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    print(f"wrote {len(rows)} vectors ({sum(r['accepted'] for r in rows)} accepted) with {iid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
