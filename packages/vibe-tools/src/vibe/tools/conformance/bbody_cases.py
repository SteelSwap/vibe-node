"""Block-body cases judged by Haskell: double spends, ex-units, the UTXO tail (M7.4.22, M7.4.6).

Module M7.4.22 (VNODE-522), acceptance: "intra-block double-spend and excess-ExUnits
blocks are rejected by vibe and by the 11.2.4 oracle" with the same
``BlockTransitionError``. The cases are made from the frozen m7.4.25 transaction chain
(``tests/conformance/vectors/block/devnet-conway-tx-chain``, forged by a live 11.2.4
producer) by editing a block's body and keeping its header, so the header and its KES
signature stay valid and the ledger decides (``ExtValidationErrorLedger``). Each case is
applied with ``apply_block`` (the LedgerDB forker's ``tickThenApply``,
ouroboros-consensus Storage/LedgerDB/Forker.hs:424-457) on Haskell's own state after the
case's parent block.

* ``double_spend/<b>``: block ``b``'s transactions twice over (bodies, witness sets, the
  auxiliary-data map and the invalid-transaction indices shifted by the count), as the
  Shelley Imp spec's ``LedgersFailure`` builds it (``txSeqBlockBodyL %~ \\txs -> txs <>
  txs``, cardano-ledger 8af7a3a9 eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/
  Imp/BbodySpec.hs:58-69). LEDGERS folds the copies over the state the originals left
  (Shelley/Rules/Ledgers.hs:209-221), so every copy fails (``BadInputsUTxO`` among
  others), then BBODY's hash and size checks (Shelley/Rules/Bbody.hs:251-294).
* ``ex_units_*/2``: block 2 (the Plutus V1 to V3 transactions) with redeemer execution
  units raised so the block's sum is at, or one over, ``maxBlockExUnits`` in memory, or
  over it in steps across two transactions (``TooManyExUnits``, eras/alonzo/impl/src/
  Cardano/Ledger/Alonzo/Rules/Bbody.hs:177-217, as the Alonzo Imp spec's ``enforces
  ppMaxBlockExUnits``, Alonzo/Imp/BbodySpec.hs:94-122, builds it with many transactions).
  The edited redeemers also change the script-integrity hash and the fee each
  transaction needs, so Haskell reports those LEDGERS failures too.
* ``utxo_tail_*/2`` (M7.4.6, VNODE-463): block 2 with its PlutusV3 transaction failing two
  neighbouring checks of the tail of ``babbageUtxoValidation`` (eras/babbage/impl/src/
  Cardano/Ledger/Babbage/Rules/Utxo.hs:416-427): a wrong body network and over
  ``maxTxSize``; over ``maxTxSize`` and over ``maxTxExUnits``; over ``maxTxExUnits`` and
  over ``maxCollateralInputs``. The edits are
  :func:`vibe.tools.conformance.utxo_order_cases.block_tail_case`'s. Only the block path
  reaches those checks with such a transaction: in the mempool ``txMeasurePhase1``
  refuses it before ``applyTx``'s rules run (Shelley/Ledger/Mempool.hs:426-439, 645-656).

The oracle answers with ``Show`` text; vibe's answer is compared constructor by
constructor and in order (:func:`vibe.tools.conformance.blockdiff.compare_verdicts`), and
BBODY's own failures as Haskell's ``Show`` text
(tests/conformance/differential/block/test_bbody_cases.py).

Usage (needs the pinned oracle image, infra/ledger-oracle/README.md)::

    python -m vibe.tools.conformance.bbody_cases --freeze
    python -m vibe.tools.conformance.bbody_cases --check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from vibe.tools.conformance.blockdiff import (
    BlockCase,
    ChainBlock,
    load_cases,
    read_immutable,
)
from vibe.tools.conformance.mutations import Item, _parse, array, cmap, encode, map_get, uint

REPO = Path(__file__).resolve().parents[6]
CHAIN = REPO / "tests/conformance/vectors/block/devnet-conway-tx-chain"
OUT = REPO / "tests/conformance/vectors/block/bbody-cases"
VERDICTS = OUT / "verdicts.jsonl"
META = OUT / "meta.json"
IMAGE = "vibe-node/ledger-oracle:11.2.4-e7"
#: The snapshot the cases' states start from: db-analyser's, after block 0 (slot 95).
START_SNAPSHOT = "95_db-analyser"
#: The chain's blocks with transactions (chain.json).
TX_BLOCKS = (1, 2, 3, 4, 5)
#: Block 2's Plutus transactions by position (chain.json: native_spend, plutus_v1,
#: plutus_v2, plutus_v3, plutus_v3_ref, invalid_v3, invalid_v2).
PLUTUS_V3_TX, PLUTUS_V3_REF_TX = 3, 4
EX_UNITS_BLOCK = 2


# ---------------------------------------------------------------------------
# Body editing
# ---------------------------------------------------------------------------


def body_fields(b: ChainBlock) -> list[Item]:
    """The block body's four fields: transaction bodies, witness sets, auxiliary data, invalid indices."""
    body = b.body
    out: list[Item] = []
    pos = 0
    while pos < len(body):
        item, pos = _parse(body, pos)
        out.append(item)
    if len(out) != 4:
        raise ValueError(f"block {b.index}: {len(out)} body fields, not 4")
    return out


