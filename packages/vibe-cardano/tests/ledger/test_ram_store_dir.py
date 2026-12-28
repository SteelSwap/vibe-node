"""The store liveness tests' directory is on ``/dev/shm`` wherever there is one (M7.8.16d)."""

from __future__ import annotations

from pathlib import Path

from vibe.cardano.testing.ram_dir import RAM_ROOT, ram_root


def test_ram_store_dir_is_on_the_ram_filesystem_when_there_is_one(
    ram_store_dir: Path, tmp_path: Path
) -> None:
    """On ``/dev/shm`` when it exists (Linux, the CI runners), else ``tmp_path`` (macOS).

    A silent fall-back on a machine with ``/dev/shm`` would put the liveness tests back on
    the loaded disk, whose syncs they then time (``vibe.cardano.testing.ram_dir``).
    """
    assert ram_store_dir.is_dir() and not any(ram_store_dir.iterdir())
    if ram_root() is None:
        assert ram_store_dir == tmp_path
    else:
        assert ram_store_dir.parent == RAM_ROOT
        (ram_store_dir / "probe").write_bytes(b"x")
