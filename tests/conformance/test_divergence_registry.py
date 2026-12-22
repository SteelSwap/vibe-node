"""Tests for the divergence-registry / no-silent-skip pytest plugin.

Each test runs an inner pytest session (``pytester``) with the plugin loaded
via ``-p`` and its registry in ``<tmp>/tests/conformance/divergences``.
"""

from __future__ import annotations

import pytest

pytest_plugins = ["pytester"]

PLUGIN = "vibe.tools.conformance.divergences"
INI = "[pytest]\nmarkers =\n    oracle\n    conformance\n    golden\n"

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
@pytest.mark.skipif(True, reason="no ogmios")
def test_conformance_skipif():
    pass

def test_plain_skip():
    pytest.skip("not an oracle test")
"""


def _entry(test_id: str, finding: str = "SER-1", branch: str = "m7.1.1-binary-decoder") -> str:
    return (
        "[[divergence]]\n"
        f'test_id = "{test_id}"\n'
        f'finding = "{finding}"\n'
        f'owner_branch = "{branch}"\n'
        'note = "dummy"\n'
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
    result.assert_outcomes(passed=1, failed=2, errors=1, skipped=1)
    result.stdout.fnmatch_lines(["*oracle test was skipped, so its oracle is missing*no oracle*"])
    result.stdout.fnmatch_lines(["*conformance test was skipped*oracle is missing*no ogmios*"])


def test_without_flag_oracle_skips_stay_skipped(pytester, registry) -> None:
    _run(pytester).assert_outcomes(passed=1, failed=1, skipped=3)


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
