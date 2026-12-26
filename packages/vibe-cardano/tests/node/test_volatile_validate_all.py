"""The run shell opens the VolatileDB with the policy ``maybeValidateAll`` chose (m7.2.6b).

Haskell: after an unclean shutdown (no ``clean`` marker) ``maybeValidateAll``
turns on ``ensureValidateAll`` (ouroboros-consensus-diffusion
``Ouroboros/Consensus/Node.hs:516-522``; ChainDB/Impl/Args.hs:162-175), and
``openChainDB`` opens the VolatileDB with ``volValidationPolicy = ValidateAll``
and ``volCheckIntegrity = nodeCheckIntegrity (configStorage cfg)``
(Node.hs:869-879). ``parseBlockFile`` then truncates a file at the first block
whose check fails (VolatileDB/Impl/Parser.hs:98-107) and the open traces
``Truncate (BlockCorruptedErr hash) file offset`` (Impl/State.hs:440-450).
A clean start keeps ``NoValidation`` (VolatileDB/Impl.hs:188).

The subprocess tests of ``test_run_shell.py`` check that an unclean start
hands ``VALIDATE_ALL`` to the open; these check that the open applies it.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
from dataclasses import dataclass
from pathlib import Path

import cbor2
import pytest

from vibe.cardano.node import run
from vibe.cardano.node.config import NodeConfig
from vibe.cardano.node.run import BlockValidationPolicy, ChainDbArgs

EXPECTED_NAME = "blocks-6.dat"
FIXTURE = (
    Path(__file__).resolve().parents[1] / "fixtures/haskell-db/preview/volatile" / EXPECTED_NAME
)
"""The VolatileDB file an 11.2.4 preview relay wrote (its README has the details)."""
DATA = FIXTURE.read_bytes()
PREVIEW_SLOTS_PER_KES_PERIOD = 129600


@dataclass(frozen=True)
class _Block:
    offset: int
    header_offset: int
    header_size: int
    hash: bytes


def _blocks(data: bytes) -> list[_Block]:
    """The file's blocks, split with ``cbor2`` (no code under test): each is
    ``[tag, [header, ...]]`` with the header 3 bytes in (``getHfcBinaryBlockInfo``).
    """
    out = []
    stream = io.BytesIO(data)
    while stream.tell() < len(data):
        offset = stream.tell()
        _tag, era_block = cbor2.CBORDecoder(stream).decode()
        header = cbor2.dumps(era_block[0])
        assert data[offset + 3 : offset + 3 + len(header)] == header
        out.append(
            _Block(offset, 3, len(header), hashlib.blake2b(header, digest_size=32).digest())
        )
    return out


EXPECTED = _blocks(DATA)


def _flipped(i: int) -> tuple[bytes, bytes]:
    """``blocks-6.dat`` with the last byte of block ``i``'s KES signature flipped."""
    b = EXPECTED[i]
    pos = b.offset + b.header_offset + b.header_size - 1
    data = DATA[:pos] + bytes([DATA[pos] ^ 0x01]) + DATA[pos + 1 :]
    header = data[b.offset + b.header_offset : b.offset + b.header_offset + b.header_size]
    return data, hashlib.blake2b(header, digest_size=32).digest()


def _volatile(tmp_path: Path, data: bytes) -> Path:
    d = tmp_path / "volatile"
    d.mkdir()
    (d / EXPECTED_NAME).write_bytes(data)
    return d


def test_the_fixture_split() -> None:
    assert len(EXPECTED) == 774
    assert EXPECTED[-1].offset < len(DATA)


def test_the_run_shell_uses_the_volatile_db_policy_type() -> None:
    """One ``BlockValidationPolicy``: the VolatileDB port's (Types.hs:61-66)."""
    from vibe.cardano.storage.volatile_db import types

    assert run.BlockValidationPolicy is types.BlockValidationPolicy
    assert ChainDbArgs().ensure_validate_all().vol_validation_policy is (
        types.BlockValidationPolicy.VALIDATE_ALL
    )


