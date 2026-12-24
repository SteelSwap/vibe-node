"""Praos header-validation vectors from Haskell's gen-header (m7.0.10c).

Consumer: module 3.9 (Praos header validation, VNODE-576) needs, per
``Mutation`` (Header.hs:217-233, ``vendor/ouroboros-consensus`` at 88ae3dbc,
under ``ouroboros-consensus-protocol/src/unstable-protocol-testlib/``), at
least 1,000 headers with the generator context they were made in and the
``PraosValidationErr`` Haskell rejects them with, and every ``NoMutation``
header accepted. This module runs :class:`vibe.tools.oracle.genheader.GenHeader`
in the pinned ledger-oracle image:

1. ``gen-header-seeded --seed S --count B`` (ours, it runs Haskell's own
   generator from a seed; :mod:`vibe.tools.oracle.genheader`) for batch
   ``b`` with ``S = base_seed + b``. Each batch is one ``genContext`` and
   ``B`` ``genMutatedHeader`` draws; Haskell's ``genMutation`` picks each
   mutation with its weights. Batches run until every mutation has ``N``
   samples Haskell's ``validate`` calls ``Valid``. Each batch's parsed
   samples must re-encode to exactly the bytes ``gen-header-seeded``
   printed, so what is validated and frozen is Haskell's draw;
2. Haskell's unchanged ``gen-header validate`` on every batch: ``Valid m``
   means the header is accepted (``NoMutation``) or rejected with the
   constructor ``expectedError m`` requires
   (:data:`~vibe.tools.oracle.genheader.EXPECTED_ERROR`);
3. keeps the first ``N`` ``Valid`` samples of each mutation, in generation
   order, and every ``Invalid`` sample with Haskell's message.

Files (under ``tests/conformance/vectors/consensus/gen-header/``, each with a
``.meta.json``; see :data:`FIELDS`):

* ``contexts.jsonl``: the batches' generator contexts without
  ``ocertCounters`` (Haskell's JSON, one per line);
* ``samples.jsonl.gz``: the kept samples, ``N`` per mutation, gzipped
  reproducibly (:func:`gzip_bytes`: level 9, mtime 0, no file name); its
  meta records the SHA-256 of the uncompressed and of the compressed bytes;
* ``invalid.jsonl``: the samples ``validate`` answered ``Invalid`` (normally
  none).

Every meta records ``generation.seeds``, the seed of each batch. ``--check``
regenerates every batch from its recorded seed, re-runs Haskell's
``validate`` on it, and requires the three files (and the ``.gz`` bytes) to
come out byte for byte; it then re-runs ``validate`` on the frozen samples
as read back from the files, and requires identical verdicts.

Usage::

    python -m vibe.tools.oracle.genheader_vectors --run             # pinned image only
    python -m vibe.tools.oracle.genheader_vectors --check            # regenerates and re-validates
    VIBE_LEDGER_ORACLE_ALLOW_UNPINNED=1 \\
      python -m vibe.tools.oracle.genheader_vectors --preview DIR   # dev build, scratch DIR
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import itertools
import json
import sys
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vibe.tools.oracle import genheader, ledger
from vibe.tools.oracle.genheader import (
    CONSENSUS_COMMIT,
    EXPECTED_ERROR,
    HASKELL_SOURCES,
    MUTATION_WEIGHTS,
    MUTATIONS,
    SEED_MAX,
    SEEDED_ENTRYPOINT,
    GenHeader,
    GenHeaderError,
    Mutation,
    Sample,
    ValidationResult,
)

__all__ = [
    "BASE_SEED",
    "BATCH",
    "FIELDS",
    "FILENAMES",
    "FILES",
    "GZIP_LEVEL",
    "OUT_DIR",
    "PER_MUTATION",
    "SEEDED_MAIN",
    "Collected",
    "Kept",
    "collect",
    "coverage",
    "gunzip_bytes",
    "gzip_bytes",
    "main",
    "parse_seeds",
    "read_files",
    "render",
    "samples_from_files",
]

REPO = Path(__file__).resolve().parents[6]
OUT_DIR = REPO / "tests/conformance/vectors/consensus/gen-header"
#: Samples kept per mutation (module 3.9 needs at least 1,000).
PER_MUTATION = 1000
#: ``--count`` of each ``generate`` call. QuickCheck's size is the count
#: (``resize n genSample``, Header.hs:127-128); at 100 and above
#: ``arbitrarySizedBoundedIntegral`` already spans all of Word64, so slots,
#: block numbers and counters are not small-biased.
BATCH = 100
#: Stop after this many batches even if a mutation is still short.
MAX_BATCHES = 1000
#: Batch ``b`` is generated with QuickCheck seed ``BASE_SEED + b``.
BASE_SEED = 0
FILES = ("contexts", "samples", "invalid")
#: The file each part is written to; only the samples are gzipped.
FILENAMES: dict[str, str] = {
    "contexts": "contexts.jsonl",
    "samples": "samples.jsonl.gz",
    "invalid": "invalid.jsonl",
}
#: gzip settings of ``samples.jsonl.gz`` (:func:`gzip_bytes`).
GZIP_LEVEL = 9
#: Our seeded exporter's source, whose SHA-256 every meta records.
SEEDED_MAIN = REPO / "infra/ledger-oracle/gen-header/seeded/Main.hs"

#: Column meanings, repeated in every meta file.
FIELDS: dict[str, dict[str, str]] = {
    "contexts": {
        "batch": "int: the generate call (0-based)",
        "context": (
            "object: Haskell's ToJSON GeneratorContext (Header.hs:340-364) without "
            "ocertCounters; every sample of the batch shares it"
        ),
    },
    "samples": {
        "i": "int: position in generation order across all batches",
        "batch": "int: the contexts.jsonl line",
        "mutation": "str: the Mutation constructor (Header.hs:217-233)",
        "ocert_counters": (
            "object: the sample's ocertCounters (key hash hex -> last counter); "
            "MutateCounterOver1/Under change only these (Header.hs:202-214)"
        ),
        "header": "hex: the Praos Header CBOR (serialize' at MaxVersion, Header.hs:294)",
        "expected_error": (
            "null for NoMutation (accepted), else the PraosValidationErr constructor "
            "(Praos.hs:345-383) that expectedError requires (Header.hs:240-260)"
        ),
        "verdict": "str: always 'Valid' here (Haskell's validate, Headers.hs:80-86)",
    },
    "invalid": {
        "i": "int",
        "batch": "int",
        "mutation": "str",
        "ocert_counters": "object",
        "header": "hex",
        "verdict": "str: 'Invalid'",
        "message": "str: the Invalid case's text, decoded from Haskell's show",
    },
}


@dataclass(frozen=True, slots=True)
class Kept:
    """One sample with its batch, position and Haskell's verdict."""

    i: int
    batch: int
    sample: Sample
    result: ValidationResult


