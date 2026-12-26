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

``scripts_needed`` (VNODE-713, for M7.4.7) is a direct comparison instead:
vibe's ``get_conway_scripts_needed`` and Haskell's ``getScriptsNeeded``
(``getConwayScriptsNeeded``, cardano-ledger Conway/UTxO.hs:62-105) are asked
the same question, a transaction and the UTxO of its spent inputs, and must
give the same list (purpose tag, index, script hash, in order) and the same
``getScriptsHashesNeeded`` set. The questions are a hand-built Conway
transaction that reaches every purpose and every index rule (below), and the
16 transactions of the frozen tx chain over the UTxO they spend (the slot-95
snapshot's table and the outputs of the chain's own transactions). The vibe
half runs before the oracle is asked, so a local run without e7 still
exercises it before it skips.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.tools.conformance.blockdiff import LibraryExtLedgerSink, _enc_utxo, read_immutable
from vibe.tools.oracle import ledger
from vibe.tools.oracle.conway_block_vectors import block_txs

pytestmark = pytest.mark.oracle

ROOT = Path(__file__).resolve().parents[4]
TX_CHAIN = ROOT / "tests/conformance/vectors/block/devnet-conway-tx-chain"
TX_REPLAY = ROOT / "tests/conformance/vectors/block/tx-chain-replay"
CONFIG = TX_CHAIN / "env/configuration.yaml"
CONWAY = 6
#: Conway's ``eraProtVerLow``: the version the node's ``GenTx`` codec and the
#: oracle's ``scripts_needed`` decode a transaction and a UTxO at.
CONWAY_PV_LOW = 9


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


# ---------------------------------------------------------------------------
# scripts_needed: vibe's get_conway_scripts_needed against Haskell's
# getScriptsNeeded on the same transaction and UTxO (VNODE-713, M7.4.7)
# ---------------------------------------------------------------------------


def _h(byte: int, size: int = 28) -> bytes:
    return bytes([byte]) * size


def _account(network: int, script: bool, cred: bytes) -> bytes:
    """A reward account's bytes: header ``0xE0`` (key) or ``0xF0`` (script) with the network."""
    return bytes([(0xF0 if script else 0xE0) | network]) + cred


def _script(h: bytes) -> list[Any]:
    return [1, h]


def _key(h: bytes) -> list[Any]:
    return [0, h]


_ANCHOR = ["https://example.com/a", _h(0xAA, 32)]
_GOV_ACTION_ID = (_h(0x99, 32), 0)
_TX_A, _TX_B = _h(0x22, 32), _h(0x11, 32)


