"""Differential fuzz of ``decode_term`` against the 11.2.4 ledger oracle's ``decodeTerm``.

The differential half of ``test_reader_robustness.py``: the same kind of byte
soup, plus structured items built with non-canonical heads and the cborg-only
forms (one-byte bignum tags, ``0xf8`` below 32, half floats, indefinite
strings), plus byte mutations of the CBOR goldens vendored from
ouroboros-consensus and cardano-ledger. Every input goes to the oracle's
``decode_primitive`` endpoint with the ``term`` decoder
(``decodeFullDecoder version label decodeTerm``, cardano-ledger-binary
``Decoding.hs:109-127``), in one batch, and vibe must give the same verdict:
the same ``Term`` (compared as the oracle's JSON), ``Leftover``, or the same
``DeserialiseFailure`` down to its byte offset and cborg's message (compared
as the oracle's ``show`` text, ``DeserialiseFailure 10 "end of input"``).
Comparing the offset is what catches a reader that fails at the right token
but at the wrong byte, such as a definite string cut short in its payload
(cborg fails after the head, cbor2 at the head's start); the structured
generator makes such strings on purpose. ``skip_term`` (``decode_term`` with
``build=False``) must give the same verdict, ``ok`` where the oracle returns a
term (M7.1.1: it once accepted an indefinite map with a dangling key).

Needs the oracle image (infra/ledger-oracle), so ``oracle``: skipped without
it. Deterministic for a given seed (Antithesis-friendly). The batch size and
seed default to 3,000 and 20261222; set ``VIBE_ORACLE_FUZZ_N`` and
``VIBE_ORACLE_FUZZ_SEED`` for a fresh, larger batch (m7.1.1c ran 30,000).
"""

from __future__ import annotations

import json
import math
import os
import random
import subprocess
from pathlib import Path

import pytest

from vibe.cardano.binary.decoding import (
    DecoderErrorDeserialiseFailure,
    DecoderErrorLeftover,
    Version,
    decode_full_decoder,
)
from vibe.cardano.binary.term import Term, TermKind
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, default_command, image_available

pytestmark = [pytest.mark.serialization, pytest.mark.oracle]

ROOT = Path(__file__).resolve().parents[4]
SEED_DIRS = (
    ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano",
    ROOT / "vendor/cardano-ledger/eras",
)
N = int(os.environ.get("VIBE_ORACLE_FUZZ_N", "3000"))
SEED = int(os.environ.get("VIBE_ORACLE_FUZZ_SEED", "20261222"))
VERSIONS = (1, 2, 9, 12)

FAIL, LEFTOVER = "DeserialiseFailure", "Leftover"


# ---------------------------------------------------------------------------
# Verdicts in the oracle's JSON vocabulary (LedgerOracle/Primitive.hs termJson)
# ---------------------------------------------------------------------------


def _json(v: object) -> object:
    if isinstance(v, Term):
        value = v.value
        if v.kind is TermKind.BYTES_I or v.kind is TermKind.STRING_I:
            # termJson shows a lazy string's content (BSL.toStrict), not its chunks.
            value = (b"" if v.kind is TermKind.BYTES_I else "").join(value)  # type: ignore[arg-type]
        return {"term": v.kind.value, "value": _json(value)}
    if isinstance(v, bytes):
        return {"bytes": v.hex()}
    if isinstance(v, tuple | list):
        return [_json(x) for x in v]
    if isinstance(v, float):
        if math.isnan(v):
            return "nan"
        if math.isinf(v):
            return {"float": "inf" if v > 0 else "-inf"}
    return v


def _same(a: object, b: object) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, float) or isinstance(b, float):
        # aeson prints a Double with its shortest digits, which may read back as an int.
        return isinstance(a, int | float) and isinstance(b, int | float) and float(a) == float(b)
    return a == b


def _vibe(data: bytes, version: int, skip: bool = False) -> object:
    """The verdict vibe gives; with ``skip``, ``skip_term``'s (``"ok"`` where it accepts)."""
    run = (lambda d: d.skip_term()) if skip else (lambda d: d.decode_term())
    try:
        t = decode_full_decoder(Version(version), "fuzz", run, data)
    except DecoderErrorDeserialiseFailure as e:
        # Haskell's ``show`` of the failure; the messages are ASCII, so JSON
        # string quoting is the same as ``show``'s.
        return f"{FAIL} {e.offset} {json.dumps(e.message)}"
    except DecoderErrorLeftover:
        return LEFTOVER
    return "ok" if skip else json.loads(json.dumps(_json(t)))


# ---------------------------------------------------------------------------
# Generators
# ---------------------------------------------------------------------------

