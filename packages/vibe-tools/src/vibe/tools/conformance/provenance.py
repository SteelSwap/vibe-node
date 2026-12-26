"""Frozen Haskell evidence must name a pinned Haskell build (m7.0.15, EVID-4).

CI runs no Docker and no Haskell, so everything it checks against Haskell was
frozen into the repository first: oracle answers, recorded node sessions,
storage-model traces. Such a file is only evidence if it says which Haskell
produced it. The Haskell projects get this for free (a golden file sits next
to the code that wrote it, at the same commit); here the producer is an image
or a release binary, so the tie is recorded next to the data and checked.

Evidence
    Every tracked file under a ``vectors/`` directory of ``tests/conformance/``
    (``tests/conformance/vectors/``, ``differential/*/vectors/``,
    ``network_oracle/vectors/``, ...), and every
    ``*.oracle.*`` file under ``tests/`` or ``packages/*/tests/``, except the
    inputs in :data:`INPUTS` (upstream files the node reads, not Haskell
    output).

Provenance record
    A ``*meta.json`` file, or the ``meta``/``oracle`` object (or top-level
    ``image_id``) a JSON evidence file carries itself. A file is covered by its
    own record, by ``<stem>.meta.json`` beside it, or by a record in its
    directory or a parent directory below the evidence root.

Tied to a pinned Haskell build
    Every image digest the record names (``image_id``, ``*_image_id``,
    ``manifest_digest``/``config_digest``, ``<arch>_manifest``/``<arch>_config``)
    is a pin, and it names at least one. A record that names no image must
    carry the release binary's ``--version`` text with the pinned rev
    (``git rev <vendor/cardano-node gitlink>``): a live cardano-node 11.2.4
    answered. The pins are every ``PINNED_IMAGES`` tuple in
    ``vibe.tools.oracle`` (read from the source, so a broken import cannot
    hide one) and the image IDs the build recipes record in
    ``infra/**/README.md``. A run's results README (``infra/**/results/``)
    is not a build recipe and also records vibe-node's own images, and a
    base image row (``| Base ...``) names no Haskell build: neither is a pin.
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
    "Record",
    "check_record",
    "evidence_files",
    "image_digests",
    "pinned_image_ids",
    "pinned_node_rev",
    "provenance_records",
    "uncovered",
]

ORACLE_PACKAGE = "packages/vibe-tools/src/vibe/tools/oracle"
_VECTORS = re.compile(r"^tests/conformance/(.+/)?vectors/")
_ORACLE_FILE = re.compile(r"^(tests|packages/[^/]+/tests)/.*\.oracle\.")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_IMAGE_KEY = re.compile(r"(^|_)image_id$|^(manifest|config)_digest$|^[a-z0-9]+_(manifest|config)$")
_RECORD_KEYS = ("meta", "oracle", "image_id")

INPUTS: Mapping[str, str] = {
    "tests/conformance/vectors/node/configs/": (
        "the published preprod configuration and genesis files: input the node reads, "
        "not Haskell output"
    ),
}
"""Path prefixes under the evidence roots that hold inputs, with the reason."""


@dataclass(frozen=True, slots=True)
class Record:
    """One provenance record: the path it lives in and its JSON object."""

    path: str
    data: Mapping[str, object]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout


@cache
def tracked_files(repo: Path) -> tuple[str, ...]:
    """Tracked files under ``tests/`` and ``packages/`` (repo-relative, POSIX)."""
    return tuple(_git(repo, "ls-files", "-z", "tests", "packages").split("\0")[:-1])


def evidence_files(repo: Path) -> list[str]:
    """Every tracked frozen-evidence file, inputs excluded."""
    return [
        f
        for f in tracked_files(repo)
        if (_VECTORS.match(f) or _ORACLE_FILE.match(f)) and not f.startswith(tuple(INPUTS))
    ]


@cache
def pinned_image_ids(repo: Path) -> frozenset[str]:
    """Every pinned image ID: ``PINNED_IMAGES`` in the oracle clients, digests in infra READMEs."""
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
    for readme in sorted((repo / "infra").rglob("README.md")):
        if "results" in readme.relative_to(repo).parts:
            continue  # a run's results, not a build recipe (it lists vibe's images too)
        for line in readme.read_text().splitlines():
            if not line.lstrip().startswith("| Base"):  # a base image is no Haskell build
                pins.update(re.findall(r"sha256:[0-9a-f]{64}", line))
    return frozenset(pins)


@cache
def pinned_node_rev(repo: Path) -> str:
    """The cardano-node commit the repository pins (the ``vendor/cardano-node`` gitlink)."""
    return _git(repo, "rev-parse", "HEAD:vendor/cardano-node").strip()


def image_digests(data: object, path: str = "") -> Iterator[tuple[str, str]]:
    """``(dotted key, digest)`` for every image digest a record names."""
    if isinstance(data, Mapping):
        for key, value in data.items():
            where = f"{path}.{key}" if path else str(key)
            if isinstance(value, str) and _DIGEST.match(value) and _IMAGE_KEY.search(str(key)):
                yield where, value
            yield from image_digests(value, where)
    elif isinstance(data, list):
        for i, value in enumerate(data):
            yield from image_digests(value, f"{path}[{i}]")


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


def check_record(record: Record, pins: frozenset[str], node_rev: str) -> list[str]:
    """What keeps ``record`` from being tied to a pinned Haskell build (empty: tied)."""
    digests = list(image_digests(record.data))
    if not digests:
        if f"git rev {node_rev}" in json.dumps(record.data):
            return []
        return [
            "names no image digest and no cardano-node --version with the pinned rev "
            f"(git rev {node_rev})"
        ]
    return [
        f"{key} = {digest} is not a pinned image" for key, digest in digests if digest not in pins
    ]


def _stem(name: str) -> str:
    for suffix in (".jsonl.gz", ".json.gz", ".cbor.gz", ".jsonl", ".json", ".cbor", ".gz"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return PurePosixPath(name).stem


def uncovered(repo: Path, records: Mapping[str, Record]) -> list[str]:
    """Evidence files no provenance record covers."""
    record_dirs = {str(PurePosixPath(p).parent) for p in records if p.endswith("meta.json")}
    out = []
    for f in evidence_files(repo):
        path = PurePosixPath(f)
        if f in records or str(path.parent / f"{_stem(path.name)}.meta.json") in records:
            continue
        parent = path.parent
        while len(parent.parts) > 2 and str(parent) not in record_dirs:
            parent = parent.parent
        if str(parent) not in record_dirs:
            out.append(f)
    return out
