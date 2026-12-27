"""cardano-cli 11.7.0.0 over N2C: the frozen 11.2.4 transcript and the two-socket differential.

Module m7.8.17a (finding N2C-16). The evaluator drives a node with
``cardano-cli``; this module is how vibe is held to what that tool actually
sends and what the Haskell node answers:

* :func:`load_transcript` reads ``tests/conformance/vectors/network/n2c_cli.jsonl``,
  captured by ``infra/ledger-oracle/scripts/n2c_cli_capture.py`` (cardano-cli
  through a recording proxy in front of a peerless 11.2.4 node);
* :func:`messages` and :func:`exchanges` turn a connection's SDUs back into
  whole messages per mini-protocol and direction, and pair each client message
  with the server reply its protocol state gives it;
* :func:`run_differential` runs every :data:`COMMANDS` entry against a Haskell
  node and vibe, through a recording proxy on each side, and compares exit
  code, stdout, stderr and the N2C messages connection by connection.

Message splitting follows the mux and the codecs, at the 11.2.4 pins
(paths under vendor/ouroboros-network):

* SDUs: ``encodeSDU``/``decodeSDUHeader`` (network-mux/src/Network/Mux/Codec.hs:39-90);
  the SDU boundaries and timestamps carry no meaning above the mux, so the
  payloads of one mini-protocol and direction are concatenated
  (``Network.Mux.Ingress`` appends them to the mini-protocol's queue) and cut
  into whole CBOR terms with vibe's cborg-rules reader
  (``Decoder.with_slice(skip_term)``), as the protocol driver's incremental
  decoder does (``runDecoderWithLimit``,
  ouroboros-network/framework/lib/Ouroboros/Network/Driver/Limits.hs:281-330);
* which client messages get a reply: the protocol state machines
  (the ``StateAgency`` instances of ``LocalStateQuery/Type.hs``,
  ``LocalTxMonitor/Type.hs``, ``LocalTxSubmission/Type.hs`` and
  ``Handshake/Type.hs``) and the message keys of their codecs (LocalStateQuery/Codec.hs:75-141,
  LocalTxMonitor/Codec.hs:59-113, LocalTxSubmission/Codec.hs:101-128,
  Handshake/Codec.hs:108-163, ChainSync/Codec.hs:106-139).

The recording proxy and the command table live in the capture script (they run
inside the devnet-init image, standard library only); this module loads that
file, so both sides use one definition.

No Haskell counterpart: test tooling.
"""

from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import shutil
import sys
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

REPO = Path(__file__).resolve().parents[6]
CAPTURE_SCRIPT = REPO / "infra/ledger-oracle/scripts/n2c_cli_capture.py"
VECTORS = REPO / "tests/conformance/vectors/network"
TRANSCRIPT = VECTORS / "n2c_cli.jsonl"
META = VECTORS / "n2c_cli.meta.json"
FIXTURE = VECTORS / "n2c-cli"

HANDSHAKE = 0
LOCAL_CHAIN_SYNC = 5
LOCAL_TX_SUBMISSION = 6
LOCAL_STATE_QUERY = 7
LOCAL_TX_MONITOR = 9
C2S = "c2s"
S2C = "s2c"

