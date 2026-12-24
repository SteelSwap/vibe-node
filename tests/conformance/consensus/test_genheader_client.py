"""The gen-header client parses Haskell's output exactly and fails closed (no Docker).

m7.0.10c ships ouroboros-consensus 5.5.0.0's own ``gen-header`` in the
ledger-oracle image (``infra/ledger-oracle/README.md``, "Header generator
(gen-header)") and a client for it, ``vibe.tools.oracle.genheader``. These
tests run in default CI without Docker:

* the recorded output of a dev build (``fixtures/gen-header/``: one
  ``generate --count 8`` and its ``validate`` lines, a ``validate`` run on
  tampered samples, and the image's ``versions.json``) parses, and the
  client's re-encoding of the samples parses back to the same values;
* every parser rejects what Haskell would never print (unknown fields and
  constructors, bad hex, wrong key sizes, a verdict for another mutation);
* the client and the vector generator refuse an unpinned image, and nothing
  is written with one;
* the seeded exporter (``gen-header-seeded``, ours): its recorded output
  parses exactly as ``generate``'s does, the client checks seed and count,
  ``samples.jsonl.gz`` is written reproducibly, the meta's seeds parse
  strictly, and ``--check`` regenerates every batch from its seed;
* the Haskell sources the Dockerfile compiles and checks are the vendored
  ones at the 11.2.4 pin.

The live Docker run is ``test_genheader_oracle.py`` (marked ``oracle``).
"""

from __future__ import annotations

import copy
import dataclasses
import gzip
import hashlib
import io
import json
import re
from collections.abc import Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.oracle import genheader, genheader_vectors, ledger
from vibe.tools.oracle.genheader import (
    CONTEXT_FIELDS,
    EXPECTED_ERROR,
    HASKELL_SOURCES,
    MUTATIONS,
    SEED_MAX,
    GenHeader,
    GenHeaderError,
    Sample,
    decode_haskell_string,
    encode_samples,
    parse_samples,
    parse_validation,
    parse_versions,
)

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[3]
CONSENSUS = ROOT / "vendor" / "ouroboros-consensus"
FIXTURES = Path(__file__).parent / "fixtures" / "gen-header"
FAKE_ID = "sha256:" + "ab" * 32


def _fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@pytest.fixture(scope="module")
def samples() -> tuple[Sample, ...]:
    return parse_samples(_fixture("generate.json"))


def _raw() -> list[Any]:
    return json.loads(_fixture("generate.json"))


# --------------------------------------------------------------------------
# Recorded dev-build output
# --------------------------------------------------------------------------


def test_recorded_generate_parses(samples: tuple[Sample, ...]) -> None:
    raw = _raw()
    assert len(samples) == len(raw) == 8
    # One genContext per generate call: samples differ only in ocertCounters
    # (the two counter mutations, Header.hs:202-214).
    bases = {genheader.dumps(genheader_vectors._base_context(s)) for s in samples}
    assert len(bases) == 1
    for s, (ctx, mh) in zip(samples, raw, strict=True):
        assert s.header.hex() == mh["header"]
        assert s.mutation == mh["mutation"]
        assert s.context.kes_sign_key.hex() == ctx["kesSignKey"]
        assert s.context.active_slot_coeff == Fraction(str(ctx["activeSlotCoeff"]))
        assert list(ctx) == sorted(CONTEXT_FIELDS)  # aeson sorts object keys


def test_reencoding_parses_back_to_the_same_samples(samples: tuple[Sample, ...]) -> None:
    again = parse_samples(encode_samples(samples))
    assert again == samples
    # The re-encoding is Haskell's own JSON, byte for byte (aeson's compact
    # form, sorted keys, activeSlotCoeff as its exact decimal).
    assert encode_samples(samples) == _fixture("generate.json")


def test_reencoding_is_haskells_json_for_a_small_active_slot_coeff() -> None:
    """A context with ``activeSlotCoeff`` below 0.1 re-encodes byte for byte.

    aeson writes such a ``Scientific`` in exponent form (``3.0e-2``), not
    ``0.03``; ``generate-small-coeff.json`` is one dev-build draw with 3/100.
    """
    raw = _fixture("generate-small-coeff.json")
    assert b'"activeSlotCoeff":3.0e-2' in raw
    assert encode_samples(parse_samples(raw)) == raw


def test_active_slot_coeff_is_written_as_haskell_prints_it(
    samples: tuple[Sample, ...],
) -> None:
    """Every value ``genActiveSlotCoeff`` draws (n % 100, Header.hs:422-426).

    ``active-slot-coeff.txt`` is the dev build's own text for all 100 values
    (1,500 ``generate --count 1`` draws): ``toJSON`` of the
    ``BoundedRatio`` (cardano-ledger-core BaseTypes.hs:430-436), a
    ``Scientific`` that aeson prints with ``formatScientific Generic``
    below 0.1 and as an integer at 1.
    """
    texts = _fixture("active-slot-coeff.txt").decode().split()
    assert {Fraction(t) for t in texts} == {Fraction(n, 100) for n in range(1, 101)}
    for text in texts:
        ctx = dataclasses.replace(samples[0].context, active_slot_coeff=Fraction(text))
        assert ctx.to_json()["activeSlotCoeff"] == genheader.JsonNumber(text), text


