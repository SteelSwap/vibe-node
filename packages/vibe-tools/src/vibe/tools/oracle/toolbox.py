"""The Haskell oracle toolbox: cardano-node 11.2.4 release binaries via ``docker run``.

Implements :class:`vibe.tools.oracle.types.OracleToolbox` by running the
binaries of the ``infra/haskell-oracle`` image (the official 11.2.4 linux
release tarball; Haskell ``releaseBins``, vendor/cardano-node/flake.nix:353-368)
with ``docker run --rm``. Host paths passed to a method are bind-mounted into
the container: a file's parent directory, or a directory itself, at
``/mnt/m<N>``.

The image is pinned by image ID (rework plan Q1: no registry push; distribute
with ``docker save``/``docker load`` or rebuild, the build is reproducible).
:meth:`DockerOracleToolbox.is_pinned` checks the local image against
:data:`PINNED_IMAGES`; ``infra/haskell-oracle/README.md`` records the same IDs.

Nothing here runs in CI: tests that use the toolbox are marked ``oracle``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from vibe.tools.oracle.types import (
    ApplyTxResult,
    DbAnalyserOutput,
    DecodeResult,
    Era,
    PingTip,
    QueryTipOutput,
    ToolVersion,
)

__all__ = [
    "DEFAULT_IMAGE",
    "IMAGE_ENV",
    "PINNED_IMAGES",
    "TEXT_ENVELOPE_TX_TYPES",
    "DockerOracleToolbox",
    "ImagePin",
    "ToolboxError",
    "is_ledger_rejection",
    "parse_ping_tip",
    "parse_query_tip",
    "parse_stored_snapshot_slot",
    "parse_txid",
    "parse_version",
    "ping_hex_str",
    "text_envelope_tx",
]

IMAGE_ENV = "VIBE_ORACLE_IMAGE"
DEFAULT_IMAGE = "vibe-node/haskell-oracle:11.2.4"


@dataclass(frozen=True, slots=True)
class ImagePin:
    """A pinned build of ``infra/haskell-oracle`` for one architecture.

    ``manifest_digest`` is the image ID under Docker's containerd image store;
    ``config_digest`` is the image ID under the classic (overlay2) store.
    """

    arch: str
    manifest_digest: str
    config_digest: str


PINNED_IMAGES: tuple[ImagePin, ...] = (
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:66690566d32fb64989f0a1747fa7db48222e9764daf6ff72b5bab7bd3a3c5496",
        config_digest="sha256:c7e9f7a5fcf99c7cc4cd4be06e0117ca42ecfe84c5f435bb328b0754207fba15",
    ),
    ImagePin(
        arch="amd64",
        manifest_digest="sha256:350947b77d214a89c21bba1a50e1ba28f228d334916a6aa6a8914a6818468f62",
        config_digest="sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38",
    ),
)

# Text-envelope ``type`` of a signed tx per era, as cardano-api writes it.
TEXT_ENVELOPE_TX_TYPES: Mapping[str, str] = {
    "shelley": "Tx ShelleyEra",
    "allegra": "Tx AllegraEra",
    "mary": "Tx MaryEra",
    "alonzo": "Tx AlonzoEra",
    "babbage": "Tx BabbageEra",
    "conway": "Tx ConwayEra",
    "dijkstra": "Tx DijkstraEra",
}

# Eras cardano-cli 11.7.0.0 has era command groups for (``cardano-cli --help``).
_CLI_ERAS = frozenset({"conway", "dijkstra"})

# A ledger rejection in ``transaction submit`` output: the node answered
# MsgRejectTx, which cardano-api reports as a ``TxValidationErrorInCardanoMode``
# (``ShelleyTxValidationError``/``ByronTxValidationError`` or
# ``TxValidationEraMismatch``; cardano-submit-api matches the same constructors,
# vendor/cardano-node/cardano-submit-api/src/Cardano/TxSubmit/Types.hs:77-93).
# cardano-cli 11.7.0.0 prints it after "Error while submitting tx: ". Any other
# failure (socket missing, handshake refused or ``VersionMismatch``, client-side
# era or decode checks, ...) raises instead of being reported as a rejection.
_REJECTION = re.compile(
    r"Error while submitting tx: "
    r"(?:ShelleyTxValidationError|ByronTxValidationError|TxValidationEraMismatch)\b"
)

# cardano-testnet locates cardano-cli and cardano-node through these variables
# (without them it looks for a cabal ``plan.json`` and fails), so every
# toolbox container gets them.
_TESTNET_TOOL_ENV: Mapping[str, str] = {
    "CARDANO_CLI": "/opt/cardano-node/bin/cardano-cli",
    "CARDANO_NODE": "/opt/cardano-node/bin/cardano-node",
}


class ToolboxError(RuntimeError):
    """A toolbox command failed for a reason other than a Haskell verdict."""

    def __init__(self, argv: Sequence[str], returncode: int, stdout: str, stderr: str) -> None:
        super().__init__(
            f"{' '.join(argv)} exited {returncode}: {(stderr or stdout).strip()[:2000]}"
        )
        self.argv = tuple(argv)
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


# ---------------------------------------------------------------------------
# Output parsers (pure; unit-tested on output recorded from the 11.2.4 binaries)
# ---------------------------------------------------------------------------

_VERSION_LINE = re.compile(r"^(?P<tool>\S+?),? (?P<rest>.*)$")
_GIT_REV = re.compile(r"^git rev (?P<rev>[0-9a-f]{40})$", re.MULTILINE)


def parse_version(tool: str, text: str) -> ToolVersion:
    """Parse ``<tool> --version`` output.

    ``cardano-node 11.2.4 - linux-aarch64 - ghc-9.6`` / ``git rev <sha>``.
    """
    first = text.strip().splitlines()[0] if text.strip() else ""
    parts = [p.strip() for p in first.split(" - ")]
    m = _VERSION_LINE.match(parts[0])
    version = m.group("rest").split()[-1] if m and m.group("rest") else parts[0]
    platform = parts[1] if len(parts) > 1 else None
    rev = _GIT_REV.search(text)
    return ToolVersion(
        tool=tool,
        version=version,
        platform=platform,
        git_rev=rev.group("rev") if rev else None,
        raw=text.strip(),
    )


def parse_txid(text: str) -> bytes:
    """Parse ``transaction txid`` output: ``{"txhash": "<hex>"}`` (default JSON) or hex."""
    text = text.strip()
    if text.startswith("{"):
        text = json.loads(text)["txhash"]
    raw = bytes.fromhex(text)
    if len(raw) != 32:
        raise ValueError(f"tx id is {len(raw)} bytes, expected 32")
    return raw


def _json_values(text: str) -> list[object]:
    text = text.strip()
    try:
        return [json.loads(text)]
    except json.JSONDecodeError:
        out = []
        for line in text.splitlines():
            line = line.strip()
            if line.startswith(("{", "[")):
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return out


def ping_hex_str(raw: bytes) -> str:
    """Render a hash as ``cardano-cli ping`` prints it.

    Port of ``hexStr`` (vendor/ouroboros-network/cardano-diffusion/ping/
    Cardano/Network/Ping.hs:530-531): ``"0x"`` then each byte with
    ``Formatting.hex``, which does not zero-pad (``0x0a`` prints as ``a``).
    """
    return "0x" + "".join(format(b, "x") for b in raw)


def _ping_hash_bytes(hash_hex: str) -> bytes | None:
    """The bytes of a ``hexStr`` string when unambiguous, else None.

    Only the empty hash (``"0x"``) and 64 digits (every byte printed with two
    digits) decode to a unique 32-byte hash.
    """
    if not hash_hex.startswith("0x"):
        raise ValueError(f"ping hash {hash_hex!r} lacks hexStr's 0x prefix")
    digits = hash_hex[2:]
    if digits == "":
        return b""
    if len(digits) == 64:
        return bytes.fromhex(digits)
    return None


def parse_ping_tip(text: str) -> PingTip:
    """Parse ``cardano-cli ping --mode tip --json --quiet`` output.

    The tip object is ``PingTip``'s ``ToJSON`` (Ping.hs:555-561), possibly with
    a ``host`` key added by ``WithHost`` (Ping.hs:1426-1431). Its ``hash`` is
    ``hexStr`` output (see :func:`ping_hex_str`).
    """
    stack: list[object] = _json_values(text)
    while stack:
        v = stack.pop(0)
        if isinstance(v, list):
            stack.extend(v)
        elif isinstance(v, dict):
            if "slotNo" in v and "blockNo" in v:
                hash_hex = str(v["hash"])
                return PingTip(
                    slot_no=int(v["slotNo"]),
                    hash_hex=hash_hex,
                    hash=_ping_hash_bytes(hash_hex),
                    block_no=int(v["blockNo"]),
                    rtt_s=float(v.get("rtt", 0.0)),
                )
            stack.extend(x for x in v.values() if isinstance(x, (dict, list)))
    raise ValueError(f"no tip in ping output: {text[:500]!r}")


def parse_query_tip(text: str) -> QueryTipOutput:
    """Parse ``cardano-cli query tip`` JSON output."""
    v = json.loads(text)

    def opt_int(key: str) -> int | None:
        return int(v[key]) if v.get(key) is not None else None

    return QueryTipOutput(
        era=str(v["era"]),
        sync_progress=v.get("syncProgress"),
        slot=opt_int("slot"),
        hash=bytes.fromhex(v["hash"]) if v.get("hash") else None,
        block=opt_int("block"),
        epoch=opt_int("epoch"),
        slot_in_epoch=opt_int("slotInEpoch"),
        slots_to_epoch_end=opt_int("slotsToEpochEnd"),
    )


def is_ledger_rejection(text: str) -> bool:
    """True if failed ``transaction submit`` output is the node's ledger rejection."""
    return _REJECTION.search(text) is not None


