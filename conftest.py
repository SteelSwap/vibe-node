"""Root conftest: load the repo-wide pytest plugins, and claim the ``tests`` package name.

The crypto libraries behind the Plutus builtins are not located here. The uplc
fork loads libsecp256k1 from ``PYSECP_SO``, or else from the default loader
path (see docs/reference/testing.md, "Crypto libraries for the Plutus
builtins").

**The ``tests`` package (m7.0.4, EVID-5).** Each ``packages/<pkg>/tests`` is a
package named ``tests`` (it has an ``__init__.py`` and its parent has none),
while the root ``tests/`` is not a package: its subdirectories with an
``__init__.py`` are top-level packages of their own (``conformance``,
``unit``, ...). Under ``--import-mode=importlib``, pytest names a root file in
a directory without ``__init__.py`` from the rootdir instead
(``tests/test_praos_state_migration.py`` becomes ``tests.test_praos_state_migration``,
``tests/conformance/golden/conftest.py`` becomes
``tests.conformance.golden.conftest``) and registers the root ``tests/`` as
the namespace package ``tests``. Whichever ``tests`` is imported first wins
``sys.modules["tests"]``: when it is the root one (or another package's), a
``packages/vibe-cardano/tests`` module that imports through its package root
(``from ..plutus.ledger import ...``) fails with ``ModuleNotFoundError: No
module named 'tests.plutus'``. Which one comes first depends on the files a
run collects, so the failure came and went with the selection.

This conftest is imported before any test module or other conftest, so it
registers ``tests`` first, as the packages' test roots: the
``packages/vibe-cardano/tests`` package, with every ``packages/*/tests``
package on its ``__path__``. pytest imports each test module by its file
location either way, so the root files keep working under their rootdir
names; only the lookups through ``tests.__path__`` change, and they now find
the packages' modules whatever the collection order.
``packages/vibe-cardano/tests/unit/test_tests_package_root.py`` checks it.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

# Divergence registry (strict xfails for known Haskell divergences) and the
# --require-oracles no-silent-skip policy. See docs/reference/testing.md.
pytest_plugins = ["vibe.tools.conformance.divergences"]

_ROOT = Path(__file__).resolve().parent
_CARDANO_TESTS = _ROOT / "packages" / "vibe-cardano" / "tests"


def _claim_tests_package() -> None:
    """Register ``tests`` as the ``packages/*/tests`` roots, vibe-cardano's first."""
    if "tests" in sys.modules or not (_CARDANO_TESTS / "__init__.py").is_file():
        return
    roots = [_CARDANO_TESTS] + [
        p
        for p in sorted((_ROOT / "packages").glob("*/tests"))
        if p != _CARDANO_TESTS and (p / "__init__.py").is_file()
    ]
    spec = importlib.util.spec_from_file_location(
        "tests", _CARDANO_TESTS / "__init__.py", submodule_search_locations=[str(p) for p in roots]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["tests"] = module
    spec.loader.exec_module(module)


_claim_tests_package()
