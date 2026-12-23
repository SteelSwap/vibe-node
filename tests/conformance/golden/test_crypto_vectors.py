"""cardano-base's VRF and BLS12-381 test vectors against ``vibe.cardano.crypto`` (m7.0.4, EVID-16).

The vectors are read where the submodule puts them
(``vendor/cardano-base/cardano-crypto-praos/test_vectors`` and
``vendor/cardano-base/cardano-crypto-class/bls12-381-test-vectors/test_vectors``);
each test ports the Haskell check that reads the same file.

* VRF: ``checkVer03TestVector`` / ``checkVer13TestVector``
  (cardano-crypto-praos/testlib/Test/Crypto/VRF.hs:112-160): the key pair from
  the seed, ``prove`` gives ``pi``, ``outputFromProof pi`` and ``verify pk pi
  alpha`` give ``beta``. ``PraosVRF`` (draft-03) is ``vibe.cardano.crypto.vrf``;
  ``PraosBatchCompatVRF`` (draft-13) has no vibe module yet, so those vectors
  expect ``vibe.cardano.crypto.vrf_batchcompat`` with the same functions.
* BLS12-381: ``testVectorPairings``, ``testVectorOperations``,
  ``testVectorSerDe``, ``testVectorSigAug`` and ``testVectorLargeDst``
  (cardano-crypto-class/testlib/Test/Crypto/EllipticCurve.hs:181-396) against
  ``Cardano.Crypto.EllipticCurve.BLS12_381``. vibe has no BLS12-381 module, so
  these tests are written against ``vibe.cardano.crypto.bls12_381`` exposing
  the Haskell operations in snake case (``uncompress``, ``deserialize``,
  ``add_or_double``, ``neg``, ``mult``, ``miller_loop``, ``pt_mult``,
  ``pt_final_verify``, ``hash``, ``generator``, and ``BlsError.code`` with
  blst's error names). The module's owner may choose other names and edit this
  file accordingly; the checks themselves are Haskell's.

Every vector that vibe cannot pass is a strict xfail in
``tests/conformance/divergences/crypto.toml``.
"""

from __future__ import annotations

import hashlib
import importlib
from types import ModuleType

import pytest
from golden_support import BLS_CASES, VRF_CASES, require_file

from vibe.cardano.crypto.vrf import (
    vrf_keypair_from_seed,
    vrf_proof_to_hash,
    vrf_prove,
    vrf_verify,
)

pytestmark = pytest.mark.golden


def _vrf_fields(case_id: str) -> dict[str, str]:
    text = require_file(case_id).read_text()
    return dict(line.split(": ", 1) for line in text.splitlines() if line.strip())


def _hex(value: str) -> bytes:
    """``parserHex``: the literal ``empty`` is the empty string (VRF.hs:181-192)."""
    return b"" if value == "empty" else bytes.fromhex(value)


def _module(name: str) -> ModuleType:
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        pytest.fail(f"{name} is not implemented ({exc})")


@pytest.mark.parametrize("case_id", VRF_CASES, ids=VRF_CASES)
def test_vrf_vector(case_id: str) -> None:
    f = _vrf_fields(case_id)
    assert f["ciphersuite"] == "ECVRF-ED25519-SHA512-Elligator2"
    seed, pk, alpha, proof, beta = (_hex(f[k]) for k in ("sk", "pk", "alpha", "pi", "beta"))
    if f["ver"] == "ietfdraft03":
        assert f["vrf"] == "PraosVRF"
        keypair, prove, verify, to_hash = (
            vrf_keypair_from_seed,
            vrf_prove,
            vrf_verify,
            vrf_proof_to_hash,
        )
    else:
        assert (f["ver"], f["vrf"]) == ("ietfdraft13", "PraosBatchCompatVRF")
        m = _module("vibe.cardano.crypto.vrf_batchcompat")
        keypair, prove, verify, to_hash = (
            m.vrf_keypair_from_seed,
            m.vrf_prove,
            m.vrf_verify,
            m.vrf_proof_to_hash,
        )
    got_pk, sk = keypair(seed)
    assert got_pk == pk  # skToVerKey signKey == verKey
    assert prove(sk, alpha) == proof  # prove signKey msg == Just proof
    assert to_hash(proof) == beta  # outputFromProof proof == hash
    assert verify(pk, proof, alpha) == beta  # verify verKey proof msg == Just hash


# --- BLS12-381 ---------------------------------------------------------------

_SIG_DST = b"BLS_SIG_BLS12381G2_XMD:SHA-256_SSWU_RO_NUL_"
_EC_SCALAR = 0x40DF499974F62E2F268CD5096B0D952073900054122FFCE0A27C9D96932891A5


def _lines(case_id: str) -> list[bytes]:
    """``loadHexFile``: one hex string per non-empty line."""
    text = require_file(case_id).read_text()
    return [bytes.fromhex(line.strip()) for line in text.splitlines() if line.strip()]


