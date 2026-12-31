"""LocalTxSubmission into the node's live mempool on the real ledger state, against a live 11.2.4 node (M7.8.9).

The node opens its mempool as Haskell's ``initNodeKernel`` does: ``openMempool
registry (chainDBLedgerInterface chainDB) (configLedger cfg) ...``
(ouroboros-consensus 88ae3dbc, ouroboros-consensus-diffusion
Ouroboros/Consensus/NodeKernel.hs:499-506), here
``open_node_mempool(registry, chain_db_ledger_interface(CARDANO_MEMPOOL_INSTANCES,
chain_db), pinfo.pinfo_config.ledger)``, the call in ``vibe.cardano.node.run``. The
ChainDB is the node's own (``openChainDB``, Node.hs:850-883) with its LedgerDB
anchored at the state a live 11.2.4 node held when it received the frozen session
(:func:`vibe.tools.conformance.cardano_mempool.open_n2c_submit_chain_db`: the
``1358_db-analyser`` snapshot as the LedgerDB's genesis argument over empty
ImmutableDB, VolatileDB and ``ledger/`` mounts; the fixture has no ImmutableDB
chunks). The mempool ticks it to slot 1359 with the real Conway tick (M7.4.25) and
judges every transaction by the ported Conway rules.

Each of the 12 ``MsgSubmitTx`` frames of ``tests/conformance/vectors/ledger/
n2c_submit.jsonl`` (m7.0.10b) goes through ``aTxSubmissionServer``
(:func:`vibe.cardano.node.inbound_server.run_local_tx_submission_server`;
NodeToClient.hs:455-465; ``localTxSubmissionServer``,
MiniProtocol/LocalTxSubmission/Server.hs:21-36) with the node's codec, in the order
the live node received them, and must get the node's answer byte for byte:

* ``control_valid``: ``MsgAcceptTx`` (``8101``);
* ``control_flip`` and ``control_valid_again``: ``MsgRejectTx`` with the node's
  ``ApplyTxErr`` (``ConwayUtxowFailure`` of a bad witness;
  ``ConwayMempoolFailure`` "All inputs are spent" once ``control_valid`` is in);
* the nine 63-byte-signature frames: no reply, the run ends with a
  ``DecoderFailure`` (the live node closed the connection);

and the mempool after each frame is the node's ``after`` (count, bytes, slot).

The mempool keeps the node's default timeouts but runs on a simulated clock
(:func:`vibe.tools.conformance.cardano_mempool.sim_mempool_clock`): these tests check
the verdicts, not the timeouts, which the wall clock of a loaded machine trips (VNODE-814).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from vibe.cardano.mempool.internal_state import chain_db_ledger_interface
from vibe.cardano.mempool.node_ledger import (
    CARDANO_MEMPOOL_INSTANCES,
    node_codec_local_tx_submission,
    open_node_mempool,
)
from vibe.cardano.node.inbound_server import run_local_tx_submission_server
from vibe.core.protocols.limits import DecoderFailure
from vibe.core.resource_registry import with_registry
from vibe.core.stm import atomically
from vibe.tools.conformance import cardano_mempool as cm

ROWS = cm.n2c_submit_rows()


class _End:
    def __init__(self, out: asyncio.Queue[bytes], inp: asyncio.Queue[bytes]) -> None:
        self._out, self._in = out, inp

    async def send(self, data: bytes) -> None:
        await self._out.put(data)

    async def recv(self) -> bytes:
        return await self._in.get()


async def _submit(mp: Any, frame: bytes, codec: Any) -> tuple[bytes | None, BaseException | None]:
    """One run of the server on a fresh channel pair: the reply (if any) and how the run ended."""
    c2s: asyncio.Queue[bytes] = asyncio.Queue()
    s2c: asyncio.Queue[bytes] = asyncio.Queue()
    await c2s.put(frame)
    task = asyncio.ensure_future(run_local_tx_submission_server(_End(s2c, c2s), mp, codec=codec))
    getter = asyncio.ensure_future(s2c.get())
    done, _ = await asyncio.wait({task, getter}, timeout=30, return_when=asyncio.FIRST_COMPLETED)
    reply = getter.result() if getter in done else None
    if reply is None and not s2c.empty():
        reply = s2c.get_nowait()
    getter.cancel()
    if task in done:
        err = task.exception()
    else:  # replied, and waits for the client's next message
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        err = None
    return reply, err


def _mempool_state(mp: Any) -> dict[str, Any]:
    snap = atomically(mp.get_snapshot)
    size = snap.snapshot_mempool_size
    return {
        "mempool_txs": size.ms_num_txs,
        "mempool_bytes": size.ms_num_bytes.un_byte_size32,
        "mempool_slot": snap.snapshot_slot_no,
    }


def _run_session(codec: Any) -> list[tuple[dict[str, Any], bytes | None, Any, dict[str, Any]]]:
    with with_registry() as reg:
        chain_db, pinfo = cm.open_n2c_submit_chain_db(reg)
        # The node's call (run.py, NodeKernel.hs:499-506).
        mp = open_node_mempool(
            reg,
            chain_db_ledger_interface(CARDANO_MEMPOOL_INSTANCES, chain_db),
            pinfo.pinfo_config.ledger,
            clock=cm.sim_mempool_clock(),
        )
        before = _mempool_state(mp)
        assert before == {
            k: ROWS[0]["node"]["before"][k]
            for k in ("mempool_txs", "mempool_bytes", "mempool_slot")
        }

        async def main() -> list[tuple[dict[str, Any], bytes | None, Any, dict[str, Any]]]:
            out = []
            for row in ROWS:
                reply, err = await _submit(mp, bytes.fromhex(row["sent_hex"]), codec)
                out.append((row, reply, err, _mempool_state(mp)))
            return out

        return asyncio.run(main())


@pytest.mark.parametrize(
    "codec",
    [None, node_codec_local_tx_submission()],
    ids=["run-default-codec", "node-codec-v19"],
)
def test_frozen_session_through_the_live_node_mempool(codec: Any) -> None:
    """Every frame in order: the live 11.2.4 node's reply bytes, its closes and its mempool after each."""
    assert len(ROWS) == 12
    results = _run_session(codec)
    bad = []
    for row, reply, err, after in results:
        node = row["node"]
        want_after = {
            k: node["after"][k] for k in ("mempool_txs", "mempool_bytes", "mempool_slot")
        }
        if node["answer_hex"] is None:
            ok = reply is None and isinstance(err, DecoderFailure)
        else:
            ok = reply is not None and reply.hex() == node["answer_hex"] and err is None
        if not ok or after != want_after:
            bad.append((row["label"], reply.hex() if reply else None, repr(err), after))
    assert not bad, bad
    outcomes = [
        ("accept" if r == b"\x81\x01" else "reject" if r else "close") for _, r, _, _ in results
    ]
    assert outcomes.count("accept") == 1 and outcomes.count("reject") == 2
    assert outcomes.count("close") == 9


