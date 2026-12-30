"""Block-only transaction outcomes, as re-signed blocks for Haskell's ``apply_block`` (M7.0.11g).

Module M7.0.11 (block differential) with M7.4.22 (BBODY). The conformance audit's gaps
G13 and G18 and the blocks-body "cheap list" are outcomes that only a *block* can
reach: the mempool path either never sees them or judges them differently. Each case
here is one Conway block whose body holds transactions built and signed by this
module, and whose header is the devnet re-signing chain's own block, forged again over
the new body by :mod:`vibe.tools.conformance.resign` (same pool, slot, VRF proof and
opcert; new ``hbBodySize`` and ``hbBodyHash``). Header checks therefore pass, and the
ledger alone decides. Every case is judged at protocol version 10 **and** 11.

The state
    The re-signing chain (``tests/conformance/vectors/block/devnet-resign-chain``)
    snapshot ``1285_db-analyser`` (Haskell's db-analyser state after block 67, epoch 2),
    edited as m7.4.12's governance vectors edit theirs
    (:func:`vibe.tools.oracle.gov_vectors.setup_nes`: accounts ``s1``/``s2``, DRep
    ``d1``, pool ``p1``, a committee whose hot key ``h3`` is authorised by the
    non-member ``c3``, proposals ``G0``-``G7``; at PV 11 ``HARDFORK``'s
    ``oldPopulateVRFKeyHashes``), with m7.4.21's reward accounts ``w1``-``w3``
    (:func:`vibe.tools.conformance.tx_corpus.with_accounts`) and :data:`PLANTED`'s
    outputs added to its UTxO table. The PV 10 and PV 11 states differ only in what
    ``setup_nes(pv)`` changes. :func:`derive_snapshot` writes them; nothing about them
    is committed except their SHA-256 in the manifest.

The block
    Block 68 (slot 1313, the snapshot tip's successor) with its body replaced and its
    header re-signed (:func:`resign_block`). The body is assembled as
    ``AlonzoBlockBody`` assembles it (eras/alonzo/impl/src/Cardano/Ledger/Alonzo/
    BlockBody/Internal.hs:126-160): the bodies, the witness sets, the auxiliary-data
    map and the invalid-transaction indices, the hash being ``hashAlonzoSegWits``
    (:189-211). A case's IsValid flags are the block's index list, set per case, not
    the transactions' own flag byte, so a block can mis-flag a transaction.

The cases (:data:`CASES`), Haskell sites at cardano-ledger 8af7a3a9
    * ``refs_block_*`` (G18, blocks-body-05): ``BodyRefScriptsSizeTooBig``
      (eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Bbody.hs:343-384). At PV <= 10
      each transaction's non-distinct reference-script size is taken against the
      block-start UTxO; from PV 11 against a running ``Map.union`` of it and the
      earlier transactions' outputs (their ``collOuts`` when Phase2Invalid), spent
      inputs never removed. The limit is 1 MiB (Conway/PParams.hs:983). Cases at the
      limit, one byte over, an output created earlier in the block, a collateral
      return created earlier in the block, and a spent output referenced again.
    * ``tx_refs_*`` (tx-utxo-53, blocks-body-22): ``ConwayTxRefScriptsSizeTooBig`` on the
      block path (Conway/Rules/Ledger.hs:467-481), 200 KiB (PParams.hs:982), measured
      against the UTxO after the block's earlier transactions.
    * ``x2_*`` (blocks-body-20, tx-certs-gov X2): an IsValid=False transaction whose
      withdrawals, treasury value, certificates, votes, proposals or per-transaction
      reference-script size would fail; LEDGER runs only UTXOW for it
      (Conway/Rules/Ledger.hs:375-437, ``else`` at :437). ``x2_control_valid`` is the
      same body flagged valid with a passing script, so the skipped checks run.
    * ``mempool_only_*`` (blocks-body-25): ``ConwayMempoolFailure`` is raised only by
      MEMPOOL (Conway/Rules/Mempool.hs:113-140), never for a block: an unelected
      committee member's vote (MEMPOOL's own check before PV 11; GOV's from PV 11) and
      a transaction all of whose inputs are spent.
    * ``input_set_empty`` (tx-utxo-05): ``InputSetEmptyUTxO`` in a block
      (Shelley/Rules/Utxo.hs:440 via Babbage/Rules/Utxo.hs:383), balanced by a reward
      withdrawal so that is the only intended failure.
    * ``same_block_*`` (blocks-body-27): the IsValid=False transaction's collateral
      return ``TxIn txid #outputs`` spent later in the same block, its regular output,
      its collateral input and its regular input (Babbage/Rules/Utxo.hs:477-502,
      Babbage/Collateral.hs:43-60).
    * ``flag_*`` (blocks-body-28/29): ``ValidationTagMismatch`` both ways
      (Babbage/Rules/Utxos.hs:139-155, :201-222) and a correctly flagged failing script.

Expected outcomes come only from Haskell: this module writes the oracle's *inputs*
(``blocks/<case>.cbor`` and ``manifest.json``); :func:`freeze` asks the pinned e7
image's ``apply_block`` and writes ``verdicts.jsonl`` and ``meta.json``. Until then the
vibe-side differential (tests/conformance/differential/block/test_block_only_cases.py)
skips.

Usage::

    python -m vibe.tools.conformance.block_only_cases --write   # inputs (no oracle)
    python -m vibe.tools.conformance.block_only_cases --freeze  # Haskell's answers
    python -m vibe.tools.conformance.block_only_cases --check   # recompute, compare
"""

from __future__ import annotations

import argparse
import dataclasses as dc
import hashlib
import json
import shutil
import sys
import tempfile
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from functools import cache
from pathlib import Path
from typing import Any

from vibe.tools.conformance import tx_corpus_gen as g
from vibe.tools.conformance.mutations import (
    Item,
    array,
    bstr,
    cmap,
    encode,
    parse,
    text,
    uint,
)

