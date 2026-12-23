"""Regression test for VNODE-416 Step 0 — the Mithril anchor marker file.

The marker records ``(anchor_slot, anchor_hash, mithril_epoch)``: the
ImmutableDB tip of the Mithril-restored database when the node first
opened it (``ensure_mithril_anchor``, since M7.2.7; before, the copy-and-
convert import wrote it). Without it, ``run.py`` defaults
``anchor_slot = tip_slot`` and ``replay_cred_stakes`` becomes a no-op
that still flips ``_replay_complete=True`` — silently telling the forge
interlock that replay is done when it hasn't run.

TODO(chaindb-ledgerdb: delete with replay.py): the marker, and these tests,
go with replay.py.

These tests cover the round-trip (write → read), the corrupt-marker
fallback, and the first-boot derivation from the ImmutableDB tip, written
only when absent.
"""

from __future__ import annotations

import json

import pytest

from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
from vibe.cardano.sync.mithril import (
    ensure_mithril_anchor,
    read_mithril_anchor,
    write_mithril_anchor,
)
from vibe.cardano.testing.chain_blocks import open_immutable_db, synth_chain


def test_write_then_read_round_trip(tmp_path):
    marker = tmp_path / "mithril_anchor.json"
    anchor_hash = bytes.fromhex("ca500642af1c3c4d1454905098eeb184b00633e091f6ed7916e81f976c0089a2")

    write_mithril_anchor(
        marker, anchor_slot=113_745_455, anchor_hash=anchor_hash, mithril_epoch=1314
    )

    result = read_mithril_anchor(marker)
    assert result == {
        "anchor_slot": 113_745_455,
        "anchor_hash": anchor_hash,
        "mithril_epoch": 1314,
    }


def test_read_missing_marker_returns_none(tmp_path):
    """The default-no-marker path (genesis or pre-Step-0 data dirs)
    must not raise — it must return None so the caller can fall back.
    """
    assert read_mithril_anchor(tmp_path / "does-not-exist.json") is None


@pytest.mark.parametrize(
    "garbage",
    [
        "not json at all",
        "{}",
        '{"anchor_slot": "not-an-int", "anchor_hash": "deadbeef", "mithril_epoch": 1}',
        '{"anchor_slot": 1, "anchor_hash": "GG", "mithril_epoch": 1}',
        '{"anchor_slot": 1, "mithril_epoch": 1}',  # missing anchor_hash
    ],
    ids=["plain-text", "empty-object", "wrong-type", "non-hex", "missing-key"],
)
def test_corrupt_marker_returns_none_not_raises(tmp_path, garbage):
    """A corrupt marker must NOT raise — caller falls back to default
    anchor; a noisy log line is emitted by ``read_mithril_anchor``.
    """
    marker = tmp_path / "mithril_anchor.json"
    marker.write_text(garbage)
    assert read_mithril_anchor(marker) is None


def test_write_is_atomic(tmp_path):
    """``write_mithril_anchor`` uses a temp-rename to avoid leaving a
    partial JSON file on disk if the process is killed mid-write.
    """
    marker = tmp_path / "mithril_anchor.json"
    write_mithril_anchor(marker, anchor_slot=10, anchor_hash=b"\x01" * 32, mithril_epoch=0)
    # No stray .tmp file should remain.
    assert list(tmp_path.glob("*.tmp")) == []
    assert read_mithril_anchor(marker) is not None


def test_write_creates_parent_dir(tmp_path):
    """The marker path's parent may not exist on first boot (fresh data
    volume). ``write_mithril_anchor`` must create it.
    """
    marker = tmp_path / "nested" / "dir" / "mithril_anchor.json"
    write_mithril_anchor(marker, anchor_slot=1, anchor_hash=b"\x02" * 32, mithril_epoch=0)
    assert marker.exists()


def test_marker_is_valid_json(tmp_path):
    """Sanity: the on-disk format is plain JSON (operator-readable),
    not a custom binary blob. Schema keys are exactly the three
    documented fields.
    """
    marker = tmp_path / "mithril_anchor.json"
    write_mithril_anchor(marker, anchor_slot=42, anchor_hash=b"\xab" * 32, mithril_epoch=7)
    data = json.loads(marker.read_text())
    assert set(data.keys()) == {"anchor_slot", "anchor_hash", "mithril_epoch"}
    assert data["anchor_slot"] == 42
    assert data["anchor_hash"] == "ab" * 32
    assert data["mithril_epoch"] == 7


def test_ensure_derives_the_anchor_from_the_immutable_tip(tmp_path):
    db = open_immutable_db()
    chain = synth_chain(3, start_slot=86_400 * 2 + 5, slot_step=7)
    for blk in chain:
        db.append_block(decode_cardano_disk_block(blk.raw))
    marker = tmp_path / "mithril_anchor.json"

    got = ensure_mithril_anchor(marker, db, epoch_length=86_400)
    assert got == {
        "anchor_slot": chain[-1].slot,
        "anchor_hash": chain[-1].hash,
        "mithril_epoch": 2,
    }
    assert read_mithril_anchor(marker) == got
    db.close_db()


def test_ensure_never_overwrites_an_existing_marker(tmp_path):
    marker = tmp_path / "mithril_anchor.json"
    write_mithril_anchor(marker, anchor_slot=10, anchor_hash=b"\x01" * 32, mithril_epoch=0)
    before = marker.read_bytes()
    db = open_immutable_db()
    for blk in synth_chain(2, start_slot=500):
        db.append_block(decode_cardano_disk_block(blk.raw))

    got = ensure_mithril_anchor(marker, db, epoch_length=86_400)
    assert got == {"anchor_slot": 10, "anchor_hash": b"\x01" * 32, "mithril_epoch": 0}
    assert marker.read_bytes() == before
    db.close_db()


def test_ensure_keeps_a_corrupt_marker_and_returns_none(tmp_path):
    marker = tmp_path / "mithril_anchor.json"
    marker.write_text("{not json")
    db = open_immutable_db()
    for blk in synth_chain(1):
        db.append_block(decode_cardano_disk_block(blk.raw))

    assert ensure_mithril_anchor(marker, db, epoch_length=86_400) is None
    assert marker.read_text() == "{not json"
    db.close_db()


def test_ensure_writes_nothing_for_an_empty_immutable_db(tmp_path):
    marker = tmp_path / "mithril_anchor.json"
    db = open_immutable_db()
    assert ensure_mithril_anchor(marker, db, epoch_length=86_400) is None
    assert not marker.exists()
    db.close_db()
