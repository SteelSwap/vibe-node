"""CDDL encode lane, network: every vibe-encoded N2N and N2C message is valid.

Haskell counterpart: the ``encoding`` group of cardano-diffusion's
``protocols-cddl`` suite (ouroboros-network 2.1.1.0,
cardano-diffusion/protocols/cddl/Main.hs:166-204), which validates each
codec's output with ``cddl <spec> validate -`` (Main.hs:318-345, 405-419).
Here the codec is vibe's, the spec and the tool are Haskell's.

Each case encodes one message with vibe's own encoder and constants. A
message vibe has no encoder for is a case that raises ``MissingEncoder``; it
and every vibe encoding the spec rejects are registered divergences
(tests/conformance/divergences/<system>.toml), never skips.

Values are representative, not exhaustive: Haskell drives its encoders with
QuickCheck; the decode lane (test_decode_network.py) covers the spec's
breadth from the other side.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import cbor2
import pytest
from cddl_helpers import cardano_overrides

from vibe.cardano.binary.decoding import MIN_VERSION
from vibe.cardano.binary.encoder import Encoder, encode_term
from vibe.cardano.network import (
    chainsync,
    keepalive,
    local_chainsync,
    peersharing,
)
from vibe.cardano.network.block import ORIGIN, TIP_GENESIS, Point, Tip, encode_point, read_point
from vibe.cardano.network.blockfetch import codec as blockfetch
from vibe.cardano.network.handshake import api as handshake_api
from vibe.cardano.network.handshake import codec as handshake
from vibe.cardano.network.handshake.node_to_node_version import (
    DiffusionMode,
    NodeToNodeVersionData,
    PerasSupport,
    node_to_node_version_codec,
    node_to_node_version_data_codec,
)
from vibe.cardano.network.handshake.node_to_node_version import (
    NodeToNodeVersion as N2NVersion,
)
from vibe.cardano.network.handshake.node_to_node_versions import node_to_node_versions
from vibe.cardano.network.node_to_client import versions as n2c_versions
from vibe.cardano.network.node_to_client.local_chain_sync import server as lcs_server
from vibe.cardano.network.node_to_client.local_state_query import codec as lsq_codec
from vibe.cardano.network.node_to_client.local_state_query import type as lsq
from vibe.cardano.network.node_to_client.local_tx_monitor import codec as ltm_codec
from vibe.cardano.network.node_to_client.local_tx_monitor import type as ltm
from vibe.cardano.network.node_to_client.local_tx_submission import codec as lts_codec
from vibe.cardano.network.node_to_client.local_tx_submission import type as lts
from vibe.cardano.network.node_to_client.version import (
    NodeToClientVersion,
    node_to_client_version_codec,
    node_to_client_version_data_codec,
)
from vibe.cardano.network.txsubmission import codec as txsubmission
from vibe.tools.oracle.cddl import CddlOracle

pytestmark = pytest.mark.oracle


class MissingEncoder(NotImplementedError):
    """vibe has no encoder for this message."""


def missing(what: str) -> Callable[[], bytes]:
    def f() -> bytes:
        raise MissingEncoder(f"vibe has no encoder for {what}")

    return f


HASH = bytes(range(32))
POINT = Point(slot=123_456_789, hash=HASH)
TIP = Tip(point=POINT, block_number=4_242_424)
TXID = bytes(range(32, 64))
# Opaque payloads: the network specs type headers, blocks, txs and tx ids as `any`.
HEADER = cbor2.dumps([6, cbor2.CBORTag(24, b"\x82\x00\x00")])
BLOCK = cbor2.dumps(cbor2.CBORTag(24, b"\x82\x07\x80"))
TX = b"\x84\xa0\xa0\xf5\xf6"

# The node's N2N table at the preview magic (node_to_node_versions: V14 and V15,
# InitiatorAndResponder, PeerSharingEnabled, query False) and
# nodeToNodeHandshakeCodec (codecHandshake nodeToNodeVersionCodec, the codec
# Main.hs:168-170 validates).
N2N_LOCAL = node_to_node_versions(handshake.PREVIEW_NETWORK_MAGIC, lambda _v, _d: None)
N2N_TABLE = handshake_api.encode_versions(node_to_node_version_data_codec.encode_data, N2N_LOCAL)
N2N_V15 = N2NVersion.NodeToNodeV_15
N2N_VD = N2N_LOCAL.get_versions[N2N_V15].version_data
# A V16 entry as cardano-cli ping offers it (InitiatorOnly, PeerSharingDisabled,
# PerasSupported; cardano-diffusion/ping/Cardano/Network/Ping.hs:1240-1257).
N2N_VD16 = NodeToNodeVersionData(
    network_magic=handshake.PREVIEW_NETWORK_MAGIC,
    diffusion_mode=DiffusionMode.InitiatorOnlyDiffusionMode,
    peer_sharing=handshake.PeerSharing.DISABLED,
    query=True,
    peras_support=PerasSupport.PerasSupported,
)
# The node's N2C table (local_responder_versions, NodeToClientV_23 only) and
# nodeToClientHandshakeCodec (codecHandshake nodeToClientVersionCodec, the
# codec Main.hs:523-527 validates).
N2C_LOCAL = n2c_versions.local_responder_versions(
    handshake.PREVIEW_NETWORK_MAGIC, lambda _v, _b, _d: None
)
N2C_TABLE = handshake_api.encode_versions(node_to_client_version_data_codec.encode_data, N2C_LOCAL)
N2C_VERSION = max(N2C_LOCAL.get_versions)


def _n2c(msg: handshake_api.HandshakeMessage) -> Callable[[], bytes]:
    return lambda: handshake.encode_handshake_message(node_to_client_version_codec, msg)


def _n2n(msg: handshake_api.HandshakeMessage) -> Callable[[], bytes]:
    return lambda: handshake.encode_handshake_message(node_to_node_version_codec, msg)


def _term_bytes(term: object) -> bytes:
    """The bytes of a ``CBOR.Term`` (``encodeTerm``), as Haskell's encoder test writes them."""
    e = Encoder(MIN_VERSION)
    encode_term(e, term)  # type: ignore[arg-type]
    return e.result()