REPO = Path(__file__).resolve().parents[6]
CHAIN = REPO / "tests/conformance/vectors/block/devnet-resign-chain"
OUT = REPO / "tests/conformance/vectors/block/block-only-cases"
BLOCKS = OUT / "blocks"
MANIFEST = OUT / "manifest.json"
VERDICTS = OUT / "verdicts.jsonl"
META = OUT / "meta.json"
IMAGE = "vibe-node/ledger-oracle:11.2.4-e7"
MODULE = "m7.0.11g"
#: This module's import name (``__name__`` is ``__main__`` under ``python -m``).
NAME = "vibe.tools.conformance.block_only_cases"
#: The snapshot the cases' states are derived from: db-analyser's, after block 67.
START_SNAPSHOT = "1285_db-analyser"
#: The block whose header each case re-signs: the snapshot tip's successor.
BLOCK_INDEX = 68
PVS = (10, 11)
#: Bumped whenever a generated byte changes; recorded in the manifest.
GENERATOR_VERSION = 1

#: ``ppMaxRefScriptSizePerTxG`` and ``ppMaxRefScriptSizePerBlockG`` (Conway/PParams.hs:982-983).
MAX_REF_TX = 200 * 1024
MAX_REF_BLOCK = 1024 * 1024

#: The planted outputs' transaction id (no transaction has it; the snapshot holds them).
PLANT_TXID = hashlib.blake2b(b"vibe-m7.0.11g/plant", digest_size=32).digest()

#: A PlutusV3 script that fails: ``(program 1.0.0 (lam ctx (error)))``, flat-encoded
#: (term tags: lam 2, error 6; then the filler ``00000001``) in its CBOR byte string,
#: the form of :data:`~vibe.tools.conformance.tx_corpus_gen.PLUTUS_V3`
#: (``(program 1.0.0 (lam ctx (con unit ())))``, which succeeds).
PLUTUS_V3_FAIL = bytes.fromhex("450100002601")
PLUTUS_V3_FAIL_HASH = g.script_hash(PLUTUS_V3_FAIL, 3)
#: Redeemer units of every Plutus spend: well inside ``maxTxExUnits``.
EX_UNITS = (1_000_000, 500_000_000)
#: Fee slack over the computed minimum, so that only the case's own check can fail.
FEE_SLACK = 100_000
#: Collateral taken from an IsValid=False transaction with a collateral return.
COLLATERAL_TOTAL = 30_000_000

#: Reference-script sizes (native ``RequireAnyOf`` scripts, ``ns_exact``):
#: ``A * 5 + B == MAX_REF_BLOCK``; ``TA + TF == MAX_REF_TX``; ``C`` is created in a block.
REF_A = 200_000
REF_B = MAX_REF_BLOCK - 5 * REF_A  # 48_576
REF_TF = 8_197
REF_TA = MAX_REF_TX - REF_TF  # 196_603
REF_C = 12_000


# ---------------------------------------------------------------------------
# Planted outputs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Planted:
    """One output planted in the derived snapshot under :data:`PLANT_TXID`."""

    ix: int
    owner: str | None
    addr: bytes
    coin: int
    datum: bytes | None = None  # an inline datum
    script: bytes | None = None  # a native reference script

    @property
    def ref_size(self) -> int:
        return 0 if self.script is None else len(self.script)


def _planted() -> dict[int, Planted]:
    out: dict[int, Planted] = {}
    for ix in range(16):
        out[ix] = Planted(ix, f"bk{ix}", g.enterprise(f"bk{ix}"), 1_000_000_000 + ix)
    for ix in (20, 21):
        out[ix] = Planted(
            ix, None, g.script_enterprise(PLUTUS_V3_FAIL_HASH), 50_000_000, datum=g.DATUM_42
        )
    out[22] = Planted(
        22, None, g.script_enterprise(g.PLUTUS_V3_HASH), 50_000_000, datum=g.DATUM_42
    )
    refs = {30: REF_A, 31: REF_B, 32: REF_B + 1, 33: REF_B, 34: REF_TA, 35: REF_TF, 36: REF_TF + 1}
    for ix, size in refs.items():
        owner = "bk14" if ix == 33 else "bk15"
        out[ix] = Planted(
            ix, owner, g.enterprise(owner), 1_000_000_000, script=g.ns_exact(size, owner)
        )
    return out


PLANTED: Mapping[int, Planted] = _planted()


def planted_tx_out(p: Planted) -> Any:
    """The planted output as the UTxO table holds it (``mkTxOut``, Babbage/TxOut.hs:436-472)."""
    from vibe.cardano.ledger.core import tx_out as t

    datum: object = t.NO_DATUM if p.datum is None else t.InlineDatum(p.datum)
    script = None if p.script is None else t.NativeScript(p.script)
    return t.mk_tx_out(p.addr, p.coin, None, datum, script)


# ---------------------------------------------------------------------------
# The derived states
# ---------------------------------------------------------------------------


