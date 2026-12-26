"""ImmutableDB validation on the crash-cut corpus (:mod:`.validation_corpus`):
opening each broken copy of the Haskell-written preview chunks must leave
exactly the files and the tip Haskell's ``validateAndReopen`` leaves.

For every case and validation policy:

1. ``open_db`` gives the expected tip, and the directory holds exactly the
   expected files, byte for byte (truncated chunk and index files, rebuilt
   index files, removed later chunks).
2. Opening again with the same policy changes nothing (idempotence).
3. Appending the blocks after the tip again, then a stub block in the next
   chunk (so the run's last chunk is finalised, as Haskell's was when the
   files were taken), reproduces Haskell's files byte for byte for every
   chunk from the tip's on.

The two fixture runs are 00000-00001 (from genesis, both policies) and
30380-30382 (``VALIDATE_MOST_RECENT_CHUNK``; under ``VALIDATE_ALL_CHUNKS``
chunk 0 is missing, so Haskell removes everything, checked once).

The verified cases the integrity check decides run twice (every index, stray
and untouched case; the ``corrupt-byte`` and ``crash-before-indices`` block
families): with :func:`.validation_corpus.oracle_integrity` (true exactly on
the blocks Haskell wrote, the transcribed expectation) and with the Cardano
``nodeCheckIntegrity`` itself
(:func:`~vibe.cardano.storage.immutable_db.cardano_codec.cardano_check_integrity`
at preview's ``slotsPerKESPeriod``, m7.2.6b), which must give the same tip and
files on every case: Haskell's ``verifyBlockIntegrity`` is true on every block
it wrote and false on each corpus block with a changed KES-signature byte.
"""

from __future__ import annotations

import functools
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.network.block import ORIGIN
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db.cardano_codec import (
    CardanoDiskBlock,
    cardano_check_integrity,
)
from vibe.cardano.storage.immutable_db.impl import (
    ImmutableDbArgs,
    ImmutableDBImpl,
    integrity_unavailable,
    open_db,
)
from vibe.cardano.storage.immutable_db.types import ValidationPolicy

from .haskell_db import CONSECUTIVE_RUNS, PREVIEW_CHUNK_INFO
from .imm_db import StubAwareCodec, StubBlock, StubHeader, decoded_fixture_blocks
from .validation_corpus import (
    BLOCK_FAMILIES,
    CHUNK_SLOTS,
    EXTS,
    INDEX_FAMILIES,
    STRAY_FAMILIES,
    Case,
    block_cases,
    fixture_chunk,
    haskell_outcome,
    index_case,
    name,
    oracle_integrity,
    stray_case,
    untouched_case,
)

pytestmark = pytest.mark.conformance

ALL = ValidationPolicy.VALIDATE_ALL_CHUNKS
MOST_RECENT = ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK
RUN_A, RUN_B = CONSECUTIVE_RUNS
POLICIES = {RUN_A: (ALL, MOST_RECENT), RUN_B: (MOST_RECENT,)}

PREVIEW_SLOTS_PER_KES_PERIOD = 129600
"""Preview's ``slotsPerKESPeriod`` (shelley-genesis.json)."""

_cardano_check = cardano_check_integrity(PREVIEW_SLOTS_PER_KES_PERIOD)


@functools.lru_cache(maxsize=4096)
def _cardano_check_raw(raw: bytes) -> bool:
    from vibe.cardano.storage.immutable_db.cardano_codec import decode_cardano_disk_block

    return _cardano_check(decode_cardano_disk_block(raw))


def cardano_integrity(blk: Any) -> bool:
    """The Cardano ``nodeCheckIntegrity``, cached per block's bytes."""
    return _cardano_check_raw(blk.raw)


INTEGRITY = {"oracle": oracle_integrity, "cardano": cardano_integrity}
"""The two checks the verified cases run with (module docstring)."""


@functools.cache
def decoded(chunk: int) -> tuple[CardanoDiskBlock, ...]:
    return tuple(decoded_fixture_blocks(chunk))


def write_dir(d: Path, files: dict[str, bytes]) -> None:
    d.mkdir(parents=True)
    for file_name, data in files.items():
        (d / file_name).write_bytes(data)


def read_dir(d: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in d.iterdir()}


def open_case(
    d: Path,
    policy: ValidationPolicy,
    fail_closed: bool,
    check_integrity: Callable[[Any], bool] | None = None,
) -> ImmutableDBImpl[Any, Any]:
    """Open ``d`` with the fail-closed check, the oracle check, or the
    ``check_integrity`` given (which overrides both).
    """
    if check_integrity is None:
        check_integrity = integrity_unavailable if fail_closed else oracle_integrity
    return open_db(
        ImmutableDbArgs(
            has_fs=io_has_fs(MountPoint(str(d))),
            chunk_info=PREVIEW_CHUNK_INFO,
            codec_config=StubAwareCodec(),
            check_integrity=check_integrity,
            validation_policy=policy,
            spawn=None,
        )
    )