def with_body(b: ChainBlock, fields: Sequence[Item]) -> bytes:
    """``b``'s bytes up to the end of its header, then ``fields``."""
    return b.raw[: b.header_offset + b.header_size] + b"".join(encode(f) for f in fields)


def double_spend(b: ChainBlock) -> bytes:
    """Block ``b`` with its transactions twice over (Shelley Imp ``LedgersFailure``)."""
    bodies, wits, aux, invalid = body_fields(b)
    n = len(bodies.children)
    if n == 0:
        raise ValueError(f"block {b.index} has no transactions")
    pairs = aux.pairs()
    return with_body(
        b,
        [
            array(bodies.children * 2),
            array(wits.children * 2),
            cmap(pairs + [(uint(int(k.arg) + n), v) for k, v in pairs]),  # type: ignore[arg-type]
            array(invalid.children + [uint(int(i.arg) + n) for i in invalid.children]),  # type: ignore[arg-type]
        ],
    )


def redeemer_ex_units(wits: Item) -> list[Item]:
    """The ``[mem, steps]`` item of every redeemer of a witness set (map or list form)."""
    r = map_get(wits, 5)
    if r is None:
        return []
    if r.major == 5:
        return [v.children[1] for _, v in r.pairs()]
    return [e.children[3] for e in r.children]


def block_ex_units(b: ChainBlock) -> tuple[int, int]:
    """The sum of the block's redeemer execution units (``totExUnits`` of each transaction)."""
    _, wits, _, _ = body_fields(b)
    mem = steps = 0
    for w in wits.children:
        for eu in redeemer_ex_units(w):
            mem += int(eu.children[0].arg)  # type: ignore[arg-type]
            steps += int(eu.children[1].arg)  # type: ignore[arg-type]
    return mem, steps


def with_ex_units(b: ChainBlock, edits: dict[int, tuple[int | None, int | None]]) -> bytes:
    """Block ``b`` with the first redeemer of each edited transaction given new units."""
    bodies, wits, aux, invalid = body_fields(b)
    for tx, (mem, steps) in edits.items():
        eu = redeemer_ex_units(wits.children[tx])[0]
        if mem is not None:
            eu.children[0] = uint(mem)
        if steps is not None:
            eu.children[1] = uint(steps)
    return with_body(b, [bodies, wits, aux, invalid])


def _first_redeemer(b: ChainBlock, tx: int) -> tuple[int, int]:
    _, wits, _, _ = body_fields(b)
    eu = redeemer_ex_units(wits.children[tx])[0]
    return int(eu.children[0].arg), int(eu.children[1].arg)  # type: ignore[arg-type]


#: maxBlockExUnits of the chain's protocol parameters (env/alonzo-genesis.json).
MAX_BLOCK_EX_UNITS = (62_000_000, 20_000_000_000)


def _mem_to(b: ChainBlock, total: int) -> bytes:
    """Block ``b`` with the V3 transaction's redeemer memory set so the block's sum is ``total``."""
    mem, _ = block_ex_units(b)
    own, _ = _first_redeemer(b, PLUTUS_V3_TX)
    return with_ex_units(b, {PLUTUS_V3_TX: (total - (mem - own), None)})


def _steps_over(b: ChainBlock) -> bytes:
    """Two transactions at ``maxTxExUnits`` steps (10,000,000,000): over the block's 2e10."""
    return with_ex_units(
        b, {PLUTUS_V3_TX: (None, 10_000_000_000), PLUTUS_V3_REF_TX: (None, 10_000_000_000)}
    )


#: The block-path cases for the order of ``babbageUtxoValidation``'s last four checks
#: (M7.4.6): :data:`vibe.tools.conformance.utxo_order_cases.BLOCK_TAIL_CASES`, in its order.
UTXO_TAIL_KINDS = (
    "utxo_tail_network_then_size",
    "utxo_tail_size_then_ex_units",
    "utxo_tail_ex_units_then_collateral",
)