def _raw(b: bytes) -> bytes:
    """An opaque payload: the bytes of one CBOR term (Haskell's ``Any``)."""
    return b


def _no_decoder(_d: object) -> object:
    raise AssertionError("the encode lane never decodes")


def _int(n: int) -> bytes:
    """``Serialise Int`` (the CDDL suite's ``Reject``) and ``Serialise SlotNo``."""
    e = Encoder(MIN_VERSION)
    e.encode_int(n)
    return e.result()


# The N2C codecs as the CDDL suite instantiates them (Codec/CDDL.hs in
# ouroboros-network/protocols/tests-lib): opaque txs, tx ids, queries and results,
# an Int reject, a word64 slot, the Cardano point; the node's LocalTxMonitor and
# LocalStateQuery wrappers at NodeToClientV_23.
LTS_CODEC = lts_codec.codec_local_tx_submission(_raw, _no_decoder, _int, _no_decoder)
# TxSubmission2 as the CDDL suite instantiates it: opaque `any` txids and txs
# (tx-submission2.cddl; cardano-diffusion/protocols/cddl/Main.hs:893-903).
TS_CODEC = txsubmission.codec_tx_submission2(_raw, _no_decoder, _raw, _no_decoder)
TXID_TERM = cbor2.dumps(TXID)
HASH_TERM = cbor2.dumps(HASH)
LTM_CODEC = ltm_codec.cardano_codec_local_tx_monitor(
    NodeToClientVersion.NodeToClientV_23, _raw, _no_decoder, _raw, _no_decoder, _int, _no_decoder
)
LSQ_CODEC = lsq_codec.cardano_codec_local_state_query(
    NodeToClientVersion.NodeToClientV_23,
    encode_point,
    read_point,
    _raw,
    _no_decoder,
    lambda _q, r: r,
    lambda _q, _d: _no_decoder(_d),
)


HS_N2N = "network/handshake-node-to-node-v14"
HS_N2C = "network/handshake-node-to-client"
CS = "network/chain-sync"
BF = "network/block-fetch"
TS = "network/tx-submission2"
KA = "network/keep-alive"
PS = "network/peer-sharing-v14"
LTS = "network/local-tx-submission"
LTM = "network/local-tx-monitor"
LSQ = "network/local-state-query"