def _pairing(bls: ModuleType, raw: list[bytes]) -> None:
    p, ap, bp, apbp, axbp = (bls.uncompress("G1", r) for r in raw[:5])
    q, aq, bq, apbq, axbq = (bls.uncompress("G2", r) for r in raw[5:])
    ml, ok = bls.miller_loop, bls.pt_final_verify
    assert ok(ml(ap, q), ml(p, aq)), "e([a]P, Q) = e(P, [a]Q)"
    assert ok(ml(ap, bq), ml(bp, aq)), "e([a]P, [b]Q) = e([b]P, [a]Q)"
    assert ok(ml(ap, bq), ml(axbp, q)), "e([a]P, [b]Q) = e([a * b]P, Q)"
    assert ok(bls.pt_mult(ml(ap, q), ml(bp, q)), ml(apbp, q)), "e([a]P,Q)*e([b]P,Q)"
    assert ok(ml(ap, bq), ml(p, axbq)), "e([a]P, [b]Q) = e(P, [a * b]Q)"
    assert ok(bls.pt_mult(ml(p, aq), ml(p, bq)), ml(p, apbq)), "e(P,[a]Q)*e(P,[b]Q)"


def _operations(bls: ModuleType, raw: list[bytes]) -> None:
    for group, chunk in (("G1", raw[:6]), ("G2", raw[6:])):
        p, q, add, sub, mul, neg = (bls.uncompress(group, r) for r in chunk)
        assert bls.add_or_double(p, q) == add, f"{group} add"
        assert bls.add_or_double(p, bls.neg(q)) == sub, f"{group} sub"
        assert bls.mult(q, _EC_SCALAR) == mul, f"{group} mul"
        assert bls.neg(p) == neg, f"{group} neg"


def _serde(bls: ModuleType, raw: list[bytes]) -> None:
    g1_uncomp_off, g1_comp_off, g1_comp_out, g1_uncomp_out = raw[:4]
    g2_uncomp_off, g2_comp_off, g2_comp_out, g2_uncomp_out = raw[4:]
    cases = [
        ("deserialize", "G1", g1_uncomp_off, "BLST_POINT_NOT_ON_CURVE"),
        ("uncompress", "G1", g1_comp_out, "BLST_POINT_NOT_IN_GROUP"),
        ("uncompress", "G1", g1_comp_off, "BLST_POINT_NOT_ON_CURVE"),
        ("deserialize", "G1", g1_uncomp_out, "BLST_POINT_NOT_IN_GROUP"),
        ("deserialize", "G2", g2_uncomp_off, "BLST_POINT_NOT_ON_CURVE"),
        ("uncompress", "G2", g2_comp_out, "BLST_POINT_NOT_IN_GROUP"),
        ("uncompress", "G2", g2_comp_off, "BLST_POINT_NOT_ON_CURVE"),
        ("deserialize", "G2", g2_uncomp_out, "BLST_POINT_NOT_IN_GROUP"),
    ]
    for op, group, data, code in cases:
        with pytest.raises(bls.BlsError) as err:
            getattr(bls, op)(group, data)
        assert err.value.code == code, (op, group)


def _sig_aug(bls: ModuleType, raw: list[bytes]) -> None:
    # millerLoop :: Point1 -> Point2 -> PT (BLS12_381/Internal.hs:1200), so the
    # signature and the hashed message are G1 points and the key is in G2.
    sig_raw, pk_raw = raw
    hashed = bls.hash(
        "G1", b"Random value for test aug. " + b"blst is such a blast", _SIG_DST, None
    )
    sig, pk = bls.uncompress("G1", sig_raw), bls.uncompress("G2", pk_raw)
    assert bls.pt_final_verify(
        bls.miller_loop(sig, bls.generator("G2")), bls.miller_loop(hashed, pk)
    ), "valid signature"


def _large_dst(bls: ModuleType, raw: list[bytes]) -> None:
    msg, large_dst, output = raw
    dst = hashlib.sha256(b"H2C-OVERSIZE-DST-" + large_dst).digest()
    assert bls.hash("G1", msg, dst, None) == bls.uncompress("G1", output)


_BLS_CHECKS = {
    "bls/pairing_test_vectors": _pairing,
    "bls/ec_operations_test_vectors": _operations,
    "bls/serde_test_vectors": _serde,
    "bls/bls_sig_aug_test_vectors": _sig_aug,
    "bls/h2c_large_dst": _large_dst,
}


def test_every_bls_vector_file_has_a_check() -> None:
    assert sorted(_BLS_CHECKS) == sorted(BLS_CASES)


@pytest.mark.parametrize("case_id", BLS_CASES, ids=BLS_CASES)
def test_bls_vector(case_id: str) -> None:
    raw = _lines(case_id)
    _BLS_CHECKS[case_id](_module("vibe.cardano.crypto.bls12_381"), raw)
