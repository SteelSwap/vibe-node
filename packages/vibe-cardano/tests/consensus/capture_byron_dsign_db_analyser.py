"""Capture how the 11.2.4 node verifies a Byron block signature (``CC.verify``) on edge cases.

cardano-crypto, which implements Byron's ``verifySignatureRaw``, is not
vendored at the pins, so its Ed25519 rules are measured. Each case is the
preprod chain of ``tests/fixtures/haskell-db/preprod/immutable`` with main
block 1 (slot 2) changed in two places only: the public key half of its
delegation certificate's ``delegateVK`` (the verifying key, ``pbftIssuer``)
and its block signature; the secondary entry's CRC is recomputed so the
ImmutableDB reads it. ``db-analyser --store-ledger 5000
--full-ledger-validation`` (``tickThenApply``, Cardano/Tools/DBAnalyser/Analysis.hs:442-478)
validates the header with PBFT's ``updateChainDepState``, which checks the
signature (``verifySignedDSIGN``, the ``verifyDSIGN`` of
Byron/Crypto/DSIGN.hs:108-111 that ``verifyHeaderSignature`` calls) **before**
the issuer's delegation (Protocol/PBFT.hs:338-363). So the block's outcome is
the signature's verdict:

* ``PBftInvalidSignature``: rejected;
* ``PBftNotGenesisDelegate`` (a new key is no genesis delegate), or applied
  with the honest key: accepted.

Run from the repository root with Docker and the pinned image present::

    uv run python packages/vibe-cardano/tests/consensus/capture_byron_dsign_db_analyser.py \\
        --work <empty scratch directory>

It rewrites ``tests/fixtures/haskell-db/preprod/byron-dsign-db-analyser.json``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import zlib
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "tests.consensus"

from vibe.cardano.ledger.eras.byron import signing as sg  # noqa: E402
from vibe.cardano.ledger.eras.byron.chain.block.header import recover_signed_bytes  # noqa: E402

from .test_byron_integrity import (  # noqa: E402
    PREPROD,
    PREPROD_GENESIS,
    _decode,
    dsign_block,
    preprod_blocks,
)

FIXTURE = PREPROD.parent / "byron-dsign-db-analyser.json"
IMAGE = "vibe-node/haskell-oracle:11.2.4"
COMMAND = (
    "db-analyser --db <case> --config <preprod config.json> --store-ledger 5000 "
    "--full-ledger-validation"
)
#: A point of order 8 (the generator of the torsion subgroup).
T8 = bytes.fromhex("26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05")


def _y(y: int, sign: int = 0) -> bytes:
    return (y | (sign << 255)).to_bytes(32, "little")


def _s(s: int) -> bytes:
    return s.to_bytes(32, "little")


def _neg(p: sg._Point) -> sg._Point:
    x, y, z, t = p
    return (-x % sg._P, y, z, -t % sg._P)


def _h(r: bytes, pk: bytes, msg: bytes) -> int:
    return int.from_bytes(hashlib.sha512(r + pk + msg).digest(), "little") % sg._L


def _needs_sqrt_m1(pk: bytes) -> bool:
    """Does decoding ``pk`` take the second square root (``x * sqrt(-1)``)?"""
    y = (int.from_bytes(pk, "little") & ((1 << 255) - 1)) % sg._P
    x2 = (y * y - 1) * pow(sg._D * y * y + 1, sg._P - 2, sg._P) % sg._P
    x = pow(x2, (sg._P + 3) // 8, sg._P)
    return (x * x - x2) % sg._P != 0


def _sign(
    pk: bytes, a: int, t_a: sg._Point, group: list[sg._Point], msg: bytes, extra_l: int = 0
) -> bytes:
    """A cofactorless signature by the key ``pk`` (the point ``a*B + t_a``, as given).

    ``R = r*B + T`` with ``T`` in ``group`` (the torsion points ``t_a``
    generates) and ``S = r + h*a``: the equation holds when ``T + h*t_a`` is the
    identity, so ``r`` counts up until a ``T`` cancels. ``extra_l`` adds that
    many ``L`` to ``S``.
    """
    ident = sg._encode(sg._IDENTITY)
    for r in range(1, 1000):
        for t in group:
            enc_r = sg._encode(sg._add(sg._mul(r, sg._BASE), t))
            h = _h(enc_r, pk, msg)
            if sg._encode(sg._add(t, sg._mul(h, t_a))) == ident:
                sig = enc_r + _s((r + h * a) % sg._L + extra_l * sg._L)
                assert sg._verify_lenient(pk, msg, sig)
                return sig
    raise RuntimeError("no R")


def cases(msg: bytes, a0: bytes, sig0: bytes) -> dict[str, tuple[bytes, bytes]]:
    """``name -> (32-byte delegate key, signature)``."""
    ident = _y(1)
    r0, s0 = sig0[:32], int.from_bytes(sig0[32:], "little")
    torsion = [sg._mul(k, sg._decode_lenient(T8)) for k in range(8)]  # type: ignore[arg-type]

    def small(equal: bool) -> tuple[bytes, bytes]:
        # A of order 8, S = 0, R a torsion point with R == -h*A (or not).
        for k in (1, 3, 5, 7):
            a = torsion[k]
            for t in torsion:
                r = sg._encode(t)
                h = int.from_bytes(hashlib.sha512(r + sg._encode(a) + msg).digest(), "little")
                if (sg._encode(_neg(sg._mul(h % sg._L, a))) == r) is equal:
                    return sg._encode(a), r + _s(0)
        raise RuntimeError("no torsion R")

    y = 2
    while sg._decode_lenient(_y(y)) is not None:
        y += 1
    # The key classes beyond the first 13: a prime-order key whose decoding
    # takes the sqrt(-1) root, with S + L; keys of order 2 and 4 (the order-4
    # one also as y = p, so the hash is over the non-canonical bytes); a
    # mixed-order key A = a*B + T8, with S and with S + L.
    t8 = torsion[1]
    order4 = sg._mul(2, t8)
    order2 = sg._mul(4, t8)
    g4 = [sg._mul(k, order4) for k in range(4)]
    a_sq = 2
    while not _needs_sqrt_m1(sg._encode(sg._mul(a_sq, sg._BASE))):
        a_sq += 1
    pk_sq = sg._encode(sg._mul(a_sq, sg._BASE))
    pk4 = sg._encode(order4)
    pk4_nc = ((int.from_bytes(pk4, "little") & (1 << 255)) | sg._P).to_bytes(32, "little")
    a_mix = 7
    mixed = sg._add(sg._mul(a_mix, sg._BASE), t8)
    pk_mix = sg._encode(mixed)
    sig4_nc = _sign(pk4_nc, 0, order4, g4, msg)
    # the hash is over the bytes as given: over the canonical bytes it fails
    assert not sg._verify_lenient(pk4, msg, sig4_nc)
    return {
        "honest": (a0, sig0),
        "s-plus-l": (a0, r0 + _s(s0 + sg._L)),
        "s-plus-2l": (a0, r0 + _s(s0 + 2 * sg._L)),
        "s-bit-flip": (a0, r0 + _s(s0 ^ 1)),
        "a-identity": (ident, ident + _s(0)),
        "a-identity-s-l": (ident, ident + _s(sg._L)),
        "a-identity-noncanonical": (_y(1 + sg._P), ident + _s(0)),
        "a-identity-negative-zero": (_y(1, 1), ident + _s(0)),
        "r-identity-noncanonical": (ident, _y(1 + sg._P) + _s(0)),
        "r-identity-negative-zero": (ident, _y(1, 1) + _s(0)),
        "a-order8": small(True),
        "a-order8-cofactored-only": small(False),
        "a-off-curve": (_y(y), ident + _s(0)),
        "s-plus-l-sqrt-m1-key": (pk_sq, _sign(pk_sq, a_sq, sg._IDENTITY, [sg._IDENTITY], msg, 1)),
        "a-order2": (sg._encode(order2), _sign(sg._encode(order2), 0, order2, g4[::2], msg)),
        "a-order4": (pk4, _sign(pk4, 0, order4, g4, msg)),
        "a-order4-noncanonical": (pk4_nc, sig4_nc),
        "a-mixed-order": (pk_mix, _sign(pk_mix, a_mix, t8, torsion, msg)),
        "a-mixed-order-s-plus-l": (pk_mix, _sign(pk_mix, a_mix, t8, torsion, msg, 1)),
    }


def outcome(log: str) -> str:
    m = re.search(r"SlotNo 2, blockPointHash = [0-9a-f]+\}\)\) failed: (.*)", log)
    if m is None:
        return "applied" if "Snapshot stored at SlotNo" in log else "no verdict"
    found = re.search(r"PBft[A-Za-z]+", m.group(1))
    return found.group(0) if found else m.group(1)[:80]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, required=True)
    args = ap.parse_args()
    chunk0 = (PREPROD / "00000.chunk").read_bytes()
    sec = (PREPROD / "00000.secondary").read_bytes()
    start1, start2 = (int.from_bytes(sec[i : i + 8], "big") for i in (56, 112))
    raw = preprod_blocks()[1]
    assert chunk0[start1:start2] == raw
    blk = _decode(raw, 21600)
    h = blk.raw.header  # type: ignore[union-attr]
    msg = sg.sign_tag_block(1, h.genesis_key) + recover_signed_bytes(h)
    a0 = h.signature.delegation_certificate.delegate_vk[:32]
    image_id = subprocess.run(
        ["docker", "image", "inspect", IMAGE, "--format", "{{.Id}}"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    rows = []
    for name, (key, sig) in cases(msg, a0, h.signature.signature).items():
        b = dsign_block(raw, key, sig)
        d = args.work / name / "immutable"
        d.mkdir(parents=True)
        for f in PREPROD.iterdir():
            if f.name[0].isdigit():
                shutil.copy(f, d / f.name)
        (d / "00000.chunk").write_bytes(chunk0[:start1] + b + chunk0[start2:])
        s = bytearray(sec)
        s[56 + 12 : 56 + 16] = zlib.crc32(b).to_bytes(4, "big")
        (d / "00000.secondary").write_bytes(bytes(s))
        log = subprocess.run(
            [
                "docker", "run", "--rm",
                "-v", f"{args.work / name}:/case",
                "-v", f"{PREPROD_GENESIS.parent}:/cfg:ro",
                IMAGE, "db-analyser", "--db", "/case", "--config", "/cfg/config.json",
                "--store-ledger", "5000", "--full-ledger-validation",
            ],
            capture_output=True,
            text=True,
        )  # fmt: skip
        verdict = outcome(log.stdout + log.stderr)
        rows.append(
            {
                "case": name,
                "delegate_vk_key": key.hex(),
                "signature": sig.hex(),
                "haskell": verdict,
            }
        )
        print(name, verdict)
    FIXTURE.write_text(
        json.dumps(
            {"image": IMAGE, "image_id": image_id, "command": COMMAND, "cases": rows}, indent=1
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
