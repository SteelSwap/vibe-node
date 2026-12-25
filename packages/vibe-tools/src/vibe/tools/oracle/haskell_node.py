"""cardano-node 11.2.4 ``run`` on a host database directory, for the node DB checks.

The M7.2.8 interop checks need the Haskell node itself to open a database
directory that vibe-node also opens: the bytes of the ``protocolMagicId``
marker it writes, exclusion through ``<db>/lock`` in both directions, and the
``clean`` marker across ``SIGTERM`` and ``SIGKILL``. :class:`HaskellNodeOnDb`
runs ``cardano-node run`` from the oracle image (:mod:`vibe.tools.oracle.toolbox`)
as a detached container:

* the database directory is bind-mounted at ``/db``, a copy of the
  configuration at ``/cfg`` (read-only) and a socket directory at ``/ipc``;
* the container has no network (``--network none``) and the topology has no
  peers, so the node only opens its database and starts its servers;
* it runs as the calling user, so the files it writes belong to the test;
* ``docker stop`` sends ``SIGTERM`` and ``docker kill`` sends ``SIGKILL`` to
  ``cardano-node``, which is the container's PID 1 and installs its own
  ``SIGTERM`` handler (``installSigTermHandler``, cardano-node
  ``Cardano/Node/Handlers/TopLevel.hs:108-123``).

The local socket appears once the ChainDB is open and the clean marker has
been removed (``runWith``, ouroboros-consensus-diffusion
``Ouroboros/Consensus/Node.hs:481-547``: ``openChainDB``, then
``continueWithCleanChainDB``, then diffusion), so :meth:`HaskellNodeOnDb.wait_ready`
waits for it.

The node container and this process must share one file system, and so one set
of ``flock`` locks; that holds only where the containers run on the same Linux
kernel as the test process.
:func:`haskell_node_skip_reason` says why these checks cannot run here.
Nothing here runs in CI.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from vibe.tools.oracle.toolbox import DockerOracleToolbox

__all__ = [
    "NO_PEER_TOPOLOGY",
    "HaskellNodeOnDb",
    "haskell_node_skip_reason",
]

NO_PEER_TOPOLOGY: dict[str, object] = {
    "bootstrapPeers": None,
    "localRoots": [],
    "publicRoots": [],
    "useLedgerAfterSlot": -1,
}
"""A topology with no peers of any kind (cardano-node topology file format)."""


def haskell_node_skip_reason(toolbox: DockerOracleToolbox | None = None) -> str | None:
    """Why a Haskell node cannot share a database directory with this process, or None."""
    if sys.platform != "linux":
        return (
            "needs a Linux host: the cardano-node container and this process must share "
            "one file system for <db>/lock (flock) and the marker files, and bind-mounted "
            "files are not visible to the container as the same file system here"
        )
    tb = toolbox or DockerOracleToolbox()
    if not tb.available():
        return (
            f"needs the Haskell oracle image {tb.image!r} (cardano-node 11.2.4): build "
            "infra/haskell-oracle or docker load it (docs/reference/testing.md)"
        )
    return None


class HaskellNodeOnDb:
    """One ``cardano-node run`` container on ``db``; start it again after it ends.

    Args:
        db: host database directory, mounted at ``/db``.
        config_dir: a directory holding ``config.json`` and the files it names
            (genesis files, checkpoints); copied, with ``topology.json``
            replaced by :data:`NO_PEER_TOPOLOGY` and ``GenesisMode`` switched to
            ``PraosMode`` (Genesis needs peers; neither mode changes how the
            database directory is opened).
        toolbox: the oracle image to run.
    """

    def __init__(
        self,
        db: Path,
        config_dir: Path,
        toolbox: DockerOracleToolbox | None = None,
    ) -> None:
        self.db = Path(db)
        self.toolbox = toolbox or DockerOracleToolbox()
        self._work = Path(tempfile.mkdtemp(prefix="haskell-node-"))
        self.cfg = self._work / "cfg"
        self.ipc = self._work / "ipc"
        shutil.copytree(config_dir, self.cfg)
        self.ipc.mkdir()
        (self.cfg / "topology.json").write_text(json.dumps(NO_PEER_TOPOLOGY))
        config_path = self.cfg / "config.json"
        config = json.loads(config_path.read_text())
        body = config.get("Configuration", config)
        if body.get("Consensus", {}).get("ConsensusMode") == "GenesisMode":
            body["Consensus"]["ConsensusMode"] = "PraosMode"
        if body.get("ConsensusMode") == "GenesisMode":
            body["ConsensusMode"] = "PraosMode"
        config_path.write_text(json.dumps(config))
        self.name: str | None = None

    @property
    def socket(self) -> Path:
        return self.ipc / "node.socket"

    def _docker(self, *args: str, timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.toolbox.docker, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def start(self) -> None:
        """Start ``cardano-node run`` on ``db`` (a fresh container)."""
        self.db.mkdir(parents=True, exist_ok=True)
        self.socket.unlink(missing_ok=True)
        self.name = f"vibe-haskell-db-{uuid.uuid4().hex[:12]}"
        cmd = ["run", "-d", "--name", self.name, "--network", "none"]
        if hasattr(os, "getuid"):
            cmd += ["--user", f"{os.getuid()}:{os.getgid()}"]
        cmd += [
            "-v",
            f"{self.db.resolve()}:/db",
            "-v",
            f"{self.cfg}:/cfg:ro",
            "-v",
            f"{self.ipc}:/ipc",
            "--entrypoint",
            "cardano-node",
            self.toolbox.image,
            "run",
            "--config",
            "/cfg/config.json",
            "--topology",
            "/cfg/topology.json",
            "--database-path",
            "/db",
            "--socket-path",
            "/ipc/node.socket",
            "--host-addr",
            "127.0.0.1",
            "--port",
            "3001",
        ]
        r = self._docker(*cmd)
        if r.returncode != 0:
            raise RuntimeError(f"docker run failed ({r.returncode}): {r.stderr.strip()}")

    def logs(self) -> str:
        """Everything the node wrote to stdout and stderr so far."""
        assert self.name is not None
        r = self._docker("logs", self.name)
        return r.stdout + r.stderr

    def running(self) -> bool:
        assert self.name is not None
        r = self._docker("inspect", "--format", "{{.State.Running}}", self.name)
        return r.stdout.strip() == "true"

    def wait_until(self, done: Callable[[], bool], timeout: float, what: str) -> None:
        """Poll ``done`` until it holds; fail with the node's log if it never does."""
        deadline = time.monotonic() + timeout
        while not done():
            if time.monotonic() > deadline:
                raise TimeoutError(f"cardano-node: {what} not seen in {timeout} s\n{self.logs()}")
            time.sleep(0.2)

    def wait_ready(self, timeout: float = 300.0) -> None:
        """Wait for the local socket: the ChainDB is open and ``clean`` was removed."""

        def ready() -> bool:
            if self.socket.exists():
                return True
            if not self.running():
                raise RuntimeError(f"cardano-node exited before it was ready\n{self.logs()}")
            return False

        self.wait_until(ready, timeout, "the local socket")

    def wait_exit(self, timeout: float = 300.0) -> int:
        """Wait for the node to exit; return its exit status."""
        assert self.name is not None
        r = self._docker("wait", self.name, timeout=timeout)
        return int(r.stdout.strip())

    def stop(self, timeout: float = 120.0) -> int:
        """``SIGTERM`` (``docker stop``); return the exit status."""
        assert self.name is not None
        self._docker("stop", "-t", str(int(timeout)), self.name, timeout=timeout + 30)
        return self.wait_exit()

    def kill(self) -> int:
        """``SIGKILL`` (``docker kill``); return the exit status."""
        assert self.name is not None
        self._docker("kill", "--signal", "KILL", self.name)
        return self.wait_exit()

    def remove(self) -> None:
        """Remove the container (killing it if it still runs)."""
        if self.name is not None:
            self._docker("rm", "-f", self.name)

    def close(self) -> None:
        """Remove the container and the copied configuration."""
        self.remove()
        shutil.rmtree(self._work, ignore_errors=True)