def setup_state(pv: int) -> tuple[Any, bytes, bytes]:
    """The snapshot's state with the set-up at ``pv``: ``(nes, state_bytes, tables_bytes)``."""
    from vibe.cardano.consensus.ledger.tables import InMemoryUTxOTables, iter_tables
    from vibe.cardano.consensus.shelley.snapshot_codec import (
        decode_snapshot_state,
        decode_snapshot_tables,
        encode_snapshot_state,
        encode_snapshot_tables,
    )
    from vibe.cardano.core_types import TxId, TxIn
    from vibe.tools.conformance.tx_corpus import with_accounts
    from vibe.tools.oracle import gov_vectors

    src = CHAIN / "snapshot" / START_SNAPSHOT
    data = (src / "state").read_bytes()
    with gov_vectors.account_address_codec():
        st = decode_snapshot_state(data)
        if encode_snapshot_state(st) != data:
            raise ValueError(f"{src.name}: the state file does not round-trip")
        cur = st.ledger_state.current
        sls = cur.current_state
        nes = with_accounts(gov_vectors.setup_nes(sls.shelley_ledger_state, pv))
        sls2 = dc.replace(sls, shelley_ledger_state=nes)
        ledger = dc.replace(st.ledger_state, current=dc.replace(cur, current_state=sls2))
        new = encode_snapshot_state(dc.replace(st, ledger_state=ledger))
        tdata = (src / "tables").read_bytes()
        tables = decode_snapshot_tables(st.ledger_state, tdata)
        if encode_snapshot_tables(st.ledger_state, tables) != tdata:
            raise ValueError(f"{src.name}: the tables file does not round-trip")
        entries = dict(iter_tables(tables))
        for ix, p in PLANTED.items():
            entries[TxIn(TxId(PLANT_TXID), ix)] = planted_tx_out(p)  # type: ignore[arg-type]
        tnew = encode_snapshot_tables(ledger, InMemoryUTxOTables(entries))
    return nes, new, tnew


def derive_snapshot(dst: Path, pv: int) -> Path:
    """Write the derived snapshot for ``pv`` as ``dst/pv<pv>/<START_SNAPSHOT>``; CRC recomputed.

    The LedgerDB snapshot ``meta`` checksum is the CRC-32 of the two files' CRCs as
    text (ouroboros-consensus Storage/LedgerDB/Snapshots.hs; as
    :func:`vibe.tools.conformance.tx_corpus.derive_snapshot` writes it).
    """
    src = CHAIN / "snapshot" / START_SNAPSHOT
    _, state, tables = setup_state(pv)
    out = dst / f"pv{pv}" / START_SNAPSHOT
    out.mkdir(parents=True)
    (out / "state").write_bytes(state)
    (out / "tables").write_bytes(tables)
    meta = json.loads((src / "meta").read_text())
    meta["checksum"] = zlib.crc32(f"{zlib.crc32(state)}{zlib.crc32(tables)}".encode())
    (out / "meta").write_text(json.dumps(meta))
    return out


@cache
def context() -> g.Ctx:
    """The transaction builder's :class:`~vibe.tools.conformance.tx_corpus_gen.Ctx` at the block's slot.

    Read from the PV 10 state; raises if the PV 11 state gives another (the same
    bytes are judged at both).
    """
    from vibe.cardano.ledger.core.plutus.cost_models import get_language_view
    from vibe.cardano.ledger.core.plutus.language import Language
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
    from vibe.tools.oracle import gov_vectors

    def build(pv: int) -> g.Ctx:
        nes = setup_state(pv)[0]
        pp = cur_pparams_epoch_state(nes.nes_es)
        sg = json.loads((CHAIN / "env/shelley-genesis.json").read_text())
        pools = nes.nes_es.es_l_state.ls_cert_state.pstate.ps_stake_pools
        view = get_language_view(pv, pp.cpp_cost_models, Language.PlutusV3)

        def ratio(x: Any) -> Fraction:
            for attr in ("value", "un_bounded", "ratio"):
                if hasattr(x, attr):
                    return Fraction(getattr(x, attr))
            return Fraction(str(x).split("(")[-1].rstrip(")").replace(" % ", "/"))

        ex = pp.cpp_max_tx_ex_units.un_ord_ex_units
        slot = block_slot()
        return g.Ctx(
            slot=slot,
            epoch=slot // sg["epochLength"],
            treasury=nes.nes_es.es_chain_account_state.cas_treasury.un_coin,
            fee_per_byte=pp.cpp_tx_fee_per_byte.un_coin_per_byte.un_compact_coin,
            fee_fixed=pp.cpp_tx_fee_fixed.un_compact_coin,
            coins_per_byte=pp.cpp_coins_per_u_tx_o_byte.un_coin_per_byte.un_compact_coin,
            max_tx_size=pp.cpp_max_tx_size,
            key_deposit=pp.cpp_key_deposit.un_compact_coin,
            drep_deposit=pp.cpp_d_rep_deposit.un_compact_coin,
            gov_deposit=pp.cpp_gov_action_deposit.un_compact_coin,
            pool_deposit=pp.cpp_pool_deposit.un_compact_coin,
            e_max=pp.cpp_e_max.un_epoch_interval,
            ref_cost_per_byte=ratio(pp.cpp_min_fee_ref_script_cost_per_byte),
            price_mem=ratio(pp.cpp_prices.pr_mem),
            price_steps=ratio(pp.cpp_prices.pr_steps),
            max_tx_ex=(ex.mem, ex.steps),
            collateral_percent=pp.cpp_collateral_percentage,
            p1_vrf=bytes(pools[gov_vectors.kh("p1")].sps_vrf),
            lang_view_v3=view,
        )

    c10 = build(10)
    if build(11) != c10:
        raise ValueError("the PV 10 and PV 11 states give different builder contexts")
    return c10


# ---------------------------------------------------------------------------
# Transactions
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class In:
    """An input a case spends or references: its ``TxIn`` item, coin, owner and script size."""

    txid: bytes
    ix: int
    coin: int
    owner: str | None
    ref: int = 0

    @property
    def item(self) -> Item:
        return array([bstr(self.txid), uint(self.ix)])

    @property
    def key(self) -> tuple[bytes, int]:
        return (self.txid, self.ix)


def pin(ix: int) -> In:
    p = PLANTED[ix]
    return In(PLANT_TXID, ix, p.coin, p.owner, p.ref_size)


@dataclass(frozen=True, slots=True)
class BuiltTx:
    """A built transaction: its bytes, its id and its outputs as :class:`In` (by index)."""

    cbor: bytes
    txid: bytes
    outs: tuple[In, ...]
    coll_return: In | None = None

    @property
    def body(self) -> Item:
        return parse(self.cbor).children[0]  # type: ignore[index]


