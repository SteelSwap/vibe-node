"""Deterministic Ed25519 differential corpus: libsodium edge cases + seeded mutations.

vibe-node verifies Ed25519 through PyNaCl's bundled libsodium; cardano-node
11.2.4 verifies through ``crypto_sign_ed25519_verify_detached`` of the libsodium
fork it pins (input-output-hk/libsodium @ dbb48cce, vendored at
vendor/libsodium-iog). This module builds the inputs on which two libsodium
builds could disagree, so that ``test_ed25519_differential.py`` can compare
PyNaCl's verdicts against golden verdicts recorded from the pinned build.

The corpus has three parts:

1. ``crafted_cases()``: enumerated edge cases (no randomness). Every small-order
   and non-canonical point encoding as A and as R, S >= L in several forms,
   mixed-order A and R (A + T, R + T for every torsion point T), empty and long
   messages.
2. External vectors stored in ``fixtures/ed25519_differential.json``: Wycheproof
   ``ed25519_test.json`` and ed25519-speccheck ``cases.json``.
3. ``mutation_cases(sign_backend)``: ``MUTATION_KEYS`` keys, each from its own
   BLAKE2b counter-mode stream with a fixed label, each with ``MUTATIONS_PER_KEY``
   mutations (bit flips in R, S, A and the message, S + kL, small-order R/A,
   torsion added to A, foreign keys, random bytes). The honest signatures are
   produced by the backend under test, so the corpus digest recorded in the
   fixture also checks that key derivation and signing are byte-identical.

Regenerating the golden verdicts (``python ed25519_corpus.py --libsodium
<libsodium shared library built from vendor/libsodium-iog> --out <fixture>``) is
done by ``scripts/ed25519-golden.sh``, which builds the pinned libsodium as a
shared library and calls ``crypto_sign_ed25519_verify_detached`` through ctypes.

The Edwards arithmetic below is a plain RFC 8032 transcription, used only to
build crafted points (torsion points, A + T). It never decides a verdict.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

# ---------------------------------------------------------------------------
# Corpus parameters (changing any of them changes the golden fixture)
# ---------------------------------------------------------------------------

CORPUS_LABEL = b"vibe-node ed25519 differential corpus v1"
MUTATION_KEYS = 2000
MUTATIONS_PER_KEY = 50  # 2000 * 50 = 100,000 mutation verdicts

# ---------------------------------------------------------------------------
# Curve25519 / edwards25519 constants (RFC 8032 section 5.1)
# ---------------------------------------------------------------------------

P = 2**255 - 19
L = 2**252 + 27742317777372353535851937790883648493
D = (-121665 * pow(121666, P - 2, P)) % P
SQRT_M1 = pow(2, (P - 1) // 4, P)

Point = tuple[int, int, int, int]  # extended coordinates (X, Y, Z, T)


def _inv(x: int) -> int:
    return pow(x, P - 2, P)


def _add(p: Point, q: Point) -> Point:
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = (y1 - x1) * (y2 - x2) % P
    b = (y1 + x1) * (y2 + x2) % P
    c = 2 * t1 * t2 * D % P
    d = 2 * z1 * z2 % P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def _mul(k: int, p: Point) -> Point:
    q: Point = (0, 1, 1, 0)
    while k:
        if k & 1:
            q = _add(q, p)
        p = _add(p, p)
        k >>= 1
    return q


def _recover_x(y: int, sign: int) -> int | None:
    if y >= P:
        return None
    x2 = (y * y - 1) * _inv(D * y * y + 1) % P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (P + 3) // 8, P)
    if (x * x - x2) % P:
        x = x * SQRT_M1 % P
    if (x * x - x2) % P:
        return None
    if (x & 1) != sign:
        x = P - x
    return x


def _decode(enc: bytes) -> Point | None:
    """RFC 8032 decoding (canonical encodings only)."""
    y = int.from_bytes(enc, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % P)


def _encode(p: Point) -> bytes:
    x, y, z, _ = p
    zi = _inv(z)
    x, y = x * zi % P, y * zi % P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


_BASE = _decode((4 * _inv(5) % P).to_bytes(32, "little"))
assert _BASE is not None


def _base_mul(k: int) -> bytes:
    return _encode(_mul(k, _BASE))


def _h(r: bytes, a: bytes, msg: bytes) -> int:
    return int.from_bytes(hashlib.sha512(r + a + msg).digest(), "little") % L


def _sign_raw(a: int, a_enc: bytes, r: int, r_enc: bytes, msg: bytes) -> bytes:
    """A cofactorless-consistent signature for scalar ``a`` under key bytes ``a_enc``."""
    s = (r + _h(r_enc, a_enc, msg) * a) % L
    return r_enc + s.to_bytes(32, "little")


# The torsion subgroup: T8 generates the 8 points of order dividing 8.
_T8 = _decode(bytes.fromhex("26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05"))
assert _T8 is not None
TORSION: list[Point] = [_mul(k, _T8) for k in range(8)]


def small_order_encodings() -> list[bytes]:
    """Every byte encoding of a small-order point, canonical or not.

    The 8 canonical torsion encodings, their sign-bit-flipped twins (a "negative
    zero" x for the identity and the order-2 point, the other root otherwise), and
    the non-canonical ``y + p`` encodings with either sign bit.
    """
    out: list[bytes] = []
    for t in TORSION:
        enc = _encode(t)
        out.append(enc)
        out.append(enc[:31] + bytes([enc[31] ^ 0x80]))
    for y in range(P, 2**255):  # the 19 non-canonical y values
        for sign in (0, 1):
            out.append((y | (sign << 255)).to_bytes(32, "little"))
    # Deduplicate, keep order.
    return list(dict.fromkeys(out))


# ---------------------------------------------------------------------------
# Deterministic randomness: BLAKE2b-512 in counter mode
# ---------------------------------------------------------------------------


class Stream:
    """A byte stream fully determined by its label (no ``random`` module)."""

    def __init__(self, label: bytes) -> None:
        self._label = label
        self._counter = 0
        self._buf = b""

    def take(self, n: int) -> bytes:
        while len(self._buf) < n:
            block = hashlib.blake2b(
                self._counter.to_bytes(8, "little"), key=self._label[:64], digest_size=64
            ).digest()
            self._buf += block
            self._counter += 1
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def below(self, n: int) -> int:
        """A uniform integer in ``[0, n)`` (rejection sampling)."""
        if n <= 1:
            return 0
        nbytes = (n.bit_length() + 7) // 8 + 1
        bound = (256**nbytes // n) * n
        while True:
            v = int.from_bytes(self.take(nbytes), "little")
            if v < bound:
                return v % n


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Case:
    name: str
    vk: bytes
    msg: bytes
    sig: bytes


def _flip(b: bytes, bit: int) -> bytes:
    arr = bytearray(b)
    arr[bit // 8] ^= 1 << (bit % 8)
    return bytes(arr)


def crafted_cases() -> list[Case]:
    """Enumerated edge cases (deterministic, no backend needed)."""
    st = Stream(CORPUS_LABEL + b" crafted")
    cases: list[Case] = []
    small = small_order_encodings()
    msg = st.take(32)

    # An honest key from a raw scalar, and an honest signature.
    a = st.below(L - 1) + 1
    a_enc = _base_mul(a)
    r = st.below(L - 1) + 1
    r_enc = _base_mul(r)
    honest = _sign_raw(a, a_enc, r, r_enc, msg)
    cases.append(Case("honest", a_enc, msg, honest))

    # Small-order / non-canonical A x small-order R, S = 0 and S = 1.
    for i, av in enumerate(small):
        for j, rv in enumerate(small):
            cases.append(Case(f"smallA[{i}] smallR[{j}] S=0", av, msg, rv + bytes(32)))
        cases.append(Case(f"smallA[{i}] R=honest S=honest", av, msg, honest))
        cases.append(
            Case(f"smallA[{i}] R=B S=1", av, msg, _base_mul(1) + (1).to_bytes(32, "little"))
        )
    # Honest A, small-order R with S such that SB = hA would hold for R = identity.
    for j, rv in enumerate(small):
        s = (_h(rv, a_enc, msg) * a) % L
        cases.append(Case(f"honestA smallR[{j}] S=h*a", a_enc, msg, rv + s.to_bytes(32, "little")))
        cases.append(Case(f"honestA smallR[{j}] S=honest", a_enc, msg, rv + honest[32:]))

    # Non-canonical encodings of points that are not small order: y in [2, 19) + p.
    for y in range(2, 19):
        for sign in (0, 1):
            enc = ((y + P) | (sign << 255)).to_bytes(32, "little")
            cases.append(Case(f"A=y{y}+p sign{sign}", enc, msg, honest))
            cases.append(Case(f"R=y{y}+p sign{sign}", a_enc, msg, enc + honest[32:]))

    # S >= L in every representable form, plus high bits.
    s_val = int.from_bytes(honest[32:], "little")
    k = 1
    while s_val + k * L < 2**256:
        cases.append(
            Case(f"S+{k}L", a_enc, msg, honest[:32] + (s_val + k * L).to_bytes(32, "little"))
        )
        k += 1
    for s_edge, label in (
        (L, "S=L"),
        (L - 1, "S=L-1"),
        (L + 1, "S=L+1"),
        (2**253, "S=2^253"),
        (2**255, "S=2^255"),
        (2**256 - 1, "S=2^256-1"),
        (0, "S=0"),
    ):
        cases.append(Case(label, a_enc, msg, honest[:32] + s_edge.to_bytes(32, "little")))
    for bit in range(248, 256):
        cases.append(Case(f"S bit {bit} flipped", a_enc, msg, _flip(honest, 256 + bit)))

    # Mixed-order A = aB + T: verdict depends on h mod 8 (cofactorless check).
    for t_idx, t in enumerate(TORSION):
        for m_idx in range(16):
            m = st.take(1 + m_idx)
            a2 = st.below(L - 1) + 1
            a2_enc = _encode(_add(_mul(a2, _BASE), t))
            r2 = st.below(L - 1) + 1
            r2_enc = _base_mul(r2)
            cases.append(
                Case(f"mixedA T{t_idx} m{m_idx}", a2_enc, m, _sign_raw(a2, a2_enc, r2, r2_enc, m))
            )
            # Mixed-order R = rB + T with S computed over that R.
            r3_enc = _encode(_add(_mul(r2, _BASE), t))
            cases.append(
                Case(f"mixedR T{t_idx} m{m_idx}", a_enc, m, _sign_raw(a, a_enc, r2, r3_enc, m))
            )

    # Message lengths: empty, 1 byte, block boundaries, 64 KiB, 1 MiB.
    for n in (0, 1, 63, 64, 111, 112, 127, 128, 129, 65536, 1 << 20):
        m = st.take(n)
        sig = _sign_raw(a, a_enc, r, r_enc, m)
        cases.append(Case(f"len {n}", a_enc, m, sig))
        if n:
            cases.append(Case(f"len {n} last bit flipped", a_enc, _flip(m, 8 * n - 1), sig))
        cases.append(Case(f"len {n} extra byte", a_enc, m + b"\x00", sig))

    # Degenerate keys and signatures.
    for name, vk, sig in (
        ("zero vk zero sig", bytes(32), bytes(64)),
        ("ff vk ff sig", b"\xff" * 32, b"\xff" * 64),
        ("vk=B sig=zero", _base_mul(1), bytes(64)),
        ("honest vk, sig of other message", a_enc, _sign_raw(a, a_enc, r, r_enc, b"other")),
        ("negated A", a_enc[:31] + bytes([a_enc[31] ^ 0x80]), honest),
    ):
        cases.append(Case(name, vk, msg, sig))
    return cases


SignBackend = tuple[Callable[[bytes], bytes], Callable[[bytes, bytes], bytes]]
"""``(derive_vk(seed), sign(seed, msg))`` of the backend that produces honest signatures."""


MUTATION_CHUNK = 100
"""Keys per fixture chunk: each chunk is checked by its own test case (CI runs them in parallel)."""


def _key_stream(key_idx: int) -> Stream:
    return Stream(CORPUS_LABEL + b" key " + key_idx.to_bytes(4, "little"))


def mutation_cases(backend: SignBackend, keys: range = range(MUTATION_KEYS)) -> Iterator[Case]:
    """``MUTATIONS_PER_KEY`` seeded mutations of an honest signature, for each key in ``keys``.

    Every key has its own stream, so any range of keys can be generated alone.
    """
    derive_vk, sign = backend
    small = small_order_encodings()
    for key_idx in keys:
        st = _key_stream(key_idx)
        seed = st.take(32)
        vk = derive_vk(seed)
        # A foreign, valid key: the previous key's (its seed is its stream's first 32 bytes).
        prev_vk = derive_vk(_key_stream(key_idx - 1).take(32)) if key_idx else _base_mul(7)
        n = st.below(97) if st.below(8) else st.below(4096)
        msg = st.take(n)
        sig = sign(seed, msg)
        for mut_idx in range(MUTATIONS_PER_KEY):
            kind = st.below(20)
            v, m, s = vk, msg, sig
            if kind == 0:
                pass  # untouched
            elif kind == 1:
                s = _flip(s, st.below(512))
            elif kind == 2:
                s = _flip(s, st.below(256))  # R
            elif kind == 3:
                s = _flip(s, 256 + st.below(256))  # S
            elif kind == 4:
                v = _flip(v, st.below(256))
            elif kind == 5:
                m = _flip(m, st.below(8 * len(m))) if m else b"\x00"
            elif kind == 6:
                s_int = int.from_bytes(s[32:], "little") + L * (1 + st.below(15))
                s = s[:32] + (s_int % 2**256).to_bytes(32, "little")
            elif kind == 7:
                s = s[:63] + bytes([s[63] | (0x20 << st.below(3))])
            elif kind == 8:
                s = small[st.below(len(small))] + s[32:]
            elif kind == 9:
                v = small[st.below(len(small))]
            elif kind == 10:
                v = prev_vk
            elif kind == 11:
                v = st.take(32)
            elif kind == 12:
                m = m[:-1] if m and st.below(2) else m + st.take(1)
            elif kind == 13:
                s = st.take(64)
            elif kind == 14:
                v = v[:31] + bytes([v[31] ^ 0x80])
            elif kind == 15:
                s = st.take(32) + s[32:]
            elif kind == 16:
                pt = _decode(v)
                assert pt is not None
                v = _encode(_add(pt, TORSION[st.below(8)]))
            elif kind == 17:
                s_int = (L - int.from_bytes(s[32:], "little")) % L
                s = s[:32] + s_int.to_bytes(32, "little")
            elif kind == 18:
                s = s[32:] + s[:32]
            else:
                v, m, s = vk, msg, sign(seed, msg + bytes([mut_idx]))
            yield Case(f"mut {key_idx}/{mut_idx} kind {kind}", v, m, s)


# ---------------------------------------------------------------------------
# Verdict packing and the golden fixture
# ---------------------------------------------------------------------------

FIXTURE = Path(__file__).parent / "fixtures" / "ed25519_differential.json"


def pack_verdicts(verdicts: list[bool]) -> str:
    """Verdicts as a base64 little-endian bitstring (bit i = verdict i)."""
    out = bytearray((len(verdicts) + 7) // 8)
    for i, ok in enumerate(verdicts):
        if ok:
            out[i // 8] |= 1 << (i % 8)
    return base64.b64encode(bytes(out)).decode()


def unpack_verdicts(packed: str, n: int) -> list[bool]:
    raw = base64.b64decode(packed)
    return [bool(raw[i // 8] >> (i % 8) & 1) for i in range(n)]


def corpus_digest(cases: list[Case]) -> str:
    """SHA-256 over every (vk, msg, sig), length-prefixed."""
    h = hashlib.sha256()
    for c in cases:
        for part in (c.vk, c.msg, c.sig):
            h.update(len(part).to_bytes(4, "little"))
            h.update(part)
    return h.hexdigest()


def _main() -> None:  # pragma: no cover - golden regeneration tool
    import argparse
    import ctypes

    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument(
        "--libsodium", required=True, help="shared libsodium built from vendor/libsodium-iog"
    )
    ap.add_argument(
        "--wycheproof", required=True, help="Wycheproof testvectors_v1/ed25519_test.json"
    )
    ap.add_argument("--speccheck", required=True, help="ed25519-speccheck cases.json")
    ap.add_argument("--out", default=str(FIXTURE))
    args = ap.parse_args()

    lib = ctypes.CDLL(args.libsodium)
    if lib.sodium_init() < 0:
        raise SystemExit("sodium_init failed")
    lib.sodium_version_string.restype = ctypes.c_char_p
    version = lib.sodium_version_string().decode()
    verify_detached = lib.crypto_sign_ed25519_verify_detached
    verify_detached.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_ulonglong,
        ctypes.c_char_p,
    ]

    def verify(c: Case) -> bool:
        assert len(c.vk) == 32 and len(c.sig) == 64
        return verify_detached(c.sig, c.msg, len(c.msg), c.vk) == 0

    def derive_vk(seed: bytes) -> bytes:
        pk, sk = ctypes.create_string_buffer(32), ctypes.create_string_buffer(64)
        assert lib.crypto_sign_ed25519_seed_keypair(pk, sk, seed) == 0
        return pk.raw

    def sign(seed: bytes, msg: bytes) -> bytes:
        pk, sk = ctypes.create_string_buffer(32), ctypes.create_string_buffer(64)
        assert lib.crypto_sign_ed25519_seed_keypair(pk, sk, seed) == 0
        sig = ctypes.create_string_buffer(64)
        assert (
            lib.crypto_sign_ed25519_detached(sig, None, msg, ctypes.c_ulonglong(len(msg)), sk) == 0
        )
        return sig.raw

    external: list[dict[str, object]] = []
    wy = json.loads(Path(args.wycheproof).read_text())
    for group in wy["testGroups"]:
        pk = group["publicKey"]["pk"]
        for t in group["tests"]:
            external.append(
                {
                    "source": "wycheproof",
                    "id": t["tcId"],
                    "vk": pk,
                    "msg": t["msg"],
                    "sig": t["sig"],
                    "expected": t["result"],
                }
            )
    for i, c in enumerate(json.loads(Path(args.speccheck).read_text())):
        external.append(
            {
                "source": "speccheck",
                "id": i,
                "vk": c["pub_key"],
                "msg": c["message"],
                "sig": c["signature"],
            }
        )
    for e in external:
        vk, sig = bytes.fromhex(str(e["vk"])), bytes.fromhex(str(e["sig"]))
        if len(vk) != 32 or len(sig) != 64:
            e["libsodium"] = "SIZE_ERROR"
        else:
            e["libsodium"] = (
                "ACCEPT" if verify(Case("", vk, bytes.fromhex(str(e["msg"])), sig)) else "REJECT"
            )

    crafted = crafted_cases()
    chunks = []
    accepted = 0
    for start in range(0, MUTATION_KEYS, MUTATION_CHUNK):
        keys = range(start, min(start + MUTATION_CHUNK, MUTATION_KEYS))
        cases = list(mutation_cases((derive_vk, sign), keys))
        verdicts = [verify(c) for c in cases]
        accepted += sum(verdicts)
        chunks.append(
            {
                "keys": [keys.start, keys.stop],
                "count": len(cases),
                "digest": corpus_digest(cases),
                "verdicts": pack_verdicts(verdicts),
            }
        )
    fixture = {
        "libsodium": version,
        "libsodium_source": "input-output-hk/libsodium @ dbb48cce5429cb6585c9034f002568964f1ce567",
        "generator": "packages/vibe-cardano/tests/crypto/ed25519_corpus.py (scripts/ed25519-golden.sh)",
        "sources": {
            "wycheproof": "C2SP/wycheproof @ cb2308fa testvectors_v1/ed25519_test.json",
            "speccheck": "novifinancial/ed25519-speccheck @ 65519336 cases.json",
        },
        "external": external,
        "crafted": {
            "count": len(crafted),
            "digest": corpus_digest(crafted),
            "verdicts": pack_verdicts([verify(c) for c in crafted]),
        },
        "mutations": {
            "keys": MUTATION_KEYS,
            "per_key": MUTATIONS_PER_KEY,
            "count": sum(c["count"] for c in chunks),
            "chunks": chunks,
        },
    }
    Path(args.out).write_text(json.dumps(fixture, indent=1) + "\n")
    print(
        f"libsodium {version}: {len(external)} external, {len(crafted)} crafted, "
        f"{fixture['mutations']['count']} mutations ({accepted} accepted) -> {args.out}"
    )


if __name__ == "__main__":  # pragma: no cover
    _main()
