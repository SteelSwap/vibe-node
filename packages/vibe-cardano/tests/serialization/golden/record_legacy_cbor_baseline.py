"""Record ``legacy_cbor_main_runtime.jsonl``: what the deployed node's CBOR layer did.

This runs in ``main``'s environment from before module 1.1c, NOT in this repository's
environment: ``cbor2pure`` 5.8.1 (Elder's fork, branch
``fix/cbor2pure-indefinite-roundtrip``, commit ``f59150a``) and pycardano 0.19.2, as
``main``'s ``uv.lock`` pinned them. It cannot share an environment with cbor2 6.

The baseline is the node's *runtime* behaviour, so pycardano is imported first, as
the node always imported it. pycardano 0.19.2 (``pycardano/serialization.py``)
patches cbor2pure on import: it pops tag 258 from ``semantic_decoders`` (a set stays
``CBORTag(258, [...])`` in wire order) and replaces the array decoder so that an
indefinite-length array is an ``IndefiniteFrozenList`` (not a ``list``, and not
encodable by ``cbor2pure.dumps``). Plain cbor2pure, without pycardano, is not what
the node ran.

Recreate the environment and the golden (from the repository root, with the vendor
submodules checked out; on a free-threaded default Python pass a regular 3.14
interpreter to ``uv venv``, as pycardano's dependencies have no free-threaded
wheels)::

    uv venv -p 3.14 /tmp/main-env
    uv pip install -p /tmp/main-env/bin/python pycardano==0.19.2 \\
        "cbor2pure @ git+https://github.com/theeldermillenial/cbor2@f59150a37af8dead546388b2a8e50d47944f6213"
    PYTHONHASHSEED=0 /tmp/main-env/bin/python \\
        packages/vibe-cardano/tests/serialization/golden/record_legacy_cbor_baseline.py .

Rows (each input with ``raw_tags`` off and on):

* ``cbor``: the small inputs (indefinite forms, tags, simple values, random
  structures; the inputs of the earlier plain-cbor2pure golden), with ``outcome``
  if the patched decoder rejects one, else the decoded value (``describe``),
  ``cbor2pure.dumps`` and ``dumps(canonical=True)`` (hex, or ``{"error": class}``), and the same two through
  pycardano's ``default_encoder``, which is how pycardano writes an
  ``IndefiniteFrozenList`` (back indefinite);
* ``path``: every vendored consensus golden and ledger ``.cbor`` file, as SHA-256
  digests of the same things;
* ``error_cbor``: mutations of the small vendored files (up to 512 bytes) and random
  byte strings, with the outcome with ``raw_tags`` off and on (``ok`` or the error's
  classes: ``ValueError``, ``EOFError``, ``TypeError``), for the error-class
  comparison.
"""

from __future__ import annotations

import hashlib
import json
import random
import sys
from pathlib import Path
from typing import Any

sys.setrecursionlimit(100_000)  # the deployment shim's limit

import cbor2pure  # noqa: E402
import pycardano  # noqa: E402,F401  (patches cbor2pure, as in the running node)
from pycardano.serialization import default_encoder  # noqa: E402

GOLDEN = Path(__file__).with_name("legacy_cbor_main_runtime.jsonl")
ERROR_SEED = 20261222
ERROR_MUTATIONS = 3000
ERROR_RANDOM = 2000


def describe(v: Any, key: bool = False, depth: int = 0) -> Any:
    """Type-exact description; ``IAK`` marks an indefinite array in an immutable position."""
    t = type(v).__name__
    if depth > 200:
        return "DEEP"
    if t in ("IndefiniteFrozenList", "IndefiniteArray"):
        return ["IAK" if key else "IA", [describe(x, key, depth + 1) for x in v]]
    if t == "IndefiniteMap":
        return [
            "IM",
            [[describe(k, True, depth + 1), describe(x, key, depth + 1)] for k, x in v.items()],
        ]
    if t == "IndefiniteByteString":
        return ["IB", v.hex(), [c.hex() for c in v.chunks]]
    if t == "IndefiniteTextString":
        return ["IT", str(v), list(v.chunks)]
    if t == "CBORSimpleValue":
        return ["Simple", v.value]
    if t in ("UndefinedType", "undefined_type"):
        return ["undef"]
    if isinstance(v, bool):
        return ["bool", v]
    if isinstance(v, int):
        return ["int", str(v)]
    if isinstance(v, float):
        return ["float", v.hex()]
    if isinstance(v, bytes):
        return ["B", v.hex()]
    if isinstance(v, str):
        return ["S", v]
    if v is None:
        return ["None"]
    if isinstance(v, list):
        return ["L", [describe(x, key, depth + 1) for x in v]]
    if isinstance(v, tuple):
        return ["T", [describe(x, key, depth + 1) for x in v]]
    if t in ("FrozenDict", "frozendict"):
        return [
            "FD",
            [[describe(k, True, depth + 1), describe(x, key, depth + 1)] for k, x in v.items()],
        ]
    if isinstance(v, dict):
        return [
            "D",
            [[describe(k, True, depth + 1), describe(x, key, depth + 1)] for k, x in v.items()],
        ]
    if isinstance(v, set | frozenset):
        return [t, sorted(json.dumps(describe(x, True, depth + 1)) for x in v)]
    if t == "CBORTag":
        return ["Tag", v.tag, describe(v.value, key, depth + 1)]
    return [t, repr(v)]


