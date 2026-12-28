"""Forbidden-import guard for the rebuilt wire path (rework plan, module 1.1 cleanup).

The rework replaces the cbor2/cbor2pure/pycardano decode path with the strict
cardano-ledger-binary port in ``vibe.cardano.binary`` (SER-5), and the
scattered PyNaCl/cryptography/pycardano crypto paths with ports of
cardano-crypto-class. Once a module has been rebuilt, it must not drift back:
any import of those libraries, at module level or lazily inside a function,
fails this guard.

``ALLOWED`` is the one exception list: Ed25519 is libsodium through PyNaCl
(tech decision B4, checked by ``tests/crypto/test_ed25519_differential.py``),
so ``nacl`` is allowed in ``crypto/dsign.py`` and nowhere else. Every other
module signs and verifies through ``dsign``. ``cryptography`` (OpenSSL
Ed25519, whose verdicts differ from libsodium's) stays forbidden everywhere.
Likewise the cborg token layer ``binary/reader.py`` parses heads with
``cbor2.CBORTokenReader`` from the cbor2 6.x fork (tech decision B1, m7.1.1c),
and the encoder ``binary/encoder.py`` writes tokens with ``cbor2.CBOREncoder``
from the same fork (tech decision B2, m7.1.3), so ``cbor2`` is allowed in those
two files and nowhere else: every other module decodes and encodes through
``vibe.cardano.binary``, never through cbor2's value codec.

Repo-wide, cbor2 is the cbor2 6.x fork and nothing else (m7.1.1c):
``cbor2pure`` (the pure-Python decoder of the 5.x fork) and other CBOR
libraries may not be imported by any vibe-node file, and the ``cbor2`` the
environment installs must be the pinned fork, not upstream cbor2 from PyPI.
The legacy modules reach it through ``vibe.cardano.serialization.legacy_cbor``.

``GUARDED`` lists the rebuilt modules. Each later module that rebuilds a file
adds it here in its own PR (for example ``crypto/kes.py`` when module 1.2 lands).

The guard lives with the package it guards (repo-root ``tests/`` only takes
the prefixes the m7.0.3 layout guard allows).
"""

from __future__ import annotations

import ast
import importlib.metadata
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

pytestmark = [pytest.mark.serialization, pytest.mark.unit]

ROOT = Path(__file__).resolve().parents[4]
VC = ROOT / "packages/vibe-cardano/src/vibe/cardano"

FORBIDDEN = ("cbor2", "cbor2pure", "pycardano", "nacl", "cryptography")

# Files or packages (every .py below them) that must stay free of FORBIDDEN.
GUARDED = (
    "binary",
    "ledger/core/credential.py",
    "ledger/core/address.py",
    "ledger/core/tx_in.py",
    "ledger/core/keys.py",
    "ledger/core/plutus/data.py",
    "ledger/core/state",  # m7.1.9: StakePoolParams, the pool certificate's payload
    "ledger/core/state_codec.py",  # m7.1.9: the certificate decoder's pool-params leaf
    "ledger/eras/allegra",
    "ledger/eras/alonzo",
    "ledger/eras/babbage/tx.py",  # m7.1.15a
    "ledger/eras/block.py",
    "ledger/eras/conway",
    "ledger/eras/mary/tx.py",  # m7.1.15a
    "ledger/eras/shelley/block_body.py",
    "ledger/eras/shelley/tx.py",  # m7.1.15a
    "protocol",
    "serialization/ns.py",
    "serialization/cardano_block.py",
    "serialization/gentx.py",
    "crypto/dsign.py",
    "crypto/kes.py",
    "crypto/kes_serialization.py",
    "crypto/ocert.py",
    "crypto/vrf.py",
    "crypto/text_envelope.py",
)

# Per-file exceptions to FORBIDDEN (path relative to vibe/cardano -> roots).
ALLOWED: dict[str, frozenset[str]] = {
    "crypto/dsign.py": frozenset({"nacl"}),
    "binary/reader.py": frozenset({"cbor2"}),
    "binary/encoder.py": frozenset({"cbor2"}),
}


def _guarded_files() -> list[Path]:
    files: list[Path] = []
    for rel in GUARDED:
        p = VC / rel
        assert p.exists(), f"guarded path {rel} does not exist: update GUARDED"
        files.extend(sorted(p.rglob("*.py")) if p.is_dir() else [p])
    return files


def _imported_roots(tree: ast.AST) -> list[tuple[int, str]]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(node.lineno, a.name.split(".")[0]) for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.append((node.lineno, node.module.split(".")[0]))
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute | ast.Name)
            and getattr(node.func, "attr", getattr(node.func, "id", None))
            in ("import_module", "__import__")
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            found.append((node.lineno, node.args[0].value.split(".")[0]))
    return found


