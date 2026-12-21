"""Malformed and edge-case flat programs are accepted or rejected exactly as plutus-core 1.71 does (m7.5.1).

Each case is a flat-encoded program: hand-built edge cases (trailing bytes,
flipped padding bits, ``constr`` tags at 2^64, 200k-deep nesting, Word64
overflow, non-canonical integers and chunks, bad type tags and kinds, BLS
constants, invalid ``Value``\\s and UTF-8, ``constr``/``case`` before 1.1.0,
free variables) plus seeded mutations of conformance-corpus programs
(appended bytes, truncation, every padding bit flipped, random bit flips).

The expected outcome of every case is Haskell's: what ``uplc convert --if
flat --of flat`` of plutus 1.71.0.0 (the oracle sidecar's ``/convert``)
returned for it, frozen in ``flat_mutations.golden.json`` as ``null``
(rejected) or the program Haskell re-encoded. ``uplc`` decodes with
``UnrestrictedProgram`` and then names the variables, so a free variable is a
rejection there; the comparison applies
:func:`~vibe.cardano.plutus.core.term.check_closed` the same way.

On chain ``deserialiseScript`` does not name variables, so for every rejected
case the golden also freezes *which* step rejected it, read from ``uplc``'s
stderr: ``"flat"`` (``Flat deserialisation failure``) or ``"free_index"``
(``FreeIndex``). A case Haskell's flat decoder rejects must be rejected by
:func:`~vibe.cardano.plutus.core.flat.decode_program` itself, not only by the
closedness check.

* ``golden`` tests replay the frozen answers in CI (no Haskell needed).
* The ``oracle`` test re-asks the live sidecar and must reproduce the file.

Regenerate (sidecar running, ``VIBE_PLUTUS_ORACLE_URL`` set)::

    uv run python packages/vibe-cardano/tests/plutus/core/test_flat_mutations.py
"""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path

import pytest

from vibe.cardano.plutus.core.flat import FlatDecodeError, decode_program, encode_program
from vibe.cardano.plutus.core.term import FreeVariableError, check_closed

ROOT = Path(__file__).resolve().parents[5]
CORPUS = ROOT / "vendor/plutus/plutus-conformance/test-cases/uplc/evaluation"
GOLDEN = Path(__file__).with_name("flat_mutations.golden.json")
SEED = 7511
CORPUS_STRIDE = 12  # mutate every 12th corpus program
INLINE_LIMIT = 512  # outputs longer than this are frozen as a SHA-256


# --- a raw bit builder (independent of the module under test) -------------------------


class Bits:
    """Big-endian bit string builder for hand-made flat inputs."""

    def __init__(self) -> None:
        self.bits: list[int] = []

    def put(self, width: int, value: int) -> Bits:
        self.bits += [(value >> (width - 1 - i)) & 1 for i in range(width)]
        return self

    def bit(self, b: int) -> Bits:
        self.bits.append(b)
        return self

    def varint(self, n: int) -> Bits:
        while True:
            low, n = n & 0x7F, n >> 7
            self.put(8, low | (0x80 if n else 0))
            if not n:
                return self

    def raw_bytes(self, groups: list[int]) -> Bits:
        for g in groups:
            self.put(8, g)
        return self

    def version(self, a: int, b: int, c: int) -> Bits:
        return self.varint(a).varint(b).varint(c)

    def term_tag(self, t: int) -> Bits:
        return self.put(4, t)

    def type_tags(self, tags: list[int]) -> Bits:
        for t in tags:
            self.bit(1).put(4, t)
        return self.bit(0)

    def filler(self) -> Bits:
        while len(self.bits) % 8 != 7:
            self.bit(0)
        return self.bit(1)

    def bytestring(self, b: bytes, chunk: int = 255) -> Bits:
        self.filler()
        for i in range(0, len(b), chunk):
            part = b[i : i + chunk]
            self.put(8, len(part))
            for x in part:
                self.put(8, x)
        return self.put(8, 0)

    def integer(self, i: int) -> Bits:
        return self.varint((i << 1) if i >= 0 else ((-i << 1) - 1))

    def done(self) -> bytes:
        """Close with the post-aligned filler and return the bytes."""
        self.filler()
        out = bytearray()
        for i in range(0, len(self.bits), 8):
            v = 0
            for b in self.bits[i : i + 8]:
                v = (v << 1) | b
            out.append(v)
        return bytes(out)

    def unpadded(self) -> bytes:
        """The bits so far, zero-padded to a byte, with no closing filler."""
        bits = self.bits + [0] * (-len(self.bits) % 8)
        return bytes(int("".join(map(str, bits[i : i + 8])), 2) for i in range(0, len(bits), 8))


