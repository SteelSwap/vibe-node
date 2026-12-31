"""Client for the Haskell ledger oracle (``infra/ledger-oracle``).

The oracle is a small Haskell program linked against the exact library set of
cardano-node 11.2.4 (cardano-ledger-conway 1.24.0.2, cardano-protocol 0.2.0.3,
ouroboros-consensus 5.5.0.0, ...). It answers decode questions over JSON lines
on stdin/stdout; this module runs it (by default with ``docker run -i``) and
implements the ``LedgerOracle`` contract (:mod:`vibe.tools.oracle.types`,
module m7.0.2): decode (m7.0.8), the ledger-binary primitive decoders and the
ledger-state endpoints ``load_snapshot``/``tick``/``apply_tx``/``digests``
(m7.0.10), the encoders ``encode``/``update_cost_models`` (m7.0.10b), and
the plutus-ledger-api ``plutus.*`` endpoints (m7.5.7), ``apply_block``
(m7.0.11a: the LedgerDB forker's ``tickThenApply``/``tickThenReapply``) and the
ChainDB session ops ``chaindb_*`` (m7.0.11 part b: a real ChainDB's
``addBlockAsync``, ``getTipPoint``, ``getCurrentChain`` and
``getIsInvalidBlock``), and from the e7 image ``block_txids`` (every
transaction of a disk-encoded block: ``txIdTx``, ``sizeTxF``, the outputs and
the phase-2 flag) and ``digests_ext`` (the ``ExtLedgerState`` file digest
alone, without encoding the UTxO; also ``apply_block``'s ``ext_digest``)
and ``scripts_needed`` (``getScriptsNeeded`` of a Conway transaction body
over a given UTxO). The e7 image is pinned: those methods answer from it, and
raise on an older image without the op.

The image is pinned by image ID, like the toolbox (:data:`PINNED_IMAGES`,
``infra/ledger-oracle/README.md`` "Pinned image"): the client refuses an image
whose ID is not pinned, so a stale local tag cannot answer for 11.2.4. Set
``VIBE_LEDGER_ORACLE_ALLOW_UNPINNED=1`` only while developing a new endpoint;
vectors are frozen with a pinned image and record its ID.

What a decode answer means (Haskell counterparts, paths under ``vendor/``):

* ledger kinds (``tx``, ``txbody``, ``witnesses``, ``auxdata``, ``header``,
  ``block``) run ``Cardano.Ledger.Binary.Decoding.decodeFullAnnotator``
  (cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding.hs:171-179)
  at the requested protocol version, or at the era's ``eraProtVerLow`` when
  none is given;
* consensus kinds (``gentx``, ``n2n-block``, ``n2n-header``, ``disk-block``,
  ``n2c-gentx``, ``n2c-apply-tx-err``) run the hard-fork-combinator codecs of
  ``CardanoBlock``
  (ouroboros-consensus/.../HardFork/Combinator/Serialisation/SerialiseDisk.hs:52-58,
  SerialiseNodeToNode.hs:118-159, SerialiseNodeToClient.hs:362-385 at
  ``CardanoNodeToClientVersion19``), which always decode at ``eraProtVerLow``
  of the era in the HFC tag;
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
import platform
import shutil
import subprocess
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Literal

from vibe.tools.oracle.toolbox import ImagePin
from vibe.tools.oracle.types import (
    ApplyBlockResult,
    ApplyTxResult,
    DecodeResult,
    Era,
    LedgerDigests,
)

__all__ = [
    "ALLOW_UNPINNED_ENV",
    "DEFAULT_IMAGE",
    "IMAGE_ENV",
    "LOE_SESSION_BASE_DEPS_IMAGE_ID",
    "LOE_SESSION_PIN_ARCHES",
    "host_arch",
    "PINNED_IMAGES",
    "ApplyTxAnswer",
    "EncodeAnswer",
    "DecodeKind",
    "LedgerDecodeAnswer",
    "LedgerOracleError",
    "PrimitiveAnswer",
    "BlockTx",
    "BlockTxIds",
    "ScriptNeeded",
    "ScriptsNeededAnswer",
    "SubprocessLedgerOracle",
    "default_command",
    "image_available",
    "image_id",
    "is_pinned",
    "require_freezable",
    "require_pinned",
]

IMAGE_ENV = "VIBE_LEDGER_ORACLE_IMAGE"
ALLOW_UNPINNED_ENV = "VIBE_LEDGER_ORACLE_ALLOW_UNPINNED"
DEFAULT_IMAGE = os.environ.get(IMAGE_ENV, "vibe-node/ledger-oracle:11.2.4")
"""Docker image built from ``infra/ledger-oracle/Dockerfile``."""

PINNED_IMAGES: tuple[ImagePin, ...] = (
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:cc1471885dd7d1aca648e84d304e09314a3afae9350ec95c84a3c3a3c4fec573",
        config_digest="sha256:ef03a1933eec903c5e68c1df7afff09533431ec6745566c616d603ca217b9ed1",
    ),
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:2d9f6beccffbb6f984c679bdccac08dd644b86beeb2f6c3b814b894aa2bcd04f",
        config_digest="sha256:3c1ae9383757969d800a953abea53bb7c03b3e3e0a89002c0338e10cd7b7dad0",
    ),
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:23fb2c03665be3b5b091ff3b1d3343137e6d4f3d23dbafeac342c037aae90dd8",
        config_digest="sha256:d3546dc3f767e5495a4a60a93a1a8d930140d75a3677ce76b80d594c9760981c",
    ),
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:e3949e62817bb893123dc6d908d567ddceb18f27827cf80e5bf0f7bfe4f5d9ae",
        config_digest="sha256:3397fc3dfff2388c6901256e7f949d8bfed7afc508f34eeebf99ffd9c897a44e",
    ),
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:df7a7c36640bea8bfbce62bd99dfcbe5a438bc6d17900999382a878e7672db20",
        config_digest="sha256:e5118f0f8faa6f4a578aad0fd3071d90696e30e324c7b43a7f23dda516b3a47c",
    ),
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:a947ed9ac6f94febf87e5112101471aada818a669c4d319fedb395c2363433ee",
        config_digest="sha256:24a6d0ce15e973d316d8ab155fb47617e7786615c1fd4603664d3e33b58504ba",
    ),
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:60b91defdec2f1d17af63328d6a69f54485777afbd4a42d362223fcfc862510e",
        config_digest="sha256:bacd49319d7d4c2978b93fe86453528adebe6029573a758fbf0cd466dca886e6",
    ),
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:04ad95cf9927c106081debb205aef13eafb5d07d161f9b4778f1af704d723f85",
        config_digest="sha256:254d7f27bb1e91f3d6e10f891425f8c8bdbf7e7d52e3991b91cd0f65d1f1c5ab",
    ),
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:0d75268a21b0d6b1be8c1976c1e2716e454c3d78e5931f2dcd16845bba9ab30f",
        config_digest="sha256:cc7754fdd61fc673bc5b18deb2cf9a1516e5e5f15018dc44b5ca25876b86714f",
    ),
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:f75505101b61bb5812cc71b2eb3a2e532f8b89841119dee4d2adff782fbc3060",
        config_digest="sha256:79cf65c86805dacb025671758eaf63b6cdd9d3a86d6fdfe10a66735868b5c60e",
    ),
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:56c884a4f9039bd6bbd31a7f7c1dddc2b70a1bb34a7a079ebf74378bf1d5b900",
        config_digest="sha256:c0c024df525f2e2b6467d6a7adae794f6d61079f4293f6c37d54af63f64cc7d9",
    ),
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:47a3d1a8243b86be85a667e4cd2ee9d50016db488ff852fb62c06473e1246b6c",
        config_digest="sha256:13c243d8bf7c334fb74b3a3196ac60eb4b3259dd5f3eb4ba84c41db9aa0964a8",
    ),
    ImagePin(
        arch="amd64",
        manifest_digest="sha256:38c9e803aa90c5fea4cd11e2c82fe64fe43262618dde805b7f447c275f0cbb49",
        config_digest="sha256:b6c7702c35b4dc253ff974958ed79f6a4be684693264bb46e2522add2fc8c173",
    ),
    ImagePin(
        arch="amd64",
        # e8 (M7.0.16c): built on the classic (overlay2) store only, so there is
        # no containerd manifest digest to pin.
        manifest_digest="",
        config_digest="sha256:dc511eb95cc808175eedcd40d6e6522cfe0fb8ffb4d220f4cb5265258b843182",
    ),
)
"""Reproducible builds of ``infra/ledger-oracle``, as for the toolbox: m7.0.10b, then
m7.1.3 (adds ``encode_primitive`` and the Coders decoders), then m7.3.6 (m7.1.3
plus the leader endpoints ``leader_value`` and ``check_is_leader``), then m7.3.12
(m7.3.6 plus the ``summary`` op: ``hardForkSummary`` of a loaded state), then m7.0.10c
(m7.3.12 plus Haskell's ``gen-header`` and our ``gen-header-seeded``, built as
``vibe-node/ledger-oracle:11.2.4-m7010c`` and, from uncached ``build``,
``gen-header-deps``, ``gen-header-build`` and ``runtime`` stages, ``11.2.4-m7010c-b``),
then m7.5.7 (m7.0.10c plus the ``plutus.*`` ledger-API endpoints, with ghcup pinned by
URL and SHA-256 in the toolchain stage; ``vibe-node/ledger-oracle:11.2.4-m757``; the
uplc fork's ``ledger_api_1.71.0.0.golden.json`` records it), then m7.5.7r (m7.5.7 with
``plutus.tx_info_to_data`` in m7.5.9a's request and answer shape and m7.5.9a's
``plutus.ledger_api_from_data``; ``11.2.4-m757r`` and, uncached, ``11.2.4-m757r-c``), then
e3 (m7.5.7r plus wave E3's ops: m7.3.8b's ``envelope_checks`` and
``verify_header_integrity``, m7.3.11a's ``ledger_view_forecast`` and
``protocol_ledger_view``, m7.3.15's ``translate_era`` and ``translate_chain_dep_state``;
``11.2.4-e3`` and, uncached, ``11.2.4-e3-c``), then e4 (e3 plus m7.3.8c's
``block_integrity``, VNODE-637's ``encode_real_point``, ``decode_real_point`` and
``decode_snapshot_envelope``, and VNODE-624's ``map_term`` and ``set_term`` primitive
decoders; ``11.2.4-e4`` and, uncached, ``11.2.4-e4-c``), then e5 (e4 plus m7.0.11a's
``apply_block``: the LedgerDB forker's ``tickThenApply``/``tickThenReapply`` of one
disk-encoded block on a held state; ``11.2.4-e5`` and, uncached, ``11.2.4-e5-c``),
then e6 (e5 plus m7.0.11 part b's ChainDB session ops ``chaindb_open``,
``chaindb_add_block``, ``chaindb_tip``, ``chaindb_reopen``, ``chaindb_blocks`` and
``chaindb_close``; ``11.2.4-e6`` and, uncached, ``11.2.4-e6-c``), then e7 (e6 plus
m7.0.11c's ``block_txids``, ``digests_ext``, ``apply_block``'s ``ext_digest`` option and
``scripts_needed``; ``11.2.4-e7`` and, uncached, ``11.2.4-e7-c``), and e7's amd64 build
(m7.0.11c: built twice by a BuildKit builder of its own, its OCI and Docker exports
loaded, ``infra/ledger-oracle/scripts/build_e7_oci.sh``). e8 (e7 plus M7.0.16c's LoE
sessions: ``chaindb_open``'s ``loe`` flag, ``chaindb_set_loe``,
``chaindb_trigger_reprocess``, ``chaindb_restart``) is pinned for **amd64 only**,
built twice on the devnet host's classic store on top of the pinned deps image
(:data:`LOE_SESSION_BASE_DEPS_IMAGE_ID`) by ``infra/ledger-oracle/scripts/build_e8.sh``,
so its reproducibility is shown on that base, not from the toolchain up (VNODE-813).
There is no arm64 e8 pin (:data:`LOE_SESSION_PIN_ARCHES`), so on an arm64 machine the
LoE oracle test skips and the LoE vectors are frozen and checked on amd64.
Each later build answers every earlier frozen vector identically, re-checked with it.

