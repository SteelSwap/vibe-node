"""The node opens the VolatileDB with the policy ``maybeValidateAll`` chose (m7.2.6b).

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
hands ``VALIDATE_ALL`` to the open; these check that ``completeChainDbArgs``
passes it to the VolatileDB and that the open (``open_chain_db``'s codec and
``node_check_integrity``) applies it.
"""

from __future__ import annotations

import functools
import hashlib
import io
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cbor2

from vibe.cardano.consensus.hardfork.combinator.init_storage import (
    CardanoStorageConfig,
    node_check_integrity,
)
from vibe.cardano.node.chain_db_open import maybe_validate_all
from vibe.cardano.storage.chain_db.args import (
    complete_chain_db_args,
    default_args,
    ensure_validate_all,
)
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs, open_db
from vibe.cardano.storage.volatile_db.types import BlockValidationPolicy, Truncate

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


def _open_volatile_db(
    d: Path,
    policy: BlockValidationPolicy = BlockValidationPolicy.NO_VALIDATION,
    tracer: Any = None,
) -> Any:
    """The VolatileDB as ``completeChainDbArgs`` builds it for preview."""
    return open_db(
        VolatileDbArgs(
            has_fs=io_has_fs(MountPoint(str(d))),
            codec=HardForkVolatileCodec(),
            check_integrity=functools.partial(
                node_check_integrity, CardanoStorageConfig(PREVIEW_SLOTS_PER_KES_PERIOD)
            ),
            validation_policy=policy,
            tracer=tracer,
        )
    )


def test_the_fixture_split() -> None:
    assert len(EXPECTED) == 774
    assert EXPECTED[-1].offset < len(DATA)


def test_ensure_validate_all_sets_the_volatile_db_policy() -> None:
    """One ``BlockValidationPolicy``: the VolatileDB port's (Types.hs:61-66)."""
    from vibe.cardano.storage.volatile_db import types

    assert BlockValidationPolicy is types.BlockValidationPolicy
    assert ensure_validate_all(default_args()).vol_overrides["validation_policy"] is (
        types.BlockValidationPolicy.VALIDATE_ALL
    )


def test_validate_all_truncates_at_a_corrupt_block(tmp_path: Path) -> None:
    i = 386
    data, new_hash = _flipped(i)
    d = _volatile(tmp_path, data)
    events: list[object] = []
    db = _open_volatile_db(d, BlockValidationPolicy.VALIDATE_ALL, events.append)
    try:
        assert (d / EXPECTED_NAME).read_bytes() == DATA[: EXPECTED[i].offset]
        kept = {b.hash for b in EXPECTED[:i]}
        lookup = db.get_block_info()
        assert all(lookup(h) is not None for h in kept)
        assert lookup(new_hash) is None
    finally:
        db.close_db()
    (ev,) = [e for e in events if isinstance(e, Truncate)]
    assert ev.path.fs_path_to_list == (EXPECTED_NAME,)
    assert ev.offset == EXPECTED[i].offset
    assert ev.error.hash == new_hash  # type: ignore[attr-defined]


def test_no_validation_keeps_the_corrupt_block(tmp_path: Path) -> None:
    """A clean start does not check: the changed block stays, as in Haskell."""
    data, new_hash = _flipped(386)
    d = _volatile(tmp_path, data)
    db = _open_volatile_db(d)
    try:
        assert (d / EXPECTED_NAME).read_bytes() == data
        assert db.get_block_info()(new_hash) is not None
    finally:
        db.close_db()


def _policy_reaching_the_open(last_shutdown_was_clean: bool) -> BlockValidationPolicy:
    """The VolatileDB policy ``completeChainDbArgs`` gives after ``maybeValidateAll``."""
    args = complete_chain_db_args(
        registry=None,
        top_level_config=None,
        init_ledger=lambda: (None, {}),
        chunk_info=None,
        check_integrity=lambda _blk: True,
        mk_imm_fs=lambda _rel: None,
        mk_vol_fs=lambda _rel: None,
        snapshot_delay_rng=None,
        flavor_args=None,
        def_args=maybe_validate_all(last_shutdown_was_clean)(default_args()),
        imm_codec=None,
        vol_codec=None,
        lgr_config=None,  # type: ignore[arg-type]
    )
    return args.vol_db_args.validation_policy


def test_an_unclean_start_opens_the_volatile_db_with_validate_all() -> None:
    assert _policy_reaching_the_open(False) is BlockValidationPolicy.VALIDATE_ALL


def test_a_clean_start_opens_the_volatile_db_with_no_validation() -> None:
    assert _policy_reaching_the_open(True) is BlockValidationPolicy.NO_VALIDATION