@dataclass(slots=True)
class Collected:
    """Everything one run drew, in generation order."""

    contexts: list[dict[str, Any]] = field(default_factory=list)
    kept: dict[Mutation, list[Kept]] = field(default_factory=lambda: {m: [] for m in MUTATIONS})
    invalid: list[Kept] = field(default_factory=list)
    generated: Counter[str] = field(default_factory=Counter)
    batches: int = 0
    seeds: list[int] = field(default_factory=list)


def _base_context(sample: Sample) -> dict[str, Any]:
    obj = sample.context.to_json()
    del obj["ocertCounters"]
    return obj


def collect(
    client: GenHeader,
    per_mutation: int = PER_MUTATION,
    batch: int = BATCH,
    max_batches: int = MAX_BATCHES,
    log: Any = None,
    seeds: Iterable[int] | None = None,
) -> Collected:
    """Generate and validate batches until each mutation has ``per_mutation`` Valid samples.

    Batch ``b`` uses the ``b``-th of ``seeds`` (default ``BASE_SEED + b``);
    ``Collected.seeds`` records the seeds used.
    """
    out = Collected()
    i = 0
    it: Iterator[int] = iter(seeds) if seeds is not None else itertools.count(BASE_SEED)
    while any(len(v) < per_mutation for v in out.kept.values()):
        if out.batches >= max_batches:
            short = {m: len(v) for m, v in out.kept.items() if len(v) < per_mutation}
            raise GenHeaderError(f"{max_batches} batches still short of {per_mutation}: {short}")
        seed = next(it, None)
        if seed is None:
            short = {m: len(v) for m, v in out.kept.items() if len(v) < per_mutation}
            raise GenHeaderError(f"seeds ran out after {out.batches} batches, short: {short}")
        raw = client.generate_seeded_raw(seed, batch)
        samples = genheader.parse_samples(raw)
        if len(samples) != batch:
            raise GenHeaderError(
                f"seed {seed}: gen-header-seeded printed {len(samples)} of {batch}"
            )
        # What validate reads and the files hold is our re-encoding; it must
        # be the bytes Haskell printed, or a lossy parse would pass --check by
        # agreeing with itself.
        if genheader.encode_samples(samples) != raw:
            raise GenHeaderError(
                f"seed {seed}: the re-encoded samples are not gen-header-seeded's bytes"
            )
        out.seeds.append(seed)
        results = client.validate(samples)
        bases = {genheader.dumps(_base_context(s)) for s in samples}
        if len(bases) != 1:
            raise GenHeaderError(f"batch {out.batches}: samples differ beyond ocertCounters")
        out.contexts.append(_base_context(samples[0]))
        for sample, result in zip(samples, results, strict=True):
            out.generated[sample.mutation] += 1
            k = Kept(i, out.batches, sample, result)
            i += 1
            if not result.valid:
                out.invalid.append(k)
            elif len(out.kept[sample.mutation]) < per_mutation:
                out.kept[sample.mutation].append(k)
        out.batches += 1
        if log is not None:
            have = ", ".join(f"{m}={len(v)}" for m, v in out.kept.items())
            print(f"batch {out.batches}: {have}; invalid={len(out.invalid)}", file=log)
    return out


