"""Freeze Haskell's verdicts on tag-30 rationals inside Conway transactions (M7.1.4d).

Every row is a whole Conway transaction (``tx``, decoded at Conway's
``eraProtVerLow`` = 9 by the pinned 11.2.4 ledger oracle, infra/ledger-oracle, op
``decode``) that carries one rational under test in one of six places:

* ``pool margin``: the margin of a pool registration certificate (body field 4,
  ``decodeStakePoolParamsFlat``, cardano-ledger-core State/StakePool.hs:731-760);
* ``committee threshold``: the quorum of an ``UpdateCommittee`` proposal (body field
  20, ``GovAction``, Conway Governance/Procedures.hs:935-985);
* ``pool voting threshold`` and ``drep voting threshold``: the first entry of a
  ``ParameterChange``'s ``PoolVotingThresholds`` (key 25) and ``DRepVotingThresholds``
  (key 26), Conway PParams.hs;
* ``pparam rho`` and ``pparam a0``: the monetary expansion (key 10, a
  ``UnitInterval``) and the pledge influence (key 9, a ``NonNegativeInterval``) of a
  ``ParameterChange``.

Each is a ``BoundedRatio``: cardano-ledger-binary's ``decodeRationalWithTag``
(``assertTag 30``, then ``decodeRationalWithoutTag``: ``decodeListLenOrIndef``, every
element through cborg's ``decodeInteger``, exactly two elements, a denominator other
than zero; Decoding/Decoder.hs:464-525), then the bounds (cardano-ledger-core
BaseTypes.hs:394-428).

Groups:

* ``probe``: card M7.1.4d's acceptance forms in every place: ``30([n, null])``,
  ``30([null, d])``, ``30([n, 0])``, float elements, wrong lengths, and the forms
  around them (indefinite arrays, bignum heads, a missing or longer tag head, other
  element types, bounds);
* ``fuzz``: a fixed-seed sweep (``random.Random(SEED)``) of rationals built from those
  pieces, each placed in one of the six places.

A row stores the rational and its place; the transaction is ``PLACES[place](rational)``.
An accepted row records ``txIdTx``; a refused row cborg's ``DeserialiseFailure`` text
and offset (``conway_tx_vectors._ask``).

Usage (needs the pinned image)::

    python -m vibe.tools.oracle.rational_vectors          # write the vectors
    python -m vibe.tools.oracle.rational_vectors --check  # compare with the oracle
"""

from __future__ import annotations

import argparse
import json
import random
import struct
import sys
from collections.abc import Callable
from pathlib import Path

from vibe.tools.oracle.certs_governance_vectors import (
    NULL,
    arr,
    bstr,
    cmap,
    indef,
    pool_params,
    proposal,
    set258,
    tag,
    tstr,
    uint,
)
from vibe.tools.oracle.conway_tx_vectors import _ask, body, tx
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
GOLDEN = REPO / "packages/vibe-cardano/tests/ledger/golden"
OUT = GOLDEN / "conway_rationals.oracle.jsonl"
META = GOLDEN / "conway_rationals.oracle.meta.json"
VERSION = 9
SEED = 74_686
FUZZ = 1200


def half(x: float) -> bytes:
    return b"\xf9" + struct.pack(">e", x)


def single(x: float) -> bytes:
    return b"\xfa" + struct.pack(">f", x)


def double(x: float) -> bytes:
    return b"\xfb" + struct.pack(">d", x)


def ratio(*items: bytes) -> bytes:
    return tag(30, arr(*items))


def _ui(n: int = 1, d: int = 2) -> bytes:
    return ratio(uint(n), uint(d))


# --- the six places -------------------------------------------------------------------


def _parameter_change(ppu: bytes) -> bytes:
    return arr(proposal(arr(uint(0), NULL, ppu, NULL)))


def _in_pool_margin(r: bytes) -> bytes:
    return tx(body((uint(4), arr(arr(uint(3), *pool_params(margin=r))))))


def _in_committee_threshold(r: bytes) -> bytes:
    action = arr(uint(4), NULL, set258(), cmap(), r)
    return tx(body((uint(20), arr(proposal(action)))))


def _in_pool_voting_threshold(r: bytes) -> bytes:
    pvt = arr(r, *(_ui() for _ in range(4)))
    return tx(body((uint(20), _parameter_change(cmap((uint(25), pvt))))))


def _in_drep_voting_threshold(r: bytes) -> bytes:
    dvt = arr(r, *(_ui() for _ in range(9)))
    return tx(body((uint(20), _parameter_change(cmap((uint(26), dvt))))))


def _in_rho(r: bytes) -> bytes:
    return tx(body((uint(20), _parameter_change(cmap((uint(10), r))))))


