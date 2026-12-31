"""Tests for the M7 status docs hook (docs/hooks/m7_status.py).

The registry is checked against the rework plan's own totals (plan §8:
286 findings mapped to modules, 4 to DEFER-LOW modules), so a hand edit that
drops or duplicates a module fails here.
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "docs" / "hooks" / "m7_status.py"
STATUS = ROOT / "docs" / "status"


def _load_hook():
    spec = importlib.util.spec_from_file_location("m7_status", HOOK)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = mod  # dataclasses resolve annotations via sys.modules
    spec.loader.exec_module(mod)
    return mod


hook = _load_hook()


@pytest.fixture
def status_dir(tmp_path: Path) -> Path:
    d = tmp_path / "status"
    d.mkdir()
    shutil.copy(STATUS / "registry.toml", d / "registry.toml")
    return d


def test_repo_status_files_are_valid():
    report = hook.load()
    assert report.statuses, "at least the kickoff status file exists"


def test_registry_matches_plan_totals():
    report = hook.load()
    repair = [m for m in report.modules if m.kind == "repair"]
    defer = [m for m in report.modules if m.kind == "defer-low"]
    # 286 at the plan, plus NET-19 (m7.7.6), found after the review (2026-12-24),
    # plus RUN-19 (m7.3.19) and NET-15 (m7.7.18), moved from NEW to repair when
    # Elder chose Genesis mode (2026-12-29, VNODE-783).
    assert sum(len(m.findings) for m in repair) == 289
    assert sum(len(m.findings) for m in defer) == 4
    all_ids = [f for m in report.modules for f in m.findings]
    assert len(all_ids) == len(set(all_ids)), "a finding is mapped to two modules"
    sessions = {m.session for m in report.modules}
    assert sessions == {
        "S0a",
        "S0b",
        "S1",
        "S2",
        "S3a",
        "S3b",
        "S4a",
        "S4b",
        "S5",
        "S6",
        "S7",
        "S8a",
        "S8b",
    }


def test_findings_per_session_match_plan():
    # rework-plan §8: findings closed per session (DEFER-LOW modules included).
    # Reconciled 2026-12-24 by the registry owner: CRYPTO-15 closes with
    # m7.8.15 (S8b, which deletes the forge fallback; m7.1.2 was its library
    # half) and PLU-M3 with m7.1.11 (S1, the tx decoder that calls the strict Data
    # decode at the decode site), not m7.5.2 (S5). NET-19, found after the review
    # by the m7.7.3 limits differential, closes with m7.7.6 (S7), 2026-12-24.
    # BHFC-1 closes with m7.1.14 (S1, the network path) after m7.2.13 (S2)
    # closed its decode and storage half, 2026-12-25. RUN-19 (S3b, m7.3.19)
    # and NET-15 (S7, m7.7.18) moved from NEW to repair with Genesis mode,
    # 2026-12-29. CPH-19 closes with m7.7.13 (S7, the ChainSync client's
    # checkTime), not m7.3.17 (S3b), 2026-12-29; CDB-06, the same defect,
    # follows it, 2026-12-30.
    expected = {
        "S0a": 2,
        "S0b": 12,
        "S1": 26,
        "S2": 25,
        "S3a": 28,
        "S3b": 19,
        "S4a": 23,
        "S4b": 20,
        "S5": 17,
        "S6": 36,
        "S7": 30,
        "S8a": 26,
        "S8b": 29,
    }
    report = hook.load()
    got: dict[str, int] = {}
    for m in report.modules:
        if m.kind in ("repair", "defer-low"):
            got[m.session] = got.get(m.session, 0) + len(m.findings)
    assert got == expected


def _write(d: Path, name: str, body: str) -> None:
    (d / name).write_text(body)


def test_status_file_counts(status_dir: Path):
    _write(
        status_dir,
        "m7.0.3.toml",
        'module = "m7.0.3"\nstate = "verified"\ncloses = ["EVID-17"]\npr = 7\n',
    )
    report = hook.load(status_dir)
    summary = hook.render_summary(report)
    assert "| m7.0 Conformance | 1 / 32 | 1 | 1 / 14 |" in summary
    table = hook.render_modules(report)
    assert "[#7](https://github.com/SteelSwap/vibe-node/pull/7)" in table


def test_module_landing_in_several_prs_lists_each(status_dir: Path):
    _write(status_dir, "m7.0.3.toml", 'module = "m7.0.3"\nstate = "merged"\npr = [184, 190]\n')
    table = hook.render_modules(hook.load(status_dir))
    assert (
        "[#184](https://github.com/SteelSwap/vibe-node/pull/184), "
        "[#190](https://github.com/SteelSwap/vibe-node/pull/190)"
    ) in table


@pytest.mark.parametrize(
    ("name", "body", "message"),
    [
        ("m7.0.3.toml", 'module = "m7.0.3"\nstate = "merged"\npr = ["7"]\n', "list of integers"),
        ("m7.0.99.toml", 'module = "m7.0.99"\nstate = "merged"\n', "not in registry"),
        ("m7.0.3.toml", 'module = "m7.0.4"\nstate = "merged"\n', "must equal the file name"),
        ("m7.0.3.toml", 'module = "m7.0.3"\nstate = "done"\n', "state must be one of"),
        (
            "m7.0.3.toml",
            'module = "m7.0.3"\nstate = "merged"\ncloses = ["NOPE-1"]\n',
            "unknown finding",
        ),
        ("m7.0.3.toml", 'module = "m7.0.3"\nstate = "merged"\nstatus = "x"\n', "unknown keys"),
        (
            "m7.0.3.toml",
            'module = "m7.0.3"\nstate = "merged"\n[[evidence]]\nlabel = "x"\n',
            "label and url",
        ),
    ],
)
def test_invalid_status_files_fail(status_dir: Path, name: str, body: str, message: str):
    _write(status_dir, name, body)
    with pytest.raises(hook.StatusError, match=message):
        hook.load(status_dir)


def test_markers_keep_indentation(status_dir: Path):
    report = hook.load(status_dir)
    page = 'intro\n\n??? note "x"\n\n    <!-- m7:modules-table -->\n\nend'
    out = hook.replace_markers(page, report)
    lines = out.split("\n")
    table = [line for line in lines if "|" in line]
    assert table and all(line.startswith("    |") for line in table)
    assert "<!-- m7:" not in out
    assert lines[-1] == "end"


def test_retired_and_deferred_modules_are_not_planned(status_dir: Path):
    table = hook.render_modules(hook.load(status_dir))
    assert "| ~~`m7.6.8-extledgerstate`~~ | S6 | retired |" in table
    assert "| `m7.3.18-tpraos-validation` | S3a | deferred |" in table
    assert "| `m7.5.12-cek-native` | S5 | if needed |" in table


def test_gen_header_module_is_registered_and_tracked():
    """m7.0.10c has its own registry entry and status file (Elder, 2026-12-23).

    Commit 76f3b1d4 had put its PR and evidence into m7.0.10b's file; they
    moved to m7.0.10c.toml.
    """
    report = hook.load()
    mod = next(m for m in report.modules if m.id == "m7.0.10c")
    assert (mod.session, mod.kind, mod.findings, mod.labels) == ("S0a", "repair", (), ())
    status = report.statuses["m7.0.10c"]
    assert status.vnode == "VNODE-545" and status.prs == (240,)
    # The pinned build: the summary states the pinned state, never a draft.
    assert status.summary and "Pinned reproducible build sha256:df7a7c36" in status.summary
    assert "draft" not in status.summary.lower()
    extras = report.statuses["m7.0.10b"]
    assert 240 not in extras.prs
    assert not any("m7.0.10c" in label or "/pull/240" in url for label, url in extras.evidence)
