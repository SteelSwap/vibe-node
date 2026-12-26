"""The e7 ledger-oracle ops against frozen Haskell evidence (m7.0.11c).

``block_txids`` (VNODE-534 for M7.1.12, reused by M7.1.15 VNODE-561) and
``digests_ext`` / ``apply_block``'s ``ext_digest`` (the per-block
``ExtLedgerState`` digest that does not encode the UTxO) are first in the e7
source; the e7 image is not built yet. Needs Docker and a pinned image whose
``version()`` lists the op, so ``oracle``: never in CI. Until e7 is built and
pinned the tests skip (``--require-oracles`` turns that into a failure).

Every expectation was frozen before e7 existed, from Haskell's own output:

* the m7.4.25 transaction chain (``vectors/block/devnet-conway-tx-chain``,
  forged by a live cardano-node 11.2.4 producer from transactions
  ``cardano-cli`` built): ``chain.json`` records each transaction's block,
  index, ``IsValid`` flag (the producer block's invalid-transaction list) and
  id. The id is the generator's blake2b-256 of the body bytes as the
  producer's block carries them (infra/devnet/scripts/tx_block_chain.py
  ``block_txs``; ``txIdTx``'s definition, cardano-ledger-core
  Cardano/Ledger/Core.hs:671-675), not a ``cardano-cli`` answer.
  ``block_txids`` of each block in the chain's ImmutableDB must list exactly
  those, in order, with the header hash the ImmutableDB's secondary index
  records;
* the e5 replay freeze of that chain (``vectors/block/tx-chain-replay``):
  ``apply_block`` with ``ext_digest`` from the slot-95 snapshot must give, after
  every block, the ``ext_ledger_state_sha256`` e5's ``digests`` froze, and
  ``digests_ext`` of each db-analyser snapshot must be SHA-256 of that
  snapshot's ``state`` file (the V2 LedgerDB's own writer,
  Storage/LedgerDB/Snapshots.hs:401-414; V2/InMemory.hs:218).
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path

import pytest

from vibe.tools.conformance.blockdiff import read_immutable
from vibe.tools.oracle import ledger

pytestmark = pytest.mark.oracle

ROOT = Path(__file__).resolve().parents[4]
TX_CHAIN = ROOT / "tests/conformance/vectors/block/devnet-conway-tx-chain"
TX_REPLAY = ROOT / "tests/conformance/vectors/block/tx-chain-replay"
CONFIG = TX_CHAIN / "env/configuration.yaml"
CONWAY = 6


def _oracle_with(op: str) -> ledger.SubprocessLedgerOracle:
    """A pinned oracle whose ``version()`` lists ``op``; skip otherwise (needs e7)."""
    if not ledger.image_available(ledger.DEFAULT_IMAGE):
        pytest.skip(f"{ledger.DEFAULT_IMAGE} is not built (infra/ledger-oracle/README.md)")
    try:
        o = ledger.SubprocessLedgerOracle(mounts=[str(TX_CHAIN)])
    except ledger.LedgerOracleError as e:
        pytest.skip(str(e))
    if op not in o.version().get("ops", []):  # type: ignore[operator]
        o.close()
        pytest.skip(f"{ledger.DEFAULT_IMAGE} has no {op} op (needs e7, not built yet)")
    return o


def test_block_txids_are_the_producers_txids() -> None:
    chain = json.loads((TX_CHAIN / "chain.json").read_text())
    want: dict[int, list[tuple[str, bool]]] = defaultdict(list)
    for t in sorted(chain["transactions"], key=lambda t: (t["block_no"], t["index"])):
        want[t["block_no"]].append((t["txid"], t["is_valid"]))
    blocks = read_immutable(TX_CHAIN / "immutable")
    by_slot = {b["slot"]: b["block_no"] for b in chain["blocks"]}
    with _oracle_with("block_txids") as o:
        answers = [o.block_txids(b.raw) for b in blocks]
    seen = 0
    for b, got in zip(blocks, answers, strict=True):
        assert got.era == CONWAY
        assert got.header_hash == b.hash
        block_no = by_slot.get(b.slot)
        expect = want.get(block_no, []) if block_no is not None else []
        assert [(t.txid.hex(), t.is_valid) for t in got.txs] == expect, b.slot
        assert all(t.size > 0 and t.outputs >= 0 for t in got.txs)
        seen += len(got.txs)
    assert seen == len(chain["transactions"]) == 16


def test_block_txids_refuses_trailing_bytes() -> None:
    blk = read_immutable(TX_CHAIN / "immutable")[1]
    with _oracle_with("block_txids") as o:
        with pytest.raises(ledger.LedgerOracleError, match="leftover"):
            o.block_txids(blk.raw + b"\x00")


def test_ext_digest_after_every_block_is_e5s() -> None:
    rows = [json.loads(line) for line in (TX_REPLAY / "replay.jsonl").read_text().splitlines()]
    blocks = [b for b in read_immutable(TX_CHAIN / "immutable") if b.slot > 95]
    blocks = blocks[: len(rows)]
    with _oracle_with("digests_ext") as o:
        sid = o.load_snapshot(str(TX_CHAIN / "snapshot/95_db-analyser"), str(CONFIG))
        for b, row in zip(blocks, rows, strict=True):
            a = o.apply_block_detailed(sid, b.raw, ext_digest=True)
            assert a["accepted"] is True, a
            assert (a["tip_slot"], a["tip_hash"]) == (row["slot"], row["hash"])
            assert a["ext_ledger_state_sha256"] == row["ext_ledger_state_sha256"], row["slot"]
            o.drop_state(sid)
            sid = str(a["state"])
            ext = o.digests_ext(sid)
            assert ext["ext_ledger_state_sha256"] == row["ext_ledger_state_sha256"]


@pytest.mark.parametrize("snapshot", ["95_db-analyser", "746_db-analyser", "1462_db-analyser"])
def test_digests_ext_is_the_state_files_hash(snapshot: str) -> None:
    path = TX_CHAIN / "snapshot" / snapshot
    with _oracle_with("digests_ext") as o:
        sid = o.load_snapshot(str(path), str(CONFIG))
        ext = o.digests_ext(sid)
        full = o.digests_detailed(sid)
    assert (
        ext["ext_ledger_state_sha256"] == hashlib.sha256((path / "state").read_bytes()).hexdigest()
    )
    assert ext["ext_ledger_state_sha256"] == full["ext_ledger_state_sha256"]
    assert ext["praos_state_cbor"] == full["praos_state_cbor"]
    assert (ext["tip_slot"], ext["era"]) == (int(snapshot.split("_")[0]), "conway")
