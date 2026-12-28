"""Freeze Haskell's Praos leader-lottery verdicts: ``checkLeaderNatValue`` and ``checkIsLeader``.

Two seeded tables (plan module m7.3.6), answered by the cardano-node 11.2.4
ledger oracle (infra/ledger-oracle ``LedgerOracle.Leader``):

* ``leader_value.oracle.jsonl.gz`` (gzip: 6 MB of JSON lines, mostly
  76-digit naturals): ``checkLeaderNatValue (assertBoundedNatural
  max nat) sigma (mkActiveSlotCoeff f)`` (cardano-protocol 0.2.0.3,
  ``Cardano/Protocol/TPraos/BlockHeader.hs:377-406``) for ``ROWS_VALUE``
  seeded ``(nat, max, sigma, f)`` cases. The cases cover f = 1, the preview
  and mainnet f = 1/20, the smallest ``PositiveUnitInterval`` (1/10^19),
  f close to 1, sigma 0 and 1, tiny and pool-sized sigma, nat 0, max - 1 and
  max, bounds 2^256 (Praos), 2^512 (TPraos ``checkLeaderValue``) and small
  ones, and nat values next to the threshold: within 2 of the point where
  Haskell's verdict flips (found by bisecting the oracle), and within 1 of
  the exact real-number threshold
  ``(1 - (1 - f)^sigma) * max`` (computed here with 120-digit ``decimal``).
  Each row stores the library verdict and the function's intermediate
  ``FixedPoint`` values (``activeSlotLog``, ``recip_q``, ``x`` and the
  ``taylorExpCmp`` constructor, approximation and iteration count).
* ``check_is_leader.oracle.jsonl``: ``checkIsLeader`` of ``Praos
  StandardCrypto`` (ouroboros-consensus 5.5.0.0, ``Protocol/Praos.hs:408-430``)
  for ``ROWS_IS_LEADER`` seeded (VRF key, cold key, slot, epoch nonce, f,
  pool distribution) cases, the pool present or absent, with the
  ``mkInputVRF`` hash, the certified VRF output and proof and the
  ``vrfLeaderValue`` natural.

The offline test ``packages/vibe-cardano/tests/consensus/protocol/test_leader.py``
replays both tables against vibe, so CI needs no oracle.

Usage (needs the pinned oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.leader_vectors            # rewrite the tables
    python -m vibe.tools.oracle.leader_vectors --check    # compare, write nothing
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import random
import sys
from collections.abc import Callable, Iterator
from decimal import Decimal, localcontext
from fractions import Fraction
from pathlib import Path

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
GOLDEN = REPO / "packages/vibe-cardano/tests/consensus/protocol/golden"
VALUE_OUT = GOLDEN / "leader_value.oracle.jsonl.gz"
IS_LEADER_OUT = GOLDEN / "check_is_leader.oracle.jsonl"
META = GOLDEN / "leader.oracle.meta.json"

SEED = 20261222
ROWS_VALUE = 12_000
ROWS_IS_LEADER = 600

PRAOS_MAX = 2**256
TPRAOS_MAX = 2**512

#: Active slot coefficients: 1 (degenerate, always leader), the mainnet and
#: preview value, the PositiveUnitInterval minimum, values near 1, and others.
F_VALUES: tuple[Fraction, ...] = (
    Fraction(1),
    Fraction(1, 20),
    Fraction(1, 10),
    Fraction(1, 2),
    Fraction(1, 3),
    Fraction(3, 4),
    Fraction(9, 10),
    Fraction(99, 100),
    Fraction(999, 1000),
    Fraction(1, 10**19),
    Fraction(1, 10**6),
    Fraction(17, 100),
)


def _random_f(rng: random.Random) -> Fraction:
    if rng.random() < 0.85:
        return rng.choice(F_VALUES)
    d = rng.randint(2, 10**6)
    return Fraction(rng.randint(1, d - 1), d)


def _random_sigma(rng: random.Random) -> Fraction:
    r = rng.random()
    if r < 0.05:
        return Fraction(0)
    if r < 0.10:
        return Fraction(1)
    if r < 0.20:
        return Fraction(1, rng.randint(2, 10**16))  # a tiny pool
    if r < 0.30:
        return Fraction(rng.randint(1, 9), 10)
    # a pool's stake over a mainnet-sized total active stake (lovelace)
    total = rng.randint(10**15, 45 * 10**15)
    return Fraction(rng.randint(1, total // rng.choice((1, 10, 100, 1000))), total)


def exact_threshold(cert_nat_max: int, sigma: Fraction, f: Fraction) -> int:
    """``floor ((1 - (1 - f)^sigma) * max)`` with 120 significant digits (generator only)."""
    if f == 1:
        return cert_nat_max
    with localcontext() as ctx:
        ctx.prec = 120
        one_minus_f = Decimal(f.denominator - f.numerator) / Decimal(f.denominator)
        s = Decimal(sigma.numerator) / Decimal(sigma.denominator)
        p = 1 - (one_minus_f.ln() * s).exp()
        return int(p * cert_nat_max)


def flip_point(verdict: Callable[[int], bool], cert_nat_max: int) -> int:
    """The least ``nat`` that does not lead, by bisection (the verdict falls with ``nat``)."""
    lo, hi = 0, cert_nat_max
    if not verdict(lo):
        return 0
    if verdict(hi):
        return hi + 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if verdict(mid):
            lo = mid
        else:
            hi = mid
    return hi


def value_cases(
    rng: random.Random, verdict: Callable[[int, int, Fraction, Fraction], bool]
) -> Iterator[dict[str, object]]:
    """The seeded ``(nat, max, sigma, f)`` cases, edge grid first.

    ``verdict`` is the oracle's ``checkLeaderNatValue``; the ``flip`` cases
    bisect it, so they sit on Haskell's own boundary.
    """

    def case(nat: int, mx: int, sigma: Fraction, f: Fraction, why: str) -> dict[str, object]:
        return {"nat": nat, "max": mx, "sigma": sigma, "f": f, "why": why}

    # Edge grid: every f with sigma 0, 1, 1/2 at nat 0, max - 1, max and mid.
    for f in F_VALUES:
        for sigma in (Fraction(0), Fraction(1), Fraction(1, 2)):
            for nat, why in ((0, "nat 0"), (PRAOS_MAX - 1, "nat max-1"), (PRAOS_MAX, "nat max")):
                yield case(nat, PRAOS_MAX, sigma, f, why)
            yield case(PRAOS_MAX // 2, PRAOS_MAX, sigma, f, "nat mid")
    while True:
        f = _random_f(rng)
        sigma = _random_sigma(rng)
        r = rng.random()
        mx = PRAOS_MAX if r < 0.85 else TPRAOS_MAX if r < 0.95 else rng.randint(1, 2**64)
        mode = rng.random()
        if mode < 0.40:
            yield case(rng.randint(0, mx), mx, sigma, f, "uniform")
        elif mode < 0.55:
            flip = flip_point(
                lambda n, mx=mx, sigma=sigma, f=f: verdict(n, mx, sigma, f),
                mx,
            )
            for d in (-2, -1, 0, 1):
                if 0 <= flip + d <= mx:
                    yield case(flip + d, mx, sigma, f, f"flip{d:+d}")
        else:
            t = exact_threshold(mx, sigma, f)
            for d in (-1, 0, 1):
                if 0 <= t + d <= mx:
                    yield case(t + d, mx, sigma, f, f"exact{d:+d}")


def _frac(x: Fraction) -> list[int]:
    return [x.numerator, x.denominator]


def run_value(oracle: SubprocessLedgerOracle, n: int = ROWS_VALUE) -> list[dict[str, object]]:
    rng = random.Random(SEED)
    rows: list[dict[str, object]] = []

    def verdict(nat: int, mx: int, sigma: Fraction, f: Fraction) -> bool:
        return bool(oracle.leader_value(nat, mx, sigma, f)["leader"])

    for c in value_cases(rng, verdict):
        if len(rows) == n:
            break
        nat, mx, sigma, f = c["nat"], c["max"], c["sigma"], c["f"]
        a = oracle.leader_value(nat, mx, sigma, f)  # type: ignore[arg-type]
        rows.append(
            {
                "case": len(rows),
                "why": c["why"],
                "cert_nat": nat,
                "cert_nat_max": mx,
                "sigma": _frac(sigma),  # type: ignore[arg-type]
                "f": _frac(f),  # type: ignore[arg-type]
                "leader": a["leader"],
                "active_slot_log": a["active_slot_log"],
                "recip_q": a["recip_q"],
                "x": a["x"],
                "taylor": a["taylor"],
            }
        )
    return rows


def _h(tag: str, i: int, size: int) -> bytes:
    return hashlib.blake2b(f"m7.3.6/{tag}/{i}".encode(), digest_size=size).digest()


def run_is_leader(
    oracle: SubprocessLedgerOracle, n: int = ROWS_IS_LEADER
) -> list[dict[str, object]]:
    from vibe.cardano.crypto.vrf import vrf_keypair_from_seed

    rng = random.Random(SEED + 1)
    rows: list[dict[str, object]] = []
    for i in range(n):
        _vk, sk = vrf_keypair_from_seed(_h("vrf-seed", i, 32))
        cold_vk = _h("cold-vk", i, 32)
        pool = hashlib.blake2b(cold_vk, digest_size=28).digest()
        slot = rng.choice((0, 1, 2**64 - 1, rng.randint(0, 2**32), rng.randint(0, 2**64 - 1)))
        nonce = None if rng.random() < 0.1 else _h("nonce", i, 32)
        f = rng.choice((Fraction(1), Fraction(1, 20), Fraction(1, 2), Fraction(9, 10)))
        sigma = rng.choice((Fraction(1), Fraction(1, 2), Fraction(1, 10), _random_sigma(rng)))
        present = rng.random() < 0.85
        other = (_h("other-pool", i, 28), Fraction(1, 3), _h("other-vrf", i, 32))
        distr = [other] + ([(pool, sigma, _h("vrf-hash", i, 32))] if present else [])
        a = oracle.check_is_leader(
            vrf_sign_key=sk,
            cold_vk=cold_vk,
            slot=slot,
            epoch_nonce=nonce,
            f=f,
            pool_distr=distr,
            total_active_stake=45 * 10**15,
        )
        rows.append(
            {
                "case": i,
                "vrf_sign_key": sk.hex(),
                "cold_vk": cold_vk.hex(),
                "slot": slot,
                "epoch_nonce": None if nonce is None else nonce.hex(),
                "f": _frac(f),
                "pool_distr": [[p.hex(), _frac(s), v.hex()] for p, s, v in distr],
                "is_leader": a["is_leader"],
                "is_leader_vrf_res": a["is_leader_vrf_res"],
                "input_vrf": a["input_vrf"],
                "vrf_output": a["vrf_output"],
                "vrf_proof": a["vrf_proof"],
                "leader_value": a["leader_value"],
                "cold_key_hash": a["cold_key_hash"],
            }
        )
    return rows


def _text(rows: list[dict[str, object]]) -> str:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)


def read_text(path: Path) -> str:
    """A table's JSON lines (``.gz`` files are gunzipped)."""
    data = path.read_bytes()
    return (gzip.decompress(data) if path.suffix == ".gz" else data).decode()


