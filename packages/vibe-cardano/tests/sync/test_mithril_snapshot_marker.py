"""Regression test for VNODE-416 Step 0 — the Mithril anchor marker file.

The marker records ``(anchor_slot, anchor_hash, mithril_epoch)`` at the
moment a Mithril snapshot is imported. Without it, ``run.py`` defaults
``anchor_slot = tip_slot`` and ``replay_cred_stakes`` becomes a no-op
that still flips ``_replay_complete=True`` — silently telling the forge
interlock that replay is done when it hasn't run.

These tests cover the round-trip (write → read) and the corrupt-marker
fallback. The integration with ``import_mithril_snapshot`` itself is
exercised through the marker contract, not the full block-import path.
"""

from __future__ import annotations

import json

import pytest

from vibe.cardano.sync.mithril import (
    read_mithril_anchor,
    write_mithril_anchor,
)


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
