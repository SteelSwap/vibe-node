"""Unread goldens are SKIPPED, never passing (m7.0.4b, Elder's decision of 2026-12-23).

An unread golden is a vendored file no Haskell test reads at the 11.2.4 pins
(:data:`vibe.tools.conformance.golden.UNREAD`): there is no Haskell check to
port, so vibe has nothing to pass. These tests guard every place a case could
be counted:

* pytest: the case's test carries ``no_haskell_check(reason=...)``, which the
  divergence plugin turns into a skip with that reason (not a pass, not an
  xfail), and :func:`check_codec_case` refuses to run it;
* the status table (``golden_status --check``, the docs, the accounting
  test): unread cases have their own skipped count, outside both the pass and
  the divergent counts;
* the divergence registry: an entry for an unread case is an error, so it
  cannot be turned into a divergent (or, once deleted, a passing) case.
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path

import pytest
from golden_support import CODEC_PARAMS, MANIFEST, REPO

from vibe.tools.conformance.divergences import Divergence, load_registry
from vibe.tools.conformance.golden import (
    UNREAD,
    UnreadGoldenError,
    check_codec_case,
    kind_table,
    render_kind_table,
    test_node_id,
    unread_reason,
)

pytestmark = pytest.mark.golden

_HOOK = REPO / "docs/hooks/golden_status.py"


def _hook():
    spec = importlib.util.spec_from_file_location("golden_status_unread", _HOOK)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _fake_entry(case_id: str) -> Divergence:
    return Divergence(
        system="serialization",
        test_id=test_node_id(case_id),
        finding="EVID-5",
        owner_branch="m7.0.4-golden-corpus",
        note="an unread golden registered as divergent",
        raises=("MissingCodecError",),
    )


def test_every_unread_case_names_why_it_is_unread() -> None:
    assert len(UNREAD) == 21
    for cid in UNREAD:
        reason = unread_reason(cid)
        assert reason and "no Haskell test reads" in reason, cid
        # The reason says why: a data-files-only entry, a removed reader, or no source at all.
        assert any(w in reason for w in ("data-files", "removed", "no cardano-base")), reason
    assert unread_reason("cardano/disk/Block_Conway_regular") is None


def test_unread_case_params_carry_the_skip_marker() -> None:
    by_id = {p.values[0]: p for p in CODEC_PARAMS}
    assert set(UNREAD) <= set(by_id)
    for cid, param in by_id.items():
        marks = [m for m in param.marks if m.name == "no_haskell_check"]
        if cid in UNREAD:
            assert len(marks) == 1, cid
            assert marks[0].kwargs["reason"] == UNREAD[cid], cid
        else:
            assert not marks, cid


@pytest.mark.parametrize("case_id", sorted(UNREAD))
def test_check_codec_case_refuses_an_unread_case(case_id: str) -> None:
    with pytest.raises(UnreadGoldenError, match="no Haskell test reads"):
        check_codec_case(case_id, REPO)


def test_unread_cases_are_skipped_not_passing_in_the_table() -> None:
    rows, stray, unread_registered = kind_table(
        MANIFEST, load_registry(REPO / "tests/conformance/divergences")
    )
    assert not stray and not unread_registered
    assert sum(r.skipped for r in rows) == len(UNREAD)
    for r in rows:
        assert r.passing + r.skipped + r.divergent == r.files, r.kind
    unread_only = [r for r in rows if r.kind.endswith("/unread")]
    assert unread_only and all(r.passing == 0 and r.skipped == r.files for r in unread_only)
    total = render_kind_table(rows).splitlines()[-1]
    passing = sum(r.passing for r in rows)
    assert f"| **{passing}** | **{len(UNREAD)}** |" in total, total


def test_a_registry_entry_cannot_count_an_unread_case() -> None:
    cid = next(iter(sorted(UNREAD)))
    registry = {test_node_id(cid): _fake_entry(cid)}
    rows, stray, unread_registered = kind_table(MANIFEST, registry)
    assert not stray
    assert unread_registered == [test_node_id(cid)]
    # Still skipped: neither passing nor divergent.
    row = next(r for r in rows if r.kind.endswith("/unread") and r.skipped)
    assert sum(r.divergent for r in rows if r.kind == row.kind) == 0


def test_golden_status_check_fails_on_a_registered_unread_case(tmp_path: Path) -> None:
    hook = _hook()
    cid = sorted(UNREAD)[0]
    for rel in ("tests/conformance/golden/corpus.sha256", "tests/conformance/divergences"):
        src, dst = REPO / rel, tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        (shutil.copytree if src.is_dir() else shutil.copy)(src, dst)
    reg = tmp_path / "tests/conformance/divergences/serialization.toml"
    reg.write_text(
        reg.read_text()
        + f'\n[[divergence]]\ntest_id = "{test_node_id(cid)}"\nfinding = "EVID-5"\n'
        'owner_branch = "m7.0.4-golden-corpus"\nraises = ["MissingCodecError"]\n'
        'note = "unread"\n'
    )
    with pytest.raises(hook.GoldenStatusError, match="unread"):
        hook.render(tmp_path)


def test_no_haskell_check_marks_only_unread_goldens() -> None:
    """The marker skips even under ``--require-oracles``: it must not hide a real check.

    Only ``golden_support.CODEC_PARAMS`` applies it (to exactly the ``UNREAD``
    cases, checked above); the plugin's own pytester tests use it in strings.
    """
    users = sorted(
        str(p.relative_to(REPO))
        for root in ("tests", "packages", "src")
        for p in (REPO / root).rglob("*.py")
        if "mark.no_haskell_check" in p.read_text(errors="replace")
    )
    assert users == [
        "packages/vibe-tools/src/vibe/tools/conformance/divergences.py",
        "tests/conformance/golden/golden_support.py",
        "tests/conformance/golden/test_unread_goldens.py",
        "tests/conformance/test_divergence_registry.py",
    ], users