def test_recorded_validate_parses(samples: tuple[Sample, ...]) -> None:
    results = parse_validation(_fixture("validate.txt"), samples)
    assert [r.mutation for r in results] == [s.mutation for s in samples]
    assert all(r.valid and r.message is None for r in results)
    assert [r.expected_error for r in results] == [EXPECTED_ERROR[s.mutation] for s in samples]


def test_recorded_invalid_lines_parse() -> None:
    """``validate`` on tampered samples (``fixtures/gen-header/README.md``)."""
    tampered = parse_samples(_fixture("tampered.json"))
    results = parse_validation(_fixture("tampered-validate.txt"), tampered)
    assert results and not any(r.valid for r in results)
    for r in results:
        assert r.message
        if r.mutation == "NoMutation":
            # Haskell reports the error it found: show of a PraosValidationErr.
            assert re.match(r"[A-Z][A-Za-z]+OCERT|VRF", r.message), r.message
        else:
            assert r.message.startswith(f"Expected error from mutation {r.mutation}") or (
                re.match(r"[A-Z][A-Za-z]+", r.message)
            )


def test_recorded_versions_parse() -> None:
    doc = parse_versions(_fixture("versions.json"))
    assert doc["packages"]["ouroboros-consensus"] == "5.5.0.0"
    assert doc["compiler"] == "ghc-9.6.7"


# --------------------------------------------------------------------------
# Fail closed
# --------------------------------------------------------------------------


def _bad(raw: list[Any]) -> bytes:
    return json.dumps(raw).encode()


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(lambda r: r[0][0].update(extra=1), id="unknown-context-field"),
        pytest.param(lambda r: r[0][0].pop("nonce"), id="missing-context-field"),
        pytest.param(lambda r: r[0][1].update(extra=1), id="unknown-header-field"),
        pytest.param(lambda r: r[0][1].update(mutation="MutateEverything"), id="unknown-mutation"),
        pytest.param(lambda r: r[0][1].update(mutation=3), id="mutation-not-a-string"),
        pytest.param(lambda r: r[0][1].update(header=r[0][1]["header"].upper()), id="upper-hex"),
        pytest.param(lambda r: r[0][1].update(header=r[0][1]["header"][:-1]), id="odd-hex"),
        pytest.param(lambda r: r[0][1].update(header=""), id="empty-header"),
        pytest.param(
            lambda r: r[0][0].update(kesSignKey=r[0][0]["kesSignKey"][:-2]), id="short-kes-key"
        ),
        pytest.param(lambda r: r[0][0].update(nonce="00" * 31), id="short-nonce"),
        pytest.param(lambda r: r[0][0].update(praosMaxKESEvo=-1), id="negative-word64"),
        pytest.param(lambda r: r[0][0].update(praosMaxKESEvo=2**64), id="word64-overflow"),
        pytest.param(lambda r: r[0][0].update(praosMaxKESEvo=1.5), id="fractional-word64"),
        pytest.param(lambda r: r[0][0].update(activeSlotCoeff=0), id="zero-coeff"),
        pytest.param(lambda r: r[0][0].update(activeSlotCoeff=1.01), id="coeff-above-one"),
        pytest.param(
            lambda r: r[0][0].update(activeSlotCoeff={"numerator": 1, "denominator": 3}),
            id="coeff-object",
        ),
        pytest.param(
            lambda r: r[0][0].update(ocertCounters={"ab": 1}), id="short-counter-key-hash"
        ),
        pytest.param(lambda r: r.__setitem__(0, r[0][:1]), id="not-a-pair"),
        pytest.param(lambda r: r.__setitem__(0, {"context": r[0][0]}), id="pair-as-object"),
    ],
)
def test_generate_parser_fails_closed(edit: Any) -> None:
    raw = copy.deepcopy(_raw())
    edit(raw)
    with pytest.raises(GenHeaderError):
        parse_samples(_bad(raw))


def test_generate_parser_rejects_non_json_and_duplicates() -> None:
    with pytest.raises(GenHeaderError):
        parse_samples(b"gen-header: error\n")
    with pytest.raises(GenHeaderError):
        parse_samples(b'{"sample": []}')
    with pytest.raises(GenHeaderError):
        parse_samples(b'[[{"nonce": "00", "nonce": "00"}, {}]]')
    with pytest.raises(GenHeaderError):
        parse_samples(b"[NaN]")