def v110() -> Bits:
    return Bits().version(1, 1, 0)


def con(b: Bits, tags: list[int]) -> Bits:
    return b.term_tag(4).type_tags(tags)


def value_const(b: Bits, outer: list[tuple[bytes, list[tuple[bytes, int]]]]) -> Bits:
    con(b, [13])
    for cs, toks in outer:
        b.bit(1).bytestring(cs)
        for tn, q in toks:
            b.bit(1).bytestring(tn).integer(q)
        b.bit(0)
    return b.bit(0)


# --- the cases ---------------------------------------------------------------------------


def hand_cases() -> dict[str, bytes]:
    c: dict[str, bytes] = {}
    base = con(v110(), [0]).integer(1)
    c["int-1"] = Bits().version(1, 1, 0).term_tag(4).type_tags([0]).integer(1).done()
    good = c["int-1"]
    c["empty-input"] = b""
    c["version-only"] = Bits().version(1, 1, 0).unpadded()
    c["no-final-filler"] = base.unpadded()
    for extra in (b"\x00", b"\x01", b"\xff", b"\x00\x01"):
        c[f"int-1-append-{extra.hex()}"] = good + extra
    c["int-1-truncated"] = good[:-1]
    # A final filler that spans a whole extra zero byte (non-canonical, accepted by flat).
    b = con(v110(), [0]).integer(1)
    while len(b.bits) % 8:
        b.bit(0)
    b.put(8, 0)
    b.put(8, 1)
    c["filler-spans-bytes"] = b.unpadded()
    # Versions.
    c["version-1.0.0-int"] = Bits().version(1, 0, 0).term_tag(4).type_tags([0]).integer(1).done()
    c["version-huge"] = Bits().version(2**70, 3, 2**65).term_tag(6).done()
    c["version-0.0.0-error"] = Bits().version(0, 0, 0).term_tag(6).done()
    # constr / case gating and Word64 bounds.
    for ver in ((1, 0, 0), (1, 1, 0), (1, 2, 0)):
        tag = ".".join(map(str, ver))
        c[f"constr-{tag}"] = Bits().version(*ver).term_tag(8).varint(3).bit(0).done()
        c[f"case-{tag}"] = (
            Bits()
            .version(*ver)
            .term_tag(9)
            .term_tag(8)
            .varint(0)
            .bit(0)
            .bit(1)
            .term_tag(6)
            .bit(0)
            .done()
        )
    c["constr-tag-2^64-1"] = v110().term_tag(8).varint(2**64 - 1).bit(0).done()
    c["constr-tag-2^64"] = v110().term_tag(8).varint(2**64).bit(0).done()
    c["constr-tag-10th-byte-1"] = v110().term_tag(8).raw_bytes([0x80] * 9 + [0x01]).bit(0).done()
    c["constr-tag-10th-byte-2"] = v110().term_tag(8).raw_bytes([0x80] * 9 + [0x02]).bit(0).done()
    c["constr-tag-10th-byte-continues"] = (
        v110().term_tag(8).raw_bytes([0x80] * 9 + [0x81, 0x00]).bit(0).done()
    )
    c["constr-tag-overlong"] = v110().term_tag(8).raw_bytes([0x85, 0x80, 0x00]).bit(0).done()
    c["constr-2-fields"] = (
        v110().term_tag(8).varint(0).bit(1).term_tag(6).bit(1).term_tag(6).bit(0).done()
    )
    c["case-no-branches"] = v110().term_tag(9).term_tag(6).bit(0).done()
    # Variables.
    c["var-0"] = v110().term_tag(0).varint(0).done()
    c["lam-var-1"] = v110().term_tag(2).term_tag(0).varint(1).done()
    c["lam-var-2"] = v110().term_tag(2).term_tag(0).varint(2).done()
    c["lam-var-overlong-1"] = v110().term_tag(2).term_tag(0).raw_bytes([0x81, 0x80, 0x00]).done()
    c["var-2^64"] = v110().term_tag(2).term_tag(0).varint(2**64).done()
    # Term and builtin tags.
    for t in range(10, 16):
        c[f"term-tag-{t}"] = v110().term_tag(t).done()
    for f in (0, 100, 101, 104, 105, 106, 127):
        c[f"builtin-{f}"] = v110().term_tag(7).put(7, f).done()
    # Deep nesting (Haskell's decoder is not depth-limited).
    b = v110()
    for _ in range(200_000):
        b.term_tag(1)
    c["delay-200k"] = b.term_tag(6).done()
    b = v110()
    for _ in range(100_000):
        b.term_tag(2)
    c["lam-100k-var-100k"] = b.term_tag(0).varint(100_000).done()
    b = v110()
    for _ in range(50_000):
        b.term_tag(3)
    b.term_tag(6)
    for _ in range(50_000):
        b.term_tag(6)
    c["apply-50k-left"] = b.done()
    b = v110()
    for _ in range(30_000):
        b.term_tag(8).varint(0).bit(1)
    b.term_tag(6)
    for _ in range(30_000):
        b.bit(0)
    c["constr-30k-deep"] = b.done()
    # Constant types: tags, kinds, depth.
    c["type-tag-14"] = con(v110(), [14]).done()
    c["type-tag-15"] = con(v110(), [15]).done()
    c["type-none"] = con(v110(), []).done()
    c["type-list-unapplied"] = con(v110(), [5]).done()
    c["type-apply-bytestring"] = con(v110(), [7, 1, 0]).done()
    c["type-apply-missing-arg"] = con(v110(), [7, 5]).done()
    c["type-pair-partial"] = con(v110(), [7, 6, 0]).done()
    c["type-pair-int-int"] = con(v110(), [7, 7, 6, 0, 0]).integer(1).integer(-2).done()
    c["type-extra-tag"] = con(v110(), [0, 0]).integer(1).done()
    c["type-list-of-list-arg"] = con(v110(), [7, 5, 5]).done()
    c["type-pair-of-unapplied"] = con(v110(), [7, 7, 6, 5, 0]).done()
    deep = [7, 5] * 3000 + [0]
    c["type-list-3000-deep-empty"] = con(v110(), deep).bit(0).done()
    c["array-int"] = con(v110(), [7, 12, 0]).bit(1).integer(5).bit(1).integer(-7).bit(0).done()
    b = con(v110(), [7, 5, 3])
    for _ in range(1000):
        b.bit(1)
    c["list-1000-units"] = b.bit(0).done()
    c["bool-true"] = con(v110(), [4]).bit(1).done()
    c["unit"] = con(v110(), [3]).done()
    # Integers.
    c["integer-huge"] = con(v110(), [0]).integer(-(3**5000)).done()
    c["integer-overlong"] = con(v110(), [0]).raw_bytes([0x82, 0x80, 0x80, 0x00]).done()
    # Byte strings and strings.
    c["bytes-empty"] = con(v110(), [1]).bytestring(b"").done()
    c["bytes-600"] = con(v110(), [1]).bytestring(bytes(range(256)) * 2 + bytes(88)).done()
    c["bytes-1byte-chunks"] = con(v110(), [1]).bytestring(b"abcdef", chunk=1).done()
    b = con(v110(), [1])
    b.bit(1)  # a filler that ends mid-byte
    c["bytes-misaligned-filler"] = b.put(8, 1).put(8, 0x41).put(8, 0).done()
    b = con(v110(), [1])
    b.filler()
    c["bytes-chunk-too-long"] = b.put(8, 5).put(8, 0x41).unpadded()
    c["string-ascii"] = con(v110(), [2]).bytestring(b"hello").done()
    c["string-utf8"] = con(v110(), [2]).bytestring("λ∀😀".encode()).done()
    c["string-invalid-ff"] = con(v110(), [2]).bytestring(b"\xff").done()
    c["string-overlong-nul"] = con(v110(), [2]).bytestring(b"\xc0\x80").done()
    c["string-surrogate"] = con(v110(), [2]).bytestring(b"\xed\xa0\x80").done()
    c["string-truncated-seq"] = con(v110(), [2]).bytestring(b"\xe2\x82").done()
    # BLS12-381 constants never decode from flat.
    for t in (9, 10, 11):
        c[f"bls-type-{t}"] = con(v110(), [t]).bytestring(bytes(48)).done()
    # Data: invalid CBOR is rejected while decoding.
    c["data-invalid-cbor"] = con(v110(), [8]).bytestring(b"\xff").done()
    c["data-trailing-cbor"] = con(v110(), [8]).bytestring(b"\x01\x01").done()
    # Values.
    cs1, cs2 = b"\x01" * 28, b"\x02" * 28
    c["value-empty"] = value_const(v110(), []).done()
    c["value-ok"] = value_const(v110(), [(cs1, [(b"", 5), (b"a", -1)]), (cs2, [(b"t", 1)])]).done()
    c["value-currency-unsorted"] = value_const(
        v110(), [(cs2, [(b"", 1)]), (cs1, [(b"", 1)])]
    ).done()
    c["value-currency-dup"] = value_const(v110(), [(cs1, [(b"", 1)]), (cs1, [(b"a", 1)])]).done()
    c["value-token-unsorted"] = value_const(v110(), [(cs1, [(b"b", 1), (b"a", 1)])]).done()
    c["value-token-dup"] = value_const(v110(), [(cs1, [(b"a", 1), (b"a", 2)])]).done()
    c["value-zero-qty"] = value_const(v110(), [(cs1, [(b"a", 0)])]).done()
    c["value-empty-inner"] = value_const(v110(), [(cs1, [])]).done()
    c["value-key-32"] = value_const(v110(), [(b"\x03" * 32, [(b"\x04" * 32, 1)])]).done()
    c["value-currency-33"] = value_const(v110(), [(b"\x03" * 33, [(b"", 1)])]).done()
    c["value-token-33"] = value_const(v110(), [(cs1, [(b"\x04" * 33, 1)])]).done()
    c["value-qty-max"] = value_const(v110(), [(cs1, [(b"", 2**127 - 1)])]).done()
    c["value-qty-min"] = value_const(v110(), [(cs1, [(b"", -(2**127))])]).done()
    c["value-qty-over"] = value_const(v110(), [(cs1, [(b"", 2**127)])]).done()
    c["value-qty-under"] = value_const(v110(), [(cs1, [(b"", -(2**127) - 1)])]).done()
    c["value-empty-currency"] = value_const(v110(), [(b"", [(b"", 1)])]).done()
    return c


