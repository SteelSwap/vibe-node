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
# The one file allowed to import cbor2pure: it records main's pre-1.1c behaviour
# (cbor2pure patched by pycardano) for the legacy_cbor parity golden, and runs only
# in main's old environment, never in this one.
BASELINE_RECORDERS = {
    "packages/vibe-cardano/tests/serialization/golden/record_legacy_cbor_baseline.py": {
        "cbor2pure"
    },
}
CBOR2_FORK = "github.com/theeldermillenial/cbor2"
CBOR2_FORK_VERSION = "6.1.5.post5"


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
# ``vibe.cardano.binary`` (VNODE-625).
RETIRED_MODULES = ("vibe.cardano.ledger.core._cbor",)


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


# Retired names: duplicates whose module still exists (their owner deletes them) but
# that no vibe-node file may import again. ``compute_script_integrity_hash`` re-encoded
# the redeemers and datums; the script integrity hash is taken over their original
# bytes by ``ledger/eras/alonzo/script_integrity.py`` (m7.1.10a, SER-11). Its
# definition in ``ledger/alonzo_types.py`` is S4a's to delete.
RETIRED_NAMES = ("vibe.cardano.ledger.alonzo_types.compute_script_integrity_hash",)


def test_retired_names_are_not_imported() -> None:
    violations = []
    for path in _repo_python_files():
        tree = ast.parse(path.read_text(), filename=str(path))
        rel = path.relative_to(ROOT).as_posix()
        for line, name in _imported_modules(tree, _package_of(path)):
            if name in RETIRED_NAMES:
                violations.append(f"{rel}:{line} imports {name}")
    assert not violations, "\n".join(violations)


def test_retired_name_guard_resolves_relative_imports() -> None:
    src = "from .alonzo_types import compute_script_integrity_hash\n"
    names = {n for _, n in _imported_modules(ast.parse(src), "vibe.cardano.ledger")}
    assert RETIRED_NAMES[0] in names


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


def test_guard_detects_lazy_imports() -> None:
    src = "def f():\n    import cbor2pure\n    from nacl.signing import VerifyKey\n"
    roots = {r for _, r in _imported_roots(ast.parse(src))}
    assert {"cbor2pure", "nacl"} <= roots


# The legacy serialization (``serialization.block``, ``serialization.transaction``,
# ``serialization.legacy_cbor``; M7.1.14 deletes them) may not be reached from the
# rebuilt codecs listed here, neither by their own imports nor through what those
# import (m7.1.13a: the GenTx codecs).
LEGACY_SERIALIZATION = tuple(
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
            if any(name == m or name.startswith(m + ".") for m in LEGACY_SERIALIZATION)
        ]
        assert not direct, f"{mod} imports {direct}"
        code = (
            f"import sys, {mod}\n"
            f"print(sorted(m for m in sys.modules if m in {list(LEGACY_SERIALIZATION)!r}))"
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
        f"print(sorted(m for m in sys.modules if m in {list(LEGACY_SERIALIZATION)!r}))"
    )
    out = subprocess.run(
        [sys.executable, "-W", "ignore", "-c", code], capture_output=True, text=True, check=True
    )
    assert "vibe.cardano.serialization.block" in out.stdout