def test_validate_all_truncates_at_a_corrupt_block(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    i = 386
    data, new_hash = _flipped(i)
    d = _volatile(tmp_path, data)
    with caplog.at_level(logging.INFO, logger=run.logger.name):
        db = run._open_volatile_db(
            d, PREVIEW_SLOTS_PER_KES_PERIOD, BlockValidationPolicy.VALIDATE_ALL
        )
    try:
        assert (d / EXPECTED_NAME).read_bytes() == DATA[: EXPECTED[i].offset]
        kept = {b.hash for b in EXPECTED[:i]}
        lookup = db.get_block_info()
        assert all(lookup(h) is not None for h in kept)
        assert lookup(new_hash) is None
    finally:
        db.close_db()
    text = caplog.text
    assert f"truncated FsPath(fs_path_to_list=('{EXPECTED_NAME}',))" in text
    assert f"at offset {EXPECTED[i].offset} (BlockCorruptedErr(hash={new_hash!r}))" in text
    # The blocks before the corrupt one, and the corrupt one itself.
    assert f"ValidateAll checked {i + 1} blocks" in text


def test_no_validation_keeps_the_corrupt_block(tmp_path: Path) -> None:
    """A clean start does not check: the changed block stays, as in Haskell."""
    data, new_hash = _flipped(386)
    d = _volatile(tmp_path, data)
    db = run._open_volatile_db(d, PREVIEW_SLOTS_PER_KES_PERIOD)
    try:
        assert (d / EXPECTED_NAME).read_bytes() == data
        assert db.get_block_info()(new_hash) is not None
    finally:
        db.close_db()


class _Stop(Exception):
    pass


def _policy_reaching_the_open(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, args: ChainDbArgs
) -> tuple[Path, int, BlockValidationPolicy]:
    """Run the legacy open up to the VolatileDB and return what it was opened with."""
    seen: list[tuple[Path, int, BlockValidationPolicy]] = []

    def fake_open(
        volatile_dir: Path,
        slots_per_kes_period: int,
        validation_policy: BlockValidationPolicy = BlockValidationPolicy.NO_VALIDATION,
        byron_block_config: object = None,
    ) -> None:
        # No genesis files in this config, so no Byron entry (node_byron_block_config).
        assert byron_block_config is None
        seen.append((volatile_dir, slots_per_kes_period, validation_policy))
        raise _Stop

    monkeypatch.setattr(run, "_open_volatile_db", fake_open)
    config = NodeConfig(network_magic=2, db_path=tmp_path / "db", slots_per_kes_period=4321)
    with pytest.raises(_Stop):
        run._legacy_open_chain_db_and_ledger(config, args)
    (got,) = seen
    return got


def test_an_unclean_start_opens_the_volatile_db_with_validate_all(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    d, spkp, policy = _policy_reaching_the_open(
        monkeypatch, tmp_path, ChainDbArgs().ensure_validate_all()
    )
    assert (d, spkp) == (tmp_path / "db" / "volatile", 4321)
    assert policy is BlockValidationPolicy.VALIDATE_ALL


def test_a_clean_start_opens_the_volatile_db_with_no_validation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _d, _spkp, policy = _policy_reaching_the_open(monkeypatch, tmp_path, ChainDbArgs())
    assert policy is BlockValidationPolicy.NO_VALIDATION


def test_legacy_async_init_takes_the_chain_db_args(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The signature the ImmutableDB cutover (M7.2.7) also uses."""
    seen: list[BlockValidationPolicy] = []

    def fake_open(
        _d: Path, _spkp: int, validation_policy: BlockValidationPolicy, _byron: object
    ) -> None:
        seen.append(validation_policy)
        raise _Stop

    monkeypatch.setattr(run, "_open_volatile_db", fake_open)
    config = NodeConfig(network_magic=2, db_path=tmp_path / "db")
    with pytest.raises(_Stop):
        asyncio.run(run._legacy_async_init(config, ChainDbArgs().ensure_validate_all()))
    assert seen == [BlockValidationPolicy.VALIDATE_ALL]