def ref_script(script: bytes) -> Item:
    """``#6.24(bytes .cbor [0, native_script])``: a native reference script (Babbage ``Script``)."""
    return g.tag24(array([uint(0), parse(script)]))


@dataclass
class Spec:
    """What a case's transaction holds before balancing, the fee and signatures."""

    ins: list[In] = field(default_factory=list)
    refs: list[In] = field(default_factory=list)
    outs: list[tuple[str, int, bytes | None]] = field(default_factory=list)  # owner, coin, ref
    plutus: tuple[bytes, In] | None = None  # the script and the input it spends
    collateral: list[In] = field(default_factory=list)
    coll_return: tuple[str, bytes | None] | None = None  # owner, reference script
    is_valid: bool = True
    fields: dict[int, Item] = field(default_factory=dict)
    signers: set[str] = field(default_factory=set)
    consumed: int = 0
    produced: int = 0
    change: bool = True


def build(s: Spec, ctx: g.Ctx | None = None) -> BuiltTx:
    """Balance, fee and sign ``s`` with :func:`~vibe.tools.conformance.tx_corpus_gen.finish`."""
    import random

    ctx = ctx or context()
    ins = sorted(s.ins, key=lambda i: i.key)
    d = g.Draft(inputs=[i.item for i in ins], change=s.change, exact_fee=True, fee_delta=FEE_SLACK)
    d.change_delta = sum(i.coin for i in ins)
    d.consumed, d.produced = s.consumed, s.produced
    d.signers = {i.owner for i in ins if i.owner is not None} | set(s.signers)
    d.signers |= {c.owner for c in s.collateral if c.owner is not None}
    d.ref_size = sum(i.ref for i in ins) + sum(r.ref for r in s.refs)
    for owner, coin, script in s.outs:
        d.outputs.append(
            g.out_map(
                g.enterprise(owner),
                coin,
                script_ref=None if script is None else ref_script(script),
            )
        )
    if s.refs:
        d.fields[18] = g.set_of([r.item for r in sorted(s.refs, key=lambda r: r.key)])
    if s.plutus is not None:
        script, spent = s.plutus
        d.plutus_v3.append(script)
        idx = [i.key for i in ins].index(spent.key)
        d.exunits = EX_UNITS
        d.redeemers = cmap(
            [
                (
                    array([uint(0), uint(idx)]),
                    array([uint(0), array([uint(EX_UNITS[0]), uint(EX_UNITS[1])])]),
                )
            ]
        )
        d.integrity = True
        d.uses_v3 = True
    coll_return: In | None = None
    if s.collateral:
        d.fields[13] = g.set_of([c.item for c in sorted(s.collateral, key=lambda c: c.key)])
    if s.coll_return is not None:
        owner, script = s.coll_return
        back = sum(c.coin for c in s.collateral) - COLLATERAL_TOTAL
        d.fields[16] = g.out_map(
            g.enterprise(owner), back, script_ref=None if script is None else ref_script(script)
        )
        d.fields[17] = uint(COLLATERAL_TOTAL)
    d.fields.update(s.fields)
    d.is_valid = s.is_valid
    cbor = g.finish(d, ctx, random.Random(0))
    top = parse(cbor)
    body = top.children[0]  # type: ignore[index]
    txid = hashlib.blake2b(encode(body), digest_size=32).digest()
    outs_item = g._get(body, 1)
    assert outs_item is not None and outs_item.children is not None
    outs = []
    for i, o in enumerate(outs_item.children):
        coin, _ = g._assets_of(o)
        owner = s.outs[i][0] if i < len(s.outs) else "u0"
        script = s.outs[i][2] if i < len(s.outs) else None
        outs.append(In(txid, i, coin, owner, 0 if script is None else len(script)))
    if s.coll_return is not None:
        owner, script = s.coll_return
        back = sum(c.coin for c in s.collateral) - COLLATERAL_TOTAL
        coll_return = In(txid, len(outs), back, owner, 0 if script is None else len(script))
    return BuiltTx(cbor, txid, tuple(outs), coll_return)


def plutus_spend(
    script: bytes, spent: int, collateral: int, *, is_valid: bool, coll_return: bool = False
) -> Spec:
    """Spend planted script output ``spent`` and the key output ``collateral + 1``, key collateral."""
    s = Spec(
        ins=[pin(spent), pin(collateral + 1)],
        plutus=(script, pin(spent)),
        collateral=[pin(collateral)],
        is_valid=is_valid,
    )
    if coll_return:
        s.coll_return = (PLANTED[collateral].owner or "bk0", None)
    return s


def payment(key: int, *, refs: Sequence[int] = (), to: str = "bk0", coin: int = 5_000_000) -> Spec:
    """Planted key output ``key`` paying ``coin`` to ``to``, referencing ``refs``."""
    return Spec(ins=[pin(key)], refs=[pin(r) for r in refs], outs=[(to, coin, None)])


# ---------------------------------------------------------------------------
# The cases
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Case:
    """One block case: its transactions in body order and the block's IsValid flags."""

    name: str
    gap: str
    what: str
    txs: tuple[BuiltTx, ...]
    valid: tuple[bool, ...]


def _refs_block(extra: int) -> list[BuiltTx]:
    """Five transactions referencing ``REF_A`` and a sixth referencing output ``extra``."""
    txs = [build(payment(k, refs=[30])) for k in range(5)]
    txs.append(build(payment(5, refs=[extra])))
    return txs


def _created(script_owner: str = "bk13") -> BuiltTx:
    """A valid transaction creating an output that carries a ``REF_C``-byte reference script."""
    return build(
        Spec(ins=[pin(12)], outs=[(script_owner, 100_000_000, g.ns_exact(REF_C, script_owner))])
    )


