"""Conway's BBODY rule, its LEDGERS sub-rule and the block API of Shelley/API/Validation.hs (m7.4.22).

Haskell sources (cardano-ledger 8af7a3a9):

* ``Cardano.Ledger.Conway.Rules.Bbody`` (Conway/Rules/Bbody.hs): the failure ADT and
  its CBOR (106-145), the STS (250-286), the prelude (288-330),
  ``totalRefScriptSizeInBlock`` (371-384);
* ``Cardano.Ledger.Alonzo.Rules.Bbody`` (Alonzo/Rules/Bbody.hs): ``TooManyExUnits``
  (65-68, 138-143), ``bbodyTransition`` (177-217);
* ``Cardano.Ledger.Shelley.Rules.Bbody`` (Shelley/Rules/Bbody.hs): the body size and
  hash checks (250-295);
* ``Cardano.Ledger.Shelley.API.Validation`` (Shelley/API/Validation.hs): ``applyBlock*``;
* ``Cardano.Ledger.Chain`` (Chain.hs): ``chainChecks``.

The Imp ``BbodySpec`` cases, transcribed (cardano-ledger 8af7a3a9, testlib paths under
vendor/cardano-ledger/eras/<era>/impl/testlib/Test/Cardano/Ledger/<Era>/Imp/):

* Shelley BbodySpec.hs:28-41 ``WrongBlockBodySizeBBODY`` and :43-56
  ``InvalidBodyHashBBODY`` (the header lens changed, the body kept):
  :func:`test_wrong_body_size`, :func:`test_invalid_body_hash`;
* Shelley BbodySpec.hs:58-69 ``LedgersFailure`` (the transactions twice over): the order
  of the failures with a stub LEDGER here (:func:`test_ledgers_folds_every_transaction_in_order`),
  and with the real LEDGERS against the 11.2.4 oracle's ``apply_block`` in
  tests/conformance/differential/block/test_bbody_cases.py (``double_spend``);
* Alonzo BbodySpec.hs:94-122 ``enforces ppMaxBlockExUnits``: :func:`test_too_many_ex_units`,
  and against the oracle in test_bbody_cases.py (``ex_units_*``); Alonzo BbodySpec.hs:49-91
  ``succeeds with eight Plutus scripts`` (it runs at Conway for PlutusV1 to V3;
  ``disableInConformanceIt`` only drops the conformance hook): spending, minting,
  withdrawing and certifying redeemers, passing and failing, in one block through the
  real BBODY and LEDGERS, :func:`test_alonzo_bbody_succeeds_with_eight_plutus_scripts`;
* Conway BbodySpec.hs:43-84 ``BodyRefScriptsSizeTooBig``:
  :func:`test_body_ref_scripts_size_too_big`; :86-120 ``BodyRefScriptsSizeTooBig with
  reference scripts in the same block`` (PV 11 on):
  :func:`test_body_ref_scripts_size_too_big_with_reference_scripts_in_the_same_block`;
  :122-190 ``totalRefScriptSizeInBlock``:
  :func:`test_total_ref_script_size_counts_same_block_outputs_from_pv11`; :195-240 ``Use
  a reference script in a collateral output``:
  :func:`test_total_ref_script_size_collateral_return_of_a_phase2_invalid_tx` (the last
  two over synthetic transactions, as the function reads only inputs, outputs,
  collateral return and the validity flag).

Blocks and states come from the frozen 11.2.4 devnet chain
(tests/conformance/vectors/block); the transactions with redeemers from its foreign
body.
"""

from __future__ import annotations

import dataclasses
import json
from collections import Counter
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Version
from vibe.cardano.consensus.blockchain_time import SlotLength
from vibe.cardano.consensus.hardfork.history.epoch_info import FixedEpochInfo
from vibe.cardano.core_types import TxId, TxIn, TxOut
from vibe.cardano.ledger.core.base_types import Mismatch, Network, ProtVer
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, OrdExUnits
from vibe.cardano.ledger.core.slot import is_overlay_slot, slot_to_epoch_boundary
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.eras.alonzo.rules import bbody as alonzo
from vibe.cardano.ledger.eras.alonzo.tx import get_total_ex_units
from vibe.cardano.ledger.eras.block import (
    Block,
    PraosBbodySignal,
    block_issuer_block_header,
    decode_block,
    slot_no_block_header,
)
from vibe.cardano.ledger.eras.conway.rules import bbody as conway
from vibe.cardano.ledger.eras.shelley.api import validation as v
from vibe.cardano.ledger.eras.shelley.block_body import incr_blocks
from vibe.cardano.ledger.eras.shelley.rules import bbody as shelley
from vibe.cardano.ledger.eras.shelley.rules.bbody import BbodyEnv, BbodyState
from vibe.cardano.ledger.eras.shelley.rules.ledgers import (
    LedgerFailure,
    ShelleyLedgersEnv,
    make_ledgers,
)
from vibe.cardano.ledger.small_steps import (
    GLOBAL_ASSERTION_POLICY,
    STS,
    TRC,
    VALIDATE_ALL,
    VALIDATE_NONE,
    ApplySTSOpts,
    EventPolicy,
    Rule,
    apply_sts_opts_result,
)
from vibe.cardano.protocol.praos.header import mk_header

ROOT = Path(__file__).resolve().parents[6]
CHAIN = ROOT / "tests/conformance/vectors/block/devnet-conway-chain"
_DISCARD = EventPolicy.EVENT_POLICY_DISCARD


def _ledger_block(raw: bytes) -> Block:
    def dec(d: Any) -> Block:
        d.decode_list_len_or_indef()
        assert d.decode_word() == 7  # Conway in the Cardano block's era tag
        return decode_block(d, "Conway")

    return decode_full(Version(9), "CardanoBlock", dec, raw)


@pytest.fixture(scope="module")
def blocks() -> list[Block]:
    from vibe.tools.conformance.blockdiff import read_immutable

    return [_ledger_block(b.raw) for b in read_immutable(CHAIN / "immutable")]


@pytest.fixture(scope="module")
def sink() -> Any:
    from vibe.tools.conformance.blockdiff import LibraryExtLedgerSink

    return LibraryExtLedgerSink(CHAIN / "env/configuration.yaml")


def _nes(sink: Any, i: int) -> Any:
    listed = json.loads((CHAIN / "chain.json").read_text())
    st = sink.load(CHAIN / "snapshot" / listed["snapshots"][i]["snapshot"])
    return st.ledger_state.current.current_state.shelley_ledger_state


@pytest.fixture(scope="module")
def nes0(sink: Any) -> Any:
    return _nes(sink, 0)


@pytest.fixture(scope="module")
def globals_(sink: Any) -> Any:
    """The Conway era's ``Globals`` with the devnet's fixed 500-slot epochs."""
    era = sink._ext_cfg().top_level_config.ledger.per_era[6]
    g = era.shelley_ledger_config.shelley_ledger_globals
    assert g.network_id == Network.TESTNET
    return dataclasses.replace(g, epoch_info=FixedEpochInfo(500, SlotLength(Fraction(1, 10))))


