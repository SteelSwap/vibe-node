"""Tests for the divergence-registry / no-silent-skip pytest plugin.

Each test runs an inner pytest session (``pytester``) with the plugin loaded
via ``-p`` and its registry in ``<tmp>/tests/conformance/divergences``.
"""

from __future__ import annotations

import pytest

pytest_plugins = ["pytester"]

PLUGIN = "vibe.tools.conformance.divergences"
INI = "[pytest]\nmarkers =\n    oracle\n    conformance\n    golden\n    devnet\n    tcp\n"

SAMPLE = """
import pytest

def test_pass():
    pass

def test_fail():
    assert False

@pytest.mark.oracle
def test_oracle_skip():
    pytest.skip("no oracle")

@pytest.mark.conformance
@pytest.mark.skipif(True, reason="no node")
def test_conformance_skipif():
    pass

def test_plain_skip():
    pytest.skip("not an oracle test")

def test_stub():
    raise NotImplementedError("m7.1.7 cardano-envelope-codecs")

def test_pytest_fail():
    pytest.fail("Budget mismatch.")
"""


def _entry(
    test_id: str,
    finding: str = "SER-1",
    branch: str = "m7.1.1-binary-decoder",
    raises: str | None = '["AssertionError"]',
    match: str | None = None,
) -> str:
    return (
        "[[divergence]]\n"
        f'test_id = "{test_id}"\n'
        f'finding = "{finding}"\n'
        f'owner_branch = "{branch}"\n'
        + (f"raises = {raises}\n" if raises is not None else "")
        + (f"match = {match!r}\n" if match is not None else "")
        + 'note = "dummy"\n'
    )


@pytest.fixture
def registry(pytester: pytest.Pytester):
    """Return a writer for ``<system>.toml`` files in the inner registry dir."""
    pytester.makeini(INI)
    pytester.makepyfile(test_sample=SAMPLE)
    directory = pytester.mkdir("tests").joinpath("conformance", "divergences")
    directory.mkdir(parents=True)

    def write(system: str, body: str) -> None:
        directory.joinpath(f"{system}.toml").write_text(body)

    return write


def _run(pytester: pytest.Pytester, *args: str) -> pytest.RunResult:
    return pytester.runpytest("-p", PLUGIN, "-p", "no:cacheprovider", "-rA", *args)


def test_registered_passing_test_is_strict_xpass_failure(pytester, registry) -> None:
    registry("serialization", _entry("test_sample.py::test_pass"))
    result = _run(pytester, "test_sample.py::test_pass")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*XPASS(strict)*SER-1 → m7.1.1-binary-decoder: dummy*"])


def test_registered_failing_test_is_xfail(pytester, registry) -> None:
    registry("serialization", _entry("test_sample.py::test_fail"))
    result = _run(pytester, "test_sample.py::test_fail")
    result.assert_outcomes(xfailed=1)
    result.stdout.fnmatch_lines(["*SER-1 → m7.1.1-binary-decoder: dummy*"])


def test_unregistered_tests_unchanged(pytester, registry) -> None:
    result = _run(pytester, "test_sample.py::test_pass", "test_sample.py::test_fail")
    result.assert_outcomes(passed=1, failed=1)


def test_unknown_test_id_fails_unless_narrowed(pytester, registry) -> None:
    registry("plutus", _entry("test_sample.py::test_fial") + _entry("test_other.py::test_x"))
    result = _run(pytester, "-k", "test_pass", "test_sample.py")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(
        ["*1 registered test id(s) match no*", "*test_sample.py::test_fial"]
    )
    # A path::name argument narrows the file; test_other.py was never collected.
    _run(pytester, "test_sample.py::test_pass").assert_outcomes(passed=1)


def test_registry_dir_from_env(pytester, registry, monkeypatch) -> None:
    other = pytester.mkdir("elsewhere")
    other.joinpath("network.toml").write_text(_entry("test_sample.py::test_fail", "LIVE-3"))
    monkeypatch.setenv("VIBE_DIVERGENCE_REGISTRY", str(other))
    _run(pytester, "test_sample.py::test_fail").assert_outcomes(xfailed=1)