def case_refs_created_in_block() -> Case:
    t0 = _created()
    rest = [build(payment(k, refs=[30])) for k in range(5)]
    c = t0.outs[0]
    t6 = build(Spec(ins=[pin(5)], refs=[c, pin(31)], outs=[("bk0", 5_000_000, None)]))
    return Case(
        "refs_block_created_in_block",
        "G18 blocks-body-05",
        f"tx0 creates a {REF_C}-byte reference script; txs 1-5 reference REF_A ({REF_A}); tx6 "
        f"references tx0's output and REF_B ({REF_B}). Block-start UTxO sum {MAX_REF_BLOCK}; "
        f"running-union sum {MAX_REF_BLOCK + REF_C}",
        (t0, *rest, t6),
        (True,) * 7,
    )


def case_refs_collateral_return() -> Case:
    s0 = plutus_spend(PLUTUS_V3_FAIL, 20, 10, is_valid=False, coll_return=True)
    s0.coll_return = ("bk10", g.ns_exact(REF_C, "bk10"))
    t0 = build(s0)
    assert t0.coll_return is not None
    rest = [build(payment(k, refs=[30])) for k in range(5)]
    t6 = build(Spec(ins=[pin(5)], refs=[t0.coll_return, pin(31)], outs=[("bk0", 5_000_000, None)]))
    return Case(
        "refs_block_collateral_return",
        "G18 blocks-body-05",
        f"tx0 is IsValid=False (failing PlutusV3) with a collateral return carrying a {REF_C}-byte "
        "reference script; txs 1-5 reference REF_A; tx6 references the collateral return and "
        f"REF_B. Block-start sum {MAX_REF_BLOCK}; running-union (collOuts) sum "
        f"{MAX_REF_BLOCK + REF_C}",
        (t0, *rest, t6),
        (False,) + (True,) * 6,
    )


def case_refs_spent_still_counted() -> Case:
    t0 = build(Spec(ins=[pin(33)], outs=[("bk0", 5_000_000, None)]))
    rest = [build(payment(k, refs=[30])) for k in range(5)]
    t6 = build(Spec(ins=[pin(5)], refs=[pin(33)], outs=[("bk0", 5_000_000, None)]))
    return Case(
        "refs_block_spent_still_counted",
        "G18 blocks-body-05",
        f"tx0 spends planted output 33 (a {REF_B}-byte reference script); txs 1-5 reference "
        "REF_A; tx6 references the spent output 33 (BadInputsUTxO). Sum with output 33 "
        f"counted twice {MAX_REF_BLOCK + REF_B}; once {MAX_REF_BLOCK}",
        (t0, *rest, t6),
        (True,) * 7,
    )


def case_tx_refs_created_in_block() -> Case:
    t0 = _created()
    t1 = build(Spec(ins=[pin(5)], refs=[pin(34), t0.outs[0]], outs=[("bk0", 5_000_000, None)]))
    return Case(
        "tx_refs_over_created_in_block",
        "G13 tx-utxo-53 blocks-body-22",
        f"tx0 creates a {REF_C}-byte reference script; tx1 references REF_TA ({REF_TA}) and it: "
        f"{REF_TA + REF_C} bytes against the UTxO after tx0, {REF_TA} against the block start",
        (t0, t1),
        (True, True),
    )


def _x2(**parts: bool) -> Spec:
    """An IsValid=False PlutusV3 spend whose LEDGER-only checks would fail (``parts`` says which)."""
    ctx = context()
    s = plutus_spend(PLUTUS_V3_FAIL, 21, 6, is_valid=False)
    if parts.get("withdrawal"):
        s.fields[5] = cmap([(bstr(g.reward_account("bk3")), uint(0))])
        s.signers.add("bk3")
    if parts.get("treasury"):
        s.fields[21] = uint(ctx.treasury + 1)
    if parts.get("cert"):
        s.fields[4] = g.set_of([array([uint(9), g.kcred("bk4"), g.DREP_ABSTAIN])])
        s.signers.add("bk4")
    if parts.get("vote"):
        s.fields[19] = cmap(
            [
                (
                    array([uint(2), bstr(g.kh("bk5"))]),
                    cmap([(g.gaid(0), array([uint(1), g.simple(0xF6)]))]),
                )
            ]
        )
        s.signers.add("bk5")
    if parts.get("proposal"):
        s.fields[20] = g.set_of(
            [
                array(
                    [
                        uint(ctx.gov_deposit),
                        bstr(g.reward_account("bk6")),
                        array([uint(6)]),
                        array([text("https://vibe-node.invalid/m7.0.11g"), bstr(bytes(32))]),
                    ]
                )
            ]
        )
        s.produced += ctx.gov_deposit
    if parts.get("refs"):
        s.refs = [pin(34), pin(36)]
    return s


X2_PARTS = ("withdrawal", "treasury", "cert", "vote", "proposal", "refs")
X2_WHAT = {
    "withdrawal": "withdraws 0 from the unregistered account bk3 (ConwayWithdrawalsMissingAccounts)",
    "treasury": "states the treasury plus one (ConwayTreasuryValueMismatch)",
    "cert": "vote-delegates the unregistered credential bk4 (CERTS)",
    "vote": "votes on G0 as the unregistered DRep bk5 (GOV)",
    "proposal": "proposes an info action returning to the unregistered account bk6 (GOV)",
    "refs": f"references {REF_TA + REF_TF + 1} bytes of scripts (ConwayTxRefScriptsSizeTooBig)",
}


def _x2_case(part: str | None) -> Case:
    parts = {p: True for p in X2_PARTS} if part is None else {part: True}
    t0 = build(_x2(**parts))
    name = "x2_all" if part is None else f"x2_{part}"
    what = "; ".join(X2_WHAT[p] for p in parts)
    return Case(
        name,
        "G13 blocks-body-20 tx-certs-gov-X2",
        f"one IsValid=False PlutusV3 spend (failing script, key collateral) that {what}",
        (t0,),
        (False,),
    )