#: Client message keys answered by exactly one server message, per mini-protocol.
#: The other client keys (LSQ ``MsgRelease`` 5 and ``MsgDone`` 7, LTM
#: ``MsgRelease`` 3 and ``MsgDone`` 0, LTS ``MsgDone`` 3, chain-sync
#: ``MsgDone`` 7) move to a state where the client has agency again, or end the
#: protocol, so no reply follows. A handshake proposal is answered once.
#: Chain-sync ``MsgRequestNext`` (0) may be answered ``MsgAwaitReply`` and then a
#: second message; :func:`exchanges` keeps both.
REPLIED: Mapping[int, frozenset[int]] = {
    # MsgProposeVersions (Handshake/Codec.hs:108-163).
    HANDSHAKE: frozenset({0}),
    # MsgRequestNext, MsgFindIntersect (ChainSync/Codec.hs:106-139).
    LOCAL_CHAIN_SYNC: frozenset({0, 4}),
    # MsgSubmitTx (LocalTxSubmission/Codec.hs:101-128).
    LOCAL_TX_SUBMISSION: frozenset({0}),
    # MsgAcquire 0/8/10, MsgQuery 3, MsgReAcquire 6/9/11 (LocalStateQuery/Codec.hs:75-141).
    LOCAL_STATE_QUERY: frozenset({0, 3, 6, 8, 9, 10, 11}),
    # MsgAcquire/MsgAwaitAcquire 1, MsgNextTx 5, MsgHasTx 7, MsgGetSizes 9,
    # MsgGetMeasures 11 (LocalTxMonitor/Codec.hs:59-113).
    LOCAL_TX_MONITOR: frozenset({1, 5, 7, 9, 11}),
}

#: The one field of ``query tip``'s stdout that depends on the wall clock
#: (``syncProgress``, cardano-cli's ``QueryTipLocalStateOutput``); the
#: differential accepts vibe's value if it equals either bracketing Haskell run.
WALL_CLOCK_FIELDS: Mapping[str, frozenset[str]] = {"query-tip": frozenset({"syncProgress"})}