@pytest.fixture(scope="module")
def foreign_block(blocks: list[Block]) -> Block:
    """The chain's block 1 with the foreign body (real Conway transactions with redeemers)."""
    from vibe.cardano.ledger.eras.alonzo.block_body import decode_alonzo_block_body

    raw = (CHAIN / "foreign-body.cbor").read_bytes()
    body = decode_full(Version(9), "BlockBody", decode_alonzo_block_body, raw)
    return dataclasses.replace(blocks[1], block_body=body)


def _with_header(blk: Block, **changes: Any) -> Block:
    """``withTxsInModifiedFailingBlockM``: change the header body, keep the block body."""
    h = blk.block_header
    return dataclasses.replace(
        blk, block_header=mk_header(dataclasses.replace(h.body, **changes), h.sig)
    )


def _pp(nes: Any) -> Any:
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state

    return cur_pparams_epoch_state(nes.nes_es)


# ---------------------------------------------------------------------------
# CBOR of the failures (Conway/Rules/Bbody.hs:132-145, Alonzo:138-143, Shelley:142-152)
# ---------------------------------------------------------------------------

H1, H2 = bytes(range(32)), bytes(range(32, 64))


class _Inner:
    """A LEDGER failure stand-in whose CBOR is ``0xf6``."""

    def enc_cbor(self, e: Any) -> None:
        e.encode_null()


EX = Mismatch(OrdExUnits(ExUnits(1, 2)), OrdExUnits(ExUnits(3, 4)))


@pytest.mark.parametrize(
    ("failure", "hex_"),
    [
        (conway.WrongBlockBodySizeBBODY(Mismatch(5, 4)), "830005" + "04"),
        (
            conway.InvalidBodyHashBBODY(Mismatch(H1, H2)),
            "8301" + "5820" + H1.hex() + "5820" + H2.hex(),
        ),
        (conway.LedgersFailure(LedgerFailure(_Inner())), "8202f6"),
        (conway.TooManyExUnits(EX), "8303" + "820102" + "820304"),
        (
            conway.BodyRefScriptsSizeTooBig(Mismatch(2_000_000, 1 << 20)),
            "8304" + "1a001e8480" + "1a00100000",
        ),
        (conway.HeaderProtVerTooHigh(Mismatch(12, 11)), "8205" + "820c0b"),
    ],
    ids=lambda x: type(x).__name__ if not isinstance(x, str) else "",
)
def test_conway_bbody_pred_failure_cbor(failure: Any, hex_: str) -> None:
    """``Sum tag !> ToGroup mm`` inlines the mismatch; ``To mm`` writes its record."""
    assert conway.conway_bbody_pred_failure_to_cbor(failure).hex() == hex_


def test_alonzo_and_shelley_cbor() -> None:
    enc = conway.conway_bbody_pred_failure_to_cbor
    assert enc(alonzo.TooManyExUnits(EX)).hex() == "8201" + "82" + "820102" + "820304"
    assert (
        enc(
            alonzo.ShelleyInAlonzoBbodyPredFailure(shelley.WrongBlockBodySizeBBODY(Mismatch(5, 4)))
        ).hex()
        == "8200" + "830005" + "04"
    )
    assert enc(shelley.LedgersFailure(LedgerFailure(_Inner()))).hex() == "8202f6"


def test_injections_keep_the_constructor() -> None:
    """``shelleyToConwayBbodyPredFailure`` / ``alonzoToConwayBbodyPredFailure`` (C:231-248)."""
    m = Mismatch(5, 4)
    assert conway.shelley_to_conway_bbody_pred_failure(
        shelley.WrongBlockBodySizeBBODY(m)
    ) == conway.WrongBlockBodySizeBBODY(m)
    assert conway.shelley_to_conway_bbody_pred_failure(
        shelley.InvalidBodyHashBBODY(Mismatch(H1, H2))
    ) == conway.InvalidBodyHashBBODY(Mismatch(H1, H2))
    assert conway.shelley_to_conway_bbody_pred_failure(
        shelley.LedgersFailure("x")
    ) == conway.LedgersFailure("x")
    assert conway.alonzo_to_conway_bbody_pred_failure(
        alonzo.TooManyExUnits(EX)
    ) == conway.TooManyExUnits(EX)
    assert conway.alonzo_to_conway_bbody_pred_failure(
        alonzo.ShelleyInAlonzoBbodyPredFailure(shelley.WrongBlockBodySizeBBODY(m))
    ) == conway.WrongBlockBodySizeBBODY(m)
    with pytest.raises(TypeError):
        conway.shelley_to_conway_bbody_pred_failure(conway.TooManyExUnits(EX))


# ---------------------------------------------------------------------------
# Slot arithmetic and incrBlocks
# ---------------------------------------------------------------------------


def test_slot_to_epoch_boundary() -> None:
    g = SimpleNamespace(epoch_info=FixedEpochInfo(500, SlotLength(Fraction(1))))
    assert slot_to_epoch_boundary(g, 0) == (0, 0)
    assert slot_to_epoch_boundary(g, 499) == (0, 0)
    assert slot_to_epoch_boundary(g, 500) == (500, 1)
    assert slot_to_epoch_boundary(g, 1293) == (1000, 2)


def test_is_overlay_slot() -> None:
    """``ceiling (s * d) < ceiling ((s + 1) * d)`` (Slot.hs:117-130)."""
    assert not any(is_overlay_slot(0, Fraction(0), s) for s in range(50))
    assert all(is_overlay_slot(100, Fraction(1), s) for s in range(100, 150))
    half = [is_overlay_slot(0, Fraction(1, 2), s) for s in range(6)]
    assert half == [True, False, True, False, True, False]


def test_incr_blocks(blocks: list[Block]) -> None:
    """``incrBlocks``: with ``d = 0`` every block counts for its issuer; an overlay slot never."""
    from vibe.cardano.ledger.core.base_types import BlocksMade

    blk = blocks[3]
    k = block_issuer_block_header(blk)
    assert len(k) == 28
    one = incr_blocks(blk, 0, Fraction(0), BlocksMade({}))
    assert dict(one.un_blocks_made) == {k: 1}
    assert dict(incr_blocks(blk, 0, Fraction(0), one).un_blocks_made) == {k: 2}
    assert incr_blocks(blk, 0, Fraction(1), one) == one


# ---------------------------------------------------------------------------
# getTotalExUnits
# ---------------------------------------------------------------------------


def test_get_total_ex_units_of_the_foreign_transactions(foreign_block: Block) -> None:
    txs = conway.tx_seq_block_body(foreign_block.block_body)
    assert txs
    totals = [get_total_ex_units(tx.wits) for tx in txs]
    assert any(t != ExUnits(0, 0) for t in totals)
    for tx, t in zip(txs, totals, strict=True):
        red = tx.wits.redeemer
        if red is None:
            assert t == ExUnits(0, 0)


def test_get_total_ex_units_list_form_last_duplicate_wins() -> None:
    """The array form is decoded with ``Map.fromList``: a repeated purpose keeps the last."""

    def red(tag: int, ix: int, mem: int, steps: int) -> SimpleNamespace:
        return SimpleNamespace(tag=tag, index=ix, ex_units=SimpleNamespace(mem=mem, steps=steps))

    wits = SimpleNamespace(redeemer=[red(0, 0, 10, 100), red(0, 0, 1, 2), red(1, 0, 5, 7)])
    assert get_total_ex_units(wits) == ExUnits(6, 9)
    assert get_total_ex_units(SimpleNamespace(redeemer=None)) == ExUnits(0, 0)


