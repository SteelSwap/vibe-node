"""The M7.0.11c live devnet chain through ``ValidateAllChunks``, against Haskell:
the held "db-analyser validate-all-blocks cross-check of the block chain"
(M7.0.11c, VNODE-748).

The oracle is the Haskell node itself:

* node 1's ImmutableDB from M7.0.11c's two-node capture (32 chunks, 45 Conway
  blocks, 20 with a transaction) as cardano-node 11.2.4 wrote it
  (``tests/conformance/vectors/block/devnet-live-chain``);
* ``db-analyser --show-slot-block-no`` on it (11.2.4): every block's number,
  slot and hash;
* ``db-analyser --db-validation validate-all-blocks --verbose`` (11.2.4) on the
  chain and on 2,105 damaged copies (:mod:`.conway_live_corpus`): the trace,
  the tip and the files Haskell's ``validateAndReopen`` leaves.

Opening each copy here, with the same accept-all integrity check db-analyser
uses (``const True``, Cardano/Tools/DBAnalyser/Run.hs:195-201), must leave the
same tip and the same files byte for byte, and trace the same validation
events. vibe agrees on 2,061 of the 2,106 cases. It differs on the 45 whose
bumped byte turns a block's era tag 7 into 8 (Dijkstra): a registered
divergence (M7.0.11c, VNODE-748, owned by M7.1.7), replayed apart by
``test_era_tag_bumps_to_dijkstra_as_db_analyser``.

Haskell: ``parseChunkFile`` (ImmutableDB/Impl/Parser.hs:95-175) over
``decodeDisk ccfg`` (``decodeDiskHfcBlock``, Cardano/Node.hs:181-207: each
Shelley-based era's decoder at its ``eraProtVerLow``), and the index
reconstruction of ``validateChunk`` (ImmutableDB/Impl/Validation.hs).
"""

from __future__ import annotations

import functools
import gzip
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.network.block import ORIGIN
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db import chunks
from vibe.cardano.storage.immutable_db.cardano_codec import CardanoImmutableCodec
from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs, ImmutableDBImpl, open_db
from vibe.cardano.storage.immutable_db.types import ValidationPolicy

from .conway_live_corpus import (
    CHAIN_DIR,
    DEVNET_K,
    EPOCH_SLOTS,
    META,
    REPO,
    ROWS,
    VECTORS,
    Mutation,
    block_of,
    digests,
    file_changes,
    fixture_files,
    mutations,
    name,
    spans,
)
from .db_analyser import our_rows, parse_show_slot_block_no
from .validation_trace import haskell_validation_events, show_event

pytestmark = pytest.mark.conformance

CHUNK_INFO = cardano_chunk_info(DEVNET_K)
CODEC = CardanoImmutableCodec(EPOCH_SLOTS)


def accept_all(_blk: object) -> bool:
    """db-analyser's integrity check, ``const True`` (Run.hs:195-201)."""
    return True


def _open(d: Path, tracer: Any = None) -> ImmutableDBImpl[Any, Any]:
    return open_db(
        ImmutableDbArgs(
            has_fs=io_has_fs(MountPoint(str(d))),
            chunk_info=CHUNK_INFO,
            codec_config=CODEC,
            check_integrity=accept_all,
            validation_policy=ValidationPolicy.VALIDATE_ALL_CHUNKS,
            tracer=tracer,
            spawn=None,
        )
    )


def _write(d: Path, files: dict[str, bytes]) -> None:
    d.mkdir()
    for file_name, data in files.items():
        (d / file_name).write_bytes(data)


@functools.cache
def meta() -> dict[str, Any]:
    return json.loads(META.read_text())


@functools.cache
def vectors() -> dict[str, dict[str, Any]]:
    with gzip.open(VECTORS, "rt") as f:
        rows = [json.loads(line) for line in f]
    return {r["case"]: r for r in rows}


# ---------------------------------------------------------------------------
# The inputs are the capture's
# ---------------------------------------------------------------------------


def test_inputs_are_the_captured_chain() -> None:
    """The chain files and configuration are the bytes the capture read, and
    the chunk size is the devnet Byron genesis's ``kEpochSlots``.
    """
    import hashlib

    for rel, sha in meta()["inputs_sha256"].items():
        assert hashlib.sha256((REPO / rel).read_bytes()).hexdigest() == sha, rel
    genesis = json.loads((CHAIN_DIR / "env/byron-genesis.json").read_text())
    assert 10 * genesis["protocolConsts"]["k"] == EPOCH_SLOTS == 50


