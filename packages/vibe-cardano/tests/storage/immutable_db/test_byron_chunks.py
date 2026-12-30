"""Byron chunks through ``ValidateAllChunks`` (m7.2.13b), against Haskell.

The oracle is the Haskell node itself:

* the preprod chunks ``00000``-``00003`` (every Byron block of preprod) as
  cardano-node 11.2.4 wrote them, with its secondary index;
* ``db-analyser --show-slot-block-no`` on those chunks (11.2.4): every
  block's number, slot and hash;
* ``db-analyser --db-validation validate-all-blocks --verbose`` (11.2.4) on
  3,598 corrupted copies (:mod:`.byron_corpus`): the trace, the tip and the
  files Haskell's ``validateAndReopen`` leaves.

Opening each copy here, with the same accept-all integrity check
db-analyser uses (``const True``, Cardano/Tools/DBAnalyser/Run.hs:195-201),
must leave the same tip and the same files byte for byte, and trace the
same validation events. A decode failure's payload (cborg's offset and
message inside ``ChunkErrRead``) is compared as "a read error at this block",
not as text: vibe's ``DecoderError`` texts are not Haskell's yet (gaps
"binary decoder failure texts" and "Byron failure texts",
docs/specs/gaps/serialization.md).

Haskell: ``parseChunkFile`` (ImmutableDB/Impl/Parser.hs:95-175) over
``decodeDisk ccfg`` with the Byron entry of the codec config
(``ByronCodecConfig``, Byron/Ledger/Config.hs:72-81; ``decodeDiskHfcBlock``,
Cardano/Node.hs:181-207).
"""

from __future__ import annotations

import functools
import gzip
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.network.block import ORIGIN, BlockHash, ChainHash
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db import chunks
from vibe.cardano.storage.immutable_db import types as t
from vibe.cardano.storage.immutable_db.api import Tip
from vibe.cardano.storage.immutable_db.cardano_codec import CardanoImmutableCodec
from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs, ImmutableDBImpl, open_db
from vibe.cardano.storage.immutable_db.parser import parse_chunk_file
from vibe.cardano.storage.immutable_db.types import ValidationPolicy
from vibe.cardano.storage.immutable_db.util import fs_path_chunk_file

from .byron_corpus import (
    CHUNKS,
    EPOCH_SLOTS,
    FIXTURE_DIR,
    PREPROD_CONFIG,
    PREPROD_K,
    ROWS,
    VECTORS,
    Mutation,
    digests,
    entries,
    file_changes,
    fixture_files,
    mutations,
    name,
    spans,
)
from .db_analyser import our_rows, parse_show_slot_block_no

pytestmark = pytest.mark.conformance

CHUNK_INFO = cardano_chunk_info(PREPROD_K)
CODEC = CardanoImmutableCodec(EPOCH_SLOTS)


def accept_all(_blk: object) -> bool:
    """db-analyser's integrity check, ``const True`` (Run.hs:195-201)."""
    return True


# ---------------------------------------------------------------------------
# The fixture
# ---------------------------------------------------------------------------


def readme_sha256() -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (FIXTURE_DIR / "README.md").read_text().splitlines():
        parts = line.split()
        if len(parts) == 2 and len(parts[0]) == 64 and "." in parts[1]:
            out[parts[1]] = parts[0]
    return out


def test_fixture_is_haskells() -> None:
    """The chunk triples are the bytes the README lists."""
    assert digests(fixture_files()) == readme_sha256()


def test_epoch_size_is_the_preprod_byron_genesis() -> None:
    """``kEpochSlots`` of the preprod Byron genesis is the epoch size the
    vectors were taken with (``configEpochSlots``, Byron/Ledger/Config.hs:77-81).
    """
    from vibe.cardano.node.protocol.byron import read_genesis

    genesis, _hash = read_genesis(str(PREPROD_CONFIG.parent / "byron-genesis.json"), None)
    assert genesis.epoch_slots == EPOCH_SLOTS == 21600


# ---------------------------------------------------------------------------
# Every block parses to Haskell's secondary entry
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("chunk", CHUNKS)
def test_parsed_entries_are_haskells(tmp_path: Path, chunk: int) -> None:
    """``parseChunkFile`` on Haskell's chunk: every block's entry (block and
    header offset, header size, CRC, header hash, slot or EBB epoch) is the
    one Haskell wrote, and the previous hashes chain.
    """
    for file_name, data in fixture_files().items():
        (tmp_path / file_name).write_bytes(data)
    want = entries(chunk)
    parsed, err = parse_chunk_file(
        CODEC,
        io_has_fs(MountPoint(str(tmp_path))),
        lambda _b: False,
        fs_path_chunk_file(chunk),
        [e.checksum for e in want],
    )
    assert err is None
    got = [s.entry for s, _ in parsed]
    assert len(got) == len(want)
    for i, (g, w) in enumerate(zip(got, want, strict=True)):
        is_ebb = isinstance(g.block_or_ebb, t.EBB)
        number = g.block_or_ebb.epoch if is_ebb else g.block_or_ebb.slot
        assert (
            g.block_offset,
            g.header_offset,
            g.header_size,
            g.checksum,
            g.header_hash,
            number,
        ) == (
            w.block_offset,
            w.header_offset,
            w.header_size,
            w.checksum,
            w.header_hash,
            w.block_or_ebb,
        ), (chunk, i)
        # Preprod's only EBB is the genesis EBB, the first block of chunk 0.
        assert is_ebb == (chunk == 0 and i == 0)
    for (_, prev), (summary, _) in zip(parsed[1:], parsed, strict=False):
        assert prev == BlockHash(summary.entry.header_hash)


