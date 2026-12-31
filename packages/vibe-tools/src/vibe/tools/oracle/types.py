"""Oracle types: the contract every session verifies against (rework plan §2.2, §2.4).

This module is the S0a contract. It holds the value types that oracle answers
come back in, and the ``typing.Protocol`` classes for the oracle services and
for the sinks that other systems implement so differential drivers can feed
vibe-node:

* ``OracleToolbox``: the cardano-node 11.2.4 release binaries
  (``infra/haskell-oracle``, implemented in :mod:`vibe.tools.oracle.toolbox`).
* ``LedgerOracle``: the Haskell ledger-oracle sidecar linked against the exact
  11.2.4 package set (m7.0.8 decode, m7.0.10 applyTx, m7.0.10b extras and
  storage-model traces, m7.0.11 applyBlock).
* ``CddlValidator``: the CDDL sidecar (m7.0.5).
* ``GoldenCase`` / ``CodecAdapter`` / ``register_codec``: the golden corpus
  (m7.0.4) and the codec adapters other systems register.
* ``NodeHandle`` / ``Devnet`` / ``TipMonitor`` / ``MemSampler``: the devnet
  harness (m7.0.6, m7.0.7, m7.0.13).
* ``VibeTxSink`` / ``VibeChainSink``: implemented by the mempool and ChainDB
  systems.

There is no single Haskell module behind this contract; each type cites the
Haskell type or binary output it mirrors. ``Point`` and ``Tip`` are not
defined here: they live only in ``vibe.cardano.network.block`` (S7, m7.7.0),
and annotations that need them name that module in a string.

Layering: this module imports only the standard library (plan §2.1;
``tests/contracts/test_api_layering.py``).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

__haskell_api__ = "cardano-node 11.2.4 release binaries and the ledger-oracle sidecar"

__all__ = [
    "ApplyBlockResult",
    "ApplyTxResult",
    "CddlValidator",
    "CodecAdapter",
    "DbAnalyserOutput",
    "DecodeResult",
    "Devnet",
    "Era",
    "GoldenCase",
    "LedgerDigests",
    "LedgerOracle",
    "MemReport",
    "MemSample",
    "MemSampler",
    "MemStats",
    "ModelTrace",
    "ModelTraceStep",
    "NodeHandle",
    "OracleToolbox",
    "PingTip",
    "QueryTipOutput",
    "ScenarioReport",
    "TipAgreementReport",
    "TipMonitor",
    "ToolVersion",
    "VibeChainSink",
    "VibeTxSink",
    "codec_for",
    "register_codec",
    "registered_codecs",
]

Era = Literal["byron", "shelley", "allegra", "mary", "alonzo", "babbage", "conway", "dijkstra"]
"""Cardano eras by their ledger names (``Ouroboros.Consensus.Cardano.Block``)."""

DevnetProfile = Literal["conway", "conway-experimental", "testnet-default", "conway-k10"]
"""Devnet profiles of m7.0.6 (rework plan §2.4, decision D1) and M7.0.6d's ``conway-k10``."""


# ---------------------------------------------------------------------------
# Value types
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ToolVersion:
    """First lines of ``<tool> --version`` from a release binary.

    For example ``cardano-node 11.2.4 - linux-aarch64 - ghc-9.6`` followed by
    ``git rev 206291115de9cc2c6661827e60748468062f421b``. cardano-cli has its
    own version (11.7.0.0 ships with node 11.2.4) but the same git rev.
    """

    tool: str
    version: str
    platform: str | None
    git_rev: str | None
    raw: str


@dataclass(frozen=True, slots=True)
class PingTip:
    """A tip read by ``cardano-cli ping --mode tip`` over chain-sync.

    Haskell: ``Cardano.Network.Ping.PingTip`` and its ``ToJSON`` instance
    (vendor/ouroboros-network/cardano-diffusion/ping/Cardano/Network/
    Ping.hs:522-528, :555-561). ``TipGenesis`` is reported as slot 0, empty
    hash, block 0 (``recvMsgIntersectNotFound`` in ``go`` of ``chainSyncClient``,
    Ping.hs:803-814).

    The JSON ``hash`` is ``hexStr`` (Ping.hs:530-531): ``"0x"`` followed by
    each byte in hex **without zero padding**, so a byte below ``0x10`` prints
    as one digit and the string cannot always be decoded back to bytes.
    ``hash_hex`` keeps the string exactly as Haskell printed it; compare a
    known hash with ``vibe.tools.oracle.toolbox.ping_hex_str(hash) ==
    tip.hash_hex``. ``hash`` holds the bytes only when the string is
    unambiguous (64 hex digits, i.e. no byte below ``0x10``, or the empty
    genesis hash); otherwise it is ``None``.
    """

    slot_no: int
    hash_hex: str
    hash: bytes | None
    block_no: int
    rtt_s: float