# ---------------------------------------------------------------------------
# totalRefScriptSizeInBlock (C:371-384), Conway/Imp/BbodySpec.hs
# ---------------------------------------------------------------------------


def _txin(n: int, ix: int) -> TxIn:
    return TxIn(TxId(bytes([n]) * 32), ix)


def _head(major: int, n: int) -> bytes:
    """A CBOR item head: major type ``major`` with argument ``n``."""
    if n < 24:
        return bytes([major << 5 | n])
    for ai, width in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * width):
            return bytes([major << 5 | ai]) + n.to_bytes(width, "big")
    raise ValueError(n)


def _bstr(b: bytes) -> bytes:
    return _head(2, len(b)) + b


#: An enterprise testnet address (header 0x61) of the all-zero key hash.
_ADDR = _bstr(b"\x61" + bytes(28))


def _out(size: int | None) -> TxOut:
    """A wire output whose PlutusV3 reference script is ``size`` bytes (none for ``None``).

    Decoded from its Babbage map form (``{0: address, 1: coin, 3: #6.24(script)}``,
    the script ``[3, bytes]``), so the fork keeps its original bytes. The block's own
    outputs reach the fold through ``txouts``/``collOuts`` as in-state compact outputs;
    :func:`_size` reads either form.
    """
    fields = [(0, _ADDR), (1, _head(0, 2_000_000))]
    if size is not None:
        script = _head(4, 2) + _head(0, 3) + _bstr(bytes(size))
        fields.append((3, _head(6, 24) + _bstr(script)))
    return TxOut.from_cbor(_head(5, len(fields)) + b"".join(_head(0, k) + v for k, v in fields))


def _tx(
    n: int,
    *,
    inputs: tuple = (),
    refs: tuple = (),
    outs: tuple = (),
    coll_ret: Any = None,
    valid: bool = True,
) -> Any:
    raw = SimpleNamespace(
        spend_inputs=frozenset(inputs),
        reference_inputs=frozenset(refs),
        outputs=tuple(SimpleNamespace(value=o) for o in outs),
        collateral_return=None if coll_ret is None else SimpleNamespace(value=coll_ret),
    )
    body = SimpleNamespace(raw=raw, tx_id=lambda: TxId(bytes([n]) * 32))
    return SimpleNamespace(body=body, is_valid=valid)


def _size(out: Any) -> int | None:
    return conway.ref_script_original_size(out)


PV10, PV11 = ProtVer(10, 0), ProtVer(11, 0)


def test_total_ref_script_size_counts_same_block_outputs_from_pv11() -> None:
    """``totalRefScriptSizeInBlock``: a later transaction pays for an earlier one's script.

    Conway/Imp/BbodySpec.hs:122-190 ``totalRefScriptSizeInBlock``, its six transactions
    in its order (two reference-script producers, a spend with one and with two reference
    inputs, a spend of the root output with one, the reference output spent and referenced
    at once; sizes 0, 0, s, 2s, s, s): for every prefix, up to PV 10 the block's total is
    taken against the UTxO before the block (0 here), from PV 11 against the UTxO as the
    block's transactions add to it.
    """
    utxo = UTxO({_txin(9, 0): _out(None), _txin(8, 0): _out(None)})
    produce1 = _tx(1, inputs=(_txin(9, 0),), outs=(_out(30),))
    produce2 = _tx(2, outs=(_out(30),))
    spend_with_ref = _tx(3, refs=(_txin(1, 0),))
    spend_with_two = _tx(4, refs=(_txin(1, 0), _txin(2, 0)))
    spend_root = _tx(6, inputs=(_txin(8, 0),), refs=(_txin(1, 0),))
    spend_ref_itself = _tx(5, inputs=(_txin(1, 0),), refs=(_txin(1, 0),))
    txs = [produce1, produce2, spend_with_ref, spend_with_two, spend_root, spend_ref_itself]
    sizes = [0, 0, 30, 60, 30, 30]
    for k in range(1, len(txs) + 1):
        got11 = conway.total_ref_script_size_in_block(PV11, txs[:k], utxo, _size)
        assert got11 == sum(sizes[:k])
        assert conway.total_ref_script_size_in_block(PV10, txs[:k], utxo, _size) == 0


def test_total_ref_script_size_collateral_return_of_a_phase2_invalid_tx() -> None:
    """``Use a reference script in a collateral output`` (Conway/Imp/BbodySpec.hs:195-240):
    an invalid tx adds its collateral return.

    The return sits at ``TxIx (length outputs)``; the outputs of the invalid tx are not
    added.
    """
    utxo = UTxO({})
    invalid = _tx(1, outs=(_out(500),), coll_ret=_out(40), valid=False)
    use_coll = _tx(2, refs=(_txin(1, 1),))
    use_out = _tx(3, refs=(_txin(1, 0),))
    assert conway.total_ref_script_size_in_block(PV11, [invalid], utxo, _size) == 0
    assert (
        conway.total_ref_script_size_in_block(PV11, [invalid, use_coll, use_out], utxo, _size)
        == 40
    )
    assert (
        conway.total_ref_script_size_in_block(PV10, [invalid, use_coll, use_out], utxo, _size) == 0
    )


def test_total_ref_script_size_union_keeps_the_existing_entry() -> None:
    """``accUtxo `Map.union` toAdd`` is left-biased: an output already in the UTxO stays."""
    utxo = UTxO({_txin(1, 0): _out(7)})
    clash = _tx(1, outs=(_out(1000),))
    use = _tx(2, refs=(_txin(1, 0),))
    assert conway.total_ref_script_size_in_block(PV11, [clash, use], utxo, _size) == 7


def test_ref_script_original_size() -> None:
    assert conway.ref_script_original_size(SimpleNamespace(script=None)) is None
    assert conway.ref_script_original_size(SimpleNamespace(script=b"\x01\x02\x03")) == 3
    sized = SimpleNamespace(value=SimpleNamespace(script=b"\x01"))
    assert conway.ref_script_original_size(sized) == 1
    with pytest.raises(NotImplementedError, match="m7.4.4"):
        conway.ref_script_original_size(object())


# ---------------------------------------------------------------------------
# chainChecks (Chain.hs:51-81)
# ---------------------------------------------------------------------------


def test_chain_checks_order(nes0: Any) -> None:
    pp = _pp(nes0)
    cc = v.pparams_to_chain_checks_pparams(pp)
    assert cc == v.ChainChecksPParams(
        pp.cpp_max_b_h_size, pp.cpp_max_b_b_size, pp.cpp_protocol_version
    )
    major = pp.cpp_protocol_version.major
    assert v.chain_checks(major, cc, cc.cc_max_b_h_size, cc.cc_max_b_b_size) is None
    assert v.chain_checks(major - 1, cc, 10**9, 10**9) == v.ObsoleteNodeCHAIN(major, major - 1)
    assert v.chain_checks(major, cc, cc.cc_max_b_h_size + 1, 10**9) == v.HeaderSizeTooLargeCHAIN(
        cc.cc_max_b_h_size + 1, cc.cc_max_b_h_size
    )
    assert v.chain_checks(major, cc, 1, cc.cc_max_b_b_size + 1) == v.BlockSizeTooLargeCHAIN(
        cc.cc_max_b_b_size + 1, cc.cc_max_b_b_size
    )


