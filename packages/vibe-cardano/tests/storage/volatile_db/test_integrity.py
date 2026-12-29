"""The Cardano ``volCheckIntegrity`` (``nodeCheckIntegrity``) and the VolatileDB's
``ValidateAll`` open over it (m7.2.6b).

Since M7.6.9d the check is the one ``node_check_integrity`` over the
``HardForkBlock`` that the HFC codec decodes (``HardForkVolatileCodec``, the
codec ``open_chain_db`` gives the VolatileDB); the legacy disk-block adapter
``cardano_check_integrity`` decodes into the same block and calls it, so it
gives the same verdicts (checked over the relay's file).

Haskell (ouroboros-consensus 88ae3dbc): ``nodeCheckIntegrity`` of the hard
fork block (HardFork/Combinator/Node/InitStorage.hs:32-41), Shelley's
``verifyBlockIntegrity spkp`` (Shelley/Node/Common.hs:113-114,
Shelley/Ledger/Integrity.hs:15-22); ``parseBlockFile`` keeps a block under
``ValidateAll`` only when the check passes and otherwise stops at it with
``BlockCorruptedErr hash`` at the block's offset (VolatileDB/Impl/Parser.hs:98-107),
which ``mkOpenStateHelper`` turns into ``Truncate`` (Impl/State.hs:415, 440-450);
``GetVerifiedBlock`` throws ``CorruptBlockError`` (VolatileDB/Impl.hs:308-314).

Evidence:

* **Haskell-adopted blocks**: ``blocks-6.dat`` is a file an 11.2.4 preview
  relay wrote. The relay validated each header (KES signature included)
  before fetching, and block-fetch checks ``blockMatchesHeader`` before the
  block is added, so Haskell's ``verifyBlockIntegrity`` is true on all 774.
* **Flipped KES-signature byte** and **swapped body**: the KES signature no
  longer verifies, or the body no longer has the header's body hash, so
  Haskell's check is false (the live verdict on the same kinds of change is
  the ``block_integrity`` oracle op,
  ``tests/conformance/consensus/test_block_integrity_oracle.py``).
* **Bodies the era decoder rejects**: the frozen 11.2.4 decoder verdicts
  (``tests/ledger/eras/golden/block_body.oracle.jsonl``, m7.1.12a). A row
  Haskell fails to decode never reaches the check in Haskell (it truncates
  as ``BlockReadErr`` at the same offset); a row Haskell throws on (IsValid
  indices not ascending) throws out of the open.
"""

from __future__ import annotations

import functools
import hashlib
import json
import time
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import ERA_NAMES, UnsupportedEra
from vibe.cardano.consensus.hardfork.combinator.init_storage import (
    CardanoStorageConfig,
    node_check_integrity,
)
from vibe.cardano.ledger.eras.alonzo.block_body import AlignedValidFlagsError
from vibe.cardano.serialization import cardano_block as cb
from vibe.cardano.storage.fs.api import MountPoint, mk_fs_path
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db.api import BlockComponent
from vibe.cardano.storage.volatile_db.api import CorruptBlockError
from vibe.cardano.storage.volatile_db.cardano_codec import (
    cardano_check_integrity,
    decode_cardano_disk_block,
)
from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs, open_db
from vibe.cardano.storage.volatile_db.types import (
    BlockCorruptedErr,
    BlockValidationPolicy,
    Truncate,
)

from .fixture import EXPECTED_NAME, copy_fixture, fixture_bytes, independent_blocks

pytestmark = pytest.mark.golden

#: Preview's ``slotsPerKESPeriod`` (shelley-genesis.json).
SPKP = 129600
#: ``slotsPerKESPeriod`` of the ledger's test globals (Core/Utils.hs:42).
TEST_SPKP = 20

DATA = fixture_bytes()
EXPECTED, _ = independent_blocks(DATA)
PATH = mk_fs_path([EXPECTED_NAME])
CODEC = HardForkVolatileCodec()