def _in_a0(r: bytes) -> bytes:
    return tx(body((uint(20), _parameter_change(cmap((uint(9), r))))))


PLACES: dict[str, Callable[[bytes], bytes]] = {
    "pool margin": _in_pool_margin,
    "committee threshold": _in_committee_threshold,
    "pool voting threshold": _in_pool_voting_threshold,
    "drep voting threshold": _in_drep_voting_threshold,
    "pparam rho": _in_rho,
    "pparam a0": _in_a0,
}


# --- the probe forms --------------------------------------------------------------------

ONE, TWENTY = uint(1), uint(20)


def forms() -> list[tuple[str, bytes]]:
    """The card's acceptance forms first, then the forms around them."""
    return [
        ("valid 1/20", ratio(ONE, TWENTY)),
        # Card M7.1.4d (b): Haskell's decodeInteger refuses null, 0 is refused by
        # decodeRationalWithoutTag, a float is not an integer, the length must be 2.
        ("numerator, null", ratio(ONE, NULL)),
        ("null, denominator", ratio(NULL, TWENTY)),
        ("numerator, 0", ratio(ONE, uint(0))),
        ("half float numerator", ratio(half(1.0), TWENTY)),
        ("half float denominator", ratio(ONE, half(20.0))),
        ("single float numerator", ratio(single(1.0), TWENTY)),
        ("double float denominator", ratio(ONE, double(20.0))),
        ("length 0", ratio()),
        ("length 1", ratio(ONE)),
        ("length 3", ratio(ONE, TWENTY, ONE)),
        ("indefinite length 1", tag(30, indef(ONE))),
        ("indefinite length 3", tag(30, indef(ONE, TWENTY, ONE))),
        # Around them.
        ("null, null", ratio(NULL, NULL)),
        ("0, 0", ratio(uint(0), uint(0))),
        ("indefinite 1/20", tag(30, indef(ONE, TWENTY))),
        ("indefinite numerator, null", tag(30, indef(ONE, NULL))),
        ("non-minimal numerator head", ratio(b"\x18\x01", TWENTY)),
        ("non-minimal denominator head", ratio(ONE, b"\x1b" + (20).to_bytes(8, "big"))),
        ("bignum c2 numerator", ratio(b"\xc2\x41\x01", TWENTY)),
        ("bignum c2 empty numerator", ratio(b"\xc2\x40", TWENTY)),
        ("bignum c2 denominator", ratio(ONE, b"\xc2\x41\x14")),
        ("bignum c3 numerator", ratio(b"\xc3\x40", TWENTY)),
        ("bignum d8 02 numerator", ratio(b"\xd8\x02\x41\x01", TWENTY)),
        ("bignum d9 00 02 denominator", ratio(ONE, b"\xd9\x00\x02\x41\x14")),
        ("bignum indefinite payload", ratio(b"\xc2\x5f\x41\x01\xff", TWENTY)),
        ("bignum around an integer", ratio(b"\xc2\x01", TWENTY)),
        ("tag 55799 around the numerator", ratio(tag(55799, ONE), TWENTY)),
        ("tag 55799 around the array", tag(30, tag(55799, arr(ONE, TWENTY)))),
        ("tag 55799 around the rational", tag(55799, ratio(ONE, TWENTY))),
        ("no tag", arr(ONE, TWENTY)),
        ("tag 30 two-byte head", b"\xd9\x00\x1e" + arr(ONE, TWENTY)),
        ("tag 31", tag(31, arr(ONE, TWENTY))),
        ("tag 30 around an integer", tag(30, ONE)),
        ("tag 30 around a map", tag(30, cmap((ONE, TWENTY)))),
        ("text numerator", ratio(tstr("1"), TWENTY)),
        ("bytes denominator", ratio(ONE, bstr(b"\x14"))),
        ("true numerator", ratio(b"\xf5", TWENTY)),
        ("undefined denominator", ratio(ONE, b"\xf7")),
        ("nested rational numerator", ratio(ratio(ONE, TWENTY), TWENTY)),
        ("negative numerator", ratio(uint(-1), TWENTY)),
        ("negative denominator", ratio(ONE, uint(-20))),
        ("above one", ratio(uint(3), uint(2))),
        ("exactly one", ratio(uint(7), uint(7))),
        ("zero", ratio(uint(0), uint(5))),
        ("2^64 denominator", ratio(ONE, b"\xc2\x49\x01" + bytes(8))),
    ]


# --- the fuzz sweep ---------------------------------------------------------------------


def _int_head(rng: random.Random, value: int) -> bytes:
    """``value`` as an integer head of any width that holds it (minimal or not)."""
    major = 0 if value >= 0 else 1
    n = value if value >= 0 else -1 - value
    widths = [w for w in (0, 1, 2, 4, 8) if (w == 0 and n < 24) or (w and n < 1 << (8 * w))]
    w = rng.choice(widths)
    if w == 0:
        return bytes([major << 5 | n])
    ai = {1: 24, 2: 25, 4: 26, 8: 27}[w]
    return bytes([major << 5 | ai]) + n.to_bytes(w, "big")