@pytest.mark.parametrize(
    "lines",
    [
        pytest.param(lambda ls: ls[:-1], id="missing-line"),
        pytest.param(lambda ls: [*ls, ls[0]], id="extra-line"),
        pytest.param(lambda ls: ["Valid MutateEverything", *ls[1:]], id="unknown-constructor"),
        pytest.param(lambda ls: ["valid NoMutation", *ls[1:]], id="lower-case"),
        pytest.param(lambda ls: [ls[0] + " ", *ls[1:]], id="trailing-space"),
        pytest.param(lambda ls: [f'Invalid {ls[0].split()[1]} "x', *ls[1:]], id="open-string"),
        pytest.param(lambda ls: [f'Invalid {ls[0].split()[1]} "\\q"', *ls[1:]], id="bad-escape"),
        pytest.param(lambda ls: ["Right ()", *ls[1:]], id="not-a-result"),
    ],
)
def test_validate_parser_fails_closed(samples: tuple[Sample, ...], lines: Any) -> None:
    good = _fixture("validate.txt").decode().splitlines()
    with pytest.raises(GenHeaderError):
        parse_validation("\n".join(lines(good)) + "\n", samples)


def test_validate_parser_rejects_a_verdict_for_another_mutation(
    samples: tuple[Sample, ...],
) -> None:
    good = _fixture("validate.txt").decode().splitlines()
    other = next(m for m in MUTATIONS if m != samples[0].mutation)
    with pytest.raises(GenHeaderError, match="the sample is"):
        parse_validation("\n".join([f"Valid {other}", *good[1:]]) + "\n", samples)


def test_versions_parser_fails_closed() -> None:
    good = json.loads(_fixture("versions.json"))
    for doc in (
        {**good, "compiler": "ghc-9.8.4"},
        {**good, "extra": 1},
        {**good, "packages": {**good["packages"], "ouroboros-consensus": "5.4.0.0"}},
        {**good, "packages": {**good["packages"], "lsm-tree": "1.0"}},
        {"compiler": good["compiler"]},
    ):
        with pytest.raises(GenHeaderError):
            parse_versions(json.dumps(doc))


@pytest.mark.parametrize(
    ("literal", "text"),
    [
        (r'""', ""),
        (r'"plain text"', "plain text"),
        (r'"q\"uote and \\ back"', 'q"uote and \\ back'),
        (r'"\n\t\r\a\b\f\v"', "\n\t\r\a\b\f\v"),
        (r'"\1234\&5"', "\u04d25"),
        (r'"\SOH\SO\&H\DEL\NUL"', "\x01\x0eH\x7f\x00"),
        (r'"\x41\o101\^A"', "AA\x01"),
        (r'"caf\233"', "caf\u00e9"),
    ],
)
def test_haskell_string_literals(literal: str, text: str) -> None:
    assert decode_haskell_string(literal) == text


@pytest.mark.parametrize(
    "literal",
    [
        '"a',
        'a"',
        '"a"b"',
        r'"\q"',
        r'"\1114112"',
        '"\\"',
        # showLitChar escapes every character outside ' '..'~' (GHC.Show):
        # a raw control or non-ASCII character is never Haskell's output.
        '"a\tb"',
        '"a\x7fb"',
        '"caf\u00e9"',
    ],
)
def test_haskell_string_literals_fail_closed(literal: str) -> None:
    with pytest.raises(GenHeaderError):
        decode_haskell_string(literal)


# --------------------------------------------------------------------------
# Pinned images only
# --------------------------------------------------------------------------


class _Recorder:
    """A runner that records argv and answers from the fixtures."""

    def __init__(self, outputs: dict[str, bytes]) -> None:
        self.calls: list[list[str]] = []
        self.outputs = outputs

    def __call__(self, argv: Sequence[str], stdin: bytes | None) -> tuple[int, bytes, bytes]:
        self.calls.append(list(argv))
        for key, out in self.outputs.items():
            if key in argv:
                return 0, out, b""
        return 1, b"", b"unexpected command"


def _fake_image(monkeypatch: pytest.MonkeyPatch, iid: str | None = FAKE_ID) -> None:
    monkeypatch.setattr(ledger, "image_id", lambda image=ledger.DEFAULT_IMAGE: iid)