def test_streamed_rows_are_db_analysers(tmp_path: Path) -> None:
    """Streaming the DB with ``GET_HEADER`` gives db-analyser's
    ``--show-slot-block-no`` rows: block number, slot and hash of all 46
    Byron blocks.
    """
    for file_name, data in fixture_files().items():
        (tmp_path / file_name).write_bytes(data)
    db = _open(tmp_path, ValidationPolicy.VALIDATE_ALL_CHUNKS)
    try:
        assert our_rows(db) == parse_show_slot_block_no(ROWS.read_text())
    finally:
        db.close_db()


def test_nested_ctxt_is_the_stored_block_size(tmp_path: Path) -> None:
    """``GET_NESTED_CTXT`` rebuilds a Byron block's context from its first two
    bytes and the stored block size from the secondary index
    (``readNestedCtxt``, ImmutableDB/Impl/Iterator.hs:706-716;
    ``reconstructNestedCtxt``, Byron/Node/Serialisation.hs:206-214), not
    the decoded header's ``byronHeaderBlockSizeHint`` the VolatileDB keeps:
    for every preprod block it is the tag of the stored envelope and the
    distance to the next block in Haskell's secondary index.
    """
    from vibe.cardano.storage.cardano_disk import CardanoNestedCtxt
    from vibe.cardano.storage.immutable_db.api import (
        BlockComponent,
        iterator_to_list,
        stream_all,
        tuple_component,
    )

    files = fixture_files()
    for file_name, data in files.items():
        (tmp_path / file_name).write_bytes(data)
    want = [
        CardanoNestedCtxt(files[name(c, "chunk")][s + 1], e - s)
        for c in CHUNKS
        for s, e in spans(c)
    ]
    db = _open(tmp_path, ValidationPolicy.VALIDATE_ALL_CHUNKS)
    try:
        got = iterator_to_list(
            stream_all(
                db, tuple_component(BlockComponent.GET_NESTED_CTXT, BlockComponent.GET_BLOCK_SIZE)
            )
        )
    finally:
        db.close_db()
    assert [ctxt for ctxt, _ in got] == want
    assert [size for _, size in got] == [c.block_size for c in want]
    assert {c.disk_tag for c in want} == {0, 1}


def test_without_the_epoch_size_byron_is_refused(tmp_path: Path) -> None:
    """With no Byron epoch size (none passed, none registered), opening a DB
    of Byron chunks stops before anything is truncated.
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import ByronBlockNotSupported

    files = fixture_files()
    for file_name, data in files.items():
        (tmp_path / file_name).write_bytes(data)
    with pytest.raises(ByronBlockNotSupported):
        open_db(
            ImmutableDbArgs(
                has_fs=io_has_fs(MountPoint(str(tmp_path))),
                chunk_info=CHUNK_INFO,
                codec_config=CardanoImmutableCodec(),
                check_integrity=accept_all,
                validation_policy=ValidationPolicy.VALIDATE_ALL_CHUNKS,
                spawn=None,
            )
        )
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == files


# ---------------------------------------------------------------------------
# db-analyser's repairs
# ---------------------------------------------------------------------------


def _open(d: Path, policy: ValidationPolicy, tracer: Any = None) -> ImmutableDBImpl[Any, Any]:
    return open_db(
        ImmutableDbArgs(
            has_fs=io_has_fs(MountPoint(str(d))),
            chunk_info=CHUNK_INFO,
            codec_config=CODEC,
            check_integrity=accept_all,
            validation_policy=policy,
            tracer=tracer,
            spawn=None,
        )
    )


def _show_hash(h: ChainHash) -> str:
    """``Show (ChainHash blk)`` with a hex ``HeaderHash``."""
    return f"(BlockHash {h.hash.hex()})" if isinstance(h, BlockHash) else "GenesisHash"


def _show_chunk_error(err: object) -> str:
    """``Show ChunkFileError``; a read error's payload is left out."""
    if isinstance(err, t.ChunkErrRead):
        return "(ChunkErrRead _)"
    if isinstance(err, t.ChunkErrHashMismatch):
        return f"(ChunkErrHashMismatch {err.prev_block_hash.hex()} {_show_hash(err.prev_hash)})"
    raise AssertionError(f"db-analyser's const True never gives {err!r}")


