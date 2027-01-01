"""Frozen Haskell evidence must name a pinned Haskell build (m7.0.15, EVID-4).

CI runs no Docker and no Haskell, so everything it checks against Haskell was
frozen into the repository first: oracle answers, recorded node sessions,
storage-model traces. Such a file is only evidence if it says which Haskell
produced it. The Haskell projects get this for free (a golden file sits next
to the code that wrote it, at the same commit); here the producer is an image
or a release binary, so the tie is recorded next to the data and checked.

Evidence
    Every tracked file under a ``vectors/`` or ``recorded/`` directory of
    ``tests/conformance/`` (``tests/conformance/vectors/``,
    ``differential/*/vectors/``, ``network_oracle/vectors/``, the tip
    monitor's, memory sampler's, toolbox's, scenarios' and devnet lock's
    ``recorded/``, ...), every ``*.oracle.*`` file under ``tests/`` or
    ``packages/*/tests/``, and every file under the :data:`RECORDED_ROOTS`
    (recorded Haskell output kept beside the tests that parse it), except the
    inputs in :data:`INPUTS` (upstream files the node reads, not Haskell
    output) and ``README.md`` files (they describe the data).

Provenance record
    A ``*meta.json`` file, or the ``meta``/``oracle`` object (or top-level
    ``image_id``) a JSON evidence file carries itself.

Covered, per file (m7.0.15b)
    A file is covered by its own record, by ``<stem>.meta.json`` beside it, or
    by a ``*meta.json`` in its directory or a parent directory that **names**
    it: some key or string value of the record is the file's path relative to
    the record's directory (a ``covers`` list, a ``files`` table, a
    ``fixture_sha256`` map...). A record does not cover a whole directory: a
    file dropped next to it, or produced by another build, is uncovered until
    a record names it.

Tied to a pinned Haskell build
    Every image digest the record names (``image_id``, ``*_image_id``,
    ``manifest_digest``/``config_digest``, ``<arch>_manifest``/``<arch>_config``)
    is a pin, and it names at least one. A record that names no image must
    carry the release binary's version in a version field (``node_version``,
    ``cardano_node`` or ``cardano_node_version``) in one of two exact
    forms: ``cardano-node --version``'s own two lines (``cardano-node 11.2.4 -
    <os-arch> - <ghc>`` and ``git rev <rev>``) or ``11.2.4 (git rev <rev>)``,
    with the version and the full 40-hex rev equal to the pinned ones
    (``vendor/cardano-node``'s cabal version and gitlink): a live cardano-node
    11.2.4 answered. A ``git rev`` anywhere else (a note, a command line) does
    not count.

    The pins are every ``PINNED_IMAGES`` tuple in ``vibe.tools.oracle`` (read
    from the source, so a broken import cannot hide one) and the README-only
    pins in :data:`README_PINS` (images no Python client pins, such as the
    devnet-init builds), each while its build recipe (``infra/**/README.md``)
    still lists it. Every digest a build recipe lists must be one or the other
    (:func:`unclaimed_readme_digests`): a pin dropped from ``PINNED_IMAGES``
    stops being a pin although its README row is still there, and the gate
    names the row. A run's results README (``infra/**/results/``) is not a
    build recipe and also records vibe-node's own images, and a base image row
    (``| Base ...``) names no Haskell build: neither gives a pin.

Recorded from vibe-node's own tree (m7.0.15b)
    A record with ``"producer": "vibe-node"`` vouches for copies of the
    repository's own files (the devnet lock's recorded ``m7.0.6`` scripts),
    not Haskell output. It names the commit they were recorded from (40 hex)
    and a ``git_blobs`` map from each file (relative to the record) to its git
    blob ID, which must equal the committed file's ``git hash-object``. The
    blob check alone is circular (anyone can hash the file beside the
    record), so the record must also be listed in :data:`VIBE_SOURCE_RECORDS`:
    a new one is a reviewed change here, as a README-only pin is.

Data outside the evidence roots (M7.0.15, Elder's decision of 2026-12-28)
    The gate checks only the evidence above; data elsewhere in a test tree is
    not swept in. But none may land silently: every tracked data file of
    ``tests/`` or ``packages/*/tests/`` outside the evidence roots and the
    :data:`INPUTS` must be listed, by path or directory prefix, in
    :data:`NOT_EVIDENCE` with what it is and who reads it
    (:func:`unlisted_data`), and every entry must still match such a file
    (:func:`stale_not_evidence`). A data file is any tracked file but Python
    (``.py``, ``.pyi``), shell scripts (``.sh``), ``README.md`` and ``.gitkeep``:
    the tracked data has no single set of suffixes (``.chunk``, ``.primary``,
    ``.dat``, extensionless VRF vectors, ``.toml``, ``.hs`` excerpts), so a list
    of data suffixes would miss the next new one. A listing never removes a
    file from the evidence: :func:`evidence_files` does not read it.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PurePosixPath

__all__ = [
    "INPUTS",
    "NOT_EVIDENCE",
    "README_PINS",
    "VIBE_SOURCE_RECORDS",
    "RECORDED_ROOTS",
    "Pins",
    "Record",
    "check_record",
    "coverage_groups",
    "evidence_files",
    "image_digests",
    "in_evidence_roots",
    "named_files",
    "pinned_image_ids",
    "pinned_node_rev",
    "pinned_node_version",
    "pins",
    "outside_roots_data",
    "provenance_records",
    "readme_digests",
    "stale_not_evidence",
    "unclaimed_readme_digests",
    "uncovered",
    "unlisted_data",
    "version_fields",
]

ORACLE_PACKAGE = "packages/vibe-tools/src/vibe/tools/oracle"
NODE_CABAL = "cardano-node/cardano-node.cabal"
"""The node's cabal file, inside ``vendor/cardano-node``."""
_VECTORS = re.compile(r"^tests/conformance/(.+/)?(vectors|recorded)/")
_ORACLE_FILE = re.compile(r"^(tests|packages/[^/]+/tests)/.*\.oracle\.")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_ANY_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_IMAGE_KEY = re.compile(r"(^|_)image_id$|^(manifest|config)_digest$|^[a-z0-9]+_(manifest|config)$")
_VERSION_KEY = re.compile(r"^(node_version|cardano_node|cardano_node_version)$")
_VERSION_FORMS = (
    # cardano-node --version: "<name> <version> - <os>-<arch> - <compiler>-<ver>"
    # then "git rev <gitRev>" (cardano-node/app/cardano-node.hs, runVersionCommand)
    re.compile(r"cardano-node (\d+\.\d+\.\d+) - \S+ - \S+\ngit rev ([0-9a-f]{40})\n?"),
    re.compile(r"(\d+\.\d+\.\d+) \(git rev ([0-9a-f]{40})\)"),
)
_RECORD_KEYS = ("meta", "oracle", "image_id")
_VIBE = "vibe-node"
_DOCS = "README.md"
_TEST_TREE = re.compile(r"^(tests|packages/[^/]+/tests)/")
_CODE_SUFFIXES = (".py", ".pyi", ".sh")
_NOT_DATA_NAMES = (_DOCS, ".gitkeep")