``manifest_digest`` is the image ID under Docker's containerd image store,
``config_digest`` under the classic store. The README's "Pinned image" table
records the same IDs and the build command.
"""

LOE_SESSION_PIN_ARCHES: tuple[str, ...] = ("amd64",)
"""The architectures with a pinned image that has the LoE session ops (e8, M7.0.16c).

There is no arm64 e8 pin: an arm64 machine's pinned image (e7 at most) lacks
``chaindb_set_loe``, ``chaindb_trigger_reprocess`` and ``chaindb_restart``, and
the oracle test that needs them skips, naming this. On an architecture listed
here a missing op is a failure instead (a stale image tag must not hide the
comparison)."""


def host_arch() -> str:
    """This machine's architecture in Docker's spelling (``amd64``, ``arm64``).

    The oracle images run natively (README: never emulated), so this is the
    architecture of the image the client starts.
    """
    m = platform.machine().lower()
    return {"x86_64": "amd64", "aarch64": "arm64"}.get(m, m)


LOE_SESSION_BASE_DEPS_IMAGE_ID = (
    "sha256:414a83719408ee94749e869bd8e2edb9ffd9ca98a10aca147c995b9e52423592"
)
"""The deps image e8 is built on (``vibe-node/ledger-oracle-deps:11.2.4-m7010``).