def test_block_transition_error_is_non_empty() -> None:
    with pytest.raises(ValueError, match="NonEmpty"):
        v.BlockTransitionError(())
    assert not hasattr(v.BlockTransitionError, "to_cbor")


# ---------------------------------------------------------------------------
# BBODY through applyBlock (Validation.hs:88-183)
# ---------------------------------------------------------------------------


def test_valid_block_counts_its_issuer(blocks: list[Block], nes0: Any, globals_: Any) -> None:
    blk = blocks[1]
    got = v.apply_block_either(_DISCARD, VALIDATE_ALL, globals_, nes0, blk)
    assert not isinstance(got, v.BlockTransitionError)
    nes1, events = got
    assert events == ()
    want = Counter(dict(nes0.nes_bcur.un_blocks_made))
    want[block_issuer_block_header(blk)] += 1
    assert dict(nes1.nes_bcur.un_blocks_made) == dict(want)
    assert nes1.nes_es.es_l_state is nes0.nes_es.es_l_state
    assert v.apply_block_either_no_events(VALIDATE_ALL, globals_, nes0, blk) == nes1


def test_wrong_body_size(blocks: list[Block], nes0: Any, globals_: Any) -> None:
    """Shelley/Imp/BbodySpec.hs:28-41 ``WrongBlockBodySizeBBODY``: the header claims one more byte."""
    blk = blocks[1]
    bad = _with_header(blk, body_size=blk.block_header.body.body_size + 1)
    got = v.apply_block_either(_DISCARD, VALIDATE_ALL, globals_, nes0, bad)
    assert got == v.BlockTransitionError(
        (conway.WrongBlockBodySizeBBODY(Mismatch(blk.block_body.size, blk.block_body.size + 1)),)
    )


def test_invalid_body_hash(blocks: list[Block], nes0: Any, globals_: Any) -> None:
    """Shelley/Imp/BbodySpec.hs:43-56 ``InvalidBodyHashBBODY``: the header claims another hash."""
    blk = blocks[1]
    bad = _with_header(blk, body_hash=H1)
    got = v.apply_block_either(_DISCARD, VALIDATE_ALL, globals_, nes0, bad)
    assert got == v.BlockTransitionError(
        (conway.InvalidBodyHashBBODY(Mismatch(blk.block_body.hash, H1)),)
    )


def test_header_prot_ver_too_high_on_mainnet_only(
    blocks: list[Block], nes0: Any, globals_: Any
) -> None:
    """``checkHeaderProtVerTooHigh`` runs on ``Mainnet`` only; it is the first check."""
    major = _pp(nes0).cpp_protocol_version.major
    blk = blocks[1]
    high = _with_header(blk, prot_ver=ProtVer(major + 2, 0), body_size=0)
    ok_next = _with_header(blk, prot_ver=ProtVer(major + 1, 0))
    mainnet = dataclasses.replace(globals_, network_id=Network.MAINNET)
    got = v.apply_block_either(_DISCARD, VALIDATE_ALL, mainnet, nes0, high)
    assert got == v.BlockTransitionError(
        (
            conway.WrongBlockBodySizeBBODY(Mismatch(blk.block_body.size, 0)),
            conway.HeaderProtVerTooHigh(Mismatch(major + 2, major + 1)),
        )
    )
    assert not isinstance(
        v.apply_block_either(_DISCARD, VALIDATE_ALL, mainnet, nes0, ok_next),
        v.BlockTransitionError,
    )
    testnet = v.apply_block_either(_DISCARD, VALIDATE_ALL, globals_, nes0, high)
    assert testnet == v.BlockTransitionError(
        (conway.WrongBlockBodySizeBBODY(Mismatch(blk.block_body.size, 0)),)
    )


def test_no_validation_skips_every_predicate(
    blocks: list[Block], nes0: Any, globals_: Any
) -> None:
    """``applyBlockNoValidaton``: ``ValidateNone``; the state still moves."""
    blk = blocks[1]
    bad = _with_header(blk, body_hash=H1, body_size=0)
    nes1 = v.apply_block_no_validation(globals_, nes0, bad)
    assert nes1 == v.apply_block_either_no_events(VALIDATE_ALL, globals_, nes0, blk)
    new, failures, _ = v.apply_block(_DISCARD, VALIDATE_NONE, globals_, nes0, bad)
    assert failures == () and new == nes1


# --- blocks with transactions: Conway's LEDGERS and an injected LEDGERS ------------


