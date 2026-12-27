"""Replay Haskell's own tx-submission outbound side (m7.7.11a).

The vectors (``tests/conformance/vectors/network/txsubmission-outbound/``)
hold, for scripted request sequences, every answer ouroboros-network
2.1.1.0's ``txSubmissionOutbound`` (Outbound.hs:85-255) gave over
``Mempool.Simple`` in io-sim, as the ``txsubmission-outbound-traces``
exporter computed them (:mod:`vibe.tools.oracle.txsubmission_outbound_traces`,
infra/ledger-oracle/README.md "Tx-submission outbound traces"): the
announced ``(txid, size)`` pairs, ``MsgDone``, the txs sent, or the
``TxSubmissionProtocolError`` with its ``show`` and ``displayException``.
This test runs :mod:`vibe.cardano.network.txsubmission.outbound` over
:mod:`vibe.cardano.network.txsubmission.simple_mempool` on the same scripts
and compares every answer, including whether a blocking request waited for
the mempool change a forked thread made. It skips when the vectors are
absent.

The ``then`` mutations of a ``MsgRequestTxIds`` are Haskell's forked thread
(``threadDelay 1``, then one transaction): here they are applied once the
request has run on the event loop until it either answered or started
waiting, in one ``atomically`` (``Terminate`` is set before it commits and
``wake_retrying`` follows, since vibe's control message is not a ``TVar``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.network.chainsync_client import ControlMessage
from vibe.cardano.network.txsubmission import outbound as ob
from vibe.cardano.network.txsubmission import simple_mempool as sm
from vibe.core.resource_registry import with_registry
from vibe.core.stm import atomically, wake_retrying

REPO = Path(__file__).resolve().parents[3]
VECTORS = REPO / "tests/conformance/vectors/network/txsubmission-outbound"
CASES = VECTORS / "cases.jsonl"
META = VECTORS / "meta.json"

pytestmark = pytest.mark.skipif(
    not (CASES.exists() and META.exists()),
    reason=(
        "txsubmission-outbound vectors absent (python -m vibe.tools.oracle.txsubmission_outbound_traces)"
    ),
)


def _load() -> list[dict[str, Any]]:
    if not CASES.exists():
        return []
    return [json.loads(x) for x in CASES.read_text().splitlines() if x.strip()]


VECTORS_ALL = _load()

# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------


def _tx_id(tx: tuple[int, int]) -> int:
    return tx[0]


def _tx_size(tx: tuple[int, int]) -> int:
    return tx[1]


def _apply(ms: sm.MempoolSeq, m: dict[str, Any]) -> sm.MempoolSeq:
    """The exporter's ``applyMut`` on the mempool's ``MempoolSeq`` (Main.hs)."""
    op = m["op"]
    if op == "add":
        txs = [(t, s) for t, s in m["txs"]]
        new = tuple(sm.WithIndex(ms.next_idx + i, tx) for i, tx in enumerate(txs))
        return sm.MempoolSeq(
            ms.mempool_set | {t for t, _ in txs}, (*ms.mempool_seq, *new), ms.next_idx + len(txs)
        )
    if op == "remove":
        gone = set(m["txids"])
        return sm.MempoolSeq(
            ms.mempool_set - gone,
            tuple(w for w in ms.mempool_seq if w.get_tx[0] not in gone),
            ms.next_idx,
        )
    assert op == "readd", op
    moving = set(m["txids"])
    moved = [w for w in ms.mempool_seq if w.get_tx[0] in moving]
    kept = tuple(w for w in ms.mempool_seq if w.get_tx[0] not in moving)
    moved2 = tuple(sm.WithIndex(ms.next_idx + i, w.get_tx) for i, w in enumerate(moved))
    return sm.MempoolSeq(ms.mempool_set, (*kept, *moved2), ms.next_idx + len(moved))


def _mutate(
    mempool: sm.Mempool, control: list[ControlMessage], muts: list[dict[str, Any]]
) -> None:
    """All of ``muts`` in one transaction (``Terminate`` first: it is not a ``TVar``)."""
    if any(m["op"] == "terminate" for m in muts):
        control[0] = ControlMessage.TERMINATE
    pool = [m for m in muts if m["op"] != "terminate"]

    def stm(tx: Any) -> None:
        ms = tx.read(mempool.var)
        for m in pool:
            ms = _apply(ms, m)
        tx.write(mempool.var, ms)

    if pool:
        atomically(stm)
    wake_retrying()


def _err(err: ob.TxSubmissionProtocolError) -> dict[str, Any]:
    return {"error": type(err).__name__, "display": str(err)}


async def _try(aw: Any) -> Any:
    try:
        return await aw
    except ob.TxSubmissionProtocolError as err:
        return err


async def replay(
    case: dict[str, Any], errors: list[ob.TxSubmissionProtocolError] | None = None
) -> list[dict[str, Any]]:
    """Run one case on the port; the outputs in the exporter's form (``show`` left out).

    The error that ends the case, if any, is appended to ``errors``.
    """
    with with_registry() as reg:
        mempool = sm.new(_tx_id, [(t, s) for t, s in case["mempool"]])
        control = [ControlMessage.CONTINUE]
        client = ob.tx_submission_outbound(
            lambda _ev: None,
            case["max_unacked"],
            sm.get_reader(_tx_id, _tx_size, mempool),
            (),
            lambda: control[0],
            registry=reg,
        )
        outs: list[dict[str, Any]] = []
        for step in case["steps"]:
            op = step["op"]
            if op == "ids":
                task = asyncio.ensure_future(
                    _try(
                        client.recv_msg_request_tx_ids(step["blocking"], step["ack"], step["req"])
                    )
                )
                await asyncio.sleep(0)  # runs until it answers or waits in its registry thread
                waited = not task.done()
                if step.get("then"):
                    _mutate(mempool, control, step["then"])
                r = await asyncio.wait_for(task, 20)
                if isinstance(r, ob.TxSubmissionProtocolError):
                    outs.append(_err(r))
                    if errors is not None:
                        errors.append(r)
                    break
                if r is None:
                    outs.append({"done": True, "waited": waited})
                    break
                outs.append({"ids": [list(p) for p in r], "waited": waited})
            elif op == "txs":
                r = await _try(client.recv_msg_request_txs(step["txids"]))
                if isinstance(r, ob.TxSubmissionProtocolError):
                    outs.append(_err(r))
                    if errors is not None:
                        errors.append(r)
                    break
                outs.append({"txs": [list(t) for t in r]})
            else:
                _mutate(mempool, control, [step])
                outs.append({"ok": True})
        return outs


_TOO_MANY = re.compile(
    r"^ProtocolErrorRequestedTooManyTxids \(NumTxIdsToReq (\d+)\) (\d+) \(NumTxIdsToAck (\d+)\)$"
)
_DUP = re.compile(r"^ProtocolErrorDuplicateTxIds (-?\d+|\(-\d+\))$")


def _haskell(outs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in o.items() if k != "show"} for o in outs]


@pytest.mark.parametrize(
    "vector", VECTORS_ALL, ids=[v["case"]["name"] for v in VECTORS_ALL] or None
)
def test_matches_haskell(vector: dict[str, Any]) -> None:
    """Every answer of the port equals Haskell's, step by step."""
    got = asyncio.run(replay(vector["case"]))
    assert got == _haskell(vector["haskell"]["outputs"])


