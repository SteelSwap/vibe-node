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

import cbor2
import pytest
from cddl_helpers import cardano_overrides

from vibe.cardano.network import (
    chainsync,
    keepalive,
    local_chainsync,
    local_statequery,
    local_txmonitor,
    local_txsubmission,
    peersharing,
)
from vibe.cardano.network.block import ORIGIN, Point, Tip
from vibe.cardano.network.blockfetch import codec as blockfetch
from vibe.cardano.network.handshake import codec as handshake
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

N2N_VD = handshake.NodeToNodeVersionData(
    network_magic=handshake.PREVIEW_NETWORK_MAGIC,
    initiator_only_diffusion_mode=False,
    peer_sharing=handshake.PeerSharing.ENABLED,
    query=False,
)
N2C_TABLE = handshake.build_n2c_version_table(handshake.PREVIEW_NETWORK_MAGIC)
N2C_VERSION = max(N2C_TABLE)


def _lsq_point() -> local_statequery.Point:
    return local_statequery.Point(slot=123_456_789, block_hash=HASH)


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
    # Handshake N2N (v14+), Main.hs:168-170
    "handshake-n2n/propose-versions": (
        HS_N2N,
        "msgProposeVersions",
        lambda: handshake.encode_propose_versions(
            handshake.build_version_table(handshake.PREVIEW_NETWORK_MAGIC)
        ),
    ),
    "handshake-n2n/accept-version": (
        HS_N2N,
        "msgAcceptVersion",
        lambda: handshake.encode_accept_version(
            handshake.MsgAcceptVersion(handshake.N2N_V14, N2N_VD)
        ),
    ),
    "handshake-n2n/refuse-version-mismatch": (
        HS_N2N,
        "msgRefuse",
        lambda: handshake.encode_refuse(
            handshake.MsgRefuse(
                handshake.RefuseReasonVersionMismatch([handshake.N2N_V14, handshake.N2N_V15])
            )
        ),
    ),
    "handshake-n2n/refuse-decode-error": (
        HS_N2N,
        "msgRefuse",
        lambda: handshake.encode_refuse(
            handshake.MsgRefuse(
                handshake.RefuseReasonHandshakeDecodeError(handshake.N2N_V14, "bad data")
            )
        ),
    ),
    "handshake-n2n/refuse-refused": (
        HS_N2N,
        "msgRefuse",
        lambda: handshake.encode_refuse(
            handshake.MsgRefuse(handshake.RefuseReasonRefused(handshake.N2N_V15, "no"))
        ),
    ),
    "handshake-n2n/query-reply": (HS_N2N, "msgQueryReply", missing("N2N MsgQueryReply")),
    "node-to-node-version-data-v14": (
        "network/node-to-node-version-data-v14",
        "nodeToNodeVersionData",
        lambda: cbor2.dumps(handshake._encode_version_data(N2N_VD)),
    ),
    # Handshake N2C, Main.hs:171-179
    "handshake-n2c/propose-versions": (
        HS_N2C,
        "msgProposeVersions",
        lambda: handshake.encode_n2c_propose_versions(N2C_TABLE),
    ),
    "handshake-n2c/accept-version": (
        HS_N2C,
        "msgAcceptVersion",
        lambda: handshake.encode_n2c_accept_version(N2C_VERSION, N2C_TABLE[N2C_VERSION]),
    ),
    "handshake-n2c/refuse-version-mismatch": (
        HS_N2C,
        "msgRefuse",
        lambda: handshake.encode_refuse(
            handshake.MsgRefuse(handshake.RefuseReasonVersionMismatch(sorted(N2C_TABLE)))
        ),
    ),
    "handshake-n2c/refuse-decode-error": (
        HS_N2C,
        "msgRefuse",
        lambda: handshake.encode_refuse(
            handshake.MsgRefuse(handshake.RefuseReasonHandshakeDecodeError(N2C_VERSION, "bad"))
        ),
    ),
    "handshake-n2c/refuse-refused": (
        HS_N2C,
        "msgRefuse",
        lambda: handshake.encode_refuse(
            handshake.MsgRefuse(handshake.RefuseReasonRefused(N2C_VERSION, "no"))
        ),
    ),
    "handshake-n2c/query-reply": (HS_N2C, "msgQueryReply", missing("N2C MsgQueryReply")),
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
    "tx-submission2/init": (TS, "msgInit", txsubmission.encode_init),
    "tx-submission2/request-tx-ids-blocking": (
        TS,
        "msgRequestTxIds",
        lambda: txsubmission.encode_request_tx_ids(True, 3, 10),
    ),
    "tx-submission2/request-tx-ids-non-blocking": (
        TS,
        "msgRequestTxIds",
        lambda: txsubmission.encode_request_tx_ids(False, 0, 10),
    ),
    "tx-submission2/reply-tx-ids": (
        TS,
        "msgReplyTxIds",
        lambda: txsubmission.encode_reply_tx_ids([(TXID, 512), (HASH, 300)]),
    ),
    "tx-submission2/request-txs": (
        TS,
        "msgRequestTxs",
        lambda: txsubmission.encode_request_txs([TXID]),
    ),
    "tx-submission2/reply-txs": (TS, "msgReplyTxs", lambda: txsubmission.encode_reply_txs([TX])),
    "tx-submission2/done": (TS, "tsMsgDone", txsubmission.encode_done),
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
        lambda: local_txsubmission.encode_submit_tx(6, TX),
    ),
    "local-tx-submission/accept-tx": (LTS, "msgAcceptTx", local_txsubmission.encode_accept_tx),
    "local-tx-submission/reject-tx": (
        LTS,
        "msgRejectTx",
        lambda: local_txsubmission.encode_reject_tx(cbor2.dumps(1)),
    ),
    "local-tx-submission/done": (LTS, "ltMsgDone", local_txsubmission.encode_done),
    # Local tx-monitor, Main.hs:192-193
    "local-tx-monitor/acquire": (LTM, "msgAcquire", local_txmonitor.encode_acquire),
    "local-tx-monitor/acquired": (
        LTM,
        "msgAcquired",
        lambda: local_txmonitor.encode_acquired(123_456_789),
    ),
    "local-tx-monitor/await-acquire": (
        LTM,
        "msgAwaitAcquire",
        local_txmonitor.encode_await_acquire,
    ),
    "local-tx-monitor/release": (LTM, "msgRelease", local_txmonitor.encode_release),
    "local-tx-monitor/next-tx": (LTM, "msgNextTx", local_txmonitor.encode_next_tx),
    "local-tx-monitor/reply-next-tx-nothing": (
        LTM,
        "msgReplyNextTx",
        lambda: local_txmonitor.encode_reply_next_tx(None),
    ),
    "local-tx-monitor/reply-next-tx-just": (
        LTM,
        "msgReplyNextTx",
        lambda: local_txmonitor.encode_reply_next_tx((6, TX)),
    ),
    "local-tx-monitor/has-tx": (LTM, "msgHasTx", lambda: local_txmonitor.encode_has_tx(TXID)),
    "local-tx-monitor/reply-has-tx": (
        LTM,
        "msgReplyHasTx",
        lambda: local_txmonitor.encode_reply_has_tx(True),
    ),
    "local-tx-monitor/get-sizes": (LTM, "msgGetSizes", local_txmonitor.encode_get_sizes),
    "local-tx-monitor/reply-get-sizes": (
        LTM,
        "msgReplyGetSizes",
        lambda: local_txmonitor.encode_reply_get_sizes(3, 90_000, 1_200),
    ),
    "local-tx-monitor/get-measures": (
        LTM,
        "msgGetMeasures",
        missing("LocalTxMonitor MsgGetMeasures"),
    ),
    "local-tx-monitor/reply-get-measures": (
        LTM,
        "msgReplyGetMeasures",
        missing("LocalTxMonitor MsgReplyGetMeasures"),
    ),
    "local-tx-monitor/done": (LTM, "msgDone", local_txmonitor.encode_done),
    # Local state-query, Main.hs:194-195
    "local-state-query/acquire-point": (
        LSQ,
        "msgAcquire",
        lambda: local_statequery.encode_acquire(_lsq_point()),
    ),
    "local-state-query/acquire-origin": (
        LSQ,
        "msgAcquire",
        lambda: local_statequery.encode_acquire(None),
    ),
    "local-state-query/acquire-volatile-tip": (
        LSQ,
        "msgAcquire",
        missing("LocalStateQuery MsgAcquire VolatileTip"),
    ),
    "local-state-query/acquire-immutable-tip": (
        LSQ,
        "msgAcquire",
        missing("LocalStateQuery MsgAcquire ImmutableTip"),
    ),
    "local-state-query/acquired": (LSQ, "msgAcquired", local_statequery.encode_acquired),
    "local-state-query/failure": (
        LSQ,
        "msgFailure",
        lambda: local_statequery.encode_failure(
            local_statequery.AcquireFailureReason.AcquireFailurePointNotOnChain
        ),
    ),
    "local-state-query/query": (
        LSQ,
        "msgQuery",
        lambda: local_statequery.encode_query(
            local_statequery.Query(local_statequery.QueryType.LedgerTip)
        ),
    ),
    "local-state-query/result": (LSQ, "msgResult", lambda: local_statequery.encode_result([1, 2])),
    "local-state-query/release": (LSQ, "msgRelease", local_statequery.encode_release),
    "local-state-query/reacquire-point": (
        LSQ,
        "msgReAcquire",
        lambda: local_statequery.encode_reacquire(_lsq_point()),
    ),
    "local-state-query/reacquire-origin": (
        LSQ,
        "msgReAcquire",
        lambda: local_statequery.encode_reacquire(None),
    ),
    "local-state-query/reacquire-volatile-tip": (
        LSQ,
        "msgReAcquire",
        missing("LocalStateQuery MsgReAcquire VolatileTip"),
    ),
    "local-state-query/reacquire-immutable-tip": (
        LSQ,
        "msgReAcquire",
        missing("LocalStateQuery MsgReAcquire ImmutableTip"),
    ),
    "local-state-query/done": (LSQ, "lsqMsgDone", local_statequery.encode_done),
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