def _show_tip(tip: Tip) -> str:
    """``Show (Tip blk)`` (ImmutableDB/API.hs:276-281)."""
    ebb = "IsEBB" if tip.is_ebb else "IsNotEBB"
    return (
        f"(Tip {{tipSlotNo = SlotNo {tip.slot_no}, tipIsEBB = {ebb}, "
        f"tipBlockNo = BlockNo {tip.block_no}, tipHash = {tip.hash.hex()}}})"
    )


def show_event(ev: object) -> str | None:
    """Haskell's ``Show (TraceEvent blk)`` (ImmutableDB/Impl/Types.hs:112-142)
    for the validation events; ``None`` for the cache's.
    """
    match ev:
        case t.ChunkValidationEvent(event=inner):
            match inner:
                case t.StartedValidatingChunk(chunk=c, validate_to=to):
                    body = f"StartedValidatingChunk {c} {to}"
                case t.ValidatedChunk(chunk=c, validate_to=to):
                    body = f"ValidatedChunk {c} {to}"
                case t.InvalidChunkFile(chunk=c, error=err):
                    body = f"InvalidChunkFile {c} {_show_chunk_error(err)}"
                case _:
                    body = f"{type(inner).__name__} {inner.chunk}"  # type: ignore[attr-defined]
            return f"(ChunkValidationEvent ({body}))"
        case t.ChunkFileDoesntFit(expected=e, actual=a):
            return f"(ChunkFileDoesntFit {_show_hash(e)} {_show_hash(a)})"
        case t.NoValidLastLocation():
            return "NoValidLastLocation"
        case t.ValidatedLastLocation(chunk=c, tip=tip):
            assert isinstance(tip, Tip)
            return f"(ValidatedLastLocation {c} {_show_tip(tip)})"
    return None


_READ_PAYLOAD = re.compile(r"\(ChunkErrRead \(ReadFailed .*\)\)\)\)$")


def haskell_validation_events(events: list[str]) -> list[str]:
    """db-analyser's events up to the last location (dropping ``DBClosed``
    and later), with a read error's payload left out as in :func:`show_event`.
    """
    out: list[str] = []
    for e in events:
        out.append(_READ_PAYLOAD.sub("(ChunkErrRead _)))", e))
        if e == "NoValidLastLocation" or e.startswith("(ValidatedLastLocation "):
            break
    return out


@functools.cache
def vectors() -> dict[str, dict[str, Any]]:
    with gzip.open(VECTORS, "rt") as f:
        rows = [json.loads(line) for line in f]
    return {r["case"]: r for r in rows}


def _cases_by_block() -> Iterator[tuple[str, list[tuple[str, Mutation | None]]]]:
    yield "untouched", [("untouched", None)]
    by_block: dict[tuple[int, int], list[tuple[str, Mutation | None]]] = {}
    for m in mutations():
        i = next(
            i for i, (s, e) in enumerate(spans(m.chunk)) if s <= m.offset < e or m.offset == s
        )
        by_block.setdefault((m.chunk, i), []).append((m.id, m))
    for (chunk, i), cases in sorted(by_block.items()):
        yield f"chunk{chunk}-block{i}", cases


def _parts(
    groups: list[tuple[str, list[tuple[str, Mutation | None]]]],
) -> Iterator[tuple[str, list[tuple[str, Mutation | None]]]]:
    """Each block's cases in parts of at most :data:`MAX_GROUP` (ids ``...-partK``)."""
    for group, cases in groups:
        if len(cases) <= MAX_GROUP:
            yield group, cases
        else:
            for k, j in enumerate(range(0, len(cases), MAX_GROUP)):
                yield f"{group}-part{k}", cases[j : j + MAX_GROUP]


#: The most cases one parametrized test runs. Each case opens a copy of the chunks with
#: ``ValidateAllChunks`` (27 to 70 ms on the local machine); chunk 0's block 2 alone has
#: 2114 mutations, which as one test took 58 s against the suite's 60 s timeout. Every
#: case still runs, in parts of at most this many.
MAX_GROUP = 100

#: The corpus by block, whole (``test_byron_hard_fork_codec.py`` samples it by name).
BLOCK_GROUPS = list(_cases_by_block())
#: The parametrized groups: every case of :data:`BLOCK_GROUPS`, in parts.
CASE_GROUPS = list(_parts(BLOCK_GROUPS))


def test_every_vector_is_a_corpus_case() -> None:
    """The vectors and the corpus have the same cases (no stale capture)."""
    ids = {cid for _, cases in CASE_GROUPS for cid, _ in cases}
    assert ids == set(vectors())
    assert len(ids) == 3599


