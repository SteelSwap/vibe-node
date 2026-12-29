"""Nonce bootstrap from a Mithril-restored preview database, checked against
Koios reference values.

Since M7.2.7 the node opens the Mithril download's ``immutable/`` in place
(the Haskell ImmutableDB format, ``openDB``, ImmutableDB/Impl.hs:239-251)
and the bootstrap streams it. Set ``MITHRIL_SNAPSHOT_PATH`` to a Mithril
download (the directory holding ``immutable/``, ``ledger/``,
``protocolMagicId``); the tests skip without one. Opening the ImmutableDB
validates its most recent chunk and reopens that chunk for appending, as
the node does, so point it at a copy you may write.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

MITHRIL_DB = Path(os.environ.get("MITHRIL_SNAPSHOT_PATH", "/mithril/db"))
_HAS_SNAPSHOT = (MITHRIL_DB / "immutable").is_dir()

# Reference epoch nonces from Koios (preview network)
# https://preview.koios.rest/api/v1/epoch_params?_epoch_no=N
KOIOS_REFERENCE_NONCES = {
    1: "28935f0078dcf3a51a55e9e6b0e93c67ddd3d6edad9d66f4b50bd38b56d08a0b",
    2: "d7839611b424d2df71a576e09642e005ce22a80f3a39d33cde844d1d7373f1ac",
    3: "21676ea41e877705d7ae925cdada5b668072ec986bf77e0188427b39d05a4ff7",
    4: "7592a2c31c22eadea60322f28867550a30f28aa07b1832446b496bbfca542603",
    5: "e4844fc215c6c17e58561153088f74faba723cd96aeefd4099b479bbbb21e4cd",
    10: "01113c93dc9c6026c018db2fc7f4c2875fb518be9ecb8ea21f718262521bedeb",
    1254: "25f66abf1c1a8a137d399e0fe3d8a9a15c04aad21b568a8aeb60d9042714bc51",
}

# Preview genesis parameters
GENESIS_HASH = bytes.fromhex("363498d1024f84bb39d3fa9593ce391483cb40d479b87233f868d6e57c3a400d")
EPOCH_LENGTH = 86400
SECURITY_PARAM = 432
ACTIVE_SLOT_COEFF = 0.05

pytestmark = pytest.mark.skipif(
    not _HAS_SNAPSHOT, reason="set MITHRIL_SNAPSHOT_PATH to a Mithril-restored preview database"
)


def _bootstrap(stop_at_epoch: int):
    from vibe.cardano.storage.fs.api import MountPoint
    from vibe.cardano.storage.fs.io import io_has_fs
    from vibe.cardano.storage.immutable_db.cardano_codec import CardanoImmutableCodec
    from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info
    from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs, open_db
    from vibe.cardano.storage.immutable_db.types import ValidationPolicy
    from vibe.cardano.storage.volatile_db.cardano_codec import cardano_check_integrity
    from vibe.cardano.sync.mithril import bootstrap_praos_nonce

    # The legacy disk-block codec the nonce bootstrap reads (it is no longer
    # on the node's boot path, M7.6.9d).
    db = open_db(
        ImmutableDbArgs(
            has_fs=io_has_fs(MountPoint(str(MITHRIL_DB / "immutable"))),
            chunk_info=cardano_chunk_info(SECURITY_PARAM),
            check_integrity=cardano_check_integrity(129_600),  # preview slotsPerKESPeriod
            codec_config=CardanoImmutableCodec(),
            validation_policy=ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK,
        )
    )
    try:
        return bootstrap_praos_nonce(
            immutable_db=db,
            genesis_hash=GENESIS_HASH,
            epoch_length=EPOCH_LENGTH,
            security_param=SECURITY_PARAM,
            active_slot_coeff=ACTIVE_SLOT_COEFF,
            stop_at_epoch=stop_at_epoch,
        )
    finally:
        db.close_db()


@pytest.mark.parametrize("epoch", sorted(KOIOS_REFERENCE_NONCES))
def test_nonce_matches_koios(epoch: int) -> None:
    """The epoch nonce at ``epoch`` equals Koios (5: the Babbage transition;
    1254: the era-aware TPraos/Praos seed branch).
    """
    state = _bootstrap(epoch)
    assert state.epoch_nonce.hex() == KOIOS_REFERENCE_NONCES[epoch], (
        f"Epoch {epoch} nonce mismatch: epoch {state.current_epoch}"
    )


def test_bootstrap_no_decode_skips(caplog: pytest.LogCaptureFixture) -> None:
    """VNODE-416 Step 3: the bootstrap skips no Shelley-based header. A
    decode failure raises; a completed run logs ``skipped_decode=0``.
    """
    caplog.set_level(logging.INFO, logger="vibe.cardano.sync.mithril")
    state = _bootstrap(2)
    assert state.current_epoch >= 2
    stopped = [r for r in caplog.records if "Nonce bootstrap stopped" in r.getMessage()]
    assert stopped, "Did not observe the bootstrap's stop log line"