def test_default_ledgers_is_conways_and_runs_after_bbodys_own_checks(
    foreign_block: Block, nes0: Any, globals_: Any
) -> None:
    """The default LEDGERS is Conway's ``EraRule "LEDGERS"`` (Shelley's LEDGERS over
    M7.4.21's LEDGER and ``mkAlonzoStAnnTx``; Conway/Era.hs:243, m7.4.25): a foreign
    body's transactions fail LEDGERS, and BBODY's own hash and size failures, which
    ran first, come last in the list (the interpreter prepends).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.shelley.snapshot_codec import with_typed_gov_state_nes
    from vibe.cardano.ledger.eras.conway.rules.ledger import LEDGER, conway_mk_st_ann_tx

    assert conway.BBODY.ledgers.ledger is LEDGER
    assert conway.BBODY.ledgers.mk_st_ann_tx is conway_mk_st_ann_tx
    nes = with_typed_gov_state_nes(CardanoEra.CONWAY, nes0)
    got = v.apply_block_either(_DISCARD, VALIDATE_ALL, globals_, nes, foreign_block)
    assert isinstance(got, v.BlockTransitionError)
    kinds = [type(f).__name__ for f in got.failures]
    assert kinds == ["LedgersFailure"] * 8 + ["InvalidBodyHashBBODY", "WrongBlockBodySizeBBODY"]
    # The Haskell verdict of this body (tests/conformance/vectors/block, foreign_body)
    # has the same LEDGERS failures in this order; part B compares them in full.
    inner = [type(f.failure.failure.failure).__name__ for f in got.failures[:2]]
    assert inner == ["ExtraRedeemers", "PPViewHashesDontMatch"]


class _Recorder:
    calls: list[tuple[Any, ...]] = []


def _stub_ledger(fail_ix: set[int]) -> type[STS]:
    """A LEDGER that records its environment and fails at the given indices."""

    class StubLedger(STS):
        name = "LEDGER"

        @classmethod
        def transition_rules(cls) -> tuple:
            def rule(r: Rule) -> Any:
                ctx = r.judgment_context()
                env = ctx.env
                _Recorder.calls.append(
                    (env.ledger_slot_no, env.ledger_epoch_no, env.ledger_ix.ix, ctx.signal)
                )
                r.check(env.ledger_ix.ix not in fail_ix, ("bad", env.ledger_ix.ix))
                return ctx.state

            return (rule,)

    return StubLedger


def _bbody_with(ledger: type[STS]) -> type[conway.BBODY]:
    return conway.make_conway_bbody(make_ledgers(ledger, lambda ei, ss, pp, u, c, tx: tx))


def test_ledgers_folds_every_transaction_in_order(
    foreign_block: Block, nes0: Any, globals_: Any
) -> None:
    """LEDGERS: ``LedgerEnv slot (Just epoch) ix pp account`` per tx; failures in tx order.

    With the stub LEDGER failing at indices 0 and 2, the result is Haskell's shape:
    LEDGERS returns ``[f2, f0]`` (newest first) and ``trans`` prepends each in turn
    (``traverse_ (\\a -> modify (first (a :)))``, small-steps Extended.hs:733), so the
    block's list is ``[f0, f2]`` followed by BBODY's own hash and size failures.
    """
    from vibe.cardano.ledger.eras.alonzo.block_body import mk_alonzo_block_body

    _Recorder.calls = []
    # Shelley/Imp/BbodySpec.hs:58-69 ``LedgersFailure``: the body's transactions repeated
    # (with the real LEDGERS against Haskell: test_bbody_cases.py, ``double_spend``).
    triple = mk_alonzo_block_body(list(foreign_block.block_body.txs()) * 3, Version(9))
    blk = dataclasses.replace(foreign_block, block_body=triple)
    txs = conway.tx_seq_block_body(triple)
    assert len(txs) == 3
    sts = _bbody_with(_stub_ledger({0, 2}))
    got = v.apply_block_either(_DISCARD, VALIDATE_ALL, globals_, nes0, blk, bbody=sts)
    slot = slot_no_block_header(blk)
    assert [c[:3] for c in _Recorder.calls] == [(slot, slot // 500, i) for i in range(len(txs))]
    assert [c[3] for c in _Recorder.calls] == list(txs)
    body = blk.block_body
    claimed = blk.block_header.body
    assert isinstance(got, v.BlockTransitionError), got
    assert got.failures == (
        conway.LedgersFailure(LedgerFailure(("bad", 0))),
        conway.LedgersFailure(LedgerFailure(("bad", 2))),
        conway.InvalidBodyHashBBODY(Mismatch(body.hash, bytes(claimed.body_hash))),
        conway.WrongBlockBodySizeBBODY(Mismatch(body.size, claimed.body_size)),
    )


def _matching(blk: Block) -> Block:
    """``blk`` with a header that claims its body's real size and hash."""
    return _with_header(blk, body_size=blk.block_body.size, body_hash=blk.block_body.hash)


def _apply_bbody(sts: type[STS], pp: Any, nes: Any, blk: Block, globals_: Any) -> tuple:
    """``applySTSOpts`` of a BBODY rule over ``nes`` with the given protocol parameters."""
    env = BbodyEnv(pp, nes.nes_es.es_chain_account_state)
    ctx = TRC(env, BbodyState(nes.nes_es.es_l_state, nes.nes_bcur), PraosBbodySignal(blk))
    opts = ApplySTSOpts(GLOBAL_ASSERTION_POLICY, VALIDATE_ALL, _DISCARD)
    return apply_sts_opts_result(sts, opts, ctx, globals_).failures


def test_too_many_ex_units(foreign_block: Block, nes0: Any, globals_: Any) -> None:
    """Alonzo/Imp/BbodySpec.hs:94-122 ``enforces ppMaxBlockExUnits``: the block's sum against the limit.

    Either component over its limit fails; the mismatch carries the whole sum and the
    whole limit.
    """
    blk = _matching(foreign_block)
    total = ExUnits(0, 0)
    for tx in conway.tx_seq_block_body(blk.block_body):
        total = total + get_total_ex_units(tx.wits)
    assert total.mem > 0 and total.steps > 0
    sts = _bbody_with(_stub_ledger(set()))

    def failures(mem: int, steps: int) -> tuple:
        limit = OrdExUnits(ExUnits(mem, steps))
        pp = dataclasses.replace(_pp(nes0), cpp_max_block_ex_units=limit)
        return _apply_bbody(sts, pp, nes0, blk, globals_)

    def too_many(mem: int, steps: int) -> conway.TooManyExUnits:
        return conway.TooManyExUnits(Mismatch(OrdExUnits(total), OrdExUnits(ExUnits(mem, steps))))

    assert failures(total.mem, total.steps) == ()
    assert failures(total.mem - 1, total.steps) == (too_many(total.mem - 1, total.steps),)
    assert failures(total.mem, total.steps - 1) == (too_many(total.mem, total.steps - 1),)


def test_body_ref_scripts_size_too_big(foreign_block: Block, nes0: Any, globals_: Any) -> None:
    """Conway/Imp/BbodySpec.hs:43-84 ``BodyRefScriptsSizeTooBig``: more than 1 MiB in one block.

    The inputs' outputs are put in the UTxO (Haskell's forker restores the block's
    keys into the ledger state before BBODY); one of them carries the whole limit.
    """
    blk = _matching(foreign_block)
    (tx,) = conway.tx_seq_block_body(blk.block_body)
    keys = sorted(set(tx.body.raw.spend_inputs) | set(tx.body.raw.reference_inputs), key=repr)
    sts = conway.make_conway_bbody(make_ledgers(_stub_ledger(set()), lambda *a: a[-1]), _size)

    def failures(first: int) -> tuple:
        utxo = UTxO({k: _out(first if n == 0 else 0) for n, k in enumerate(keys)})
        ls = nes0.nes_es.es_l_state
        ls = dataclasses.replace(
            ls, ls_utxo_state=dataclasses.replace(ls.ls_utxo_state, utxos_utxo=utxo)
        )
        nes = dataclasses.replace(nes0, nes_es=dataclasses.replace(nes0.nes_es, es_l_state=ls))
        return _apply_bbody(sts, _pp(nes0), nes, blk, globals_)

    assert failures(1 << 20) == ()
    assert failures((1 << 20) + 1) == (
        conway.BodyRefScriptsSizeTooBig(Mismatch((1 << 20) + 1, 1 << 20)),
    )


