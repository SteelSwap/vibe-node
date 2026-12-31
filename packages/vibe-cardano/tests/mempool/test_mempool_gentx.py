"""The node's mempool and N2N TxSubmission over the hard-fork ``GenTx`` (m7.8.7d), against Haskell.

m7.8.7d makes ``vibe.cardano.serialization.gentx.GenTx``/``GenTxId`` the
element types of the node's mempool (``CardanoTxSubmissionInstances``:
``txId`` = ``gentx_id``, ``txWireSize``), of N2N TxSubmission2
(``cardano_codec_tx_submission2``) and of LocalTxMonitor. Haskell evidence,
strongest first (ouroboros-consensus 88ae3dbc under ``vendor/``):

1. The ``GenTx_*``/``GenTxId_*`` goldens of ``CardanoNodeToNodeVersion2``
   (written by Haskell's ``encodeNodeToNode``): for every Shelley-based era the
   ``txId`` of the decoded ``GenTx`` is the ``GenTxId`` golden
   (``exampleGenTxId = txId tx``, ``unstable-shelley-testlib/Test/Consensus/
   Shelley/Examples.hs:105, :241``), and for all eight ``txWireSize`` is the
   golden's length (``HardFork/Combinator/Mempool.hs:314-326`` over
   ``Shelley/Ledger/Mempool.hs:531-549`` and ``Byron/Ledger/Mempool.hs:150-157``).
   Byron's ``GenTxId`` golden is not the ``txId`` of its ``GenTx`` golden in
   Haskell either: ``exampleGenTx = ByronTx CC.exampleTxId (annotateTxAux
   CC.exampleTxAux)`` (``unstable-byron-testlib/Test/Consensus/Byron/
   Examples.hs:262-266``) pairs the tx with cardano-ledger's arbitrary
   ``exampleHashTx``. The 11.2.4 ledger oracle's ``gentx`` decode
   (``decodeNodeToNode``, ``toRawTxIdHash . txId``) gives :data:`BYRON_TXID`.
2. The m7.0.10b devnet run (``tests/conformance/vectors/ledger/n2c_submit.jsonl``):
   the 3 submissions 11.2.4 decoded have ``gentx_txid``; the 9 with a 63-byte
   signature did not decode.
3. A ``GenTx`` that does not decode is a codec failure of the mini-protocol:
   ``runPeerWithLimits`` throws ``DecoderFailure`` (ouroboros-network f4bf3dd0,
   ``framework/lib/Ouroboros/Network/Driver/Limits.hs:139-141``) and the mux
   takes the connection down (``network-mux/src/Network/Mux.hs:607-621``). The
   undecodable cases: the 9 short-signature submissions and every frozen
   differential case Haskell's GenTx codec refused (``gentx_decodes`` false;
   ``tests/conformance/differential/tx``), 14 mutation kinds and the corpus's
   short signatures. Conway's ``GenTx`` decoder is the same ``FromCBOR``
   instance over N2N and N2C (``Shelley/Node/Serialisation.hs:222-226, 385-389``);
   :func:`test_live_oracle_n2n_gentx_agrees` asks the oracle's N2N kind.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.core_types import TxId
from vibe.cardano.mempool import node_ledger as nl
from vibe.cardano.network.node_to_client._cbor_codec import run_decoder
from vibe.cardano.network.txsubmission import codec as ts
from vibe.cardano.network.txsubmission import inbound_v1 as v1
from vibe.cardano.network.txsubmission.cardano_codec import (
    cardano_codec_tx_submission2,
    decode_node_to_node_gentx,
)
from vibe.cardano.network.txsubmission.mempool import map_tx_submission_mempool_reader
from vibe.cardano.node.kernel_api import get_mempool_reader, get_mempool_writer
from vibe.cardano.serialization.gentx import (
    GenTx,
    GenTxId,
    decode_gentxid,
    encode_gentx,
    encode_gentxid,
    gentx_id,
)
from vibe.cardano.testing.fakes.mempool_ledger import open_stand_in_mempool
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import DecoderFailure
from vibe.core.resource_registry import ResourceRegistry, with_registry

pytestmark = [pytest.mark.conformance, pytest.mark.golden]

INST = nl.CardanoTxSubmissionInstances()
_ROOT = Path(__file__).resolve().parents[4]
_GOLDEN = (
    _ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "CardanoNodeToNodeVersion2"
)
_N2C_SUBMIT = _ROOT / "tests/conformance/vectors/ledger/n2c_submit.jsonl"
ERAS = ["Byron", "Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway", "Dijkstra"]
SHELLEY_BASED = ERAS[1:]

#: ``toRawTxIdHash . txId`` of ``decodeNodeToNode`` of ``GenTx_Byron``: the 11.2.4
#: ledger oracle (``vibe-node/ledger-oracle:11.2.4-e4``, sha256:0d75268a...),
#: ``byronIdTx = hashDecoded . aTaTx`` (Byron/Ledger/Mempool.hs:272-282).
BYRON_TXID = "376293e16cf87c377dce58ea6efd256276f86454fc13d390f673db789dcd7104"
#: ``vibe-node/ledger-oracle:11.2.4-e4`` (infra/ledger-oracle/README.md, "Pinned image").
PINNED_E4 = "sha256:0d75268a21b0d6b1be8c1976c1e2716e454c3d78e5931f2dcd16845bba9ab30f"


def _golden(name: str) -> bytes:
    path = _GOLDEN / name
    if not path.exists():  # pragma: no cover - the submodule is checked out in CI
        pytest.skip(f"golden {name} absent (vendor/ouroboros-consensus not checked out)")
    return path.read_bytes()


def _gentx(era: str) -> GenTx:
    value, rest = run_decoder(decode_node_to_node_gentx, _golden(f"GenTx_{era}"))
    assert rest == b""
    return value


def _n2c_rows() -> list[dict[str, Any]]:
    return [json.loads(x) for x in _N2C_SUBMIT.read_text().splitlines() if x.strip()]


def _frame(row: dict[str, Any]) -> bytes:
    """The ``GenTx`` of the row's ``MsgSubmitTx`` ``[0, genTx]``: ``[6, #6.24(tx)]``."""
    sent = bytes.fromhex(row["sent_hex"])
    assert sent[:2] == b"\x82\x00"
    return sent[2:]