INPUTS: Mapping[str, str] = {
    "tests/conformance/vectors/node/configs/": (
        "the published preprod configuration and genesis files: input the node reads, "
        "not Haskell output"
    ),
    "tests/conformance/vectors/oracle-decode/edges/cases.jsonl.gz": (
        "the decode-edge questions for the ledger oracle (M7.0.8c): transactions and "
        "blocks vibe's generator built from the committed corpus and the vendored "
        "goldens, not Haskell output; answers.jsonl.gz and meta.json, written by the "
        "freeze, are the evidence"
    ),
    "tests/conformance/vectors/oracle-decode/edges/manifest.json": (
        "the decode-edge generator's manifest (M7.0.8c): seed, caps, counts and source "
        "hashes of cases.jsonl.gz, not Haskell output"
    ),
    "packages/vibe-cardano/tests/crypto/fixtures/cardano-cli/throwaway.kes.skey": (
        "the throwaway Sum6KES sign key: random key material the KES tests and the "
        "pinned cardano-cli read, which no build can re-derive (M7.1.2b; its "
        "verification key is tied by meta.json beside it)"
    ),
    "tests/conformance/vectors/ledger/v1v2-context/cases.jsonl": (
        "M7.5.9d's PlutusV1/V2 context cases: transactions vibe-tools builds and signs "
        "(v1v2_context_cases --write-inputs), the oracle's input, not Haskell output; "
        "Haskell's answers go to answers.jsonl beside it, covered by meta.json"
    ),
    "tests/conformance/vectors/ledger/v1v2-context/inputs.meta.json": (
        "the manifest of those inputs (seed, sources, the corpus pre-states they are "
        "judged on); it names no image because no Haskell has answered yet"
    ),
    "tests/conformance/vectors/block/block-only-cases/blocks/": (
        "M7.0.11g's re-signed blocks: vibe-built transactions in block 68 of the "
        "re-signing chain, its header forged again by vibe.tools.conformance.resign; the "
        "ledger oracle's input, not Haskell output (meta.json, once frozen, names the image "
        "that judged them)"
    ),
    "tests/conformance/vectors/block/block-only-cases/manifest.json": (
        "M7.0.11g's case list: what each block holds and the derived states' hashes, "
        "with no expected answer"
    ),
}
"""Path prefixes under the evidence roots that hold inputs, with the reason."""