def test_client_refuses_an_unpinned_image(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_image(monkeypatch)
    monkeypatch.delenv(ledger.ALLOW_UNPINNED_ENV, raising=False)
    with pytest.raises(ledger.LedgerOracleError, match="not a pinned build"):
        GenHeader(runner=_Recorder({}))


def test_client_refuses_a_missing_image(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_image(monkeypatch, None)
    monkeypatch.setenv(ledger.ALLOW_UNPINNED_ENV, "1")
    with pytest.raises(ledger.LedgerOracleError, match="not built"):
        GenHeader(runner=_Recorder({}))


def test_client_runs_the_checked_id_without_network(
    monkeypatch: pytest.MonkeyPatch, samples: tuple[Sample, ...]
) -> None:
    _fake_image(monkeypatch)
    monkeypatch.setenv(ledger.ALLOW_UNPINNED_ENV, "1")
    rec = _Recorder(
        {
            "generate": _fixture("generate.json"),
            "validate": _fixture("validate.txt"),
            "cat": _fixture("versions.json"),
        }
    )
    client = GenHeader(runner=rec)
    assert client.image_id == FAKE_ID and not client.pinned
    assert client.generate(8) == samples
    assert all(r.valid for r in client.validate(samples))
    assert client.version()["packages"]["with-utf8"] == "1.1.0.0"
    for argv in rec.calls:
        assert argv[:5] == ["docker", "run", "--rm", "--network", "none"]
        assert FAKE_ID in argv and ledger.DEFAULT_IMAGE not in argv
    with pytest.raises(GenHeaderError, match="8 of 7"):
        client.generate(7)
    with pytest.raises(GenHeaderError, match="positive"):
        client.generate(0)


def test_client_runs_the_seeded_exporter(monkeypatch: pytest.MonkeyPatch) -> None:
    """``generate_seeded`` runs our gen-header-seeded with --seed and --count, nothing else."""
    _fake_image(monkeypatch)
    monkeypatch.setenv(ledger.ALLOW_UNPINNED_ENV, "1")
    rec = _Recorder({"gen-header-seeded": _fixture("generate-seeded.json")})
    client = GenHeader(runner=rec)
    samples = client.generate_seeded(1, 8)
    assert samples == parse_samples(_fixture("generate-seeded.json"))
    assert rec.calls == [
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--entrypoint",
            "gen-header-seeded",
            FAKE_ID,
            "--seed",
            "1",
            "--count",
            "8",
        ]
    ]
    assert client.generate_seeded_raw(SEED_MAX, 8) == _fixture("generate-seeded.json")
    with pytest.raises(GenHeaderError, match="8 of 7"):
        client.generate_seeded(1, 7)


@pytest.mark.parametrize("seed", [-1, 2**63, True, 1.0, "1", None])
def test_client_rejects_a_seed_mkqcgen_cannot_take(
    monkeypatch: pytest.MonkeyPatch, seed: Any
) -> None:
    """``mkQCGen :: Int -> QCGen`` takes a 64-bit Int; seeds are kept non-negative."""
    _fake_image(monkeypatch)
    monkeypatch.setenv(ledger.ALLOW_UNPINNED_ENV, "1")
    rec = _Recorder({"gen-header-seeded": _fixture("generate-seeded.json")})
    client = GenHeader(runner=rec)
    with pytest.raises(GenHeaderError, match="seed must be"):
        client.generate_seeded(seed, 8)
    with pytest.raises(GenHeaderError, match="count must be"):
        client.generate_seeded(1, 0)
    assert rec.calls == []


def test_recorded_seeded_output_parses_like_generate() -> None:
    """gen-header-seeded prints generate's format: same parser, same byte-exact re-encoding.

    ``generate-seeded.json`` is ``gen-header-seeded --seed 1 --count 8`` and
    ``generate.json`` is Haskell's own ``generate --count 8``; both parse
    with the strict parser and re-encode to their own bytes, with the same
    field sets.
    """
    seeded_raw = _fixture("generate-seeded.json")
    plain_raw = _fixture("generate.json")
    seeded, plain = parse_samples(seeded_raw), parse_samples(plain_raw)
    assert len(seeded) == len(plain) == 8
    assert encode_samples(seeded) == seeded_raw
    assert encode_samples(plain) == plain_raw
    a, b = json.loads(seeded_raw), json.loads(plain_raw)
    assert [set(x[0]) for x in a] == [set(x[0]) for x in b]
    assert [set(x[1]) for x in a] == [set(x[1]) for x in b]
    assert seeded != plain


def test_client_raises_on_a_failed_command(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_image(monkeypatch)
    monkeypatch.setenv(ledger.ALLOW_UNPINNED_ENV, "1")
    client = GenHeader(runner=lambda argv, stdin: (1, b"", b"Error in $: boom"))
    with pytest.raises(GenHeaderError, match="boom"):
        client.generate(1)


def test_vector_run_refuses_an_unpinned_image(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``--run`` refuses before generating, even with ALLOW_UNPINNED set."""
    _fake_image(monkeypatch)
    monkeypatch.setenv(ledger.ALLOW_UNPINNED_ENV, "1")

    def no_client(*_: object, **__: object) -> None:
        raise AssertionError("an unpinned --run must not start gen-header")

    monkeypatch.setattr(genheader_vectors, "GenHeader", no_client)
    out = tmp_path / "vectors"
    assert genheader_vectors.main(["--run", "--out", str(out)]) == 2
    assert not out.exists()


def test_vector_preview_refuses_the_repository_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_image(monkeypatch)
    monkeypatch.setenv(ledger.ALLOW_UNPINNED_ENV, "1")
    # The frozen vectors live in OUT_DIR; a preview may not go there or anywhere under tests/.
    before = {p.name: p.read_bytes() for p in genheader_vectors.OUT_DIR.iterdir()}
    assert genheader_vectors.main(["--preview", str(genheader_vectors.OUT_DIR)]) == 2
    assert {p.name: p.read_bytes() for p in genheader_vectors.OUT_DIR.iterdir()} == before
    target = genheader_vectors.OUT_DIR.parent / "gen-header-preview"
    assert genheader_vectors.main(["--preview", str(target)]) == 2
    assert not target.exists()


class _FakeGenHeader:
    """Serves the recorded batch for every generate call; accepts every sample.

    ``generate_seeded`` is deterministic in the seed: the recorded samples
    rotated by ``seed % 8``, so different seeds give different files.
    """

    image_id = FAKE_ID
    pinned = False
    #: Added to every seed; a test changes it to model a generator that changed.
    drift = 0

    def __init__(self, *_: object, **__: object) -> None:
        self.batches = 0
        self.seeds: list[int] = []

    def generate(self, count: int) -> tuple[Sample, ...]:
        self.batches += 1
        return parse_samples(_fixture("generate.json"))

    def generate_seeded(self, seed: int, count: int) -> tuple[Sample, ...]:
        return parse_samples(self.generate_seeded_raw(seed, count))

    def generate_seeded_raw(self, seed: int, count: int) -> bytes:
        """Haskell's JSON of the rotated batch (encode_samples prints it byte for byte)."""
        self.batches += 1
        self.seeds.append(seed)
        recorded = parse_samples(_fixture("generate.json"))
        k = (seed + self.drift) % len(recorded)
        return genheader.encode_samples(recorded[k:] + recorded[:k])

    def validate(self, samples: Sequence[Sample]) -> tuple[genheader.ValidationResult, ...]:
        return tuple(genheader.ValidationResult(True, s.mutation, None) for s in samples)

    def version(self) -> dict[str, Any]:
        return parse_versions(_fixture("versions.json"))


def _present() -> tuple[genheader.Mutation, ...]:
    present = {s.mutation for s in parse_samples(_fixture("generate.json"))}
    return tuple(m for m in MUTATIONS if m in present)


def test_collect_and_render_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(genheader_vectors, "MUTATIONS", _present())
    c = genheader_vectors.collect(_FakeGenHeader(), per_mutation=2, batch=8)  # type: ignore[arg-type]
    assert {m: len(v) for m, v in c.kept.items()} == dict.fromkeys(_present(), 2)
    files = genheader_vectors.render(c)
    kept = sorted((k for v in c.kept.values() for k in v), key=lambda k: k.i)
    assert genheader_vectors.samples_from_files(files, "samples") == [k.sample for k in kept]
    assert files["invalid"] == b""
    assert len(files["contexts"].splitlines()) == c.batches
    for line in files["samples"].splitlines():
        row = json.loads(line)
        assert set(row) == set(genheader_vectors.FIELDS["samples"])
        assert row["expected_error"] == EXPECTED_ERROR[row["mutation"]]


def test_collect_uses_one_seed_per_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(genheader_vectors, "MUTATIONS", _present())
    fake = _FakeGenHeader()
    c = genheader_vectors.collect(fake, per_mutation=3, batch=8)  # type: ignore[arg-type]
    assert c.seeds == fake.seeds == list(range(genheader_vectors.BASE_SEED, c.batches))
    fake = _FakeGenHeader()
    c = genheader_vectors.collect(fake, per_mutation=3, batch=8, seeds=[40, 41, 42, 43])  # type: ignore[arg-type]
    assert c.seeds == fake.seeds == [40, 41, 42, 43][: c.batches]
    with pytest.raises(GenHeaderError, match="seeds ran out"):
        genheader_vectors.collect(_FakeGenHeader(), per_mutation=3, batch=8, seeds=[7])  # type: ignore[arg-type]


class _ReformattedGenHeader(_FakeGenHeader):
    """Prints JSON that parses to the same samples but is not Haskell's bytes."""

    def generate_seeded_raw(self, seed: int, count: int) -> bytes:
        raw = super().generate_seeded_raw(seed, count)
        return json.dumps(json.loads(raw), indent=1).encode() + b"\n"


def test_collect_requires_haskells_json_byte_for_byte(monkeypatch: pytest.MonkeyPatch) -> None:
    """What collect validates and freezes must be exactly what Haskell printed.

    The samples sent to validate and written to the files are our
    re-encoding of gen-header-seeded's JSON; collect checks, per batch, that
    the re-encoding is Haskell's bytes, so a lossy parse cannot pass
    --check by being consistent with itself (review of follow-up 1).
    """
    monkeypatch.setattr(genheader_vectors, "MUTATIONS", _present())
    with pytest.raises(GenHeaderError, match="not gen-header-seeded's bytes"):
        genheader_vectors.collect(_ReformattedGenHeader(), per_mutation=2, batch=8)  # type: ignore[arg-type]


def test_gzip_bytes_is_reproducible() -> None:
    """samples.jsonl.gz: level 9, mtime 0, no file name, so equal content gives equal bytes."""
    data = _fixture("generate.json") * 3
    gz = genheader_vectors.gzip_bytes(data)
    assert gz == genheader_vectors.gzip_bytes(bytes(data))
    # RFC 1952: ID1 ID2, CM 8 (deflate), FLG 0 (no FNAME), MTIME 0, XFL 2 (level 9), OS 255.
    assert gz[:10] == bytes.fromhex("1f8b08000000000002ff")
    assert gzip.decompress(gz) == data
    assert genheader_vectors.gunzip_bytes(gz) == data
    assert genheader_vectors.gzip_bytes(data + b"x") != gz


def _gzip_file(data: bytes, filename: str, mtime: int) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(filename=filename, mode="wb", fileobj=buf, mtime=mtime) as f:
        f.write(data)
    return buf.getvalue()


@pytest.mark.parametrize(
    "gz",
    [
        pytest.param(_gzip_file(b"{}\n", "samples.jsonl", 0), id="file-name"),
        pytest.param(_gzip_file(b"{}\n", "", 1797288911), id="mtime"),
        pytest.param(gzip.compress(b"{}\n", compresslevel=1, mtime=0), id="level-1-header"),
        pytest.param(b"{}\n", id="not-gzip"),
        pytest.param(genheader_vectors.gzip_bytes(b"{}\n")[:-4], id="truncated"),
    ],
)
def test_gunzip_bytes_fails_closed(gz: bytes) -> None:
    with pytest.raises(GenHeaderError):
        genheader_vectors.gunzip_bytes(gz)


def _generation(**edit: Any) -> dict[str, Any]:
    gen: dict[str, Any] = {
        "per_mutation": 2,
        "batch_size": 8,
        "batches": 3,
        "base_seed": 10,
        "seeds": [10, 11, 12],
    }
    gen.update(edit)
    return gen


def test_parse_seeds_reads_the_meta() -> None:
    assert genheader_vectors.parse_seeds(_generation()) == (2, 8, 10, [10, 11, 12])


@pytest.mark.parametrize(
    "gen",
    [
        pytest.param(_generation(seeds=[10, 11]), id="fewer-seeds-than-batches"),
        pytest.param(_generation(seeds=[10, 12, 13]), id="not-consecutive"),
        pytest.param(_generation(seeds=[11, 12, 13]), id="not-from-base-seed"),
        pytest.param(_generation(seeds=[10, 11, True]), id="bool-seed"),
        pytest.param(_generation(seeds=[10, 11, 12.0]), id="float-seed"),
        pytest.param(_generation(seeds="10,11,12"), id="not-a-list"),
        pytest.param(_generation(base_seed=-1, seeds=[-1, 0, 1]), id="negative"),
        pytest.param(
            _generation(base_seed=SEED_MAX - 1, seeds=[SEED_MAX - 1, SEED_MAX, SEED_MAX + 1]),
            id="past-int64",
        ),
        pytest.param(_generation(batch_size=0), id="empty-batches"),
        pytest.param(_generation(per_mutation=True), id="bool-count"),
        pytest.param([], id="not-an-object"),
    ],
)
def test_parse_seeds_fails_closed(gen: Any) -> None:
    with pytest.raises(GenHeaderError):
        genheader_vectors.parse_seeds(gen)


def _preview(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    _fake_image(monkeypatch)
    monkeypatch.setenv(ledger.ALLOW_UNPINNED_ENV, "1")
    monkeypatch.setattr(genheader_vectors, "MUTATIONS", _present())
    monkeypatch.setattr(genheader_vectors, "GenHeader", _FakeGenHeader)
    out = tmp_path / "preview"
    argv = ["--preview", str(out), "--per-mutation", "2", "--batch", "8", "--base-seed", "5"]
    assert genheader_vectors.main(argv) == 0
    return out


def test_preview_records_the_seeds_and_check_regenerates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _preview(monkeypatch, tmp_path)
    metas = [json.loads((out / f"{n}.meta.json").read_text()) for n in genheader_vectors.FILES]
    gen = metas[0]["generation"]
    assert all(m["generation"] == gen for m in metas)
    assert gen["base_seed"] == 5 and gen["seeds"] == list(range(5, 5 + gen["batches"]))
    seeded = metas[0]["exporter"]["seeded_main"]
    main_hs = ROOT / seeded["path"]
    assert seeded["sha256"] == hashlib.sha256(main_hs.read_bytes()).hexdigest()
    capsys.readouterr()
    assert genheader_vectors.main(["--check", "--out", str(out)]) == 0
    report = capsys.readouterr().out
    for name in genheader_vectors.FILES:
        assert f"{name}: regenerated from {len(gen['seeds'])} seeds; byte-identical" in report


def test_check_fails_when_a_recorded_seed_is_changed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A meta whose seeds no longer give the frozen bytes fails, even if consistent."""
    out = _preview(monkeypatch, tmp_path)
    for name in genheader_vectors.FILES:
        path = out / f"{name}.meta.json"
        meta = json.loads(path.read_text())
        meta["generation"]["base_seed"] += 1
        meta["generation"]["seeds"] = [s + 1 for s in meta["generation"]["seeds"]]
        path.write_text(json.dumps(meta))
    assert genheader_vectors.main(["--check", "--out", str(out)]) == 1


def test_check_fails_when_the_generator_no_longer_reproduces(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Same files and metas, but the image now maps the seeds to other samples."""
    out = _preview(monkeypatch, tmp_path)
    monkeypatch.setattr(_FakeGenHeader, "drift", 1)
    assert genheader_vectors.main(["--check", "--out", str(out)]) == 1


def test_check_fails_on_a_gz_that_is_not_gzip_bytes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Same content recompressed at another level: the .gz hash and regeneration both fail."""
    out = _preview(monkeypatch, tmp_path)
    gz = out / "samples.jsonl.gz"
    content = gzip.decompress(gz.read_bytes())
    other = genheader_vectors._GZIP_HEADER + gzip.compress(content, compresslevel=1, mtime=0)[10:]
    assert other != gz.read_bytes() and gzip.decompress(other) == content
    gz.write_bytes(other)
    assert genheader_vectors.main(["--check", "--out", str(out)]) == 1


def test_preview_writes_a_scratch_dir_that_checks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_image(monkeypatch)
    monkeypatch.setenv(ledger.ALLOW_UNPINNED_ENV, "1")
    monkeypatch.setattr(genheader_vectors, "MUTATIONS", _present())
    monkeypatch.setattr(genheader_vectors, "GenHeader", _FakeGenHeader)
    out = tmp_path / "preview"
    argv = ["--preview", str(out), "--per-mutation", "2", "--batch", "8"]
    assert genheader_vectors.main(argv) == 0
    content, on_disk = genheader_vectors.read_files(out)
    for name in genheader_vectors.FILES:
        meta = json.loads((out / f"{name}.meta.json").read_text())
        assert meta["file"] == genheader_vectors.FILENAMES[name]
        assert meta["sha256"] == hashlib.sha256(content[name]).hexdigest()
        assert meta["bytes"] == len(content[name])
        assert meta["exporter"]["pinned"] is False
        assert meta["exporter"]["image_id"] == FAKE_ID
        assert meta["exporter"]["entrypoint"] == {
            "generate": "gen-header-seeded",
            "validate": "gen-header",
        }
    assert sorted(p.name for p in out.glob("*.jsonl*")) == [
        "contexts.jsonl",
        "invalid.jsonl",
        "samples.jsonl.gz",
    ]
    samples_meta = json.loads((out / "samples.meta.json").read_text())
    assert samples_meta["gzip"]["sha256"] == hashlib.sha256(on_disk["samples"]).hexdigest()
    assert samples_meta["gzip"]["bytes"] == len(on_disk["samples"])
    assert gzip.decompress(on_disk["samples"]) == content["samples"]
    assert genheader_vectors.main(["--check", "--out", str(out)]) == 0
    gz = out / "samples.jsonl.gz"
    gz.write_bytes(genheader_vectors.gzip_bytes(content["samples"][:-1] + b" \n"))
    assert genheader_vectors.main(["--check", "--out", str(out)]) == 1


def _wrong_error(row: dict[str, Any]) -> None:
    others = [e for e in EXPECTED_ERROR.values() if e not in (None, row["expected_error"])]
    row["expected_error"] = others[0]


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(_wrong_error, id="expected-error-not-haskells"),
        pytest.param(lambda row: row.update(expected_error=None), id="expected-error-dropped"),
        pytest.param(lambda row: row.update(extra=1), id="unknown-field"),
        pytest.param(lambda row: row.pop("verdict"), id="missing-field"),
        pytest.param(lambda row: row.update(header=row["header"].upper()), id="upper-hex"),
        pytest.param(lambda row: row.update(header=row["header"] + " "), id="hex-whitespace"),
    ],
)
def test_check_fails_on_an_edited_row_even_with_a_rehashed_meta(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, edit: Any
) -> None:
    """``--check`` holds the frozen rows to what ``--run`` writes, not only to the meta hash.

    The ``expected_error`` column must be ``expectedError``'s constructor for
    the row's mutation (Header.hs:240-260); a hand edit that also rewrites the
    meta's sha256 must still fail. The fake validator accepts everything, so
    only the row checks can catch these.
    """
    _fake_image(monkeypatch)
    monkeypatch.setenv(ledger.ALLOW_UNPINNED_ENV, "1")
    monkeypatch.setattr(genheader_vectors, "MUTATIONS", _present())
    monkeypatch.setattr(genheader_vectors, "GenHeader", _FakeGenHeader)
    out = tmp_path / "preview"
    argv = ["--preview", str(out), "--per-mutation", "2", "--batch", "8"]
    assert genheader_vectors.main(argv) == 0
    path = out / "samples.jsonl.gz"
    lines = gzip.decompress(path.read_bytes()).splitlines()
    target = next(i for i, ln in enumerate(lines) if json.loads(ln)["expected_error"] is not None)
    row = json.loads(lines[target])
    edit(row)
    lines[target] = json.dumps(row, separators=(",", ":")).encode()
    data = b"".join(ln + b"\n" for ln in lines)
    gz = genheader_vectors.gzip_bytes(data)
    path.write_bytes(gz)
    meta_path = out / "samples.meta.json"
    meta = json.loads(meta_path.read_text())
    meta["sha256"] = hashlib.sha256(data).hexdigest()
    meta["gzip"]["sha256"] = hashlib.sha256(gz).hexdigest()
    meta_path.write_text(json.dumps(meta))
    assert genheader_vectors.main(["--check", "--out", str(out)]) == 1


def test_vector_run_writes_nothing_when_the_answering_image_is_unpinned(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The tag is pinned when ``--run`` starts but the ID that answers is not."""
    pinned = ledger.PINNED_IMAGES[0].config_digest
    ids = iter([pinned, FAKE_ID])
    monkeypatch.setattr(ledger, "image_id", lambda image=ledger.DEFAULT_IMAGE: next(ids))
    monkeypatch.setenv(ledger.ALLOW_UNPINNED_ENV, "1")
    monkeypatch.setattr(genheader_vectors, "MUTATIONS", _present())
    rec = _Recorder(
        {
            "gen-header-seeded": _fixture("generate.json"),
            "validate": _fixture("validate.txt"),
            "cat": _fixture("versions.json"),
        }
    )
    monkeypatch.setattr(genheader, "_docker_runner", rec)
    out = tmp_path / "vectors"
    argv = ["--run", "--out", str(out), "--per-mutation", "2", "--batch", "8"]
    with pytest.raises(ledger.LedgerOracleError, match="not a pinned build"):
        genheader_vectors.main(argv)
    assert rec.calls and all(FAKE_ID in argv for argv in rec.calls)
    assert not out.exists()


def test_collect_stops_when_a_mutation_never_appears(monkeypatch: pytest.MonkeyPatch) -> None:
    absent = next(m for m in MUTATIONS if m not in _present())
    monkeypatch.setattr(genheader_vectors, "MUTATIONS", (*_present(), absent))
    with pytest.raises(GenHeaderError, match="still short"):
        genheader_vectors.collect(_FakeGenHeader(), per_mutation=1, batch=8, max_batches=3)  # type: ignore[arg-type]


# --------------------------------------------------------------------------
# The Haskell sources
# --------------------------------------------------------------------------


def test_vendored_sources_are_the_compiled_ones() -> None:
    """The files the Dockerfile compiles and checks are vendor/ouroboros-consensus's."""
    dockerfile = (ROOT / "infra/ledger-oracle/Dockerfile").read_text()
    for rel, digest in HASKELL_SOURCES.items():
        assert f"{digest}  {rel}" in dockerfile, rel
        path = CONSENSUS / rel
        if not path.exists():
            pytest.skip("vendor/ouroboros-consensus not checked out")
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, rel


def test_mutation_table_matches_the_haskell_source() -> None:
    """MUTATIONS and EXPECTED_ERROR are Header.hs's ``data Mutation`` and ``expectedError``."""
    rel = next(r for r in HASKELL_SOURCES if r.endswith("Praos/Header.hs"))
    path = CONSENSUS / rel
    if not path.exists():
        pytest.skip("vendor/ouroboros-consensus not checked out")
    src = path.read_text()
    data = src[src.index("data Mutation") : src.index("deriving (Eq, Show, Generic)")]
    assert tuple(re.findall(r"^\s+(NoMutation|Mutate\w+)$", data, re.M)) == MUTATIONS
    body = src[src.index("expectedError = \\case") : src.index("genMutation ::")]
    pairs = re.findall(r"(\w+) -> \\case\n\s+(\w+)\{\} -> True", body)
    assert dict(pairs) == {m: e for m, e in EXPECTED_ERROR.items() if e is not None}
    assert "NoMutation -> const False" in body