def check_of(spkp: int, byron: Any = None) -> Any:
    """``nodeCheckIntegrity (configStorage cfg)``, as ``open_chain_db`` passes it."""
    return functools.partial(node_check_integrity, CardanoStorageConfig(spkp, byron))


CHECK = check_of(SPKP)

REPO = Path(__file__).resolve().parents[5]
DISK = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
BODY_VECTORS = Path(__file__).resolve().parents[2] / "ledger/eras/golden/block_body.oracle.jsonl"

needs_goldens = pytest.mark.skipif(
    not DISK.is_dir(), reason="vendor/ouroboros-consensus is not checked out"
)


def _raw(i: int) -> bytes:
    b = EXPECTED[i]
    return DATA[b.offset : b.offset + b.size]


def _block(i: int):
    return CODEC.decode_disk(_raw(i))


def open_dir(
    directory: Path,
    *,
    check_integrity: Any = CHECK,
    policy: BlockValidationPolicy = BlockValidationPolicy.NO_VALIDATION,
    tracer: Any = None,
) -> Any:
    """The VolatileDB with ``open_chain_db``'s codec and check (``completeChainDbArgs``)."""
    return open_db(
        VolatileDbArgs(
            check_integrity=check_integrity,
            codec=CODEC,
            has_fs=io_has_fs(MountPoint(str(directory))),
            tracer=tracer,
            validation_policy=policy,
        )
    )


def _open(tmp: Path, data: bytes, policy: BlockValidationPolicy):
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / EXPECTED_NAME).write_bytes(data)
    events: list[object] = []
    db = open_dir(tmp, check_integrity=CHECK, policy=policy, tracer=events.append)
    return db, events, (tmp / EXPECTED_NAME).read_bytes()


def _hashes(db) -> set[bytes]:
    return set(db._env.state.rev_map)


def _disk(tag: int, era_block: bytes) -> bytes:
    """``[tag, era_block]`` over the era block's own bytes (``prependTag``)."""
    assert tag < 24
    return b"\x82" + bytes([tag]) + era_block


def _split(raw: bytes) -> tuple[int, bytes, list[bytes]]:
    """A Shelley-based disk block's tag, header bytes and body segments."""
    import cbor2

    tag, era_block = cbor2.loads(raw)
    return tag, cbor2.dumps(era_block[0]), [cbor2.dumps(s) for s in era_block[1:]]


# ---------------------------------------------------------------------------
# The Haskell-adopted file
# ---------------------------------------------------------------------------


def test_every_haskell_adopted_block_passes() -> None:
    """``verifyBlockIntegrity`` is true on every block the 11.2.4 relay stored,
    through the HFC block and through the legacy adapter.
    """
    assert len(EXPECTED) == 774
    assert all(CHECK(_block(i)) for i in range(len(EXPECTED)))
    adapter = cardano_check_integrity(SPKP)
    assert all(adapter(decode_cardano_disk_block(_raw(i))) for i in range(len(EXPECTED)))


def test_validate_all_keeps_the_haskell_file(tmp_path: Path) -> None:
    """``ValidateAll`` over the relay's file: no trace, the file unchanged, all 774 blocks."""
    copy_fixture(tmp_path)
    events: list[object] = []
    db = open_dir(
        tmp_path,
        check_integrity=CHECK,
        policy=BlockValidationPolicy.VALIDATE_ALL,
        tracer=events.append,
    )
    assert events == []
    assert (tmp_path / EXPECTED_NAME).read_bytes() == DATA
    assert _hashes(db) == {b.hash for b in EXPECTED}
    db.close_db()


# ---------------------------------------------------------------------------
# Corrupt blocks: a flipped signature byte, a swapped body
# ---------------------------------------------------------------------------