``build_e8.sh`` builds e8 twice with this image as its ``deps`` stage (the base
genesis-traces is pinned on), so e8's two equal IDs show reproducibility on top
of it, not from the toolchain up: that this image equals a deps stage built from
the toolchain is not established (VNODE-813; infra/ledger-oracle/README.md,
"Pinned image", e8). ``loe-scenarios.meta.json`` records it as
``oracle.base_deps_image_id``."""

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
    "n2c-gentx",
    "n2c-apply-tx-err",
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
    value_text: str | None = None


@dataclass(frozen=True, slots=True)
class EncodeAnswer:
    """The oracle's answer to one ``encode`` request.

    ``cbor`` is ``serialize' version value`` (cardano-ledger-binary
    Encoding.hs:56-57); ``json`` is the type's ``ToJSON`` of the value Haskell
    built from the request, so the caller can see what it encoded.
    """

    cbor: bytes
    json: object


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


@dataclass(frozen=True, slots=True)
class BlockTx:
    """One transaction of a ``block_txids`` answer, as Haskell holds it in the block.

    ``txid`` is ``txIdTx`` (cardano-ledger-core Core.hs:671-675), ``size`` is
    ``tx ^. sizeTxF`` (Core.hs:200) and ``outputs`` the length of the body's
    outputs, as db-analyser counts them
    (unstable-cardano-tools Cardano/Tools/DBAnalyser/Block/Shelley.hs:52-61).
    ``is_valid`` is the ``IsPhase2Valid`` flag (Alonzo/Tx.hs:314-333), None
    before Alonzo, where transactions carry none.
    """

    txid: bytes
    size: int
    outputs: int
    is_valid: bool | None


@dataclass(frozen=True, slots=True)
class BlockTxIds:
    """A ``block_txids`` answer: the block's HFC era index, header hash and transactions."""

    era: int
    header_hash: bytes
    txs: tuple[BlockTx, ...]


def _block_txids(answer: Mapping[str, object]) -> BlockTxIds:
    txs = answer["txs"]
    assert isinstance(txs, list)
    return BlockTxIds(
        era=int(answer["era"]),  # type: ignore[call-overload]
        header_hash=bytes.fromhex(str(answer["header_hash"])),
        txs=tuple(
            BlockTx(
                txid=bytes.fromhex(str(t["txid"])),
                size=int(t["size"]),
                outputs=int(t["outputs"]),
                is_valid=None if t.get("is_valid") is None else bool(t["is_valid"]),
            )
            for t in txs
        ),
    )


@dataclass(frozen=True, slots=True)
class ScriptNeeded:
    """One entry of Haskell's ``AlonzoScriptsNeeded`` list (a ``scripts_needed`` answer).

    ``purpose`` names the ``ConwayPlutusPurpose`` constructor (``spending``,
    ``minting``, ``certifying``, ``withdrawing``, ``voting``, ``proposing``) and
    ``tag`` is its redeemer tag, 0 to 5 in that order (Conway/Scripts.hs:202-209);
    ``index`` is the ``AsIxItem`` index, ``item`` the item's ``EncCBOR`` at
    Conway's ``eraProtVerLow`` (a ``TxIn``, ``PolicyID``, ``TxCert``,
    ``AccountAddress``, ``Voter`` or ``ProposalProcedure``) and ``script_hash``
    the needed script's hash.
    """

    purpose: str
    tag: int
    index: int
    item: bytes
    script_hash: bytes

    def as_ix(self) -> tuple[int, int]:
        """``(tag, index)``: the redeemer pointer this entry needs."""
        return (self.tag, self.index)


@dataclass(frozen=True, slots=True)
class ScriptsNeededAnswer:
    """A ``scripts_needed`` answer: the list in Haskell's order, and its set of hashes.

    ``needed`` is ``getScriptsNeeded`` = ``getConwayScriptsNeeded``
    (cardano-ledger Conway/UTxO.hs:62-105): spending, withdrawing, certifying,
    minting, voting, then proposing. ``script_hashes`` is
    ``getScriptsHashesNeeded`` of it (Alonzo/UTxO.hs:241-242).
    """

    needed: tuple[ScriptNeeded, ...]
    script_hashes: frozenset[bytes]


def _scripts_needed(answer: Mapping[str, object]) -> ScriptsNeededAnswer:
    rows = answer["scripts_needed"]
    hashes = answer["script_hashes"]
    assert isinstance(rows, list) and isinstance(hashes, list)
    return ScriptsNeededAnswer(
        needed=tuple(
            ScriptNeeded(
                purpose=str(r["purpose"]),
                tag=int(r["tag"]),
                index=int(r["index"]),
                item=bytes.fromhex(str(r["item"])),
                script_hash=bytes.fromhex(str(r["script_hash"])),
            )
            for r in rows
        ),
        script_hashes=frozenset(bytes.fromhex(str(h)) for h in hashes),
    )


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


def image_id(image: str = DEFAULT_IMAGE) -> str | None:
    """The local image ID of ``image``, or None when docker or the image is missing."""
    if shutil.which("docker") is None:
        return None
    proc = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout.strip() or None if proc.returncode == 0 else None


def is_pinned(iid: str | None) -> bool:
    """True if ``iid`` is one of :data:`PINNED_IMAGES` (either store's ID).

    An empty digest (e8 has no containerd-store build) never matches.
    """
    return bool(iid) and any(iid in (p.manifest_digest, p.config_digest) for p in PINNED_IMAGES)