def check_case(
    tmp_path: Path,
    case: Case,
    policy: ValidationPolicy,
    fail_closed: bool = False,
    integrity: str = "oracle",
) -> None:
    expected = haskell_outcome(case, policy, fail_closed)
    expected_tip = expected.tip_value()
    d = tmp_path / case.name
    write_dir(d, case.files)
    check = None if fail_closed else INTEGRITY[integrity]

    # 1. The tip and the files.
    db = open_case(d, policy, fail_closed, check)
    assert db.get_tip() == (ORIGIN if expected_tip is None else expected_tip), case.name
    db.close_db()
    after = read_dir(d)
    assert sorted(after) == sorted(expected.files), case.name
    for file_name, data in expected.files.items():
        assert after[file_name] == data, f"{case.name}: {file_name}"

    # 2. Idempotence: opening again changes nothing (checked while open; the
    # write handles opened on the tip's chunk write nothing).
    db = open_case(d, policy, fail_closed, check)
    assert db.get_tip() == (ORIGIN if expected_tip is None else expected_tip), case.name
    assert read_dir(d) == after, f"{case.name}: second open changed files"

    # 3. Re-append.
    run = case.run
    if expected.tip is None and run[0] != 0:
        # Appending from an empty DB to chunk 30380 would create the 30380
        # empty chunks before it, as Haskell would; not worth the files.
        db.close_db()
        shutil.rmtree(d)
        return
    tip_chunk, k = expected.tip if expected.tip is not None else (run[0], 0)
    for chunk in run:
        blocks = decoded(chunk)
        start = k if chunk == tip_chunk else (0 if chunk > tip_chunk else len(blocks))
        for blk in blocks[start:]:
            db.append_block(blk)
    stub_chunk = run[-1] + 1
    db.append_block(StubBlock(StubHeader(stub_chunk * CHUNK_SLOTS, 0, b"\x11" * 32)))
    db.close_db()
    final = read_dir(d)
    for chunk in run:
        for ext in EXTS:
            file_name = name(chunk, ext)
            want = (
                fixture_chunk(chunk).files[ext]
                if chunk >= tip_chunk
                else expected.files.get(file_name)
            )
            assert final.get(file_name) == want, f"{case.name}: re-append {file_name}"
    shutil.rmtree(d)


def _policy_id(p: ValidationPolicy) -> str:
    return "all" if p is ALL else "most-recent"


SLICE = 40
"""Blocks per test, so the sweep spreads over the test workers."""


def _slices(chunk: int) -> list[tuple[int, int]]:
    n = fixture_chunk(chunk).n
    return [(i, min(i + SLICE, n)) for i in range(0, n, SLICE)]


BLOCK_PARAMS = [
    (run, chunk, family, policy, blocks)
    for run in CONSECUTIVE_RUNS
    for chunk in run
    for family in BLOCK_FAMILIES
    for policy in POLICIES[run]
    for blocks in _slices(chunk)
]


@pytest.mark.parametrize(
    ("run", "chunk", "family", "policy", "blocks"),
    BLOCK_PARAMS,
    ids=[f"{c:05d}-{f}-{_policy_id(p)}-{b[0]}" for _r, c, f, p, b in BLOCK_PARAMS],
)
def test_block_cases(
    tmp_path: Path,
    run: tuple[int, ...],
    chunk: int,
    family: str,
    policy: ValidationPolicy,
    blocks: tuple[int, int],
) -> None:
    """Every block of every fixture chunk: cut before it, cut inside it, a
    changed byte in it, and the three crash points of its append.
    """
    cases = list(block_cases(run, chunk, family))
    assert len(cases) == fixture_chunk(chunk).n
    for case in cases[blocks[0] : blocks[1]]:
        check_case(tmp_path, case, policy)


CHECKED_FAMILIES = ("corrupt-byte", "crash-before-indices")
"""The block families whose outcome depends on the integrity check: a block
whose CRC does not match its secondary entry, or that has no entry, is
checked (``checkEntries``, ImmutableDB/Impl/Parser.hs:123-157). In the other
families every kept block's CRC is confirmed by its entry or the block does
not decode, so the check is never asked."""

CARDANO_PARAMS = [p for p in BLOCK_PARAMS if p[2] in CHECKED_FAMILIES]