def test_rebuilt_modules_do_not_import_legacy_libraries() -> None:
    violations = []
    for path in _guarded_files():
        tree = ast.parse(path.read_text(), filename=str(path))
        allowed = ALLOWED.get(path.relative_to(VC).as_posix(), frozenset())
        for line, root in _imported_roots(tree):
            if root in FORBIDDEN and root not in allowed:
                violations.append(f"{path.relative_to(ROOT)}:{line} imports {root}")
    assert not violations, "\n".join(violations)


def test_allowed_exceptions_are_guarded_and_never_cryptography() -> None:
    guarded = {p.relative_to(VC).as_posix() for p in _guarded_files()}
    for rel, roots in ALLOWED.items():
        assert rel in guarded, f"{rel} is in ALLOWED but not guarded"
        assert roots <= set(FORBIDDEN)
        assert "cryptography" not in roots


# Repo-wide: CBOR libraries other than the cbor2 6.x fork. ``cbor2pure`` is the
# pure-Python decoder of the 5.x fork (removed in m7.1.1c); ``cbor`` and
# ``flynn`` are other PyPI CBOR packages.
FORBIDDEN_CBOR = ("cbor2pure", "cbor", "flynn")
# Every vibe-node Python tree (vendor/ and virtualenvs are not ours).
REPO_TREES = ("packages", "tests", "scripts", "benchmarks", "infra", "src", "docs")
# The files allowed to import cbor2pure. The recorder records main's pre-1.1c
# behaviour (cbor2pure patched by pycardano) for the legacy_cbor parity golden; the
# m7.1.12b decode benchmark times ``cbor2pure.loads`` as the 1.14 speed gate's
# baseline, behind its ``--cbor2pure`` flag only. Both run in an environment that has
# cbor2pure 5.8.0, never in this one.
BASELINE_RECORDERS = {
    "packages/vibe-cardano/tests/serialization/golden/record_legacy_cbor_baseline.py": {
        "cbor2pure"
    },
    "benchmarks/block_decode/conway_block_decode.py": {"cbor2pure"},
}
CBOR2_FORK = "github.com/theeldermillenial/cbor2"
CBOR2_FORK_VERSION = "6.3.0.post1"


def _repo_python_files() -> list[Path]:
    files = [ROOT / "conftest.py"]
    for tree in REPO_TREES:
        files.extend(
            p
            for p in sorted((ROOT / tree).rglob("*.py"))
            if not {".venv", "build", "site", "node_modules"} & set(p.parts)
        )
    return files


def test_no_other_cbor_library_anywhere() -> None:
    violations = []
    for path in _repo_python_files():
        tree = ast.parse(path.read_text(), filename=str(path))
        rel = path.relative_to(ROOT).as_posix()
        for line, root in _imported_roots(tree):
            if root in FORBIDDEN_CBOR and root not in BASELINE_RECORDERS.get(rel, set()):
                violations.append(f"{rel}:{line} imports {root}")
    assert not violations, "\n".join(violations)


def test_baseline_recorders_exist() -> None:
    for rel in BASELINE_RECORDERS:
        assert (ROOT / rel).is_file(), f"{rel} is exempt but missing"


def test_cbor2_is_pinned_to_the_fork() -> None:
    """The pyprojects pin cbor2 to the fork and uv.lock resolves one cbor2 from it."""
    root = tomllib.loads((ROOT / "pyproject.toml").read_text())
    source = root["tool"]["uv"]["sources"]["cbor2"]
    if "index" in source:  # the released wheels: an explicit flat index
        index = {i["name"]: i for i in root["tool"]["uv"]["index"]}[source["index"]]
        assert CBOR2_FORK in index["url"] and index.get("explicit") is True
    else:  # temporary: a pinned commit of the fork
        assert CBOR2_FORK in source["git"] and len(source["rev"]) == 40
    for pkg in ("vibe-cardano", "vibe-core"):
        deps = tomllib.loads((ROOT / "packages" / pkg / "pyproject.toml").read_text())
        assert f"cbor2=={CBOR2_FORK_VERSION}" in deps["project"]["dependencies"], pkg

    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    names = [p["name"] for p in lock["package"]]
    assert "cbor2pure" not in names
    (cbor2,) = [p for p in lock["package"] if p["name"] == "cbor2"]
    assert cbor2["version"] == CBOR2_FORK_VERSION
    src = cbor2["source"]
    assert CBOR2_FORK in src.get("git", src.get("url", src.get("registry", ""))), src


