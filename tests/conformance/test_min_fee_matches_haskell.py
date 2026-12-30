"""Conway's minimum fee and ``getMinCoinTxOut`` against the 11.2.4 ledger (M7.4.5).

The evidence is frozen by ``python -m vibe.tools.oracle.min_fee_vectors`` with the pinned
e5 ledger oracle (the module doc says how): Haskell's ``applyTx`` reports the minimum fee
in ``FeeTooSmallUTxO`` (``getMinFeeTxUtxo pp tx utxo``, Babbage/Rules/Utxo.hs:183-212,
Conway/UTxO.hs:149-170) and each output below its minimum in
``BabbageOutputTooSmallUTxO``, the output as Haskell re-encodes it (``mkSized``'s bytes,
which ``getMinCoinTxOut`` sizes, Core.hs:405-408) with ``getMinCoinSizedTxOut`` of its
original size (Babbage/TxOut.hs:231, 678-701).

* **devnet** (tests/conformance/vectors/ledger/min-fee/, always on): reference scripts on
  both sides of every 25 600-byte tier up to the 200 KiB limit, native and Plutus, an
  input both spent and referenced, two inputs holding the same script, redeemers, the
  Conway golden ``tx.cbor``, and outputs below the minimum: multi-asset, inline-datum,
  datum-hash and reference-script outputs in both wire forms and non-canonical ones.
* **preview** (tests/conformance/vectors/ledger/min-fee-preview/): every transaction of
  the preview blocks after a db-analyser 11.2.4 snapshot A to the end slot, its fee
  rewritten below the minimum in the same 4-byte head. The frozen rows are always
  checked for their shape; vibe's minimum is compared with Haskell's when
  ``VIBE_PREVIEW_DB`` points at the preview ChainDB the freeze read (every input's
  SHA-256 is checked first; none of the files is in the repository).
* **preview tiers** (tests/conformance/vectors/ledger/min-fee-preview-tiers/, M7.4.5):
  the A to B window reaches tiers 0 and 1 only, so this set runs from B to a later slot
  of a preview ChainDB written by an 11.2.4 node and keeps the transactions whose
  reference scripts reach tier 2 or more (every one of tier 3 and up, every tenth of
  tier 2), frozen by the pinned e7 oracle. Gated the same way.

vibe's side is the library path: the typed :class:`~vibe.cardano.ledger.eras.conway.tx.ConwayTx`
(``sizeTxF`` over the original bytes, ``getTotalExUnits``),
:func:`~vibe.cardano.ledger.eras.conway.utxo.get_conway_min_fee_tx_utxo` over the restricted
UTxO (vibe's own decoding of the outputs), and
:func:`~vibe.cardano.ledger.eras.babbage.tx_out.get_min_coin_tx_out`.

This test reads only the minimum fee and the minimum coins from the frozen errors;
tests/conformance/differential/tx/test_min_fee_full_error.py (M7.4.8d) compares the
whole ``ApplyTxErr`` of every devnet case through vibe's mempool and ledger.
"""

from __future__ import annotations

import hashlib
import json
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import TxId, TxIn, original_cbor
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.core.tx_out import enc_babbage_tx_out, tx_out_from_wire
from vibe.cardano.ledger.eras.babbage.tx_out import babbage_min_utxo_value, get_min_coin_tx_out
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.ledger.eras.conway.rules.bbody import ref_script_original_size
from vibe.cardano.ledger.eras.conway.tx import ConwayTx, decode_conway_tx
from vibe.cardano.ledger.eras.conway.utxo import (
    get_conway_min_fee_tx_utxo,
    tx_non_distinct_ref_scripts_size,
)
from vibe.tools.oracle import min_fee_vectors as m

pytestmark = [pytest.mark.golden, pytest.mark.conformance]