@pytest.mark.parametrize(
    ("run", "chunk", "family", "policy", "blocks"),
    CARDANO_PARAMS,
    ids=[f"{c:05d}-{f}-{_policy_id(p)}-{b[0]}" for _r, c, f, p, b in CARDANO_PARAMS],
)
def test_block_cases_with_the_cardano_check(
    tmp_path: Path,
    run: tuple[int, ...],
    chunk: int,
    family: str,
    policy: ValidationPolicy,
    blocks: tuple[int, int],
) -> None:
    """The families the check decides, with the Cardano ``nodeCheckIntegrity``
    (m7.2.6b): the same tip and files as with the oracle check, so it is true
    on every block Haskell wrote and false on each changed KES-signature byte.
    """
    for case in list(block_cases(run, chunk, family))[blocks[0] : blocks[1]]:
        check_case(tmp_path, case, policy, integrity="cardano")


def test_block_slices_cover_every_block() -> None:
    for chunk in (0, 1, 30380, 30381, 30382):
        covered = [i for lo, hi in _slices(chunk) for i in range(lo, hi)]
        assert covered == list(range(fixture_chunk(chunk).n))


FAIL_CLOSED_PARAMS = [
    (run, chunk, family, policy, blocks)
    for run in CONSECUTIVE_RUNS
    for chunk in run
    for family in ("crash-before-indices", "crash-before-primary")
    for policy in POLICIES[run]
    for blocks in _slices(chunk)
]


@pytest.mark.parametrize(
    ("run", "chunk", "family", "policy", "blocks"),
    FAIL_CLOSED_PARAMS,
    ids=[f"{c:05d}-{f}-{_policy_id(p)}-{b[0]}" for _r, c, f, p, b in FAIL_CLOSED_PARAMS],
)
def test_block_cases_fail_closed(
    tmp_path: Path,
    run: tuple[int, ...],
    chunk: int,
    family: str,
    policy: ValidationPolicy,
    blocks: tuple[int, int],
) -> None:
    """With the default fail-closed integrity check, a block written without
    its secondary entry is dropped (Haskell would verify and keep it); one
    with its entry is kept, as in Haskell.
    """
    cases = list(block_cases(run, chunk, family))
    for case in cases[blocks[0] : blocks[1]]:
        check_case(tmp_path, case, policy, fail_closed=True)


INDEX_PARAMS = [
    (run, chunk, policy, fail_closed)
    for run in CONSECUTIVE_RUNS
    for chunk in run
    for policy in POLICIES[run]
    for fail_closed in (False, True)
]


@pytest.mark.parametrize(
    ("run", "chunk", "policy", "fail_closed"),
    INDEX_PARAMS,
    ids=[
        f"{c:05d}-{_policy_id(p)}-{'fail-closed' if fc else 'verified'}"
        for _r, c, p, fc in INDEX_PARAMS
    ],
)
def test_index_and_chunk_file_cases(
    tmp_path: Path, run: tuple[int, ...], chunk: int, policy: ValidationPolicy, fail_closed: bool
) -> None:
    """Index files deleted, cut or changed, and the chunk file deleted; the
    verified ones with both integrity checks.
    """
    for family in INDEX_FAMILIES:
        for integrity in ("oracle",) if fail_closed else sorted(INTEGRITY):
            check_case(
                tmp_path / integrity,
                index_case(run, chunk, family),
                policy,
                fail_closed,
                integrity,
            )


STRAY_PARAMS = [(run, policy) for run in CONSECUTIVE_RUNS for policy in POLICIES[run]]


@pytest.mark.parametrize(
    ("run", "policy"),
    STRAY_PARAMS,
    ids=[f"{r[0]:05d}-{_policy_id(p)}" for r, p in STRAY_PARAMS],
)
def test_stray_later_chunk(tmp_path: Path, run: tuple[int, ...], policy: ValidationPolicy) -> None:
    """Files of a chunk after the run's last one are removed."""
    for family in STRAY_FAMILIES:
        for integrity in sorted(INTEGRITY):
            check_case(tmp_path / integrity, stray_case(run, family), policy, integrity=integrity)


