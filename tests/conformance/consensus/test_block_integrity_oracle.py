"""``blockMatchesHeader`` and ``verifyBlockIntegrity`` against Haskell, live (m7.3.8c).

Needs Docker and a ledger-oracle image with the ``block_integrity`` op
(``LedgerOracle.BlockIntegrity``, infra/ledger-oracle/README.md, "Block
integrity endpoint (m7.3.8c)"), so ``oracle``: never in CI. The op is first in
the pinned e4 image (``sha256:0d75268a…``, VNODE-646). Without Docker, or
with an image that does not list the op, the test skips.

Requests, each a disk-encoded Cardano block:

* the ``disk/Block_{Shelley..Conway}`` goldens, at the test globals'
  ``slotsPerKESPeriod = 20``;
* the first ``N`` Shelley-based blocks of each preview ImmutableDB fixture
  chunk, at preview's 129600;
* the same blocks with the next block's body (swapped bodies), and with one
  KES-signature byte flipped.

vibe must give each Haskell's ``matches_header`` and ``integrity``. The
storage check the VolatileDB and ImmutableDB open with since M7.6.9d,
``node_check_integrity`` over the ``HardForkBlock`` the HFC codec decodes
from the request bytes (``nodeCheckIntegrity`` with its era dispatch,
InitStorage.hs:32-41), must give the same ``integrity``, and so must the
legacy adapter ``cardano_check_integrity(spkp)`` (m7.2.6b), which decodes
into the same block.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import serialize_encoding
from vibe.cardano.consensus.hardfork.cardano.eras import ERA_NAMES
from vibe.cardano.consensus.hardfork.combinator.init_storage import (
    CardanoStorageConfig,
    node_check_integrity,
)
from vibe.cardano.consensus.shelley.block import block_matches_header, get_header, mk_shelley_block
from vibe.cardano.consensus.shelley.integrity import verify_block_integrity
from vibe.cardano.ledger.eras import block as lb
from vibe.cardano.protocol.praos.header import mk_header
from vibe.cardano.protocol.tpraos.header import BHeader, mk_bheader
from vibe.cardano.serialization import cardano_block as cb
from vibe.cardano.storage.volatile_db.cardano_codec import (
    cardano_check_integrity,
    decode_cardano_disk_block,
)
from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec
from vibe.tools.oracle import ledger

pytestmark = pytest.mark.oracle

ROOT = Path(__file__).resolve().parents[3]
DISK = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
IMMUTABLE = ROOT / "packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable"
N = 20
OP = "block_integrity"


@pytest.fixture(scope="module")
def oracle() -> Iterator[ledger.SubprocessLedgerOracle]:
    if not ledger.image_available(ledger.DEFAULT_IMAGE):
        pytest.skip(f"{ledger.DEFAULT_IMAGE} is not built (infra/ledger-oracle/README.md)")
    try:
        o = ledger.SubprocessLedgerOracle()
    except ledger.LedgerOracleError as e:
        pytest.skip(str(e))
    if OP not in o.version().get("ops", []):  # type: ignore[operator]
        o.close()
        pytest.skip(
            f"{ledger.DEFAULT_IMAGE} has no {OP} op: it is first in the pinned e4 image (VNODE-646)"
        )
    yield o
    o.close()


def _decode(era_index: int, raw: bytes) -> lb.Block:
    era = ERA_NAMES[era_index]
    return decode_full(lb.era_version(era), "Block", lambda d: lb.decode_block(d, era), raw)


def _disk(era_index: int, blk: lb.Block) -> bytes:
    raw = serialize_encoding(
        lb.era_version(ERA_NAMES[era_index]), lambda e: lb.encode_block(e, blk)
    )
    return cb.encode_disk_block(cb.CardanoBlock(era_index, raw))


def _flip_sig(blk: lb.Block) -> lb.Block:
    h = blk.block_header
    sig = bytearray(h.sig)
    sig[0] ^= 0x01
    bad = (
        mk_bheader(h.body, bytes(sig)) if isinstance(h, BHeader) else mk_header(h.body, bytes(sig))
    )
    return replace(blk, block_header=bad)


def _fixture() -> list[tuple[int, lb.Block]]:
    out = []
    for chunk in sorted(IMMUTABLE.glob("*.chunk")):
        data = chunk.read_bytes()
        sec = chunk.with_suffix(".secondary").read_bytes()
        offs = [int.from_bytes(sec[i : i + 8]) for i in range(0, len(sec), 56)] + [len(data)]
        blocks = []
        for a, b in zip(offs, offs[1:], strict=False):
            disk = decode_full(Version(0), "CardanoBlock", cb.decode_disk_block, data[a:b])
            if disk.era_index != 0:
                blocks.append((disk.era_index, _decode(disk.era_index, disk.raw)))
            if len(blocks) > N:
                break
        out += blocks
    return out


def _cases() -> list[tuple[str, int, int, lb.Block]]:
    cases = []
    for era in lb.SHELLEY_BASED_ERAS:
        disk = decode_full(
            Version(0), "CardanoBlock", cb.decode_disk_block, (DISK / f"Block_{era}").read_bytes()
        )
        cases.append((f"golden/{era}", 20, disk.era_index, _decode(disk.era_index, disk.raw)))
    fixture = _fixture()
    for k, (idx, blk) in enumerate(fixture):
        cases.append((f"fixture/{k}", 129600, idx, blk))
        cases.append((f"fixture/{k}/bad_sig", 129600, idx, _flip_sig(blk)))
    for k, ((ia, a), (ib, b)) in enumerate(zip(fixture, fixture[1:], strict=False)):
        if ia == ib:
            cases.append(
                (f"fixture/{k}/swapped", 129600, ia, lb.Block(a.block_header, b.block_body))
            )
    return cases


def test_block_integrity_agrees_with_haskell(oracle: ledger.SubprocessLedgerOracle) -> None:
    wrong = []
    swapped_false = 0
    storage_wrong = []
    for name, spkp, idx, blk in _cases():
        request = _disk(idx, blk)
        ans = oracle.request({"op": OP, "block": request.hex(), "slots_per_kes_period": spkp})
        assert ans["ok"], (name, ans)
        sb = mk_shelley_block(blk)
        ours = {
            "matches_header": block_matches_header(get_header(sb), sb),
            "integrity": verify_block_integrity(spkp, sb),
        }
        theirs = {"matches_header": ans["matches_header"], "integrity": ans["integrity"]}
        if ours != theirs:
            wrong.append((name, ours, theirs))
        storage = node_check_integrity(
            CardanoStorageConfig(spkp), HardForkVolatileCodec().decode_disk(request)
        )
        adapter = cardano_check_integrity(spkp)(decode_cardano_disk_block(request))
        if not (storage is adapter is ans["integrity"]):
            storage_wrong.append((name, storage, adapter, ans["integrity"]))
        swapped_false += name.endswith("/swapped") and not theirs["matches_header"]
    assert not wrong, wrong[:5]
    assert not storage_wrong, storage_wrong[:5]
    assert swapped_false > 0