RECORDED_ROOTS: Mapping[str, str] = {
    "tests/conformance/differential/tx/corpus/": (
        "M7.4.21's tx corpus: the ledger oracle's applyTx verdicts at PV 10 and PV 11 "
        "(corpus.meta.json names the image and every file; test_tx_corpus.py)"
    ),
    "tests/conformance/fixtures/ledger-oracle-plutus/": (
        "the m7.5.7r ledger oracle's plutus.* answers (test_ledger_oracle_plutus_client.py)"
    ),
    "tests/conformance/consensus/fixtures/gen-header/": (
        "gen-header's recorded output (test_genheader_client.py)"
    ),
    "packages/vibe-cardano/tests/fixtures/praos/": (
        "Haskell-written PraosState values and preview headers (m7.3.3)"
    ),
    "packages/vibe-cardano/tests/crypto/fixtures/cardano-cli/": (
        "key, opcert and verdict files cardano-cli wrote (m7.1.2)"
    ),
}
"""Recorded Haskell output outside ``vectors/``/``recorded/`` (m7.0.15b), with what it is."""

_VC = "packages/vibe-cardano/tests/"

NOT_EVIDENCE: Mapping[str, str] = {
    # Recorded from Haskell, kept outside the evidence roots (Elder, 2026-12-28)
    _VC + "fixtures/haskell-db/": (
        "ImmutableDB chunks and a VolatileDB file Haskell nodes wrote (preprod Byron, "
        "preview), with Haskell's answers on them (db-analyser, blockMatchesHeader); the "
        "chunk and VolatileDB directories' READMEs give their origin and SHA-256s, and each "
        "answer names its image in its own JSON, a meta.json or a README; read by the "
        "storage, consensus, ledger, protocol, forge, node, network, serialization and "
        "conformance tests"
    ),
    _VC + "ledger/golden/chunked_bignum/": (
        "the ledger oracle's verdicts on chunked-bignum transactions (meta.json and "
        "framing.meta.json name the image), with the ledger state (pre.nes.cbor), preview "
        "block and PlutusV2 cost model they use (m7.1.10, m7.5.9a); read by the "
        "chunked-bignum tests"
    ),
    _VC + "ledger/golden/tx_out_mempack_preview.json": (
        "MemPack TxIn/TxOut bytes from a preview LedgerDB snapshot a Haskell node wrote "
        "(its 'source' field); read by test_compact_tx_out_cbor.py, conway/test_tx_out.py, "
        "test_ledger_state_golden.py and test_mithril_nes.py"
    ),
    _VC + "plutus/ledger/golden/": (
        "the ledger oracle's fromBuiltinData verdicts on script contexts, each file naming "
        "its image in its own 'oracle' object; read by test_txinfo_v1v2.py and test_txinfo_v3.py"
    ),
    _VC + "protocol/fixtures/preview_headers.json": (
        "Conway headers read out of a Haskell node's preview ImmutableDB (its 'source' "
        "field); read by the praos header tests"
    ),
    # Answers of a library or a toolchain, not of cardano-node
    _VC + "crypto/fixtures/ed25519_differential.json": (
        "verdicts of the libsodium build cardano-node 11.2.4 pins (vendor/libsodium-iog), "
        "recorded through ctypes by scripts/ed25519-golden.sh; read by the ed25519 tests"
    ),
    _VC + "crypto/fixtures/ed25519_edge_cases.json": (
        "crafted edge-case signatures with the pinned libsodium 1.0.18 build's verdicts, "
        "recorded by a C harness; read by test_dsign.py"
    ),
    _VC + "plutus/data/golden/data_oracle_1.71.0.0.json": (
        "answers of the plutus 1.71.0.0 uplc sidecar, not of cardano-node; read by "
        "test_data_golden.py and ledger/core/plutus/test_data.py"
    ),
    "packages/vibe-core/tests/fixtures/ghc/": (
        "GHC 9.6.7 RTS behaviour recorded by masked_handler_order.hs in a GHC image "
        "(meta.json), with the program itself; read by test_inflight_exception.py"
    ),
    # Upstream copies, inputs to our tests
    _VC + "crypto/fixtures/vrf_ver03/": (
        "a verbatim copy of cardano-base's cardano-crypto-praos/test_vectors/vrf_ver03_* "
        "(upstream test vectors); read by test_vrf_vectors.py and test_text_envelope.py"
    ),
    "tests/conformance/storage/golden/fs-api-0.4.0.0-System-FS-API.hs": (
        "a frozen excerpt of fs-api 0.4.0.0's Haskell source (fs-sim 700fc500), upstream "
        "source, not node output; read by test_storage_runtime_contracts.py"
    ),
    # vibe-node's own files
    _VC + "serialization/golden/legacy_cbor_main_runtime.jsonl": (
        "what vibe-node's legacy CBOR layer (cbor2pure 5.8.1 under pycardano 0.19.2) did, "
        "recorded by record_legacy_cbor_baseline.py: vibe output, not Haskell; read by "
        "test_legacy_cbor.py"
    ),
    "tests/conformance/divergences/": (
        "the divergence registry, vibe-node's own list of known divergences; read by the "
        "divergences plugin"
    ),
    "tests/conformance/golden/corpus.sha256": (
        "the golden corpus manifest: the SHA-256 of each Haskell golden file in the vendor "
        "submodules, written by `vibe.tools.conformance.golden --write` (the goldens stay "
        "in the submodules)"
    ),
    "tests/conformance/layout_allowlist.txt": (
        "the layout guard's frozen list of legacy test files (m7.0.3), vibe-node's own"
    ),
}
"""Data in a test tree outside the evidence roots, by path or ``/``-ended prefix, with what
it is and what reads it (M7.0.15). The gate does not check these files' provenance;
it requires only that each such file be listed here (Elder's decision of 2026-12-28)."""