def case_x2_control_valid() -> Case:
    s = _x2(**{p: True for p in X2_PARTS})
    s.plutus = (g.PLUTUS_V3, pin(22))
    s.ins = [pin(22), pin(7)]
    s.is_valid = True
    return Case(
        "x2_control_valid",
        "G13 blocks-body-20",
        "x2_all's body flagged IsValid=True, spending the succeeding PlutusV3 output instead, "
        "so LEDGER runs every skipped check",
        (build(s),),
        (True,),
    )


def case_mempool_only_unelected_cc() -> Case:
    s = payment(8)
    s.fields[19] = cmap(
        [
            (
                array([uint(0), bstr(g.kh("h3"))]),
                cmap([(g.gaid(0), array([uint(1), g.simple(0xF6)]))]),
            )
        ]
    )
    s.signers.add("h3")
    return Case(
        "mempool_only_unelected_cc_vote",
        "G13 blocks-body-25",
        "a payment with a vote on G0 by h3, the hot key of the non-member c3 "
        "(MEMPOOL's ConwayMempoolFailure before PV 11, GOV's check from PV 11)",
        (build(s),),
        (True,),
    )


def case_mempool_only_all_spent() -> Case:
    t0 = build(payment(9))
    t1 = build(payment(9, coin=6_000_000))
    return Case(
        "mempool_only_all_inputs_spent",
        "G13 blocks-body-25",
        "tx1 spends only planted output 9, which tx0 spent (MEMPOOL's 'All inputs are spent' "
        "never runs for a block)",
        (t0, t1),
        (True, True),
    )


def case_input_set_empty() -> Case:
    import random

    # w1's whole reward balance (tx_corpus.ACCOUNTS) pays one output and the fee
    d = g.Draft(inputs=[], change=False, fee=1_000_000)
    d.signers = {"w1"}
    d.outputs.append(g.out_map(g.enterprise("bk0"), 4_000_000))
    d.fields[5] = cmap([(bstr(g.reward_account("w1")), uint(5_000_000))])
    cbor = g.finish(d, context(), random.Random(0))
    txid = hashlib.blake2b(encode(parse(cbor).children[0]), digest_size=32).digest()  # type: ignore[index]
    return Case(
        "input_set_empty",
        "G13 tx-utxo-05",
        "no spend inputs; w1 withdraws its 5,000,000 reward balance, pays 4,000,000 to bk0 "
        "and 1,000,000 in fee",
        (BuiltTx(cbor, txid, (In(txid, 0, 4_000_000, "bk0"),)),),
        (True,),
    )


def _invalid_with_return() -> BuiltTx:
    t = build(plutus_spend(PLUTUS_V3_FAIL, 20, 1, is_valid=False, coll_return=True))
    assert t.coll_return is not None
    return t


def case_same_block(which: str) -> Case:
    t0 = _invalid_with_return()
    assert t0.coll_return is not None
    spend = {
        "collateral_return": (t0.coll_return, "the collateral return TxIn (txid, #outputs)"),
        "invalid_output": (t0.outs[0], "the IsValid=False transaction's regular output 0"),
        "collateral_input": (pin(1), "the IsValid=False transaction's collateral input"),
        "invalid_input": (pin(2), "the IsValid=False transaction's regular key input"),
    }[which]
    t1 = build(Spec(ins=[spend[0]], outs=[("bk0", 5_000_000, None)]))
    return Case(
        f"same_block_{which}",
        "G13 blocks-body-27",
        "tx0 is IsValid=False (failing PlutusV3, collateral from bk1 with a return); tx1 spends "
        + spend[1],
        (t0, t1),
        (False, True),
    )


def case_flag(which: str) -> Case:
    if which == "valid_script_fails":
        t = build(plutus_spend(PLUTUS_V3_FAIL, 20, 3, is_valid=True))
        flags, what = (True,), "a failing PlutusV3 spend flagged IsValid=True"
    elif which == "invalid_script_passes":
        t = build(plutus_spend(g.PLUTUS_V3, 22, 3, is_valid=False))
        flags, what = (False,), "a succeeding PlutusV3 spend flagged IsValid=False"
    elif which == "invalid_no_scripts":
        t = build(payment(3))
        flags, what = (False,), "a key payment without scripts flagged IsValid=False"
    elif which == "invalid_script_fails":
        t = build(plutus_spend(PLUTUS_V3_FAIL, 20, 3, is_valid=False))
        flags, what = (False,), "a failing PlutusV3 spend flagged IsValid=False (the control)"
    else:
        raise KeyError(which)
    return Case(f"flag_{which}", "G13 blocks-body-28/29", what, (t,), flags)