def test_installed_cbor2_is_the_fork() -> None:
    """The cbor2 this environment imports is the fork, not upstream from PyPI."""
    import cbor2

    dist = importlib.metadata.distribution("cbor2")
    assert dist.version == CBOR2_FORK_VERSION
    # Fork-only API (theeldermillenial/cbor2#1).
    assert hasattr(cbor2, "CBORTokenReader") and hasattr(cbor2, "CBORPreEncoded")
    direct_url = dist.read_text("direct_url.json")
    if direct_url is not None:  # a git or local build records where it came from
        assert CBOR2_FORK in json.loads(direct_url)["url"]


# Retired vibe modules: the interim duplicates of ``vibe.cardano.binary`` that a
# later module deleted. No vibe-node file may import them again, by any spelling
# (``import m``, ``from m import x``, ``from parent import leaf``, relative), and
# the files themselves must stay gone. ``ledger/core/_cbor.py`` was S4a's interim
# cborg reader and byte encoders (m7.4.1); its codecs now read and write through
# ``vibe.cardano.binary`` (VNODE-625). ``ledger/core/_encoder.py`` was S4a's interim
# versioned encoder ``Enc``; every ledger-state, query and rule-failure encoder now
# writes through ``binary/encoder.py`` (m7.4.1b, VNODE-625). No file is allowed to
# keep it: the mempool and tx-differential paths held for #287 never used it.
# ``ledger/alonzo_types.py`` held
# ``compute_script_integrity_hash``, which re-encoded the redeemers and datums; the
# script integrity hash is taken over their original bytes by
# ``ledger/eras/alonzo/script_integrity.py`` (m7.1.10a, SER-11), and the module went
# with the flat legacy validators (m7.4.21).
RETIRED_MODULES = (
    "vibe.cardano.ledger.core._cbor",
    "vibe.cardano.ledger.core._encoder",
    "vibe.cardano.ledger.alonzo_types",
)


def _package_of(path: Path) -> str | None:
    """The dotted package a file under a ``src/`` tree belongs to (for relative imports)."""
    parts = path.relative_to(ROOT).parts
    if "src" not in parts:
        return None
    return ".".join(parts[parts.index("src") + 1 : -1])


def _imported_modules(tree: ast.AST, package: str | None) -> list[tuple[int, str]]:
    """Every module an import names, ``from P import N`` also as ``P.N``.

    Relative imports are resolved against ``package`` (the importing file's package).
    """
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(node.lineno, a.name) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                if package is None:
                    continue
                pkg = package.split(".")
                pkg = pkg[: len(pkg) - (node.level - 1)]
                base = ".".join([*pkg, base] if base else pkg)
            found.append((node.lineno, base))
            found += [(node.lineno, f"{base}.{a.name}") for a in node.names]
    return found


def test_retired_modules_are_gone_and_not_imported() -> None:
    violations = []
    for mod in RETIRED_MODULES:
        rel = Path(*mod.split(".")[2:]).with_suffix(".py")
        if (VC / rel).exists():
            violations.append(f"{(VC / rel).relative_to(ROOT)} exists")
    for path in _repo_python_files():
        tree = ast.parse(path.read_text(), filename=str(path))
        rel = path.relative_to(ROOT).as_posix()
        for line, name in _imported_modules(tree, _package_of(path)):
            if any(name == m or name.startswith(m + ".") for m in RETIRED_MODULES):
                violations.append(f"{rel}:{line} imports {name}")
    assert not violations, "\n".join(violations)


# Retired names: names whose module still exists but that no vibe-node file may import
# or reach as a module attribute again. The ``crypto/ocert.py`` names are the spec-shaped OCERT check that 3.9b deleted (m7.3.9b): a header's
# OCERT checks are ``doValidateKESSignature``'s, in consensus/protocol/praos.py
# (3.9a); ``slot_to_kes_period`` duplicated ``kesPeriod`` (protocol/praos/header.py).
#
# ``LEGACY_SERIALIZATION_DELETED`` (m7.1.14a) are the parts of the legacy serialization
# modules that no src path reached, deleted with their tests: the bytes-level
# ``decode_block_body`` and ``decode_block_transactions`` (the live body decode is
# ``decode_block_body_from_array``) and ``legacy_cbor``'s unused re-exports. They
# must stay gone (``test_deleted_legacy_names_are_gone``). What replaces them is
# Haskell's original-bytes discipline: ``Cardano.Ledger.Core.txIdTxBody``
# (Core.hs:674-675) and ``Cardano.Protocol.Praos.BlockHeader.headerHash``
# (BlockHeader.hs:169-172) hash through ``hashAnnotated``, over
# ``MemoBytes.Internal.originalBytes`` (Internal.hs:200), never a re-encoding.
LEGACY_SERIALIZATION_DELETED = (
    "vibe.cardano.serialization.transaction.decode_block_body",
    "vibe.cardano.serialization.transaction.decode_block_transactions",
    "vibe.cardano.serialization.legacy_cbor.CBORDecodeError",
    "vibe.cardano.serialization.legacy_cbor.CBOREncodeError",
    "vibe.cardano.serialization.legacy_cbor.CBORPreEncoded",
    "vibe.cardano.serialization.legacy_cbor.CBORSimpleValue",
    "vibe.cardano.serialization.legacy_cbor.undefined",
)
RETIRED_NAMES = (
    "vibe.cardano.crypto.ocert.validate_ocert",
    "vibe.cardano.crypto.ocert.OCertFailure",
    "vibe.cardano.crypto.ocert.OCertError",
    "vibe.cardano.crypto.ocert.slot_to_kes_period",
    *LEGACY_SERIALIZATION_DELETED,
)