README_PINS: Mapping[str, str] = {
    "sha256:5136ef347798bee256e8ceb0bf2893556b02abc9e1f4f9e70045d815523c2fd9": (
        "infra/devnet/README.md, pinned vibe-devnet-init builds (amd64, commit 645cd23c)"
    ),
    "sha256:413cd90ec9a4846e0b331f2950fc1b2e017066522b5ef5f9d34b5a312f8b8f1a": (
        "infra/devnet/README.md, pinned vibe-devnet-init builds (amd64, commit fbb0f581)"
    ),
    "sha256:f699a2c105b8de77eb0788446536c65252250e1c5037773466cacab6254b265b": (
        "infra/devnet/README.md, pinned vibe-devnet-init builds (amd64, commit da1ba95a; "
        "M7.5.10's live Plutus battery)"
    ),
    "sha256:b43e91389f5cf0395b17bdb5bf95e4f0ae416eb8f48f6f5eebde830a51dd655a": (
        "infra/devnet/README.md, pinned vibe-devnet-init builds (amd64, commit ee1eab9f; "
        "M7.5.8's cost-model governance run)"
    ),
    "sha256:50c86098cc34622586669d7e8f3f7151f6e22b4105b6fd944250051038111143": (
        "infra/devnet/README.md, pinned vibe-devnet-init builds (amd64, commit 49703f07; "
        "M7.5.9b's live V3 reject battery)"
    ),
    "sha256:74ecd8ebfc01544ac7e072d98f2a12b3ae51c33c0abffb15ba3a0c3b9546e22b": (
        "infra/devnet/README.md, pinned vibe-devnet-init builds (amd64, commit a5ebddd9; "
        "M7.0.11c's two-node capture)"
    ),
    "sha256:a7d8d3ec3bdee020dab6c6d16961e45d9e23c55a4be687f4459282f968c9fd8a": (
        "infra/devnet/README.md, pinned vibe-devnet-init builds (amd64, commit 10288666; "
        "M7.0.16b's frozen scheduled-injector runs, VNODE-802)"
    ),
    "sha256:e68ae13fa31332b7762e58e9b003733bae8c0a0e977abed72c83cf1c9a6531f1": (
        "infra/devnet/README.md, pinned vibe-devnet-init builds (arm64, tree of commit "
        "c49011c6; pinned by M7.3.9b, VNODE-683)"
    ),
    "sha256:3989755b0321da8c9115f2f9ec4d9fa3be1d61b1fe63786b504c568bf392a15a": (
        "infra/ledger-oracle/README.md, Mempool traces: the ledger-oracle-deps:11.2.4-m7010 "
        "stage the hotkey and mempool-trace builds used"
    ),
    "sha256:d0de8458c6aecf9ded99bf8ce63a03c44049ec5b3e6f5278cf6ecdba5a596b96": (
        "infra/ledger-oracle/README.md, N2N server traces (arm64, containerd ID)"
    ),
    "sha256:9fa86d7ee2b76f6737ffda0845cf52c31d842f7572037b81639dc6ec1f29d786": (
        "infra/ledger-oracle/README.md, N2N server traces (arm64, classic ID)"
    ),
}
"""Image IDs only a build recipe README pins (no ``PINNED_IMAGES`` client), with where.

Adding a README-only pin is a reviewed change here as well as in the README."""