def require_pinned(image: str = DEFAULT_IMAGE) -> str:
    """Return ``image``'s ID; raise :class:`LedgerOracleError` unless it is pinned.

    ``VIBE_LEDGER_ORACLE_ALLOW_UNPINNED=1`` lets an unpinned build answer (for
    developing a new endpoint); such answers must not be frozen.
    """
    iid = image_id(image)
    if iid is None:
        raise LedgerOracleError(f"ledger oracle image {image} is not built")
    if not is_pinned(iid) and os.environ.get(ALLOW_UNPINNED_ENV) != "1":
        raise LedgerOracleError(
            f"ledger oracle image {image} is {iid}, which is not a pinned build "
            "(infra/ledger-oracle/README.md, 'Pinned image'); rebuild it reproducibly "
            f"or set {ALLOW_UNPINNED_ENV}=1 while developing an endpoint"
        )
    return iid


def require_freezable(iid: str | None) -> str:
    """Return ``iid``; raise :class:`LedgerOracleError` unless it is a pinned build.

    Every writer of frozen oracle output calls this before writing, so
    ``VIBE_LEDGER_ORACLE_ALLOW_UNPINNED`` can answer questions while an
    endpoint is developed but can never produce a golden vector.
    """
    if not is_pinned(iid):
        raise LedgerOracleError(
            f"oracle image {iid} is not a pinned build; nothing is frozen "
            "(infra/ledger-oracle/README.md, 'Pinned image')"
        )
    assert iid is not None
    return iid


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


def _ledger_digests(d: Mapping[str, object]) -> LedgerDigests:
    """:class:`LedgerDigests` from a ``digests`` answer of an unticked state."""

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


def _unhex(value: object) -> bytes | None:
    return None if value is None else bytes.fromhex(str(value))