def test_streamed_rows_are_db_analysers(tmp_path: Path) -> None:
    """Streaming the untouched chain gives db-analyser's ``--show-slot-block-no``
    rows: block number, slot and hash of all 45 blocks, and db-analyser's tip.
    """
    files = fixture_files()
    _write(tmp_path / "db", files)
    db = _open(tmp_path / "db")
    try:
        rows = our_rows(db)
        tip = db.get_tip()
    finally:
        db.close_db()
    # Like Haskell's open of the same files, vibe's ``ValidateAllChunks`` open
    # changes none of them.
    assert {p.name: p.read_bytes() for p in (tmp_path / "db").iterdir()} == files
    want = parse_show_slot_block_no(ROWS.read_text())
    assert len(want) == 45
    assert rows == want
    assert vectors()["untouched"]["tip"] == (
        f"Point (At (Block {{blockPointSlot = SlotNo {tip.slot_no}, "
        f"blockPointHash = {tip.hash.hex()}}}))"
    )


# ---------------------------------------------------------------------------
# db-analyser's repairs
# ---------------------------------------------------------------------------


def _open_failed(want: dict[str, Any]) -> bool:
    """True when db-analyser's open itself failed: its trace never reached the
    last location (``ValidatedLastLocation`` or ``NoValidLastLocation``).
    """
    return not any(
        e == "NoValidLastLocation" or e.startswith("(ValidatedLastLocation ")
        for e in want["events"]
    )


def test_four_opens_fail_as_haskells() -> None:
    """Exactly four of Haskell's opens fail, each with ``reconstructPrimaryIndex``'s
    error; every other failing run failed after the open, in the stream.
    """
    failed = {c: r["failure"] for c, r in vectors().items() if _open_failed(r)}
    assert set(failed.values()) == {"blocks have non-increasing slot numbers"}
    assert len(failed) == 4
    assert all(r["rc"] == 1 for c, r in vectors().items() if c in failed)


def _cases_by_group() -> Iterator[tuple[str, list[tuple[str, Mutation | None]]]]:
    yield "untouched", [("untouched", None)]
    groups: dict[str, list[tuple[str, Mutation | None]]] = {}
    for m in mutations():
        at = block_of(m)
        key = f"chunk{at[0]}-block{at[1]}" if at is not None else f"index-chunk{m.chunk}"
        if m.kind == "rm" and m.ext == "chunk":
            key = f"rm-chunk{m.chunk}"
        groups.setdefault(key, []).append((m.id, m))
    yield from sorted(groups.items())


def _parts(
    groups: Iterator[tuple[str, list[tuple[str, Mutation | None]]]],
) -> Iterator[tuple[str, list[tuple[str, Mutation | None]]]]:
    """Each group's cases in parts of at most :data:`MAX_GROUP` (ids ``...-partK``),
    as ``test_byron_chunks.py`` does.
    """
    for group, cases in groups:
        if len(cases) <= MAX_GROUP:
            yield group, cases
        else:
            for k, j in enumerate(range(0, len(cases), MAX_GROUP)):
                yield f"{group}-part{k}", cases[j : j + MAX_GROUP]


#: The most cases one parametrized test runs. Each case writes a copy of the 96
#: files and opens it with ``ValidateAllChunks``: about 25 ms alone on the local
#: machine, most of it file-system work (writing the copy, mapping its freshly
#: written chunk files, deleting the chunks the repair drops), which other test
#: workers doing the same slow down about eightfold or more. Chunk 3's block 0,
#: the block swept byte by byte, has 1,165 cases: as one test it took 26 to 37 s
#: alone and 92 to 100 s with eight xdist workers, past the suite's 60 s timeout
#: (VNODE-810). In parts of 30 (every other group has at most 26 cases and stays
#: whole) a part takes at most about 2 s alone and 18 s with eight workers. Every
#: case still runs.
MAX_GROUP = 30

CASE_GROUPS = list(_parts(_cases_by_group()))


def test_every_vector_is_a_corpus_case() -> None:
    """The vectors and the corpus have the same cases (no stale capture)."""
    ids = {cid for _, cases in CASE_GROUPS for cid, _ in cases}
    assert ids == set(vectors())
    assert len(ids) == meta()["cases"] == 2106


def is_era_tag_bump_to_dijkstra(m: Mutation) -> bool:
    """A bump of a block's era tag from 7 (Conway) to 8 (Dijkstra): the byte
    after the stored block's two-element CBOR array header, ``[era, block]``.
    """
    if m.kind != "bump" or m.ext != "chunk":
        return False
    starts = {s for s, _ in spans(m.chunk)}
    return m.offset - 1 in starts and fixture_files()[name(m.chunk, "chunk")][m.offset] == 7


ERA_TAG_BUMPS = sorted(m.id for m in mutations() if is_era_tag_bump_to_dijkstra(m))


def test_era_tag_bumps_are_one_per_block() -> None:
    """The Dijkstra-tag cases are exactly one per stored block: 45."""
    assert len(ERA_TAG_BUMPS) == 45