#: id -> (spec, message rule, encoder thunk)
CASES: dict[str, tuple[str, str, Callable[[], bytes]]] = {
    # Handshake N2N (v14+), Main.hs:168-170: nodeToNodeHandshakeCodec over the
    # node's V14/V15 table (node_to_node_versions), the messages the node sends.
    "handshake-n2n/propose-versions": (
        HS_N2N,
        "msgProposeVersions",
        _n2n(handshake_api.MsgProposeVersions(N2N_TABLE)),
    ),
    "handshake-n2n/accept-version": (
        HS_N2N,
        "msgAcceptVersion",
        _n2n(handshake_api.MsgAcceptVersion(N2N_V15, N2N_TABLE[N2N_V15])),
    ),
    "handshake-n2n/accept-version-v16": (
        HS_N2N,
        "msgAcceptVersion",
        _n2n(
            handshake_api.MsgAcceptVersion(
                N2NVersion.NodeToNodeV_16,
                node_to_node_version_data_codec.encode_data(N2NVersion.NodeToNodeV_16, N2N_VD16),
            )
        ),
    ),
    "handshake-n2n/refuse-version-mismatch": (
        HS_N2N,
        "msgRefuse",
        _n2n(handshake_api.MsgRefuse(handshake_api.VersionMismatch(tuple(sorted(N2N_TABLE)), ()))),
    ),
    "handshake-n2n/refuse-decode-error": (
        HS_N2N,
        "msgRefuse",
        _n2n(handshake_api.MsgRefuse(handshake_api.HandshakeDecodeError(N2N_V15, "bad data"))),
    ),
    "handshake-n2n/refuse-refused": (
        HS_N2N,
        "msgRefuse",
        _n2n(handshake_api.MsgRefuse(handshake_api.Refused(N2N_V15, "no"))),
    ),
    "handshake-n2n/query-reply": (
        HS_N2N,
        "msgQueryReply",
        _n2n(handshake_api.MsgQueryReply(N2N_TABLE)),
    ),
    # NodeToNodeVersionData V14 to V15 / V16 to Last, Main.hs:200-203
    "node-to-node-version-data-v14": (
        "network/node-to-node-version-data-v14",
        "nodeToNodeVersionData",
        lambda: _term_bytes(node_to_node_version_data_codec.encode_data(N2N_V15, N2N_VD)),
    ),
    "node-to-node-version-data-v16": (
        "network/node-to-node-version-data-v16",
        "nodeToNodeVersionData",
        lambda: _term_bytes(
            node_to_node_version_data_codec.encode_data(N2NVersion.NodeToNodeV_16, N2N_VD16)
        ),
    ),
    # Handshake N2C, Main.hs:171-179
    "handshake-n2c/propose-versions": (
        HS_N2C,
        "msgProposeVersions",
        _n2c(handshake_api.MsgProposeVersions(N2C_TABLE)),
    ),
    "handshake-n2c/accept-version": (
        HS_N2C,
        "msgAcceptVersion",
        _n2c(handshake_api.MsgAcceptVersion(N2C_VERSION, N2C_TABLE[N2C_VERSION])),
    ),
    "handshake-n2c/refuse-version-mismatch": (
        HS_N2C,
        "msgRefuse",
        _n2c(
            handshake_api.MsgRefuse(
                handshake_api.VersionMismatch(tuple(sorted(N2C_LOCAL.get_versions)), ())
            )
        ),
    ),
    "handshake-n2c/refuse-decode-error": (
        HS_N2C,
        "msgRefuse",
        _n2c(handshake_api.MsgRefuse(handshake_api.HandshakeDecodeError(N2C_VERSION, "bad"))),
    ),
    "handshake-n2c/refuse-refused": (
        HS_N2C,
        "msgRefuse",
        _n2c(handshake_api.MsgRefuse(handshake_api.Refused(N2C_VERSION, "no"))),
    ),
    "handshake-n2c/query-reply": (
        HS_N2C,
        "msgQueryReply",
        _n2c(handshake_api.MsgQueryReply(N2C_TABLE)),
    ),
    # Chain-sync (N2N and N2C share chain-sync.cddl), Main.hs:180-181
    "chain-sync/request-next": (CS, "msgRequestNext", chainsync.encode_request_next),
    "chain-sync/await-reply": (CS, "msgAwaitReply", chainsync.encode_await_reply),
    "chain-sync/roll-forward": (
        CS,
        "msgRollForward",
        lambda: chainsync.encode_roll_forward(HEADER, TIP),
    ),
    "chain-sync/roll-backward": (
        CS,
        "msgRollBackward",
        lambda: chainsync.encode_roll_backward(POINT, TIP),
    ),
    "chain-sync/find-intersect": (
        CS,
        "msgFindIntersect",
        lambda: chainsync.encode_find_intersect([POINT, ORIGIN]),
    ),
    "chain-sync/intersect-found": (
        CS,
        "msgIntersectFound",
        lambda: chainsync.encode_intersect_found(POINT, TIP),
    ),
    "chain-sync/intersect-not-found": (
        CS,
        "msgIntersectNotFound",
        lambda: chainsync.encode_intersect_not_found(TIP),
    ),
    "chain-sync/done": (CS, "chainSyncMsgDone", chainsync.encode_done),
    "local-chain-sync/roll-forward": (
        CS,
        "msgRollForward",
        lambda: local_chainsync.encode_n2c_roll_forward(BLOCK, TIP),
    ),
    # Block-fetch, Main.hs:182-183
    "block-fetch/request-range": (
        BF,
        "msgRequestRange",
        lambda: blockfetch.encode_request_range(POINT, POINT),
    ),
    "block-fetch/client-done": (BF, "msgClientDone", blockfetch.encode_client_done),
    "block-fetch/start-batch": (BF, "msgStartBatch", blockfetch.encode_start_batch),
    "block-fetch/no-blocks": (BF, "msgNoBlocks", blockfetch.encode_no_blocks),
    "block-fetch/block": (BF, "msgBlock", lambda: blockfetch.encode_block(BLOCK)),
    "block-fetch/batch-done": (BF, "msgBatchDone", blockfetch.encode_batch_done),
    # Tx-submission2, Main.hs:184-185
    "tx-submission2/init": (TS, "msgInit", lambda: TS_CODEC.encode(txsubmission.MsgInit())),
    "tx-submission2/request-tx-ids-blocking": (
        TS,
        "msgRequestTxIds",
        lambda: TS_CODEC.encode(txsubmission.MsgRequestTxIds(True, 3, 10)),
    ),
    "tx-submission2/request-tx-ids-non-blocking": (
        TS,
        "msgRequestTxIds",
        lambda: TS_CODEC.encode(txsubmission.MsgRequestTxIds(False, 0, 10)),
    ),
    "tx-submission2/reply-tx-ids": (
        TS,
        "msgReplyTxIds",
        lambda: TS_CODEC.encode(txsubmission.MsgReplyTxIds(((TXID_TERM, 512), (HASH_TERM, 300)))),
    ),
    "tx-submission2/request-txs": (
        TS,
        "msgRequestTxs",
        lambda: TS_CODEC.encode(txsubmission.MsgRequestTxs((TXID_TERM,))),
    ),
    "tx-submission2/reply-txs": (
        TS,
        "msgReplyTxs",
        lambda: TS_CODEC.encode(txsubmission.MsgReplyTxs((TX,))),
    ),
    "tx-submission2/done": (TS, "tsMsgDone", lambda: TS_CODEC.encode(txsubmission.MsgDone())),
    # Keep-alive, Main.hs:188-189
    "keep-alive/keep-alive": (KA, "msgKeepAlive", lambda: keepalive.encode_keep_alive(4321)),
    "keep-alive/response": (
        KA,
        "msgKeepAliveResponse",
        lambda: keepalive.encode_keep_alive_response(4321),
    ),
    "keep-alive/done": (KA, "msgDone", keepalive.encode_done),
    # Peer-sharing v14+, Main.hs:197-198
    "peer-sharing/share-request": (
        PS,
        "msgShareRequest",
        lambda: peersharing.encode_share_request(10),
    ),
    "peer-sharing/share-peers": (
        PS,
        "msgSharePeers",
        lambda: peersharing.encode_share_peers(
            [
                peersharing.PeerAddress("192.0.2.1", 3001),
                peersharing.PeerAddress("2001:db8::1", 3002, is_ipv6=True),
            ]
        ),
    ),
    "peer-sharing/done": (PS, "msgDone", peersharing.encode_done),
    # Local tx-submission, Main.hs:190-191
    "local-tx-submission/submit-tx": (
        LTS,
        "msgSubmitTx",
        lambda: LTS_CODEC.encode(lts.MsgSubmitTx(TX)),
    ),
    "local-tx-submission/accept-tx": (
        LTS,
        "msgAcceptTx",
        lambda: LTS_CODEC.encode(lts.MsgAcceptTx()),
    ),
    "local-tx-submission/reject-tx": (
        LTS,
        "msgRejectTx",
        lambda: LTS_CODEC.encode(lts.MsgRejectTx(1)),
    ),
    "local-tx-submission/done": (LTS, "ltMsgDone", lambda: LTS_CODEC.encode(lts.MsgDone())),
    # Local tx-monitor, Main.hs:192-193
    "local-tx-monitor/acquire": (LTM, "msgAcquire", lambda: LTM_CODEC.encode(ltm.MsgAcquire())),
    "local-tx-monitor/acquired": (
        LTM,
        "msgAcquired",
        lambda: LTM_CODEC.encode(ltm.MsgAcquired(123_456_789)),
    ),
    "local-tx-monitor/await-acquire": (
        LTM,
        "msgAwaitAcquire",
        lambda: LTM_CODEC.encode(ltm.MsgAwaitAcquire()),
    ),
    "local-tx-monitor/release": (LTM, "msgRelease", lambda: LTM_CODEC.encode(ltm.MsgRelease())),
    "local-tx-monitor/next-tx": (LTM, "msgNextTx", lambda: LTM_CODEC.encode(ltm.MsgNextTx())),
    "local-tx-monitor/reply-next-tx-nothing": (
        LTM,
        "msgReplyNextTx",
        lambda: LTM_CODEC.encode(ltm.MsgReplyNextTx(None)),
    ),
    "local-tx-monitor/reply-next-tx-just": (
        LTM,
        "msgReplyNextTx",
        lambda: LTM_CODEC.encode(ltm.MsgReplyNextTx(TX)),
    ),
    "local-tx-monitor/has-tx": (
        LTM,
        "msgHasTx",
        lambda: LTM_CODEC.encode(ltm.MsgHasTx(cbor2.dumps(TXID))),
    ),
    "local-tx-monitor/reply-has-tx": (
        LTM,
        "msgReplyHasTx",
        lambda: LTM_CODEC.encode(ltm.MsgReplyHasTx(True)),
    ),
    "local-tx-monitor/get-sizes": (
        LTM,
        "msgGetSizes",
        lambda: LTM_CODEC.encode(ltm.MsgGetSizes()),
    ),
    "local-tx-monitor/reply-get-sizes": (
        LTM,
        "msgReplyGetSizes",
        lambda: LTM_CODEC.encode(
            ltm.MsgReplyGetSizes(ltm.MempoolSizeAndCapacity(90_000, 1_200, 3))
        ),
    ),
    "local-tx-monitor/get-measures": (
        LTM,
        "msgGetMeasures",
        lambda: LTM_CODEC.encode(ltm.MsgGetMeasures()),
    ),
    "local-tx-monitor/reply-get-measures": (
        LTM,
        "msgReplyGetMeasures",
        lambda: LTM_CODEC.encode(
            ltm.MsgReplyGetMeasures(
                ltm.MempoolMeasures(
                    3,
                    {
                        ltm.MeasureName("transaction_bytes"): ltm.SizeAndCapacity(1_200, 90_000),
                        ltm.MeasureName("ex_units_steps"): ltm.SizeAndCapacity(0, 1 << 70),
                    },
                )
            )
        ),
    ),
    "local-tx-monitor/done": (LTM, "msgDone", lambda: LTM_CODEC.encode(ltm.MsgDone())),
    # Local state-query, Main.hs:194-195
    "local-state-query/acquire-point": (
        LSQ,
        "msgAcquire",
        lambda: LSQ_CODEC.encode(lsq.STATE_IDLE, lsq.MsgAcquire(lsq.SpecificPoint(POINT))),
    ),
    "local-state-query/acquire-origin": (
        LSQ,
        "msgAcquire",
        lambda: LSQ_CODEC.encode(lsq.STATE_IDLE, lsq.MsgAcquire(lsq.SpecificPoint(ORIGIN))),
    ),
    "local-state-query/acquire-volatile-tip": (
        LSQ,
        "msgAcquire",
        lambda: LSQ_CODEC.encode(lsq.STATE_IDLE, lsq.MsgAcquire(lsq.VOLATILE_TIP)),
    ),
    "local-state-query/acquire-immutable-tip": (
        LSQ,
        "msgAcquire",
        lambda: LSQ_CODEC.encode(lsq.STATE_IDLE, lsq.MsgAcquire(lsq.IMMUTABLE_TIP)),
    ),
    "local-state-query/acquired": (
        LSQ,
        "msgAcquired",
        lambda: LSQ_CODEC.encode(lsq.STATE_ACQUIRING, lsq.MsgAcquired()),
    ),
    "local-state-query/failure": (
        LSQ,
        "msgFailure",
        lambda: LSQ_CODEC.encode(
            lsq.STATE_ACQUIRING,
            lsq.MsgFailure(lsq.AcquireFailure.AcquireFailurePointNotOnChain),
        ),
    ),
    "local-state-query/query": (
        LSQ,
        "msgQuery",
        lambda: LSQ_CODEC.encode(lsq.STATE_ACQUIRED, lsq.MsgQuery(cbor2.dumps([0, [2, [1]]]))),
    ),
    "local-state-query/result": (
        LSQ,
        "msgResult",
        lambda: LSQ_CODEC.encode(lsq.StateQuerying(b"\x80"), lsq.MsgResult(cbor2.dumps([1, 2]))),
    ),
    "local-state-query/release": (
        LSQ,
        "msgRelease",
        lambda: LSQ_CODEC.encode(lsq.STATE_ACQUIRED, lsq.MsgRelease()),
    ),
    "local-state-query/reacquire-point": (
        LSQ,
        "msgReAcquire",
        lambda: LSQ_CODEC.encode(lsq.STATE_ACQUIRED, lsq.MsgReAcquire(lsq.SpecificPoint(POINT))),
    ),
    "local-state-query/reacquire-origin": (
        LSQ,
        "msgReAcquire",
        lambda: LSQ_CODEC.encode(lsq.STATE_ACQUIRED, lsq.MsgReAcquire(lsq.SpecificPoint(ORIGIN))),
    ),
    "local-state-query/reacquire-volatile-tip": (
        LSQ,
        "msgReAcquire",
        lambda: LSQ_CODEC.encode(lsq.STATE_ACQUIRED, lsq.MsgReAcquire(lsq.VOLATILE_TIP)),
    ),
    "local-state-query/reacquire-immutable-tip": (
        LSQ,
        "msgReAcquire",
        lambda: LSQ_CODEC.encode(lsq.STATE_ACQUIRED, lsq.MsgReAcquire(lsq.IMMUTABLE_TIP)),
    ),
    "local-state-query/done": (
        LSQ,
        "lsqMsgDone",
        lambda: LSQ_CODEC.encode(lsq.STATE_IDLE, lsq.MsgDone()),
    ),
}