def _write(path: Path, text: str) -> None:
    data = text.encode()
    # mtime=0: the same rows give the same bytes.
    path.write_bytes(
        gzip.compress(data, compresslevel=9, mtime=0) if path.suffix == ".gz" else data
    )


def main(argv: list[str] | None = None) -> int:
    """Rewrite (or ``--check``) both tables from a live oracle run."""
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--image", default=DEFAULT_IMAGE)
    p.add_argument("--check", action="store_true", help="compare with the committed tables")
    args = p.parse_args(argv)
    with SubprocessLedgerOracle(image=args.image) as oracle:
        value_rows = run_value(oracle)
        is_leader_rows = run_is_leader(oracle)
        meta = {
            "oracle": {"image_id": oracle.image_id, "target": oracle.version().get("target")},
            "seed": SEED,
            "rows": {"leader_value": len(value_rows), "check_is_leader": len(is_leader_rows)},
            "regenerate": "python -m vibe.tools.oracle.leader_vectors",
            # The files this record vouches for, by name (the evidence gate, m7.0.15b).
            "covers": sorted(p.name for p in (VALUE_OUT, IS_LEADER_OUT)),
        }
    texts = {VALUE_OUT: _text(value_rows), IS_LEADER_OUT: _text(is_leader_rows)}
    if args.check:
        bad = [p for p, t in texts.items() if not p.exists() or read_text(p) != t]
        for path in bad:
            print(f"{path.relative_to(REPO)} differs from the oracle run")
        print(
            f"{len(value_rows)} + {len(is_leader_rows)} rows; {'DIFFERENT' if bad else 'identical'}"
        )
        return 1 if bad else 0
    require_freezable(meta["oracle"]["image_id"])  # type: ignore[index]
    GOLDEN.mkdir(parents=True, exist_ok=True)
    for path, text in texts.items():
        _write(path, text)
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"wrote {len(value_rows)} + {len(is_leader_rows)} rows under {GOLDEN.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