def test_registry_dir_from_ini(pytester, registry) -> None:
    other = pytester.mkdir("elsewhere")
    other.joinpath("n2c.toml").write_text(_entry("test_sample.py::test_fail", "LTM-CODEC"))
    pytester.makeini(INI + "divergence_registry = elsewhere\n")
    _run(pytester, "test_sample.py::test_fail").assert_outcomes(xfailed=1)


def test_require_oracles_fails_skipped_oracle_tests(pytester, registry) -> None:
    result = _run(pytester, "--require-oracles")
    result.assert_outcomes(passed=1, failed=4, errors=1, skipped=1)
    result.stdout.fnmatch_lines(["*oracle test was skipped, so its oracle is missing*no oracle*"])
    result.stdout.fnmatch_lines(["*frozen evidence never skips: a conformance test*no node*"])


def test_without_flag_oracle_skips_stay_skipped(pytester, registry) -> None:
    """Only a live-oracle skip survives; the conformance skipif is frozen evidence."""
    _run(pytester).assert_outcomes(passed=1, failed=3, errors=1, skipped=2)


# --- m7.0.15: frozen evidence never skips; only the registry expects failures ----

FROZEN = """
import pytest

@pytest.mark.golden
def test_golden_skip():
    pytest.skip("vectors not frozen")

@pytest.mark.conformance
@pytest.mark.oracle
def test_live_skip():
    pytest.skip("VIBE_X_URL is not set")

@pytest.mark.golden
@pytest.mark.devnet
def test_devnet_skip():
    pytest.skip("no devnet")

@pytest.mark.golden
@pytest.mark.xfail(strict=True, reason="inline")
def test_inline_xfail():
    assert False

@pytest.mark.oracle
def test_imperative_xfail():
    pytest.xfail("later")

@pytest.mark.golden
@pytest.mark.xfail(strict=False, reason="inline, not strict")
def test_inline_xpass():
    pass

@pytest.mark.xfail(strict=True, reason="not an oracle test")
def test_plain_xfail():
    assert False
"""


def test_frozen_evidence_skip_fails_without_any_flag(pytester, registry) -> None:
    pytester.makepyfile(test_frozen=FROZEN)
    result = _run(pytester, "test_frozen.py::test_golden_skip")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*frozen evidence never skips: a golden test*"])
    assert "vectors not frozen)" in result.stdout.str()


def test_live_marked_skips_stay_skipped(pytester, registry) -> None:
    pytester.makepyfile(test_frozen=FROZEN)
    result = _run(pytester, "test_frozen.py::test_live_skip", "test_frozen.py::test_devnet_skip")
    result.assert_outcomes(skipped=2)


def test_unregistered_inline_xfail_on_oracle_test_fails(pytester, registry) -> None:
    pytester.makepyfile(test_frozen=FROZEN)
    result = _run(
        pytester,
        "test_frozen.py::test_inline_xfail",
        "test_frozen.py::test_imperative_xfail",
        "test_frozen.py::test_inline_xpass",
        "test_frozen.py::test_plain_xfail",
    )
    result.assert_outcomes(failed=3, xfailed=1)
    result.stdout.fnmatch_lines(["*unregistered xfail on an oracle test*(inline)*"])
    result.stdout.fnmatch_lines(["*unregistered xfail on an oracle test*(later)*"])


def test_registered_xfail_on_oracle_test_is_xfail(pytester, registry) -> None:
    pytester.makepyfile(test_frozen=FROZEN)
    registry(
        "plutus", _entry("test_frozen.py::test_imperative_xfail", raises='["AssertionError"]')
    )
    _run(pytester, "test_frozen.py::test_imperative_xfail").assert_outcomes(xfailed=1)