@pytest.mark.parametrize(("spec", "rule", "encode"), list(CASES.values()), ids=list(CASES))
def test_vibe_encoding_validates(
    cddl: CddlOracle, spec: str, rule: str, encode: Callable[[], bytes]
) -> None:
    """The vibe-encoded message is valid against its own message rule.

    Checking the message's rule (``msgAcquired``), not the protocol's union,
    also catches a message sent under another message's tag. ``point`` and
    ``tip`` are the Cardano encodings (``cddl_helpers.CARDANO_POINT_TIP``).
    """
    data = encode()
    overrides = cardano_overrides(cddl.spec_text(spec))
    v = cddl.check(spec, data, rule, overrides)
    assert v.valid, f"{data.hex()} is not {rule}: {v.message[:1500]}"


# ---------------------------------------------------------------------------
# The state-directed chain-sync codec (m7.7.7b): cChainSyncCodecSerialised
# ---------------------------------------------------------------------------


def _chain_sync_server_cases() -> dict[str, tuple[str, Callable[[], bytes]]]:
    """Every message of :mod:`vibe.cardano.network.chainsync_codec`, Conway golden header."""
    from pathlib import Path

    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.network import chainsync_protocol as csp
    from vibe.cardano.network.chainsync_codec import codec_chain_sync_serialised
    from vibe.cardano.serialization.cardano_block import decode_serialised_header
    from vibe.core.protocols.agency import PeerRole

    golden = (
        Path(__file__).resolve().parents[3]
        / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
        / "CardanoNodeToNodeVersion2/SerialisedHeader_Conway"
    )
    codec = codec_chain_sync_serialised(PeerRole.Responder)

    def hdr() -> object:
        return decode_serialised_header(VersionedDecoder(golden.read_bytes(), MIN_VERSION))

    return {
        "request-next": ("msgRequestNext", lambda: codec.encode(csp.CsMsgRequestNext())),
        "await-reply": ("msgAwaitReply", lambda: codec.encode(csp.CsMsgAwaitReply())),
        "roll-forward": (
            "msgRollForward",
            lambda: codec.encode(csp.CsMsgRollForward(header=hdr(), tip=TIP)),
        ),
        "roll-backward": (
            "msgRollBackward",
            lambda: codec.encode(csp.CsMsgRollBackward(point=ORIGIN, tip=TIP)),
        ),
        "find-intersect": (
            "msgFindIntersect",
            lambda: codec.encode(csp.CsMsgFindIntersect(points=[POINT, ORIGIN])),
        ),
        "find-intersect-empty": (
            "msgFindIntersect",
            lambda: codec.encode(csp.CsMsgFindIntersect(points=[])),
        ),
        "intersect-found": (
            "msgIntersectFound",
            lambda: codec.encode(csp.CsMsgIntersectFound(point=POINT, tip=TIP)),
        ),
        "intersect-not-found-genesis": (
            "msgIntersectNotFound",
            lambda: codec.encode(
                csp.CsMsgIntersectNotFound(tip=Tip(point=ORIGIN, block_number=0))
            ),
        ),
        "done": ("chainSyncMsgDone", lambda: codec.encode(csp.CsMsgDone())),
    }


