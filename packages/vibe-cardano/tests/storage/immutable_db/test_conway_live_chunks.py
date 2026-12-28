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
events. That per-case replay is held (see the note before
``test_untouched_open_changes_nothing``): vibe agrees on 2,061 cases and
differs on the 45 Dijkstra-tag ones, reported verdict-level. Committed here:
the frozen answers with their record, the untouched chain's rows, tip and
files, and the corpus checks.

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

from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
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
    fixture_files,
    mutations,
)
from .db_analyser import our_rows, parse_show_slot_block_no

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


CASE_GROUPS = list(_cases_by_group())


def test_every_vector_is_a_corpus_case() -> None:
    """The vectors and the corpus have the same cases (no stale capture)."""
    ids = {cid for _, cases in CASE_GROUPS for cid, _ in cases}
    assert ids == set(vectors())
    assert len(ids) == meta()["cases"] == 2106


# The per-case replay (each copy opened with ``ValidateAllChunks`` must leave
# db-analyser's trace, tip and files) is held: vibe agrees on 2,061 of the 2,106
# cases and differs on the 45 whose bumped byte turns the era tag 7 into 8
# (Dijkstra). Haskell's ``decodeDisk`` runs the Dijkstra block decoder, which
# fails at the end of the header ("expected list len or indef"), so the chunk is
# truncated before that block; vibe's storage adapter reads a tag-8 block by its
# envelope and header only (gap "ImmutableDB block codec is a temporary adapter",
# docs/specs/gaps/storage.md) and keeps it. Reported verdict-level (M7.0.11c,
# VNODE-748); the replay lands with that divergence's registry entry.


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