@dataclass(frozen=True, slots=True)
class QueryTipOutput:
    """The JSON object printed by ``cardano-cli query tip`` (cardano-cli 11.7.0.0).

    Keys ``slot``, ``hash``, ``block``, ``epoch``, ``era``, ``syncProgress``,
    ``slotInEpoch``, ``slotsToEpochEnd``. While the node's tip is genesis,
    ``slot``, ``hash`` and ``block`` are absent (recorded from 11.2.4:
    ``tests/conformance/toolbox/recorded/query-tip-genesis.json``), hence the
    ``None`` defaults.
    """

    era: str
    sync_progress: str | None = None
    slot: int | None = None
    hash: bytes | None = None
    block: int | None = None
    epoch: int | None = None
    slot_in_epoch: int | None = None
    slots_to_epoch_end: int | None = None


@dataclass(frozen=True, slots=True)
class DbAnalyserOutput:
    """What ``db-analyser`` prints.

    ``stdout`` holds the final ``ImmutableDB tip: ...`` line and the output of
    the analyses that print results (e.g. CSV benchmarks); ``trace`` holds
    stderr, where the analysis tracer writes one ``[<seconds>s] <event>`` line
    per event, e.g. the ``--show-slot-block-no`` rows and ``Snapshot stored at
    SlotNo N`` (the tracers ``analyse`` makes,
    vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/
    unstable-cardano-tools/Cardano/Tools/DBAnalyser/Run.hs:163-167, :263-264,
    :285-291).
    """

    stdout: str
    trace: str


@dataclass(frozen=True, slots=True)
class DecodeResult:
    """Outcome of a strict decode (``decodeFullAnnotator``) by a Haskell oracle.

    ``hash`` is computed from the original bytes (``MemoBytes``), e.g. the tx
    id for a transaction or the header hash for a block. ``error`` is the
    Haskell error text when ``ok`` is false.
    """

    ok: bool
    hash: bytes | None
    error: str | None


@dataclass(frozen=True, slots=True)
class ApplyTxResult:
    """Outcome of ``Ouroboros.Consensus.Ledger.SupportsMempool.applyTx`` or a submit.

    ``err_cbor`` is the HFC-wrapped ``ApplyTxErr`` in the N2C
    LocalTxSubmission shape (golden
    ``CardanoNodeToClientVersion19/ApplyTxErr_Conway``) when the oracle can
    produce it; ``cardano-cli transaction submit`` only gives ``err_text``.
    """

    accepted: bool
    txid: bytes | None
    err_cbor: bytes | None
    err_text: str | None


@dataclass(frozen=True, slots=True)
class LedgerDigests:
    """Projections of an ``ExtLedgerState`` used to compare ledgers cheaply.

    ``ext_ledger_state_sha256`` is over the snapshot encoding v1 ``state`` file
    (``Ouroboros.Consensus.Storage.LedgerDB.Snapshots``); ``utxo_sha256`` over
    the UTxO as sorted ``TxIn -> TxOut`` CBOR.
    """

    ext_ledger_state_sha256: bytes
    utxo_sha256: bytes
    pparams_cbor: bytes
    pool_distr_cbor: bytes
    praos_state_cbor: bytes
    gov_state_sha256: bytes