VIBE_SOURCE_RECORDS: Mapping[str, str] = {
    "tests/conformance/devnet_lock/recorded/meta.json": (
        "the devnet lock's copies of infra/devnet/lib/host-run.sh and infra/devnet/devnet-run "
        "at main 7ed5554b (test_devnet_lock.py pins the same blob IDs)"
    ),
}
"""The ``"producer": "vibe-node"`` records the gate accepts, with what they hold (m7.0.15b)."""


@dataclass(frozen=True, slots=True)
class Record:
    """One provenance record: the path it lives in and its JSON object."""

    path: str
    data: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class Pins:
    """What a record may name: the pinned image IDs and the pinned release."""

    images: frozenset[str]
    node_rev: str
    node_version: str


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout


@cache
def tracked_files(repo: Path) -> tuple[str, ...]:
    """Tracked files under ``tests/`` and ``packages/`` (repo-relative, POSIX)."""
    return tuple(_git(repo, "ls-files", "-z", "tests", "packages").split("\0")[:-1])


def _is_evidence(f: str) -> bool:
    if PurePosixPath(f).name == _DOCS or f.startswith(tuple(INPUTS)):
        return False
    return bool(_VECTORS.match(f) or _ORACLE_FILE.match(f) or f.startswith(tuple(RECORDED_ROOTS)))


