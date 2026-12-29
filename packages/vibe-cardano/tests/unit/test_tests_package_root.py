"""The ``tests`` package is the packages' test roots, whatever pytest collects first (m7.0.4).

Under ``--import-mode=importlib`` the root ``tests/`` files in directories
without ``__init__.py`` (and the other ``packages/*/tests`` packages) used to
claim the name ``tests`` when collected first; a module here importing through
the package root then failed with ``ModuleNotFoundError: No module named
'tests.plutus'`` (seen with ``tests/conformance/golden/test_codec_goldens.py``
and one cross-package import). The root ``conftest.py`` now registers ``tests``
before anything else; see its docstring. These tests collect the probe below
behind each kind of first file, in a fresh pytest process.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
THIS = Path(__file__).resolve().relative_to(ROOT).as_posix()
CARDANO_TESTS = ROOT / "packages" / "vibe-cardano" / "tests"


def test_relative_import_through_the_package_root() -> None:
    """``from ..plutus import ledger`` finds vibe-cardano's ``tests/plutus/ledger``."""
    from ..plutus import ledger  # through tests.__path__: the lookup that failed

    assert Path(ledger.__file__).resolve() == CARDANO_TESTS / "plutus" / "ledger" / "__init__.py"
    assert str(CARDANO_TESTS) == sys.modules["tests"].__path__[0]


@pytest.mark.parametrize(
    "first",
    [
        # (a root file directly in tests/ was the third case; none is left since
        # M7.3.14b deleted tests/test_mithril_nonce.py and M7.6.9d
        # tests/test_praos_state_migration.py)
        # a root directory without __init__.py, and its conftest
        "tests/conformance/golden/test_corpus_accounting.py",
        # another package also named tests
        "packages/vibe-core/tests/test_cbor_framing.py",
    ],
)
def test_collection_order_keeps_the_tests_package(first: str) -> None:
    """The probe passes when ``first`` is collected before it (it failed before the fix)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:sugar",
            "-k",
            "relative_import_through_the_package_root",
            first,
            THIS,
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
    )
    assert run.returncode == 0 and "1 passed" in run.stdout, (
        run.stdout[-3000:] + run.stderr[-2000:]
    )