@functools.cache
def capture_module() -> ModuleType:
    """``infra/ledger-oracle/scripts/n2c_cli_capture.py`` (standard library only)."""
    spec = importlib.util.spec_from_file_location("n2c_cli_capture", CAPTURE_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("n2c_cli_capture", mod)
    spec.loader.exec_module(mod)
    return mod


_cap = capture_module()
CommandSpec = _cap.CommandSpec
COMMANDS: tuple[Any, ...] = _cap.COMMANDS
RecordingProxy = _cap.RecordingProxy
render = _cap.render
redact = _cap.redact


# ---------------------------------------------------------------------------
# the transcript
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CliRow:
    """One cardano-cli command of a transcript."""

    id: str
    argv: tuple[str, ...]
    exit_code: int | None = None
    stdout: str | None = None
    stdout_sha256: str | None = None
    stdout_len: int | None = None
    stderr: str = ""
    connections: tuple[Mapping[str, Any], ...] = ()
    skipped: str | None = None

    @classmethod
    def from_json(cls, row: Mapping[str, Any]) -> CliRow:
        """A row of ``n2c_cli.jsonl``."""
        return cls(
            id=row["id"],
            argv=tuple(row["argv"]),
            exit_code=row.get("exit_code"),
            stdout=row.get("stdout"),
            stdout_sha256=row.get("stdout_sha256"),
            stdout_len=row.get("stdout_len"),
            stderr=row.get("stderr", ""),
            connections=tuple(row.get("connections", ())),
            skipped=row.get("skipped"),
        )

    def to_json(self) -> dict[str, Any]:
        """The row as ``n2c_cli.jsonl`` writes it."""
        out: dict[str, Any] = {"id": self.id, "argv": list(self.argv)}
        if self.skipped is not None:
            out["skipped"] = self.skipped
            return out
        out["exit_code"] = self.exit_code
        if self.stdout_sha256 is not None:
            out["stdout_sha256"] = self.stdout_sha256
            out["stdout_len"] = self.stdout_len
        else:
            out["stdout"] = self.stdout
        out["stderr"] = self.stderr
        out["connections"] = list(self.connections)
        return out


def load_transcript(path: Path = TRANSCRIPT) -> list[CliRow]:
    """Every row of a transcript file, in run order."""
    return [CliRow.from_json(json.loads(x)) for x in path.read_text().splitlines() if x.strip()]


def split_terms(data: bytes) -> list[bytes]:
    """``data`` cut into whole CBOR terms with vibe's cborg-rules reader.

    Raises :class:`~vibe.core.protocols.codec.CodecError` if the bytes do not
    end on a term boundary or hold a term cborg would refuse.
    """
    from vibe.cardano.network.node_to_client._cbor_codec import run_decoder

    terms: list[bytes] = []
    while data:
        term, data = run_decoder(lambda d: d.with_slice(lambda d_: d_.skip_term())[1], data)
        terms.append(bytes(term))
    return terms


def messages(conn: Mapping[str, Any]) -> dict[tuple[int, str], list[bytes]]:
    """The whole messages of one connection, keyed by ``(mini-protocol, direction)``.

    SDU payloads of one mini-protocol and direction are concatenated in arrival
    order and split into CBOR terms (:func:`split_terms`). A raw tail the proxy
    could not parse as an SDU (``raw_hex``) is not a message and is left out.
    """
    streams: dict[tuple[int, str], bytes] = {}
    for sdu in conn["sdus"]:
        if "payload_hex" not in sdu:
            continue
        key = (sdu["proto"], sdu["dir"])
        streams[key] = streams.get(key, b"") + bytes.fromhex(sdu["payload_hex"])
    return {key: split_terms(data) for key, data in streams.items()}


def message_key(msg: bytes) -> int:
    """The key of ``[key, ...]``: every N2C message is a list whose first item is a small word."""
    from vibe.cardano.network.node_to_client._cbor_codec import run_decoder

    def read(d: Any) -> int:
        d.decode_list_len_or_indef()
        return int(d.decode_word())

    return run_decoder(read, msg)[0]


@dataclass(frozen=True, slots=True)
class Exchange:
    """A client message and the server messages that answer it (none, one, or two for ``MsgAwaitReply``)."""

    sent: bytes
    replies: tuple[bytes, ...] = field(default=())


def exchanges(conn: Mapping[str, Any], proto: int) -> list[Exchange]:
    """The client messages of ``proto`` in order, each with the replies its state gives.

    A client message in :data:`REPLIED` takes the next server message; a
    chain-sync ``MsgAwaitReply`` ([1]) takes one more. Server messages left
    over at the end (a connection closed mid-protocol) are attached to the last
    exchange; a missing reply is an empty ``replies``.
    """
    msgs = messages(conn)
    sent = msgs.get((proto, C2S), [])
    got = list(msgs.get((proto, S2C), []))
    out: list[Exchange] = []
    for msg in sent:
        replies: list[bytes] = []
        if message_key(msg) in REPLIED[proto] and got:
            replies.append(got.pop(0))
            if proto == LOCAL_CHAIN_SYNC and replies[0] == b"\x81\x01" and got:
                replies.append(got.pop(0))
        out.append(Exchange(msg, tuple(replies)))
    if got and out:
        last = out[-1]
        out[-1] = Exchange(last.sent, (*last.replies, *got))
    return out


def protocols(row: CliRow) -> list[int]:
    """The mini-protocols a command's connections carried, handshake first, without repeats."""
    seen: list[int] = []
    for conn in row.connections:
        for sdu in conn["sdus"]:
            p = sdu.get("proto")
            if p is not None and p not in seen:
                seen.append(p)
    return seen


# ---------------------------------------------------------------------------
# the differential
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Difference:
    """One way vibe's run of a command differs from Haskell's."""

    command: str
    field: str
    haskell: object
    vibe: object

    def to_json(self) -> dict[str, object]:
        """For the report."""
        return {
            "command": self.command,
            "field": self.field,
            "haskell": self.haskell,
            "vibe": self.vibe,
        }


def _stdout_value(row: CliRow) -> object:
    if row.stdout_sha256 is not None:
        return {"sha256": row.stdout_sha256, "len": row.stdout_len}
    return row.stdout


def _stdout_differences(
    command: str, haskell: CliRow, vibe: CliRow, again: CliRow | None
) -> list[Difference]:
    bracket = WALL_CLOCK_FIELDS.get(command, frozenset())
    if bracket and haskell.stdout is not None and vibe.stdout is not None:
        try:
            h, v = json.loads(haskell.stdout), json.loads(vibe.stdout)
        except json.JSONDecodeError:
            h = v = None
        if isinstance(h, dict) and isinstance(v, dict):
            h2 = json.loads(again.stdout) if again is not None and again.stdout else h
            out: list[Difference] = []
            for key in sorted(set(h) | set(v)):
                if key in bracket and v.get(key) in (h.get(key), h2.get(key)):
                    continue
                if h.get(key) != v.get(key):
                    out.append(Difference(command, f"stdout.{key}", h.get(key), v.get(key)))
            return out
    if _stdout_value(haskell) != _stdout_value(vibe):
        return [Difference(command, "stdout", _stdout_value(haskell), _stdout_value(vibe))]
    return []


def _message_differences(command: str, haskell: CliRow, vibe: CliRow) -> list[Difference]:
    if len(haskell.connections) != len(vibe.connections):
        return [
            Difference(command, "connections", len(haskell.connections), len(vibe.connections))
        ]
    out: list[Difference] = []
    for i, (hc, vc) in enumerate(zip(haskell.connections, vibe.connections, strict=True)):
        hm, vm = messages(hc), messages(vc)
        for key in sorted(set(hm) | set(vm)):
            hs = [m.hex() for m in hm.get(key, [])]
            vs = [m.hex() for m in vm.get(key, [])]
            if hs == vs:
                continue
            proto, direction = key
            # Report the first message that differs, with its position.
            at = next(
                (j for j, (a, b) in enumerate(zip(hs, vs, strict=False)) if a != b),
                min(len(hs), len(vs)),
            )
            out.append(
                Difference(
                    command,
                    f"connection[{i}].proto[{proto}].{direction}[{at}]",
                    hs[at] if at < len(hs) else None,
                    vs[at] if at < len(vs) else None,
                )
            )
    return out


def compare(
    command: str, haskell: CliRow, vibe: CliRow, haskell_again: CliRow | None = None
) -> list[Difference]:
    """Every difference between vibe's run of ``command`` and Haskell's.

    Compared: the exit code, stdout (``syncProgress`` of ``query tip``
    bracketed by ``haskell`` and ``haskell_again``), stderr, and the N2C
    messages of every connection, per mini-protocol and direction, in order.
    SDU boundaries, timestamps and which side closed first are not compared.
    """
    out: list[Difference] = []
    if haskell.exit_code != vibe.exit_code:
        out.append(Difference(command, "exit_code", haskell.exit_code, vibe.exit_code))
    out += _stdout_differences(command, haskell, vibe, haskell_again)
    if haskell.stderr != vibe.stderr:
        out.append(Difference(command, "stderr", haskell.stderr, vibe.stderr))
    out += _message_differences(command, haskell, vibe)
    return out


def haskell_unstable(command: str, first: CliRow, again: CliRow) -> list[Difference]:
    """Differences between two Haskell runs outside the wall-clock fields: a broken setup."""
    return [
        d
        for d in compare(command, first, again, first)
        if not (
            d.field.startswith("stdout.") and d.field[7:] in WALL_CLOCK_FIELDS.get(command, ())
        )
    ]


Runner = Callable[[str, Any], CliRow]
"""``runner(side, spec)``: run one command against ``"haskell"`` or ``"vibe"``."""


@dataclass(slots=True)
class DifferentialReport:
    """What :func:`run_differential` found."""

    differences: list[Difference] = field(default_factory=list)
    haskell_unstable: list[Difference] = field(default_factory=list)
    runs: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """No difference, and Haskell agreed with itself."""
        return not self.differences and not self.haskell_unstable

    def to_json(self) -> dict[str, Any]:
        """The JSON report."""
        return {
            "ok": self.ok,
            "differences": [d.to_json() for d in self.differences],
            "haskell_unstable": [d.to_json() for d in self.haskell_unstable],
            "runs": self.runs,
        }


def docker_runner(
    haskell_socket: str,
    vibe_socket: str,
    magic: int,
    toolbox: Any,
    ctx: Mapping[str, str],
    *,
    env_dir: Path,
    work_dir: Path,
    proxy: Callable[[str, str], Any] = RecordingProxy,
) -> tuple[Runner, Callable[[], None]]:
    """A runner over :class:`~vibe.tools.oracle.toolbox.DockerOracleToolbox`, and its cleanup.

    Each side gets a :class:`RecordingProxy` on a host Unix socket in front of
    its node's socket; the proxy's directory, ``env_dir`` (read-only) and
    ``work_dir`` are bind-mounted into the toolbox container. This needs
    Linux: a Unix socket does not cross the Docker Desktop VM boundary.
    """
    from vibe.tools.oracle.toolbox import _Mounts

    tmp = Path(tempfile.mkdtemp(prefix="vibe-n2c-cli-"))
    proxies: dict[str, Any] = {}
    for side, upstream in (("haskell", haskell_socket), ("vibe", vibe_socket)):
        (tmp / side).mkdir()
        proxies[side] = proxy(str(tmp / side / "proxy.socket"), upstream)
    runs: dict[str, int] = {}

    def run(side: str, spec: Any) -> CliRow:
        m = _Mounts()
        paths = {
            "socket": m.file(tmp / side / "proxy.socket", read_only=False),
            "env": m.directory(env_dir, read_only=True),
            "work": m.directory(work_dir, read_only=True),
        }
        # A context written by the capture names its files ``<work>/...``.
        full = {k: _unredact(str(v), paths) for k, v in ctx.items()}
        full |= paths
        full["magic"] = str(magic)
        argv = render(spec, full)
        if spec.skip:
            return CliRow(spec.id, tuple(redact(a, full) for a in argv), skipped=spec.skip)
        runs[side] = runs.get(side, 0) + 1
        session = f"{spec.id}#{runs[side]}"
        proxies[side].session = session
        r = toolbox.run(*argv, mounts=m, check=False)
        proxies[side].session = None
        return CliRow(
            spec.id,
            tuple(redact(a, full) for a in argv),
            exit_code=r.returncode,
            stdout=redact(r.stdout, full),
            stderr=redact(r.stderr, full),
            connections=tuple(proxies[side].take(session)),
        )

    def close() -> None:
        for p in proxies.values():
            p.close()
        shutil.rmtree(tmp, ignore_errors=True)

    return run, close


def _unredact(value: str, paths: Mapping[str, str]) -> str:
    for key, path in paths.items():
        value = value.replace(f"<{key}>", path)
    return value


def run_differential(
    haskell_socket: str | None,
    vibe_socket: str | None,
    magic: int,
    toolbox: Any = None,
    proxy: Callable[[str, str], Any] = RecordingProxy,
    *,
    runner: Runner | None = None,
    commands: Iterable[Any] = COMMANDS,
    ctx: Mapping[str, str] | None = None,
    env_dir: Path = FIXTURE / "env",
    work_dir: Path | None = None,
) -> DifferentialReport:
    """Run every command against Haskell and vibe and compare (see :func:`compare`).

    Order per command: Haskell, vibe, Haskell, so a wall-clock field is
    bracketed. A ``stateful`` command (submit, the mempool queries around it)
    runs once per side, Haskell first; for it the two nodes need separate
    mempools on the same chain (each a peerless node on a copy of the same
    ImmutableDB, as the capture's observer is). ``runner`` replaces the docker
    runner (tests); otherwise ``toolbox`` and ``proxy`` build one
    (:func:`docker_runner`).
    """
    close: Callable[[], None] = lambda: None  # noqa: E731
    if runner is None:
        if toolbox is None or haskell_socket is None or vibe_socket is None:
            raise ValueError("a toolbox and both sockets, or a runner, are needed")
        runner, close = docker_runner(
            haskell_socket,
            vibe_socket,
            magic,
            toolbox,
            ctx or {},
            env_dir=env_dir,
            work_dir=work_dir or Path(tempfile.gettempdir()),
            proxy=proxy,
        )
    report = DifferentialReport()
    try:
        for spec in commands:
            if spec.skip:
                report.runs[spec.id] = {"skipped": spec.skip}
                continue
            h = runner("haskell", spec)
            v = runner("vibe", spec)
            again = None if spec.stateful else runner("haskell", spec)
            report.differences += compare(spec.id, h, v, again)
            if again is not None:
                report.haskell_unstable += haskell_unstable(spec.id, h, again)
            report.runs[spec.id] = {
                "haskell": h.to_json(),
                "vibe": v.to_json(),
                **({"haskell_again": again.to_json()} if again is not None else {}),
            }
    finally:
        close()
    return report


# ---------------------------------------------------------------------------
# the frozen fixture's invariants
# ---------------------------------------------------------------------------


def check_transcript(rows: Sequence[CliRow], commands: Iterable[Any] = COMMANDS) -> list[str]:
    """Problems with a transcript: missing or repeated commands, SDU streams that do not split."""
    problems: list[str] = []
    ids = [r.id for r in rows]
    for spec in commands:
        if ids.count(spec.id) != 1:
            problems.append(f"{spec.id}: {ids.count(spec.id)} rows")
    for row in rows:
        if row.skipped is not None:
            continue
        for i, conn in enumerate(row.connections):
            if any("raw_hex" in s for s in conn["sdus"]):
                problems.append(f"{row.id}: connection {i} ends inside an SDU")
            try:
                messages(conn)
            except Exception as e:  # noqa: BLE001 - reported, not raised
                problems.append(f"{row.id}: connection {i} does not split: {e}")
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    """``--check`` the frozen fixture, or ``--diff`` two sockets."""
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="check the frozen transcript")
    mode.add_argument("--diff", action="store_true", help="run the two-socket differential")
    p.add_argument("--transcript", type=Path, default=TRANSCRIPT)
    p.add_argument("--haskell-socket")
    p.add_argument("--vibe-socket")
    p.add_argument("--magic", type=int)
    p.add_argument("--out", type=Path, default=Path("n2c_cli_report.json"))
    p.add_argument(
        "--context",
        type=Path,
        default=META,
        help="JSON with the command fields (pool_id, utxo_addr, ...), or a meta file with 'context'",
    )
    p.add_argument("--env", type=Path, default=FIXTURE / "env", help="the chain's env directory")
    p.add_argument("--work", type=Path, help="the directory the context's tx files are in")
    args = p.parse_args(argv)

    if args.check:
        if not args.transcript.is_file():
            print(f"{args.transcript} not captured yet", file=sys.stderr)
            return 2
        problems = check_transcript(load_transcript(args.transcript))
        for problem in problems:
            print(problem, file=sys.stderr)
        print(f"{args.transcript}: {'ok' if not problems else f'{len(problems)} problems'}")
        return 1 if problems else 0

    if sys.platform == "darwin":
        print(
            "--diff needs Linux: a Unix socket does not cross the Docker Desktop VM boundary",
            file=sys.stderr,
        )
        return 2
    if not (args.haskell_socket and args.vibe_socket and args.magic is not None):
        p.error("--diff needs --haskell-socket, --vibe-socket and --magic")
    from vibe.tools.oracle.toolbox import DockerOracleToolbox

    raw = json.loads(args.context.read_text())
    ctx = raw.get("context", raw)
    toolbox = DockerOracleToolbox()
    if not toolbox.is_pinned():
        print(f"{toolbox.image} is not a pinned 11.2.4 toolbox image", file=sys.stderr)
        return 2
    report = run_differential(
        args.haskell_socket,
        args.vibe_socket,
        args.magic,
        toolbox,
        ctx=ctx,
        env_dir=args.env,
        work_dir=args.work or args.env,
    )
    args.out.write_text(json.dumps(report.to_json(), indent=2) + "\n")
    print(
        f"{len(report.differences)} differences, {len(report.haskell_unstable)} unstable; "
        f"report in {args.out}"
    )
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