def _flip_signature(i: int) -> tuple[bytes, bytes]:
    """Block ``i``'s last header byte (inside the KES signature) flipped."""
    b = EXPECTED[i]
    pos = b.offset + b.header_offset + b.header_size - 1
    data = DATA[:pos] + bytes([DATA[pos] ^ 0x01]) + DATA[pos + 1 :]
    header = data[b.offset + b.header_offset : b.offset + b.header_offset + b.header_size]
    return data, hashlib.blake2b(header, digest_size=32).digest()


@pytest.mark.parametrize("i", [0, 386, 773])
def test_a_flipped_signature_fails_the_check(i: int) -> None:
    data, _ = _flip_signature(i)
    b = EXPECTED[i]
    assert not CHECK(CODEC.decode_disk(data[b.offset : b.offset + b.size]))
    assert not cardano_check_integrity(SPKP)(
        decode_cardano_disk_block(data[b.offset : b.offset + b.size])
    )


def _swapped_pair() -> tuple[int, bytes]:
    """Block ``i``'s header with block ``i + 1``'s body, for the first pair
    whose body segments differ; as one disk block.
    """
    for i in range(len(EXPECTED) - 1):
        tag, header, body = _split(_raw(i))
        _tag, _h, other = _split(_raw(i + 1))
        if body != other:
            head = bytes([0x80 | (1 + len(other))])
            return i, _disk(tag, head + header + b"".join(other))
    raise AssertionError("no pair with different bodies")


def test_a_swapped_body_fails_the_check_and_validate_all_truncates(tmp_path: Path) -> None:
    """The swapped block as the file's last block: ``ValidateAll`` cuts the
    file there (``BlockCorruptedErr``), ``NoValidation`` keeps it.
    """
    i, swapped = _swapped_pair()
    blk = CODEC.decode_disk(swapped)
    assert blk.get_header_fields().hash == EXPECTED[i].hash
    assert not CHECK(blk)
    # Without block i itself, so the swapped block is not a duplicate.
    data = b"".join(_raw(j) for j in range(len(EXPECTED)) if j != i)
    damaged = data + swapped

    db, events, after = _open(tmp_path / "va", damaged, BlockValidationPolicy.VALIDATE_ALL)
    assert events == [Truncate(BlockCorruptedErr(EXPECTED[i].hash), PATH, len(data))]
    assert after == data
    assert _hashes(db) == {b.hash for b in EXPECTED} - {EXPECTED[i].hash}
    db.close_db()

    db, events, after = _open(tmp_path / "nv", damaged, BlockValidationPolicy.NO_VALIDATION)
    assert events == [] and after == damaged
    assert _hashes(db) == {b.hash for b in EXPECTED}
    db.close_db()


# ---------------------------------------------------------------------------
# GetVerifiedBlock
# ---------------------------------------------------------------------------


def test_get_verified_block(tmp_path: Path) -> None:
    """A stored good block is returned; a block kept under ``NoValidation``
    with a flipped signature raises ``CorruptBlockError`` (Impl.hs:308-314).
    """
    data, new_hash = _flip_signature(386)
    db, events, _after = _open(tmp_path, data, BlockValidationPolicy.NO_VALIDATION)
    assert events == []
    good = EXPECTED[0].hash
    blk = db.get_block_component(BlockComponent.GET_VERIFIED_BLOCK, good)
    assert blk.get_header_fields().hash == good
    with pytest.raises(CorruptBlockError):
        db.get_block_component(BlockComponent.GET_VERIFIED_BLOCK, new_hash)


# ---------------------------------------------------------------------------
# Bodies the era decoder rejects or Haskell cannot build
# ---------------------------------------------------------------------------


