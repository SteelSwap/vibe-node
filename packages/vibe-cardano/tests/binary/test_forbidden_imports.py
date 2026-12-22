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
so ``cbor2`` is allowed there and nowhere else: every other module decodes
through ``vibe.cardano.binary``, never through cbor2's value decoder.

``GUARDED`` lists the rebuilt modules. Each later module that rebuilds a file
adds it here in its own PR (for example ``crypto/kes.py`` when module 1.2 lands).

The guard lives with the package it guards (repo-root ``tests/`` only takes
the prefixes the m7.0.3 layout guard allows).
"""

from __future__ import annotations

import ast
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
    "ledger/eras/conway",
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


def test_guard_detects_lazy_imports() -> None:
    src = "def f():\n    import cbor2pure\n    from nacl.signing import VerifyKey\n"
    roots = {r for _, r in _imported_roots(ast.parse(src))}
    assert {"cbor2pure", "nacl"} <= roots