def _hand_built() -> tuple[bytes, list[tuple[bytes, int, bytes]], dict[bytes, bytes]]:
    """A Conway transaction that reaches every purpose and every index rule.

    Returns the transaction's CBOR, the UTxO of its spent inputs as ``(txid, ix,
    address)`` with 5 ada each, and, for every script hash the transaction needs, the
    CBOR of the item Haskell's ``AsIxItem`` must carry (each hash is needed once). Each
    field's index rule (cardano-ledger, Alonzo/UTxO.hs:364-411 and Conway/UTxO.hs:62-105):

    * spending: four inputs written out of ``Ord TxIn`` order (``TxId``, then the
      index); the script-locked ones are the 1st and 3rd in ``Set`` order, so a
      key-locked input (2nd) takes an index, as does one missing from the UTxO (4th);
    * withdrawing: two testnet script accounts written in reverse, a testnet key
      account whose bytes sort first, and a mainnet script account. ``Ord
      AccountAddress`` is the network, then the credential, ``ScriptHashObj`` first
      (cardano-ledger-core Address.hs:183-191, Credential.hs:98-101): the script
      accounts take indices 0, 1 and 3, which the accounts' byte order would not give;
    * certifying: the ``OSet`` in wire order; a script unregistration, a registration
      with a deposit, a vote delegation, a DRep registration and a committee hot-key
      authorisation need their script, a registration without a deposit and a
      key-credential certificate do not (``getScriptWitnessConwayTxCert``,
      Conway/TxCert.hs:808-830);
    * minting: two policies written in reverse (``Set PolicyID`` order);
    * voting: every kind of voter written out of ``Ord Voter`` order (constructor order,
      then the credential, Conway/Governance/Procedures.hs:351-355); only committee and
      DRep script voters need a script;
    * proposing: an info action, a treasury withdrawal and a parameter change with a
      guardrails script, and a parameter change without one.
    """
    a_script, b_base = _h(0x41), _h(0x43)
    inputs = [[_TX_A, 0], [_TX_B, 1], [_TX_B, 0], [_TX_A, 3]]
    certs = [
        [8, _script(_h(0x31)), 2_000_000],
        [0, _key(_h(0x32))],
        [7, _script(_h(0x33)), 2_000_000],
        [0, _script(_h(0x3A))],
        [9, _script(_h(0x34)), [2]],
        [16, _script(_h(0x35)), 500_000_000, None],
        [14, _script(_h(0x36)), _key(_h(0x37))],
        [8, _key(_h(0x38)), 2_000_000],
    ]
    withdrawals = [
        _account(0, True, _h(0x52)),
        _account(0, False, _h(0x01)),
        _account(0, True, _h(0x51)),
        _account(1, True, _h(0x50)),
    ]
    voters = [(4, _h(0x70)), (3, _h(0x73)), (2, _h(0x72)), (1, _h(0x71)), (0, _h(0x74))]
    voters.append((1, _h(0x6F)))
    deposit, ret = 100_000_000_000, _account(0, False, _h(0x80))
    proposals = [
        [deposit, ret, [6], _ANCHOR],
        [deposit, ret, [2, {_account(0, False, _h(0x81)): 1}, _h(0x82)], _ANCHOR],
        [deposit, ret, [0, None, {0: 44}, _h(0x83)], _ANCHOR],
        [deposit, ret, [0, None, {1: 155381}, None], _ANCHOR],
    ]
    body = {
        0: cbor2.CBORTag(258, inputs),
        1: [[bytes([0x60]) + _h(0x01), 2_000_000]],
        2: 200_000,
        4: certs,
        5: {w: 0 for w in withdrawals},
        9: {_h(0x62): {b"b": -1}, _h(0x61): {b"a": 5}},
        19: {v: {_GOV_ACTION_ID: [1, None]} for v in voters},
        20: proposals,
    }
    tx = cbor2.dumps([body, {}, True, None])
    utxo = [
        (_TX_A, 0, bytes([0x70]) + a_script),  # enterprise, script payment
        (_TX_B, 1, bytes([0x60]) + _h(0x42)),  # enterprise, key payment
        (_TX_B, 0, bytes([0x10]) + b_base + _h(0x44)),  # base, script payment
    ]
    items = {
        a_script: cbor2.dumps([_TX_A, 0]),
        b_base: cbor2.dumps([_TX_B, 0]),
        **{c[1][1]: cbor2.dumps(c) for c in certs if c[1][0] == 1 and c[0] != 0},
        **{w[1:]: cbor2.dumps(w) for w in withdrawals if w[0] & 0xF0 == 0xF0},
        _h(0x61): cbor2.dumps(_h(0x61)),
        _h(0x62): cbor2.dumps(_h(0x62)),
        **{v[1]: cbor2.dumps(list(v)) for v in voters if v[0] in (1, 3)},
        _h(0x82): cbor2.dumps(proposals[1]),
        _h(0x83): cbor2.dumps(proposals[2]),
    }
    return tx, utxo, items


def _vibe_scripts_needed(tx_cbor: bytes, utxo: Any) -> tuple[list[tuple[int, int, bytes]], Any]:
    """The ``get_conway_scripts_needed`` (vibe's) of the decoded transaction's body over ``utxo``:
    ``(tag, index, script hash)`` in order, and ``get_scripts_hashes_needed`` of it.
    """
    from vibe.cardano.binary.decoding import Version, decode_full_decoder
    from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx
    from vibe.cardano.ledger.eras.conway.utxo import (
        get_conway_scripts_needed,
        get_scripts_hashes_needed,
    )

    tx = decode_full_decoder(Version(CONWAY_PV_LOW), "Tx", decode_conway_tx, tx_cbor)
    needed = get_conway_scripts_needed(utxo, tx.body.raw)
    rows = [(*p.as_ix(), bytes(h)) for p, h in needed]
    return rows, frozenset(bytes(h) for h in get_scripts_hashes_needed(needed))