def _case_list() -> list[Callable[[], Case]]:
    def refs(name: str, extra: int, what: str) -> Callable[[], Case]:
        return lambda: Case(
            name, "G18 blocks-body-05", what, tuple(_refs_block(extra)), (True,) * 6
        )

    def tx_refs(name: str, extra: int, what: str) -> Callable[[], Case]:
        return lambda: Case(
            name,
            "G13 tx-utxo-53 blocks-body-22",
            what,
            (build(payment(5, refs=[34, extra])),),
            (True,),
        )

    return [
        lambda: Case(
            "control_empty_body",
            "control",
            "block 68 itself: an empty body, the header re-signed unchanged (its own bytes)",
            (),
            (),
        ),
        lambda: Case(
            "control_payment",
            "control",
            "one key payment from a planted output: the derived state's outputs are spendable",
            (build(payment(13)),),
            (True,),
        ),
        refs(
            "refs_block_at_limit",
            31,
            f"five txs reference REF_A ({REF_A}), a sixth REF_B ({REF_B}): {MAX_REF_BLOCK} bytes",
        ),
        refs(
            "refs_block_over_by_one",
            32,
            f"five txs reference REF_A ({REF_A}), a sixth REF_B + 1: {MAX_REF_BLOCK + 1} bytes",
        ),
        case_refs_created_in_block,
        case_refs_collateral_return,
        case_refs_spent_still_counted,
        tx_refs("tx_refs_at_limit", 35, f"one tx references REF_TA + REF_TF: {MAX_REF_TX} bytes"),
        tx_refs(
            "tx_refs_over_by_one",
            36,
            f"one tx references REF_TA + REF_TF + 1: {MAX_REF_TX + 1} bytes",
        ),
        case_tx_refs_created_in_block,
        *[(lambda p=p: _x2_case(p)) for p in X2_PARTS],
        lambda: _x2_case(None),
        case_x2_control_valid,
        case_mempool_only_unelected_cc,
        case_mempool_only_all_spent,
        case_input_set_empty,
        *[
            (lambda w=w: case_same_block(w))
            for w in ("collateral_return", "invalid_output", "collateral_input", "invalid_input")
        ],
        *[
            (lambda w=w: case_flag(w))
            for w in (
                "invalid_script_fails",
                "valid_script_fails",
                "invalid_script_passes",
                "invalid_no_scripts",
            )
        ],
    ]


@cache
def cases() -> tuple[Case, ...]:
    out = tuple(f() for f in _case_list())
    names = [c.name for c in out]
    if len(set(names)) != len(names):
        raise ValueError("duplicate case names")
    return out


# ---------------------------------------------------------------------------
# Blocks
# ---------------------------------------------------------------------------


@cache
def resign_chain() -> Any:
    from vibe.tools.conformance.resign import ResignChain

    return ResignChain(CHAIN)


def block_slot() -> int:
    return int(resign_chain().blocks[BLOCK_INDEX].slot)


def body_segments(c: Case) -> tuple[bytes, bytes, bytes, bytes]:
    """The four body segments: ``AlonzoBlockBody``'s bodies, witnesses, aux map, invalid indices.

    Each transaction's body, witness set and auxiliary data keep their bytes
    (``txSeqBlockBodyL``'s segments, Alonzo/BlockBody/Internal.hs:126-160); the
    invalid indices are the case's flags, a definite list of ``Int``.
    """
    if len(c.txs) != len(c.valid):
        raise ValueError(f"{c.name}: {len(c.txs)} transactions, {len(c.valid)} flags")
    bodies, wits, aux = [], [], []
    for i, t in enumerate(c.txs):
        top = parse(t.cbor)
        assert top.children is not None
        bodies.append(top.children[0])
        wits.append(top.children[1])
        a = top.children[3]
        if not (a.major == 7 and a.arg == 22):
            aux.append((uint(i), a))
    invalid = [uint(i) for i, v in enumerate(c.valid) if not v]
    return (
        encode(array(bodies)),
        encode(array(wits)),
        encode(cmap(aux)),
        encode(array(invalid)),
    )


def resign_block(c: Case) -> bytes:
    """Block :data:`BLOCK_INDEX` with ``c``'s body and its header forged again over it.

    The honest forge inputs (:func:`~vibe.tools.conformance.resign.forge_of`) with
    ``hbBodySize`` (the segments' total length, Alonzo/BlockBody/Internal.hs:104,182-187)
    and ``hbBodyHash`` (``hashAlonzoSegWits``) replaced, KES-signed by the block's pool.
    """
    from vibe.cardano.ledger.eras.alonzo.block_body import hash_alonzo_seg_wits
    from vibe.tools.conformance.resign import (
        decode_praos_header,
        forge_header,
        forge_of,
        header_bytes,
    )

    rc = resign_chain()
    b = rc.blocks[BLOCK_INDEX]
    if b.raw[b.header_offset + b.header_size :] != b.body:
        raise ValueError("the block's body does not follow its header")
    segs = body_segments(c)
    honest = forge_of(decode_praos_header(b.header), rc.signer, rc.nonce_at(b.slot))
    forge = dc.replace(
        honest, body_size=sum(len(s) for s in segs), body_hash=bytes(hash_alonzo_seg_wits(*segs))
    )
    header = header_bytes(forge_header(forge, rc.signer))
    return b.raw[: b.header_offset] + header + b"".join(segs)


# ---------------------------------------------------------------------------
# Inputs and Haskell's answers
# ---------------------------------------------------------------------------


def _sources() -> dict[str, str]:
    from vibe.tools.conformance import resign, tx_corpus, tx_corpus_gen
    from vibe.tools.oracle import gov_vectors

    return {
        (NAME if m is sys.modules[__name__] else m.__name__): hashlib.sha256(
            Path(m.__file__).read_bytes()  # type: ignore[arg-type]
        ).hexdigest()
        for m in (sys.modules[__name__], tx_corpus_gen, tx_corpus, resign, gov_vectors)
    }


