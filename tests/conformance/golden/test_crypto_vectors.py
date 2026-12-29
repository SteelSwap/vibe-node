"""cardano-base's VRF and BLS12-381 test vectors against vibe (m7.0.4, m7.0.4b, EVID-16).

The vectors are read where the submodule puts them
(``vendor/cardano-base/cardano-crypto-praos/test_vectors`` and
``vendor/cardano-base/cardano-crypto-class/bls12-381-test-vectors/test_vectors``);
each test ports the Haskell check that reads the same file.

* VRF: ``checkVer03TestVector`` / ``checkVer13TestVector``
  (cardano-crypto-praos/testlib/Test/Crypto/VRF.hs:112-160): the key pair from
  the seed, ``prove`` gives ``pi``, ``outputFromProof pi`` and ``verify pk pi
  alpha`` give ``beta``. ``PraosVRF`` (draft-03, the VRF of 11.2.4's
  ``StandardCrypto``) is ``vibe.cardano.crypto.vrf``. ``PraosBatchCompatVRF``
  (draft-13) is not used by 11.2.4 and has no vibe module; its vectors expect
  ``vibe.cardano.crypto.vrf_batchcompat`` with the same functions and are on
  the 11.3 watch list (VNODE-598).
* BLS12-381: ``testVectorPairings``, ``testVectorOperations``,
  ``testVectorSerDe``, ``testVectorSigAug`` and ``testVectorLargeDst``
  (cardano-crypto-class/testlib/Test/Crypto/EllipticCurve.hs:194-396). In
  11.2.4 BLS12-381 is only a Plutus builtin concern, and its one owner is the
  uplc fork (``vendor/uplc``), which binds pyblst. So every operation goes
  through the fork's builtin denotations (``uplc.ast.BuiltInFunEvalMap``), the
  code the CEK machine runs: ``blsUncompress`` is ``bls12_381_G{1,2}_uncompress``,
  ``blsAddOrDouble``/``blsNeg``/``blsMult`` the ``add``/``neg``/``scalarMul``
  builtins, ``blsHash msg (Just dst) Nothing`` is ``hashToGroup``,
  ``millerLoop``/``ptMult``/``ptFinalVerify`` are ``millerLoop``/``mulMlResult``/
  ``finalVerify``. ``blsGenerator`` (G2) is Plutus' ``compressed_generator``
  (plutus-core ``PlutusCore/Crypto/BLS12_381/G2.hs:203-205``). When m7.5.2b's
  core-types facade lands, these imports move to it.
  ``blsDeserialize`` (uncompressed points, BLS12_381/Internal.hs:965-979) is
  no 11.2.4 builtin, so the four uncompressed serde cases call the fork's
  pyblst directly: ``BlstP1Element.deserialize`` (96 bytes) and
  ``BlstP2Element.deserialize`` (192 bytes), bound in the pyblst fork's PR #1
  with blsDeserialize's semantics and built against blst v0.3.15 (6d960cd0),
  the blst cardano-node 11.2.4 links (M7.5.5b).

Every vector that vibe cannot pass is a strict xfail in
``tests/conformance/divergences/crypto.toml``.
"""

from __future__ import annotations

import hashlib
import importlib
import re
from collections.abc import Callable

import pytest
from golden_support import BLS_CASES, VRF_CASES, require_file
from uplc.ast import BuiltinByteString, BuiltInFun, BuiltInFunEvalMap, BuiltinInteger
from uplc.crypto_libs import pyblst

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
        # Not in 11.2.4: ModuleNotFoundError until the 11.3 upgrade track adds it.
        m = importlib.import_module("vibe.cardano.crypto.vrf_batchcompat")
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
_G2_GENERATOR = bytes.fromhex(
    "93e02b6052719f607dacd3a088274f65596bd0d09920b61ab5da61bbdc7f5049334cf11213945d57e5"
    "ac7d055d042b7e024aa2b2f08f0a91260805272dc51051c6e47ad4fa403b02b4510b647ae3d1770bac"
    "0326a805bbefd48056c8c121bdb8"
)
"""``compressed_generator`` (plutus-core PlutusCore/Crypto/BLS12_381/G2.hs:203-205),
i.e. ``blsCompress blsGenerator`` (BLS12_381/Internal.hs:1040-1041)."""


def _builtin(name: str) -> Callable[..., object]:
    return BuiltInFunEvalMap[getattr(BuiltInFun, f"Bls12_381_{name}")]


def _uncompress(group: str, raw: bytes) -> object:
    """``blsUncompress`` (Internal.hs:949-963) as the Plutus builtin."""
    return _builtin(f"{group}_Uncompress")(BuiltinByteString(raw))


def _equal(group: str, a: object, b: object) -> bool:
    return bool(_builtin(f"{group}_Equal")(a, b).value)  # type: ignore[attr-defined]


def _miller_loop(p: object, q: object) -> object:
    return _builtin("MillerLoop")(p, q)


def _final_verify(a: object, b: object) -> bool:
    return bool(_builtin("FinalVerify")(a, b).value)  # type: ignore[attr-defined]


def _hash_g1(msg: bytes, dst: bytes) -> object:
    """``blsHash msg (Just dst) Nothing`` is ``bls12_381_G1_hashToGroup msg dst``."""
    return _builtin("G1_HashToGroup")(BuiltinByteString(msg), BuiltinByteString(dst))


def _lines(case_id: str) -> list[bytes]:
    """``loadHexFile``: one hex string per non-empty line."""
    text = require_file(case_id).read_text()
    return [bytes.fromhex(line.strip()) for line in text.splitlines() if line.strip()]


