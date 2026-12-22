"""Client for the Haskell ledger oracle (``infra/ledger-oracle``).

The oracle is a small Haskell program linked against the exact library set of
cardano-node 11.2.4 (cardano-ledger-conway 1.24.0.2, cardano-protocol 0.2.0.3,
ouroboros-consensus 5.5.0.0, ...). It answers decode questions over JSON lines
on stdin/stdout; this module runs it (by default with ``docker run -i``) and
implements the ``LedgerOracle`` contract (:mod:`vibe.tools.oracle.types`,
module m7.0.2): decode (m7.0.8), the ledger-binary primitive decoders and the
ledger-state endpoints ``load_snapshot``/``tick``/``apply_tx``/``digests``
(m7.0.10). ``apply_block`` arrives with m7.0.11.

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

The ledger-state endpoints run the node's own code paths (ouroboros-consensus
5.5.0.0; see infra/ledger-oracle/README.md, "Ledger-state endpoints"):
``load_snapshot`` is the LedgerDB V2 in-memory backend's snapshot loader
(Storage/LedgerDB/V2/InMemory.hs:231-275), ``tick`` the mempool's
``tickLedgerState`` (Mempool/Impl/Common.hs:338-358) and ``apply_tx`` the
mempool's add-transaction path (Mempool/Update.hs:209, :338-347;
Mempool/Impl/Common.hs:383-405). Host paths given to ``load_snapshot`` must be
under a directory passed in ``mounts``; they are mounted read-only at the same
path inside the container.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from vibe.tools.oracle.types import ApplyTxResult, DecodeResult, Era, LedgerDigests

__all__ = [
    "DEFAULT_IMAGE",
    "ApplyTxAnswer",
    "DecodeKind",
    "LedgerDecodeAnswer",
    "LedgerOracleError",
    "PrimitiveAnswer",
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


@dataclass(frozen=True, slots=True)
class PrimitiveAnswer:
    """The oracle's verdict on one ``decode_primitive`` request.

    ``decodeFullDecoder version label decoder bytes``
    (cardano-ledger-binary Decoding.hs:109-127): ``ok`` with ``value`` (JSON
    form of the decoded value, as ``primitive_corpus._json_value`` writes
    it), or ``error_kind`` ``"DeserialiseFailure"`` / ``"Leftover"`` with
    cborg's error text.
    """

    ok: bool
    value: object
    error_kind: str | None
    error_text: str | None


@dataclass(frozen=True, slots=True)
class ApplyTxAnswer:
    """The oracle's full answer to one ``apply_tx``.

    ``stage`` names the mempool step that rejected the transaction:
    ``"decode"`` (the bytes are not a transaction of the era),
    ``"txMeasurePhase1"``, ``"txMeasurePhase2"`` or ``"applyTx"``
    (Ouroboros.Consensus.Ledger.SupportsMempool). ``err_text`` is ``show`` of
    the hard-fork ``ApplyTxErr``; ``era_err_text`` is ``show`` of the era's
    ``ApplyTxError`` inside it (the text ``cardano-cli transaction submit``
    prints); ``err_cbor`` is the ``ApplyTxErr`` as LocalTxSubmission sends it
    at ``NodeToClientV_23``.
    """

    accepted: bool
    txid: bytes | None
    state_id: str | None
    stage: str | None
    err_text: str | None
    era_err_text: str | None
    err_cbor: bytes | None

    def result(self) -> ApplyTxResult:
        """The contract's :class:`~vibe.tools.oracle.types.ApplyTxResult`.

        Its ``err_text`` is the one ``cardano-cli transaction submit`` gives:
        the era's ``ApplyTxError`` (``era_err_text``), or the decoder failure
        for ``stage == "decode"``.
        """
        text = self.era_err_text if self.era_err_text is not None else self.err_text
        return ApplyTxResult(self.accepted, self.txid, self.err_cbor, text)


def default_command(image: str = DEFAULT_IMAGE, mounts: Sequence[str] = ()) -> list[str]:
    """Return the command that starts the oracle in JSON-lines server mode.

    Each directory in ``mounts`` is bind-mounted read-only at the same path
    inside the container, so ``load_snapshot`` can take host paths.
    """
    volumes: list[str] = []
    for host in mounts:
        path = os.path.abspath(host)
        volumes += ["-v", f"{path}:{path}:ro"]
    return ["docker", "run", "--rm", "-i", "--network", "none", *volumes, image, "serve"]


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

    def __init__(
        self,
        command: Sequence[str] | None = None,
        *,
        image: str = DEFAULT_IMAGE,
        mounts: Sequence[str] = (),
    ) -> None:
        """Start the oracle (``docker run -i`` of ``image`` by default).

        ``mounts`` are host directories the oracle may read (snapshots,
        node configuration and genesis files); see :func:`default_command`.
        """
        self._command = list(command) if command is not None else default_command(image, mounts)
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

    def decode_primitive(
        self, decoder: str, version: int, cbor: bytes, *, label: str | None = None
    ) -> PrimitiveAnswer:
        """Run one cardano-ledger-binary decoder with ``decodeFullDecoder``.

        ``decoder`` is one of the names in the docstring table of
        ``packages/vibe-cardano/tests/binary/primitive_corpus.py``; ``version``
        the protocol version. An unknown decoder or version raises
        :class:`LedgerOracleError`.
        """
        payload: dict[str, object] = {
            "op": "decode_primitive",
            "decoder": decoder,
            "version": version,
            "cbor": cbor.hex(),
        }
        if label is not None:
            payload["label"] = label
        answer = self._checked(payload, "value", "error")
        error = answer.get("error") or {}
        if not isinstance(error, dict):
            raise LedgerOracleError(f"malformed error field: {answer!r}")
        return PrimitiveAnswer(
            ok=bool(answer["ok"]),
            value=answer.get("value"),
            error_kind=error.get("kind"),
            error_text=error.get("text"),
        )

    def load_snapshot(self, path: str, config: str | None = None) -> str:
        """Load a v1 in-memory ledger snapshot directory ``<slot>[_<suffix>]``.

        ``config`` is the node configuration file whose genesis files define
        the ledger (``$VIBE_LEDGER_ORACLE_CONFIG`` when omitted). Both paths
        must lie under a directory given in ``mounts``. Returns the state id.
        """
        config = config or os.environ.get("VIBE_LEDGER_ORACLE_CONFIG")
        if not config:
            raise LedgerOracleError("load_snapshot needs the node configuration file (config=)")
        answer = self._checked(
            {
                "op": "load_snapshot",
                "path": os.path.abspath(path),
                "config": os.path.abspath(config),
            },
            "state",
        )
        if not answer.get("ok"):
            raise LedgerOracleError(f"snapshot did not load: {answer.get('error_text')}")
        return str(answer["state"])

    def tick(self, state_id: str, slot: int | None = None) -> str:
        """Tick an unticked state; ``None`` ticks to the slot after its tip (the mempool's slot)."""
        payload: dict[str, object] = {"op": "tick", "state": int(state_id)}
        if slot is not None:
            payload["slot"] = slot
        return str(self._checked(payload, "state")["state"])

    def apply_tx_detailed(
        self,
        state_id: str,
        tx_cbor: bytes,
        *,
        era: str | None = None,
        intervene: bool = True,
    ) -> ApplyTxAnswer:
        """Apply one era transaction to a ticked state, as the mempool would.

        ``era`` defaults to the ledger's era. ``intervene`` is the mempool's
        ``WhetherToIntervene``: ``True`` for a local client (what
        ``cardano-cli transaction submit`` gets), ``False`` for a peer.
        """
        payload: dict[str, object] = {
            "op": "apply_tx",
            "state": int(state_id),
            "cbor": tx_cbor.hex(),
            "intervene": intervene,
        }
        if era is not None:
            payload["era"] = era
        a = self._checked(payload, "accepted")
        return ApplyTxAnswer(
            accepted=bool(a["accepted"]),
            txid=_unhex(a.get("txid")),
            state_id=None if a.get("state") is None else str(a["state"]),
            stage=a.get("stage"),  # type: ignore[arg-type]
            err_text=a.get("err_text"),  # type: ignore[arg-type]
            era_err_text=a.get("era_err_text"),  # type: ignore[arg-type]
            err_cbor=_unhex(a.get("err_cbor")),
        )

    def apply_tx(self, state_id: str, tx_cbor: bytes) -> tuple[ApplyTxResult, str | None]:
        """``LedgerOracle.apply_tx``: the result and, when accepted, the new state id."""
        answer = self.apply_tx_detailed(state_id, tx_cbor)
        return answer.result(), answer.state_id

    def digests_detailed(self, state_id: str, *, nes: bool = False) -> dict[str, object]:
        """Every digest the oracle computes (see infra/ledger-oracle/README.md).

        With ``nes`` the answer also holds ``nes_cbor``: the current era's whole
        ``NewEpochState`` (UTxO included) in the ledger's own encoding.
        """
        payload: dict[str, object] = {"op": "digests", "state": int(state_id)}
        if nes:
            payload["nes"] = True
        return self._checked(payload, "utxo_sha256")

    def digests(self, state_id: str) -> LedgerDigests:
        """``LedgerOracle.digests`` of an unticked state (a loaded snapshot)."""
        d = self.digests_detailed(state_id)
        if d.get("ticked"):
            raise LedgerOracleError("digests of a ticked state have no ExtLedgerState hash")

        def b(key: str) -> bytes:
            return bytes.fromhex(str(d[key]))

        return LedgerDigests(
            ext_ledger_state_sha256=b("ext_ledger_state_sha256"),
            utxo_sha256=b("utxo_sha256"),
            pparams_cbor=b("pparams_cbor"),
            pool_distr_cbor=b("pool_distr_cbor"),
            praos_state_cbor=b("praos_state_cbor"),
            gov_state_sha256=b("gov_state_sha256"),
        )

    def drop_state(self, state_id: str) -> None:
        """Free a state held by the oracle."""
        self._checked({"op": "drop_state", "state": int(state_id)}, "ok")

    def _checked(self, payload: Mapping[str, object], *keys: str) -> dict[str, object]:
        """Send ``payload``; raise unless the answer carries one of ``keys``.

        An answer without them is the oracle's error object: a request it
        could not answer, never a Haskell verdict.
        """
        answer = self.request(payload)
        if not any(k in answer for k in keys) or (keys == ("ok",) and not answer.get("ok")):
            raise LedgerOracleError(f"oracle rejected the request: {answer.get('error_text')}")
        return answer

    def apply_block(self, state_id: str, block_cbor: bytes, mode: str) -> object:
        """``tickThenApply``/``tickThenReapply``: m7.0.11 adds this endpoint."""
        raise NotImplementedError("ledger oracle: apply_block arrives with m7.0.11")

    def model_traces(self, model: str, seed: int, count: int) -> object:
        """Storage reference-model traces: m7.0.10b adds this endpoint."""
        raise NotImplementedError("ledger oracle: model_traces arrives with m7.0.10b")