@dataclass(frozen=True, slots=True)
class ApplyBlockResult:
    """Outcome of ``tickThenApply``/``tickThenReapply`` on the ledger oracle (m7.0.11).

    ``ok`` is the verdict. When the block is accepted ``state_id`` names the
    new state, ``tip_slot``/``tip_hash``/``block_no`` its tip and ``digests``
    its digests (when asked for). On rejection ``err_text`` is the ``Show``
    of the ``ExtValidationError`` (or of the decoder error, ``err_path``
    ``("decode",)``) and ``err_path`` its constructor path (the consensus
    layers, the era, then the era error's constructors; see
    ``infra/ledger-oracle/README.md``, "apply_block"). ``err_cbor`` is always
    ``None``: ``ExtValidationError`` has ``Show`` but no CBOR codec in
    11.2.4 (ouroboros-consensus Ledger/Extended.hs:94-115), so the constructor
    path is what a differential compares.
    """

    ok: bool
    state_id: str | None
    digests: LedgerDigests | None
    err_cbor: bytes | None
    err_text: str | None
    err_path: tuple[str, ...] = ()
    tip_slot: int | None = None
    tip_hash: bytes | None = None
    block_no: int | None = None


@dataclass(frozen=True, slots=True)
class ModelTraceStep:
    """One command and the reference model's response, as exported (JSON objects)."""

    command: Mapping[str, object]
    response: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class ModelTrace:
    """A command/response trace of a Haskell storage reference model (m7.0.10b).

    Produced by running the q-s-m state machines of ouroboros-consensus
    ``storage-test`` (``Test.Ouroboros.Storage.ChainDB.StateMachine``,
    ``Test.Ouroboros.Storage.LedgerDB.StateMachine``) with a fixed seed and
    exporting JSONL. vibe must replay every step with an identical response
    (rework plan §2.4).
    """

    model: Literal["chaindb", "ledgerdb", "immutabledb", "volatiledb"]
    haskell_test: str
    seed: int
    steps: tuple[ModelTraceStep, ...]


@dataclass(frozen=True, slots=True)
class GoldenCase:
    """One golden file from the vendored Haskell repos (m7.0.4).

    ``kind`` is e.g. ``"disk/Block"``, ``"n2n/Header"``, ``"n2c/Query"`` or
    ``"ledger/tx"``; ``version`` the codec version directory (e.g.
    ``"CardanoNodeToNodeVersion2"``); ``path`` relative to the repo root.
    """

    kind: str
    era: Era | None
    version: str
    path: str
    data: bytes


@dataclass(frozen=True, slots=True)
class MemSample:
    """One memory sample of a node process (``Cardano.Node.Tracing.Tracers.Resources``)."""

    node: str
    ts: float
    vmrss_kb: int
    cgroup_anon_bytes: int | None


@dataclass(frozen=True, slots=True)
class MemStats:
    """Summary of a node's samples over a window."""

    samples: int
    mean_kb: float
    p95_kb: float
    max_kb: int


@dataclass(frozen=True, slots=True)
class MemReport:
    """Per-node memory summary between two timestamps (m7.0.13)."""

    since: float
    until: float
    per_node: Mapping[str, MemStats] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class TipAgreementReport:
    """Whether the sampled tips agree within a slot window (m7.0.7).

    Shaped after ``Testnet.ChainWatchdog`` in cardano-testnet. A monitor that
    could not read a tip reports ``agreed = False`` (fail closed).
    """

    window_slots: int
    agreed: bool
    tips: Mapping[str, PingTip | None]
    reason: str


@dataclass(frozen=True, slots=True)
class ScenarioReport:
    """Result of one devnet scenario (m7.0.12)."""

    name: str
    passed: bool
    details: str
    artifacts: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Oracle services
# ---------------------------------------------------------------------------