# --------------------------------------------------------------------------
# 1. txId and txWireSize against the goldens
# --------------------------------------------------------------------------


@pytest.mark.parametrize("era", SHELLEY_BASED)
def test_tx_id_of_each_golden_gentx_is_its_golden_gentxid(era: str) -> None:
    """``txId`` (HardFork/Combinator/Mempool.hs:567-573; Shelley/Ledger/Mempool.hs:255-256)."""
    golden_id, rest = run_decoder(decode_gentxid, _golden(f"GenTxId_{era}"))
    assert rest == b""
    tx_id = INST.tx_id(_gentx(era))
    assert tx_id == golden_id and tx_id.era_index == golden_id.era_index
    assert encode_gentxid(tx_id) == _golden(f"GenTxId_{era}")


def test_byron_tx_id_is_haskells_and_not_the_example_id() -> None:
    """Byron: ``byronIdTx`` of the decoded payload, as the 11.2.4 oracle answers (module docstring)."""
    tx_id = INST.tx_id(_gentx("Byron"))
    golden_id, _ = run_decoder(decode_gentxid, _golden("GenTxId_Byron"))
    assert bytes(tx_id.tx_id).hex() == BYRON_TXID
    assert (tx_id.era_index, tx_id.byron_tag) == (0, 0)  # ByronTx gives ByronTxId
    assert golden_id.byron_tag == 0 and tx_id != golden_id  # the example id is arbitrary
    assert encode_gentxid(tx_id)[:4] == _golden("GenTxId_Byron")[:4]


@pytest.mark.parametrize("era", ERAS)
def test_tx_wire_size_of_each_golden_is_its_length(era: str) -> None:
    """``txWireSize``: the HFC's two bytes plus CBOR-in-CBOR of ``wireSizeTxF``, or Byron's payload plus two."""
    tx = _gentx(era)
    assert INST.tx_wire_size(tx) == len(_golden(f"GenTx_{era}"))
    assert encode_gentx(tx) == _golden(f"GenTx_{era}")


def test_wrap_cbor_in_cbor_overhead_matches_haskell_at_each_head_size() -> None:
    """``wrapCBORinCBOROverhead`` (Shelley/Ledger/Mempool.hs:531-544): 2 + head + size."""
    from vibe.cardano.consensus.shelley.mempool import wrap_cbor_in_cbor_overhead

    expected = {0: 3, 0x17: 26, 0x18: 28, 0xFF: 259, 0x100: 261, 0xFFFF: 65540, 0x10000: 65543}
    for size, total in expected.items():
        assert wrap_cbor_in_cbor_overhead(size) == total