PENDING = """
import pytest
from pathlib import Path
from vibe.tools.conformance.divergences import require_frozen

@pytest.mark.golden
def test_helper():
    require_frozen(Path("vectors.jsonl"), "VNODE-1: not frozen")

@pytest.mark.golden
@pytest.mark.pending_evidence(path="vectors.jsonl", reason="VNODE-1: not frozen")
def test_marked():
    pass

@pytest.mark.golden
@pytest.mark.pending_evidence(path="vectors.jsonl")
def test_marked_no_reason():
    pass
"""


def test_pending_evidence_skips_while_missing(pytester, registry) -> None:
    pytester.makepyfile(test_pending=PENDING)
    result = _run(pytester, "test_pending.py::test_helper", "test_pending.py::test_marked")
    result.assert_outcomes(skipped=2)
    result.stdout.fnmatch_lines(["*pending evidence, vectors.jsonl not frozen yet: VNODE-1*"])


def test_pending_evidence_fails_under_require_oracles(pytester, registry) -> None:
    pytester.makepyfile(test_pending=PENDING)
    result = _run(pytester, "--require-oracles", "test_pending.py::test_helper")
    result.assert_outcomes(failed=1)


def test_pending_evidence_fails_once_frozen(pytester, registry) -> None:
    """Both the helper and the marker fail once the file exists (m7.0.15b).

    A dormant ``require_frozen`` would turn a later deletion of the file back
    into a pending skip, so the freezing PR must replace it with a direct read.
    """
    pytester.makepyfile(test_pending=PENDING)
    pytester.path.joinpath("vectors.jsonl").write_text("{}\n")
    result = _run(pytester, "test_pending.py::test_helper", "test_pending.py::test_marked")
    result.assert_outcomes(failed=1, errors=1)
    result.stdout.fnmatch_lines(["*vectors.jsonl is committed, so this test must run*"])
    result.stdout.fnmatch_lines(["*require_frozen: vectors.jsonl is committed, so read it*"])


def test_pending_evidence_marker_needs_a_reason(pytester, registry) -> None:
    pytester.makepyfile(test_pending=PENDING)
    result = _run(pytester, "test_pending.py::test_marked_no_reason")
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*pending_evidence needs a path and a reason*"])


def test_tcp_marked_oracle_test_fails_the_run(pytester, registry) -> None:
    """``addopts = -m 'not tcp'`` would hide it from CI: the collection fails instead."""
    pytester.makepyfile(
        test_tcp="""
        import pytest

        @pytest.mark.golden
        @pytest.mark.tcp
        def test_hidden():
            pass

        @pytest.mark.tcp
        def test_socket():
            pass
        """
    )
    result = _run(pytester, "-m", "not tcp", "test_tcp.py")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*1 oracle test(s) are marked tcp*", "*test_tcp.py::test_hidden"])


def test_checked_in_ini_makes_xfails_strict() -> None:
    """``xfail_strict = true``: a plain ``xfail`` mark that passes fails the run."""
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    ini = tomllib.loads((root / "pyproject.toml").read_text())["tool"]["pytest"]["ini_options"]
    assert ini["xfail_strict"] is True


def test_require_oracles_keeps_registered_xfail(pytester, registry) -> None:
    pytester.makepyfile(
        test_xf="""
        import pytest

        @pytest.mark.golden
        def test_golden():
            assert False
        """
    )
    registry("serialization", _entry("test_xf.py::test_golden"))
    _run(pytester, "--require-oracles", "test_xf.py").assert_outcomes(xfailed=1)


def test_require_oracles_fails_module_level_skip(pytester, registry) -> None:
    pytester.makepyfile(test_mod='import pytest\npytest.importorskip("no_such_oracle_mod")\n')
    result = _run(pytester, "--require-oracles", "test_mod.py")
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*module skipped at collection time*no_such_oracle_mod*"])
    _run(pytester, "test_mod.py").assert_outcomes(skipped=1)


MODULE_SKIP = """
import pytest

pytestmark = {mark}

pytest.skip("vectors not present", allow_module_level=True)

def test_never_collected():
    pass
"""


