"""The ledger oracle's m7.0.10 and m7.0.10b endpoints, replayed against their frozen output.

``decode_primitive`` must still give the frozen verdicts on the m7.1.1
primitive corpus, ``load_snapshot``/``tick``/``apply_tx``/``digests``
must still reproduce the ledger-rule vectors from the committed 11.2.4
snapshot, ``encode``/``update_cost_models`` the frozen encodings, and the
``n2c-gentx``/``n2c-apply-tx-err`` decoders the raw-N2C run's outcomes (every
frozen file was agreed with Haskell when it was written; see
infra/ledger-oracle/README.md). The local image must be a pinned build
(``PINNED_IMAGES``). Needs the oracle image, so ``oracle``: never in CI,
skipped without the image (failing under ``--require-oracles``).
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from types import SimpleNamespace

import pytest

from vibe.tools.oracle import apply_tx_vectors, encode_vectors, n2c_vectors, primitive_table
from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    PINNED_IMAGES,
    LedgerOracleError,
    SubprocessLedgerOracle,
    image_available,
    image_id,
    is_pinned,
    require_freezable,
)

pytestmark = pytest.mark.oracle

FIXTURE = apply_tx_vectors.FIXTURE


@pytest.fixture(scope="module")
def oracle() -> Iterator[SubprocessLedgerOracle]:
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(
            f"ledger oracle image {DEFAULT_IMAGE} is not built (infra/ledger-oracle/README.md)"
        )
    if not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"{DEFAULT_IMAGE} is not a pinned build (see test_image_is_pinned)")
    with SubprocessLedgerOracle(mounts=[str(FIXTURE.resolve())]) as o:
        if "apply_tx" not in o.version().get("ops", []):  # type: ignore[operator]
            pytest.skip(
                f"{DEFAULT_IMAGE} predates m7.0.10: rebuild it (infra/ledger-oracle/README.md)"
            )
        yield o


def test_decode_primitive_reproduces_the_frozen_table(oracle: SubprocessLedgerOracle) -> None:
    rows = primitive_table.corpus_rows(primitive_table.load_corpus())
    fresh = list(primitive_table.run_oracle(rows, oracle))
    assert fresh == primitive_table.read_golden()


def test_apply_tx_reproduces_the_frozen_vectors(oracle: SubprocessLedgerOracle) -> None:
    assert apply_tx_vectors.main(["--check", "--image", DEFAULT_IMAGE]) == 0


def test_ledger_ops_fail_closed(oracle: SubprocessLedgerOracle) -> None:
    """Questions the oracle cannot answer raise; they are never verdicts."""
    chain = json.loads((FIXTURE / "chain.json").read_text())
    config = str((FIXTURE / "env" / "configuration.yaml").resolve())
    with pytest.raises(LedgerOracleError):
        oracle.load_snapshot(str(FIXTURE / "snapshot" / "no-such-snapshot"), config)
    state = oracle.load_snapshot(str((FIXTURE / "snapshot" / chain["snapshot"]).resolve()), config)
    with pytest.raises(LedgerOracleError):  # apply_tx needs a ticked state
        oracle.apply_tx_detailed(state, b"\x80")
    ticked = oracle.tick(state)
    with pytest.raises(LedgerOracleError):  # a ticked state is not ticked again
        oracle.tick(ticked)
    with pytest.raises(LedgerOracleError):
        oracle.digests(ticked)  # no ExtLedgerState hash for a ticked state
    oracle.drop_state(state)
    with pytest.raises(LedgerOracleError):
        oracle.digests_detailed(state)


def test_image_is_pinned() -> None:
    """The local image is one of ``PINNED_IMAGES`` (README, "Pinned image")."""
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(f"ledger oracle image {DEFAULT_IMAGE} is not built")
    assert is_pinned(image_id(DEFAULT_IMAGE)), (
        f"{DEFAULT_IMAGE} is {image_id(DEFAULT_IMAGE)}: rebuild it reproducibly "
        "(infra/ledger-oracle/README.md, 'Pinned image')"
    )


def test_client_refuses_an_unpinned_image(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default command never runs an image whose ID is not pinned."""
    monkeypatch.delenv("VIBE_LEDGER_ORACLE_ALLOW_UNPINNED", raising=False)
    monkeypatch.setattr("vibe.tools.oracle.ledger.image_id", lambda _image: "sha256:" + "0" * 64)
    with pytest.raises(LedgerOracleError, match="not a pinned build"):
        SubprocessLedgerOracle()


def test_client_runs_the_checked_id_not_the_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    """``docker run`` gets the pinned ID that was checked, so a re-pointed tag cannot answer."""
    pinned = PINNED_IMAGES[0].manifest_digest
    monkeypatch.delenv("VIBE_LEDGER_ORACLE_ALLOW_UNPINNED", raising=False)
    monkeypatch.setattr("vibe.tools.oracle.ledger.image_id", lambda _image: pinned)
    started: list[list[str]] = []

    class _Proc:
        stdin = stdout = stderr = None

        def __init__(self, command, **_kw) -> None:
            started.append(list(command))

    # Replace the module's ``subprocess`` name only: patching ``subprocess.Popen``
    # itself would reach every thread of the test process.
    monkeypatch.setattr(
        "vibe.tools.oracle.ledger.subprocess", SimpleNamespace(Popen=_Proc, PIPE=subprocess.PIPE)
    )
    o = SubprocessLedgerOracle(image="some/tag:latest", mounts=["/x"])
    assert o.image_id == pinned
    assert started == [["docker", "run", "--rm", "-i", "--network", "none", "-v",
                        "/x:/x:ro", pinned, "serve"]]  # fmt: skip


def test_unpinned_output_is_never_frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    """``VIBE_LEDGER_ORACLE_ALLOW_UNPINNED`` answers questions but cannot write vectors."""
    with pytest.raises(LedgerOracleError, match="nothing is frozen"):
        require_freezable("sha256:" + "0" * 64)
    with pytest.raises(LedgerOracleError, match="nothing is frozen"):
        require_freezable(None)
    pin = PINNED_IMAGES[0]
    assert require_freezable(pin.manifest_digest) == pin.manifest_digest
    assert require_freezable(pin.config_digest) == pin.config_digest


def test_encode_reproduces_the_frozen_vectors(oracle: SubprocessLedgerOracle) -> None:
    assert encode_vectors.main(["--check", "--image", DEFAULT_IMAGE]) == 0


def test_n2c_decoders_reproduce_the_frozen_run(oracle: SubprocessLedgerOracle) -> None:
    assert n2c_vectors.main(["--check", "--image", DEFAULT_IMAGE]) == 0


def test_encode_fails_closed(oracle: SubprocessLedgerOracle) -> None:
    """Requests the encoder cannot answer raise; they never yield bytes."""
    with pytest.raises(LedgerOracleError):
        oracle.encode("no_such_type", 9, value={})
    with pytest.raises(LedgerOracleError):
        oracle.encode("blocks_made", 9, value={"not-a-hash": 1})
    with pytest.raises(LedgerOracleError):
        oracle.encode("blocks_made", 9, value_cbor=bytes.fromhex("a1"))
    with pytest.raises(LedgerOracleError):
        oracle.encode("blocks_made", 10_000, value={})