_ALPHABET = (b"\x9f", b"\xbf", b"\xff", b"\x5f", b"\x7f", b"\xd8\x18", b"\xc2", b"\xc3", b"\xf8")
_RESERVED = (0x1C, 0x1D, 0x1E, 0x1F, 0x3F, 0x5C, 0x7D, 0x9E, 0xBC, 0xDC, 0xDF, 0xFC, 0xFD, 0xFE)


def _soup(rng: random.Random) -> bytes:
    out = []
    for _ in range(rng.randint(0, 40)):
        k = rng.random()
        if k < 0.45:
            out.append(bytes([rng.randrange(256)]))
        elif k < 0.75:
            out.append(rng.choice(_ALPHABET))
        else:
            out.append(rng.randbytes(rng.randint(0, 9)))
    return b"".join(out)


def _head(major: int, n: int, rng: random.Random) -> bytes:
    """A head for argument ``n``, in its shortest form or (40%) any wider one."""
    widths = [
        w
        for w, lim in ((0, 23), (1, 0xFF), (2, 0xFFFF), (4, 2**32 - 1), (8, 2**64 - 1))
        if n <= lim
    ]
    w = widths[0] if rng.random() < 0.6 else rng.choice(widths)
    if w == 0:
        return bytes([major << 5 | n])
    return bytes([major << 5 | {1: 24, 2: 25, 4: 26, 8: 27}[w]]) + n.to_bytes(w, "big")


def _item(rng: random.Random, depth: int = 0) -> bytes:
    k = rng.randrange(16 if depth < 6 else 9)
    if k == 0:
        return _head(
            0, rng.choice([0, 23, 24, 255, 256, 2**32, 2**63, 2**64 - 1, rng.getrandbits(64)]), rng
        )
    if k == 1:
        return _head(
            1, rng.choice([0, 23, 24, 2**63 - 1, 2**63, 2**64 - 1, rng.getrandbits(64)]), rng
        )
    if k == 2:  # bignums: one-byte and wide tag heads, definite/indefinite/non-bytes content
        b = rng.randbytes(rng.randint(0, 12))
        tag = rng.choice([b"\xc2", b"\xc3", b"\xd8\x02", b"\xd8\x03"])
        r = rng.random()
        if r < 0.15:
            return tag + b"\x5f" + _head(2, len(b), rng) + b + b"\xff"
        if r < 0.25:
            return tag + _item(rng, depth + 1)
        return tag + _head(2, len(b), rng) + b
    if k == 3:
        b = rng.randbytes(rng.randint(0, 12))
        return _head(2, len(b), rng) + b
    if k == 4:  # text, sometimes invalid UTF-8 (lone byte, surrogate, overlong, > U+10FFFF)
        s = rng.choice(["", "a", "\u00e9", "\U0001f600", "abc"]).encode()
        if rng.random() < 0.1:
            s = rng.choice(
                [b"\xc3\x28", b"\xed\xa0\x80", b"\xc0\xaf", b"\xf4\x90\x80\x80", b"\xff"]
            )
        return _head(3, len(s), rng) + s
    if k == 5:
        f = rng.choice([b"\xf9", b"\xfa", b"\xfb"])
        return f + rng.randbytes({b"\xf9": 2, b"\xfa": 4, b"\xfb": 8}[f])
    if k == 6:
        return rng.choice([b"\xf4", b"\xf5", b"\xf6", b"\xf7", bytes([0xE0 + rng.randrange(20)])])
    if k == 7:  # 0xf8 with any byte: cborg takes all of them, RFC 8949 not those below 32
        return b"\xf8" + bytes([rng.randrange(256)])
    if k == 8:  # indefinite strings with (mostly) well-typed chunks
        chunks = [rng.randbytes(rng.randint(0, 4)) for _ in range(rng.randint(0, 3))]
        if rng.random() < 0.5:
            return b"\x5f" + b"".join(_head(2, len(c), rng) + c for c in chunks) + b"\xff"
        return (
            b"\x7f"
            + b"".join(_head(3, 2 * len(c), rng) + c.hex().encode() for c in chunks)
            + b"\xff"
        )
    if k in (9, 10):
        n = rng.randint(0, 4)
        body = b"".join(_item(rng, depth + 1) for _ in range(n))
        return b"\x9f" + body + b"\xff" if rng.random() < 0.3 else _head(4, n, rng) + body
    if k in (11, 12):
        n = rng.randint(0, 3)
        body = b"".join(_item(rng, depth + 1) + _item(rng, depth + 1) for _ in range(n))
        return b"\xbf" + body + b"\xff" if rng.random() < 0.3 else _head(5, n, rng) + body
    if k == 13:
        tag = rng.choice([0, 1, 2, 3, 24, 30, 121, 258, 1280, 2**32, rng.getrandbits(64)])
        return _head(6, tag, rng) + _item(rng, depth + 1)
    if k == 14:
        return bytes([rng.choice(_RESERVED + (0xFF,))])
    return _item(rng, depth + 1)