def in_evidence_roots(path: str) -> bool:
    """``path`` (repo-relative, POSIX; a file or a directory) is, or is under, a place the
    gate treats as evidence: a ``vectors/``/``recorded/`` directory of
    ``tests/conformance/``, an ``*.oracle.*`` file of a test tree, or a
    :data:`RECORDED_ROOTS` prefix; not an :data:`INPUTS` prefix (M7.0.15b guard check).
    """
    if (path + "/").startswith(tuple(INPUTS)) or path.startswith(tuple(INPUTS)):
        return False
    return bool(
        _VECTORS.match(path + "/")
        or _ORACLE_FILE.match(path)
        or (path + "/").startswith(tuple(RECORDED_ROOTS))
    )


def evidence_files(repo: Path) -> list[str]:
    """Every tracked frozen-evidence file, inputs and READMEs excluded."""
    return [f for f in tracked_files(repo) if _is_evidence(f)]


def outside_roots_data(repo: Path) -> list[str]:
    """Tracked data files of a test tree outside the evidence roots and the :data:`INPUTS`.

    A data file is any file but Python, a shell script, ``README.md`` or ``.gitkeep``.
    """
    out = []
    for f in tracked_files(repo):
        path = PurePosixPath(f)
        if not _TEST_TREE.match(f) or path.name in _NOT_DATA_NAMES:
            continue
        if path.suffix in _CODE_SUFFIXES or f.startswith(tuple(INPUTS)):
            continue
        if not _is_evidence(f):
            out.append(f)
    return out


def _listed(f: str, entry: str) -> bool:
    return f.startswith(entry) if entry.endswith("/") else f == entry


def unlisted_data(repo: Path, listed: Mapping[str, str] = NOT_EVIDENCE) -> list[str]:
    """:func:`outside_roots_data` files no ``listed`` path or ``/``-ended prefix names."""
    return [f for f in outside_roots_data(repo) if not any(_listed(f, e) for e in listed)]


def stale_not_evidence(repo: Path, listed: Mapping[str, str] = NOT_EVIDENCE) -> list[str]:
    """``listed`` entries that name no :func:`outside_roots_data` file (gone, moved, or
    under an evidence root, where a listing changes nothing).
    """
    data = outside_roots_data(repo)
    return [e for e in listed if not any(_listed(f, e) for f in data)]


@cache
def _client_pins(repo: Path) -> frozenset[str]:
    pins: set[str] = set()
    for src in sorted((repo / ORACLE_PACKAGE).glob("*.py")):
        for node in ast.parse(src.read_text()).body:
            target = node.targets[0] if isinstance(node, ast.Assign) else None
            if isinstance(node, ast.AnnAssign):
                target = node.target
            if not (isinstance(target, ast.Name) and target.id == "PINNED_IMAGES"):
                continue
            for call in ast.walk(node.value):
                if isinstance(call, ast.keyword) and call.arg in (
                    "manifest_digest",
                    "config_digest",
                ):
                    if isinstance(call.value, ast.Constant) and isinstance(call.value.value, str):
                        pins.add(call.value.value)
    return frozenset(pins)


@cache
def readme_digests(repo: Path) -> dict[str, tuple[str, ...]]:
    """Every image ID a build recipe README lists, with its ``path:line`` locations."""
    out: dict[str, list[str]] = {}
    for readme in sorted((repo / "infra").rglob("README.md")):
        rel = readme.relative_to(repo)
        if "results" in rel.parts:
            continue  # a run's results, not a build recipe (it lists vibe's images too)
        for n, line in enumerate(readme.read_text().splitlines(), 1):
            if line.lstrip().startswith("| Base"):  # a base image is no Haskell build
                continue
            for digest in _ANY_DIGEST.findall(line):
                out.setdefault(digest, []).append(f"{rel.as_posix()}:{n}")
    return {d: tuple(v) for d, v in out.items()}


