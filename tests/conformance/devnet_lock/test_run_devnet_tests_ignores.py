"""What ``infra/devnet/scripts/run_devnet_tests.sh`` leaves out, checked without a devnet.

The runner passes ``--require-oracles``, which fails a skipped devnet test. So a
test that can only skip inside the compose network has to be left out with an
``--ignore``, or the M7.0.6 smoke goes red on every run. On main at bf60e845 the
smoke on the devnet host gave 14 passed and four reds, all four of them skips:
``test_chain_order_devnet.py`` (a module-level skip mark) and
``test_forge_kes_period_live.py`` (no ``VIBE_DEVNET_KES_*`` run to read).
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
RUNNER = REPO / "infra/devnet/scripts/run_devnet_tests.sh"
DEVNET = REPO / "tests/integration/devnet"


def _ignored() -> set[str]:
    return set(re.findall(r"--ignore=(tests/integration/devnet/\S+\.py)", RUNNER.read_text()))


def test_every_ignored_file_exists() -> None:
    ignored = _ignored()
    assert ignored, "the runner leaves nothing out"
    for p in sorted(ignored):
        assert (REPO / p).is_file(), f"the runner leaves out {p}, which is not a file"


def test_tests_that_can_only_skip_here_are_left_out() -> None:
    ignored = _ignored()
    assert {
        "tests/integration/devnet/test_leader_f_one_live.py",
        "tests/integration/devnet/test_power_loss.py",
        "tests/integration/devnet/test_forge_kes_period_live.py",
        "tests/integration/devnet/test_chain_order_devnet.py",
    } <= ignored


def test_a_module_skipped_outright_is_left_out() -> None:
    """A file whose ``pytestmark`` carries ``pytest.mark.skip(`` can never pass here."""
    skipped = {
        str(f.relative_to(REPO))
        for f in DEVNET.glob("test_*.py")
        if re.search(r"pytestmark\s*=\s*\[[^\]]*pytest\.mark\.skip\(", f.read_text(), re.S)
    }
    assert sorted(skipped - _ignored()) == []