def _body_rows() -> tuple[
    list[tuple[str, int, bytes]], list[tuple[str, int, bytes]], list[tuple[str, int, bytes]]
]:
    """(Haskell decode failures, Haskell exceptions, Haskell-decoded), as disk
    blocks, by the frozen 11.2.4 verdict of each row.
    """
    from vibe.tools.oracle.block_body_vectors import cases

    rows = {r["id"]: r for r in map(json.loads, BODY_VECTORS.read_text().splitlines())}
    failed, thrown, decoded = [], [], []
    for case in cases():
        row = rows[case["id"]]
        tag = ERA_NAMES.index(case["era"]) + 1
        disk = _disk(tag, bytes.fromhex(case["cbor"]))
        {False: failed, None: thrown, True: decoded}[row["ok"]].append((case["id"], tag, disk))
    return failed, thrown, decoded


@needs_goldens
def test_the_codec_gives_haskells_decode_verdict() -> None:
    """``decodeDisk`` is Haskell's decoder (VNODE-763): every body Haskell's
    decoder rejects (``DecoderError``) is refused by the codec, and every body
    it decodes is decoded, so a rejected body never reaches the integrity
    check, as in Haskell. (The exact texts are the era decoder's, checked
    against the same rows in tests/ledger/eras.)
    """
    from vibe.cardano.binary.decoding import DecoderError

    failed, _thrown, decoded = _body_rows()
    assert len(failed) >= 20 and len(decoded) >= 20, (len(failed), len(decoded))
    ids = {f[0].rsplit("/", 1)[1] for f in failed}
    assert {"is_valid_index_at_count", "wits_one_fewer", "aux_index_at_count"} <= ids
    for rid, tag, disk in failed:
        with pytest.raises(DecoderError):
            CODEC.decode_disk(disk)
        assert rid and tag
    for _rid, _tag, disk in decoded:
        CODEC.decode_disk(disk)


@needs_goldens
def test_a_body_haskell_fails_to_decode_is_truncated_at_its_offset(tmp_path: Path) -> None:
    """Under ``ValidateAll`` the file is cut where Haskell's ``BlockReadErr``
    cuts it, at the start of that block, with Haskell's constructor: the
    codec's decode fails (``ReadFailed``), not the integrity check.
    """
    from vibe.cardano.storage.volatile_db.types import BlockReadErr, ReadFailed

    failed, _, _ = _body_rows()
    rid, _tag, disk = next(f for f in failed if f[0].endswith("/is_valid_index_at_count"))
    db, events, after = _open(tmp_path, DATA + disk, BlockValidationPolicy.VALIDATE_ALL)
    assert len(events) == 1, rid
    (ev,) = events
    assert isinstance(ev, Truncate) and (ev.path, ev.offset) == (PATH, len(DATA)), ev
    assert isinstance(ev.error, BlockReadErr) and isinstance(ev.error.error, ReadFailed), ev
    assert after == DATA
    db.close_db()


@needs_goldens
def test_a_body_haskell_cannot_build_raises() -> None:
    """IsValid indices not ascending: Haskell's block is bottom
    (``replicate takes a nonnegative integer argument``), so its open throws;
    the check raises instead of answering, under ``ValidateAll`` too.
    """
    _, thrown, _ = _body_rows()
    assert len(thrown) >= 6
    for _rid, _tag, disk in thrown:
        with pytest.raises(AlignedValidFlagsError):
            node_check_integrity(CardanoStorageConfig(TEST_SPKP), CODEC.decode_disk(disk))


@needs_goldens
def test_validate_all_over_a_body_haskell_cannot_build_raises(tmp_path: Path) -> None:
    _, thrown, _ = _body_rows()
    _rid, _tag, disk = thrown[0]
    with pytest.raises(AlignedValidFlagsError):
        _open(tmp_path / "va", DATA + disk, BlockValidationPolicy.VALIDATE_ALL)
    # The HFC codec builds the block as the file is parsed, so the open throws
    # under NoValidation too, as Haskell's ``decodeDisk`` does (the legacy
    # adapter's leniency, M7.1.7, is not on the node's path any more).
    with pytest.raises(AlignedValidFlagsError):
        _open(tmp_path / "nv", DATA + disk, BlockValidationPolicy.NO_VALIDATION)