@pytest.mark.parametrize("group", CASE_GROUPS, ids=[g for g, _ in CASE_GROUPS])
def test_validate_all_repairs_as_db_analyser(
    tmp_path: Path,
    group: tuple[str, list[tuple[str, Mutation | None]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each corrupted copy, opened with ``ValidateAllChunks``, leaves
    db-analyser's tip and files and traces its validation events.

    The release db-analyser is built without the ``asserts`` flag, so its
    chunk assertions are off (``assertSameChunk``, Chunks/Internal.hs:254-265).
    Two cases need that: a bump in a main block's epoch (``bump-0-299``,
    ``bump-0-924``) moves the block's slot into chunk 1 while it stays in
    chunk 0's file; Haskell keeps it (the CRC differs, ``const True``
    passes it) and rebuilds the primary index over the out-of-chunk slot.
    """
    monkeypatch.setattr(chunks, "ENABLE_ASSERTIONS", False)
    _, cases = group
    base = fixture_files()
    base_digests = digests(base)
    for case_id, mutation in cases:
        want = vectors()[case_id]
        d = tmp_path / case_id
        d.mkdir()
        for file_name, data in (base if mutation is None else mutation.apply(base)).items():
            (d / file_name).write_bytes(data)
        events: list[object] = []
        db = _open(d, ValidationPolicy.VALIDATE_ALL_CHUNKS, events.append)
        tip = db.get_tip()
        db.close_db()
        shown = [s for s in map(show_event, events) if s is not None]
        assert shown == haskell_validation_events(want["events"]), case_id
        left = file_changes(base_digests, {p.name: p.read_bytes() for p in d.iterdir()})
        assert left == {"changed": want["changed"], "removed": want["removed"]}, case_id
        if want["tip"] is not None:
            # ``Show (Point blk)`` of ``tipToPoint`` (Run.hs:263-264).
            assert want["tip"] == (
                "Point Origin"
                if tip is ORIGIN
                else f"Point (At (Block {{blockPointSlot = SlotNo {tip.slot_no}, "
                f"blockPointHash = {tip.hash.hex()}}}))"
            ), case_id


def test_untouched_open_rewrites_only_the_last_primary() -> None:
    """Haskell's open of the untouched chunks rewrites only the last chunk's
    primary index (unfinalised, as the chunk being appended to is), the only
    file it changes; the replay above checks we do the same.
    """
    want = vectors()["untouched"]
    assert want["changed"].keys() == {name(3, "primary")}
    assert want["removed"] == []


_DESERIALISE_FAILURE = re.compile(r'\(DeserialiseFailure (\d+) "(.*)"\)\)\)\)\)\)$')


def test_key_and_signature_failure_texts_are_haskells() -> None:
    """Where a Byron verification key or signature has the wrong length,
    cardano-crypto's text and the offset are the 11.2.4 node's: ``error: xprv
    needs to be 64 bytes: got N bytes`` (``CC.xpub``, VerificationKey.hs:96-97)
    and ``error: xsignature needs to be 64 bytes: got N bytes``
    (``CC.xsignature``, Signature.hs:129-130), as db-analyser traced them.

    Twelve corpus cases reach those checks here. In the other cases with a
    cardano-crypto text in Haskell's trace, the bumped byte is a length head,
    so the block is no longer one well-formed CBOR item and vibe's framing
    (``disk_block_size``) stops at the same block before the decoder runs
    (gap "ImmutableDB block codec is a temporary adapter",
    docs/specs/gaps/storage.md).
    """
    from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure
    from vibe.cardano.storage.cardano_disk import cbor_item_end, decode_cardano_disk_block

    base = fixture_files()
    matched: list[str] = []
    for m in mutations():
        events = [e for e in vectors()[m.id]["events"] if "(ChunkErrRead " in e]
        hit = _DESERIALISE_FAILURE.search(events[0]) if events else None
        if hit is None or not hit.group(2).startswith("error: x"):
            continue
        data = m.apply(base)[name(m.chunk, "chunk")]
        start = next(s for s, e in spans(m.chunk) if s <= m.offset < e)
        with pytest.raises(Exception) as exc:  # noqa: PT011 - any decoder failure
            decode_cardano_disk_block(
                data[start : cbor_item_end(data, start)], byron_epoch_slots=EPOCH_SLOTS
            )
        err = exc.value
        if isinstance(err, DecoderErrorDeserialiseFailure) and err.message.startswith("error: x"):
            assert (err.offset, err.message) == (int(hit.group(1)), hit.group(2)), m.id
            matched.append(hit.group(2).split(":")[1].strip())
    assert len(matched) == 12
    assert set(matched) == {"xprv needs to be 64 bytes", "xsignature needs to be 64 bytes"}