@pytest.mark.parametrize(
    "vector",
    [v for v in VECTORS_ALL if "error" in v["haskell"]["outputs"][-1]],
    ids=lambda v: v["case"]["name"],
)
def test_error_arguments_match_haskell_show(vector: dict[str, Any]) -> None:
    """The error's arguments are the ones Haskell's ``show`` prints (Outbound.hs:49, 53)."""
    last = vector["haskell"]["outputs"][-1]
    errors: list[ob.TxSubmissionProtocolError] = []
    asyncio.run(replay(vector["case"], errors))
    assert len(errors) == 1
    err = errors[0]
    if (m := _TOO_MANY.match(last["show"])) is not None:
        assert (err.req_no, err.unacked_no, err.max_unacked) == tuple(map(int, m.groups()))
    elif (m := _DUP.match(last["show"])) is not None:
        assert err.txid == int(m.group(1).strip("()"))
    else:
        assert last["show"] == last["error"]  # a nullary constructor


# ---------------------------------------------------------------------------
# Provenance and coverage
# ---------------------------------------------------------------------------


def test_vector_file_matches_meta() -> None:
    meta = json.loads(META.read_text())
    assert meta["files"] == {CASES.name: hashlib.sha256(CASES.read_bytes()).hexdigest()}
    gen = meta["generation"]
    assert len(VECTORS_ALL) == gen["hand_cases"] + gen["random_count"]


def test_vendored_haskell_sources_match() -> None:
    """The vendored Haskell sources are the ones the image compiled (the Dockerfile checks the tarball)."""
    meta = json.loads(META.read_text())
    for rel, sha in meta["haskell"]["sources"].items():
        repo, rest = rel.split("/", 1)
        data = (REPO / "vendor" / repo / rest).read_bytes()
        assert hashlib.sha256(data).hexdigest() == sha, rel


def test_inputs_are_the_generator_s() -> None:
    """Each frozen input is what the generator gives: the vectors are reproducible."""
    gen = pytest.importorskip("vibe.tools.oracle.txsubmission_outbound_traces")
    cases = gen.all_cases()
    assert [v["case"] for v in VECTORS_ALL] == json.loads(json.dumps(cases))


def test_coverage() -> None:
    """Each of the seven errors, ``MsgDone``, a woken wait and an omitted removed tx occur at least 10 times."""
    gen = pytest.importorskip("vibe.tools.oracle.txsubmission_outbound_traces")
    cov = gen.coverage(VECTORS_ALL)
    assert cov == json.loads(META.read_text())["coverage"]
    wanted = [
        "ProtocolErrorAckedTooManyTxids",
        "ProtocolErrorRequestedNothing",
        "ProtocolErrorRequestedTooManyTxids",
        "ProtocolErrorRequestBlocking",
        "ProtocolErrorRequestNonBlocking",
        "ProtocolErrorRequestedUnavailableTx",
        "ProtocolErrorDuplicateTxIds",
        "ids-waited",
        "txs-omitted-removed",
    ]
    for k in wanted:
        assert cov.get(k, 0) >= 10, (k, cov)
    assert cov.get("done", 0) + cov.get("done-waited", 0) >= 10, cov
    assert cov.get("done-waited", 0) >= 1, cov
