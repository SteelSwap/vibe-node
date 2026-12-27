"""The Shelley ledger glue against Haskell's ledger states (m7.4.25, VNODE-529, LTX-1).

The single entry point ChainSel's ``validateFork`` and the LedgerDB's replay
call, ``ApplyBlock ExtLedgerState`` (vibe:
:class:`~vibe.cardano.storage.ledger_db.ext_ledger.ExtLedgerApplyBlock`, through
the hard fork combinator to the Conway era ledger and the real TICK, BBODY and
LEDGERS rules), run over two frozen 11.2.4 devnet chains
(tests/conformance/vectors/block, recorded by ``vibe.tools.oracle.block_vectors``
with the pinned e5 ledger oracle). The restricted-UTxO contract is the forker's:
``getBlockKeySets`` of the block, those keys' values read from the table, the
block's diff written back (:class:`vibe.tools.conformance.blockdiff.LibraryExtLedgerSink`).

* ``devnet-conway-chain`` (m7.0.11a): 108 empty blocks forged by
  db-synthesizer, epochs 0 to 3.
* ``devnet-conway-tx-chain`` (m7.4.25, acceptance (3)): 63 blocks forged by a
  live producer node (infra/devnet/scripts/tx_block_chain.py), epochs 0 to 2,
  whose blocks 1 to 5 carry 16 transactions: payments (two of them spending
  outputs of an earlier transaction of the same block), a multi-asset mint and
  burn, a native-script spend, PlutusV1, V2 and V3 spends with collateral (one
  through a reference script, two with validity intervals), two ``IsValid =
  False`` transactions whose collateral is taken (one with a collateral return),
  stake and DRep registration, a stake-and-vote delegation, a zero withdrawal
  and metadata.

For each chain:

* Every block, with ``tickThenApply`` (``ValidateAll``) and with
  ``tickThenReapply``, reaches Haskell's state digest for digest: the
  ``ExtLedgerState`` as the snapshot ``state`` file encodes it (which holds the
  ``NewEpochState`` without its UTxO, the transition info with its voting-deadline
  count, and the header state) and the UTxO table, plus the gov state, the
  protocol parameters, the pool distribution and the Praos state.
* The first block of each new epoch (500-slot epochs) is checked by name.
* At each db-analyser ``--store-ledger`` snapshot along the chain vibe's state,
  encoded, is that snapshot's ``state`` file and its table that snapshot's
  ``tables`` file, byte for byte, in both modes.

For the transaction chain, the tests also pin that the chain is what it claims:
the transactions chain.json lists are in its blocks' bodies, the Plutus,
reference-script and ``IsValid = False`` cases are really there, the blocks'
key sets and UTxO diffs are not empty, the key set leaves out the outputs of the
block's own transactions, and an ``IsValid = False`` transaction takes its
collateral, keeps its script input and creates its collateral return at
``TxIn txId (length outputs)``.

Neither chain crosses a hard-fork boundary (both are Conway from their first
block), so the HFC's era translation on a block (``translateLedgerState`` in the
tick) is not exercised here (the m7.4.25 status file's held-off rows).

Haskell: ouroboros-consensus ``Ledger/Abstract.hs`` ``tickThenApply`` and
``tickThenReapply`` (:244-262) over ``Ledger/Extended.hs`` (:371-405), the HFC
``HardFork/Combinator/Ledger.hs`` ``ApplyBlock`` (:244-284), and
ouroboros-consensus-cardano ``Shelley/Ledger/Ledger.hs``
``applyChainTickLedgerResult`` (:541-577), ``applyBlockLedgerResultWithValidation``
(:600-611), ``reapplyBlockLedgerResult`` (:615-616), ``applyHelper`` (:639-721);
cardano-ledger ``neededTxInsForBlock`` (Block.hs:99-109) and Babbage
``updateUTxOState`` (Babbage/Rules/Utxo.hs:464-500: an ``IsValid = False``
transaction removes its collateral inputs and adds its collateral return).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.conformance.blockdiff import (
    BlockCase,
    ChainBlock,
    LedgerSinkState,
    LibraryExtLedgerSink,
    compare_digests,
    ledger_digests,
    load_cases,
    read_immutable,
)

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[4]
VECTORS = ROOT / "tests/conformance/vectors/block"
EPOCH_LENGTH = 500  # env/shelley-genesis.json epochLength (both chains)
MODES = ("validate", "reapply")


@dataclass(frozen=True, slots=True)
class FrozenChain:
    """One frozen chain and what its tests expect of it."""

    name: str
    verdicts: str
    blocks: int
    """Blocks applied after the first snapshot's block (block 0)."""
    boundaries: dict[int, str]
    """The first block of each new epoch, and that epoch."""
    snapshot_slots: tuple[int, ...]
    """The db-analyser snapshots after the first one."""

    @property
    def dir(self) -> Path:
        return VECTORS / self.name


