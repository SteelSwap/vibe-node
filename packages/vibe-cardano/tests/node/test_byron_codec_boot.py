"""The node registers its Byron codec config at boot (m7.2.13b).

Haskell builds ``CodecConfig ByronBlock`` once from the Byron genesis,
``mkByronCodecConfig cfg = ByronCodecConfig { getByronEpochSlots =
configEpochSlots cfg }``
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Ledger/Config.hs:72-81),
and every ``decodeDisk ccfg`` of the ChainDB and the network codecs uses it.
``run_node`` registers that epoch size for the HFC codecs
(``register_byron_codecs``) and the storage adapter
(``register_byron_codec_config``), so a Byron block decodes on every node
path with the genesis's epoch size.

The expected slots and block numbers are db-analyser 11.2.4's
(``tests/fixtures/haskell-db/preprod/db-analyser-show-slot-block-no.txt``),
for the preprod Byron chunks cardano-node 11.2.4 wrote.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
from vibe.cardano.consensus.hardfork.cardano.eras import ByronBlockNotSupported
from vibe.cardano.node.config import NodeConfig
from vibe.cardano.node.protocol.byron import read_genesis
from vibe.cardano.serialization import cardano_block as cb
from vibe.cardano.storage import cardano_disk

_REPO = Path(__file__).resolve().parents[4]
_FIXTURES = _REPO / "packages/vibe-cardano/tests/fixtures/haskell-db/preprod/immutable"
PREPROD_CONFIG = _REPO / "tests/conformance/vectors/node/configs/preprod/config.json"
ROWS = _FIXTURES.parent / "db-analyser-show-slot-block-no.txt"
_ROW = re.compile(r"^BlockNo (\d+)\tSlotNo (\d+)\t([0-9a-f]{64})$")


def parse_rows(text: str) -> list[tuple[int, int, str]]:
    """db-analyser's ``--show-slot-block-no`` rows (Analysis.hs:255-260)."""
    rows = []
    for line in text.splitlines():
        m = _ROW.match(line)
        assert m is not None, line
        rows.append((int(m.group(1)), int(m.group(2)), m.group(3)))
    return rows


@pytest.fixture
def fresh_registries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Process-wide codec state as a fresh process has it."""
    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    monkeypatch.setattr(cardano_disk, "_byron_epoch_slots", None)


def _byron_blocks() -> list[bytes]:
    """The blocks of the four Haskell-written chunks, cut at the block offsets
    of their secondary indices (``Entry``, ImmutableDB/Impl/Index/Secondary.hs:97-98:
    56-byte entries, the block offset a big-endian Word64 first).
    """
    blocks = []
    for c in range(4):
        chunk = (_FIXTURES / f"{c:05d}.chunk").read_bytes()
        sec = (_FIXTURES / f"{c:05d}.secondary").read_bytes()
        starts = [int.from_bytes(sec[i : i + 8], "big") for i in range(0, len(sec), 56)]
        blocks += [chunk[s:e] for s, e in zip(starts, [*starts[1:], len(chunk)], strict=True)]
    return blocks


def _run_node(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, params: object) -> None:
    from vibe.cardano.node import run

    def fake_shell(*_args: object) -> None:
        raise SystemExit(0)

    monkeypatch.setattr(run, "run_shell", fake_shell)
    previous = threading.stack_size()
    try:
        with pytest.raises(SystemExit):
            run.run_node(
                NodeConfig(
                    network_magic=1, db_path=tmp_path / "db", cardano_protocol_params=params
                )
            )
    finally:
        threading.stack_size(previous)


def test_run_node_registers_the_byron_genesis_epoch_size(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fresh_registries: None
) -> None:
    """After boot with the preprod genesis, every Byron block decodes with no
    epoch size passed, through the storage adapter and the strict HFC codec,
    to db-analyser's block number and slot.
    """
    genesis, _ = read_genesis(str(PREPROD_CONFIG.parent / "byron-genesis.json"), None)
    params = SimpleNamespace(byron_protocol_params=SimpleNamespace(byron_genesis=genesis))
    blocks = _byron_blocks()
    with pytest.raises(ByronBlockNotSupported):
        cardano_disk.decode_cardano_disk_block(blocks[0])

    _run_node(monkeypatch, tmp_path, params)

    assert cardano_disk.byron_epoch_slots_of() == genesis.epoch_slots == 21600
    rows = parse_rows(ROWS.read_text())
    assert len(rows) == len(blocks) == 46
    for raw, (block_no, slot, h) in zip(blocks, rows, strict=True):
        hdr = cardano_disk.decode_cardano_disk_block(raw).header
        assert (hdr.block_no, hdr.slot, hdr.hash.hex()) == (block_no, slot, h)
        _env, value = decode_full(
            ERA_PROT_VER_LOW["Byron"], "CardanoBlock", cb.decode_disk_block_strict, raw
        )
        fields = value.get_header_fields()
        assert (fields.block_no, fields.slot, fields.hash.hex()) == (block_no, slot, h)


def test_run_node_without_protocol_params_registers_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fresh_registries: None
) -> None:
    """A config built without the genesis files (tests) leaves Byron refused."""
    _run_node(monkeypatch, tmp_path, None)
    assert cardano_disk.byron_epoch_slots_of() is None
    with pytest.raises(ByronBlockNotSupported):
        cardano_disk.decode_cardano_disk_block(_byron_blocks()[0])


def test_register_twice_is_an_error(fresh_registries: None) -> None:
    """One epoch size per process, as the HFC registry (``register_byron_codecs``)."""
    from vibe.cardano.consensus.byron.serialisation import ByronCodecConfig

    cardano_disk.register_byron_codec_config(ByronCodecConfig(21600))
    with pytest.raises(ValueError, match="already registered"):
        cardano_disk.register_byron_codec_config(ByronCodecConfig(21600))
    # An explicit epoch size still wins over the registered one.
    assert cardano_disk.byron_epoch_slots_of(100) == 100