def error_kind(exc: BaseException) -> list[str]:
    return [
        n for n, c in (("V", ValueError), ("E", EOFError), ("T", TypeError)) if isinstance(exc, c)
    ]


def loads(data: bytes, raw_tags: bool) -> Any:
    return cbor2pure.loads(data, raw_tags=True) if raw_tags else cbor2pure.loads(data)


def encode(v: Any, canonical: bool, pycardano_default: bool) -> str | dict:
    try:
        if pycardano_default:
            return cbor2pure.dumps(v, canonical=canonical, default=default_encoder).hex()
        return cbor2pure.dumps(v, canonical=canonical).hex()
    except Exception as exc:
        return {"error": type(exc).__name__}


def sha(x: Any) -> Any:
    if isinstance(x, dict):
        return x
    if isinstance(x, str):
        return hashlib.sha256(bytes.fromhex(x)).hexdigest()
    return hashlib.sha256(json.dumps(x, sort_keys=True).encode()).hexdigest()


def value_row(data: bytes, raw_tags: bool) -> dict:
    try:
        v = loads(data, raw_tags)
    except Exception as exc:  # accepted by plain cbor2pure, rejected once patched
        return {"outcome": error_kind(exc)}
    return {
        "value": describe(v),
        "dumps": encode(v, False, False),
        "canonical": encode(v, True, False),
        "dumps_pycardano": encode(v, False, True),
        "canonical_pycardano": encode(v, True, True),
    }


def main(root: Path) -> None:
    # The inputs are the golden's own (first taken from the plain-cbor2pure golden
    # it replaced), so re-recording keeps them.
    old = [json.loads(line) for line in GOLDEN.read_text().splitlines()]
    small = list(dict.fromkeys(r["cbor"] for r in old if "cbor" in r))
    paths = list(dict.fromkeys(r["path"] for r in old if "path" in r))
    rows: list[dict] = []
    for h in small:
        for raw_tags in (False, True):
            rows.append({"cbor": h, "raw_tags": raw_tags, **value_row(bytes.fromhex(h), raw_tags)})
    for p in paths:
        data = (root / p).read_bytes()
        for raw_tags in (False, True):
            r = value_row(data, raw_tags)
            if "outcome" not in r:
                r = {k: sha(x) for k, x in r.items()}
            rows.append({"path": p, "raw_tags": raw_tags, **r})

    rnd = random.Random(ERROR_SEED)
    blobs = [b for b in ((root / p).read_bytes() for p in paths) if len(b) <= 512]
    inputs: list[bytes] = []
    for _ in range(ERROR_MUTATIONS):
        b = bytearray(rnd.choice(blobs))
        for _ in range(rnd.randint(1, 3)):
            op = rnd.random()
            if op < 0.5 and b:
                b[rnd.randrange(len(b))] = rnd.randrange(256)
            elif op < 0.7 and b:
                del b[rnd.randrange(len(b)) :]
            else:
                b.insert(
                    rnd.randrange(len(b) + 1), rnd.choice([0x9F, 0xBF, 0x5F, 0x7F, 0xFF, 0xF8])
                )
        inputs.append(bytes(b))
    for _ in range(ERROR_RANDOM):
        inputs.append(bytes(rnd.randrange(256) for _ in range(rnd.randint(1, 24))))
    for data in dict.fromkeys(inputs):
        row: dict[str, Any] = {"error_cbor": data.hex()}
        for raw_tags, field in ((False, "outcome"), (True, "outcome_raw_tags")):
            try:
                loads(data, raw_tags)
                row[field] = "ok"
            except Exception as exc:
                row[field] = error_kind(exc)
        rows.append(row)

    GOLDEN.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    print(f"{len(rows)} rows -> {GOLDEN}")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