_SNAPSHOT_STORED = re.compile(r"Snapshot stored at SlotNo (?P<slot>\d+)")


def parse_stored_snapshot_slot(trace: str) -> int | None:
    """The slot of the last ``SnapshotStoredEvent`` in a db-analyser trace.

    ``storeLedgerStateAt`` snapshots the ledger at the first block at or after
    the requested slot (or at the last good block on a ledger error) and
    traces ``Snapshot stored at SlotNo N`` (vendor/ouroboros-consensus/
    ouroboros-consensus-cardano/src/unstable-cardano-tools/Cardano/Tools/
    DBAnalyser/Analysis.hs:285-286, :442-498).
    """
    found = _SNAPSHOT_STORED.findall(trace)
    return int(found[-1]) if found else None


def text_envelope_tx(tx_cbor: bytes, era: Era) -> str:
    """Wrap a signed tx's CBOR in a cardano-api text envelope."""
    return json.dumps(
        {"type": TEXT_ENVELOPE_TX_TYPES[era], "description": "", "cborHex": tx_cbor.hex()}
    )


# ---------------------------------------------------------------------------
# docker run
# ---------------------------------------------------------------------------


@dataclass
class _Mounts:
    """Host paths bind-mounted at ``/mnt/m<N>``, one mount per host directory."""

    dirs: dict[str, tuple[str, bool]] = field(default_factory=dict)  # host dir -> (ctr dir, ro)

    def _dir(self, host_dir: Path, read_only: bool) -> PurePosixPath:
        key = str(host_dir.resolve())
        if key in self.dirs:
            ctr, ro = self.dirs[key]
            self.dirs[key] = (ctr, ro and read_only)
        else:
            ctr = f"/mnt/m{len(self.dirs)}"
            self.dirs[key] = (ctr, read_only)
        return PurePosixPath(self.dirs[key][0])

    def file(self, host_path: str | os.PathLike[str], read_only: bool = True) -> str:
        p = Path(host_path)
        return str(self._dir(p.parent, read_only) / p.name)

    def directory(self, host_path: str | os.PathLike[str], read_only: bool = False) -> str:
        return str(self._dir(Path(host_path), read_only))

    def args(self) -> list[str]:
        out: list[str] = []
        for host, (ctr, ro) in self.dirs.items():
            out += ["-v", f"{host}:{ctr}{':ro' if ro else ''}"]
        return out