@pytest.mark.parametrize(
    "mark",
    ["pytest.mark.golden", "[pytest.mark.conformance, pytest.mark.slow]", "pytest.mark.golden()"],
)
def test_frozen_module_skipped_at_collection_fails_without_any_flag(
    pytester, registry, mark
) -> None:
    """A frozen-evidence module that skips at import fails in every run (m7.0.15b)."""
    pytester.makepyfile(test_mod=MODULE_SKIP.format(mark=mark))
    result = _run(pytester, "test_mod.py")
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*module was skipped at collection time*vectors not present*"])


@pytest.mark.parametrize(
    "mark", ["pytest.mark.unit", "[pytest.mark.golden, pytest.mark.oracle]", "pytest.mark.devnet"]
)
def test_other_module_skips_at_collection_stay_skips(pytester, registry, mark) -> None:
    """Unmarked and live-oracle modules may still skip at import (``--require-oracles`` aside)."""
    pytester.makepyfile(test_mod=MODULE_SKIP.format(mark=mark))
    _run(pytester, "test_mod.py").assert_outcomes(skipped=1)


def test_module_markers_reads_pytestmark_from_the_source(tmp_path) -> None:
    from vibe.tools.conformance.divergences import module_markers

    f = tmp_path / "test_x.py"
    f.write_text(
        "import pytest\nX = pytest.mark.golden\n"
        "pytestmark: list = [pytest.mark.conformance, pytest.mark.skipif(True, reason='r')]\n"
    )
    assert module_markers(f) == {"conformance", "skipif"}
    f.write_text("this is not python (")
    assert module_markers(f) == frozenset()


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("this is = not toml [", "invalid TOML"),
        ("[[divergences]]\ntest_id = 'x::y'\n", "unknown top-level keys"),
        ('[[divergence]]\ntest_id = "test_sample.py::test_pass"\n', "'finding' must be"),
        (_entry("test_sample.py::test_pass").replace('"dummy"', '"  "'), "'note' must be"),
        (_entry("test_sample.py::test_pass") + 'extra = "x"\n', "unknown keys"),
        (_entry("test_sample.py"), "pytest node id"),
        (_entry("test_sample.py::test_pass", finding="ser1"), "bad finding ID"),
        (_entry("test_sample.py::test_pass", branch="main"), "must start with 'm7.'"),
        (_entry("test_sample.py::test_pass", branch="upgrade-track (VNODE-1)"), "must start"),
        (_entry("test_sample.py::test_pass", raises=None), "'raises' must be"),
        (_entry("test_sample.py::test_pass", raises="[]"), "'raises' must be"),
        (_entry("test_sample.py::test_pass", raises='"AssertionError"'), "'raises' must be"),
        (_entry("test_sample.py::test_pass", raises='["Exception"]'), "unknown exception"),
        (_entry("test_sample.py::test_pass", raises='["KeyError"]'), "unknown exception"),
        (
            _entry("test_sample.py::test_pass", raises='["AssertionError", "AssertionError"]'),
            "listed twice",
        ),
        (_entry("test_sample.py::test_pass", raises='["Failed"]'), "'Failed' needs a 'match'"),
        (
            _entry("test_sample.py::test_pass", raises='["Failed"]', match="("),
            "'match' is not a valid regex",
        ),
    ],
    ids=[
        "bad-toml",
        "top-level-typo",
        "missing-key",
        "blank-note",
        "unknown-key",
        "not-a-node-id",
        "bad-finding",
        "bad-branch",
        "bad-upgrade-track-owner",
        "missing-raises",
        "empty-raises",
        "raises-not-a-list",
        "raises-too-broad",
        "raises-not-in-vocabulary",
        "raises-duplicate",
        "failed-without-match",
        "bad-match-regex",
    ],
)
def test_malformed_entry_is_usage_error(pytester, registry, body, message) -> None:
    registry("storage", body)
    result = _run(pytester)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines([f"*divergence registry: storage.toml*{message}*"])