def _pairing(raw: list[bytes]) -> None:
    p, ap, bp, apbp, axbp = (_uncompress("G1", r) for r in raw[:5])
    q, aq, bq, apbq, axbq = (_uncompress("G2", r) for r in raw[5:])
    ml, ok, mul = _miller_loop, _final_verify, _builtin("MulMlResult")
    assert ok(ml(ap, q), ml(p, aq)), "e([a]P, Q) = e(P, [a]Q)"
    assert ok(ml(ap, bq), ml(bp, aq)), "e([a]P, [b]Q) = e([b]P, [a]Q)"
    assert ok(ml(ap, bq), ml(axbp, q)), "e([a]P, [b]Q) = e([a * b]P, Q)"
    assert ok(mul(ml(ap, q), ml(bp, q)), ml(apbp, q)), "e([a]P,Q)*e([b]P,Q)"
    assert ok(ml(ap, bq), ml(p, axbq)), "e([a]P, [b]Q) = e(P, [a * b]Q)"
    assert ok(mul(ml(p, aq), ml(p, bq)), ml(p, apbq)), "e(P,[a]Q)*e(P,[b]Q)"


def _operations(raw: list[bytes]) -> None:
    for group, chunk in (("G1", raw[:6]), ("G2", raw[6:])):
        p, q, add, sub, mul, neg = (_uncompress(group, r) for r in chunk)
        add_f, neg_f = _builtin(f"{group}_Add"), _builtin(f"{group}_Neg")
        scalar_mul = _builtin(f"{group}_ScalarMul")
        assert _equal(group, add_f(p, q), add), f"{group} add"
        assert _equal(group, add_f(p, neg_f(q)), sub), f"{group} sub"
        assert _equal(group, scalar_mul(BuiltinInteger(_EC_SCALAR), q), mul), f"{group} mul"
        assert _equal(group, neg_f(p), neg), f"{group} neg"


def _blst_code(err: ValueError) -> str:
    """The ``BLSTError`` in pyblst's ``ValueError("blst error Blst(<code>)")``."""
    m = re.search(r"BLST_[A-Z_]+", str(err))
    assert m, f"no blst error code in {err!r}"
    return m[0]


def _blst_error(group: str, raw: bytes) -> str:
    """The ``BLSTError`` ``blsUncompress`` returns, from pyblst's ``ValueError``."""
    with pytest.raises(ValueError) as err:
        _uncompress(group, raw)
    return _blst_code(err.value)


_POINT_TYPES = {"G1": pyblst.BlstP1Element, "G2": pyblst.BlstP2Element}


def _deserialize(group: str, raw: bytes) -> str:
    """The ``BLSTError`` ``blsDeserialize`` returns (Internal.hs:965-979).

    No 11.2.4 Plutus builtin decodes an uncompressed point, so this calls the
    pyblst fork's ``deserialize`` (theeldermillenial/pyblst#1): a wrong length is
    ``BLST_BAD_ENCODING``, a ``blst_p{1,2}_deserialize`` error comes back as is,
    and a point outside the subgroup is ``BLST_POINT_NOT_IN_GROUP``.
    """
    with pytest.raises(ValueError) as err:
        _POINT_TYPES[group].deserialize(raw)
    return _blst_code(err.value)


def _serde(raw: list[bytes]) -> None:
    """``testVectorSerDe`` (cardano-crypto-class testlib/Test/Crypto/EllipticCurve.hs:312-364)."""
    g1_uncomp_off, g1_comp_off, g1_comp_out, g1_uncomp_out = raw[:4]
    g2_uncomp_off, g2_comp_off, g2_comp_out, g2_uncomp_out = raw[4:]
    for group, data, code in (
        ("G1", g1_comp_out, "BLST_POINT_NOT_IN_GROUP"),
        ("G1", g1_comp_off, "BLST_POINT_NOT_ON_CURVE"),
        ("G2", g2_comp_out, "BLST_POINT_NOT_IN_GROUP"),
        ("G2", g2_comp_off, "BLST_POINT_NOT_ON_CURVE"),
    ):
        assert _blst_error(group, data) == code, ("uncompress", group, code)
    for group, data, code in (
        ("G1", g1_uncomp_off, "BLST_POINT_NOT_ON_CURVE"),
        ("G1", g1_uncomp_out, "BLST_POINT_NOT_IN_GROUP"),
        ("G2", g2_uncomp_off, "BLST_POINT_NOT_ON_CURVE"),
        ("G2", g2_uncomp_out, "BLST_POINT_NOT_IN_GROUP"),
    ):
        assert _deserialize(group, data) == code, ("deserialize", group, code)


def _sig_aug(raw: list[bytes]) -> None:
    # millerLoop :: Point1 -> Point2 -> PT (BLS12_381/Internal.hs:1200), so the
    # signature and the hashed message are G1 points and the key is in G2.
    sig_raw, pk_raw = raw
    hashed = _hash_g1(b"Random value for test aug. " + b"blst is such a blast", _SIG_DST)
    sig, pk = _uncompress("G1", sig_raw), _uncompress("G2", pk_raw)
    generator = _uncompress("G2", _G2_GENERATOR)
    assert _final_verify(_miller_loop(sig, generator), _miller_loop(hashed, pk)), "valid signature"


def _large_dst(raw: list[bytes]) -> None:
    msg, large_dst, output = raw
    dst = hashlib.sha256(b"H2C-OVERSIZE-DST-" + large_dst).digest()
    assert _equal("G1", _hash_g1(msg, dst), _uncompress("G1", output))


_BLS_CHECKS: dict[str, Callable[[list[bytes]], None]] = {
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
    _BLS_CHECKS[case_id](_lines(case_id))