@pytest.mark.parametrize(
    ("run", "policy"),
    [*STRAY_PARAMS, (RUN_B, ALL)],
    ids=[*(f"{r[0]:05d}-{_policy_id(p)}" for r, p in STRAY_PARAMS), "30380-all"],
)
def test_untouched(tmp_path: Path, run: tuple[int, ...], policy: ValidationPolicy) -> None:
    """Haskell's files as they are. Only the last chunk's primary index
    changes (unfinalised, as the most recent chunk); run 30380-30382 under
    ``VALIDATE_ALL_CHUNKS`` has no chunk 0, so nothing is valid.
    """
    case = untouched_case(run)
    outcome = haskell_outcome(case, policy)
    if run == RUN_B and policy is ALL:
        assert outcome.tip is None
        assert sorted(outcome.files) == [name(0, ext) for ext in EXTS]
    else:
        last = run[-1]
        assert outcome.tip == (last, fixture_chunk(last).n)
        changed = {f for f, data in outcome.files.items() if data != case.files[f]}
        assert changed == {name(last, "primary")}
    for integrity in sorted(INTEGRITY):
        check_case(tmp_path / integrity, case, policy, integrity=integrity)


# ---------------------------------------------------------------------------
# db-analyser 11.2.4 on the same copies (needs the Haskell oracle image)
# ---------------------------------------------------------------------------

PREVIEW_CONFIG = (
    Path(__file__).resolve().parents[5]
    / "infra"
    / "preview-deploy"
    / "haskell-preview"
    / "config"
    / "config.json"
)


def _oracle_cases() -> list[Case]:
    """Run 00000-00001 only (db-analyser streams from genesis): every
    block family at the first, a middle and the last block of each chunk,
    every index family, every stray family, and the untouched run.
    """
    cases: list[Case] = []
    for chunk in RUN_A:
        n = fixture_chunk(chunk).n
        for family in BLOCK_FAMILIES:
            all_cases = list(block_cases(RUN_A, chunk, family))
            cases += [all_cases[i] for i in sorted({0, n // 2, n - 1})]
        cases += [index_case(RUN_A, chunk, family) for family in INDEX_FAMILIES]
    cases += [stray_case(RUN_A, family) for family in STRAY_FAMILIES]
    cases.append(untouched_case(RUN_A))
    return cases


@pytest.mark.oracle
@pytest.mark.parametrize("policy", POLICIES[RUN_A], ids=_policy_id)
def test_db_analyser_repairs_as_we_do(tmp_path: Path, policy: ValidationPolicy) -> None:
    """db-analyser opens the ImmutableDB with Haskell's ``validateAndReopen``.
    On each broken copy it must leave our tip and our files; on each copy we
    repaired it must change nothing and report the same tip.

    db-analyser does not run the node's integrity check: it completes its
    ChainDB arguments with ``const True`` (``completeChainDbArgs ... (const
    True)``, ``Cardano/Tools/DBAnalyser/Run.hs:195-201``), which becomes
    ``immCheckIntegrity`` (``ChainDB/Impl/Args.hs:211``). So a block whose CRC
    does not match its secondary entry is kept, and a ``corrupt-byte`` block
    truncates the chunk at the next block (``ChunkErrHashMismatch``) or not
    at all when it is the chunk's last. Our copy is opened with the same
    accept-all check, not :func:`oracle_integrity`.
    """
    import hashlib
    import os

    from vibe.tools.oracle.toolbox import IMAGE_ENV, DockerOracleToolbox

    from .db_analyser import db_analyser_open

    if not os.environ.get(IMAGE_ENV):
        pytest.skip(
            f"needs the Haskell oracle image (set {IMAGE_ENV}; build or docker load "
            "infra/haskell-oracle): db-analyser 11.2.4 opens each copy"
        )
    toolbox = DockerOracleToolbox()
    if not toolbox.available():
        pytest.skip(f"Haskell oracle image {toolbox.image!r} not available")

    def digest(d: Path) -> dict[str, str]:
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in d.iterdir()}

    validate_all = policy is ALL
    for case in _oracle_cases():
        ours = tmp_path / case.name / "ours" / "immutable"
        theirs = tmp_path / case.name / "theirs" / "immutable"
        write_dir(ours, case.files)
        write_dir(theirs, case.files)
        # db-analyser's integrity check is ``const True`` (Run.hs:201).
        db = open_case(ours, policy, fail_closed=False, check_integrity=lambda _blk: True)
        tip = db.get_tip()
        db.close_db()
        want = None if tip is ORIGIN else (tip.slot_no, tip.hash.hex())

        # The broken copy, repaired by Haskell.
        their_tip, _ = db_analyser_open(toolbox, theirs.parent, PREVIEW_CONFIG, validate_all)
        assert their_tip == want, case.name
        assert digest(theirs) == digest(ours), case.name

        # Our repaired copy, opened by Haskell.
        before = digest(ours)
        again, _ = db_analyser_open(toolbox, ours.parent, PREVIEW_CONFIG, validate_all)
        assert again == want, case.name
        assert digest(ours) == before, case.name