_CS_SERVER = _chain_sync_server_cases()


@pytest.mark.parametrize(("rule", "encode"), list(_CS_SERVER.values()), ids=list(_CS_SERVER))
def test_chain_sync_codec_encoding_validates(
    cddl: CddlOracle, rule: str, encode: Callable[[], bytes]
) -> None:
    """chain-sync.cddl accepts each message the m7.7.7b codec writes (Main.hs:166-204)."""
    data = encode()
    v = cddl.check(CS, data, rule, cardano_overrides(cddl.spec_text(CS)))
    assert v.valid, f"{data.hex()} is not {rule}: {v.message[:1500]}"


# ---------------------------------------------------------------------------
# The state-directed block-fetch codec (m7.7.7c): cBlockFetchCodecSerialised
# ---------------------------------------------------------------------------


def _block_fetch_server_cases() -> dict[str, tuple[str, Callable[[], bytes]]]:
    """Every message of :mod:`vibe.cardano.network.blockfetch.server_codec`, Conway golden block."""
    from pathlib import Path

    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.network import blockfetch_protocol as bfp
    from vibe.cardano.network.blockfetch.server_codec import codec_block_fetch_serialised
    from vibe.cardano.serialization.cardano_block import decode_serialised
    from vibe.core.protocols.agency import PeerRole

    golden = (
        Path(__file__).resolve().parents[3]
        / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
        / "CardanoNodeToNodeVersion2/SerialisedBlock_Conway"
    )
    codec = codec_block_fetch_serialised(PeerRole.Responder)

    def raw() -> bytes:
        return decode_serialised(VersionedDecoder(golden.read_bytes(), MIN_VERSION))

    return {
        "request-range": (
            "msgRequestRange",
            lambda: codec.encode(bfp.BfMsgRequestRange(POINT, POINT)),
        ),
        "client-done": ("msgClientDone", lambda: codec.encode(bfp.BfMsgClientDone())),
        "start-batch": ("msgStartBatch", lambda: codec.encode(bfp.BfMsgStartBatch())),
        "no-blocks": ("msgNoBlocks", lambda: codec.encode(bfp.BfMsgNoBlocks())),
        "block": ("msgBlock", lambda: codec.encode(bfp.BfMsgBlock(raw()))),
        "batch-done": ("msgBatchDone", lambda: codec.encode(bfp.BfMsgBatchDone())),
    }