def test_tx_wire_size_is_of_the_reencoding_not_the_received_bytes() -> None:
    """``wireSizeTxF`` serialises the tx again (cardano-ledger Core.hs:677-690): a three-item
    Conway tx comes back with its is-valid flag (``toCBORForMempoolSubmission``,
    Alonzo/Tx.hs:540-564), one byte more than was received.
    """
    row = next(r for r in _n2c_rows() if r["label"] == "control_valid")
    four = bytes.fromhex(row["cbor"])
    # [body, wits, true, null]: the devnet controls end in the is-valid flag and no aux data.
    assert four[0] == 0x84 and four[-2:] == b"\xf5\xf6"
    three = b"\x83" + four[1:-2] + b"\xf6"  # [body, wits, null]
    frame3 = b"\x82\x06\xd8\x18" + _bytes_head(len(three)) + three
    tx3 = run_decoder(decode_node_to_node_gentx, frame3)[0]
    tx4 = run_decoder(decode_node_to_node_gentx, _frame(row))[0]
    assert INST.tx_id(tx3) == INST.tx_id(tx4)  # the body keeps its bytes
    assert INST.tx_wire_size(tx3) == INST.tx_wire_size(tx4) == len(_frame(row))
    assert INST.tx_wire_size(tx3) == len(frame3) + 1
    assert encode_gentx(tx3) == _frame(row)  # what Haskell writes back


def _bytes_head(n: int) -> bytes:
    if n < 24:
        return bytes([0x40 + n])
    if n < 0x100:
        return bytes([0x58, n])
    return b"\x59" + n.to_bytes(2, "big")


def test_gentxid_equality_ignores_the_era_and_orders_by_hash() -> None:
    """``Eq``/``Ord (OneEraGenTxId xs)`` (AcrossEras.hs:449-463): the raw hash only."""
    h = TxId(bytes(31) + b"\x01")
    assert GenTxId(6, h) == GenTxId(1, h) == GenTxId(0, h, 0)
    assert len({GenTxId(6, h), GenTxId(7, h), GenTxId(0, h, 3)}) == 1
    lo, hi = GenTxId(7, TxId(bytes(32))), GenTxId(1, TxId(b"\x01" + bytes(31)))
    assert sorted([hi, lo]) == [lo, hi]
    with pytest.raises(ValueError):
        GenTxId(0, h)  # a Byron id carries its constructor
    with pytest.raises(ValueError):
        GenTxId(6, h, 0)
    with pytest.raises(ValueError):
        GenTxId(0, h, 4)


# --------------------------------------------------------------------------
# 2. The m7.0.10b devnet submissions
# --------------------------------------------------------------------------


def test_devnet_submissions_ids_are_11_2_4_s() -> None:
    """Where 11.2.4 decoded the ``GenTx`` (3 of 12) its ``gentx_txid`` is vibe's ``txId``; the
    other 9 (a 63-byte signature) do not decode in vibe either.
    """
    decoded = refused = 0
    for row in _n2c_rows():
        frame = _frame(row)
        if row["oracle"]["gentx_decodes"]:
            tx, rest = run_decoder(decode_node_to_node_gentx, frame)
            assert rest == b""
            assert bytes(INST.tx_id(tx).tx_id).hex() == row["oracle"]["gentx_txid"] == row["txid"]
            assert INST.tx_wire_size(tx) == len(frame), row["label"]
            decoded += 1
        else:
            with pytest.raises(CodecError):
                run_decoder(decode_node_to_node_gentx, frame)
            refused += 1
    assert (decoded, refused) == (3, 9)


# --------------------------------------------------------------------------
# 3. Undecodable GenTx over a full V1 inbound session: a codec failure
# --------------------------------------------------------------------------


def _undecodable_frames() -> list[tuple[str, bytes]]:
    """The 9 short-signature submissions and every frozen differential case Haskell's GenTx codec refused."""
    from vibe.tools.conformance import txdiff

    out = [(r["label"], _frame(r)) for r in _n2c_rows() if not r["oracle"]["gentx_decodes"]]
    for r in txdiff.FrozenVerdicts().rows:
        if not r["gentx_decodes"]:
            out.append((f"{r['kind']}#{r['n']}", txdiff.gentx(bytes.fromhex(r["cbor"]))))
    corpus = txdiff.CorpusVerdicts()
    for c in corpus.cases:
        if corpus.verdict(c).stage is txdiff.Stage.UNDECODABLE:
            out.append((f"{c.kind}#{c.n}", txdiff.gentx(c.cbor)))
    return out