def test_an_envelope_the_decoder_rejects_is_false() -> None:
    """A disk block whose envelope is not the ``82 <tag>`` Haskell writes is
    read with the envelope decoder (``decodeDiskHfcBlock``,
    Cardano/Node.hs:181-207); one it rejects (here era tag 9, which no era
    has) is a decode failure, so ``False`` (truncated under ``ValidateAll``),
    not an exception out of the open (M7.2.7c).
    """
    from dataclasses import replace

    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import DecoderError, Version
    from vibe.cardano.serialization import cardano_block as cb

    raw = _raw(0)
    assert raw[:2] == b"\x82\x07"
    bad = b"\x98\x02\x09" + raw[2:]
    with pytest.raises(DecoderError):
        decode_full(Version(0), "CardanoBlock", cb.decode_disk_block, bad)
    assert node_check_integrity(CardanoStorageConfig(SPKP), replace(_block(0), raw=bad)) is False


def test_only_decoder_errors_are_a_false(monkeypatch: pytest.MonkeyPatch) -> None:
    """The era decode's ``DecoderError`` (Haskell's ``DecoderError`` /
    ``DeserialiseFailure``) answers ``False``; any other exception from it is
    not a verdict and propagates (M7.2.7c; the catch was every exception).
    """
    from vibe.cardano.binary.decoding import DecoderErrorCustom
    from vibe.cardano.serialization import cardano_block as cb

    blk, cfg = _block(0), CardanoStorageConfig(SPKP)
    assert node_check_integrity(cfg, blk) is True

    def decoder_error(_d: object) -> object:
        raise DecoderErrorCustom("Block", "planted")

    monkeypatch.setattr(cb, "decode_disk_block_strict", decoder_error)
    assert node_check_integrity(cfg, blk) is False

    def bug(_d: object) -> object:
        raise IndexError("planted")

    monkeypatch.setattr(cb, "decode_disk_block_strict", bug)
    with pytest.raises(IndexError, match="planted"):
        node_check_integrity(cfg, blk)


# ---------------------------------------------------------------------------
# The era dispatch: goldens of every Shelley-based era, Byron, Dijkstra
# ---------------------------------------------------------------------------


@needs_goldens
@pytest.mark.parametrize("era", ERA_NAMES[1:7])
def test_dispatch_over_the_consensus_disk_goldens(era: str) -> None:
    """``disk/Block_<era>`` at the test globals' 20: true for the TPraos
    examples, false for Babbage and Conway, whose Praos header carries the
    TPraos example's signature (``translateHeader``,
    unstable-shelley-testlib/Test/Consensus/Shelley/Examples.hs:258-276;
    an 11.2.4 oracle answered false for both, m7.3.8c).
    """
    raw = (DISK / f"Block_{era}").read_bytes()
    blk = CODEC.decode_disk(raw)
    assert blk.era_index == ERA_NAMES.index(era)
    want = era not in ("Babbage", "Conway")
    assert node_check_integrity(CardanoStorageConfig(TEST_SPKP), blk) is want
    assert cardano_check_integrity(TEST_SPKP)(decode_cardano_disk_block(raw)) is want


