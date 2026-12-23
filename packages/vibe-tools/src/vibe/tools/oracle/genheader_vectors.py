"""Praos header-validation vectors from Haskell's gen-header (m7.0.10c).

Consumer: module 3.9 (Praos header validation, VNODE-576) needs, per
``Mutation`` (Header.hs:217-233, ``vendor/ouroboros-consensus`` at 88ae3dbc,
under ``ouroboros-consensus-protocol/src/unstable-protocol-testlib/``), at
least 1,000 headers with the generator context they were made in and the
``PraosValidationErr`` Haskell rejects them with, and every ``NoMutation``
header accepted. This module runs :class:`vibe.tools.oracle.genheader.GenHeader`
(Haskell's own gen-header in the pinned ledger-oracle image):

1. ``generate --count B`` in batches (each batch is one ``genContext`` and
   ``B`` ``genMutatedHeader`` draws; Haskell draws the mutation, with
   ``genMutation``'s weights, and a fresh QuickCheck seed: gen-header has no
   seed or mutation option), until every mutation has ``N`` samples Haskell's
   ``validate`` calls ``Valid``;
2. ``validate`` on every batch: ``Valid m`` means the header is accepted
   (``NoMutation``) or rejected with the constructor ``expectedError m``
   requires (:data:`~vibe.tools.oracle.genheader.EXPECTED_ERROR`);
3. keeps the first ``N`` ``Valid`` samples of each mutation, in generation
   order, and every ``Invalid`` sample with Haskell's message.

Files (under ``tests/conformance/vectors/consensus/gen-header/``, each with a
``.meta.json``; see :data:`FIELDS`):

* ``contexts.jsonl``: the batches' generator contexts without
  ``ocertCounters`` (Haskell's JSON, one per line);
* ``samples.jsonl``: the kept samples, ``N`` per mutation;
* ``invalid.jsonl``: the samples ``validate`` answered ``Invalid`` (normally
  none).

Because Haskell's generator is not seedable, ``--check`` cannot regenerate
the bytes. It checks the files against their meta and re-runs Haskell's
``validate`` on every frozen sample: the verdicts must be identical.

Usage::

    python -m vibe.tools.oracle.genheader_vectors --run             # pinned image only
    python -m vibe.tools.oracle.genheader_vectors --check
    VIBE_LEDGER_ORACLE_ALLOW_UNPINNED=1 \\
      python -m vibe.tools.oracle.genheader_vectors --preview DIR   # dev build, scratch DIR
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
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
    GenHeader,
    GenHeaderError,
    Mutation,
    Sample,
    ValidationResult,
)

__all__ = [
    "BATCH",
    "FIELDS",
    "FILES",
    "OUT_DIR",
    "PER_MUTATION",
    "Collected",
    "Kept",
    "collect",
    "coverage",
    "main",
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
FILES = ("contexts", "samples", "invalid")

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
) -> Collected:
    """Generate and validate batches until each mutation has ``per_mutation`` Valid samples."""
    out = Collected()
    i = 0
    while any(len(v) < per_mutation for v in out.kept.values()):
        if out.batches >= max_batches:
            short = {m: len(v) for m, v in out.kept.items() if len(v) < per_mutation}
            raise GenHeaderError(f"{max_batches} batches still short of {per_mutation}: {short}")
        samples = client.generate(batch)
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
) -> dict[str, Any]:
    """The ``.meta.json`` of one file."""
    rows = [json.loads(line) for line in data.splitlines()]
    meta: dict[str, Any] = {
        "exporter": {
            "image": ledger.DEFAULT_IMAGE,
            "image_id": iid,
            "pinned": pinned,
            "entrypoint": "gen-header",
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
            "generate": "generateSamples (Header.hs:127-128) via Cardano.Tools.Headers.run",
            "validate": (
                "Cardano.Tools.Headers.validate (Headers.hs:80-112): doValidateKESSignature "
                "then doValidateVRFSignature (Praos.hs:576-668), expectedError (Header.hs:240-260)"
            ),
            "sources": dict(HASKELL_SOURCES),
        },
        "generation": dict(generation),
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "fields": FIELDS[name],
        "regenerate": "python -m vibe.tools.oracle.genheader_vectors --run",
        "check": "python -m vibe.tools.oracle.genheader_vectors --check",
    }
    if name != "contexts":
        meta["coverage"] = coverage(rows)
    else:
        meta["coverage"] = {"rows": len(rows)}
    return meta


def _generation(c: Collected, per_mutation: int, batch: int) -> dict[str, Any]:
    return {
        "per_mutation": per_mutation,
        "batch_size": batch,
        "batches": c.batches,
        "generated": {m: c.generated.get(m, 0) for m in MUTATIONS},
        "weights": dict(MUTATION_WEIGHTS),
        "rule": (
            "gen-header generate --count batch_size until every mutation has per_mutation "
            "samples that gen-header validate calls Valid; keep the first per_mutation of "
            "each, in generation order, and every Invalid one. QuickCheck's generate draws "
            "a fresh seed per call: the bytes are not reproducible, the verdicts are "
            "(--check re-validates)"
        ),
    }


def _dump(meta: Mapping[str, Any]) -> str:
    return json.dumps(meta, indent=2, sort_keys=True) + "\n"


def _write(out_dir: Path, files: Mapping[str, bytes], metas: Mapping[str, str]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        (out_dir / f"{name}.jsonl").write_bytes(files[name])
        (out_dir / f"{name}.meta.json").write_text(metas[name])


def _check(client: GenHeader, out_dir: Path) -> int:
    files = {n: (out_dir / f"{n}.jsonl").read_bytes() for n in FILES}
    status = 0
    for name in FILES:
        meta = json.loads((out_dir / f"{name}.meta.json").read_text())
        if meta["sha256"] != hashlib.sha256(files[name]).hexdigest():
            print(f"{name}: sha256 differs from its meta", file=sys.stderr)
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
    return status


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
    c = collect(client, args.per_mutation, args.batch, log=sys.stderr)
    files = render(c)
    gen = _generation(c, args.per_mutation, args.batch)
    metas = {
        n: _dump(meta_for(n, files[n], gen, client.image_id, client.pinned, version))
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
    print(f"{c.batches} batches, kept {kept}, invalid {len(c.invalid)}: written to {where}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