_BF_SERVER = _block_fetch_server_cases()


@pytest.mark.parametrize(("rule", "encode"), list(_BF_SERVER.values()), ids=list(_BF_SERVER))
def test_block_fetch_codec_encoding_validates(
    cddl: CddlOracle, rule: str, encode: Callable[[], bytes]
) -> None:
    """block-fetch.cddl accepts each message the m7.7.7c codec writes (Main.hs:166-204)."""
    data = encode()
    v = cddl.check(BF, data, rule, cardano_overrides(cddl.spec_text(BF)))
    assert v.valid, f"{data.hex()} is not {rule}: {v.message[:1500]}"


# ---------------------------------------------------------------------------
# Local chain-sync server messages (m7.8.14a)
# ---------------------------------------------------------------------------

_N2C_GOLDEN = (
    Path(__file__).resolve().parents[3]
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
)


def _lcs_message(key: int, *fields: bytes) -> bytes:
    """``encodeListLen (1 + n) <> encodeWord key <> fields`` (ChainSync/Codec.hs:106-139); the
    fields are the N2C codec arguments' bytes.
    """
    e = Encoder(MIN_VERSION)
    e.encode_list_len(1 + len(fields))
    e.encode_word(key)
    for f in fields:
        e.encode_pre_encoded(f)
    return e.result()