CHAINS = {
    c.name: c
    for c in (
        FrozenChain(
            "devnet-conway-chain", "verdicts.jsonl", 108, {40: "1", 69: "2", 96: "3"},
            (671, 1293, 1812),
        ),
        FrozenChain(
            "devnet-conway-tx-chain", "tx-chain-verdicts.jsonl", 63, {23: "1", 41: "2"},
            (171, 746, 1214, 1462),
        ),
    )
}  # fmt: skip
TX_CHAIN = CHAINS["devnet-conway-tx-chain"]


@dataclass(frozen=True, slots=True)
class Vectors:
    spec: FrozenChain
    chain: list[ChainBlock]
    cases: list[BlockCase]
    listed: dict[str, Any]
    sink: LibraryExtLedgerSink


def _vectors(spec: FrozenChain) -> Vectors:
    return Vectors(
        spec,
        read_immutable(spec.dir / "immutable"),
        load_cases(VECTORS / spec.verdicts),
        json.loads((spec.dir / "chain.json").read_text()),
        LibraryExtLedgerSink(spec.dir / "env/configuration.yaml"),
    )


@pytest.fixture(scope="module", params=sorted(CHAINS))
def vec(request: pytest.FixtureRequest) -> Vectors:
    return _vectors(CHAINS[request.param])


def _replay(v: Vectors, mode: str) -> dict[int, LedgerSinkState]:
    """The vibe state after every block, from the first snapshot (block 0), in ``mode``."""
    state = v.sink.load_state(v.spec.dir / "snapshot" / v.listed["snapshots"][0]["snapshot"])
    out = {0: state}
    for b in v.chain[1:]:
        r = v.sink.apply(state, b.raw, mode)  # type: ignore[arg-type]
        assert r.accepted, f"{mode}: vibe rejects the chain's own block {b.index}: {r.err_text}"
        state = out[b.index] = r.state
    return out


@pytest.fixture(scope="module", params=MODES)
def replay(request: pytest.FixtureRequest, vec: Vectors) -> tuple[str, dict[int, LedgerSinkState]]:
    return request.param, _replay(vec, request.param)


def _haskell(cases: list[BlockCase], mode: str) -> dict[int, BlockCase]:
    return {c.block: c for c in cases if c.kind == "valid" and c.mode == mode}


# ---------------------------------------------------------------------------
# The frozen side these tests rely on
# ---------------------------------------------------------------------------