def _no_chunk_assertions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the chunk layer as db-analyser's release build does.

    Haskell compiles ``assertSameChunk`` (Chunks/Internal.hs:254-265) to ``id``
    unless ``ENABLE_ASSERTIONS`` is defined, and only ouroboros-consensus's
    ``asserts`` flag defines it (``flag asserts``, default False,
    ouroboros-consensus.cabal:34-37; ``cpp-options: -DENABLE_ASSERTIONS``,
    line 67). The 11.2.4 db-analyser that answered is a release build, so its
    ``NotSameChunk`` never fires: with vibe's chunk assertions on (the package
    conftest's default), 39 bumps that move a block's slot out of its chunk
    would raise ``NotSameChunk`` in ``reconstruct_primary_index`` where Haskell's
    open completes. ``test_byron_chunks.py`` does the same.
    """
    monkeypatch.setattr(chunks, "ENABLE_ASSERTIONS", False)


def _replay(
    tmp_path: Path,
    base: dict[str, bytes],
    base_digests: dict[str, str],
    case_id: str,
    mutation: Mutation | None,
) -> None:
    """One copy, opened with ``ValidateAllChunks``, against db-analyser's answer
    (``base_digests`` is ``digests(base)``).
    """
    want = vectors()[case_id]
    d = tmp_path / case_id
    _write(d, base if mutation is None else mutation.apply(base))
    events: list[object] = []
    if _open_failed(want):
        # Haskell's open stopped with an ``error`` (four slot bumps:
        # ``reconstructPrimaryIndex``'s "blocks have non-increasing slot
        # numbers", Validation.hs:555-572) after rewriting the secondary index.
        with pytest.raises(RuntimeError) as exc:
            _open(d, events.append)
        assert str(exc.value) == want["failure"], case_id
        tip = None
    else:
        db = _open(d, events.append)
        tip = db.get_tip()
        db.close_db()
    shown = [s for s in map(show_event, events) if s is not None]
    assert shown == haskell_validation_events(want["events"]), case_id
    left = file_changes(base_digests, {p.name: p.read_bytes() for p in d.iterdir()})
    assert left == {"changed": want["changed"], "removed": want["removed"]}, case_id
    if want["tip"] is not None:
        assert tip is not None, case_id
        # ``Show (Point blk)`` of ``tipToPoint`` (Run.hs:263-264). Without the
        # line, db-analyser failed after the open, in ``--show-slot-block-no``'s
        # stream (a bumped slot names a chunk file that does not exist, or the
        # slots stop increasing): the open, its trace and its files are complete.
        assert want["tip"] == (
            "Point Origin"
            if tip is ORIGIN
            else f"Point (At (Block {{blockPointSlot = SlotNo {tip.slot_no}, "
            f"blockPointHash = {tip.hash.hex()}}}))"
        ), case_id


@pytest.mark.parametrize("group", CASE_GROUPS, ids=[g for g, _ in CASE_GROUPS])
def test_validate_all_repairs_as_db_analyser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    group: tuple[str, list[tuple[str, Mutation | None]]],
) -> None:
    """Each damaged copy but the 45 Dijkstra-tag ones, opened with
    ``ValidateAllChunks``, leaves db-analyser's tip and files and traces its
    validation events: 2,061 cases.
    """
    _no_chunk_assertions(monkeypatch)
    _, cases = group
    base = fixture_files()
    base_digests = digests(base)
    tags = set(ERA_TAG_BUMPS)
    for case_id, mutation in cases:
        if case_id not in tags:
            _replay(tmp_path, base, base_digests, case_id, mutation)


def test_era_tag_bumps_to_dijkstra_as_db_analyser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 45 copies whose bumped byte turns a block's era tag 7 into 8.

    Haskell's ``decodeDisk`` runs the Dijkstra block decoder, which fails at the
    end of the header ("expected list len or indef"), so ``InvalidChunkFile ..
    ChunkErrRead`` truncates the chunk before that block. vibe's
    ``storage/cardano_disk`` adapter reads a tag-8 block by its envelope and
    header only and keeps it (gap "ImmutableDB block codec is a temporary
    adapter", docs/specs/gaps/storage.md). A registered divergence
    (``divergences/serialization.toml``): M7.1.7's removal of the adapter must
    turn all 45 into agreements, and this test then passes.
    """
    _no_chunk_assertions(monkeypatch)
    base = fixture_files()
    base_digests = digests(base)
    by_id = {m.id: m for m in mutations()}
    for case_id in ERA_TAG_BUMPS:
        _replay(tmp_path, base, base_digests, case_id, by_id[case_id])


def test_untouched_open_changes_nothing() -> None:
    """Haskell's open of the untouched chain changes no file (the node closed it
    cleanly, so the last chunk's primary index is already as an open leaves it);
    ``test_streamed_rows_are_db_analysers`` checks vibe's open does the same. Each of the 20 damaged or
    deleted index files is rewritten to the bytes Haskell first wrote
    (``RewritePrimaryIndex``, ``RewriteSecondaryIndex``), so those copies end
    with no file changed either.
    """
    rows = vectors()
    unchanged = {c for c, r in rows.items() if not r["changed"] and not r["removed"]}
    index = {m.id for m in mutations() if m.ext != "chunk"}
    assert unchanged == {"untouched"} | index
    assert len(index) == 20