def _haskell_rows(a: ledger.ScriptsNeededAnswer) -> list[tuple[int, int, bytes]]:
    return [(*n.as_ix(), n.script_hash) for n in a.needed]


def test_scripts_needed_of_a_hand_built_transaction_is_haskells() -> None:
    from vibe.cardano.core_types import TxId, TxIn
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.core.tx_out import mk_tx_out

    tx, entries, items = _hand_built()
    utxo = UTxO({TxIn(TxId(t), i): mk_tx_out(addr, 5_000_000) for t, i, addr in entries})
    want, want_hashes = _vibe_scripts_needed(tx, utxo)
    # The question reaches every purpose (tags 0 to 5).
    assert sorted({tag for tag, _, _ in want}) == [0, 1, 2, 3, 4, 5]
    utxo_cbor = _enc_utxo(list(utxo.un_utxo.items()), CONWAY_PV_LOW)
    with _oracle_with("scripts_needed") as o:
        got = o.scripts_needed(tx, utxo_cbor)
    assert _haskell_rows(got) == want
    assert got.script_hashes == want_hashes
    assert {n.script_hash: n.item for n in got.needed} == items
    assert [n.purpose for n in got.needed if n.tag == 3] == ["withdrawing"] * 3


def test_scripts_needed_refuses_bytes_that_do_not_decode() -> None:
    tx, _, _ = _hand_built()
    with _oracle_with("scripts_needed") as o:
        with pytest.raises(ledger.LedgerOracleError, match="tx: "):
            o.scripts_needed(tx + b"\x00", b"\xa0")
        with pytest.raises(ledger.LedgerOracleError, match="utxo: "):
            o.scripts_needed(tx, b"\xa1")


def test_scripts_needed_of_the_tx_chain_is_haskells() -> None:
    """The 16 producer-forged transactions of ``devnet-conway-tx-chain``, each over the UTxO
    of its spent inputs: the slot-95 snapshot's table (every block before the first
    transaction) and the outputs and collateral returns of the chain's transactions
    (``txouts``, cardano-ledger-core State/UTxO.hs:146-158; the collateral return at
    ``TxIn txId (length outputs)``, Babbage/Rules/Utxo.hs:464-500). Every spent input is
    found there. The chain's script uses are spends (native, PlutusV1, V2, V3, one through
    a reference script) and a native-script mint and burn.
    """
    from vibe.cardano.binary.decoding import Version, decode_full_decoder
    from vibe.cardano.core_types import TxIn
    from vibe.cardano.ledger.core.state.utxo import UTxO, txouts
    from vibe.cardano.ledger.core.tx_out import tx_out_from_wire
    from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx

    known = dict(
        LibraryExtLedgerSink(CONFIG).load_state(TX_CHAIN / "snapshot/95_db-analyser").utxo
    )
    txs = []
    for b in read_immutable(TX_CHAIN / "immutable"):
        for raw in block_txs(b.raw):
            tx = decode_full_decoder(Version(CONWAY_PV_LOW), "Tx", decode_conway_tx, raw)
            txs.append((raw, tx))
            known.update(txouts(tx.body).un_utxo)
            ret = tx.body.raw.collateral_return
            if ret is not None:
                known[TxIn(tx.body.tx_id(), len(tx.body.raw.outputs))] = tx_out_from_wire(
                    ret.value
                )
    assert len(txs) == 16
    questions = []
    for raw, tx in txs:
        spent = tx.body.raw.spend_inputs
        assert spent <= known.keys()
        utxo = UTxO({i: known[i] for i in spent})
        questions.append(
            (
                raw,
                _enc_utxo(list(utxo.un_utxo.items()), CONWAY_PV_LOW),
                *_vibe_scripts_needed(raw, utxo),
            )
        )
    # Seven script-locked spends, and the mint and the burn of one native-script policy.
    assert sum(len(rows) for *_, rows, _ in questions) == 9
    with _oracle_with("scripts_needed") as o:
        for raw, utxo_cbor, want, want_hashes in questions:
            got = o.scripts_needed(raw, utxo_cbor)
            assert _haskell_rows(got) == want, raw.hex()[:64]
            assert got.script_hashes == want_hashes