def test_byron_blocks_are_checked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """All 46 Haskell-written preprod Byron blocks (the genesis EBB first) in
    one file pass Byron's check under ``ValidateAll`` with the preprod
    ``ByronBlockConfig`` (protocol magic 1, ``10 k`` = 21600), as
    ``verifyBlockIntegrity . getByronBlockConfig`` passes them (Byron/Node.hs:
    333; cardano-node 11.2.4's own open is compared in
    ``immutable_db/test_byron_node_integrity.py``). Without a Byron entry the
    check refuses a Byron block (``NoByronStorageConfig``); ``NoValidation``
    never calls it.
    """
    from vibe.cardano.consensus.byron import serialisation as bs
    from vibe.cardano.consensus.byron.integrity import ByronBlockConfig
    from vibe.cardano.consensus.hardfork.combinator.init_storage import NoByronStorageConfig

    from ..immutable_db.byron_corpus import CHUNKS, EPOCH_SLOTS, fixture_files, name

    # Byron's codecs in fresh HFC registries, as run_node registers them once.
    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    bs.register_byron_codecs(bs.ByronCodecConfig(EPOCH_SLOTS))

    data = b"".join(fixture_files()[name(c, "chunk")] for c in CHUNKS)
    (tmp_path / "blocks-0.dat").write_bytes(data)

    def args(policy: BlockValidationPolicy, check: object) -> VolatileDbArgs:
        return VolatileDbArgs(
            check_integrity=check,  # type: ignore[arg-type]
            codec=CODEC,
            has_fs=io_has_fs(MountPoint(str(tmp_path))),
            validation_policy=policy,
        )

    preprod = check_of(SPKP, ByronBlockConfig(1, EPOCH_SLOTS))
    db = open_db(args(BlockValidationPolicy.VALIDATE_ALL, preprod))
    assert len(db._env.state.rev_map) == 46
    db.close_db()
    assert (tmp_path / "blocks-0.dat").read_bytes() == data
    with pytest.raises(NoByronStorageConfig):
        open_db(args(BlockValidationPolicy.VALIDATE_ALL, CHECK))
    db = open_db(args(BlockValidationPolicy.NO_VALIDATION, CHECK))
    assert len(db._env.state.rev_map) == 46
    db.close_db()
    assert (tmp_path / "blocks-0.dat").read_bytes() == data


def test_dijkstra_fails_closed(tmp_path: Path) -> None:
    """A Dijkstra tag (8) on a Conway era block: the check raises
    ``UnsupportedEra`` (the legacy adapter decodes it, as Haskell's
    ``decodeDiskHfcBlock`` would; the HFC codec refuses it as it decodes).
    """
    raw = _raw(0)
    dijkstra = raw[:1] + b"\x08" + raw[2:]
    with pytest.raises(UnsupportedEra):
        CHECK(CODEC.decode_disk(dijkstra))
    with pytest.raises(UnsupportedEra):
        cardano_check_integrity(SPKP)(decode_cardano_disk_block(dijkstra))
    # The HFC codec decodes as the file is parsed: refused under either policy.
    with pytest.raises(UnsupportedEra):
        _open(tmp_path / "va", dijkstra, BlockValidationPolicy.VALIDATE_ALL)
    with pytest.raises(UnsupportedEra):
        _open(tmp_path / "nv", dijkstra, BlockValidationPolicy.NO_VALIDATION)


def test_slots_per_kes_period_zero_raises() -> None:
    with pytest.raises(ZeroDivisionError):
        check_of(0)(_block(0))


# ---------------------------------------------------------------------------
# Measurement (not a gate): ValidateAll's cost per block
# ---------------------------------------------------------------------------


def test_measure_validate_all(tmp_path: Path) -> None:
    """Times a ``ValidateAll`` open of the 774-block file and the check over
    2,160 blocks (the fixture's blocks, cycled: a full VolatileDB at preview's
    ``k``). Printed for the record; the only assertion is that every block is kept.
    """
    copy_fixture(tmp_path)
    t0 = time.perf_counter()
    db = open_dir(tmp_path, check_integrity=CHECK, policy=BlockValidationPolicy.VALIDATE_ALL)
    opened = time.perf_counter() - t0
    assert len(_hashes(db)) == 774
    db.close_db()

    blocks = [_block(i) for i in range(len(EXPECTED))]
    t0 = time.perf_counter()
    for n in range(2160):
        assert CHECK(blocks[n % len(blocks)])
    checked = time.perf_counter() - t0
    print(
        f"\nValidateAll open: {opened:.2f} s for 774 blocks ({opened / 774 * 1000:.2f} ms/block); "
        f"check: {checked:.2f} s for 2,160 blocks ({checked / 2160 * 1000:.2f} ms/block)"
    )