def _bignum(rng: random.Random) -> bytes:
    n = rng.choice([0, 1, 2, 20, 255, 1 << 64, (1 << 72) + 5])
    payload = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    if rng.random() < 0.3:
        payload = b"\x00" * rng.randrange(1, 3) + payload
    tagnum = rng.choice([2, 2, 2, 3])
    tag_head = rng.choice(
        [bytes([0xC0 | tagnum])] * 4
        + [
            b"\xd8" + bytes([tagnum]),
            b"\xd9\x00" + bytes([tagnum]),
            b"\xda" + bytes(3) + bytes([tagnum]),
        ]
    )
    if rng.random() < 0.2:
        cut = rng.randrange(0, len(payload) + 1)
        content = b"\x5f" + bstr(payload[:cut]) + bstr(payload[cut:]) + b"\xff"
    else:
        content = bstr(payload)
    return tag_head + content


def _element(rng: random.Random) -> bytes:
    k = rng.random()
    if k < 0.55:
        value = rng.choice([0, 1, 2, 3, 19, 20, 23, 24, 255, 256, 65535, 1 << 32, (1 << 64) - 1])
        if rng.random() < 0.15:
            value = -1 - value
        return _int_head(rng, value)
    if k < 0.70:
        return _bignum(rng)
    return rng.choice(
        [
            NULL,
            b"\xf5",
            b"\xf4",
            b"\xf7",
            half(1.0),
            single(0.5),
            double(20.0),
            tstr("1"),
            bstr(b"\x01"),
            arr(ONE),
            cmap(),
            tag(55799, ONE),
            tag(30, arr(ONE, TWENTY)),
            tag(24, bstr(ONE)),
        ]
    )


def _fuzz_rational(rng: random.Random) -> bytes:
    n = rng.choice([2] * 6 + [0, 1, 3])
    items = [_element(rng) for _ in range(n)]
    content = indef(*items) if rng.random() < 0.2 else arr(*items)
    tag_head = rng.choice([b"\xd8\x1e"] * 8 + [b"\xd9\x00\x1e", b"\xd8\x1f", b""])
    out = tag_head + content
    if rng.random() < 0.05:
        out = tag(55799, out)
    return out


def fuzz_cases() -> list[tuple[str, str, bytes]]:
    """``(place, name, rational)``, the same for the same ``SEED``."""
    rng = random.Random(SEED)
    places = list(PLACES)
    out = []
    for i in range(FUZZ):
        place = rng.choice(places)
        out.append((place, f"fuzz {i}", _fuzz_rational(rng)))
    return out


def probe_cases() -> list[tuple[str, str, bytes]]:
    """``(place, name, rational)`` for every form in every place."""
    return [(p, f"{p}: {name}", r) for p in PLACES for name, r in forms()]


def cases() -> list[tuple[str, str, str, bytes]]:
    """``(group, place, name, rational)`` in row order."""
    return [("probe", *c) for c in probe_cases()] + [("fuzz", *c) for c in fuzz_cases()]


def run(oracle: SubprocessLedgerOracle) -> list[dict]:
    """Every row; the transaction is ``PLACES[place](rational)``, rebuilt by the test."""
    out: list[dict] = []
    for i, (group, place, name, rational) in enumerate(cases()):
        haskell = _ask(oracle, PLACES[place](rational))
        haskell.pop("reencode", None)
        out.append(
            {
                "case": i,
                "group": group,
                "place": place,
                "name": name,
                "rational": rational.hex(),
                "version": VERSION,
                "haskell": haskell,
            }
        )
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="compare with the committed vectors")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    args = p.parse_args(argv)
    with SubprocessLedgerOracle(image=args.image) as oracle:
        rows = run(oracle)
        meta = {
            "oracle": {"image_id": oracle.image_id, "target": oracle.version().get("target")},
            "rows": len(rows),
            "probes": sum(r["group"] == "probe" for r in rows),
            "fuzz": sum(r["group"] == "fuzz" for r in rows),
            "seed": SEED,
            "accepted": sum(bool(r["haskell"]["ok"]) for r in rows),
            "regenerate": "python -m vibe.tools.oracle.rational_vectors",
        }
    text = "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)
    if args.check:
        same = OUT.read_text() == text
        print(f"{len(rows)} rows; " + ("identical" if same else "DIFFERENT"))
        return 0 if same else 1
    require_freezable(meta["oracle"]["image_id"])
    GOLDEN.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text)
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"{len(rows)} rows written to {OUT.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