def _module_bindings(tree: ast.AST, package: str | None) -> dict[str, str]:
    """Local names an import binds to a vibe module (``from P import m [as a]``, ``import m as a``)."""
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    bound[a.asname] = a.name
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                if package is None:
                    continue
                pkg = package.split(".")
                pkg = pkg[: len(pkg) - (node.level - 1)]
                base = ".".join([*pkg, base] if base else pkg)
            for a in node.names:
                bound[a.asname or a.name] = f"{base}.{a.name}"
    return bound


def _attribute_uses(tree: ast.AST, package: str | None) -> list[tuple[int, str]]:
    """Every ``a.b.c`` attribute chain, its head resolved through the file's import bindings."""
    bound = _module_bindings(tree, package)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        parts, cur = [node.attr], node.value
        while isinstance(cur, ast.Attribute):
            parts.append(cur.attr)
            cur = cur.value
        if isinstance(cur, ast.Name):
            head = bound.get(cur.id, cur.id)
            found.append((node.lineno, ".".join([head, *reversed(parts)])))
    return found


def _retired_name_violations(tree: ast.AST, package: str | None, rel: str) -> list[str]:
    violations = [
        f"{rel}:{line} imports {name}"
        for line, name in _imported_modules(tree, package)
        if name in RETIRED_NAMES
    ]
    violations += [
        f"{rel}:{line} uses {name}"
        for line, name in _attribute_uses(tree, package)
        if name in RETIRED_NAMES
    ]
    return violations


def test_retired_names_are_not_imported() -> None:
    violations = []
    for path in _repo_python_files():
        tree = ast.parse(path.read_text(), filename=str(path))
        rel = path.relative_to(ROOT).as_posix()
        violations += _retired_name_violations(tree, _package_of(path), rel)
    assert not violations, "\n".join(violations)


def test_deleted_legacy_names_are_gone() -> None:
    import importlib

    for dotted in LEGACY_SERIALIZATION_DELETED:
        mod, name = dotted.rsplit(".", 1)
        assert not hasattr(importlib.import_module(mod), name), f"{dotted} is back"


def test_retired_name_guard_catches_attribute_use() -> None:
    lc = "vibe.cardano.serialization.legacy_cbor"
    for package, src in (
        (
            "vibe.cardano.node",
            "from vibe.cardano.serialization import legacy_cbor\nlegacy_cbor.undefined\n",
        ),
        (
            "vibe.cardano.node",
            "from vibe.cardano.serialization import legacy_cbor as lc\nlc.CBORSimpleValue\n",
        ),
        (
            "vibe.cardano.node",
            "import vibe.cardano.serialization.legacy_cbor\nvibe.cardano.serialization.legacy_cbor.CBORPreEncoded\n",
        ),
        ("vibe.cardano.serialization", "from . import legacy_cbor\nlegacy_cbor.CBORDecodeError\n"),
        (
            "vibe.cardano.serialization",
            "def f():\n    from . import transaction\n    transaction.decode_block_body(b'')\n",
        ),
        (
            "vibe.cardano.node",
            "from vibe.cardano.serialization.transaction import decode_block_transactions\n",
        ),
    ):
        assert _retired_name_violations(ast.parse(src), package, "x.py"), src
    # A live name through the same spellings is not a violation.
    ok = "from vibe.cardano.serialization import legacy_cbor\nlegacy_cbor.loads(b'')\n"
    assert not _retired_name_violations(ast.parse(ok), "vibe.cardano.node", "x.py")
    assert f"{lc}.undefined" in RETIRED_NAMES