def _short_string(rng: random.Random) -> bytes:
    """A definite byte or text string cut short in its head or its payload.

    Sometimes as an indefinite string's chunk, a bignum's byte string, or the
    last element of an array or tag, so the failing token is not at offset 0.
    """
    major = rng.choice((2, 3))
    n = rng.randint(1, 40)
    payload = rng.randbytes(n) if major == 2 else ("x" * n).encode()
    s = _head(major, n, rng) + payload
    s = s[: rng.randrange(len(s))]
    wrap = rng.random()
    if wrap < 0.15:
        return bytes([0x5F if major == 2 else 0x7F]) + s
    if wrap < 0.25 and major == 2:
        return rng.choice((b"\xc2", b"\xc3")) + s
    if wrap < 0.45:
        return _head(4, rng.randint(1, 3), rng) + _item(rng, 6) + s
    if wrap < 0.55:
        return _head(6, rng.choice((24, 2**32, rng.getrandbits(64))), rng) + s
    return s


def _structured(rng: random.Random) -> bytes:
    r = rng.random()
    if r < 0.12:
        return _short_string(rng)
    b = _item(rng)
    if r < 0.17:
        return b[: rng.randint(0, len(b))]
    if r < 0.20:
        return b + _item(rng)
    return b


def _mutated(rng: random.Random, seeds: list[bytes]) -> bytes:
    b = bytearray(rng.choice(seeds))
    if len(b) > 4096 and rng.random() < 0.3:
        start = rng.randrange(len(b) - 4096)
        b = b[start : start + 4096]
    for _ in range(rng.randint(1, 4)):
        if not b:
            break
        op, i = rng.random(), rng.randrange(len(b))
        if op < 0.5:
            b[i] = rng.randrange(256)
        elif op < 0.7:
            del b[i]
        elif op < 0.9:
            b.insert(i, rng.randrange(256))
        else:
            del b[i:]
    return bytes(b)


def _golden_seeds() -> list[bytes]:
    """Binary CBOR goldens whose first item is an array, map or tag."""
    out = []
    for root in SEED_DIRS:
        for p in sorted(root.rglob("*")):
            if p.is_file() and p.suffix in ("", ".cbor", ".bin") and p.stat().st_size < 200_000:
                raw = p.read_bytes()
                if raw and raw[0] >> 5 in (4, 5, 6):
                    out.append(raw)
    return out


def _batch(n: int, seed: int) -> list[tuple[int, bytes]]:
    rng = random.Random(seed)
    seeds = _golden_seeds()
    out = []
    for i in range(n):
        r = i % 3
        if r == 0:
            data = _soup(rng)
        elif r == 1 or not seeds:
            data = _structured(rng)
        else:
            data = _mutated(rng, seeds)
        out.append((rng.choice(VERSIONS), data))
    return out


# ---------------------------------------------------------------------------
# The test
# ---------------------------------------------------------------------------


def test_decode_term_agrees_with_the_oracle() -> None:
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(
            f"ledger oracle image {DEFAULT_IMAGE} is not built (infra/ledger-oracle/README.md)"
        )
    batch = _batch(N, SEED)
    requests = "".join(
        json.dumps(
            {"id": i, "op": "decode_primitive", "decoder": "term", "version": v, "cbor": d.hex()}
        )
        + "\n"
        for i, (v, d) in enumerate(batch)
    )
    proc = subprocess.run(
        default_command(), input=requests.encode(), capture_output=True, check=True
    )
    answers = {a["id"]: a for a in map(json.loads, proc.stdout.splitlines())}
    assert len(answers) == len(batch), proc.stderr[-2000:]
    disagreements = []
    for i, (version, data) in enumerate(batch):
        a = answers[i]
        assert "error" in a or a["ok"], f"the oracle could not answer request {i}: {a}"
        if a["ok"]:
            want = a["value"]
        elif a["error"]["kind"] == FAIL:
            want = a["error"]["text"]
        else:
            want = a["error"]["kind"]
        got = _vibe(data, version)
        if not _same(got, want):
            disagreements.append((i, version, data.hex(), got, want))
        # skip_term must give the same verdict without building the term.
        skipped = _vibe(data, version, skip=True)
        if skipped != (want if isinstance(want, str) else "ok"):
            disagreements.append((i, version, data.hex(), f"skip_term: {skipped}", want))
    assert disagreements == [], f"{len(disagreements)} of {N} (seed {SEED}): {disagreements[:5]}"
