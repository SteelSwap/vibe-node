"""infra/preview-sync/scripts/migrate-mithril-db.sh, the one-time M7.2.7
migration of the preview deployment to a Haskell-layout database, run on
temporary directories.

The script runs in a Debian container with GNU ``cp``; where the host ``cp``
has no ``--reflink`` (BSD), a shim on ``PATH`` drops the flag, which is what
``--reflink=auto`` does on a file system without reflinks.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[4] / "infra/preview-sync/scripts/migrate-mithril-db.sh"

pytestmark = pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX sh")


def _cp_shim(tmp: Path) -> str:
    probe = subprocess.run(
        ["cp", "--reflink=auto", str(SCRIPT), str(tmp / "probe")], capture_output=True
    )
    if probe.returncode == 0:
        return os.environ["PATH"]
    shim = tmp / "shim"
    shim.mkdir()
    real = shutil.which("cp")
    (shim / "cp").write_text(
        "#!/bin/sh\n"
        'for a; do shift; [ "$a" = --reflink=auto ] || set -- "$@" "$a"; done\n'
        f'exec {real} "$@"\n'
    )
    (shim / "cp").chmod(0o755)
    return f"{shim}{os.pathsep}{os.environ['PATH']}"


def _tree(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()
    }


@pytest.fixture
def dirs(tmp_path: Path):
    src = tmp_path / "mithril" / "db"
    (src / "immutable").mkdir(parents=True)
    (src / "ledger" / "131241600").mkdir(parents=True)
    (src / "immutable" / "00000.chunk").write_bytes(b"chunk")
    (src / "immutable" / "00000.primary").write_bytes(b"primary")
    (src / "immutable" / "00000.secondary").write_bytes(b"secondary")
    (src / "ledger" / "131241600" / "state").write_bytes(b"state")
    old = tmp_path / "old"
    old.mkdir()
    (old / "praos_state.json").write_text("{}")
    (old / "stake_oracle.json").write_text("[]")
    (old / "praos_state.cache.json").write_text("{}")
    (old / "immutable").mkdir()
    (old / "immutable" / "legacy.dat").write_bytes(b"legacy")
    dst = tmp_path / "data"
    dst.mkdir()
    return src, old, dst, _cp_shim(tmp_path)


def _run(src: Path, old: Path, dst: Path, path: str, **env: str):
    e = {
        **os.environ,
        "PATH": path,
        "SRC": str(src),
        "OLD": str(old),
        "DST": str(dst),
        "SKIP_SPACE_CHECK": "1",
        **env,
    }
    return subprocess.run(["sh", str(SCRIPT)], env=e, capture_output=True, text=True)


def test_copies_the_mithril_db_and_carries_nothing_by_default(dirs) -> None:
    src, old, dst, path = dirs
    src_before, old_before = _tree(src), _tree(old)

    res = _run(src, old, dst, path)
    assert res.returncode == 0, res.stderr

    got = _tree(dst)
    for name, data in src_before.items():
        assert got[name] == data
    assert got["protocolMagicId"] == b"2"
    # Nothing comes from the old layout by default: the node reads no nonce
    # or stake oracle file (RUN-14, M7.8.18a).
    assert "stake_oracle.json" not in got
    assert "praos_state.json" not in got
    assert "praos_state.cache.json" not in got
    assert "immutable/legacy.dat" not in got
    assert not (dst / ".migrating").exists()
    # Sources untouched.
    assert _tree(src) == src_before
    assert _tree(old) == old_before


def test_is_idempotent(dirs) -> None:
    src, old, dst, path = dirs
    assert _run(src, old, dst, path).returncode == 0
    (dst / "volatile").mkdir()
    (dst / "volatile" / "blocks-0.dat").write_bytes(b"synced since")
    before = _tree(dst)

    res = _run(src, old, dst, path)
    assert res.returncode == 0, res.stderr
    assert "already migrated" in res.stdout
    assert _tree(dst) == before


def test_refuses_a_non_empty_target(dirs) -> None:
    src, old, dst, path = dirs
    (dst / "something").write_text("not ours")
    res = _run(src, old, dst, path)
    assert res.returncode == 1
    assert "refusing a non-empty target" in res.stderr
    assert _tree(dst) == {"something": b"not ours"}


def test_redoes_an_interrupted_copy(dirs) -> None:
    src, old, dst, path = dirs
    (dst / ".migrating").write_bytes(b"")
    (dst / "immutable").mkdir()
    (dst / "immutable" / "00000.chunk").write_bytes(b"chu")  # torn copy
    res = _run(src, old, dst, path)
    assert res.returncode == 0, res.stderr
    assert (dst / "immutable" / "00000.chunk").read_bytes() == b"chunk"
    assert not (dst / ".migrating").exists()


def test_keeps_an_existing_marker_and_honours_carry(dirs) -> None:
    src, old, dst, path = dirs
    (src / "protocolMagicId").write_text("2")
    res = _run(src, old, dst, path, CARRY="stake_oracle.json")
    assert res.returncode == 0, res.stderr
    assert (dst / "stake_oracle.json").read_bytes() == b"[]"
    assert not (dst / "praos_state.json").exists()
    assert (dst / "protocolMagicId").read_text() == "2"


def test_carries_named_files(dirs) -> None:
    src, old, dst, path = dirs
    res = _run(src, old, dst, path, CARRY="praos_state.json stake_oracle.json")
    assert res.returncode == 0, res.stderr
    assert (dst / "praos_state.json").read_bytes() == b"{}"
    assert (dst / "stake_oracle.json").read_bytes() == b"[]"


def test_rejects_a_source_without_immutable(dirs, tmp_path: Path) -> None:
    _src, old, dst, path = dirs
    res = _run(tmp_path / "nope", old, dst, path)
    assert res.returncode == 1
    assert "not a Mithril download" in res.stderr


def test_space_check(dirs) -> None:
    src, old, dst, path = dirs
    res = _run(src, old, dst, path, SKIP_SPACE_CHECK="0")
    # A few KiB always fit in the temporary directory.
    assert res.returncode == 0, res.stderr