def test_retired_name_guard_resolves_relative_imports() -> None:
    src = "from .ocert import validate_ocert\n"
    names = {n for _, n in _imported_modules(ast.parse(src), "vibe.cardano.crypto")}
    assert RETIRED_NAMES[0] in names
    src = "from .alonzo_types import compute_script_integrity_hash\n"
    names = {n for _, n in _imported_modules(ast.parse(src), "vibe.cardano.ledger")}
    assert "vibe.cardano.ledger.alonzo_types" in RETIRED_MODULES
    assert "vibe.cardano.ledger.alonzo_types" in names


def test_retired_module_guard_resolves_every_spelling() -> None:
    core, plutus = "vibe.cardano.ledger.core", "vibe.cardano.ledger.core.plutus"
    for package, src in (
        (core, "import vibe.cardano.ledger.core._cbor\n"),
        (core, "from vibe.cardano.ledger.core._cbor import Reader\n"),
        (core, "from vibe.cardano.ledger.core import _cbor\n"),
        (core, "from . import _cbor\n"),
        (core, "from ._cbor import enc_uint\n"),
        (plutus, "def f():\n    from .._cbor import enc_uint\n"),
        (plutus, "def f():\n    from .. import _cbor\n"),
    ):
        names = {n for _, n in _imported_modules(ast.parse(src), package)}
        assert RETIRED_MODULES[0] in names, src
    names = {n for _, n in _imported_modules(ast.parse("from . import _cbor\n"), plutus)}
    assert RETIRED_MODULES[0] not in names


def test_retired_encoder_guard_resolves_every_spelling() -> None:
    """``ledger/core/_encoder.py`` (``Enc``) is refused in every spelling, lazy or not (m7.4.1b)."""
    enc = "vibe.cardano.ledger.core._encoder"
    assert enc in RETIRED_MODULES
    core, state = "vibe.cardano.ledger.core", "vibe.cardano.ledger.core.state"
    for package, src in (
        (core, "import vibe.cardano.ledger.core._encoder\n"),
        (core, "from vibe.cardano.ledger.core._encoder import Enc\n"),
        (core, "from vibe.cardano.ledger.core import _encoder\n"),
        (core, "from . import _encoder\n"),
        (core, "from ._encoder import LENGTH_THRESHOLD\n"),
        (state, "def f():\n    from .._encoder import Enc\n"),
        (None, "def f():\n    from vibe.cardano.ledger.core._encoder import Enc\n"),
    ):
        names = {n for _, n in _imported_modules(ast.parse(src), package)}
        assert enc in names, src


def test_guard_detects_lazy_imports() -> None:
    src = "def f():\n    import cbor2pure\n    from nacl.signing import VerifyKey\n"
    roots = {r for _, r in _imported_roots(ast.parse(src))}
    assert {"cbor2pure", "nacl"} <= roots


# The legacy serialization (``serialization.block``, ``serialization.transaction``,
# ``serialization.legacy_cbor``; M7.1.14 deletes them) may not be reached from the
# rebuilt codecs listed here, neither by their own imports nor through what those
# import (m7.1.13a: the GenTx codecs).
LEGACY_SERIALIZATION_MODULES = tuple(
    f"vibe.cardano.serialization.{m}" for m in ("block", "transaction", "legacy_cbor")
)
LEGACY_FREE = ("vibe.cardano.serialization.gentx",)


def test_rebuilt_codecs_do_not_reach_the_legacy_serialization() -> None:
    for mod in LEGACY_FREE:
        path = VC / Path(*mod.split(".")[2:]).with_suffix(".py")
        tree = ast.parse(path.read_text(), filename=str(path))
        direct = [
            (line, name)
            for line, name in _imported_modules(tree, _package_of(path))
            if any(name == m or name.startswith(m + ".") for m in LEGACY_SERIALIZATION_MODULES)
        ]
        assert not direct, f"{mod} imports {direct}"
        code = (
            f"import sys, {mod}\n"
            f"print(sorted(m for m in sys.modules if m in {list(LEGACY_SERIALIZATION_MODULES)!r}))"
        )
        out = subprocess.run(
            [sys.executable, "-W", "ignore", "-c", code],
            capture_output=True,
            text=True,
            check=True,
        )
        assert out.stdout.strip() == "[]", f"{mod} reaches {out.stdout.strip()}"


def test_the_legacy_serialization_guard_sees_a_transitive_import() -> None:
    code = (
        "import sys, vibe.cardano.serialization.block\n"
        f"print(sorted(m for m in sys.modules if m in {list(LEGACY_SERIALIZATION_MODULES)!r}))"
    )
    out = subprocess.run(
        [sys.executable, "-W", "ignore", "-c", code], capture_output=True, text=True, check=True
    )
    assert "vibe.cardano.serialization.block" in out.stdout