def _line(k: Kept) -> dict[str, Any]:
    ctx = k.sample.context.to_json()
    row: dict[str, Any] = {
        "i": k.i,
        "batch": k.batch,
        "mutation": k.sample.mutation,
        "ocert_counters": ctx["ocertCounters"],
        "header": k.sample.header.hex(),
    }
    if k.result.valid:
        row["expected_error"] = EXPECTED_ERROR[k.sample.mutation]
        row["verdict"] = "Valid"
    else:
        row["verdict"] = "Invalid"
        row["message"] = k.result.message
    return row


def _jsonl(rows: Iterable[Mapping[str, Any]]) -> bytes:
    return b"".join(genheader.dumps(r).encode() + b"\n" for r in rows)


def render(c: Collected) -> dict[str, bytes]:
    """The three files' bytes."""
    kept = sorted((k for v in c.kept.values() for k in v), key=lambda k: k.i)
    return {
        "contexts": _jsonl({"batch": b, "context": ctx} for b, ctx in enumerate(c.contexts)),
        "samples": _jsonl(_line(k) for k in kept),
        "invalid": _jsonl(_line(k) for k in c.invalid),
    }


def coverage(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """What a samples or invalid file covers (recomputed by the loader test)."""
    by = Counter(r["mutation"] for r in rows)
    return {
        "rows": len(rows),
        "by_mutation": {m: by.get(m, 0) for m in MUTATIONS},
        "batches": len({r["batch"] for r in rows}),
    }


#: The 10-byte header :func:`gzip_bytes` writes (RFC 1952 section 2.3).
_GZIP_HEADER = bytes.fromhex("1f8b08000000000002ff")


def gzip_bytes(data: bytes) -> bytes:
    """``data`` gzipped reproducibly: level :data:`GZIP_LEVEL`, mtime 0, no file name.

    The header is fixed (``1f8b 08 00 00000000 02 ff``: deflate, no flags so
    no FNAME, MTIME 0, XFL 2 for level 9, OS 255); the deflate stream is
    zlib's at level 9, so the same bytes and zlib give the same ``.gz``.
    """
    return gzip.compress(data, compresslevel=GZIP_LEVEL, mtime=0)


def gunzip_bytes(data: bytes, what: str = "samples.jsonl.gz") -> bytes:
    """Decompress a ``.gz`` with :func:`gzip_bytes`'s header; anything else raises.

    Loaders only need the content (its SHA-256 is in the meta); ``--check``
    also requires :func:`gzip_bytes` of the regenerated content to equal the
    file byte for byte.
    """
    if data[:10] != _GZIP_HEADER:
        raise GenHeaderError(f"{what}: not a gzip stream with gzip_bytes's header")
    try:
        return gzip.decompress(data)
    except (OSError, EOFError, ValueError) as e:
        raise GenHeaderError(f"{what}: {e}") from e


def _rows(data: bytes) -> list[dict[str, Any]]:
    return [genheader.loads(line) for line in data.splitlines()]


_BASE_FIELDS = tuple(f for f in genheader.CONTEXT_FIELDS if f != "ocertCounters")


def _contexts(data: bytes) -> list[dict[str, Any]]:
    out = []
    for n, r in enumerate(_rows(data)):
        r = genheader._exact_keys(r, tuple(FIELDS["contexts"]), f"contexts[{n}]")
        if genheader._word64(r["batch"], f"contexts[{n}].batch") != n:
            raise GenHeaderError(f"contexts[{n}].batch is not its line number")
        out.append(genheader._exact_keys(r["context"], _BASE_FIELDS, f"contexts[{n}].context"))
    return out


def samples_from_files(files: Mapping[str, bytes], name: str) -> list[Sample]:
    """Rebuild the :class:`Sample` values of ``samples`` or ``invalid`` (strict parse).

    Every row must be what :func:`render` writes: exactly :data:`FIELDS`,
    lowercase hex, a known batch, and for ``samples`` the verdict ``Valid``
    with ``expected_error`` the constructor ``expectedError`` requires for
    the row's mutation (Header.hs:240-260); for ``invalid`` the verdict
    ``Invalid`` with a message. Anything else raises :class:`GenHeaderError`.
    """
    contexts = _contexts(files["contexts"])
    out = []
    for n, r in enumerate(_rows(files[name])):
        what = f"{name}[{n}]"
        r = genheader._exact_keys(r, tuple(FIELDS[name]), what)
        genheader._word64(r["i"], f"{what}.i")
        batch = genheader._word64(r["batch"], f"{what}.batch")
        if batch >= len(contexts):
            raise GenHeaderError(f"{what}.batch {batch} has no contexts.jsonl line")
        mutation = genheader._mutation(r["mutation"], f"{what}.mutation")
        if name == "samples":
            if r["verdict"] != "Valid":
                raise GenHeaderError(f"{what}.verdict must be 'Valid', got {r['verdict']!r}")
            if r["expected_error"] != EXPECTED_ERROR[mutation]:
                raise GenHeaderError(
                    f"{what}.expected_error {r['expected_error']!r} is not expectedError's "
                    f"{EXPECTED_ERROR[mutation]!r} for {mutation}"
                )
        else:
            if r["verdict"] != "Invalid" or not isinstance(r["message"], str):
                raise GenHeaderError(f"{what} must be an Invalid verdict with a message")
        ctx = {**contexts[batch], "ocertCounters": r["ocert_counters"]}
        header = genheader._hex(r["header"], f"{what}.header")
        if not header:
            raise GenHeaderError(f"{what}.header is empty")
        out.append(Sample(genheader.parse_context(ctx, f"{what}.context"), header, mutation))
    return out


def meta_for(
    name: str,
    data: bytes,
    generation: Mapping[str, Any],
    iid: str,
    pinned: bool,
    version: dict[str, Any],
    image: str = ledger.DEFAULT_IMAGE,
) -> dict[str, Any]:
    """The ``.meta.json`` of one file; ``image`` is the tag the generator was given."""
    rows = [json.loads(line) for line in data.splitlines()]
    meta: dict[str, Any] = {
        "exporter": {
            "image": image,
            "image_id": iid,
            "pinned": pinned,
            "entrypoint": {"generate": SEEDED_ENTRYPOINT, "validate": "gen-header"},
            "seeded_main": {
                "path": "infra/ledger-oracle/gen-header/seeded/Main.hs",
                "sha256": _seeded_main_sha256(),
                "calls": (
                    "unGen (resize count genSample) (mkQCGen seed) 30 (QuickCheck-2.18.0.0 "
                    "Test/QuickCheck/Gen.hs:66-69, :236-239; Test/QuickCheck/Random.hs:86-91), "
                    "printed as Cardano.Tools.Headers.run prints generateSamples (Headers.hs:67-69)"
                ),
            },
            "dockerfile": "infra/ledger-oracle/Dockerfile (stages gen-header-deps, gen-header-build)",
            "freeze": "infra/ledger-oracle/cabal.project.freeze (cardano-node 11.2.4)",
            "compiler": version["compiler"],
            "packages": version["packages"],
        },
        "haskell": {
            "target": "cardano-node 11.2.4",
            "package": "ouroboros-consensus-5.5.0.0",
            "ouroboros_consensus_commit": CONSENSUS_COMMIT,
            "executable": "gen-header (ouroboros-consensus.cabal:2216-2232)",
            "generate": (
                "genSample (Header.hs:144-148), the generator generateSamples (Header.hs:127-128) "
                "runs, with a recorded seed instead of generate's fresh one"
            ),
            "validate": (
                "Cardano.Tools.Headers.validate (Headers.hs:80-112): doValidateKESSignature "
                "then doValidateVRFSignature (Praos.hs:576-668), expectedError (Header.hs:240-260)"
            ),
            "sources": dict(HASKELL_SOURCES),
        },
        "generation": dict(generation),
        "file": FILENAMES[name],
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "fields": FIELDS[name],
        "regenerate": "python -m vibe.tools.oracle.genheader_vectors --run",
        "check": "python -m vibe.tools.oracle.genheader_vectors --check",
    }
    if name == "samples":
        gz = gzip_bytes(data)
        meta["gzip"] = {
            "level": GZIP_LEVEL,
            "mtime": 0,
            "filename": None,
            "sha256": hashlib.sha256(gz).hexdigest(),
            "bytes": len(gz),
        }
    if name != "contexts":
        meta["coverage"] = coverage(rows)
    else:
        meta["coverage"] = {"rows": len(rows)}
    return meta


def _seeded_main_sha256() -> str | None:
    try:
        return hashlib.sha256(SEEDED_MAIN.read_bytes()).hexdigest()
    except OSError:
        return None


def _generation(c: Collected, per_mutation: int, batch: int, base_seed: int) -> dict[str, Any]:
    return {
        "per_mutation": per_mutation,
        "batch_size": batch,
        "batches": c.batches,
        "base_seed": base_seed,
        "seeds": list(c.seeds),
        "generated": {m: c.generated.get(m, 0) for m in MUTATIONS},
        "weights": dict(MUTATION_WEIGHTS),
        "rule": (
            "batch b is gen-header-seeded --seed seeds[b] --count batch_size, with "
            "seeds[b] = base_seed + b; batches run until every mutation has per_mutation "
            "samples that gen-header validate calls Valid; keep the first per_mutation of "
            "each, in generation order, and every Invalid one. --check regenerates every "
            "batch from its seed and requires the same bytes"
        ),
    }


def parse_seeds(generation: Any, what: str = "generation") -> tuple[int, int, int, list[int]]:
    """``(per_mutation, batch_size, base_seed, seeds)`` of a meta's ``generation``, strictly.

    ``seeds`` must be ``base_seed, base_seed + 1, ...``, one per batch, each a
    valid ``--seed`` (0 to 2^63 - 1).
    """
    if not isinstance(generation, dict):
        raise GenHeaderError(f"{what} must be an object")
    out = []
    for key in ("per_mutation", "batch_size", "batches", "base_seed"):
        v = generation.get(key)
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise GenHeaderError(f"{what}.{key} must be a non-negative integer, got {v!r}")
        out.append(v)
    per_mutation, batch_size, batches, base_seed = out
    if per_mutation < 1 or batch_size < 1:
        raise GenHeaderError(f"{what}: per_mutation and batch_size must be positive")
    seeds = generation.get("seeds")
    if not isinstance(seeds, list) or not all(
        isinstance(x, int) and not isinstance(x, bool) for x in seeds
    ):
        raise GenHeaderError(f"{what}.seeds must be a list of integers")
    if len(seeds) != batches:
        raise GenHeaderError(f"{what}: {len(seeds)} seeds for {batches} batches")
    if seeds != list(range(base_seed, base_seed + batches)):
        raise GenHeaderError(f"{what}.seeds are not base_seed + b for each batch b")
    if seeds and seeds[-1] > SEED_MAX:
        raise GenHeaderError(f"{what}.seeds exceed 2^63 - 1")
    return per_mutation, batch_size, base_seed, seeds


def _dump(meta: Mapping[str, Any]) -> str:
    return json.dumps(meta, indent=2, sort_keys=True) + "\n"


def _on_disk(name: str, data: bytes) -> bytes:
    return gzip_bytes(data) if FILENAMES[name].endswith(".gz") else data


def _write(out_dir: Path, files: Mapping[str, bytes], metas: Mapping[str, str]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        (out_dir / FILENAMES[name]).write_bytes(_on_disk(name, files[name]))
        (out_dir / f"{name}.meta.json").write_text(metas[name])


def read_files(out_dir: Path) -> tuple[dict[str, bytes], dict[str, bytes]]:
    """``(content, on_disk)`` of the three files: ``content`` is the uncompressed JSONL."""
    on_disk = {n: (out_dir / FILENAMES[n]).read_bytes() for n in FILES}
    content = {
        n: gunzip_bytes(raw, FILENAMES[n]) if FILENAMES[n].endswith(".gz") else raw
        for n, raw in on_disk.items()
    }
    return content, on_disk


def _regenerate(
    client: GenHeader, out_dir: Path, files: Mapping[str, bytes], on_disk: Mapping[str, bytes]
) -> int:
    """Regenerate every batch from its recorded seed; 0 when the bytes are identical."""
    metas = {n: json.loads((out_dir / f"{n}.meta.json").read_text()) for n in FILES}
    generation = metas["samples"]["generation"]
    if any(metas[n]["generation"] != generation for n in FILES):
        print("the three metas record different generations", file=sys.stderr)
        return 1
    try:
        per_mutation, batch, base_seed, seeds = parse_seeds(generation)
    except GenHeaderError as e:
        print(f"samples.meta.json: {e}", file=sys.stderr)
        return 1
    try:
        c = collect(client, per_mutation, batch, max_batches=len(seeds), seeds=seeds)
    except GenHeaderError as e:
        print(f"regeneration failed: {e}", file=sys.stderr)
        return 1
    fresh = render(c)
    status = 0
    if c.seeds != seeds:
        print(f"regeneration used {len(c.seeds)} of {len(seeds)} seeds", file=sys.stderr)
        status = 1
    if _generation(c, per_mutation, batch, base_seed) != generation:
        print("regenerated generation counts differ from the meta", file=sys.stderr)
        status = 1
    for name in FILES:
        same = fresh[name] == files[name] and _on_disk(name, fresh[name]) == on_disk[name]
        print(
            f"{name}: regenerated from {len(seeds)} seeds; "
            + ("byte-identical" if same else "DIFFERENT")
        )
        status |= 0 if same else 1
    return status


def _check(client: GenHeader, out_dir: Path) -> int:
    try:
        files, on_disk = read_files(out_dir)
    except GenHeaderError as e:
        print(str(e), file=sys.stderr)
        return 1
    status = 0
    for name in FILES:
        meta = json.loads((out_dir / f"{name}.meta.json").read_text())
        if meta["sha256"] != hashlib.sha256(files[name]).hexdigest():
            print(f"{name}: sha256 differs from its meta", file=sys.stderr)
            status = 1
        if "gzip" in meta and meta["gzip"]["sha256"] != hashlib.sha256(on_disk[name]).hexdigest():
            print(f"{name}: the .gz sha256 differs from its meta", file=sys.stderr)
            status = 1
        if meta.get("exporter", {}).get("seeded_main", {}).get("sha256") != _seeded_main_sha256():
            print(f"{name}: generated by another seeded/Main.hs than this one", file=sys.stderr)
            status = 1
    for name in ("samples", "invalid"):
        rows = [json.loads(line) for line in files[name].splitlines()]
        try:
            samples = samples_from_files(files, name)
        except GenHeaderError as e:
            print(f"{name}: not what --run writes: {e}", file=sys.stderr)
            status = 1
            continue
        fresh = client.validate(samples)
        same = all(
            r.valid == (row["verdict"] == "Valid") and r.message == row.get("message")
            for r, row in zip(fresh, rows, strict=True)
        )
        print(
            f"{name}: {len(rows)} samples re-validated; " + ("identical" if same else "DIFFERENT")
        )
        status |= 0 if same else 1
    return status | _regenerate(client, out_dir, files, on_disk)


def main(argv: list[str] | None = None) -> int:
    """Command line: ``--run``, ``--check`` or ``--preview DIR``."""
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--run", action="store_true", help="generate and freeze (pinned image)")
    mode.add_argument("--check", action="store_true", help="re-validate the frozen files")
    mode.add_argument("--preview", type=Path, metavar="DIR", help="dev: write to a scratch DIR")
    p.add_argument("--image", default=ledger.DEFAULT_IMAGE)
    p.add_argument("--per-mutation", type=int, default=PER_MUTATION)
    p.add_argument("--batch", type=int, default=BATCH)
    p.add_argument("--base-seed", type=int, default=BASE_SEED, help="seed of batch 0")
    p.add_argument("--out", type=Path, default=OUT_DIR, help=argparse.SUPPRESS)
    args = p.parse_args(argv)

    if args.run:
        # Refuse before generating anything: ALLOW_UNPINNED never freezes.
        try:
            ledger.require_freezable(ledger.image_id(args.image))
        except ledger.LedgerOracleError as e:
            print(f"{e}; nothing is generated", file=sys.stderr)
            return 2
    if args.preview is not None:
        target = args.preview.resolve()
        if target.is_relative_to((REPO / "tests").resolve()) or target.is_relative_to(
            (REPO / "packages").resolve()
        ):
            print(f"--preview {target} is inside the repository's tests", file=sys.stderr)
            return 2
    try:
        client = GenHeader(args.image)
    except ledger.LedgerOracleError as e:
        print(str(e), file=sys.stderr)
        return 2
    if args.check:
        return _check(client, args.out)

    version = client.version()
    if not 0 <= args.base_seed <= SEED_MAX - MAX_BATCHES:
        print(f"--base-seed {args.base_seed} is out of range", file=sys.stderr)
        return 2
    c = collect(
        client,
        args.per_mutation,
        args.batch,
        log=sys.stderr,
        seeds=itertools.count(args.base_seed),
    )
    files = render(c)
    gen = _generation(c, args.per_mutation, args.batch, args.base_seed)
    metas = {
        n: _dump(meta_for(n, files[n], gen, client.image_id, client.pinned, version, args.image))
        for n in FILES
    }
    if args.run:
        ledger.require_freezable(client.image_id)  # the ID that answered
        _write(args.out, files, metas)
        where = args.out
    else:
        _write(args.preview, files, metas)
        where = args.preview
    kept = {m: len(v) for m, v in c.kept.items()}
    print(
        f"{c.batches} batches (seeds {c.seeds[0]}..{c.seeds[-1]}), kept {kept}, "
        f"invalid {len(c.invalid)}: written to {where}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
