"""Client for the Haskell ledger oracle (``infra/ledger-oracle``).

The oracle is a small Haskell program linked against the exact library set of
cardano-node 11.2.4 (cardano-ledger-conway 1.24.0.2, cardano-protocol 0.2.0.3,
ouroboros-consensus 5.5.0.0, ...). It answers decode questions over JSON lines
on stdin/stdout; this module runs it (by default with ``docker run -i``) and
implements the decode part of the ``LedgerOracle`` contract
(:mod:`vibe.tools.oracle.types`, module m7.0.2). The snapshot, tick, applyTx
and applyBlock endpoints arrive with m7.0.10 and m7.0.11.

What a decode answer means (Haskell counterparts, paths under ``vendor/``):

* ledger kinds (``tx``, ``txbody``, ``witnesses``, ``auxdata``, ``header``,
  ``block``) run ``Cardano.Ledger.Binary.Decoding.decodeFullAnnotator``
  (cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding.hs:171-179)
  at the requested protocol version, or at the era's ``eraProtVerLow`` when
  none is given;
* consensus kinds (``gentx``, ``n2n-block``, ``n2n-header``, ``disk-block``)
  run the hard-fork-combinator codecs of ``CardanoBlock``
  (ouroboros-consensus/.../HardFork/Combinator/Serialisation/SerialiseDisk.hs:52-58,
  SerialiseNodeToNode.hs:118-159), which always decode at ``eraProtVerLow`` of
  the era in the HFC tag;
* ``hash`` is computed by the Haskell libraries from the memoised original
  bytes (``MemoBytes``, cardano-ledger-core MemoBytes/Internal.hs:176-222): the
  tx id for ``tx``/``txbody``/``gentx``, the auxiliary data hash for
  ``auxdata``, the header hash for headers and blocks.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from vibe.tools.oracle.types import DecodeResult, Era

__all__ = [
    "DEFAULT_IMAGE",
    "DecodeKind",
    "LedgerDecodeAnswer",
    "LedgerOracleError",
    "SubprocessLedgerOracle",
    "default_command",
    "image_available",
]

DEFAULT_IMAGE = os.environ.get("VIBE_LEDGER_ORACLE_IMAGE", "vibe-node/ledger-oracle:11.2.4")
"""Docker image built from ``infra/ledger-oracle/Dockerfile``."""

DecodeKind = Literal[
    "tx",
    "txbody",
    "witnesses",
    "auxdata",
    "header",
    "block",
    "gentx",
    "n2n-block",
    "n2n-header",
    "disk-block",
]
"""Wire names of the decode kinds (``LedgerOracle.Decode.Kind`` in the oracle)."""


class LedgerOracleError(RuntimeError):
    """The oracle process failed, or answered a request it could not parse."""


@dataclass(frozen=True, slots=True)
class LedgerDecodeAnswer:
    """The oracle's full answer to one ``decode`` request.

    ``ok`` is Haskell's verdict. ``hash`` is ``hash_from_original_bytes`` and
    ``hash_kind`` says what it is. ``canonical_reencode`` is the library's own
    encoder applied to the decoded value (ledger kinds only); for memoised
    types it replays the original bytes. ``decoder_version`` is the ledger
    decoder ``Version`` used (ledger kinds), ``era_index`` the HFC era index
    in the bytes (consensus kinds; 0 = Byron, ..., 6 = Conway, 7 = Dijkstra).
    ``extra`` holds additional named hashes (Dijkstra's ``hash_tx``).
    """

    ok: bool
    hash: bytes | None
    hash_kind: str | None
    canonical_reencode: bytes | None
    error: str | None
    decoder_version: int | None
    era_index: int | None
    extra: Mapping[str, bytes] = field(default_factory=dict)


def default_command(image: str = DEFAULT_IMAGE) -> list[str]:
    """Return the command that starts the oracle in JSON-lines server mode."""
    return ["docker", "run", "--rm", "-i", "--network", "none", image, "serve"]


def image_available(image: str = DEFAULT_IMAGE) -> bool:
    """Return True when docker is installed and ``image`` exists locally."""
    if shutil.which("docker") is None:
        return False
    proc = subprocess.run(
        ["docker", "image", "inspect", image],
        capture_output=True,
        check=False,
    )
    return proc.returncode == 0


def _unhex(value: object) -> bytes | None:
    return None if value is None else bytes.fromhex(str(value))


class SubprocessLedgerOracle:
    """``LedgerOracle`` backed by one long-running oracle process.

    Requests are serialised: one JSON line out, one JSON line back. Use it as
    a context manager, or call :meth:`close`.
    """

    def __init__(self, command: Sequence[str] | None = None) -> None:
        """Start the oracle (``docker run -i`` of :data:`DEFAULT_IMAGE` by default)."""
        self._command = list(command) if command is not None else default_command()
        self._proc = subprocess.Popen(
            self._command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        self._lock = threading.Lock()
        self._next_id = 0

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        """Stop the oracle process."""
        if self._proc.stdin is not None and not self._proc.stdin.closed:
            self._proc.stdin.close()
        try:
            self._proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait()

    def __enter__(self) -> SubprocessLedgerOracle:
        """Return self."""
        return self

    def __exit__(self, *exc: object) -> None:
        """Stop the oracle process."""
        self.close()

    # -- transport ---------------------------------------------------------

    def request(self, payload: Mapping[str, object]) -> dict[str, object]:
        """Send one request object and return the response object."""
        with self._lock:
            self._next_id += 1
            body = dict(payload)
            body["id"] = self._next_id
            stdin, stdout = self._proc.stdin, self._proc.stdout
            if stdin is None or stdout is None or self._proc.poll() is not None:
                raise LedgerOracleError(f"oracle is not running: {self._stderr_tail()}")
            stdin.write(json.dumps(body).encode() + b"\n")
            stdin.flush()
            line = stdout.readline()
            if not line:
                raise LedgerOracleError(f"oracle closed its output: {self._stderr_tail()}")
            answer = json.loads(line)
            if answer.get("id") != body["id"]:
                raise LedgerOracleError(f"out-of-order answer {answer!r} for request {body['id']}")
            return answer

    def _stderr_tail(self) -> str:
        if self._proc.poll() is None or self._proc.stderr is None:
            return "(still running)"
        return self._proc.stderr.read().decode(errors="replace")[-2000:]

    # -- endpoints -----------------------------------------------------------

    def version(self) -> dict[str, object]:
        """Linked package versions, compiler, kinds and eras (``--version``)."""
        return self.request({"op": "version"})

    def decode_detailed(
        self,
        kind: DecodeKind,
        cbor: bytes,
        *,
        era: str | None = None,
        protocol_version: tuple[int, int] | None = None,
        byron_epoch_slots: int | None = None,
    ) -> LedgerDecodeAnswer:
        """Decode ``cbor`` as ``kind`` and return the oracle's full answer.

        ``era`` is required for the ledger kinds and ignored by the consensus
        kinds. ``protocol_version`` (major, minor) selects the ledger decoder
        version (only the major matters); ``None`` means the era's
        ``eraProtVerLow``, which is what the node itself uses.

        ``ok=False`` in the answer is Haskell rejecting the bytes. A request
        the oracle cannot answer (unknown kind or era, bad hex, unsupported
        protocol version) raises :class:`LedgerOracleError` instead.
        """
        payload: dict[str, object] = {"op": "decode", "kind": kind, "cbor": cbor.hex()}
        if era is not None:
            payload["era"] = era
        if protocol_version is not None:
            payload["protocol_version"] = list(protocol_version)
        if byron_epoch_slots is not None:
            payload["byron_epoch_slots"] = byron_epoch_slots
        answer = self.request(payload)
        if "hash_from_original_bytes" not in answer:
            # An error object, not a decode result: the request itself was
            # malformed (unknown kind or era, bad hex, unsupported protocol
            # version). That is no Haskell verdict on the bytes, so fail
            # closed instead of reporting a rejection.
            raise LedgerOracleError(f"oracle rejected the request: {answer.get('error_text')}")
        extra = answer.get("extra") or {}
        if not isinstance(extra, dict):
            raise LedgerOracleError(f"malformed extra field: {answer!r}")
        return LedgerDecodeAnswer(
            ok=bool(answer.get("ok")),
            hash=_unhex(answer.get("hash_from_original_bytes")),
            hash_kind=answer.get("hash_kind"),  # type: ignore[arg-type]
            canonical_reencode=_unhex(answer.get("canonical_reencode")),
            error=answer.get("error_text"),  # type: ignore[arg-type]
            decoder_version=answer.get("decoder_version"),  # type: ignore[arg-type]
            era_index=answer.get("era_index"),  # type: ignore[arg-type]
            extra={str(k): bytes.fromhex(str(v)) for k, v in extra.items()},
        )

    def decode(
        self,
        kind: str,
        era: Era,
        protocol_version: tuple[int, int] | None,
        cbor: bytes,
    ) -> DecodeResult:
        """``LedgerOracle.decode``: strict decode, verdict and original-bytes hash."""
        from vibe.tools.oracle.types import DecodeResult

        answer = self.decode_detailed(
            kind,  # type: ignore[arg-type]
            cbor,
            era=era,
            protocol_version=protocol_version,
        )
        return DecodeResult(ok=answer.ok, hash=answer.hash, error=answer.error)

    def gen_header(self, **_: object) -> bytes:
        """``gen-header`` endpoint: not built yet (m7.0.10b, oracle-extras)."""
        answer = self.request({"op": "gen-header"})
        raise LedgerOracleError(str(answer.get("error_text")))

    def load_snapshot(self, path: str) -> str:
        """Load a v1 ledger snapshot: m7.0.10 adds this endpoint."""
        raise NotImplementedError("ledger oracle: load_snapshot arrives with m7.0.10")

    def tick(self, state_id: str, slot: int) -> str:
        """Tick a ledger state: m7.0.10 adds this endpoint."""
        raise NotImplementedError("ledger oracle: tick arrives with m7.0.10")

    def apply_tx(self, state_id: str, tx_cbor: bytes) -> tuple[object, str | None]:
        """``applyTx``: m7.0.10 adds this endpoint."""
        raise NotImplementedError("ledger oracle: apply_tx arrives with m7.0.10")

    def apply_block(self, state_id: str, block_cbor: bytes, mode: str) -> object:
        """``tickThenApply``/``tickThenReapply``: m7.0.11 adds this endpoint."""
        raise NotImplementedError("ledger oracle: apply_block arrives with m7.0.11")

    def digests(self, state_id: str) -> object:
        """Ledger-state digests: m7.0.10 adds this endpoint."""
        raise NotImplementedError("ledger oracle: digests arrives with m7.0.10")

    def model_traces(self, model: str, seed: int, count: int) -> object:
        """Storage reference-model traces: m7.0.10b adds this endpoint."""
        raise NotImplementedError("ledger oracle: model_traces arrives with m7.0.10b")