@runtime_checkable
class OracleToolbox(Protocol):
    """The cardano-node 11.2.4 release binaries (``infra/haskell-oracle``).

    Haskell: ``releaseBins`` (vendor/cardano-node/flake.nix:353-368). Paths
    are host paths; implementations make them visible to the binaries.
    """

    def version(self, tool: str) -> ToolVersion:
        """``<tool> --version`` (cardano-node, cardano-cli, snapshot-converter, ...)."""
        ...

    def query_tip(self, socket: str, magic: int) -> QueryTipOutput:
        """``cardano-cli query tip`` over N2C."""
        ...

    def ping_tip(self, host: str, port: int, magic: int) -> PingTip:
        """``cardano-cli ping --mode tip`` over N2N chain-sync (reaches vibe over N2N)."""
        ...

    def submit_tx(
        self, socket: str, magic: int, tx_cbor: bytes, era: Era = "conway"
    ) -> ApplyTxResult:
        """``cardano-cli <era> transaction submit`` over N2C LocalTxSubmission."""
        ...

    def txid(self, tx_cbor: bytes, era: Era = "conway") -> DecodeResult:
        """``cardano-cli <era> transaction txid`` on a text-envelope-wrapped tx."""
        ...

    def query(self, socket: str, magic: int, what: str, *args: str, era: Era = "conway") -> object:
        """``cardano-cli <era> query <what> ...`` with JSON output, parsed."""
        ...

    def db_analyser(self, db: str, config: str, *analysis: str) -> DbAnalyserOutput:
        """``db-analyser --db DB --config CONFIG ANALYSIS...``; stdout and the trace."""
        ...

    def store_ledger(self, db: str, config: str, slot: int) -> str:
        """``db-analyser --store-ledger SLOT``; returns the snapshot directory.

        The snapshot is taken at the first block at or after ``slot``
        (``storeLedgerStateAt``), so its directory may name a later slot.
        """
        ...

    def synthesize(self, config: str, creds: str, db: str, slots: int) -> str:
        """``db-synthesizer`` with a bulk credentials file; returns ``db``."""
        ...


@runtime_checkable
class LedgerOracle(Protocol):
    """The Haskell ledger-oracle sidecar (``infra/ledger-oracle``, m7.0.8 onwards).

    State ids are opaque handles to ``ExtLedgerState`` values held by the
    sidecar. m7.0.10b adds the extra endpoints listed in rework plan §2.4.
    """

    def decode(
        self, kind: str, era: Era, protocol_version: tuple[int, int], cbor: bytes
    ) -> DecodeResult:
        """Strict decode at ``protocol_version`` (``decodeFullAnnotator``)."""
        ...

    def load_snapshot(self, path: str) -> str:
        """Load a v1 ledger snapshot directory (``<slot>/{state,tables,meta}``)."""
        ...

    def tick(self, state_id: str, slot: int) -> str:
        """Tick the ledger to ``slot``; returns the new state id."""
        ...

    def apply_tx(self, state_id: str, tx_cbor: bytes) -> tuple[ApplyTxResult, str | None]:
        """``applyTx``; returns the result and the new state id when accepted."""
        ...

    def apply_block(
        self, state_id: str, block_cbor: bytes, mode: Literal["validate", "reapply"]
    ) -> ApplyBlockResult:
        """``tickThenApply`` (validate) or ``tickThenReapply`` (reapply)."""
        ...

    def digests(self, state_id: str) -> LedgerDigests:
        """Digests of the ledger state ``state_id``."""
        ...

    def model_traces(
        self,
        model: Literal["chaindb", "ledgerdb", "immutabledb", "volatiledb"],
        seed: int,
        count: int,
    ) -> Iterator[ModelTrace]:
        """Storage reference-model traces with a fixed seed (m7.0.10b)."""
        ...


@runtime_checkable
class CddlValidator(Protocol):
    """CDDL validation and generation (m7.0.5).

    Used as ``cuddle``/``cddl`` are in ``Test.Util.Serialisation.CDDL`` and
    cardano-diffusion's ``cddl/Main.hs``.
    """

    def validate(self, spec: str, rule: str, cbor: bytes) -> tuple[bool, str]:
        """Validate ``cbor`` against ``rule`` of ``spec``; returns (ok, message)."""
        ...

    def generate(self, spec: str, rule: str, n: int, seed: int) -> Sequence[bytes]:
        """Generate ``n`` instances of ``rule`` deterministically from ``seed``."""
        ...


# ---------------------------------------------------------------------------
# Golden corpus codec adapters (registered by other systems)
# ---------------------------------------------------------------------------


@runtime_checkable
class CodecAdapter(Protocol):
    """A vibe codec under test for some golden kinds (m7.0.4 drives it).

    ``hash`` must come from the ORIGINAL bytes (``MemoBytes``), never from a
    re-encoding.
    """

    kinds: frozenset[str]

    def decode(self, case: GoldenCase) -> object:
        """Decode the golden bytes with vibe's codec."""
        ...

    def encode(self, value: object, case: GoldenCase) -> bytes:
        """Encode ``value`` with vibe's codec; must equal ``case.data``."""
        ...

    def hash(self, value: object) -> bytes | None:
        """The value's hash from its original bytes, or None if it has none."""
        ...