def test_body_ref_scripts_size_too_big_with_reference_scripts_in_the_same_block(
    foreign_block: Block, nes0: Any, globals_: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Conway/Imp/BbodySpec.hs:86-120 ``BodyRefScriptsSizeTooBig with reference scripts in
    the same block`` (``whenMajorVersionAtLeast @11``): the block's transactions produce the
    reference scripts its later transactions reference, none of them in the UTxO before
    the block; from PV 11 their sizes count (``totalRefScriptSizeInBlock``, C:371-384) and
    past 1 MiB the block fails. Up to PV 10 the total is taken against the UTxO before the
    block, so the same block passes BBODY's check.

    The block's transactions are synthetic (the size function reads only their inputs,
    outputs and validity); each carries the foreign block's witnesses, which the ex-units
    sum reads.
    """
    blk = _matching(foreign_block)
    (real,) = conway.tx_seq_block_body(blk.block_body)
    half = 1 << 19

    def txs(extra: int) -> tuple[Any, ...]:
        produce = _tx(1, outs=(_out(half), _out(half + extra)))
        use_a = _tx(2, refs=(_txin(1, 0),))
        use_b = _tx(3, refs=(_txin(1, 1),))
        for t in (produce, use_a, use_b):
            t.wits = real.wits
        return (produce, use_a, use_b)

    sts = conway.make_conway_bbody(make_ledgers(_stub_ledger(set()), lambda *a: a[-1]), _size)

    def failures(major: int, extra: int) -> tuple:
        monkeypatch.setattr(conway, "tx_seq_block_body", lambda body: txs(extra))
        pp = dataclasses.replace(_pp(nes0), cpp_protocol_version=ProtVer(major, 0))
        return _apply_bbody(sts, pp, nes0, blk, globals_)

    assert failures(11, 0) == ()
    assert failures(11, 1) == (conway.BodyRefScriptsSizeTooBig(Mismatch((1 << 20) + 1, 1 << 20)),)
    assert failures(10, 1) == ()


def test_ledgers_env_type() -> None:
    env = ShelleyLedgersEnv(1, 0, None, None)
    assert env.ledgers_slot_no == 1 and env.ledgers_epoch_no == 0


# ---------------------------------------------------------------------------
# Review additions: boundaries and the order of accumulated failures
# ---------------------------------------------------------------------------


def test_header_prot_ver_too_high_at_the_version_bounds() -> None:
    """``succVersion`` fails (``Nothing``) only at ``maxBound :: Version`` (13).

    ``nextProtVerMajor <- succVersion curProtVerMajor; guard (bh > next)``
    (Conway/Rules/Bbody.hs:315-324; Binary/Version.hs:63,153-156).
    """
    from vibe.cardano.ledger.core.base_types import MAX_VERSION

    def check(cur: int, bh: int) -> Any:
        pp = SimpleNamespace(cpp_protocol_version=ProtVer(cur, 0))
        blk = SimpleNamespace(
            block_header=SimpleNamespace(body=SimpleNamespace(prot_ver=ProtVer(bh, 0)))
        )
        return conway._header_prot_ver_too_high(pp, blk)

    assert MAX_VERSION == 13
    # A header's major is a ``Version`` (at most 13), so from 12 up no header is too high.
    assert check(MAX_VERSION, MAX_VERSION) is None
    assert check(MAX_VERSION - 1, MAX_VERSION) is None
    assert check(MAX_VERSION - 2, MAX_VERSION) == Mismatch(MAX_VERSION, MAX_VERSION - 1)
    assert check(10, 11) is None
    assert check(10, 12) == Mismatch(12, 11)


def test_too_many_ex_units_comes_before_the_ledgers_failures(
    foreign_block: Block, nes0: Any, globals_: Any
) -> None:
    """``validateExUnits`` runs after ``trans @LEDGERS`` (Alonzo/Rules/Bbody.hs:199-215).

    The interpreter prepends, so ``TooManyExUnits`` heads the list, ahead of the
    LEDGERS failures it follows in the rule.
    """
    blk = _matching(foreign_block)
    sts = _bbody_with(_stub_ledger({0}))
    pp = dataclasses.replace(_pp(nes0), cpp_max_block_ex_units=OrdExUnits(ExUnits(0, 0)))
    got = _apply_bbody(sts, pp, nes0, blk, globals_)
    total = ExUnits(0, 0)
    for tx in conway.tx_seq_block_body(blk.block_body):
        total = total + get_total_ex_units(tx.wits)
    assert got == (
        conway.TooManyExUnits(Mismatch(OrdExUnits(total), OrdExUnits(ExUnits(0, 0)))),
        conway.LedgersFailure(LedgerFailure(("bad", 0))),
    )


def test_ref_scripts_check_follows_the_header_prot_ver_check(
    foreign_block: Block, nes0: Any, globals_: Any
) -> None:
    """Conway's prelude: ``HeaderProtVerTooHigh`` first, then ``BodyRefScriptsSizeTooBig``.

    Conway/Rules/Bbody.hs:326-330; newest first in the list.
    """
    major = _pp(nes0).cpp_protocol_version.major
    blk = _matching(foreign_block)
    blk = _with_header(blk, prot_ver=ProtVer(major + 2, 0))
    (tx,) = conway.tx_seq_block_body(blk.block_body)
    keys = sorted(set(tx.body.raw.spend_inputs) | set(tx.body.raw.reference_inputs), key=repr)
    sts = conway.make_conway_bbody(make_ledgers(_stub_ledger(set()), lambda *a: a[-1]), _size)
    utxo = UTxO({k: _out((1 << 20) + 1 if n == 0 else 0) for n, k in enumerate(keys)})
    ls = nes0.nes_es.es_l_state
    ls = dataclasses.replace(
        ls, ls_utxo_state=dataclasses.replace(ls.ls_utxo_state, utxos_utxo=utxo)
    )
    nes = dataclasses.replace(nes0, nes_es=dataclasses.replace(nes0.nes_es, es_l_state=ls))
    mainnet = dataclasses.replace(globals_, network_id=Network.MAINNET)
    got = _apply_bbody(sts, _pp(nes0), nes, blk, mainnet)
    assert got == (
        conway.BodyRefScriptsSizeTooBig(Mismatch((1 << 20) + 1, 1 << 20)),
        conway.HeaderProtVerTooHigh(Mismatch(major + 2, major + 1)),
    )


def test_ledgers_annotates_each_tx_against_the_state_the_previous_left(
    foreign_block: Block, nes0: Any, globals_: Any
) -> None:
    """``mkStAnnTx ei sysStart pp (curLedgerState ^. utxoL) mempty tx`` (Shelley/Rules/Ledgers.hs:212-219).

    A LEDGER that replaces the UTxO with a marker per transaction: the next
    transaction is annotated against that marker, not the block's initial UTxO.
    """
    from vibe.cardano.ledger.eras.alonzo.block_body import mk_alonzo_block_body

    triple = mk_alonzo_block_body(list(foreign_block.block_body.txs()) * 3, Version(9))
    blk = _matching(dataclasses.replace(foreign_block, block_body=triple))

    class MarkLedger(STS):
        name = "LEDGER"

        @classmethod
        def transition_rules(cls) -> tuple:
            def rule(r: Rule) -> Any:
                ctx = r.judgment_context()
                st = ctx.state
                marker = UTxO({_txin(200, ctx.env.ledger_ix.ix): _out(None)})
                return dataclasses.replace(
                    st, ls_utxo_state=dataclasses.replace(st.ls_utxo_state, utxos_utxo=marker)
                )

            return (rule,)

    seen: list[Any] = []

    def mk(ei: Any, ss: Any, pp: Any, utxo: Any, cache: Any, tx: Any) -> Any:
        seen.append(utxo)
        return tx

    sts = conway.make_conway_bbody(make_ledgers(MarkLedger, mk))
    assert _apply_bbody(sts, _pp(nes0), nes0, blk, globals_) == ()
    init = nes0.nes_es.es_l_state.ls_utxo_state.utxos_utxo
    assert seen == [init, UTxO({_txin(200, 0): _out(None)}), UTxO({_txin(200, 1): _out(None)})]


def test_update_new_epoch_state_keeps_the_old_protocol_parameters(nes0: Any) -> None:
    """``updateNES`` (Shelley/LedgerState/NewEpochState.hs:103-124): ``nesBcur``, the new
    ``LedgerState``, but the epoch state's current and previous ``PParams`` are kept.
    """
    from vibe.cardano.ledger.core.base_types import BlocksMade
    from vibe.cardano.ledger.eras.conway._transition import empty_conway_gov_state

    pp = _pp(nes0)
    pp2 = dataclasses.replace(pp, cpp_max_b_h_size=pp.cpp_max_b_h_size + 1)
    old_gov = dataclasses.replace(
        empty_conway_gov_state(), cgs_cur_pparams=pp, cgs_prev_pparams=pp
    )
    new_gov = dataclasses.replace(
        old_gov, cgs_cur_pparams=pp2, cgs_prev_pparams=pp2, cgs_committee="c"
    )
    ls0 = nes0.nes_es.es_l_state

    def with_gov(g: Any) -> Any:
        return dataclasses.replace(
            ls0, ls_utxo_state=dataclasses.replace(ls0.ls_utxo_state, utxos_gov_state=g)
        )

    nes = dataclasses.replace(
        nes0, nes_es=dataclasses.replace(nes0.nes_es, es_l_state=with_gov(old_gov))
    )
    bcur = BlocksMade({b"\x01" * 28: 3})
    out = v.update_new_epoch_state(nes, BbodyState(with_gov(new_gov), bcur))
    got = out.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    assert got.cgs_cur_pparams == pp and got.cgs_prev_pparams == pp
    assert got.cgs_committee == "c"
    assert out.nes_bcur == bcur
    assert out.nes_es.es_chain_account_state == nes.nes_es.es_chain_account_state


def test_get_total_ex_units_map_form_counts_each_purpose() -> None:
    """The map form: one budget per ``PlutusPurpose AsIx`` (tag and index) (Alonzo/TxWits.hs:572-592)."""
    from collections import namedtuple

    key = namedtuple("key", "tag index")

    def val(mem: int, steps: int) -> SimpleNamespace:
        return SimpleNamespace(ex_units=SimpleNamespace(mem=mem, steps=steps))

    wits = SimpleNamespace(
        redeemer={key(0, 0): val(1, 2), key(1, 0): val(3, 4), key(0, 1): val(5, 6)}
    )
    assert get_total_ex_units(wits) == ExUnits(9, 12)


def test_tx_seq_block_body_keeps_the_is_valid_flags_and_original_size(
    foreign_block: Block,
) -> None:
    """The block's transactions keep their flags, original sizes and TxIds.

    ``alignedValidFlags``: a transaction listed in the IsValid segment is
    ``Phase2Invalid``. ``sizeAlonzoTxF`` is ``encodeListLen 3`` and the original
    bytes of body, witnesses and auxiliary data (Alonzo/Tx.hs:377-385, 485-496; the
    flag is not counted), and the TxId is Blake2b-256 of the body's original bytes.
    """
    import hashlib

    from vibe.cardano.ledger.eras.alonzo.block_body import mk_alonzo_block_body

    (part,) = foreign_block.block_body.txs()
    parts = [part, dataclasses.replace(part, is_valid=False), part]
    body = mk_alonzo_block_body(parts, Version(9))
    txs = conway.tx_seq_block_body(body)
    assert [tx.is_valid for tx in txs] == [part.is_valid, False, part.is_valid]
    aux = 1 if part.aux_data is None else len(part.aux_data)
    want = 1 + len(part.body) + len(part.wits) + aux
    tx_id = hashlib.blake2b(part.body, digest_size=32).digest()
    for tx in txs:
        assert tx.size() == want
        assert bytes(tx.tx_id()) == tx_id


def test_no_validation_never_computes_the_predicates_inputs(
    foreign_block: Block, nes0: Any, globals_: Any
) -> None:
    """``applyBlockNoValidaton`` is ``applyBlock EPDiscard ValidateNone`` (Validation.hs:169-183).

    Under ``ValidateNone`` no ``?!`` runs, so Haskell never forces the lazy
    ``totalRefScriptSizeInBlock`` or the ExUnits sum: a reference-script reader that
    would fail is never called. ``ValidateAll`` calls it.
    """

    def boom(_out: Any) -> int | None:
        raise RuntimeError("forced")

    blk = _matching(foreign_block)
    (tx,) = conway.tx_seq_block_body(blk.block_body)
    keys = set(tx.body.raw.spend_inputs) | set(tx.body.raw.reference_inputs)
    ls = nes0.nes_es.es_l_state
    utxo = UTxO({k: _out(1) for k in keys})
    ls = dataclasses.replace(
        ls, ls_utxo_state=dataclasses.replace(ls.ls_utxo_state, utxos_utxo=utxo)
    )
    nes = dataclasses.replace(nes0, nes_es=dataclasses.replace(nes0.nes_es, es_l_state=ls))
    sts = conway.make_conway_bbody(make_ledgers(_stub_ledger(set()), lambda *a: a[-1]), boom)
    out = v.apply_block_no_validation(globals_, nes, blk, bbody=sts)
    assert out.nes_bcur != nes.nes_bcur
    with pytest.raises(RuntimeError, match="forced"):
        v.apply_block(_DISCARD, VALIDATE_ALL, globals_, nes, blk, bbody=sts)


# ---------------------------------------------------------------------------
# Alonzo BbodySpec.hs:49-91 "succeeds with eight Plutus scripts" (wave V)
# ---------------------------------------------------------------------------

#: ``evenRedeemerNoDatum`` (Test.Cardano.Ledger.Plutus.Examples): the redeemer an even
#: integer. Its arguments are the redeemer and the context in V1 and V2; in V3 the context
#: alone, the redeemer its second field (``ScriptContext txInfo redeemer scriptInfo``).
_EVEN = (
    "(force [(force (builtin ifThenElse)) [(builtin equalsInteger) [(builtin modInteger)"
    " [(builtin unIData) r] (con integer 2)] (con integer 0)] (delay (con unit ()))"
    " (delay (error))])"
)
_EVEN_REDEEMER_NO_DATUM = {
    "PlutusV1": f"(lam r (lam ctx {_EVEN}))",
    "PlutusV2": f"(lam r (lam ctx {_EVEN}))",
    "PlutusV3": (
        f"(lam ctx [(lam r {_EVEN}) [(force (builtin headList)) [(force (builtin tailList))"
        " [(force (force (builtin sndPair))) [(builtin unConstrData) ctx]]]]])"
    ),
}

#: Imp's ``maxTxExUnits`` and ``maxBlockExUnits`` (``initGenesis``,
#: alonzo/impl/testlib/Test/Cardano/Ledger/Alonzo/ImpTest.hs:435-444). The devnet's
#: ``maxTxExUnits`` memory (140,000,000) is over its block limit (62,000,000), so the
#: case's four ``maxExUnits`` redeemers need Imp's parameters to fit in one block.
_IMP_MAX_TX_EX_UNITS = ExUnits(10_000_000, 10_000_000_000)
_IMP_MAX_BLOCK_EX_UNITS = ExUnits(200_000_000, 200_000_000_000)


@pytest.mark.parametrize("lang_name", ["PlutusV1", "PlutusV2", "PlutusV3"])
def test_alonzo_bbody_succeeds_with_eight_plutus_scripts(
    lang_name: str, blocks: list[Block]
) -> None:
    """Alonzo/Imp/BbodySpec.hs:49-91 (``disableInConformanceIt``, which only drops the
    conformance hook; it runs at Conway for V1 to V3 through Babbage.spec and Alonzo.spec).

    A script stake credential (``evenRedeemerNoDatum``) is registered first. Then, in one
    block (``withTxsInBlock_``, Shelley/ImpTest.hs:1678-1737): an output to
    ``alwaysFailsWithDatum`` and its spend, phase-2 invalid; an output to
    ``alwaysSucceedsWithDatum`` and its spend; a mint under ``alwaysFailsNoDatum``,
    invalid, and one under ``alwaysSucceedsNoDatum``; a zero withdrawal from the script's
    account with redeemer 1 (invalid) and 0; its ``UnRegTxCert`` with redeemer 1 (invalid)
    and 0, each of those four at ``maxTxExUnits``. Each is first submitted through LEDGER
    as Imp does (``submitTx_``, ``submitPhase2Invalid_`` whole), then the ten transactions
    go into one block that BBODY, with the real LEDGERS, applies on the state before them:
    Haskell's answer is success (``expectRightDeepExpr``). Vibe's BBODY accepts it, and its
    LEDGERS fold leaves the UTxO the ten submissions left.
    """
    from vibe.cardano.core_types import PlutusInteger
    from vibe.cardano.ledger.core.plutus.language import Language
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.eras.alonzo.block_body import AlonzoSegWitTx, mk_alonzo_block_body
    from vibe.cardano.ledger.eras.shelley.ledger_state import decode_new_epoch_state

    from .rules import test_utxow_spec_imp as U
    from .rules._imp import META, TxImp
    from .rules.test_utxo_spec_imp import ledger_accepts

    lang = Language[lang_name]
    imp = TxImp(10)
    imp.set_pparams(
        cpp_max_tx_ex_units=OrdExUnits(_IMP_MAX_TX_EX_UNITS),
        cpp_max_block_ex_units=OrdExUnits(_IMP_MAX_BLOCK_EX_UNITS),
    )
    even = U._s(lang, _EVEN_REDEEMER_NO_DATUM[lang_name])
    account = U.register(imp, even)
    unreg = [1, [1, even.hash]]  # genUnRegTxCert: the UnRegTxCert branch
    dep = U._key_deposit(imp)
    max_ex = (_IMP_MAX_TX_EX_UNITS.mem, _IMP_MAX_TX_EX_UNITS.steps)

    # The state the block starts from, and every output the harness plants for a
    # transaction (freshFundedTxIn, collateral): Imp's root UTxO holds them before the block.
    before = imp.state
    planted: dict[Any, Any] = {}
    plant = imp.add_output

    def add_output(o: Any) -> Any:
        txin = plant(o)
        planted[txin] = imp.state.ls_utxo_state.utxos_utxo.un_utxo[txin]
        return txin

    imp.add_output = add_output  # type: ignore[method-assign]
    txs: list[bytes] = []

    def submit(tx: bytes) -> bytes:
        ledger_accepts(imp, tx)
        txs.append(tx)
        return tx

    def submit_invalid(tx: bytes) -> None:
        U.submit_phase2_invalid(imp, tx)
        txs.append(U.flip_is_valid(tx))

    # alwaysSucceedsWithDatum's and alwaysFailsWithDatum's scriptTestContexts entry,
    # PlutusArgs (P.I 0) (Just (P.I 0)) (Alonzo/ImpTest.hs:402, :404): produceScript gives
    # the output that datum's hash and fixupTx adds the datum and that redeemer.
    ctx0 = PlutusInteger(0)

    def produce(script: Any) -> Any:
        from vibe.cardano.core_types import TxId, TxIn

        o = U.out(U.script_addr(script.hash), 5 * U.ADA, datum_hash=U.hash_data(ctx0))
        return TxIn(TxId(TxImp.tx_id(submit(U.mk(imp, [], outputs=[o])))), 0)

    def spend(script: Any) -> bytes:
        txin = produce(script)
        return U.mk(imp, [txin], scripts=[script], datums=[ctx0], redeemers=[U.spend(txin, ctx0)])

    def withdraw(i: int) -> bytes:
        return U.mk(
            imp,
            [],
            withdrawals={account: 0},
            scripts=[even],
            redeemers=[(U.REWARD, 0, PlutusInteger(i), max_ex)],
        )

    def unregister(i: int, *, refund: int) -> bytes:
        return U.mk(
            imp,
            [],
            certs=[unreg],
            refunds=refund,
            scripts=[even],
            redeemers=[(U.CERT, 0, PlutusInteger(i), max_ex)],
        )

    submit_invalid(spend(U.FAILS[lang]))  # notValidatingTx
    submit(spend(U.SUCCEEDS[lang]))  # validatingTx
    submit_invalid(U.mint_tx(imp, U.FAILS_NO_DATUM[lang]))  # notValidatingTxWithMint
    submit(U.mint_tx(imp, U.SUCCEEDS_NO_DATUM[lang]))  # validatingTxWithMint
    submit_invalid(withdraw(1))  # notValidatingTxWithWithdrawal
    submit(withdraw(0))  # validatingTxWithWithdrawal
    submit_invalid(unregister(1, refund=dep))  # notValidatingTxWithCert
    submit(unregister(0, refund=dep))  # validatingTxWithCert
    assert len(txs) == 10 and sum(not AlonzoSegWitTx.from_tx_bytes(t).is_valid for t in txs) == 4

    utxo0 = dict(before.ls_utxo_state.utxos_utxo.un_utxo) | planted
    start = dataclasses.replace(
        before,
        ls_utxo_state=dataclasses.replace(before.ls_utxo_state, utxos_utxo=UTxO(utxo0)),
    )
    nes = decode_new_epoch_state(bytes.fromhex(META["mempool_start"]["nes_cbor"]))
    nes = dataclasses.replace(nes, nes_es=dataclasses.replace(nes.nes_es, es_l_state=start))
    body = mk_alonzo_block_body([AlonzoSegWitTx.from_tx_bytes(t) for t in txs], Version(9))
    blk = _with_header(
        dataclasses.replace(blocks[1], block_body=body),
        body_size=body.size,
        body_hash=body.hash,
        slot_no=int(imp.env.ledger_slot_no),
    )
    env = BbodyEnv(imp.pparams, nes.nes_es.es_chain_account_state)
    ctx = TRC(env, BbodyState(start, nes.nes_bcur), PraosBbodySignal(blk))
    opts = ApplySTSOpts(GLOBAL_ASSERTION_POLICY, VALIDATE_ALL, _DISCARD)
    res = apply_sts_opts_result(conway.BBODY, opts, ctx, imp.globals)
    assert res.failures == ()
    after = res.state.ls.ls_utxo_state.utxos_utxo.un_utxo
    assert dict(after) == dict(imp.state.ls_utxo_state.utxos_utxo.un_utxo)