# The legacy serialization ratchet (m7.1.14a). ``serialization/block.py``,
# ``serialization/transaction.py`` and ``serialization/legacy_cbor.py`` are the
# pre-rework decoders and value codec; their live paths re-encode decoded values to
# hash them, where Haskell hashes the original bytes (``MemoBytes`` ``originalBytes``
# and ``getMemoSafeHash``, MemoBytes/Internal.hs:200, 308-309; ``decodeDiskHfcBlock``,
# ouroboros-consensus-cardano Cardano/Node.hs:181). Each owner's cutover moves its
# file off them (M7.7.12 and M7.7.8 peer_manager.py, M7.6.9 chaindb.py, replay.py and
# mithril.py, M7.3.14b run.py, M7.4.27 ledger/byron.py, M7.4.26 the codec users), and
# M7.1.14 then deletes the modules. Until then the set of files that reach them, by
# import in any spelling or by a dotted-path string (``monkeypatch.setattr``), and
# the modules each file reaches, may only shrink: a new importer fails
# ``test_legacy_serialization_importers_only_shrink``, and a file that stopped
# importing must leave this table (``..._table_has_no_stale_entries``), so the
# allowance cannot grow back. Frozen on the wave I base (60 files, 78 file-module
# pairs, this guard excluded), plus the files merges of origin/main brought in: one
# in wave K, and three tests in wave O's catch-up (main's #277: M7.8.15a's
# test_praos_block_forging.py and test_forge_loop_hotkey.py, M7.7.7d's
# test_chain_follower_net_m1.py), less forge/block.py, which M7.8.8a moved off.
LEGACY_SERIALIZATION = ("block", "transaction", "legacy_cbor")
_LEGACY_PREFIX = "vibe.cardano.serialization."
LEGACY_SERIALIZATION_IMPORTERS: dict[str, frozenset[str]] = {
    "benchmarks/data_structures/bench_real_workload.py": frozenset({"legacy_cbor"}),
    "benchmarks/data_structures/bench_serialization.py": frozenset({"legacy_cbor"}),
    "benchmarks/value_types/component_baseline.py": frozenset({"legacy_cbor"}),
    "benchmarks/value_types/disk_maps.py": frozenset({"legacy_cbor"}),
    "benchmarks/value_types/hot_types.py": frozenset({"legacy_cbor"}),
    "benchmarks/value_types/small_maps.py": frozenset({"legacy_cbor"}),
    "benchmarks/value_types/value_types.py": frozenset({"legacy_cbor"}),
    "infra/preview-sync/diagnostics/diagnose_praos_divergence.py": frozenset({"block"}),
    "infra/preview-sync/diagnostics/simulate_praos.py": frozenset({"block"}),
    "packages/vibe-cardano/src/vibe/cardano/consensus/shelley/select_view_bridge.py": frozenset(
        {"block", "legacy_cbor"}
    ),
    "packages/vibe-cardano/src/vibe/cardano/ledger/byron.py": frozenset({"legacy_cbor"}),
    "packages/vibe-cardano/src/vibe/cardano/network/blockfetch/codec.py": frozenset(
        {"legacy_cbor"}
    ),
    "packages/vibe-cardano/src/vibe/cardano/network/blockfetch_protocol.py": frozenset(
        {"legacy_cbor"}
    ),
    "packages/vibe-cardano/src/vibe/cardano/network/chainsync.py": frozenset({"legacy_cbor"}),
    "packages/vibe-cardano/src/vibe/cardano/network/handshake/codec.py": frozenset(
        {"legacy_cbor"}
    ),
    "packages/vibe-cardano/src/vibe/cardano/network/handshake_protocol.py": frozenset(
        {"legacy_cbor"}
    ),
    "packages/vibe-cardano/src/vibe/cardano/network/local_chainsync.py": frozenset(
        {"legacy_cbor"}
    ),
    "packages/vibe-cardano/src/vibe/cardano/node/forge_loop.py": frozenset({"legacy_cbor"}),
    "packages/vibe-cardano/src/vibe/cardano/node/peer_manager.py": frozenset(
        {"block", "legacy_cbor", "transaction"}
    ),
    "packages/vibe-cardano/src/vibe/cardano/node/run.py": frozenset({"block", "legacy_cbor"}),
    "packages/vibe-cardano/src/vibe/cardano/serialization/block.py": frozenset(
        {"legacy_cbor", "transaction"}
    ),
    "packages/vibe-cardano/src/vibe/cardano/serialization/transaction.py": frozenset(
        {"legacy_cbor"}
    ),
    "packages/vibe-cardano/src/vibe/cardano/storage/chaindb.py": frozenset(
        {"block", "legacy_cbor"}
    ),
    "packages/vibe-cardano/src/vibe/cardano/sync/mithril.py": frozenset({"block", "legacy_cbor"}),
    "packages/vibe-cardano/src/vibe/cardano/sync/replay.py": frozenset(
        {"legacy_cbor", "transaction"}
    ),
    "packages/vibe-cardano/src/vibe/cardano/testing/chain_blocks.py": frozenset({"legacy_cbor"}),
    "packages/vibe-cardano/tests/consensus/test_cardano_era_index.py": frozenset({"block"}),
    "packages/vibe-cardano/tests/consensus/test_praos_block_forging.py": frozenset(
        {"legacy_cbor"}
    ),
    "packages/vibe-cardano/tests/consensus/test_select_view_bridge.py": frozenset({"legacy_cbor"}),
    "packages/vibe-cardano/tests/network/test_network_parity.py": frozenset({"legacy_cbor"}),
    "packages/vibe-cardano/tests/node/test_chain_follower_net_m1.py": frozenset({"legacy_cbor"}),
    "packages/vibe-cardano/tests/node/test_forge_loop_block_context.py": frozenset(
        {"block", "legacy_cbor"}
    ),
    "packages/vibe-cardano/tests/node/test_forge_loop_hotkey.py": frozenset({"legacy_cbor"}),
    "packages/vibe-cardano/tests/node/test_node.py": frozenset({"legacy_cbor"}),
    "packages/vibe-cardano/tests/serialization/test_conway_header_decode.py": frozenset({"block"}),
    "packages/vibe-cardano/tests/serialization/test_legacy_cbor.py": frozenset({"legacy_cbor"}),
    "packages/vibe-cardano/tests/serialization/test_legacy_cbor_deep_encode.py": frozenset(
        {"legacy_cbor"}
    ),
    "packages/vibe-cardano/tests/serialization/test_legacy_cbor_set_tag.py": frozenset(
        {"legacy_cbor"}
    ),
    "packages/vibe-cardano/tests/storage/chaindb_sigkill_child.py": frozenset(
        {"block", "legacy_cbor"}
    ),
    "packages/vibe-cardano/tests/storage/test_chaindb_sigkill.py": frozenset(
        {"block", "legacy_cbor"}
    ),
    "packages/vibe-cardano/tests/storage/test_chaindb_volatile_cutover.py": frozenset(
        {"block", "legacy_cbor"}
    ),
    "packages/vibe-cardano/tests/sync/test_bootstrap_era_handling.py": frozenset({"block"}),
    "packages/vibe-cardano/tests/unit/test_serialization_parity.py": frozenset(
        {"block", "legacy_cbor", "transaction"}
    ),
    # Entered with the wave K merge of origin/main (wave J's M7.0.11a block
    # differential, built in parallel with the ratchet): its legacy-ChainDB adapter
    # hands the header as ``legacy_cbor.CBORTag(24, ...)``. Leaves with M7.6.9.
    "packages/vibe-tools/src/vibe/tools/conformance/blockdiff.py": frozenset({"legacy_cbor"}),
    "tests/benchmark/conftest.py": frozenset({"legacy_cbor"}),
    "tests/benchmark/test_bench_cbor.py": frozenset({"block", "legacy_cbor"}),
    "tests/benchmark/test_bench_forge.py": frozenset({"legacy_cbor"}),
    "tests/benchmark/test_bench_pipeline.py": frozenset({"block", "legacy_cbor", "transaction"}),
    "tests/conformance/toolbox/test_toolbox.py": frozenset({"legacy_cbor"}),
    "tests/integration/devnet/test_cbor_roundtrip.py": frozenset({"legacy_cbor"}),
    "tests/property/test_block_header_props.py": frozenset({"block"}),
    "tests/sync/test_cbor2pure_race.py": frozenset({"legacy_cbor"}),
    "tests/unit/test_block_body.py": frozenset({"legacy_cbor", "transaction"}),
    "tests/unit/test_block_header.py": frozenset({"block"}),
    "tests/unit/test_blockfetch_pipelined.py": frozenset({"legacy_cbor"}),
}