_CODECS: dict[str, CodecAdapter] = {}


def register_codec(adapter: CodecAdapter) -> None:
    """Register ``adapter`` for each of its kinds; a kind has one adapter."""
    clash = sorted(k for k in adapter.kinds if k in _CODECS and _CODECS[k] is not adapter)
    if clash:
        raise ValueError(f"codec kinds already registered: {clash}")
    for kind in adapter.kinds:
        _CODECS[kind] = adapter


def codec_for(kind: str) -> CodecAdapter | None:
    """The adapter registered for ``kind``, if any."""
    return _CODECS.get(kind)


def registered_codecs() -> Mapping[str, CodecAdapter]:
    """A snapshot of the registry, kind to adapter."""
    return dict(_CODECS)


# ---------------------------------------------------------------------------
# Devnet harness
# ---------------------------------------------------------------------------


@runtime_checkable
class NodeHandle(Protocol):
    """One devnet node (Haskell or vibe)."""

    name: str
    kind: Literal["haskell", "vibe"]
    socket_path: str
    n2n_addr: tuple[str, int]

    def kill(self, signal: str = "KILL") -> None:
        """Send ``signal`` to the node process."""
        ...

    def restart(self) -> None:
        """Start the node again on the same database."""
        ...

    def pid(self) -> int:
        """The real node process id, never a wrapper's (LIVE-7)."""
        ...


@runtime_checkable
class Devnet(Protocol):
    """A private devnet of two Haskell 11.2.4 nodes plus vibe (m7.0.6)."""

    def up(self, profile: DevnetProfile) -> None:
        """Generate (``cardano-testnet create-env``) and start the devnet."""
        ...

    def nodes(self) -> Sequence[NodeHandle]:
        """All nodes of the running devnet."""
        ...

    def partition(self, a: str, b: str) -> None:
        """Cut the link between nodes ``a`` and ``b``."""
        ...

    def heal(self) -> None:
        """Remove every partition."""
        ...

    def wait_epoch(self, n: int, timeout_s: float) -> None:
        """Block until the chain reaches epoch ``n``."""
        ...

    def run_scenario(self, name: str) -> ScenarioReport:
        """Run a named scenario (m7.0.12)."""
        ...


@runtime_checkable
class TipMonitor(Protocol):
    """Tip agreement monitor, ``ChainWatchdog``-shaped (m7.0.7)."""

    def sample(self) -> dict[str, PingTip | None]:
        """Read every node's tip; ``None`` when it could not be read."""
        ...

    def agreement(self, window_slots: int = 2160) -> TipAgreementReport:
        """Whether the tips agree within ``window_slots``; fails closed."""
        ...


@runtime_checkable
class MemSampler(Protocol):
    """Memory sampler, ``Resources.hs``-shaped (m7.0.13)."""

    def sample(self, node: NodeHandle) -> MemSample:
        """Sample the node's current VmRSS and cgroup anonymous memory."""
        ...

    def report(self, since: float, until: float) -> MemReport:
        """Mean, p95 and max per node over the window."""
        ...


# ---------------------------------------------------------------------------
# Sinks implemented by other systems so differential drivers can feed vibe
# ---------------------------------------------------------------------------


@runtime_checkable
class VibeTxSink(Protocol):
    """vibe's tx entry point: the in-process mempool now, N2C LocalTxSubmission later."""

    def submit(self, tx_cbor: bytes) -> ApplyTxResult:
        """Submit a tx and report vibe's verdict."""
        ...


@runtime_checkable
class VibeChainSink(Protocol):
    """vibe's block entry point: ``ChainDB.addBlockAsync`` plus tip and digests."""

    def add_block(self, block_cbor: bytes) -> None:
        """Add a block and wait for chain selection to process it."""
        ...

    def tip(self) -> "vibe.cardano.network.block.Tip":  # noqa: F821, UP037
        """The current tip (``Tip`` from the S7 contract ``vibe.cardano.network.block``)."""
        ...

    def digests(self) -> LedgerDigests:
        """Digests of vibe's current ledger state."""
        ...