@cache
def pinned_image_ids(repo: Path) -> frozenset[str]:
    """``PINNED_IMAGES`` in the oracle clients, and the README-only pins a README still lists."""
    listed = readme_digests(repo)
    return _client_pins(repo) | {d for d in README_PINS if d in listed}


def unclaimed_readme_digests(repo: Path) -> dict[str, tuple[str, ...]]:
    """README digests that neither a client nor :data:`README_PINS` pins (a dropped pin's row)."""
    claimed = _client_pins(repo) | set(README_PINS)
    return {d: where for d, where in readme_digests(repo).items() if d not in claimed}


@cache
def pinned_node_rev(repo: Path) -> str:
    """The cardano-node commit the repository pins (the ``vendor/cardano-node`` gitlink)."""
    return _git(repo, "rev-parse", "HEAD:vendor/cardano-node").strip()


@cache
def pinned_node_version(repo: Path) -> str:
    """The pinned cardano-node's version: ``version:`` of its cabal file at the gitlink."""
    rev = pinned_node_rev(repo)
    text = _git(repo / "vendor/cardano-node", "show", f"{rev}:{NODE_CABAL}")
    match = re.search(r"^version:\s*(\S+)\s*$", text, re.M)
    if match is None:
        raise ValueError(f"no version line in vendor/cardano-node/{NODE_CABAL}")
    return match.group(1)


def pins(repo: Path) -> Pins:
    """The repository's :class:`Pins`."""
    return Pins(pinned_image_ids(repo), pinned_node_rev(repo), pinned_node_version(repo))


def _walk(data: object, path: str = "") -> Iterator[tuple[str, str, object]]:
    """``(dotted path, last key, value)`` for every value in ``data``."""
    if isinstance(data, Mapping):
        for key, value in data.items():
            where = f"{path}.{key}" if path else str(key)
            yield where, str(key), value
            yield from _walk(value, where)
    elif isinstance(data, list):
        for i, value in enumerate(data):
            yield from _walk(value, f"{path}[{i}]")


def image_digests(data: object) -> Iterator[tuple[str, str]]:
    """``(dotted key, digest)`` for every image digest a record names."""
    for where, key, value in _walk(data):
        if isinstance(value, str) and _DIGEST.match(value) and _IMAGE_KEY.search(key):
            yield where, value


def version_fields(data: object) -> Iterator[tuple[str, str]]:
    """``(dotted key, text)`` for every version field a record has."""
    for where, key, value in _walk(data):
        if isinstance(value, str) and _VERSION_KEY.match(key):
            yield where, value


def _strings(data: object) -> Iterator[str]:
    if isinstance(data, Mapping):
        for key, value in data.items():
            yield str(key)
            yield from _strings(value)
    elif isinstance(data, list):
        for value in data:
            yield from _strings(value)
    elif isinstance(data, str):
        yield data


def named_files(record: Record) -> set[str]:
    """The repo paths a record names relative to its own directory."""
    base = PurePosixPath(record.path).parent
    out = set()
    for s in _strings(record.data):
        if s and "\n" not in s and not s.startswith(("/", "./")):
            if ".." not in PurePosixPath(s).parts:
                out.add(str(base / s))
    return out


def provenance_records(repo: Path) -> dict[str, Record]:
    """Every provenance record of the evidence, by path."""
    records: dict[str, Record] = {}
    for f in evidence_files(repo):
        if f.endswith("meta.json"):
            records[f] = Record(f, json.loads((repo / f).read_text()))
        elif f.endswith(".json"):
            data = json.loads((repo / f).read_text())
            if isinstance(data, dict) and any(k in data for k in _RECORD_KEYS):
                records[f] = Record(f, {k: data[k] for k in _RECORD_KEYS if k in data})
    return records