def _load(out: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    data = (out / "cases.jsonl").read_bytes()
    meta = json.loads((out / "meta.json").read_text())
    assert hashlib.sha256(data).hexdigest() == meta["cases_sha256"]
    return [json.loads(x) for x in data.decode().splitlines() if x], meta


ROWS, META = _load(m.VECTORS)
PP = ConwayPParams.from_cbor(bytes.fromhex(META["pparams_cbor"]), 9)
GOLDEN = m.GOLDEN_TX.read_bytes()


def _typed(raw: bytes) -> ConwayTx:
    return decode_full(Version(9), "Tx", decode_conway_tx, raw)


@cache
def _cases() -> dict[str, m.Case]:
    return {c.name: c for c in m.devnet_cases()}


def _tx_bytes(row: dict[str, Any]) -> bytes:
    raw = GOLDEN if row["tx"] is None else bytes.fromhex(row["tx"])
    assert hashlib.sha256(raw).hexdigest() == row["tx_sha256"], row["name"]
    return raw


def _utxo(name: str) -> UTxO:
    return UTxO({**m.devnet_entries(), **_cases()[name].extra})


def test_the_devnet_freeze_is_the_cases_and_the_golden() -> None:
    assert META["cases"] == list(_cases())
    assert META["golden_tx_sha256"] == hashlib.sha256(GOLDEN).hexdigest()
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    for r in ROWS:
        assert not r["accepted"] and r["stage"] == "applyTx", r["name"]
        if r["tx"] is not None:
            assert bytes.fromhex(r["tx"]) == _cases()[r["name"]].tx, r["name"]


def test_the_set_up_scripts_have_their_sizes() -> None:
    """Every reference script's ``originalBytesSize`` is the size the case is named for."""
    for ix, size in enumerate(m.REF_SIZES):
        out = m.devnet_entries()[TxIn(TxId(m.REF_TXID), ix)]
        assert ref_script_original_size(out) == size, ix


REF_ROWS = [r for r in ROWS if r["name"].startswith("ref-") or r["name"].startswith("redeemers")]


@pytest.mark.parametrize("row", REF_ROWS, ids=lambda r: r["name"])
def test_min_fee_equals_haskell_fee_too_small(row: dict[str, Any]) -> None:
    """``getConwayMinFeeTxUtxo`` (Conway/UTxO.hs:149-170) of the typed transaction."""
    tx = _typed(_tx_bytes(row))
    expected, supplied = m.fee_too_small(bytes.fromhex(row["err_cbor"]))  # type: ignore[misc]
    assert supplied == tx.body.raw.fee == m.LOW_FEE
    assert get_conway_min_fee_tx_utxo(PP, tx, _utxo(row["name"])) == Coin(expected)


def test_the_reference_script_sizes_cross_every_tier() -> None:
    """The cases' ``txNonDistinctRefScriptsSize`` as vibe reads it: on both sides of each
    25 600-byte tier, up to ``maxRefScriptSizePerTx`` (200 KiB) itself.
    """
    sizes = {}
    for r in REF_ROWS:
        raw = _typed(_tx_bytes(r)).body.raw
        sizes[r["name"]] = tx_non_distinct_ref_scripts_size(
            _utxo(r["name"]), raw.spend_inputs, raw.reference_inputs, ref_script_original_size
        )
    for name, size in sizes.items():
        tail = name.removeprefix("ref-")
        if tail.isdigit():
            assert size == int(tail), name
    assert sizes["ref-none"] == 0
    assert sizes["ref-plutus-v3"] == 6
    assert sizes["ref-spent-and-referenced"] == 30_045  # input 6 counts once
    assert sizes["ref-spent-only"] == 30_000
    assert sizes["ref-same-script-twice"] == 2 * 25_599  # once per input
    tiers = {s // m.STRIDE for s in sizes.values()}
    assert tiers == set(range(m.MAX_REF_SCRIPTS // m.STRIDE + 1))


@pytest.mark.parametrize("name", ["golden-tx", "golden-tx-ref-script"])
def test_golden_tx_min_fee_equals_haskell(name: str) -> None:
    """cardano-ledger's Conway golden ``tx.cbor`` (eras/conway/impl/golden/tx.cbor): its
    input is also its reference input, so a script there counts once.
    """
    (row,) = [r for r in ROWS if r["name"] == name]
    tx = _typed(_tx_bytes(row))
    expected, supplied = m.fee_too_small(bytes.fromhex(row["err_cbor"]))  # type: ignore[misc]
    assert supplied == tx.body.raw.fee
    assert get_conway_min_fee_tx_utxo(PP, tx, _utxo(name)) == Coin(expected)
    if name == "golden-tx-ref-script":
        (base,) = [r for r in ROWS if r["name"] == "golden-tx"]
        no_ref, _ = m.fee_too_small(bytes.fromhex(base["err_cbor"]))  # type: ignore[misc]
        # 25 600 bytes at 15/byte, then 4 400 at 18/byte (Conway/Tx.hs:126-145).
        assert expected - no_ref == 25_600 * 15 + 4_400 * 18


def _enc(out: Any) -> bytes:
    e = Encoder(Version(PP.cpp_protocol_version.major))
    enc_babbage_tx_out(e, out)
    return e.result()


OUT_ROWS = [r for r in ROWS if m.outputs_too_small(bytes.fromhex(r["err_cbor"])) is not None]


@pytest.mark.parametrize("row", OUT_ROWS, ids=lambda r: r["name"])
def test_min_coin_equals_haskell_babbage_output_too_small(row: dict[str, Any]) -> None:
    """The outputs below ``getMinCoinSizedTxOut`` of their original size are Haskell's, in
    order and with Haskell's coins; each one's re-encoding is Haskell's bytes, so
    ``getMinCoinTxOut`` (``babbageMinUTxOValue`` of ``mkSized``, Core.hs:405-408) is
    :func:`get_min_coin_tx_out`.
    """
    tx = _typed(_tx_bytes(row))
    haskell = m.outputs_too_small(bytes.fromhex(row["err_cbor"]))
    mine = []
    for sized in tx.body.raw.outputs:
        wire = sized.value
        original = original_cbor(wire)
        assert original is not None and len(original) == sized.size
        floor = babbage_min_utxo_value(PP, sized.size)
        if Coin(wire.amount.coin if hasattr(wire.amount, "coin") else wire.amount) < floor:
            mine.append((wire, original, floor))
    assert len(mine) == len(haskell), row["name"]  # type: ignore[arg-type]
    for (wire, original, floor), (h_out, h_coin) in zip(mine, haskell, strict=True):  # type: ignore[arg-type]
        compact = tx_out_from_wire(wire)
        assert _enc(compact) == h_out, row["name"]
        assert floor == Coin(h_coin), row["name"]
        assert get_min_coin_tx_out(PP, compact) == babbage_min_utxo_value(PP, len(h_out))
        assert get_min_coin_tx_out(PP, wire) == babbage_min_utxo_value(PP, len(h_out))


def test_the_output_cases_cover_every_kind() -> None:
    """Multi-asset, inline-datum, datum-hash and reference-script outputs, and outputs
    whose wire bytes are not Haskell's encoding (``getMinCoinTxOut`` differs there).
    """
    names = {r["name"] for r in OUT_ROWS}
    for kind in ("multi-asset", "inline-datum", "datum-hash", "reference-script", "all-fields"):
        assert f"outputs-{kind}" in names
    (row,) = [r for r in ROWS if r["name"] == "outputs-non-canonical"]
    haskell = m.outputs_too_small(bytes.fromhex(row["err_cbor"]))
    outs = _typed(_tx_bytes(row)).body.raw.outputs
    assert haskell is not None and len(haskell) == 3
    for sized, (h_out, h_coin) in zip(outs, haskell, strict=False):
        assert len(h_out) < sized.size  # re-encoded shorter than the wire bytes
        assert Coin(h_coin) == babbage_min_utxo_value(PP, sized.size)
        assert get_min_coin_tx_out(PP, sized.value) < Coin(h_coin)


# ---------------------------------------------------------------------------
# preview
# ---------------------------------------------------------------------------

PREVIEW_ROWS, PREVIEW_META = _load(m.PREVIEW_VECTORS)


def test_the_preview_freeze_has_haskell_min_fees() -> None:
    """At least 200 preview transactions, every one judged by ``applyTx`` with its
    minimum fee in ``FeeTooSmallUTxO`` (the fee rewritten to 65 536).
    """
    assert PREVIEW_META, "the preview freeze is missing"
    assert PREVIEW_META["oracle"]["target"] == "cardano-node 11.2.4"
    assert len(PREVIEW_ROWS) == PREVIEW_META["txs"] >= 200
    for r in PREVIEW_ROWS:
        assert not r["accepted"] and r["stage"] == "applyTx", r["txid"]
        assert r["supplied"] == m.PREVIEW_FEE < r["min_fee"], r["txid"]
    assert sum(1 for r in PREVIEW_ROWS if r["vibe_ref_scripts_size"] > 0) >= 100
    assert any(r["vibe_ref_scripts_size"] >= m.STRIDE for r in PREVIEW_ROWS)


@cache
def _preview() -> tuple[list[m.PreviewTx], dict[Any, Any], Any]:
    paths = m.preview_paths()
    assert paths is not None
    immutable, snap_a, _ = paths
    txs, utxo = m.preview_utxo(immutable, snap_a, PREVIEW_META["end_slot"])
    return txs, utxo, m.preview_pparams(snap_a)


def _preview_inputs_match() -> bool:
    paths = m.preview_paths()
    if paths is None or not PREVIEW_META:
        return False
    immutable, snap_a, _ = paths
    if not (snap_a / "tables").exists() or m.snapshot_slot(snap_a) != PREVIEW_META["start_slot"]:
        return False
    return (
        m.preview_inputs_digest(immutable, snap_a, PREVIEW_META["end_slot"])
        == (PREVIEW_META["inputs"])
    )


needs_preview = pytest.mark.skipif(
    not _preview_inputs_match(),
    reason="VIBE_PREVIEW_DB is not the preview ChainDB the freeze read (inputs' SHA-256)",
)


@pytest.mark.oracle  # the preview ChainDB and snapshot A are outside the repository (m7.0.15)
@needs_preview
def test_preview_min_fee_equals_haskell() -> None:
    """Every preview transaction: vibe's ``getConwayMinFeeTxUtxo`` over the UTxO it decodes
    from snapshot A and the earlier blocks is Haskell's ``FeeTooSmallUTxO`` minimum, for the
    rewritten transaction and for the original (the size is the same).
    """
    txs, utxo, pp = _preview()
    assert hashlib.sha256(pp.to_cbor()).hexdigest() == PREVIEW_META["pparams_sha256"]
    assert len(txs) == len(PREVIEW_ROWS)
    u = UTxO(utxo)
    for p, r in zip(txs, PREVIEW_ROWS, strict=True):
        assert (p.slot, p.ix, bytes(p.tx.tx_id()).hex()) == (r["slot"], r["ix"], r["txid"])
        assert hashlib.sha256(p.raw).hexdigest() == r["original_tx_sha256"]
        rewritten = m.with_fee(p.raw, p.tx, m.PREVIEW_FEE)
        assert hashlib.sha256(rewritten).hexdigest() == r["tx_sha256"]
        tx = _typed(rewritten)
        assert tx.size() == p.tx.size()
        assert get_conway_min_fee_tx_utxo(pp, tx, u) == Coin(r["min_fee"]), r["txid"]
        assert get_conway_min_fee_tx_utxo(pp, p.tx, u) == Coin(r["min_fee"]), r["txid"]
        raw = p.tx.body.raw
        size = tx_non_distinct_ref_scripts_size(
            u, raw.spend_inputs, raw.reference_inputs, ref_script_original_size
        )
        assert size == r["vibe_ref_scripts_size"], r["txid"]


# ---------------------------------------------------------------------------
# preview, reference-script tiers 2 and up (M7.4.5)
# ---------------------------------------------------------------------------

TIERS_ROWS, TIERS_META = _load(m.PREVIEW_TIERS_VECTORS)


def test_the_preview_tier_freeze_reaches_the_higher_tiers() -> None:
    """Every frozen transaction's reference scripts reach tier 2 or more (by vibe's
    reading), Haskell's ``applyTx`` gives its minimum fee in ``FeeTooSmallUTxO`` (the fee
    rewritten to 65 536), and the set reaches every tier the window has.
    """
    assert TIERS_META, "the preview tier freeze is missing"
    assert TIERS_META["oracle"]["target"] == "cardano-node 11.2.4"
    assert TIERS_META["selection"]["min_ref_scripts_size"] == m.TIERS_MIN == 2 * m.STRIDE
    assert len(TIERS_ROWS) == TIERS_META["txs"] >= 200
    for r in TIERS_ROWS:
        assert not r["accepted"] and r["stage"] == "applyTx", r["txid"]
        assert r["supplied"] == m.PREVIEW_FEE < r["min_fee"], r["txid"]
        assert r["vibe_ref_scripts_size"] >= m.TIERS_MIN, r["txid"]
    tiers = {r["vibe_ref_scripts_size"] // m.STRIDE for r in TIERS_ROWS}
    assert tiers == {int(t) for t in TIERS_META["selection"]["tiers"]}
    assert max(tiers) >= 7


@cache
def _tiers() -> tuple[list[m.PreviewTx], dict[Any, Any], Any]:
    paths = m.tiers_paths()
    assert paths is not None
    immutable, snap = paths
    keys = [(r["slot"], r["ix"]) for r in TIERS_ROWS]
    txs, utxo = m.tier_txs_and_utxo(immutable, snap, TIERS_META["end_slot"], keys)
    return txs, utxo, m.preview_pparams(snap)


def _tiers_inputs_match() -> bool:
    paths = m.tiers_paths()
    if paths is None:
        return False
    immutable, snap = paths
    if m.snapshot_slot(snap) != TIERS_META["start_slot"]:
        return False
    return m.tiers_inputs_digest(immutable, snap, TIERS_META["end_slot"]) == TIERS_META["inputs"]


needs_tiers = pytest.mark.skipif(
    not _tiers_inputs_match(),
    reason="VIBE_PREVIEW_DB is not the preview ChainDB the tier freeze read (inputs' SHA-256)",
)


@pytest.mark.oracle  # the preview ChainDB and its snapshot are outside the repository (m7.0.15)
@pytest.mark.timeout(3600)  # two passes over the 8,136 chunks of the window
@needs_tiers
def test_preview_tier_min_fee_equals_haskell() -> None:
    """Every frozen tier-2-and-up transaction: vibe's ``getConwayMinFeeTxUtxo``
    (``tierRefScriptFee`` over its reference scripts, Conway/Tx.hs:105-145) is Haskell's
    ``FeeTooSmallUTxO`` minimum, for the rewritten transaction and the original.
    """
    txs, utxo, pp = _tiers()
    assert hashlib.sha256(pp.to_cbor()).hexdigest() == TIERS_META["pparams_sha256"]
    assert len(txs) == len(TIERS_ROWS)
    u = UTxO(utxo)
    for p, r in zip(txs, TIERS_ROWS, strict=True):
        assert (p.slot, p.ix, bytes(p.tx.tx_id()).hex()) == (r["slot"], r["ix"], r["txid"])
        assert hashlib.sha256(p.raw).hexdigest() == r["original_tx_sha256"]
        rewritten = m.with_fee(p.raw, p.tx, m.PREVIEW_FEE)
        assert hashlib.sha256(rewritten).hexdigest() == r["tx_sha256"]
        tx = _typed(rewritten)
        assert tx.size() == p.tx.size()
        assert get_conway_min_fee_tx_utxo(pp, tx, u) == Coin(r["min_fee"]), r["txid"]
        assert get_conway_min_fee_tx_utxo(pp, p.tx, u) == Coin(r["min_fee"]), r["txid"]
        raw = p.tx.body.raw
        size = tx_non_distinct_ref_scripts_size(
            u, raw.spend_inputs, raw.reference_inputs, ref_script_original_size
        )
        assert size == r["vibe_ref_scripts_size"], r["txid"]