def _lcs_cases() -> dict[str, tuple[str, Callable[[], bytes]]]:
    args = lcs_server.N2C_CHAIN_SYNC_CODEC_ARGS
    disk = _N2C_GOLDEN / "disk"
    cases: dict[str, tuple[str, Callable[[], bytes]]] = {}
    for era in ("Byron_regular", "Shelley", "Conway"):
        block = (disk / f"Block_{era}").read_bytes()
        cases[f"roll-forward-{era}"] = (
            "msgRollForward",
            lambda block=block: _lcs_message(2, args.encode_header(block), args.encode_tip(TIP)),
        )
    cases["roll-backward-origin"] = (
        "msgRollBackward",
        lambda: _lcs_message(3, args.encode_point(ORIGIN), args.encode_tip(TIP)),
    )
    cases["roll-backward-point"] = (
        "msgRollBackward",
        lambda: _lcs_message(3, args.encode_point(POINT), args.encode_tip(TIP)),
    )
    cases["intersect-found"] = (
        "msgIntersectFound",
        lambda: _lcs_message(5, args.encode_point(POINT), args.encode_tip(TIP)),
    )
    cases["intersect-not-found-genesis"] = (
        "msgIntersectNotFound",
        lambda: _lcs_message(6, args.encode_tip(TIP_GENESIS)),
    )
    cases["await-reply"] = ("msgAwaitReply", lambda: _lcs_message(1))
    return cases


_LCS_CASES = _lcs_cases()


@pytest.mark.parametrize(("rule", "encode"), list(_LCS_CASES.values()), ids=list(_LCS_CASES))
def test_local_chain_sync_server_messages_validate(
    cddl: CddlOracle, rule: str, encode: Callable[[], bytes]
) -> None:
    """Every message the local chain-sync server sends, with the N2C codec arguments
    (``tag 24`` of Haskell's disk ``Block_*`` goldens, the raw-hash point and tip;
    NodeToClient.hs:201-208), is valid against its rule of chain-sync.cddl.
    """
    data = encode()
    overrides = cardano_overrides(cddl.spec_text(CS))
    v = cddl.check(CS, data, rule, overrides)
    assert v.valid, f"{data.hex()} is not {rule}: {v.message[:1500]}"


