"""Power loss while a ledger snapshot is written: the next start never trusts a partial one.

``implTakeSnapshot`` (V2/InMemory.hs:189-227) writes the directory, the
``state`` file, the ``tables`` file and the ``meta`` file last, each opened
``MustBeNew`` and none fsynced. ``loadSnapshot`` (:227-275) reads ``meta``
before anything else. So a write cut short anywhere leaves a snapshot that
fails with ``ReadMetadataError`` (no ``meta`` yet, or half of it) and never one
that loads with wrong contents; once ``meta`` is complete (a kill at its close)
the snapshot is whole and loads. And because ``implTakeSnapshot`` skips a name that is already listed,
the same snapshot is not written again over the partial one (Haskell's
initialisation deletes it, as a temporary snapshot that failed to load: part 2).

``snapshot_sigkill_child.py`` writes the 1349 devnet snapshot and SIGKILLs
itself at its ``k``-th file operation (mid-``write`` for each file), for every
``k`` until a run completes.
"""

from __future__ import annotations

import json
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.ledger_db import snapshots as sn
from vibe.cardano.storage.ledger_db.api import (
    InitFailureRead,
    MetadataFileDoesNotExist,
    MetadataInvalid,
    ReadMetadataError,
)

REPO = Path(__file__).resolve().parents[5]
SRC = REPO / "tests/conformance/vectors/ledger/devnet-conway/snapshot/1349_db-analyser"
CHAIN = REPO / "tests/conformance/vectors/ledger/devnet-conway/chain.json"
CHILD = Path(__file__).with_name("snapshot_sigkill_child.py")

if not SRC.is_dir():
    pytest.skip("m7.0.10 ledger snapshot vectors not present", allow_module_level=True)


def test_a_killed_snapshot_write_never_loads_wrong(tmp_path: Path) -> None:
    chain = json.loads(CHAIN.read_text())
    tip = RealPoint(chain["tip_slot"], bytes.fromhex(chain["tip_hash"]))
    codec = sn.opaque_codec(lambda _st: tip)
    ds = sn.snapshot_from_path(SRC.name)
    outcomes: list[str] = []
    for k in range(64):
        out = tmp_path / f"run{k}"
        out.mkdir()
        p = subprocess.run(
            [
                sys.executable,
                str(CHILD),
                str(SRC),
                str(out),
                str(tip.slot),
                tip.hash.hex(),
                str(k),
            ],
            capture_output=True,
            timeout=120,
        )
        fs = io_has_fs(MountPoint(str(out)))
        got = sn.load_snapshot(fs, codec, ds) if (out / SRC.name).exists() else None
        if p.returncode == 0:
            assert p.stdout == b"done\n"
            assert isinstance(got, sn.LoadedSnapshot)
            for f in ("state", "tables", "meta"):
                assert (out / SRC.name / f).read_bytes() == (SRC / f).read_bytes()
            outcomes.append("complete")
            break
        assert p.returncode == -signal.SIGKILL, p.stderr.decode()
        if got is None:
            outcomes.append("nothing")
            continue
        if isinstance(got, sn.LoadedSnapshot):
            # Killed after the meta write (at its close): the snapshot is whole.
            for f in ("state", "tables", "meta"):
                assert (out / SRC.name / f).read_bytes() == (SRC / f).read_bytes()
            outcomes.append("loaded")
            continue
        assert isinstance(got, InitFailureRead), (k, got)
        assert isinstance(got.error, ReadMetadataError), (k, got)
        assert isinstance(got.error.error, MetadataFileDoesNotExist | MetadataInvalid), (k, got)
        outcomes.append(type(got.error.error).__name__)
        # The partial snapshot is listed, so taking it again writes nothing.
        loaded = sn.load_snapshot(io_has_fs(MountPoint(str(SRC.parent))), codec, ds)
        assert isinstance(loaded, sn.LoadedSnapshot)
        before = sorted(p.name for p in (out / SRC.name).iterdir())
        again = sn.take_snapshot(
            fs,
            codec,
            lambda _e: None,
            ds.ds_suffix,
            loaded.state,
            sn.in_memory_take_handle_snapshot(fs, codec, loaded.tables),
        )
        assert again is None
        assert sorted(p.name for p in (out / SRC.name).iterdir()) == before
    else:
        pytest.fail("the child never completed")
    # k=0 before the directory; k=1..8 inside the state and tables writes and
    # before the meta is opened; k=9 halfway through the meta; k=10 at its close.
    assert outcomes == [
        "nothing",
        *["MetadataFileDoesNotExist"] * 8,
        "MetadataInvalid",
        "loaded",
        "complete",
    ]