def _check_vibe_source(record: Record, repo: Path) -> list[str]:
    commit = record.data.get("commit")
    blobs = record.data.get("git_blobs")
    problems = []
    if not (isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit)):
        problems.append("a vibe-node record names the 40-hex commit it was recorded from")
    if not (isinstance(blobs, Mapping) and blobs):
        return [*problems, "a vibe-node record lists git_blobs for every file it covers"]
    base = PurePosixPath(record.path).parent
    for name, blob in blobs.items():
        path = str(base / str(name))
        if not (repo / path).is_file():
            problems.append(f"git_blobs names {path}, which is not committed")
        elif _git(repo, "hash-object", "--no-filters", path).strip() != blob:
            problems.append(f"{path} is not the recorded blob {blob}")
    return problems


def check_record(record: Record, pinned: Pins, repo: Path | None = None) -> list[str]:
    """What keeps ``record`` from being tied to a pinned build (empty: tied).

    ``repo`` is needed only for a ``"producer": "vibe-node"`` record (its blobs).
    """
    if record.data.get("producer") == _VIBE:
        if record.path not in VIBE_SOURCE_RECORDS:
            return [
                "a vibe-node record must be listed in provenance.VIBE_SOURCE_RECORDS "
                "(its git blobs alone are the files' own hashes)"
            ]
        if repo is None:
            return ["a vibe-node record is checked against the repository"]
        return _check_vibe_source(record, repo)
    digests = list(image_digests(record.data))
    if digests:
        return [
            f"{key} = {digest} is not a pinned image"
            for key, digest in digests
            if digest not in pinned.images
        ]
    versions = list(version_fields(record.data))
    if not versions:
        return [
            "names no image digest and no version field with the pinned cardano-node "
            f"{pinned.node_version} (git rev {pinned.node_rev})"
        ]
    problems = []
    for key, text in versions:
        match = next((m for form in _VERSION_FORMS if (m := form.fullmatch(text))), None)
        if match is None:
            problems.append(
                f"{key} = {text!r} is neither cardano-node --version nor 'V (git rev R)'"
            )
        elif match.groups() != (pinned.node_version, pinned.node_rev):
            problems.append(
                f"{key} names cardano-node {match.group(1)} at {match.group(2)}, "
                f"not the pinned {pinned.node_version} at {pinned.node_rev}"
            )
    return problems


def _stem(name: str) -> str:
    for suffix in (".jsonl.gz", ".json.gz", ".cbor.gz", ".jsonl", ".json", ".cbor", ".gz"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return PurePosixPath(name).stem


def uncovered(repo: Path, records: Mapping[str, Record]) -> list[str]:
    """Evidence files no provenance record covers (itself, its stem's meta, or by name)."""
    named: set[str] = set()
    for path, record in records.items():
        if path.endswith("meta.json"):
            named |= named_files(record)
    out = []
    for f in evidence_files(repo):
        path = PurePosixPath(f)
        if f in records or str(path.parent / f"{_stem(path.name)}.meta.json") in records:
            continue
        if f not in named:
            out.append(f)
    return out


def coverage_groups(repo: Path, records: Mapping[str, Record]) -> dict[str, list[str]]:
    """Evidence files grouped for the gate's per-group test.

    Below the nearest directory that holds a ``*meta.json``, a file directly in
    it is its own group and a subdirectory is one group (one capture's
    subtree); a file with no record directory above it is grouped with its
    own directory.
    """
    record_dirs = {str(PurePosixPath(p).parent) for p in records if p.endswith("meta.json")}
    groups: dict[str, list[str]] = {}
    for f in evidence_files(repo):
        path = PurePosixPath(f)
        anchor = path.parent
        while len(anchor.parts) > 2 and str(anchor) not in record_dirs:
            anchor = anchor.parent
        if str(anchor) not in record_dirs:
            group = str(path.parent)
        else:
            group = str(anchor / path.relative_to(anchor).parts[0])
        groups.setdefault(group, []).append(f)
    return groups