def _decodable_frames() -> list[tuple[str, bytes]]:
    return [(r["label"], _frame(r)) for r in _n2c_rows() if r["oracle"]["gentx_decodes"]]


class _End:
    def __init__(self, out: asyncio.Queue[bytes], inp: asyncio.Queue[bytes]) -> None:
        self._out, self._in = out, inp

    async def send(self, data: bytes) -> None:
        await self._out.put(data)

    async def recv(self) -> bytes:
        return await self._in.get()


async def _session(
    frame: bytes, reg: ResourceRegistry, mp: Any
) -> tuple[BaseException | None, list[Any]]:
    """One V1 inbound session over the node's codec, reader and writer, with a peer that
    announces one tx and answers the request with ``frame`` (its ``GenTx`` bytes,
    written as they are: ``[3, [_ frame]]``, Codec.hs:350-354). The inbound's
    exit is returned, and its traces.
    """
    codec = cardano_codec_tx_submission2()
    a: asyncio.Queue[bytes] = asyncio.Queue()
    b: asyncio.Queue[bytes] = asyncio.Queue()
    try:
        txid = gentx_id(run_decoder(decode_node_to_node_gentx, frame)[0])
    except CodecError:  # the peer announces some id; the inbound requests it either way
        txid = GenTxId(frame[1], TxId(hashlib.blake2b(frame, digest_size=32).digest()))

    async def outbound() -> None:
        peer = _End(a, b)
        await peer.send(codec.encode(ts.MsgInit()))
        sent = False
        while True:
            msg = codec.decode(await peer.recv())
            if isinstance(msg, ts.MsgRequestTxIds):
                if not sent:
                    await peer.send(codec.encode(ts.MsgReplyTxIds(((txid, len(frame)),))))
                    sent = True
                elif msg.blocking:
                    await peer.send(codec.encode(ts.MsgDone()))
                    return
                else:
                    await peer.send(codec.encode(ts.MsgReplyTxIds(())))
            else:
                assert msg.txids == (txid,)
                await peer.send(b"\x82\x03\x9f" + frame + b"\xff")

    reader = map_tx_submission_mempool_reader(
        INST.tx_forget_validated, get_mempool_reader(mp, INST, reg)
    )
    writer = get_mempool_writer(mp, INST, reg)
    traces: list[Any] = []
    out = asyncio.ensure_future(outbound())
    err: BaseException | None = None
    try:
        await asyncio.wait_for(
            v1.run_tx_submission_inbound(
                _End(b, a), codec, reader, writer, init_delay=None, tracer=traces.append
            ),
            20,
        )
    except Exception as e:  # noqa: BLE001 - the inbound's exit is what is checked
        err = e
    finally:
        out.cancel()
        await asyncio.gather(out, return_exceptions=True)
    return err, traces


def test_undecodable_gentx_ends_the_session_with_a_codec_failure() -> None:
    """Every undecodable case: ``DecoderFailure`` out of the inbound (the connection closes),
    nothing reaches the mempool. Haskell: ``runPeerWithLimits`` throws ``DecoderFailure``.
    """
    frames = _undecodable_frames()

    async def main(reg: ResourceRegistry, mp: Any) -> list[tuple[str, BaseException | None]]:
        return [(label, (await _session(f, reg, mp))[0]) for label, f in frames]

    with with_registry() as reg:
        mp, _ = open_stand_in_mempool(reg)
        results = asyncio.run(main(reg, mp))
        assert atomically_snapshot_empty(mp)
    bad = [(label, e) for label, e in results if not isinstance(e, DecoderFailure)]
    assert bad == []
    labels = [label for label, _ in results]
    assert sum(not label.startswith(("control", "frozen")) for label in labels) == 168 + 7
    assert sum(label.startswith(("control", "frozen")) for label in labels) == 9


def test_decodable_gentx_is_rejected_without_a_disconnect() -> None:
    """The controls and the Byron golden decode; a refusing ledger rejects them; the session
    ends at ``MsgDone`` (Inbound/V1.hs:314-329 only traces a rejection).
    """
    frames = [*_decodable_frames(), ("GenTx_Byron", _golden("GenTx_Byron"))]

    async def main(reg: ResourceRegistry, mp: Any) -> list[tuple[BaseException | None, list[Any]]]:
        return [await _session(f, reg, mp) for _, f in frames]

    with with_registry() as reg:
        mp, _ = open_stand_in_mempool(reg)
        results = asyncio.run(main(reg, mp))
        assert atomically_snapshot_empty(mp)
    for err, traces in results:
        assert err is None
        collected = [
            i for t in traces if isinstance(t, v1.TraceTxSubmissionCollected) for i in t.txids
        ]
        assert len(collected) == 1
        added = [
            i for t in traces if isinstance(t, v1.TraceTxInboundAddedToMempool) for i in t.txids
        ]
        assert added == []