def test_the_chain_crosses_epoch_boundaries_in_conway(vec: Vectors) -> None:
    """The epochs and their first blocks, every block Conway (disk tag 7): no hard-fork boundary."""
    epochs = [b.slot // EPOCH_LENGTH for b in vec.chain]
    assert sorted(set(epochs)) == list(range(len(vec.spec.boundaries) + 1))
    assert [b.index for b in vec.chain[1:] if epochs[b.index] != epochs[b.index - 1]] == sorted(
        vec.spec.boundaries
    )
    assert {b.raw[1] for b in vec.chain} == {7}  # [7, block]: 0x82 0x07


# ---------------------------------------------------------------------------
# vibe against Haskell
# ---------------------------------------------------------------------------


def test_every_block_reaches_haskells_state(
    replay: tuple[str, dict[int, LedgerSinkState]], vec: Vectors
) -> None:
    """``tickThenApply``/``tickThenReapply`` of each block gives Haskell's digests, all of them."""
    mode, states = replay
    want = _haskell(vec.cases, mode)
    assert sorted(want) == sorted(i for i in states if i) and len(want) == vec.spec.blocks
    bad = []
    for i, c in sorted(want.items()):
        d = compare_digests(c.haskell, ledger_digests(states[i]))
        if d:
            bad.append(f"{mode} block {i}: {d}")
    assert not bad, bad[:5]


def test_epoch_boundary_blocks(
    replay: tuple[str, dict[int, LedgerSinkState]], vec: Vectors
) -> None:
    """The first block of each new epoch (the tick runs NEWEPOCH) reaches Haskell's state."""
    mode, states = replay
    want = _haskell(vec.cases, mode)
    for block, epoch in vec.spec.boundaries.items():
        c = want[block]
        got = ledger_digests(states[block])
        assert got["epoch"] == c.haskell.digests["epoch"] == epoch, block
        assert compare_digests(c.haskell, got) is None, f"{mode} boundary block {block}"


def test_db_analyser_snapshots_byte_equal(
    replay: tuple[str, dict[int, LedgerSinkState]], vec: Vectors
) -> None:
    """At each db-analyser ``--store-ledger`` slot, vibe's ``state`` and ``tables`` files are Haskell's."""
    from vibe.cardano.consensus.ledger.snapshot import encode_ext_ledger_state_file

    mode, states = replay
    later = vec.listed["snapshots"][1:]
    assert tuple(s["slot"] for s in later) == vec.spec.snapshot_slots
    for s in later:
        (block,) = [b.index for b in vec.chain if b.slot == s["slot"]]
        files = vec.spec.dir / "snapshot" / s["snapshot"]
        st = states[block]
        assert encode_ext_ledger_state_file(st.ext) == (files / "state").read_bytes(), (mode, s)
        assert vec.sink.encode_tables(st) == (files / "tables").read_bytes(), (mode, s)


# ---------------------------------------------------------------------------
# The transaction chain: what its blocks carry, and what they do to the UTxO
# ---------------------------------------------------------------------------

TX_KINDS = {
    "payment": 2,
    "payment_same_block_chained": 1,
    "multi_asset_mint": 1,
    "multi_asset_burn_and_transfer": 1,
    "native_script_spend": 1,
    "plutus_v1_spend": 1,
    "plutus_v2_spend": 1,
    "plutus_v3_spend": 1,
    "plutus_v3_reference_script_spend": 1,
    "plutus_is_valid_false_collateral_return": 1,
    "plutus_is_valid_false": 1,
    "stake_and_drep_registration": 1,
    "stake_and_vote_delegation": 1,
    "zero_withdrawal": 1,
    "payment_with_metadata": 1,
}
"""The transactions of the chain, by kind (chain.json ``transactions``)."""
TX_BLOCKS = (1, 2, 3, 4, 5)


@pytest.fixture(scope="module")
def tx_vec() -> Vectors:
    return _vectors(TX_CHAIN)


@pytest.fixture(scope="module")
def tx_replay(tx_vec: Vectors) -> dict[int, LedgerSinkState]:
    return _replay(tx_vec, "validate")


def _txs(disk: bytes) -> list[tuple[str, Any]]:
    """Each transaction of a block, ``[body, wits, is_valid, aux]``: its id and its decoded CBOR.

    The split is byte level (:func:`vibe.tools.oracle.conway_block_vectors.block_txs`,
    no vibe decoder); the id is blake2b-256 of the body's bytes.
    """
    import cbor2

    from vibe.cardano.serialization.cardano_block import cbor_item_end
    from vibe.tools.oracle.conway_block_vectors import block_txs

    return [
        (
            hashlib.blake2b(tx[1 : cbor_item_end(tx, 1)], digest_size=32).hexdigest(),
            cbor2.loads(tx),
        )
        for tx in block_txs(disk)
    ]


def _by_name(v: Vectors) -> dict[str, dict[str, Any]]:
    return {t["name"]: t for t in v.listed["transactions"]}


def test_the_chain_carries_its_transactions(tx_vec: Vectors) -> None:
    """chain.json's transactions are in the bodies of the blocks it names, with their flags.

    The first block (the first snapshot's) carries none; blocks 1 to 5 carry all 16,
    four of them in block 1 and seven in block 2.
    """
    txs = tx_vec.listed["transactions"]
    kinds: dict[str, int] = {}
    for t in txs:
        kinds[t["kind"]] = kinds.get(t["kind"], 0) + 1
    assert kinds == TX_KINDS
    carried = {b.index: [(txid, tx[2]) for txid, tx in _txs(b.raw)] for b in tx_vec.chain}
    assert carried.pop(0) == []
    carried = {i: v for i, v in carried.items() if v}
    assert tuple(sorted(carried)) == TX_BLOCKS
    listed: dict[int, list[tuple[str, bool]]] = {}
    for t in txs:
        listed.setdefault(t["block_no"], []).append((t["txid"], t["is_valid"]))
    assert carried == listed
    assert [len(carried[i]) for i in (1, 2)] == [4, 7]
    for b in tx_vec.listed["blocks"]:
        assert ("txs" in b) == (b["block_no"] in carried)


def test_the_chain_has_plutus_and_is_valid_false_transactions(tx_vec: Vectors) -> None:
    """Plutus V1, V2 and V3 witnesses, a reference script, collateral, and two ``IsValid = False``.

    Witness-set keys: 3, 6, 7 the V1, V2, V3 scripts, 5 the redeemers; body keys:
    3 ``invalid_hereafter``, 13 collateral, 16 collateral return, 17 total
    collateral, 18 reference inputs (conway.cddl).
    """
    by = _by_name(tx_vec)
    decoded = {txid: tx for b in tx_vec.chain for txid, tx in _txs(b.raw)}

    def tx(name: str) -> Any:
        return decoded[by[name]["txid"]]

    for name, wits_key in (("plutus_v1", 3), ("plutus_v2", 6), ("plutus_v3", 7)):
        body, wits, ok, _aux = tx(name)
        assert ok is True and wits_key in wits and 5 in wits and 13 in body, name
    body, wits, ok, _aux = tx("plutus_v3_ref")
    assert ok is True and 18 in body and 5 in wits and not {3, 6, 7} & set(wits)
    for name in ("plutus_v2", "plutus_v3"):
        assert 3 in tx(name)[0], name  # the TxInfo translates the validity interval
    body, wits, ok, _aux = tx("invalid_v3")
    assert ok is False and {13, 16, 17} <= set(body) and 7 in wits
    body, wits, ok, _aux = tx("invalid_v2")
    assert ok is False and 13 in body and not {16, 17} & set(body) and 6 in wits
    assert [n for n, t in by.items() if not t["is_valid"]] == ["invalid_v3", "invalid_v2"]


def test_transaction_blocks_read_and_change_the_utxo(
    tx_vec: Vectors, tx_replay: dict[int, LedgerSinkState]
) -> None:
    """Every transaction-bearing block has a non-empty key set, all of it in the UTxO, and a
    non-empty UTxO diff; the other blocks have neither.
    """
    for b in tx_vec.chain[1:]:
        keys = tx_vec.sink.block_key_sets(b.raw)
        before, after = tx_replay[b.index - 1].utxo, tx_replay[b.index].utxo
        changed = set(before) ^ set(after)
        if b.index in TX_BLOCKS:
            assert keys and keys <= set(before), b.index
            assert changed, b.index
        else:
            assert not keys and not changed and before == after, b.index


def test_key_sets_leave_out_the_blocks_own_outputs(tx_vec: Vectors) -> None:
    """Block 1's ``chained`` and ``mint`` spend outputs of ``fund`` in the same block: its keys
    are only the two genesis inputs (``neededTxInsForBlock``, Block.hs:99-109).
    """
    from vibe.cardano.ledger.core.tx_in import tx_in_id_bytes

    by = _by_name(tx_vec)
    assert by["fund"]["block_no"] == by["chained"]["block_no"] == by["mint"]["block_no"] == 1
    keys = tx_vec.sink.block_key_sets(tx_vec.chain[1].raw)
    assert len(keys) == 2
    assert by["fund"]["txid"] not in {tx_in_id_bytes(k).hex() for k in keys}


def test_is_valid_false_takes_the_collateral(
    tx_vec: Vectors, tx_replay: dict[int, LedgerSinkState]
) -> None:
    """Block 2: each ``IsValid = False`` transaction spends only its collateral; its script
    input stays and its outputs are not created; ``invalid_v3``'s collateral return is
    created at ``TxIn txId 1`` (it has one output).
    """
    from vibe.cardano.ledger.core.tx_in import tx_in_id_bytes

    by = _by_name(tx_vec)
    before, after = tx_replay[1].utxo, tx_replay[2].utxo

    def key(k: Any) -> tuple[str, int]:
        return tx_in_id_bytes(k).hex(), k.index

    removed = {key(k) for k in set(before) - set(after)}
    added = {key(k) for k in set(after) - set(before)}
    decoded = dict(_txs(tx_vec.chain[2].raw))

    def ins(tx: Any, field: int) -> set[tuple[str, int]]:
        return {(bytes(i[0]).hex(), i[1]) for i in tx[0][field]}

    for name in ("invalid_v3", "invalid_v2"):
        tx = decoded[by[name]["txid"]]
        assert ins(tx, 13) and ins(tx, 13) <= removed, name  # the collateral is taken
        assert not ins(tx, 0) & removed, name  # the script input stays
        assert (by[name]["txid"], 0) not in added, name  # no output is created
    assert (by["invalid_v3"]["txid"], 1) in added
    assert (by["invalid_v2"]["txid"], 1) not in added