def _utxo_tail(name: str) -> Callable[[ChainBlock], bytes]:
    def build(b: ChainBlock) -> bytes:
        # imported here: utxo_order_cases imports this module
        from vibe.tools.conformance import utxo_order_cases as uoc

        return uoc.block_tail_case(name, b)

    return build


#: The cases by kind: ``(block index, builder)``.
KINDS: dict[str, tuple[Sequence[int], Callable[[ChainBlock], bytes]]] = {
    "double_spend": (TX_BLOCKS, double_spend),
    "ex_units_mem_at_limit": ((EX_UNITS_BLOCK,), lambda b: _mem_to(b, MAX_BLOCK_EX_UNITS[0])),
    "ex_units_mem_over": ((EX_UNITS_BLOCK,), lambda b: _mem_to(b, MAX_BLOCK_EX_UNITS[0] + 1)),
    "ex_units_steps_over": ((EX_UNITS_BLOCK,), _steps_over),
    **{name: ((EX_UNITS_BLOCK,), _utxo_tail(name)) for name in UTXO_TAIL_KINDS},
}


def chain() -> list[ChainBlock]:
    return read_immutable(CHAIN / "immutable")


def case_bytes(blocks: Sequence[ChainBlock], kind: str, block: int) -> bytes:
    """The bytes of case ``kind/block``."""
    return KINDS[kind][1](blocks[block])


def case_list() -> list[tuple[str, int]]:
    """Every ``(kind, block)``, in block order then kind order."""
    out = [(k, b) for k, (bs, _) in KINDS.items() for b in bs]
    return sorted(out, key=lambda kb: (kb[1], list(KINDS).index(kb[0])))


# ---------------------------------------------------------------------------
# Freezing
# ---------------------------------------------------------------------------


def compute(image: str = IMAGE) -> tuple[list[BlockCase], dict[str, Any]]:
    """Every case through the oracle's ``apply_block`` on Haskell's state after its parent."""
    from vibe.tools.oracle.block_vectors import verdict_of
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle, require_freezable

    blocks = chain()
    cfg = str((CHAIN / "env/configuration.yaml").resolve())
    wanted = case_list()
    last = max(b for _, b in wanted)
    out: list[BlockCase] = []
    with SubprocessLedgerOracle(image=image, mounts=[str(CHAIN.resolve())]) as oracle:
        sid = oracle.load_snapshot(str((CHAIN / "snapshot" / START_SNAPSHOT).resolve()), cfg)
        for b in blocks[1 : last + 1]:
            for kind, bi in wanted:
                if bi != b.index:
                    continue
                raw = case_bytes(blocks, kind, bi)
                a = oracle.apply_block_detailed(sid, raw, "validate")
                if a["accepted"]:
                    oracle.drop_state(str(a["state"]))
                out.append(
                    BlockCase(
                        f"{kind}/{bi}",
                        kind,
                        bi,
                        bi - 1,
                        "validate",
                        hashlib.sha256(raw).hexdigest(),
                        verdict_of(a),
                    )
                )
            ok = oracle.apply_block_detailed(sid, b.raw, "validate")
            if not ok["accepted"]:
                raise RuntimeError(f"Haskell rejects the chain's block {b.index}")
            oracle.drop_state(sid)
            sid = str(ok["state"])
        iid = require_freezable(oracle.image_id)
        target = oracle.version().get("target")
    meta = {
        "module": "m7.4.22",
        "chain": CHAIN.name,
        "start_snapshot": START_SNAPSHOT,
        "check": "python -m vibe.tools.conformance.bbody_cases --check",
        "oracle": {"image_id": iid, "target": target},
        "cases": len(out),
        "sources_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    return out, meta


def render(cases: Sequence[BlockCase]) -> str:
    return "".join(json.dumps(c.to_json(), sort_keys=True) + "\n" for c in cases)


def load() -> list[BlockCase]:
    return load_cases(VERDICTS)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--freeze", action="store_true")
    g.add_argument("--check", action="store_true")
    p.add_argument("--image", default=IMAGE)
    args = p.parse_args(argv)
    cases, meta = compute(args.image)
    if args.freeze:
        OUT.mkdir(parents=True, exist_ok=True)
        VERDICTS.write_text(render(cases))
        META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
        print(f"froze {len(cases)} cases with {meta['oracle']['image_id']}")
        return 0
    if render(cases) != VERDICTS.read_text():
        print("the verdicts differ from the frozen ones", file=sys.stderr)
        return 1
    print(f"{len(cases)} cases match")
    return 0


if __name__ == "__main__":
    sys.exit(main())
