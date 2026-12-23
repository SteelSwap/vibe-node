"""The Haskell golden corpus: every vendored golden file as a :class:`GoldenCase` (m7.0.4).

Haskell counterparts (paths under ``vendor/``):

* ``Test.Util.Serialisation.Golden`` (ouroboros-consensus
  ``ouroboros-consensus/src/unstable-consensus-testlib/Test/Util/Serialisation/Golden.hs``):
  ``goldenTest_all`` (:251-276) runs ``goldenTest_SerialiseDisk`` (:278-306),
  ``goldenTest_SerialiseNodeToNode`` (:311-347, one directory per
  ``BlockNodeToNodeVersion``) and ``goldenTest_SerialiseNodeToClient``
  (:352-406, one directory per ``(QueryVersion, BlockNodeToClientVersion)``).
  Each golden file is ``encode example`` for one labelled example
  (``goldenTests``, :194-226; the file is ``<Name>_<label>``). The drivers
  are ``test/{cardano,shelley,byron}-test/Test/Consensus/*/Golden.hs`` in
  ``ouroboros-consensus-cardano``, writing to ``golden/{cardano,shelley,byron}``.
* cardano-ledger: ``cborAnnGoldenSpec`` of ``exampleTx`` at ``eraProtVerLow``
  (``libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Era.hs:163-168``,
  ``libs/cardano-ledger-binary/testlib/Test/Cardano/Ledger/Binary/Golden.hs:204-225``)
  writes ``eras/<era>/impl/golden/tx.cbor``; ``goldenJsonPParamsSpec`` and
  ``goldenJsonPParamsUpdateSpec``
  (``libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Core/JSON.hs:70-87``)
  check ``pparams.json`` (decode only) and ``pparams-update.json``
  (``encodePretty`` text); ``GoldenTranslation`` checks ``translations.cbor``
  (``eras/{alonzo,babbage,conway}/impl/test/Test/Cardano/Ledger/*/GoldenTranslation.hs``);
  Dijkstra's ``GoldenSpec`` checks ``hashtx.hex`` = ``hashTx exampleDijkstraTx``
  (``eras/dijkstra/impl/test/Test/Cardano/Ledger/Dijkstra/GoldenSpec.hs``,
  ``goldenForHashHex``, Binary/Golden.hs:161-176); and the ledger-binary
  ``GoldenSpec`` writes the Leios ``*PV12``/``*PV13`` files
  (``libs/cardano-ledger-binary/test/Test/Cardano/Ledger/Binary/GoldenSpec.hs``).
* cardano-base: ``Test.Crypto.VRF`` (``cardano-crypto-praos/testlib/Test/Crypto/VRF.hs:48-160``)
  reads ``cardano-crypto-praos/test_vectors/vrf_ver{03,13}_*`` and
  ``Test.Crypto.EllipticCurve`` (``cardano-crypto-class/testlib/Test/Crypto/EllipticCurve.hs:181-396``)
  reads ``bls12-381-test-vectors/test_vectors/*``.

The harness reads the files where the submodules put them; nothing is copied.
A committed manifest (``tests/conformance/golden/corpus.sha256``: one
``<sha256>  <case id>`` line per file, in ``sha256sum`` format) lets the tests
parametrise, and the docs build its table, without the submodules; the
accounting test checks it against the checkout, so a vendor bump that adds,
removes or changes a golden fails until the manifest and the divergence
registry are updated (``python -m vibe.tools.conformance.golden --write``).

Per codec case the check is Haskell's ``encode example == golden`` turned
around: vibe decodes the golden, re-encodes the value, and the bytes must be
the golden's. Where the corpus has a hash golden (Shelley-based ``GenTxId_*``,
the Byron ``HeaderHash``, ``hashtx.hex``; :func:`hash_source`), the hash vibe
takes from the **original** bytes of the paired value must equal it. The
Shelley-based ``HeaderHash_*`` are not such a pair: they are ``mkDummyHash 0``
(ouroboros-consensus-cardano
``src/unstable-shelley-testlib/Test/Consensus/Shelley/Examples.hs:119,277``
over ``exampleHashHeader``, cardano-ledger
``libs/cardano-protocol-tpraos/testlib/Test/Cardano/Protocol/TPraos/Examples.hs:117-118``),
not the hash of ``Block_*``, so they are plain codec cases; nor is the Byron
``GenTxId`` (a dummy hash, see :func:`hash_source`).

A kind with no registered :class:`~vibe.tools.oracle.types.CodecAdapter` fails
(never skips); the divergence registry turns that failure into a strict xfail
owned by the system that must provide the codec.

Layering: standard library and :mod:`vibe.tools.oracle.types` (plus the
divergence registry loader in :func:`main`), so the docs hook can import it
without the vendor submodules or vibe-cardano.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from vibe.tools.oracle.types import Era, GoldenCase, codec_for

__all__ = [
    "CODEC_TEST",
    "CORPORA",
    "CRYPTO_TESTS",
    "DECODE_ONLY_KINDS",
    "MANIFEST",
    "CaseInfo",
    "GoldenCheckError",
    "check_codec_case",
    "describe",
    "golden_case",
    "hash_source",
    "iter_golden",
    "kind_table",
    "load_manifest",
    "render_kind_table",
    "scan",
    "test_node_id",
    "write_manifest",
]

MANIFEST = "tests/conformance/golden/corpus.sha256"
"""The committed manifest, relative to the repo root."""

CODEC_TEST = "tests/conformance/golden/test_codec_goldens.py::test_golden"
"""The parametrised test that checks every codec case."""

CRYPTO_TESTS = {
    "vrf": "tests/conformance/golden/test_crypto_vectors.py::test_vrf_vector",
    "bls": "tests/conformance/golden/test_crypto_vectors.py::test_bls_vector",
}
"""The parametrised tests for the cardano-base crypto vectors, by case-id prefix."""


@dataclass(frozen=True, slots=True)
class Corpus:
    """One vendored golden root: case ids are ``<prefix>/<path below root>``."""

    prefix: str
    root: str
    pattern: str


CORPORA: tuple[Corpus, ...] = (
    Corpus(
        "cardano", "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano", "**/*"
    ),
    Corpus(
        "shelley", "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/shelley", "**/*"
    ),
    Corpus("byron", "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/byron", "**/*"),
    Corpus("ledger", "vendor/cardano-ledger/eras", "*/impl/golden/*"),
    Corpus("ledger-binary", "vendor/cardano-ledger/libs/cardano-ledger-binary/golden", "*"),
    Corpus("vrf", "vendor/cardano-base/cardano-crypto-praos/test_vectors", "*"),
    Corpus(
        "bls", "vendor/cardano-base/cardano-crypto-class/bls12-381-test-vectors/test_vectors", "*"
    ),
)
"""The golden roots of the 11.2.4 pins (``vendor/pins.toml``)."""

_ERAS: dict[str, Era] = {
    "Byron": "byron",
    "Shelley": "shelley",
    "Allegra": "allegra",
    "Mary": "mary",
    "Alonzo": "alonzo",
    "Babbage": "babbage",
    "Conway": "conway",
    "Dijkstra": "dijkstra",
}

ERA_PROT_VER_LOW: dict[str, int] = {
    "shelley": 2,
    "allegra": 3,
    "mary": 4,
    "alonzo": 5,
    "babbage": 7,
    "conway": 9,
    "dijkstra": 12,
}
"""``eraProtVerLow`` per era (cardano-ledger ``Core/Era.hs`` instances), the
version ``cborAnnGoldenSpec`` decodes ``tx.cbor`` at."""

_LEDGER_FILES = {
    "tx.cbor": "ledger/tx",
    "pparams.json": "ledger/pparams-json",
    "pparams-update.json": "ledger/pparams-update-json",
    "translations.cbor": "ledger/translations",
    "hashtx.hex": "ledger/hashtx",
}


DECODE_ONLY_KINDS: Mapping[str, str] = {
    "ledger/pparams-json": "goldenJsonPParamsSpec only decodes the hand-written file (JSON.hs:70-76)",
}
"""Kinds whose Haskell golden check is a decode, not ``encode example == golden``."""


class GoldenCheckError(AssertionError):
    """A golden case failed one of the three checks (or has no codec)."""


@dataclass(frozen=True, slots=True)
class CaseInfo:
    """What a case id says about its file: the ``GoldenCase`` fields but the bytes."""

    case_id: str
    kind: str
    era: Era | None
    version: str
    path: str
    label: str


def _corpus(case_id: str) -> Corpus:
    prefix = case_id.split("/", 1)[0]
    for c in CORPORA:
        if c.prefix == prefix:
            return c
    raise ValueError(f"not a golden case id: {case_id!r}")


def describe(case_id: str) -> CaseInfo:
    """Classify a case id into kind, era, codec version and label.

    Consensus kinds are ``<driver>/<disk|n2n|n2c>/<Name>`` where ``Name`` is the
    ``goldenTests`` test name (``Block``, ``Query``, ...). The rest of the
    file name is the example label: an era (``_Conway``) and/or a further
    label (``_Byron_EBB``, ``_Conway_GetEpochNo``, ``_WrongEraByron``).
    """
    corpus = _corpus(case_id)
    rel = case_id.split("/", 1)[1]
    path = f"{corpus.root}/{rel}"
    parts = rel.split("/")
    name = parts[-1]
    if corpus.prefix in ("cardano", "shelley", "byron"):
        if parts[0] == "disk":
            area, version = "disk", "disk"
        elif "NodeToNode" in parts[0]:
            area, version = "n2n", parts[0]
        else:
            area, version = "n2c", "/".join(parts[:-1])
        test_name, *label_parts = name.split("_")
        era: Era | None = None
        if corpus.prefix != "cardano":
            era = cast(Era, corpus.prefix)
        elif label_parts and label_parts[0] in _ERAS:
            era = _ERAS[label_parts[0]]
            label_parts = label_parts[1:]
        return CaseInfo(
            case_id,
            f"{corpus.prefix}/{area}/{test_name}",
            era,
            version,
            path,
            "_".join(label_parts),
        )
    if corpus.prefix == "ledger":
        era_dir, _impl, _golden, fname = parts
        era = cast(Era, era_dir)
        kind = _LEDGER_FILES.get(fname, f"ledger/{fname}")
        version = "json" if fname.endswith(".json") else f"pv{ERA_PROT_VER_LOW[era_dir]}"
        return CaseInfo(case_id, kind, era, version, path, "")
    if corpus.prefix == "ledger-binary":
        m = re.fullmatch(r"(\w+?)PV(\d+)\.cbor", name)
        if not m:
            raise ValueError(f"unexpected ledger-binary golden {name!r}")
        return CaseInfo(case_id, f"ledger-binary/{m[1]}", None, f"pv{m[2]}", path, "")
    if corpus.prefix == "vrf":
        m = re.fullmatch(r"vrf_ver(03|13)_(\w+)", name)
        if not m:
            raise ValueError(f"unexpected VRF vector {name!r}")
        kind = "crypto/vrf-praos" if m[1] == "03" else "crypto/vrf-praos-batchcompat"
        return CaseInfo(case_id, kind, None, f"ietfdraft{m[1]}", path, m[2])
    stem = name.removesuffix("_test_vectors").replace("_", "-")
    return CaseInfo(case_id, f"crypto/bls12-381-{stem}", None, "bls12-381", path, "")


def test_node_id(case_id: str) -> str:
    """The pytest node id of the test that checks ``case_id``."""
    prefix = case_id.split("/", 1)[0]
    return f"{CRYPTO_TESTS.get(prefix, CODEC_TEST)}[{case_id}]"


test_node_id.__test__ = False  # type: ignore[attr-defined]  # not a pytest test


def scan(root: Path) -> dict[str, Path]:
    """Every golden file under the corpora in the checkout at ``root``, by case id."""
    found: dict[str, Path] = {}
    for c in CORPORA:
        base = root / c.root
        for p in sorted(base.glob(c.pattern)):
            if p.is_file():
                found[f"{c.prefix}/{p.relative_to(base).as_posix()}"] = p
    return found


def load_manifest(root: Path) -> dict[str, str]:
    """The committed manifest: case id to sha256 hex."""
    out: dict[str, str] = {}
    for n, line in enumerate((root / MANIFEST).read_text().splitlines(), 1):
        if not line or line.startswith("#"):
            continue
        digest, sep, case_id = line.partition("  ")
        if not sep or len(digest) != 64 or case_id in out:
            raise ValueError(f"{MANIFEST}:{n}: malformed or duplicate line {line!r}")
        describe(case_id)  # every id must classify
        out[case_id] = digest
    return out


def write_manifest(root: Path) -> int:
    """Rewrite the manifest from the checkout; returns the number of files."""
    files = scan(root)
    lines = [
        "# Golden corpus manifest (m7.0.4): sha256 and case id of every vendored golden file.",
        "# Regenerate with: python -m vibe.tools.conformance.golden --write",
    ]
    lines += [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {cid}" for cid, p in files.items()]
    (root / MANIFEST).write_text("\n".join(lines) + "\n")
    return len(files)


def golden_case(case_id: str, root: Path) -> GoldenCase:
    """Read one case from the checkout at ``root``."""
    info = describe(case_id)
    data = (root / info.path).read_bytes()
    return GoldenCase(
        kind=info.kind, era=info.era, version=info.version, path=info.path, data=data
    )


def iter_golden(kind_prefix: str = "", root: Path | None = None) -> Iterator[GoldenCase]:
    """Every golden case whose kind starts with ``kind_prefix`` (the ``vibe.tools.oracle.types`` contract)."""
    base = root if root is not None else _find_root()
    for case_id in scan(base):
        if describe(case_id).kind.startswith(kind_prefix):
            yield golden_case(case_id, base)


def _find_root() -> Path:
    for p in (Path.cwd(), *Path.cwd().parents):
        if (p / "vendor/pins.toml").is_file():
            return p
    raise FileNotFoundError("repo root (vendor/pins.toml) not found above the working directory")


def hash_source(case_id: str) -> str | None:
    """The case whose original-bytes hash the hash golden ``case_id`` holds, if any.

    * Shelley-based ``GenTxId_<label>`` is ``txId`` of ``GenTx_<label>`` in the
      same directory (``exampleGenTxId = unlabelled $ txId tx``,
      Shelley/Examples.hs:104-105, 240-241). The Byron ``GenTxId`` is not: it
      is ``ByronTxId CC.exampleTxId`` (Byron/Examples.hs:265-266), the dummy
      ``serializeCborHash "golden"`` (cardano-ledger
      ``eras/byron/ledger/impl/testlib/Test/Cardano/Chain/UTxO/Example.hs:78-79,147-148``),
      so it is a plain codec case.
    * The Byron ``HeaderHash`` is ``blockHash exampleBlock``
      (Byron/Examples.hs:259-260), the hash of ``Block_regular`` (cardano:
      ``Block_Byron_regular``) in the ``disk`` directory. The Shelley-based
      ones are ``mkDummyHash 0`` and unpaired.
    * ``ledger/dijkstra/hashtx.hex`` is ``hashTx`` (not ``txId``) of that
      era's ``exampleTx`` (``tx.cbor``).

    ``tests/conformance/golden/test_hash_pairs.py`` checks this table against
    the golden bytes.
    """
    head, _, name = case_id.rpartition("/")
    byron = case_id.startswith("byron/") or name.endswith("_Byron")
    if name == "hashtx.hex":
        return f"{head}/tx.cbor"
    if (name == "GenTxId" or name.startswith("GenTxId_")) and not byron:
        return f"{head}/GenTx{name.removeprefix('GenTxId')}"
    if name == "HeaderHash" and case_id.startswith("byron/"):
        return f"{head}/Block_regular"
    if name == "HeaderHash_Byron":
        return f"{head}/Block_Byron_regular"
    return None


def _fail(case: GoldenCase, msg: str) -> GoldenCheckError:
    return GoldenCheckError(f"{case.path} ({case.kind}): {msg}")


def _adapter(case: GoldenCase):  # type: ignore[no-untyped-def]
    adapter = codec_for(case.kind)
    if adapter is None:
        raise _fail(case, f"no vibe codec registered for kind {case.kind!r}")
    return adapter


def check_codec_case(case_id: str, root: Path) -> None:
    """Run the golden checks for one codec case; raises :class:`GoldenCheckError`.

    1. vibe decodes the golden (``CodecAdapter.decode``);
    2. vibe re-encodes the value to exactly the golden bytes (``encode example ==
       golden``, Golden.hs:93-192), except for :data:`DECODE_ONLY_KINDS`, where
       Haskell's check is the decode alone;
    3. for a hash golden, the hash vibe takes from the original bytes of the
       paired case equals the golden's hash.
    """
    case = golden_case(case_id, root)
    source = hash_source(case_id)
    if case.kind == "ledger/hashtx":
        text = case.data.decode("ascii")
        if not re.fullmatch(r"[0-9a-f]{64}", text):
            raise _fail(case, "not hashToStringAsHex output (64 lowercase hex digits)")
        expected = bytes.fromhex(text)
    else:
        adapter = _adapter(case)
        value = adapter.decode(case)
        got = case.data if case.kind in DECODE_ONLY_KINDS else adapter.encode(value, case)
        if got != case.data:
            raise _fail(
                case,
                f"re-encoding differs from the golden ({len(got)} vs {len(case.data)} bytes; "
                f"first difference at byte {_first_diff(got, case.data)})",
            )
        expected = adapter.hash(value) if source else None
    if source is not None:
        src = golden_case(source, root)
        src_adapter = _adapter(src)
        got_hash = src_adapter.hash(src_adapter.decode(src))
        if got_hash is None or got_hash != expected:
            raise _fail(
                case,
                f"hash of {src.path} from its original bytes is "
                f"{None if got_hash is None else got_hash.hex()}, golden says "
                f"{None if expected is None else expected.hex()}",
            )


def _first_diff(a: bytes, b: bytes) -> int:
    return next(
        (i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b))
    )


# ---------------------------------------------------------------------------
# Per-kind status table (docs/development/test-matrix.md, the accounting test)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KindRow:
    """Per-kind totals: files, passing cases and divergences by owner branch."""

    kind: str
    files: int
    passing: int
    owners: Mapping[str, int]
    findings: tuple[str, ...]
    systems: tuple[str, ...]


def kind_table(
    case_ids: Iterable[str], registry: Mapping[str, object]
) -> tuple[list[KindRow], list[str]]:
    """Join the manifest with the divergence registry.

    ``registry`` maps pytest node ids to entries with ``owner_branch``,
    ``finding`` and ``system`` attributes
    (:class:`vibe.tools.conformance.divergences.Divergence`). Returns the
    rows and the golden test ids registered for no manifest case.
    """
    files: Counter[str] = Counter()
    owners: dict[str, Counter[str]] = defaultdict(Counter)
    findings: dict[str, set[str]] = defaultdict(set)
    systems: dict[str, set[str]] = defaultdict(set)
    known: set[str] = set()
    for cid in case_ids:
        kind = describe(cid).kind
        files[kind] += 1
        node = test_node_id(cid)
        known.add(node)
        if (div := registry.get(node)) is not None:
            owners[kind][div.owner_branch] += 1  # type: ignore[attr-defined]
            findings[kind].add(div.finding)  # type: ignore[attr-defined]
            systems[kind].add(div.system)  # type: ignore[attr-defined]
    golden_tests = (CODEC_TEST, *CRYPTO_TESTS.values())
    stray = sorted(t for t in registry if t.split("[", 1)[0] in golden_tests and t not in known)
    rows = [
        KindRow(
            kind=k,
            files=n,
            passing=n - sum(owners[k].values()),
            owners=dict(sorted(owners[k].items())),
            findings=tuple(sorted(findings[k])),
            systems=tuple(sorted(systems[k])),
        )
        for k, n in sorted(files.items())
    ]
    return rows, stray


def render_kind_table(rows: Iterable[KindRow], markdown: bool = True) -> str:
    """The per-kind table as markdown (docs) or plain text (terminal)."""
    rows = list(rows)
    total = sum(r.files for r in rows)
    passing = sum(r.passing for r in rows)
    if markdown:
        out = [
            "| Kind | Files | Pass | Divergent | Owner branches (files) | Findings |",
            "|------|------:|-----:|----------:|------------------------|----------|",
        ]
        for r in rows:
            own = "<br>".join(f"`{b}` ({n})" for b, n in r.owners.items()) or "—"
            out.append(
                f"| `{r.kind}` | {r.files} | {r.passing} | {r.files - r.passing} | {own} | "
                f"{', '.join(r.findings) or '—'} |"
            )
        out.append(f"| **Total** | **{total}** | **{passing}** | **{total - passing}** | | |")
        return "\n".join(out)
    width = max(len(r.kind) for r in rows)
    out = [f"{'kind':<{width}}  files  pass  div  owners"]
    for r in rows:
        own = ", ".join(f"{b}:{n}" for b, n in r.owners.items())
        out.append(
            f"{r.kind:<{width}}  {r.files:5}  {r.passing:4}  {r.files - r.passing:3}  {own}"
        )
    out.append(f"{'TOTAL':<{width}}  {total:5}  {passing:4}  {total - passing:3}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    """``--write``: regenerate the manifest; default: print the per-kind table."""
    from vibe.tools.conformance.divergences import DEFAULT_REGISTRY, load_registry

    ap = argparse.ArgumentParser(prog="python -m vibe.tools.conformance.golden")
    ap.add_argument("--root", type=Path, default=None, help="repo root (default: search upward)")
    ap.add_argument("--write", action="store_true", help="rewrite the manifest from vendor/")
    args = ap.parse_args(argv)
    root = args.root or _find_root()
    if args.write:
        print(f"wrote {write_manifest(root)} cases to {MANIFEST}")
        return 0
    rows, stray = kind_table(load_manifest(root), load_registry(root / DEFAULT_REGISTRY))
    print(render_kind_table(rows, markdown=False))
    for t in stray:
        print(f"registered but not in the manifest: {t}", file=sys.stderr)
    return 1 if stray else 0


if __name__ == "__main__":
    raise SystemExit(main())