#: The chain-sync.cddl rule of each server message key (ChainSync/Codec.hs:106-139).
_CS_SERVER_RULES = {
    1: "msgAwaitReply",
    2: "msgRollForward",
    3: "msgRollBackward",
    5: "msgIntersectFound",
    6: "msgIntersectNotFound",
}


async def test_local_chain_sync_session_frames_validate(cddl: CddlOracle) -> None:
    """The 17 frames vibe's whole local chain-sync server writes for the captured 11.2.4
    ``local-chain-sync`` session (m7.8.14b; the differential that checks them against
    Haskell's bytes is ``tests/conformance/network/test_local_chain_sync_session_differential.py``)
    are each valid against their rule of chain-sync.cddl.
    """
    import importlib.util
    import sys

    path = (
        Path(__file__).resolve().parents[1]
        / "network/test_local_chain_sync_session_differential.py"
    )
    spec = importlib.util.spec_from_file_location("lcs_session_differential", path)
    assert spec is not None and spec.loader is not None
    mod = sys.modules.setdefault(spec.name, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(mod)
    frames = await mod.local_chain_sync_frames()
    assert len(frames) == 17
    overrides = cardano_overrides(cddl.spec_text(CS))
    for data in frames:
        rule = _CS_SERVER_RULES[cbor2.loads(data)[0]]
        v = cddl.check(CS, data, rule, overrides)
        assert v.valid, f"{data.hex()} is not {rule}: {v.message[:1500]}"


# ---------------------------------------------------------------------------
# m7.8.10a: the LocalTxSubmission server's own messages
# ---------------------------------------------------------------------------


def _lts_server_frames() -> list[bytes]:
    """Run the m7.8.10a server peer and return every frame it writes.

    The codec is the CDDL suite's instantiation (opaque ``any`` txs, an
    ``Int`` reject; Codec/CDDL.hs in ouroboros-network protocols/tests-lib),
    the server the network library's example (``localTxSubmissionServer p``,
    LocalTxSubmission/Examples.hs:45-59): odd tx bytes accepted, even ones
    rejected with a negative and a positive reason.
    """
    import asyncio

    from vibe.cardano.network.node_to_client.local_tx_submission import server as lts_server
    from vibe.core.protocols.runner import ChannelReader

    def read_term(d: object) -> bytes:
        _, raw = d.with_slice(lambda d_: d_.skip_term())  # type: ignore[attr-defined]
        return bytes(raw)

    codec = lts_codec.codec_local_tx_submission(_raw, read_term, _int, lambda d: d.decode_int())
    reasons = {b"\x02": -5, b"\x04": 1 << 40}

    def p(tx: bytes) -> object:
        return lts.SubmitFail(reasons[tx]) if tx in reasons else lts.SubmitSuccess()

    def server() -> object:
        async def recv(tx: bytes) -> tuple[object, object]:
            return p(tx), server()

        return lts_server.LocalTxSubmissionServer(recv_msg_submit_tx=recv, recv_msg_done=None)

    class End:
        def __init__(self, out: asyncio.Queue, inn: asyncio.Queue) -> None:
            self.out, self.inn, self.sent = out, inn, []

        async def send(self, data: bytes) -> None:
            self.sent.append(data)
            await self.out.put(data)

        async def recv(self) -> bytes | None:
            return await self.inn.get()

    async def main() -> list[bytes]:
        c2s: asyncio.Queue = asyncio.Queue()
        s2c: asyncio.Queue = asyncio.Queue()
        client, srv_end = End(c2s, s2c), End(s2c, c2s)

        async def ready() -> object:
            return server()

        task = asyncio.ensure_future(
            lts_server.local_tx_submission_server_peer(codec, srv_end, ready())  # type: ignore[arg-type]
        )
        reader = ChannelReader(client)
        for tx in (b"\x01", b"\x02", b"\x03", b"\x04"):
            await client.send(codec.encode(lts.MsgSubmitTx(tx)))
            await reader.read(lts.StBusy)
        await client.send(codec.encode(lts.MsgDone()))
        await task
        return srv_end.sent

    return asyncio.run(main())


def test_lts_server_messages_validate(cddl: CddlOracle) -> None:
    """Every message the LocalTxSubmission server writes is ``msgAcceptTx`` or ``msgRejectTx``.

    local-tx-submission.cddl (cardano-diffusion/protocols/cddl/specs):
    ``msgAcceptTx = [1]``, ``msgRejectTx = [2, rejectReason]``.
    """
    frames = _lts_server_frames()
    assert [f[:2].hex() for f in frames] == ["8101", "8202", "8101", "8202"]
    overrides = cardano_overrides(cddl.spec_text(LTS))
    for frame in frames:
        rule = "msgAcceptTx" if frame == b"\x81\x01" else "msgRejectTx"
        v = cddl.check(LTS, frame, rule, overrides)
        assert v.valid, f"{frame.hex()} is not {rule}: {v.message[:1500]}"