class SubprocessLedgerOracle:
    """``LedgerOracle`` backed by one long-running oracle process.

    Requests are serialised: one JSON line out, one JSON line back, matched by
    the request ``id``. Both pipes are buffered (``bufsize=-1``): an answer is
    read in pipe-sized chunks, not byte by byte, which is what makes a
    gigabyte-sized answer (a preview ``nes_cbor``) readable; every write is
    flushed. After an interrupted request the next one
    resynchronises: it ends any half-written line and drops every answer (or
    fragment) that is not its own, so a timeout in one test never hands its
    answer to the next. Use it as a context manager, or call :meth:`close`.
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
        With the default command the image must be pinned
        (:func:`require_pinned`) and is run by that ID, never by the tag;
        :attr:`image_id` is the ID, for the meta of frozen vectors. An explicit ``command`` is run as given
        (``image_id`` None).
        """
        self.image_id: str | None = None
        if command is None:
            self.image_id = require_pinned(image)
            # Run the ID that was checked, not the tag: a tag re-pointed
            # between the check and ``docker run`` must not answer.
            command = default_command(self.image_id, mounts)
        self._command = list(command)
        # Buffered both ways (io.BufferedReader / io.BufferedWriter). With
        # bufsize=0 the pipes were raw FileIO, whose readline() reads one byte
        # per system call, so an answer of N bytes cost N reads.
        self._proc = subprocess.Popen(
            self._command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=-1,
        )
        self._lock = threading.Lock()
        self._next_id = 0
        # Set while a request is between its write and its answer. If it is
        # still set when the next request starts, that request was interrupted
        # (pytest-timeout's SIGALRM, KeyboardInterrupt): the oracle may hold
        # half a request line, and the pipe its answer or half of one.
        self._dirty = False
        #: Lines dropped while resynchronising after an interrupted request.
        self.discarded = 0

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
            rid = self._next_id
            body = dict(payload)
            body["id"] = rid
            stdin, stdout = self._proc.stdin, self._proc.stdout
            if stdin is None or stdout is None or self._proc.poll() is not None:
                raise LedgerOracleError(f"oracle is not running: {self._stderr_tail()}")
            # The process is kept, not restarted: it holds state (load_snapshot
            # and tick return state ids, LedgerOracle.Ledger's envStates).
            resync = self._dirty
            self._dirty = True
            if resync:
                # End any half-written request line. The oracle answers it (or
                # the empty line) with an error whose id is null
                # (LedgerOracle.Rpc.handleLine), which is dropped below.
                stdin.write(b"\n")
            stdin.write(json.dumps(body).encode() + b"\n")
            stdin.flush()
            while True:
                line = stdout.readline()
                if not line:
                    raise LedgerOracleError(f"oracle closed its output: {self._stderr_tail()}")
                try:
                    answer = json.loads(line)
                except ValueError:
                    if not resync:
                        raise
                    answer = None  # the rest of a line an interrupted read began
                aid = answer.get("id") if isinstance(answer, dict) else None
                if aid == rid and not isinstance(aid, bool):
                    self._dirty = False
                    return answer
                stale = aid is None or (
                    isinstance(aid, int) and not isinstance(aid, bool) and aid < rid
                )
                if resync and stale:
                    # Ids only grow, so a null or smaller id is never this
                    # request's answer: it belongs to an interrupted request.
                    self.discarded += 1
                    continue
                raise LedgerOracleError(f"out-of-order answer {answer!r} for request {rid}")

    def request_many(self, payloads: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
        """Send independent requests pipelined; their answers, in order.

        The oracle answers one line per request in order (``ledger-oracle
        serve``), so the requests are written by a helper thread while the
        answers are read: the per-request round trip through ``docker run -i``
        is paid once, not per request. Use it only for requests that do not
        depend on each other's answers (a state id a later request names must
        come from an earlier call). An out-of-order or missing answer raises.
        """
        with self._lock:
            stdin, stdout = self._proc.stdin, self._proc.stdout
            if stdin is None or stdout is None or self._proc.poll() is not None:
                raise LedgerOracleError(f"oracle is not running: {self._stderr_tail()}")
            if self._dirty:
                raise LedgerOracleError(
                    "an interrupted request is pending; send one request first"
                )
            first = self._next_id + 1
            self._next_id += len(payloads)
            lines = [
                json.dumps({**dict(p), "id": first + i}).encode() + b"\n"
                for i, p in enumerate(payloads)
            ]
            self._dirty = True
            failure: list[BaseException] = []

            def write() -> None:
                try:
                    for chunk in range(0, len(lines), 256):
                        stdin.write(b"".join(lines[chunk : chunk + 256]))
                        stdin.flush()
                except BaseException as e:  # reported by the reader below
                    failure.append(e)

            writer = threading.Thread(target=write, daemon=True)
            writer.start()
            out: list[dict[str, object]] = []
            for i in range(len(lines)):
                line = stdout.readline()
                if not line:
                    raise LedgerOracleError(f"oracle closed its output: {self._stderr_tail()}")
                answer = json.loads(line)
                if not isinstance(answer, dict) or answer.get("id") != first + i:
                    raise LedgerOracleError(
                        f"out-of-order answer {answer!r} for request {first + i}"
                    )
                out.append(answer)
            writer.join()
            if failure:
                raise LedgerOracleError(f"writing the requests failed: {failure[0]!r}")
            self._dirty = False
            return out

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
            value_text=answer.get("value_text"),  # type: ignore[arg-type]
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

    def encode(
        self,
        type_: str,
        version: int,
        *,
        value: object = None,
        value_cbor: bytes | None = None,
    ) -> EncodeAnswer:
        """Haskell's ``serialize' version`` of a value of ``type_``.

        The value is given as JSON (``value``, read with the type's
        ``FromJSON``) or as CBOR (``value_cbor``, read with ``decCBOR`` at
        ``version`` first). The types are ``encode_types`` in :meth:`version`
        (``LedgerOracle.Encode.codecs``).
        """
        payload: dict[str, object] = {"op": "encode", "type": type_, "version": version}
        if value_cbor is not None:
            payload["value_cbor"] = value_cbor.hex()
        else:
            payload["value"] = value
        a = self._checked(payload, "cbor")
        return EncodeAnswer(cbor=bytes.fromhex(str(a["cbor"])), json=a.get("json"))

    def encode_primitive(self, encoder: str, version: int, value: object) -> bytes:
        """Haskell's ``serialize' version`` of one cardano-ledger-binary encoder.

        ``encoder`` is one of ``primitive_encoders`` in :meth:`version`
        (``LedgerOracle.Coders.encoders``; module m7.1.3): a primitive
        (``encodeWord8``, ``encodeFloat16``, ``encodeSet``...) or a Coders
        encoder of the ledger-binary test types; ``value`` is its JSON form.
        A value the encoder cannot take raises :class:`LedgerOracleError`.
        """
        a = self._checked(
            {"op": "encode_primitive", "encoder": encoder, "version": version, "value": value},
            "cbor",
        )
        return bytes.fromhex(str(a["cbor"]))

    def update_cost_models(
        self,
        old: Mapping[int, Sequence[int]],
        update: Mapping[int, Sequence[int]],
        version: int,
    ) -> dict[str, object]:
        """``updateCostModels old (CostModelsUpdate update)`` (CostModels.hs:469-484).

        Both sides are language-number -> parameter maps, built as the
        version-9+ decoder builds them (``mkCostModelsLenientLazy``). The
        answer has ``result``/``old``/``update`` (``valid``, ``valid_names``,
        ``unknown``, ``flat``) and ``cbor`` (``serialize' version`` of the result).
        """
        return self._checked(
            {
                "op": "update_cost_models",
                "version": version,
                "old": {str(k): list(v) for k, v in old.items()},
                "update": {str(k): list(v) for k, v in update.items()},
            },
            "result",
        )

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

    def leader_value(
        self, cert_nat: int, cert_nat_max: int, sigma: Fraction, f: Fraction
    ) -> dict[str, object]:
        """``checkLeaderNatValue (assertBoundedNatural cert_nat_max cert_nat) sigma
        (mkActiveSlotCoeff f)`` (cardano-protocol BlockHeader.hs:377-406).

        The answer has ``leader`` (the library's verdict), ``f_is_one``, and the
        function's intermediate ``FixedPoint`` values as raw integers:
        ``active_slot_log``, ``recip_q``, ``x`` and ``taylor`` (``result``,
        ``approx``, ``iterations`` of ``taylorExpCmp 3 recip_q x``).
        """
        return self._checked(
            {
                "op": "leader_value",
                "cert_nat": cert_nat,
                "cert_nat_max": cert_nat_max,
                "sigma": [sigma.numerator, sigma.denominator],
                "f": [f.numerator, f.denominator],
            },
            "leader",
        )

    def check_is_leader(
        self,
        *,
        vrf_sign_key: bytes,
        cold_vk: bytes,
        slot: int,
        epoch_nonce: bytes | None,
        f: Fraction,
        pool_distr: Sequence[tuple[bytes, Fraction, bytes]],
        total_active_stake: int,
    ) -> dict[str, object]:
        """``checkIsLeader`` of ``Praos StandardCrypto`` (Praos.hs:408-430).

        ``pool_distr`` is ``(pool key hash, relative stake, VRF key hash)``
        rows; ``epoch_nonce`` None is ``NeutralNonce``. The answer has
        ``is_leader``, ``is_leader_vrf_res`` (``[output, proof]`` or None),
        ``input_vrf``, ``vrf_output``, ``vrf_proof``, ``leader_value`` and
        ``cold_key_hash``.
        """
        return self._checked(
            {
                "op": "check_is_leader",
                "vrf_sign_key": vrf_sign_key.hex(),
                "cold_vk": cold_vk.hex(),
                "slot": slot,
                "epoch_nonce": None if epoch_nonce is None else epoch_nonce.hex(),
                "f": [f.numerator, f.denominator],
                "pool_distr": [
                    [p.hex(), [s.numerator, s.denominator], v.hex()] for p, s, v in pool_distr
                ],
                "total_active_stake": total_active_stake,
            },
            "is_leader",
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

    def digests_ext(self, state_id: str) -> dict[str, object]:
        """The ``ExtLedgerState`` file digest of an unticked state, without the UTxO (e7).

        ``{era, ext_ledger_state_sha256, praos_state_cbor, tip_slot,
        tip_hash}``: ``ext_ledger_state_sha256`` is the ``digests`` field of
        that name, SHA-256 of the state as the V2 LedgerDB writes a
        snapshot's ``state`` file (``writeExtLedgerState`` of
        ``encodeDiskExtLedgerState`` through ``encodeL``, ouroboros-consensus
        Storage/LedgerDB/Snapshots.hs:401-414,467-469; V2/InMemory.hs:218).
        The UTxO is in the ``tables`` file, so the call does not encode it:
        ``digests`` encodes the whole UTxO (about 20 s and 6 GB on preview).
        Any era, Byron included; a ticked state is an error. Needs the e7
        image (``digests_ext`` in ``version()["ops"]``).
        """
        return self._checked(
            {"op": "digests_ext", "state": int(state_id)}, "ext_ledger_state_sha256"
        )

    def block_txids_detailed(
        self, block_cbor: bytes, *, byron_epoch_slots: int | None = None
    ) -> dict[str, object]:
        """The raw ``block_txids`` answer for a disk-encoded block (e7).

        ``{era, header_hash, txs: [{txid, size, outputs, is_valid?}]}``, the
        transactions in block order. The block is decoded as the ChainDB
        decodes it (``decodeDisk`` of ``CardanoBlock StandardCrypto``,
        HardFork/Combinator/Serialisation/SerialiseDisk.hs:52-58), its body
        walked with ``txSeqBlockBodyL`` as db-analyser walks it. A block that
        does not decode, bytes left after it, or a Byron block raise
        :class:`LedgerOracleError`. Needs the e7 image (``block_txids`` in
        ``version()["ops"]``).
        """
        payload: dict[str, object] = {"op": "block_txids", "block": block_cbor.hex()}
        if byron_epoch_slots is not None:
            payload["byron_epoch_slots"] = byron_epoch_slots
        return self._checked(payload, "txs")

    def block_txids(self, block_cbor: bytes) -> BlockTxIds:
        """Every transaction of a disk-encoded Shelley-based block, as Haskell holds it (e7)."""
        return _block_txids(self.block_txids_detailed(block_cbor))

    def scripts_needed_detailed(self, tx_cbor: bytes, utxo_cbor: bytes) -> dict[str, object]:
        """The raw ``scripts_needed`` answer for a Conway transaction and a UTxO (e7).

        ``tx_cbor`` is a Conway ``Tx``, decoded as ``apply_tx`` decodes one
        (``decodeFullAnnotator`` at Conway's ``eraProtVerLow``); ``utxo_cbor``
        is ``serialize' eraProtVerLow`` of a ``UTxO ConwayEra``, a CBOR map of
        ``TxIn`` to ``TxOut`` (cardano-ledger-core State/UTxO.hs:112-128), the
        bytes ``vibe.tools.conformance.blockdiff._enc_utxo`` writes. Only the
        spent inputs' entries matter. ``{era, scripts_needed: [{purpose, tag,
        index, item, script_hash}], script_hashes}``. Bytes that do not decode
        raise :class:`LedgerOracleError`. Needs the e7 image
        (``scripts_needed`` in ``version()["ops"]``).

        Haskell: ``getScriptsNeeded`` (State/UTxO.hs:275), Conway's
        ``getConwayScriptsNeeded`` (Conway/UTxO.hs:62-105,128).
        """
        return self._checked(
            {"op": "scripts_needed", "tx": tx_cbor.hex(), "utxo": utxo_cbor.hex()},
            "scripts_needed",
        )

    def scripts_needed(self, tx_cbor: bytes, utxo_cbor: bytes) -> ScriptsNeededAnswer:
        """Haskell's ``getScriptsNeeded`` of a Conway transaction's body over a UTxO (e7)."""
        return _scripts_needed(self.scripts_needed_detailed(tx_cbor, utxo_cbor))

    def digests(self, state_id: str) -> LedgerDigests:
        """``LedgerOracle.digests`` of an unticked state (a loaded snapshot)."""
        d = self.digests_detailed(state_id)
        if d.get("ticked"):
            raise LedgerOracleError("digests of a ticked state have no ExtLedgerState hash")

        return _ledger_digests(d)

    def summary(self, state_id: str) -> bytes:
        """``encode (mkInterpreter (hardForkSummary (configLedger cfg) st))`` of an unticked state.

        The hard fork ``Summary`` of a loaded snapshot, in the ``Serialise``
        encoding of ``Interpreter`` (HardFork/History/Qry.hs:558-564), which is
        the bytes a LocalStateQuery ``GetInterpreter`` answer carries
        (HardFork/Combinator/Ledger/Query.hs:577-581). ``hardForkSummary`` of
        the hard fork block is ``reconstructSummaryLedger`` of the ledger
        config and the telescope (HardFork/Combinator/Ledger.hs:326-331).

        These are the node's own answer bytes (ouroboros-consensus 88ae3dbc):
        the node answers ``GetInterpreter`` in ``interpretQueryHardFork`` with
        ``History.mkInterpreter $ hardForkSummary cfg st``
        (HardFork/Combinator/Ledger/Query.hs:540-551, the case at :548-549),
        and ``encodeBlockQueryResult _ _ (QueryHardFork qry)`` ignores both
        version arguments
        (HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:512), so
        the bytes do not depend on the N2C version.
        """
        answer = self._checked({"op": "summary", "state": int(state_id)}, "interpreter_cbor")
        return bytes.fromhex(str(answer["interpreter_cbor"]))

    def drop_state(self, state_id: str) -> None:
        """Free a state held by the oracle."""
        self._checked({"op": "drop_state", "state": int(state_id)}, "ok")

    # -- plutus-ledger-api (m7.5.7) ------------------------------------------

    def plutus_deserialise_script(self, ll: str, pv: int, script: bytes) -> dict[str, object]:
        """``deserialiseScript ll (MajorProtocolVersion pv) script`` (plutus-ledger-api 1.71.0.0).

        ``ll`` is ``"PlutusV1"`` to ``"PlutusV4"``. The answer is ``{ok: true,
        plc_version: [a, b, c]}`` or ``{ok: false, show, pretty}`` of the
        ``ScriptDecodeError`` (Haskell's verdict). An answer with neither is
        the oracle's error object and raises :class:`LedgerOracleError`.
        """
        return self._checked(
            {"op": "plutus.deserialise_script", "ll": ll, "pv": pv, "hex": script.hex()},
            "plc_version",
            "show",
        )

    def plutus_mk_evaluation_context(self, ll: str, params: Sequence[int]) -> dict[str, object]:
        """``V<n>.mkEvaluationContext params``: ``{ok: true, warnings}`` or ``{ok: false, show, pretty}``."""
        return self._checked(
            {"op": "plutus.mk_evaluation_context", "ll": ll, "params": list(params)},
            "warnings",
            "show",
        )

    def plutus_evaluate_script(
        self,
        ll: str,
        pv: int,
        script: bytes,
        args: Sequence[bytes],
        params: Sequence[int],
        *,
        budget: tuple[int, int] | None = None,
        verbose: bool = False,
    ) -> dict[str, object]:
        """``evaluateScriptRestricting`` (``evaluateScriptCounting`` when ``budget`` is None).

        ``args`` are ``Data`` CBOR. The answer is ``{decoded, decode_show, logs,
        ok, budget, show}``. Cost-model parameters that ``mkEvaluationContext``
        rejects are an oracle-level failure and raise :class:`LedgerOracleError`.
        """
        return self._checked(
            {
                "op": "plutus.evaluate_script",
                "ll": ll,
                "pv": pv,
                "hex": script.hex(),
                "args": [a.hex() for a in args],
                "budget": None if budget is None else list(budget),
                "verbose": verbose,
                "params": list(params),
            },
            "decoded",
        )

    def plutus_tx_info_to_data(self, ti_result: bytes) -> dict[str, object]:
        """``serialise (toData txInfo)`` of one ``translations.cbor`` instance's ``tiResult``.

        ``ti_result`` is the instance's sixth field, the ``VersionedTxInfo``
        in its generic ``Serialise`` encoding. The answer is ``{ok: true,
        version, data}`` (``version`` ``"PV1"`` to ``"PV4"``, the
        ``TxInfoPV<n>`` constructor; ``data`` the ``serialiseData`` bytes, hex)
        or ``{ok: false, error}`` (``show`` of the ``DeserialiseFailure``).
        Needs the m7.5.7r image or later.
        """
        return self._checked(
            {"op": "plutus.tx_info_to_data", "tx_info": ti_result.hex()}, "data", "error"
        )

    def plutus_ledger_api_from_data(self, type_name: str, data: bytes) -> dict[str, object]:
        """``fromData @T`` (``fromBuiltinData (BuiltinData d)``) of a ``Data`` CBOR.

        ``type_name`` is ``"V1.ScriptContext"``, ``"V2.ScriptContext"``,
        ``"V3.ScriptContext"``, ``"V1.TxInfo"`` or ``"V2.TxInfo"``. The answer
        is ``{ok: true, parsed: false}`` for ``Nothing`` or ``{ok: true,
        parsed: true, data}`` with ``serialise (toData x)`` of the parsed
        value. Needs the m7.5.7r image or later.
        """
        return self._checked(
            {"op": "plutus.ledger_api_from_data", "type": type_name, "data": data.hex()},
            "parsed",
        )

    def _checked(self, payload: Mapping[str, object], *keys: str) -> dict[str, object]:
        """Send ``payload``; raise unless the answer carries one of ``keys``.

        An answer without them is the oracle's error object: a request it
        could not answer, never a Haskell verdict.
        """
        answer = self.request(payload)
        if not any(k in answer for k in keys) or (keys == ("ok",) and not answer.get("ok")):
            raise LedgerOracleError(f"oracle rejected the request: {answer.get('error_text')}")
        return answer

    def apply_block_detailed(
        self,
        state_id: str,
        block_cbor: bytes,
        mode: Literal["validate", "reapply"] = "validate",
        *,
        digests: bool = False,
        ext_digest: bool = False,
    ) -> dict[str, object]:
        """The raw ``apply_block`` answer (infra/ledger-oracle/README.md, "apply_block").

        ``block_cbor`` is a disk-encoded Cardano block (the bytes an ImmutableDB
        chunk holds, ``[era, block]``). ``validate`` is the LedgerDB forker's
        ``ApplyVal`` (``tickThenApply``), ``reapply`` its ``ReapplyVal``
        (``tickThenReapply``, only for a block already applied to the same
        state: an invalid one is an error object, never a verdict). The
        answer is ``{accepted: true, state, tip_slot, tip_hash, block_no,
        block_slot, block_hash, era, digests}`` or ``{accepted: false, stage,
        err_text, err_path, era_err_text, block_slot, block_no, block_hash}``
        (``stage`` ``decode`` or ``tickThenApply``). Needs the e5 image or later.
        ``ext_digest`` (the e7 image) adds ``ext_ledger_state_sha256`` of the
        new state, the :meth:`digests_ext` hash, without encoding the UTxO;
        it is sent only when set, so other requests are the e5/e6 ones.

        Haskell: ``applyBlock`` of ouroboros-consensus
        Storage/LedgerDB/Forker.hs:424-457, ``tickThenApply``/``tickThenReapply``
        of Ledger/Abstract.hs:244-262.
        """
        payload: dict[str, object] = {
            "op": "apply_block",
            "state": int(state_id),
            "block": block_cbor.hex(),
            "mode": mode,
            "digests": digests,
        }
        if ext_digest:
            payload["ext_digest"] = True
        return self._checked(payload, "accepted")

    def apply_block(
        self,
        state_id: str,
        block_cbor: bytes,
        mode: Literal["validate", "reapply"] = "validate",
    ) -> ApplyBlockResult:
        """``LedgerOracle.apply_block``: the verdict, the new state and its digests."""
        a = self.apply_block_detailed(state_id, block_cbor, mode, digests=True)
        if not a["accepted"]:
            path = a.get("err_path")
            stage = a.get("stage")
            return ApplyBlockResult(
                ok=False,
                state_id=None,
                digests=None,
                err_cbor=None,
                err_text=a.get("err_text"),  # type: ignore[arg-type]
                err_path=tuple(path) if isinstance(path, list) else (str(stage),),
            )
        d = a.get("digests")
        return ApplyBlockResult(
            ok=True,
            state_id=str(a["state"]),
            digests=_ledger_digests(d) if isinstance(d, dict) else None,
            err_cbor=None,
            err_text=None,
            tip_slot=a.get("tip_slot"),  # type: ignore[arg-type]
            tip_hash=_unhex(a.get("tip_hash")),
            block_no=a.get("block_no"),  # type: ignore[arg-type]
        )

    # -- ChainDB sessions (m7.0.11 part b; the e6 image or later) ----------

    def chaindb_open(
        self, config: str, from_db: str | None = None, *, loe: bool = False
    ) -> dict[str, object]:
        """Open a ChainDB session: the node's ``openChainDB`` over a fresh directory.

        ``config`` is the node configuration file (its genesis files define the
        initial ledger); ``from_db`` an existing ChainDB directory whose
        ``immutable/`` and ``volatile/`` are copied in first, so the answer is
        Haskell's initial chain selection over what that ChainDB recorded. Both
        must lie under a directory given in ``mounts``. The answer is
        ``{session, k, tip_slot, tip_hash, tip_block_no, anchor, chain, invalid,
        events}`` (infra/ledger-oracle/README.md, "ChainDB session endpoints").

        ``loe=True`` (the e8 image) opens an LoE session: ``openDBInternal``
        without background threads, a forked ``intAddBlockRunner`` and a
        ``cdbsLoE`` TVar that starts ``LoEDisabled``; the answer adds ``loe:
        true``, and every answer of the session carries ``loe_debug`` (see
        :meth:`chaindb_set_loe`). The flag is sent only when set, so other
        requests are the e6 ones.

        Haskell: ``openChainDB`` (ouroboros-consensus-diffusion
        Ouroboros/Consensus/Node.hs:869-883), ``ChainDB.openDB``
        (Storage/ChainDB/Impl.hs:125-139); with ``loe``, ``openDBInternal``
        (Impl.hs:141-381) as the ChainDB state-machine test opens it
        (test/storage-test/Test/Ouroboros/Storage/ChainDB/StateMachine.hs:444-451).
        """
        payload: dict[str, object] = {"op": "chaindb_open", "config": os.path.abspath(config)}
        if from_db is not None:
            payload["from"] = os.path.abspath(from_db)
        if loe:
            payload["loe"] = True
        return self._checked(payload, "session")

    def chaindb_add_block(self, session: int, block_cbor: bytes) -> dict[str, object]:
        """Give one disk-encoded block to the session's ChainDB and wait for chain selection.

        The answer is ``{given, written, block_slot, block_no, block_hash,
        in_fragment, valid, block_invalid, events}`` plus the state fields of
        :meth:`chaindb_tip`; bytes that do not decode are ``{given: false,
        stage: "decode", err_text}``.

        Haskell: ``addBlockAsync`` then ``blockWrittenToDisk`` and
        ``blockProcessed`` (Storage/ChainDB/API.hs:180-204, 543-591).
        """
        return self._checked(
            {"op": "chaindb_add_block", "session": session, "block": block_cbor.hex()}, "given"
        )

    def chaindb_tip(self, session: int) -> dict[str, object]:
        """The session's tip, current chain fragment and invalid blocks (``getTipPoint``,
        ``getCurrentChain``, ``getIsInvalidBlock`` of every block given).
        """
        return self._checked({"op": "chaindb_tip", "session": session}, "chain", "open")

    def chaindb_reopen(self, session: int) -> dict[str, object]:
        """``closeDB`` then ``openDB`` on the same directory: a restart's initial chain selection."""
        return self._checked({"op": "chaindb_reopen", "session": session}, "chain")

    def chaindb_blocks(self, session: int) -> list[dict[str, object]]:
        """The selected chain from genesis (``streamAll`` of the raw block): ``{slot, hash,
        block_no, cbor}`` each, ``cbor`` the disk encoding as hex.
        """
        a = self._checked({"op": "chaindb_blocks", "session": session}, "blocks")
        return list(a["blocks"])  # type: ignore[arg-type]

    def chaindb_close(self, session: int) -> None:
        """``closeDB``, close the session's registry and remove its directory."""
        self._checked({"op": "chaindb_close", "session": session}, "ok")

    # -- LoE sessions (M7.0.16c; the e8 image) -----------------------------

    def chaindb_set_loe(
        self,
        session: int,
        *,
        enabled: bool,
        anchor: bytes | None = None,
        blocks: Sequence[bytes] = (),
    ) -> dict[str, object]:
        """Write the LoE session's ``cdbsLoE`` TVar; nothing else runs.

        ``enabled=False`` is ``LoEDisabled`` (``"loe": null`` on the wire);
        otherwise ``LoEEnabled`` of the fragment of ``blocks``' headers (disk
        encodings, oldest first), anchored at ``anchor``'s point (a disk
        block) or at genesis. The answer is the state fields of
        :meth:`chaindb_tip` and ``loe_debug``: the ``ChainSelectionLoEDebug``
        events since the last answer, each ``{cur: [anchor hash, head hash],
        loe: null | {anchor, blocks}}`` by header hash (``null`` for genesis).

        Haskell: the q-s-m's ``UpdateLoE`` writes ``varLoEFragment``
        (StateMachine.hs:529-534); ``GetLoEFragment`` (Storage/ChainDB/API.hs:1152).
        """
        loe: object = (
            {
                "anchor": None if anchor is None else anchor.hex(),
                "blocks": [b.hex() for b in blocks],
            }
            if enabled
            else None
        )
        return self._checked(
            {"op": "chaindb_set_loe", "session": session, "loe": loe}, "chain", "open"
        )

    def chaindb_trigger_reprocess(self, session: int) -> dict[str, object]:
        """``triggerChainSelection``, waiting until the runner has reprocessed (an LoE session).

        The answer is ``{events, loe_debug}`` and the state fields of :meth:`chaindb_tip`.

        Haskell: ``triggerChainSelection`` (Storage/ChainDB/API.hs:631-633), the
        ``ChainSelReprocessLoEBlocks`` arm of ``chainSelSync`` (Impl/ChainSel.hs:377-418).
        """
        return self._checked({"op": "chaindb_trigger_reprocess", "session": session}, "chain")

    def chaindb_restart(self, session: int) -> dict[str, object]:
        """``intCopyToImmutableDB``, cancel the runner, ``closeDB``, reopen with the same LoE.

        Unlike :meth:`chaindb_reopen`, the blocks more than ``k`` deep are
        copied to the ImmutableDB first, so the reopened ChainDB's initial
        chain selection starts from a known ImmutableDB tip. The answer is
        ``{events, loe_debug}`` and the state fields of :meth:`chaindb_tip`.

        Haskell: ``copyToImmutableDB`` (Impl/Background.hs:161-230), the peer
        simulator's ``lifecycleStop`` and ``mkChainDb``
        (ouroboros-consensus-diffusion test/consensus-test/Test/Consensus/PeerSimulator/NodeLifecycle.hs:135-185,
        :248-262); ``initialChainSelection``'s k-cap (Impl/ChainSel.hs:199-210).
        """
        return self._checked({"op": "chaindb_restart", "session": session}, "chain")

    def model_traces(self, model: str, seed: int, count: int) -> object:
        """Storage reference-model traces: m7.0.10b adds this endpoint."""
        raise NotImplementedError("ledger oracle: model_traces arrives with m7.0.10b")