def test_duplicate_test_id_across_files_is_usage_error(pytester, registry) -> None:
    registry("chaindb", _entry("test_sample.py::test_fail"))
    registry("storage", _entry("test_sample.py::test_fail", "STO-2"))
    result = _run(pytester)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*duplicate test_id*chaindb.toml and storage.toml*"])


def test_missing_explicit_registry_dir_is_usage_error(pytester, registry, monkeypatch) -> None:
    monkeypatch.setenv("VIBE_DIVERGENCE_REGISTRY", str(pytester.path / "nope"))
    assert _run(pytester).ret == pytest.ExitCode.USAGE_ERROR


def test_finding_ids_accepted(pytester, registry) -> None:
    ids = ["LIVE-1", "TXSUB-ACK", "LTM-CODEC", "N2C-SUBMIT-CODEC", "EVID-11", "SER-M3"]
    registry(
        "ledger-tx", "".join(_entry(f"test_sample.py::unused{i}", f) for i, f in enumerate(ids))
    )
    assert _run(pytester, "test_sample.py::test_pass").ret == pytest.ExitCode.OK


# --- raises= (m7.0.4b): a registered divergence expects named exceptions ---------


def test_unexpected_exception_is_a_real_failure(pytester, registry) -> None:
    """A stub that is gone shows the real mismatch: it must fail, not XFAIL."""
    registry(
        "serialization", _entry("test_sample.py::test_fail", raises='["NotImplementedError"]')
    )
    result = _run(pytester, "test_sample.py::test_fail")
    result.assert_outcomes(failed=1)


def test_expected_exception_is_xfail(pytester, registry) -> None:
    registry(
        "serialization", _entry("test_sample.py::test_stub", raises='["NotImplementedError"]')
    )
    result = _run(pytester, "test_sample.py::test_stub")
    result.assert_outcomes(xfailed=1)
    result.stdout.fnmatch_lines(["*SER-1 → m7.1.1-binary-decoder*raises NotImplementedError*"])


def test_any_listed_exception_is_xfail(pytester, registry) -> None:
    registry(
        "serialization",
        _entry("test_sample.py::test_fail", raises='["NotImplementedError", "AssertionError"]'),
    )
    _run(pytester, "test_sample.py::test_fail").assert_outcomes(xfailed=1)


def test_pytest_fail_needs_matching_message(pytester, registry) -> None:
    registry(
        "plutus",
        _entry("test_sample.py::test_pytest_fail", raises='["Failed"]', match="^Budget mismatch"),
    )
    _run(pytester, "test_sample.py::test_pytest_fail").assert_outcomes(xfailed=1)


def test_pytest_fail_with_other_message_fails(pytester, registry) -> None:
    registry(
        "plutus",
        _entry("test_sample.py::test_pytest_fail", raises='["Failed"]', match="Exhausted budget"),
    )
    _run(pytester, "test_sample.py::test_pytest_fail").assert_outcomes(failed=1)


def test_match_applies_to_other_exceptions(pytester, registry) -> None:
    registry(
        "serialization",
        _entry("test_sample.py::test_stub", raises='["NotImplementedError"]', match="m7.1.13"),
    )
    _run(pytester, "test_sample.py::test_stub").assert_outcomes(failed=1)


def test_missing_golden_codec_is_its_own_exception(pytester, registry) -> None:
    """``MissingCodecError`` is not an AssertionError: a byte mismatch never hides behind it."""
    pytester.makepyfile(
        test_codec="""
        from vibe.tools.conformance.golden import GoldenCheckError, MissingCodecError

        def test_missing():
            raise MissingCodecError("no vibe codec registered for kind 'x'")

        def test_mismatch():
            raise GoldenCheckError("re-encoding differs from the golden")
        """
    )
    registry(
        "storage",
        _entry("test_codec.py::test_missing", raises='["MissingCodecError"]')
        + _entry("test_codec.py::test_mismatch", raises='["MissingCodecError"]'),
    )
    _run(pytester, "test_codec.py").assert_outcomes(xfailed=1, failed=1)