def _legacy_modules_reached(tree: ast.AST, package: str | None) -> set[str]:
    reached: set[str] = set()
    names = [n for _, n in _imported_modules(tree, package)]
    names += [n for _, n in _dynamic_imports(tree)]
    names += [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    for name in names:
        for leaf in LEGACY_SERIALIZATION:
            full = _LEGACY_PREFIX + leaf
            if name == full or name.startswith(full + "."):
                reached.add(leaf)
    return reached


def _dynamic_imports(tree: ast.AST) -> list[tuple[int, str]]:
    """``importlib.import_module("m")`` and ``__import__("m")`` with a constant name."""
    return [
        (node.lineno, node.args[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", getattr(node.func, "id", None))
        in ("import_module", "__import__")
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ]


def _legacy_importers() -> dict[str, set[str]]:
    this = Path(__file__).resolve()
    found: dict[str, set[str]] = {}
    for path in _repo_python_files():
        if path.resolve() == this:
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        reached = _legacy_modules_reached(tree, _package_of(path))
        if reached:
            found[path.relative_to(ROOT).as_posix()] = reached
    return found


def _ratchet_violations(
    actual: dict[str, set[str]], allowed: dict[str, frozenset[str]]
) -> tuple[list[str], list[str]]:
    """(new importers or new modules per file, allowlist entries no longer used)."""
    grown = [
        f"{rel} reaches serialization.{leaf}"
        for rel, leaves in sorted(actual.items())
        for leaf in sorted(leaves - allowed.get(rel, frozenset()))
    ]
    stale = [
        f"{rel}: serialization.{leaf} is allowed but no longer reached"
        for rel, leaves in sorted(allowed.items())
        for leaf in sorted(leaves - actual.get(rel, set()))
    ]
    return grown, stale


def test_legacy_serialization_importers_only_shrink() -> None:
    grown, _ = _ratchet_violations(_legacy_importers(), LEGACY_SERIALIZATION_IMPORTERS)
    assert not grown, (
        "new legacy serialization importers (decode through vibe.cardano.binary and "
        "the era block decoders instead):\n" + "\n".join(grown)
    )


def test_legacy_serialization_table_has_no_stale_entries() -> None:
    _, stale = _ratchet_violations(_legacy_importers(), LEGACY_SERIALIZATION_IMPORTERS)
    assert not stale, "remove these from LEGACY_SERIALIZATION_IMPORTERS:\n" + "\n".join(stale)


def test_legacy_ratchet_catches_every_spelling() -> None:
    """Mutation check: each way a file can reach a legacy module is seen."""
    cases = (
        ("vibe.cardano.node", "import vibe.cardano.serialization.block\n", "block"),
        (
            "vibe.cardano.node",
            "from vibe.cardano.serialization.block import BlockHeader\n",
            "block",
        ),
        (
            "vibe.cardano.node",
            "from vibe.cardano.serialization import transaction\n",
            "transaction",
        ),
        (
            "vibe.cardano.node",
            "def f():\n    from vibe.cardano.serialization import legacy_cbor\n",
            "legacy_cbor",
        ),
        ("vibe.cardano.serialization", "from . import legacy_cbor\n", "legacy_cbor"),
        ("vibe.cardano.serialization", "from .transaction import _tx_hash\n", "transaction"),
        ("vibe.cardano.serialization.x", "from ..block import block_hash\n", "block"),
        (
            "vibe.cardano.node",
            "importlib.import_module('vibe.cardano.serialization.block')\n",
            "block",
        ),
        (
            "vibe.cardano.node",
            "mp.setattr('vibe.cardano.serialization.block.decode_block_header', f)\n",
            "block",
        ),
    )
    for package, src, leaf in cases:
        assert _legacy_modules_reached(ast.parse(src), package) == {leaf}, src
    # Look-alikes are not legacy: the rebuilt serialization modules and the prose.
    for src in (
        "from vibe.cardano.serialization import cardano_block, ns, gentx\n",
        "import vibe.cardano.serialization.blocks\n",
        "x = 'see vibe.cardano.serialization.block for the old decoder'\n",
    ):
        assert not _legacy_modules_reached(ast.parse(src), "vibe.cardano.node"), src


def test_legacy_ratchet_refuses_growth_and_stale_entries() -> None:
    """Mutation check on the comparison: a new file, a new module, a dropped importer."""
    allowed = {"a.py": frozenset({"block"}), "b.py": frozenset({"legacy_cbor"})}
    assert _ratchet_violations({"a.py": {"block"}, "b.py": {"legacy_cbor"}}, allowed) == ([], [])
    grown, _ = _ratchet_violations(
        {**{"a.py": {"block"}, "b.py": {"legacy_cbor"}}, "c.py": {"block"}}, allowed
    )
    assert grown == ["c.py reaches serialization.block"]
    grown, _ = _ratchet_violations(
        {"a.py": {"block", "transaction"}, "b.py": {"legacy_cbor"}}, allowed
    )
    assert grown == ["a.py reaches serialization.transaction"]
    _, stale = _ratchet_violations({"a.py": {"block"}}, allowed)
    assert stale == ["b.py: serialization.legacy_cbor is allowed but no longer reached"]