def atomically_snapshot_empty(mp: Any) -> bool:
    from vibe.core.stm import atomically

    return atomically(mp.get_snapshot).snapshot_txs == []


def _feed(ch: Any, data: bytes) -> None:
    """Queue bytes on the channel's ingress as the demuxer does, one SDU."""
    ch.ingress.queue(data, ch.ingress.length + 8 + len(data))


@pytest.mark.parametrize("label", ["control_short", "control_valid"])
def test_through_the_responder_bundle_a_short_signature_closes_the_connection(label: str) -> None:
    """The node's responder bundle (``launch_responder_bundle``): a short-signature ``GenTx``
    fails the connection (the mux's ``Failed``, Mux.hs:607-621); a decodable one does not.
    """
    from vibe.cardano.network.keepalive import KEEP_ALIVE_PROTOCOL_ID
    from vibe.cardano.network.txsubmission.codec import TX_SUBMISSION_N2N_ID
    from vibe.cardano.node.miniprotocol_bundle import launch_responder_bundle
    from vibe.core.multiplexer import MiniProtocolChannel

    row = next(r for r in _n2c_rows() if r["label"] == label)
    frame = _frame(row)
    txid = GenTxId(6, TxId(bytes.fromhex(row["txid"])))
    codec = cardano_codec_tx_submission2()

    async def main(mp: Any) -> bool:
        ch = MiniProtocolChannel(protocol_id=TX_SUBMISSION_N2N_ID, is_initiator=False)
        # The peer's side, queued up front: MsgInit, the blocking reply, the tx.
        _feed(ch, codec.encode(ts.MsgInit()))
        _feed(ch, codec.encode(ts.MsgReplyTxIds(((txid, len(frame)),))))
        _feed(ch, b"\x82\x03\x9f" + frame + b"\xff")
        failed = asyncio.Event()
        stop = asyncio.Event()
        keep_alive = MiniProtocolChannel(protocol_id=KEEP_ALIVE_PROTOCOL_ID, is_initiator=False)
        tasks = await launch_responder_bundle(
            {TX_SUBMISSION_N2N_ID: ch, KEEP_ALIVE_PROTOCOL_ID: keep_alive},
            None,
            mp,
            stop,
            peer_info="t",
            failed=failed,
            tx_submission_init_delay=None,
        )
        try:
            await asyncio.wait_for(failed.wait(), 2)
        except TimeoutError:
            pass
        finally:
            stop.set()
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return failed.is_set()

    with with_registry() as reg:
        mp, _ = open_stand_in_mempool(reg)
        failed = asyncio.run(main(mp))
    assert failed is (not row["oracle"]["gentx_decodes"])


# --------------------------------------------------------------------------
# The live oracle (skips without the pinned e4 image)
# --------------------------------------------------------------------------


@pytest.mark.oracle
def test_live_oracle_n2n_gentx_agrees() -> None:
    """The 11.2.4 oracle's ``gentx`` kind (``decodeNodeToNode`` of the Cardano ``GenTx``) on
    every frame here: it decodes exactly the ones vibe decodes, with vibe's ids.
    """
    from vibe.tools.oracle.ledger import (
        DEFAULT_IMAGE,
        SubprocessLedgerOracle,
        image_available,
        image_id,
    )

    if not image_available(DEFAULT_IMAGE) or image_id(DEFAULT_IMAGE) != PINNED_E4:
        pytest.skip(f"the e4 ledger oracle image is not {DEFAULT_IMAGE}")
    goldens = [(f"GenTx_{e}", _golden(f"GenTx_{e}")) for e in ERAS]
    frames = [*goldens, *_decodable_frames(), *_undecodable_frames()]
    with SubprocessLedgerOracle() as oracle:
        for label, frame in frames:
            a = oracle.decode_detailed("gentx", frame)
            try:
                tx = run_decoder(decode_node_to_node_gentx, frame)[0]
            except CodecError:
                assert not a.ok, label
                continue
            assert a.ok, label
            assert a.hash == bytes(INST.tx_id(tx).tx_id), label
            assert a.era_index == tx.era_index, label