def test_upgrade_track_owner_accepted(pytester, registry) -> None:
    registry("n2c", _entry("test_sample.py::test_fail", branch="upgrade-track (VNODE-598)"))
    result = _run(pytester, "test_sample.py::test_fail")
    result.assert_outcomes(xfailed=1)
    result.stdout.fnmatch_lines(["*SER-1 → upgrade-track (VNODE-598)*"])


def test_every_checked_in_entry_names_its_exceptions() -> None:
    """The real registry loads, so every entry carries a valid ``raises``."""
    from pathlib import Path

    from vibe.tools.conformance.divergences import DEFAULT_REGISTRY, load_registry

    root = Path(__file__).resolve().parents[2]
    registry = load_registry(root / DEFAULT_REGISTRY)
    assert registry
    assert all(div.raises for div in registry.values())


def test_every_registry_file_header_shows_a_valid_entry(tmp_path) -> None:
    """The commented ``[[divergence]]`` template atop each file is itself a valid entry.

    The template is what a contributor copies, so it must carry every required
    key (``raises`` since m7.0.4b) and pass the loader.
    """
    from pathlib import Path

    from vibe.tools.conformance.divergences import DEFAULT_REGISTRY, load_registry

    files = sorted((Path(__file__).resolve().parents[2] / DEFAULT_REGISTRY).glob("*.toml"))
    assert files
    for path in files:
        lines = path.read_text().splitlines()
        start = lines.index("# [[divergence]]")
        end = lines.index("#", start)
        example = "\n".join(line.removeprefix("# ") for line in lines[start:end])
        directory = tmp_path / path.stem
        directory.mkdir()
        (directory / path.name).write_text(example + "\n")
        div = load_registry(directory)
        assert len(div) == 1, path.name
        assert all(d.raises for d in div.values()), path.name


# --- no_haskell_check: a test with nothing to compare is SKIPPED (m7.0.4b) ---

NO_CHECK = """
import pytest

@pytest.mark.golden
@pytest.mark.no_haskell_check(reason="no Haskell test reads golden/x at the pin")
def test_unread():
    pass
"""


def test_no_haskell_check_is_a_skip_with_its_reason(pytester, registry) -> None:
    """Not a pass (the body would pass) and not an xfail: a skip naming why."""
    pytester.makepyfile(test_nc=NO_CHECK)
    result = _run(pytester, "test_nc.py")
    result.assert_outcomes(skipped=1)
    result.stdout.fnmatch_lines(["*SKIPPED*no Haskell check: no Haskell test reads golden/x*"])


def test_require_oracles_keeps_a_no_haskell_check_skip(pytester, registry) -> None:
    """The skip is a property of the golden, not a missing oracle."""
    pytester.makepyfile(test_nc=NO_CHECK)
    _run(pytester, "--require-oracles", "test_nc.py").assert_outcomes(skipped=1)


def test_no_haskell_check_needs_a_reason(pytester, registry) -> None:
    pytester.makepyfile(
        test_nc="import pytest\n\n@pytest.mark.no_haskell_check\ndef test_unread():\n    pass\n"
    )
    result = _run(pytester, "test_nc.py")
    result.assert_outcomes(errors=1, skipped=0, passed=0)
    result.stdout.fnmatch_lines(["*no_haskell_check needs a non-empty reason*"])


def test_registered_no_haskell_check_test_fails(pytester, registry) -> None:
    """A divergence entry cannot turn a test with nothing to compare into a counted case."""
    pytester.makepyfile(test_nc=NO_CHECK)
    registry("serialization", _entry("test_nc.py::test_unread", raises='["MissingCodecError"]'))
    result = _run(pytester, "test_nc.py")
    result.assert_outcomes(failed=1, skipped=1)
    result.stdout.fnmatch_lines(
        [
            "*are no_haskell_check tests*delete them:",
            "*serialization.toml: test_nc.py::test_unread",
        ]
    )