class DockerOracleToolbox:
    """:class:`~vibe.tools.oracle.types.OracleToolbox` over ``docker run --rm``.

    Args:
        image: image reference; defaults to ``$VIBE_ORACLE_IMAGE`` or
            :data:`DEFAULT_IMAGE`.
        docker: the docker CLI.
        network: ``docker run --network`` value, e.g. ``host`` or a compose
            network, so ``ping_tip`` can reach a node.
        extra_run_args: more ``docker run`` arguments.
        timeout_s: per-command timeout.
    """

    def __init__(
        self,
        image: str | None = None,
        *,
        docker: str = "docker",
        network: str | None = None,
        extra_run_args: Sequence[str] = (),
        timeout_s: float = 600.0,
    ) -> None:
        self.image = image or os.environ.get(IMAGE_ENV) or DEFAULT_IMAGE
        self.docker = docker
        self.network = network
        self.extra_run_args = tuple(extra_run_args)
        self.timeout_s = timeout_s

    # -- image -------------------------------------------------------------

    def image_id(self) -> str | None:
        """The local image's ID, or None if docker or the image is missing."""
        try:
            r = subprocess.run(
                [self.docker, "image", "inspect", "--format", "{{.Id}}", self.image],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return None
        return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None

    def available(self) -> bool:
        """True if docker runs and the image is present locally."""
        return self.image_id() is not None

    def is_pinned(self) -> bool:
        """True if the local image is one of :data:`PINNED_IMAGES`."""
        iid = self.image_id()
        return iid is not None and any(
            iid in (p.manifest_digest, p.config_digest) for p in PINNED_IMAGES
        )

    # -- running -----------------------------------------------------------

    def run(
        self,
        *argv: str,
        mounts: _Mounts | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        """Run ``argv`` in a fresh container; raise :class:`ToolboxError` on failure if ``check``."""
        cmd = [self.docker, "run", "--rm", "--entrypoint", argv[0]]
        for var, path in _TESTNET_TOOL_ENV.items():
            cmd += ["-e", f"{var}={path}"]
        if hasattr(os, "getuid"):
            cmd += ["--user", f"{os.getuid()}:{os.getgid()}"]
        if self.network:
            cmd += ["--network", self.network]
        cmd += [*(mounts.args() if mounts else []), *self.extra_run_args, self.image, *argv[1:]]
        r = subprocess.run(
            cmd, capture_output=True, text=True, timeout=self.timeout_s, check=False
        )
        if check and r.returncode != 0:
            raise ToolboxError(argv, r.returncode, r.stdout, r.stderr)
        return r

    # -- OracleToolbox -----------------------------------------------------

    def version(self, tool: str) -> ToolVersion:
        """``<tool> --version``."""
        r = self.run(tool, "--version")
        return parse_version(tool, r.stdout or r.stderr)

    def query_tip(self, socket: str, magic: int) -> QueryTipOutput:
        """``cardano-cli query tip --socket-path S --testnet-magic M``."""
        m = _Mounts()
        sock = m.file(socket, read_only=False)
        r = self.run(
            "cardano-cli",
            "query",
            "tip",
            "--socket-path",
            sock,
            "--testnet-magic",
            str(magic),
            mounts=m,
        )
        return parse_query_tip(r.stdout)

    def ping_tip(self, host: str, port: int, magic: int) -> PingTip:
        """``cardano-cli ping --mode tip --json --quiet -c 1 -m MAGIC HOST:PORT`` (N2N)."""
        addr = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        r = self.run(
            "cardano-cli",
            "ping",
            "--mode",
            "tip",
            "--json",
            "--quiet",
            "--count",
            "1",
            "--network-magic",
            str(magic),
            addr,
        )
        return parse_ping_tip(r.stdout)

    def _cli_era(self, era: Era) -> str:
        if era not in _CLI_ERAS:
            raise ValueError(f"cardano-cli 11.7.0.0 has no '{era}' era commands")
        return era

    def submit_tx(
        self, socket: str, magic: int, tx_cbor: bytes, era: Era = "conway"
    ) -> ApplyTxResult:
        """``cardano-cli <era> transaction submit`` over N2C.

        A ledger rejection becomes ``accepted=False`` with the CLI's error text
        (cardano-cli does not print the ``ApplyTxErr`` CBOR); any other failure
        raises :class:`ToolboxError`.
        """
        cli_era = self._cli_era(era)
        with tempfile.TemporaryDirectory(prefix="vibe-oracle-") as tmp:
            tx_file = Path(tmp) / "tx.json"
            tx_file.write_text(text_envelope_tx(tx_cbor, era))
            m = _Mounts()
            argv = [
                "cardano-cli",
                cli_era,
                "transaction",
                "submit",
                "--tx-file",
                m.file(tx_file),
                "--socket-path",
                m.file(socket, read_only=False),
                "--testnet-magic",
                str(magic),
            ]
            r = self.run(*argv, mounts=m, check=False)
        if r.returncode == 0:
            return ApplyTxResult(True, self.txid(tx_cbor, era).hash, None, None)
        text = (r.stderr + r.stdout).strip()
        if is_ledger_rejection(text):
            return ApplyTxResult(False, None, None, text)
        raise ToolboxError(argv, r.returncode, r.stdout, r.stderr)

    def txid(self, tx_cbor: bytes, era: Era = "conway") -> DecodeResult:
        """``cardano-cli <era> transaction txid --tx-file`` on the text-envelope-wrapped tx.

        A tx the CLI cannot deserialise is ``ok=False`` with its error text.
        """
        cli_era = self._cli_era(era)
        with tempfile.TemporaryDirectory(prefix="vibe-oracle-") as tmp:
            tx_file = Path(tmp) / "tx.json"
            tx_file.write_text(text_envelope_tx(tx_cbor, era))
            m = _Mounts()
            r = self.run(
                "cardano-cli",
                cli_era,
                "transaction",
                "txid",
                "--tx-file",
                m.file(tx_file),
                mounts=m,
                check=False,
            )
        if r.returncode != 0:
            return DecodeResult(False, None, (r.stderr or r.stdout).strip())
        return DecodeResult(True, parse_txid(r.stdout), None)

    def query(self, socket: str, magic: int, what: str, *args: str, era: Era = "conway") -> object:
        """``cardano-cli <era> query <what> ... ARGS``; JSON output parsed, else the text."""
        m = _Mounts()
        r = self.run(
            "cardano-cli",
            self._cli_era(era),
            "query",
            what,
            "--socket-path",
            m.file(socket, read_only=False),
            "--testnet-magic",
            str(magic),
            *args,
            mounts=m,
        )
        try:
            return json.loads(r.stdout)
        except json.JSONDecodeError:
            return r.stdout

    def db_analyser(self, db: str, config: str, *analysis: str) -> DbAnalyserOutput:
        """``db-analyser --db DB --config CONFIG ANALYSIS...``.

        Returns stdout and the stderr trace separately (most analyses report
        through the trace; see :class:`~vibe.tools.oracle.types.DbAnalyserOutput`).
        The config's directory is mounted read-only, so genesis files must sit
        under it (as cardano-testnet and the release ``share/`` lay them out).
        """
        m = _Mounts()
        r = self.run(
            "db-analyser",
            "--db",
            m.directory(db),
            "--config",
            m.file(config),
            *analysis,
            mounts=m,
        )
        return DbAnalyserOutput(stdout=r.stdout, trace=r.stderr)

    def store_ledger(self, db: str, config: str, slot: int) -> str:
        """``db-analyser --store-ledger SLOT``; returns ``<db>/ledger/<N>_db-analyser``.

        ``N`` is the slot db-analyser reports in ``Snapshot stored at SlotNo N``:
        the first block at or after ``slot``, not necessarily ``slot`` itself.
        The directory name is ``snapshotToDirName`` with the ``db-analyser``
        suffix (Analysis.hs:490-498; vendor/ouroboros-consensus/
        ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/
        LedgerDB/Snapshots.hs:438-444).
        """
        out = self.db_analyser(db, config, "--store-ledger", str(slot))
        stored = parse_stored_snapshot_slot(out.trace)
        if stored is None:
            raise ToolboxError(
                ("db-analyser", "--store-ledger", str(slot)), 0, out.stdout, out.trace
            )
        path = Path(db) / "ledger" / f"{stored}_db-analyser"
        if not path.is_dir():
            raise FileNotFoundError(f"db-analyser reported a snapshot at {stored}, no {path}")
        return str(path)

    def synthesize(
        self, config: str, creds: str, db: str, slots: int, *, force: bool = False
    ) -> str:
        """``db-synthesizer --config C --db D --bulk-credentials-file F --slots N``."""
        m = _Mounts()
        argv = [
            "db-synthesizer",
            "--config",
            m.file(config),
            "--db",
            m.directory(db),
            "--bulk-credentials-file",
            m.file(creds),
            "--slots",
            str(slots),
        ]
        if force:
            argv.append("-f")
        self.run(*argv, mounts=m)
        return db