def corpus_cases() -> dict[str, bytes]:
    """Seeded mutations of every ``CORPUS_STRIDE``-th corpus ``.flat`` program."""
    rng = random.Random(SEED)
    files = sorted(CORPUS.rglob("*.flat"))[::CORPUS_STRIDE]
    c: dict[str, bytes] = {}
    for f in files:
        raw = f.read_bytes()
        name = f.relative_to(CORPUS).parent.as_posix()
        if not raw:
            continue
        c[f"{name}:append-00"] = raw + b"\x00"
        c[f"{name}:append-01"] = raw + b"\x01"
        c[f"{name}:truncate"] = raw[:-1]
        last = raw[-1]
        for i in range(8):
            c[f"{name}:last-byte-bit-{i}"] = raw[:-1] + bytes([last ^ (1 << i)])
        for k in range(2):
            pos = rng.randrange(len(raw) * 8)
            mutated = bytearray(raw)
            mutated[pos // 8] ^= 0x80 >> (pos % 8)
            c[f"{name}:flip-{k}-at-{pos}"] = bytes(mutated)
    return c


def all_cases() -> dict[str, bytes]:
    return {**hand_cases(), **corpus_cases()}


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _freeze(out: bytes | None) -> str | None:
    if out is None:
        return None
    return out.hex() if len(out) <= INLINE_LIMIT else "sha256:" + _sha(out)


def vibe_convert(raw: bytes) -> tuple[bytes | None, str | None]:
    """What ``uplc convert --if flat --of flat`` does: decode, name (closedness), re-encode.

    Returns the re-encoded program, or ``None`` and the step that rejected it
    (``"flat"`` or ``"free_index"``).
    """
    try:
        program = decode_program(raw)
    except FlatDecodeError:
        return None, "flat"
    try:
        check_closed(program.term)
    except FreeVariableError:
        return None, "free_index"
    return encode_program(program), None


_DATA_STUB = "m7.5.2-plutus-data implements"


def data_pending(exc: NotImplementedError) -> None:
    """Mark the test xfail only on the ``decode_data``/``encode_data`` contract stub (module 5.2); re-raise anything else."""
    if not str(exc).startswith(_DATA_STUB):
        raise exc
    pytest.xfail(f"Data CBOR codec not implemented yet (module 5.2): {exc}")


def _rejected_by(stderr: str) -> str:
    """Which ``uplc`` step rejected a program, from its stderr."""
    if "FreeIndex" in stderr:
        return "free_index"
    if "Flat deserialisation failure" in stderr:
        return "flat"
    raise AssertionError(f"unrecognised uplc rejection: {stderr[:200]!r}")


def _haskell_answer(oracle, raw: bytes) -> dict:
    out, stderr = oracle.convert_with_stderr(flat=raw)
    answer: dict = {"haskell": _freeze(out)}
    if out is None:
        answer["rejected_by"] = _rejected_by(stderr)
    return answer


# --- tests ---------------------------------------------------------------------------------

_CASES = all_cases()
_GOLDEN: dict = json.loads(GOLDEN.read_text()) if GOLDEN.exists() else {}


@pytest.mark.golden
def test_golden_covers_every_case() -> None:
    """The frozen file was generated from exactly these inputs."""
    assert set(_GOLDEN) == set(_CASES)
    drift = [n for n, raw in _CASES.items() if _GOLDEN[n]["input_sha256"] != _sha(raw)]
    assert not drift, f"inputs changed since the golden was frozen: {drift[:5]}"


@pytest.mark.golden
@pytest.mark.parametrize("name", sorted(_CASES))
def test_flat_mutation_matches_haskell(name: str) -> None:
    """Accept/reject and the re-encoded program agree with plutus-core 1.71."""
    raw = _CASES[name]
    try:
        ours, rejected_by = vibe_convert(raw)
    except NotImplementedError as exc:  # pragma: no cover - until module 5.2 lands
        data_pending(exc)
    assert _freeze(ours) == _GOLDEN[name]["haskell"]
    assert rejected_by == _GOLDEN[name].get("rejected_by")


@pytest.mark.oracle
def test_golden_reproduced_by_live_sidecar() -> None:
    """The live sidecar (plutus 1.71 ``uplc``) still gives every frozen answer."""
    from vibe.cardano.testing.plutus_oracle import plutus_oracle_from_env

    oracle = plutus_oracle_from_env()
    if oracle is None:
        pytest.skip("VIBE_PLUTUS_ORACLE_URL not set")
    with oracle:
        live = {n: _haskell_answer(oracle, raw) for n, raw in _CASES.items()}
    frozen = {n: {k: v for k, v in g.items() if k != "input_sha256"} for n, g in _GOLDEN.items()}
    assert frozen == live


def _regenerate() -> None:
    from vibe.cardano.testing.plutus_oracle import plutus_oracle_from_env

    oracle = plutus_oracle_from_env()
    if oracle is None:
        raise SystemExit("set VIBE_PLUTUS_ORACLE_URL to the plutus oracle sidecar")
    with oracle:
        uplc = oracle.health()["uplc"].split(" ")[0]
        golden = {
            n: {"input_sha256": _sha(raw), **_haskell_answer(oracle, raw)}
            for n, raw in sorted(_CASES.items())
        }
    GOLDEN.write_text(json.dumps(golden, indent=1, sort_keys=True) + "\n")
    rejected = sum(g["haskell"] is None for g in golden.values())
    print(f"froze {len(golden)} cases from uplc {uplc}: {rejected} rejected")


if __name__ == "__main__":
    _regenerate()