def inputs() -> tuple[dict[str, bytes], dict[str, Any]]:
    """The oracle's input files (``blocks/<case>.cbor``) and the manifest. No oracle."""
    rc = resign_chain()
    b = rc.blocks[BLOCK_INDEX]
    files: dict[str, bytes] = {}
    rows = []
    for c in cases():
        raw = resign_block(c)
        files[f"blocks/{c.name}.cbor"] = raw
        rows.append(
            {
                "case": c.name,
                "gap": c.gap,
                "what": c.what,
                "block": f"blocks/{c.name}.cbor",
                "block_sha256": hashlib.sha256(raw).hexdigest(),
                "txids": [t.txid.hex() for t in c.txs],
                "is_valid": list(c.valid),
                "pvs": list(PVS),
            }
        )
    states = {}
    for pv in PVS:
        _, st, tb = setup_state(pv)
        states[f"pv{pv}"] = {
            "derived_from": f"{CHAIN.relative_to(REPO)}/snapshot/{START_SNAPSHOT}",
            "edits": f"gov_vectors.setup_nes(pv={pv}) + tx_corpus.with_accounts + "
            f"{len(PLANTED)} planted outputs under {PLANT_TXID.hex()}",
            "state_sha256": hashlib.sha256(st).hexdigest(),
            "tables_sha256": hashlib.sha256(tb).hexdigest(),
        }
    manifest = {
        "module": MODULE,
        "generator": {
            "module": NAME,
            "version": GENERATOR_VERSION,
            "sources_sha256": _sources(),
        },
        "chain": CHAIN.name,
        "parent": {"index": BLOCK_INDEX - 1, "snapshot": START_SNAPSHOT},
        "block": {
            "index": BLOCK_INDEX,
            "slot": b.slot,
            "original_sha256": hashlib.sha256(b.raw).hexdigest(),
        },
        "states": states,
        "oracle": {
            "image": IMAGE,
            "op": "apply_block",
            "mode": "validate",
            "digests": True,
            "freeze": f"python -m {NAME} --freeze",
        },
        "expected": "none: every verdict comes from the oracle (verdicts.jsonl, written by --freeze)",
        "cases": rows,
    }
    return files, manifest


def write_inputs() -> int:
    files, manifest = inputs()
    if BLOCKS.exists():
        shutil.rmtree(BLOCKS)
    for name, data in files.items():
        (OUT / name).parent.mkdir(parents=True, exist_ok=True)
        (OUT / name).write_bytes(data)
    MANIFEST.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return len(files)


def load_manifest() -> dict[str, Any]:
    return json.loads(MANIFEST.read_text())


def compute(image: str, work: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Every case at every PV through the oracle's ``apply_block`` on the derived state."""
    from vibe.tools.oracle.block_vectors import verdict_of
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle

    manifest = load_manifest()
    snaps = {pv: derive_snapshot(work, pv) for pv in PVS}
    cfg = str((CHAIN / "env/configuration.yaml").resolve())
    rows: list[dict[str, Any]] = []
    with SubprocessLedgerOracle(
        image=image, mounts=[str(CHAIN.resolve()), str(work.resolve())]
    ) as oracle:
        for pv in PVS:
            sid = oracle.load_snapshot(str(snaps[pv].resolve()), cfg)
            for c in manifest["cases"]:
                raw = (OUT / c["block"]).read_bytes()
                if hashlib.sha256(raw).hexdigest() != c["block_sha256"]:
                    raise ValueError(f"{c['case']}: the block is not the manifest's")
                a = oracle.apply_block_detailed(sid, raw, "validate", digests=True)
                if a["accepted"]:
                    oracle.drop_state(str(a["state"]))
                v = verdict_of(a)
                rows.append({"case": c["case"], "pv": pv, **_verdict_json(v)})
            oracle.drop_state(sid)
        iid = oracle.image_id
        target = oracle.version().get("target")
    meta = {
        "module": MODULE,
        "manifest_sha256": hashlib.sha256(MANIFEST.read_bytes()).hexdigest(),
        "oracle": {"image_id": iid, "target": target},
        "cases": len(manifest["cases"]),
        "verdicts": len(rows),
        "covers": ["verdicts.jsonl"],
        "check": f"python -m {NAME} --check",
    }
    return rows, meta


def _verdict_json(v: Any) -> dict[str, Any]:
    return {
        "accepted": v.accepted,
        "stage": v.stage,
        "err_path": list(v.err_path),
        "err_text": v.err_text,
        "tip_slot": v.tip_slot,
        "tip_hash": v.tip_hash,
        "block_no": v.block_no,
        "digests": dict(v.digests),
    }


def load_verdicts() -> list[dict[str, Any]]:
    """Haskell's frozen answers (``[]`` before the freeze)."""
    if not VERDICTS.exists():
        return []
    return [json.loads(x) for x in VERDICTS.read_text().splitlines() if x]


def haskell_verdict(row: Mapping[str, Any]) -> Any:
    from vibe.tools.conformance.blockdiff import HaskellVerdict

    return HaskellVerdict(
        accepted=row["accepted"],
        stage=row.get("stage"),
        err_path=tuple(row.get("err_path") or ()),
        err_text=row.get("err_text"),
        tip_slot=row.get("tip_slot"),
        tip_hash=row.get("tip_hash"),
        block_no=row.get("block_no"),
        digests=row.get("digests") or {},
    )


def render(rows: Sequence[Mapping[str, Any]]) -> str:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    grp = p.add_mutually_exclusive_group(required=True)
    grp.add_argument("--write", action="store_true", help="write the oracle's inputs (no oracle)")
    grp.add_argument("--freeze", action="store_true")
    grp.add_argument("--check", action="store_true")
    p.add_argument("--image", default=IMAGE)
    args = p.parse_args(argv)
    if args.write:
        n = write_inputs()
        print(f"wrote {n} blocks and {MANIFEST.relative_to(REPO)}")
        return 0
    files, manifest = inputs()
    stale = [n for n, b in files.items() if not (OUT / n).exists() or (OUT / n).read_bytes() != b]
    if stale or json.loads(MANIFEST.read_text())["cases"] != manifest["cases"]:
        print("the committed inputs are not this generator's: run --write", file=sys.stderr)
        return 1
    from vibe.tools.oracle.ledger import require_freezable

    work = Path(tempfile.mkdtemp(prefix="vibe-m7011g-"))
    try:
        rows, meta = compute(args.image, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if args.freeze:
        require_freezable(meta["oracle"]["image_id"])
        VERDICTS.write_text(render(rows))
        META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
        print(f"froze {len(rows)} verdicts with {meta['oracle']['image_id']}")
        return 0
    if render(rows) != VERDICTS.read_text():
        print("the verdicts differ from the frozen ones", file=sys.stderr)
        return 1
    print(f"{len(rows)} verdicts match")
    return 0


if __name__ == "__main__":
    sys.exit(main())