def test_n2n_inbound_reader_and_writer_reach_the_live_mempool() -> None:
    """N2N tx-submission's writer adds into the same mempool, and its reader serves the validated tx.

    The node's inbound side (``vibe.cardano.node.miniprotocol_bundle``) takes
    ``getMempoolWriter getMempool`` and ``mapTxSubmissionMempoolReader txForgetValidated
    $ getMempoolReader getMempool`` (ouroboros-consensus-diffusion
    Network/NodeToNode.hs:345, 373-374; NodeKernel.hs:600-624) with the block's
    instances. Over the live ChainDB's mempool: ``control_valid`` from a remote peer is
    accepted under its ``GenTxId``, ``control_flip`` is rejected with the ledger's
    error, and the reader's snapshot serves the accepted tx unwrapped (a ``GenTx``,
    re-encoding to the bytes the peer sent) with its wire size.
    """
    from vibe.cardano.network.node_to_client._cbor_codec import run_decoder
    from vibe.cardano.network.txsubmission.mempool import map_tx_submission_mempool_reader
    from vibe.cardano.node.kernel_api import get_mempool_reader, get_mempool_writer
    from vibe.cardano.serialization.gentx import decode_gentx, encode_gentx

    by_label = {r["label"]: r for r in ROWS}

    def gentx(label: str) -> Any:
        # MsgSubmitTx is [0, GenTx]: the GenTx is the frame after its two head bytes.
        frame = bytes.fromhex(by_label[label]["sent_hex"])
        assert frame[:2] == b"\x82\x00"
        tx, _ = run_decoder(decode_gentx, frame[2:])
        return tx

    inst = CARDANO_MEMPOOL_INSTANCES
    valid, flip = gentx("control_valid"), gentx("control_flip")
    with with_registry() as reg:
        chain_db, pinfo = cm.open_n2c_submit_chain_db(reg)
        mp = open_node_mempool(
            reg,
            chain_db_ledger_interface(inst, chain_db),
            pinfo.pinfo_config.ledger,
            clock=cm.sim_mempool_clock(),
        )
        writer = get_mempool_writer(mp, inst, reg)
        reader = map_tx_submission_mempool_reader(
            inst.tx_forget_validated, get_mempool_reader(mp, inst, reg)
        )

        async def main() -> tuple[Any, Any, Any]:
            added = await writer.mempool_add_txs([valid, flip])
            snap = await reader.mempool_get_snapshot()
            return added, snap, reader.mempool_zero_idx

        (accepted, rejected), snap, zero = asyncio.run(main())
        assert accepted == [inst.tx_id(valid)]
        assert [tid for tid, _ in rejected] == [inst.tx_id(flip)]
        ids = snap.mempool_tx_ids_after(zero)
        # txWireSize: the 201-byte tx (wireSizeTxF), plus tag 24 and its byte-string
        # header (wrapCBORinCBOROverhead, Shelley/Ledger/Mempool.hs:531-543, 893),
        # plus the HFC envelope (HardFork/Combinator/Mempool.hs:314-326).
        assert [(tid, size) for tid, _idx, size in ids] == [(inst.tx_id(valid), 207)]
        assert inst.tx_wire_size(valid) == 207
        served = snap.mempool_lookup_tx(ids[0][1])
        assert encode_gentx(served) == encode_gentx(valid)
        assert snap.mempool_has_tx(inst.tx_id(valid))
