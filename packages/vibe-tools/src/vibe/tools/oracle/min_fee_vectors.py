"""Conway's minimum fee and ``getMinCoinTxOut`` through the 11.2.4 ledger's ``applyTx``, frozen.

Module M7.4.5 (VNODE-457). The 11.2.4 ledger oracle has no minimum-fee op, but the
mempool's ``applyTx`` reports Haskell's numbers in its failures:

* ``FeeTooSmallUTxO (Mismatch supplied expected)``: ``expected`` is
  ``getMinFeeTxUtxo pp tx utxo`` (``feesOK``,
  vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/Utxo.hs:183-212),
  Conway's ``getConwayMinFeeTxUtxo`` (Conway/UTxO.hs:149-170): ``alonzoMinFeeTx`` of the
  transaction's size and execution units plus ``tierRefScriptFee`` of the reference
  scripts its spending and reference inputs point at (Conway/Tx.hs:105-145);
* ``BabbageOutputTooSmallUTxO [(TxOut, Coin)]``: each output below its minimum, as
  Haskell re-encodes it (``EncCBOR (BabbageTxOut era)``, which is ``mkSized``'s
  serialisation and so the size ``getMinCoinTxOut`` reads, Core.hs:405-408), with
  ``getMinCoinSizedTxOut`` of its original size (``babbageMinUTxOValue``,
  Babbage/TxOut.hs:678-701).

The predicates run under ``ValidateAll`` and every ``runTest`` failure is kept, and
Conway's LEDGER always runs UTXOW, and UTXOW always runs UTXO
(Conway/Rules/Ledger.hs:365-436), so a transaction that fails other checks still
reports its minimum fee once its fee is below it.

Two sets:

* **devnet** (always on, frozen under tests/conformance/vectors/ledger/min-fee/): the
  devnet-conway snapshot (tests/conformance/vectors/ledger/devnet-conway/) with outputs
  added to its UTxO table: the funding output of the ``pay`` key at ``FUND_TXID#0`` and
  outputs holding reference scripts at ``REF_TXID#i``. The cases (:func:`devnet_cases`):
  reference scripts whose sizes straddle every 25 600-byte tier up to the 200 KiB
  per-transaction limit, native and Plutus, an input both spent and referenced, two
  inputs holding the same script, redeemers (``getTotalExUnits``), cardano-ledger's
  Conway golden ``tx.cbor`` (with and without a reference script at its input), and
  transactions whose outputs are below the minimum: multi-asset, inline-datum, datum-hash
  and reference-script outputs, in both wire forms and with non-canonical encodings.
* **preview** (gated, frozen under tests/conformance/vectors/ledger/min-fee-preview/):
  every transaction of the preview blocks after a db-analyser 11.2.4 snapshot A up to
  the end slot, its fee field rewritten to 65536 in the same 4-byte head (so its size is
  unchanged and its fee is below any minimum), applied to the devnet state with A's
  current protocol parameters and the transaction's own inputs (spending, reference and
  collateral) as vibe decodes them from A's table and the earlier blocks. Only
  Haskell's answers and the inputs' SHA-256 are frozen.
* **preview-tiers** (gated, frozen under tests/conformance/vectors/ledger/min-fee-preview-tiers/):
  A to B reaches reference-script tiers 0 and 1 only, so this set runs from B to slot
  124,917,052 of a later preview ChainDB written by an 11.2.4 node (the same chain), and
  keeps the transactions whose reference scripts reach tier 2 or more by vibe's reading
  (all of tier 3 and up, every tenth of tier 2; :func:`select_tier_txs`), applied the
  same way with B's current protocol parameters.

Usage (needs the pinned oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.min_fee_vectors --run            # devnet: compute and freeze
    python -m vibe.tools.oracle.min_fee_vectors --check          # devnet: recompute, compare
    VIBE_PREVIEW_DB=... python -m vibe.tools.oracle.min_fee_vectors --run --set preview
    VIBE_PREVIEW_DB=... python -m vibe.tools.oracle.min_fee_vectors --run --set preview-tiers
"""

from __future__ import annotations

import argparse
import hashlib
import json
import mmap
import os
import shutil
import sys
import tempfile
import zlib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.tools.oracle import deleg_pool_vectors as dp
from vibe.tools.oracle.deleg_pool_vectors import sign as dp_sign

REPO = dp.REPO
VECTORS = dp.LEDGER / "min-fee"
PREVIEW_VECTORS = dp.LEDGER / "min-fee-preview"
DEFAULT_IMAGE = "vibe-node/ledger-oracle:11.2.4-e5"
GOLDEN_TX = REPO / "vendor/cardano-ledger/eras/conway/impl/golden/tx.cbor"

#: The outputs holding reference scripts (``REF_TXID#i``), and the funding output's id.
REF_TXID = b"\xe0" * 32
FUND_TXID = dp.FUND_TXID
FUNDS = dp.FUNDS
#: A fee below any minimum: the minimum is at least ``txFeePerByte × size`` > 0.
LOW_FEE = 0
#: The preview rewrite: the smallest fee with a 4-byte head (``0x1a``), below any minimum.
PREVIEW_FEE = 65_536
OUT_COIN = 5_000_000
STRIDE = 25_600
MAX_REF_SCRIPTS = 200 * 1024

#: (program 1.1.0 (lam c (con unit ()))): a PlutusV3 script's ``PlutusBinary``
#: (utxos_phase2_vectors.SCRIPTS["v3-pass"]); its ``originalBytesSize`` is 6.
PLUTUS_V3 = bytes.fromhex("450101002499")
#: The golden transaction's only input, also its reference input.
GOLDEN_INPUT = bytes.fromhex("ee155ace9c40292074cb6aff8c9ccdd273c81648ff1149ef36bcea6ebb8a3e25")


# -- CBOR helpers ----------------------------------------------------------------------------


def _uint_head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([(major << 5) | n])
    for info, width in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * width):
            return bytes([(major << 5) | info]) + n.to_bytes(width, "big")
    raise ValueError(n)


def native_script_of_size(size: int) -> bytes:
    """A ``Timelock`` whose serialisation (its ``originalBytesSize``) is exactly ``size`` bytes.

    ``RequireAllOf [RequireSignature kh, …, RequireTimeStart s, …]``: ``[1, [...]]``, each
    signature ``[0, h'28 bytes']`` 32 bytes and each time start ``[4, s]`` 3 or 4 bytes
    (Allegra/Scripts.hs ``encodeRaw``). ``size`` must be at least 3 (``[1, []]``).
    """
    kh = bytes(range(28))
    sig = b"\x82\x00\x58\x1c" + kh
    for head in (1, 2, 3):
        for a in range(32):  # 3-byte ``[4, 0]``
            for b in range(8):  # 4-byte ``[4, 24]``
                rest = size - 2 - head - 3 * a - 4 * b
                if rest < 0 or rest % 32:
                    continue
                k = rest // 32
                n = k + a + b
                if len(_uint_head(4, n)) != head:
                    continue
                out = (
                    b"\x82\x01"
                    + _uint_head(4, n)
                    + sig * k
                    + b"\x82\x04\x00" * a
                    + b"\x82\x04\x18\x18" * b
                )
                assert len(out) == size
                return out
    raise ValueError(f"no native script of {size} bytes")


# -- the UTxO table of a snapshot, streamed --------------------------------------------------


def _head(buf: Any, pos: int) -> tuple[int, int, int]:
    """``(major, argument, next position)`` of the CBOR head at ``pos`` (no indefinite)."""
    ib = buf[pos]
    major, info = ib >> 5, ib & 0x1F
    if info < 24:
        return major, info, pos + 1
    width = {24: 1, 25: 2, 26: 4, 27: 8}[info]
    return major, int.from_bytes(buf[pos + 1 : pos + 1 + width], "big"), pos + 1 + width


def scan_tables(path: Path, wanted: set[bytes]) -> dict[bytes, bytes]:
    """The entries of a ``tables`` file whose keys are in ``wanted``, without loading the rest.

    The file is ``[map]`` of ``encodeMemPack`` keys and values (``valuesMKEncoder``,
    ouroboros-consensus Tables.hs:276-282; a definite map up to 23 entries, then an
    indefinite one): ``wanted`` holds packed ``BigEndianTxIn`` keys (32 hash bytes, then
    the index big-endian, Shelley/Ledger/Ledger.hs:341-354), and each found key maps to
    its value item (the CBOR byte string around the MemPack ``TxOut``), which
    :func:`vibe.cardano.ledger.eras.shelley.ledger_state_codec.dec_share_tx_out` decodes.
    """
    out: dict[bytes, bytes] = {}
    with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as buf:
        if buf[0] != 0x81:
            raise ValueError(f"{path}: not [map]")
        pos = 1
        indef = buf[pos] == 0xBF
        if indef:
            pos += 1
            count = None
        else:
            major, count, pos = _head(buf, pos)
            if major != 5:
                raise ValueError(f"{path}: not a map")
        i = 0
        while (buf[pos] != 0xFF) if indef else (i < count):  # type: ignore[operator]
            major, n, p = _head(buf, pos)
            if major != 2:
                raise ValueError(f"{path}: a key is not a byte string")
            key = bytes(buf[p : p + n])
            pos = p + n
            vstart = pos
            major, n, p = _head(buf, pos)
            if major != 2:
                raise ValueError(f"{path}: a value is not a byte string")
            pos = p + n
            if key in wanted:
                out[key] = bytes(buf[vstart:pos])
            i += 1
    return out


def packed_key(txin: Any) -> bytes:
    """``packM`` of a ``BigEndianTxIn``: the table's key."""
    from vibe.cardano.ledger.core.tx_in import tx_in_id_bytes

    return tx_in_id_bytes(txin) + int(txin.index).to_bytes(2, "big")


def decode_table_value(item: bytes) -> Any:
    """A table value (the byte string around a MemPack ``TxOut``) as vibe's ``CompactTxOut``."""
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.core.tx_out import TxOutEra
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec

    return decode_full(
        Version(9), "TxOut", lambda d: nes_codec.dec_share_tx_out(d, TxOutEra.CONWAY), item
    )


# -- the set-up snapshot -----------------------------------------------------------------------


def write_snapshot(
    src: Path, dst: Path, entries: Mapping[Any, Any], pp_bytes: bytes | None = None
) -> Path:
    """``src``'s snapshot with ``entries`` added to its UTxO table, and with ``pp_bytes``
    (a ``ConwayPParams`` encoding) as the current parameters when given.

    The parameters are spliced into the ``ConwayGovState`` as
    :func:`vibe.tools.oracle.deleg_pool_vectors.setup_nes` does; nothing else changes.
    """
    import dataclasses as dc

    from vibe.cardano.consensus.ledger.tables import InMemoryUTxOTables, iter_tables
    from vibe.cardano.consensus.shelley.snapshot_codec import (
        decode_snapshot_state,
        decode_snapshot_tables,
        encode_snapshot_state,
        encode_snapshot_tables,
    )
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import UndecodedGovState

    data = (src / "state").read_bytes()
    st = decode_snapshot_state(data)
    if encode_snapshot_state(st) != data:
        raise ValueError(f"{src}: the state file does not round-trip")
    ledger = st.ledger_state
    new = data
    if pp_bytes is not None:
        cur = ledger.current
        sls = cur.current_state
        nes = sls.shelley_ledger_state
        es = nes.nes_es
        ls = es.es_l_state
        us = ls.ls_utxo_state
        gov = us.utxos_gov_state
        if not isinstance(gov, UndecodedGovState):
            raise TypeError(type(gov).__name__)
        gov2 = dc.replace(gov, raw=dp._splice_cur_pparams(gov.raw, pp_bytes))
        ls2 = dc.replace(ls, ls_utxo_state=dc.replace(us, utxos_gov_state=gov2))
        nes2 = dc.replace(nes, nes_es=dc.replace(es, es_l_state=ls2))
        sls2 = dc.replace(sls, shelley_ledger_state=nes2)
        ledger = dc.replace(ledger, current=dc.replace(cur, current_state=sls2))
        new = encode_snapshot_state(dc.replace(st, ledger_state=ledger))
    tdata = (src / "tables").read_bytes()
    tables = decode_snapshot_tables(st.ledger_state, tdata)
    merged = dict(iter_tables(tables))
    merged.update(entries)
    tnew = encode_snapshot_tables(ledger, InMemoryUTxOTables(merged))
    out = dst / src.name
    out.mkdir(parents=True)
    (out / "state").write_bytes(new)
    (out / "tables").write_bytes(tnew)
    meta = json.loads((src / "meta").read_text())
    meta["checksum"] = zlib.crc32(f"{zlib.crc32(new)}{zlib.crc32(tnew)}".encode())
    (out / "meta").write_text(json.dumps(meta))
    return out


def devnet_snapshot() -> tuple[Path, Path]:
    """The devnet-conway fixture's snapshot directory and node configuration."""
    fixture = dp.FIXTURE
    snap = fixture / "snapshot" / json.loads((fixture / "chain.json").read_text())["snapshot"]
    return snap, (fixture / "env/configuration.yaml")


# -- the devnet cases ------------------------------------------------------------------------

#: Reference-script sizes (bytes) of the ``REF_TXID`` outputs, by output index; at
#: :data:`PLUTUS_IX` the PlutusV3 script :data:`PLUTUS_V3` (6 bytes) instead. Outputs 1
#: and 13 hold the same script.
REF_SIZES: tuple[int, ...] = (
    45,
    25_599,
    25_600,
    25_601,
    51_200,
    6,
    30_000,
    50_000,
    52_400,
    51_200,
    51_200,
    51_200,
    51_199,
    25_599,
)
PLUTUS_IX = 5


def _ref(ix: int) -> tuple[bytes, int]:
    return REF_TXID, ix


def devnet_entries() -> dict[Any, Any]:
    """The outputs added to the devnet table: ``FUND_TXID#0`` and every ``REF_TXID#i``.

    All are the ``pay`` key's (an enterprise testnet address), 10 ADA each but the
    funding output; ``REF_TXID#i`` holds a native script of ``REF_SIZES[i]`` bytes, or
    at :data:`PLUTUS_IX` the PlutusV3 script :data:`PLUTUS_V3`. The golden
    transaction's input (``GOLDEN_INPUT#0``) is added by the case that needs it.
    """
    from vibe.cardano.core_types import TxId, TxIn
    from vibe.cardano.ledger.core.tx_out import NativeScript, PlutusScript, mk_tx_out

    addr = dp.pay_address()
    out: dict[Any, Any] = {TxIn(TxId(FUND_TXID), 0): mk_tx_out(addr, FUNDS)}
    for ix, size in enumerate(REF_SIZES):
        script: Any = (
            PlutusScript(2, PLUTUS_V3)
            if ix == PLUTUS_IX
            else NativeScript(native_script_of_size(size))
        )
        out[TxIn(TxId(REF_TXID), ix)] = mk_tx_out(addr, 10_000_000, script=script)
    return out


def golden_input_entry(script_size: int | None) -> dict[Any, Any]:
    """``GOLDEN_INPUT#0``, holding a native reference script of ``script_size`` bytes or none.

    The golden's only input must exist: a transaction whose inputs are all missing is
    refused by Conway's MEMPOOL rule before LEDGER runs ("All inputs are spent",
    Conway/Rules/Mempool.hs:117-123).
    """
    from vibe.cardano.core_types import TxId, TxIn
    from vibe.cardano.ledger.core.tx_out import NativeScript, mk_tx_out

    script = None if script_size is None else NativeScript(native_script_of_size(script_size))
    return {TxIn(TxId(GOLDEN_INPUT), 0): mk_tx_out(dp.pay_address(), 10_000_000, script=script)}


GOLDEN_REF_SCRIPT = 30_000


def _enc() -> Any:
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder

    return Encoder(Version(11))


def _signed(body: bytes, redeemers: bytes | None = None) -> bytes:
    """``[body, {0: [pay's witness], 5: redeemers?}, true, null]``."""
    txid = hashlib.blake2b(body, digest_size=32).digest()
    t = _enc()
    t.encode_list_len(4)
    t.encode_pre_encoded(body)
    t.encode_map_len(1 if redeemers is None else 2)
    t.encode_word(0), t.encode_tag(258), t.encode_list_len(1)
    t.encode_list_len(2), t.encode_bytes(dp.vkey("pay")), t.encode_bytes(dp_sign("pay", txid))
    if redeemers is not None:
        t.encode_word(5)
        t.encode_pre_encoded(redeemers)
    t.encode_bool(True), t.encode_null()
    return t.result()


def _ins(e: Any, ins: Sequence[tuple[bytes, int]]) -> None:
    e.encode_tag(258), e.encode_list_len(len(ins))
    for txid, ix in sorted(ins):
        e.encode_list_len(2), e.encode_bytes(txid), e.encode_word(ix)


def ref_tx(spend: Sequence[int], refs: Sequence[int], redeemers: bytes | None = None) -> bytes:
    """Spend ``FUND_TXID#0`` (and ``REF_TXID#i`` for ``i`` in ``spend``), reference
    ``REF_TXID#i`` for ``i`` in ``refs``, pay everything back but :data:`LOW_FEE`.
    """
    ins = [(FUND_TXID, 0), *(_ref(i) for i in spend)]
    total = FUNDS + 10_000_000 * len(spend)
    b = _enc()
    b.encode_map_len(4 if refs else 3)
    b.encode_word(0), _ins(b, ins)
    (
        b.encode_word(1),
        b.encode_list_len(1),
        b.encode_list_len(2),
        b.encode_bytes(dp.pay_address()),
        b.encode_word(total - LOW_FEE),
    )
    b.encode_word(2), b.encode_word(LOW_FEE)
    if refs:
        b.encode_word(18), _ins(b, [_ref(i) for i in refs])
    return _signed(b.result(), redeemers)


def _redeemers(units: Sequence[tuple[int, int]]) -> bytes:
    """The map form ``{[tag, ix]: [data, [mem, steps]]}`` of spending redeemers."""
    e = _enc()
    e.encode_map_len(len(units))
    for ix, (mem, steps) in enumerate(units):
        e.encode_list_len(2), e.encode_word(0), e.encode_word(ix)
        (
            e.encode_list_len(2),
            e.encode_word(0),
            e.encode_list_len(2),
            e.encode_word(mem),
            e.encode_word(steps),
        )
    return e.result()


#: Output cases for ``getMinCoinTxOut``: the outputs' CBOR, each 1 lovelace (too small).
def _output_cases() -> dict[str, list[bytes]]:
    addr = dp.pay_address()
    pid = [bytes([i]) * 28 for i in (1, 2, 3)]
    one = b"\x01"

    def coin(n: int, wide: bool = False) -> bytes:
        return (b"\x1a" + n.to_bytes(4, "big")) if wide else _uint_head(0, n)

    def ma(
        policies: Sequence[tuple[bytes, Sequence[tuple[bytes, int]]]], indef: bool = False
    ) -> bytes:
        if indef:
            out = b"\xbf"
            for p, assets in policies:
                out += b"\x58\x1c" + p + b"\xbf"
                for name, q in assets:
                    out += _uint_head(2, len(name)) + name + _uint_head(0, q)
                out += b"\xff"
            return out + b"\xff"
        out = _uint_head(5, len(policies))
        for p, assets in policies:
            out += b"\x58\x1c" + p + _uint_head(5, len(assets))
            for name, q in assets:
                out += _uint_head(2, len(name)) + name + _uint_head(0, q)
        return out

    assets = [
        (pid[0], [(b"", 1), (b"a", 2), (b"long-asset-name-32-bytes-long!!!", 3)]),
        (pid[1], [(b"x" * 5, 1000)]),
        (pid[2], [(bytes(range(i, i + 8)), i + 1) for i in range(6)]),
    ]
    value_ma = b"\x82" + coin(1) + ma(assets)
    datum_hash = bytes(range(32))
    small_data = b"\x9f\x01\x02\x03\xff"  # an indefinite list of 3 ints (PlutusData)
    # A 1000-byte bytestring datum, in 64-byte chunks (``PlutusCore.Data``'s limit).
    big_data = b"\x5f" + b"".join(b"\x58\x40" + b"\xab" * 64 for _ in range(15))
    big_data += b"\x58\x28" + b"\xab" * 40 + b"\xff"
    native_ref = native_script_of_size(200)

    def mp(*fields: tuple[int, bytes]) -> bytes:
        return _uint_head(5, len(fields)) + b"".join(_uint_head(0, k) + v for k, v in fields)

    def tag24(b: bytes) -> bytes:
        return b"\xd8\x18" + _uint_head(2, len(b)) + b

    a = _uint_head(2, len(addr)) + addr
    return {
        "ada-only-array": [b"\x82" + a + coin(1)],
        "ada-only-map": [mp((0, a), (1, coin(1)))],
        "multi-asset": [b"\x82" + a + value_ma, mp((0, a), (1, value_ma))],
        "inline-datum": [
            mp((0, a), (1, coin(1)), (2, b"\x82\x01" + tag24(small_data))),
            mp((0, a), (1, coin(1)), (2, b"\x82\x01" + tag24(big_data))),
        ],
        "datum-hash": [
            b"\x83" + a + coin(1) + b"\x58\x20" + datum_hash,
            mp((0, a), (1, coin(1)), (2, b"\x82\x00\x58\x20" + datum_hash)),
        ],
        "reference-script": [
            mp((0, a), (1, coin(1)), (3, tag24(b"\x82\x00" + native_ref))),
            mp((0, a), (1, coin(1)), (3, tag24(b"\x82\x03" + _uint_head(2, 6) + PLUTUS_V3))),
        ],
        "all-fields": [
            mp(
                (0, a),
                (1, value_ma),
                (2, b"\x82\x01" + tag24(big_data)),
                (3, tag24(b"\x82\x02" + _uint_head(2, 6) + PLUTUS_V3)),
            )
        ],
        # Non-canonical wire forms: Haskell's minimum reads the original size, its
        # re-encoding (getMinCoinTxOut's) is canonical.
        "non-canonical": [
            b"\x82" + a + coin(1, wide=True),
            b"\x82" + a + b"\x82" + coin(1, wide=True) + ma(assets, indef=True),
            mp((0, a), (1, b"\x82" + coin(1) + ma(assets, indef=True))),
        ],
    }


def outputs_tx(outs: Sequence[bytes]) -> bytes:
    """Spend ``FUND_TXID#0``, pay ``outs`` and the change, with :data:`OUT_COIN` margin.

    The fee is enough (1 ADA), so only the output checks (and the value conservation for
    multi-asset outputs, which mint nothing) fail.
    """
    fee = 1_000_000
    b = _enc()
    b.encode_map_len(3)
    b.encode_word(0), _ins(b, [(FUND_TXID, 0)])
    b.encode_word(1), b.encode_list_len(len(outs) + 1)
    for o in outs:
        b.encode_pre_encoded(o)
    b.encode_list_len(2), b.encode_bytes(dp.pay_address()), b.encode_word(FUNDS - fee - len(outs))
    b.encode_word(2), b.encode_word(fee)
    return _signed(b.result())


@dataclass(frozen=True, slots=True)
class Case:
    """One devnet case: its transaction and the extra UTxO entries it needs."""

    name: str
    tx: bytes
    extra: Mapping[Any, Any]


def devnet_cases() -> list[Case]:
    """The devnet cases (see the module doc), in freeze order."""
    cases: list[Case] = []
    tiers: dict[str, tuple[list[int], list[int]]] = {
        "ref-none": ([], []),
        "ref-native-45": ([], [0]),
        "ref-plutus-v3": ([], [PLUTUS_IX]),
        "ref-25599": ([], [1]),
        "ref-25600": ([], [2]),
        "ref-25601": ([], [3]),
        "ref-51199": ([], [1, 2]),
        "ref-51200": ([], [4]),
        "ref-51201": ([], [2, 3]),
        "ref-76800": ([], [2, 4]),
        "ref-76801": ([], [3, 4]),
        "ref-102400": ([], [4, 9]),
        "ref-128000": ([], [4, 9, 2]),
        "ref-153600": ([], [4, 9, 10]),
        "ref-153601": ([], [4, 9, 3, 2]),
        "ref-179200": ([], [4, 9, 10, 2]),
        "ref-204799": ([], [4, 9, 10, 12]),
        "ref-204800": ([], [4, 9, 10, 11]),
        "ref-mixed": ([], [0, PLUTUS_IX, 7, 8]),
        "ref-spent-and-referenced": ([6], [6, 0]),
        "ref-spent-only": ([6], []),
        "ref-same-script-twice": ([], [1, 13]),
    }
    for name, (spend, refs) in tiers.items():
        cases.append(Case(name, ref_tx(spend, refs), {}))
    cases.append(Case("redeemers", ref_tx([], [0], _redeemers([(1_000, 1_000_000)])), {}))
    cases.append(
        Case(
            "redeemers-two",
            ref_tx([], [3], _redeemers([(123_456, 98_765_432), (7, 11)])),
            {},
        )
    )
    golden = GOLDEN_TX.read_bytes()
    cases.append(Case("golden-tx", golden, golden_input_entry(None)))
    cases.append(Case("golden-tx-ref-script", golden, golden_input_entry(GOLDEN_REF_SCRIPT)))
    for name, outs in _output_cases().items():
        cases.append(Case(f"outputs-{name}", outputs_tx(outs), {}))
    return cases


# -- reading Haskell's failures ---------------------------------------------------------------

#: ``ConwayUtxoPredFailure`` tags (Conway/Rules/Utxo.hs:322-348).
FEE_TOO_SMALL_TAG = 5
OUTPUT_TOO_SMALL_TAG = 21
#: Conway's index in the HFC ``NS`` of an ``ApplyTxErr``.
CONWAY_INDEX = 6


def _raw(d: Any) -> bytes:
    return d.with_slice(lambda d: d.skip_term())[1]  # type: ignore[no-any-return]


def utxo_failures(err_cbor: bytes) -> list[bytes]:
    """The ``ConwayUtxoPredFailure`` items of an N2C ``ApplyTxErr``, in order.

    ``[[6, [ledger failure, …]]]`` (``encodeEitherMismatch`` around ``encodeNS``,
    ouroboros-consensus HardFork/Combinator/Serialisation/Common.hs:540-550), each
    ``ConwayUtxowFailure`` ``[1, utxow]`` and its ``UtxoFailure`` ``[0, utxo]``
    (Conway/Rules/Ledger.hs and Utxow.hs ``EncCBOR``).
    """
    from vibe.cardano.binary.decoding import Version, decode_full_decoder

    def items(d: Any) -> list[bytes]:
        d.decode_list_len_of(1)
        d.decode_list_len_of(2)
        if d.decode_word8() != CONWAY_INDEX:
            raise ValueError("not a Conway ApplyTxErr")
        n = d.decode_list_len_or_indef()  # a ``NonEmpty``: indefinite past 23 items
        if n is not None:
            return [_raw(d) for _ in range(n)]
        out = []
        while not d.decode_break_or():
            out.append(_raw(d))
        return out

    def peel(d: Any) -> bytes | None:
        n = d.decode_list_len()
        if d.decode_word() != 1 or n != 2:  # not ``ConwayUtxowFailure``
            for _ in range(n - 1):
                d.skip_term()
            return None
        n = d.decode_list_len()
        if d.decode_word() != 0 or n != 2:  # not ``UtxoFailure``
            for _ in range(n - 1):
                d.skip_term()
            return None
        return _raw(d)

    out = []
    for item in decode_full_decoder(Version(9), "ApplyTxErr", items, err_cbor):
        got = decode_full_decoder(Version(9), "item", peel, item)
        if got is not None:
            out.append(got)
    return out


def _tagged(err_cbor: bytes, tag: int) -> list[bytes]:
    from vibe.cardano.binary.decoding import Version, decode_full_decoder

    def tag_of(d: Any) -> int:
        d.decode_list_len()
        t = d.decode_word()
        while d.peek_available():
            d.skip_term()
        return int(t)

    return [
        f
        for f in utxo_failures(err_cbor)
        if decode_full_decoder(Version(9), "item", tag_of, f) == tag
    ]


def fee_too_small(err_cbor: bytes) -> tuple[int, int] | None:
    """``(expected, supplied)`` of the ``FeeTooSmallUTxO``, encoded ``[5, expected,
    supplied]`` (``swapMismatch``, Conway/Rules/Utxo.hs:331), or ``None``.
    """
    from vibe.cardano.binary.decoding import Version, decode_full_decoder

    found = _tagged(err_cbor, FEE_TOO_SMALL_TAG)
    if not found:
        return None
    (f,) = found

    def go(d: Any) -> tuple[int, int]:
        d.decode_list_len_of(3)
        d.decode_word()
        return int(d.decode_word64()), int(d.decode_word64())

    return decode_full_decoder(Version(9), "FeeTooSmallUTxO", go, f)  # type: ignore[no-any-return]


def outputs_too_small(err_cbor: bytes) -> list[tuple[bytes, int]] | None:
    """The ``(TxOut, Coin)`` pairs of the ``BabbageOutputTooSmallUTxO`` (``[21, [[out,
    coin], …]]``, Conway/Rules/Utxo.hs:347), each output as Haskell encodes it, or
    ``None``.
    """
    from vibe.cardano.binary.decoding import Version, decode_full_decoder

    found = _tagged(err_cbor, OUTPUT_TOO_SMALL_TAG)
    if not found:
        return None
    (f,) = found

    def go(d: Any) -> list[tuple[bytes, int]]:
        d.decode_list_len_of(2)
        d.decode_word()
        out = []
        for _ in range(d.decode_list_len()):
            d.decode_list_len_of(2)
            out.append((_raw(d), int(d.decode_word64())))
        return out

    return decode_full_decoder(Version(9), "BabbageOutputTooSmallUTxO", go, f)  # type: ignore[no-any-return]


# -- running the oracle --------------------------------------------------------------------


def _oracle(mounts: Sequence[str], image: str | None) -> Any:
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle

    return SubprocessLedgerOracle(mounts=list(mounts), image=image or DEFAULT_IMAGE)


def _row(name: str, tx: bytes, a: Any) -> dict[str, Any]:
    return {
        "name": name,
        "tx_sha256": hashlib.sha256(tx).hexdigest(),
        "accepted": a.accepted,
        "stage": a.stage,
        "era_err_text": a.era_err_text,
        "err_cbor": None if a.err_cbor is None else a.err_cbor.hex(),
    }


def compute_devnet(image: str | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Every devnet case through ``applyTx``, each on its own set-up state when it adds
    entries, else on the shared one; ``(rows, meta)``.
    """
    from vibe.tools.oracle.ledger import require_freezable

    snap, cfg = devnet_snapshot()
    work = Path(tempfile.mkdtemp(prefix="vibe-min-fee-"))
    rows: list[dict[str, Any]] = []
    base = devnet_entries()
    try:
        with _oracle([str(dp.FIXTURE.resolve()), str(work.resolve())], image) as oracle:
            states: dict[tuple[Any, ...], int] = {}
            pparams_cbor: str | None = None
            for case in devnet_cases():
                key = tuple(sorted((packed_key(k), v.packed) for k, v in case.extra.items()))
                if key not in states:
                    path = write_snapshot(snap, work / f"s{len(states)}", {**base, **case.extra})
                    s = oracle.load_snapshot(str(path.resolve()), str(cfg.resolve()))
                    t = oracle.tick(s)
                    states[key] = t
                    if pparams_cbor is None:
                        pparams_cbor = str(oracle.digests_detailed(t)["pparams_cbor"])
                a = oracle.apply_tx_detailed(states[key], case.tx, intervene=True)
                if a.accepted and a.state_id is not None:
                    oracle.drop_state(a.state_id)
                row = _row(case.name, case.tx, a)
                row["tx"] = case.tx.hex() if case.tx != GOLDEN_TX.read_bytes() else None
                rows.append(row)
            iid = oracle.image_id
            target = oracle.version().get("target")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    meta = {
        "oracle": {"image_id": require_freezable(iid), "target": target},
        "fixture": dp.FIXTURE.relative_to(REPO).as_posix(),
        "golden_tx_sha256": hashlib.sha256(GOLDEN_TX.read_bytes()).hexdigest(),
        "pparams_cbor": pparams_cbor,
        "cases": [r["name"] for r in rows],
    }
    return rows, meta


# -- the preview set -------------------------------------------------------------------------


def preview_paths() -> tuple[Path, Path, Path] | None:
    """``(immutable, snapshot A, end slot marker)`` from ``VIBE_PREVIEW_DB`` (and
    ``VIBE_PREVIEW_SNAPSHOT_A``), or ``None`` when unset.
    """
    db = os.environ.get("VIBE_PREVIEW_DB")
    if not db:
        return None
    root = Path(db)
    immutable = root / "immutable" if (root / "immutable").is_dir() else root
    snap_a = os.environ.get("VIBE_PREVIEW_SNAPSHOT_A")
    a = Path(snap_a) if snap_a else root / "ledger" / "89735034_db-analyser"
    end = os.environ.get("VIBE_PREVIEW_SNAPSHOT_B")
    b = Path(end) if end else root / "ledger" / "89771093_db-analyser"
    return immutable, a, b


def snapshot_slot(snapshot: Path) -> int:
    return int(snapshot.name.split("_", 1)[0])


@dataclass(frozen=True, slots=True)
class PreviewTx:
    """One preview transaction, its block, and its index there."""

    slot: int
    block_hash: bytes
    ix: int
    raw: bytes  # ``[body, wits, flag, aux]``: the mempool's form
    tx: Any  # the typed ConwayTx


def preview_txs(immutable: Path, after_slot: int, end_slot: int) -> Iterator[PreviewTx]:
    """Every transaction of the blocks after ``after_slot`` up to ``end_slot``."""
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.eras import block as lb
    from vibe.cardano.ledger.eras.conway.block_body import TX_PARTS, conway_block_txs
    from vibe.tools.conformance.blockdiff import chunks_between, read_immutable

    for b in read_immutable(immutable, chunks_between(immutable, after_slot, end_slot)):
        if not after_slot < b.slot <= end_slot:
            continue
        d = VersionedDecoder(b.raw, Version(9))
        d.decode_list_len()
        if d.decode_word() != 7:  # the Conway block's tag in the disk encoding
            raise ValueError(f"block at {b.slot} is not a Conway block")
        blk = lb.decode_block(d, "Conway", TX_PARTS)
        for ix, tx in enumerate(conway_block_txs(blk.block_body)):
            yield PreviewTx(b.slot, b.hash, ix, tx.to_cbor(), tx)


def needed_inputs(tx: Any) -> set[Any]:
    """Every input a transaction's rules read: spending, reference and collateral."""
    raw = tx.body.raw
    return set(raw.spend_inputs) | set(raw.reference_inputs) | set(raw.collateral_inputs)


def produced(tx: Any) -> dict[Any, Any]:
    """The outputs a transaction adds (``txouts``, and the collateral return of an
    ``IsValid False`` transaction at ``TxIn txId (length outputs)``,
    Babbage/Rules/Utxo.hs:464-500), as vibe's in-state ``CompactTxOut``.
    """
    from vibe.cardano.core_types import TxIn
    from vibe.cardano.ledger.core.tx_out import tx_out_from_wire

    def wire(o: Any) -> Any:
        return tx_out_from_wire(getattr(o, "value", o))  # a ``SizedTxOut`` carries ``value``

    raw = tx.body.raw
    txid = tx.tx_id()
    if tx.is_valid:
        return {TxIn(txid, i): wire(o) for i, o in enumerate(raw.outputs)}
    if raw.collateral_return is None:
        return {}
    return {TxIn(txid, len(raw.outputs)): wire(raw.collateral_return)}


def preview_utxo(
    immutable: Path, snapshot_a: Path, end_slot: int
) -> tuple[list[PreviewTx], dict[Any, Any]]:
    """The preview transactions and the restricted UTxO they read, from vibe's decoding of
    snapshot A's table and of the earlier blocks' outputs.
    """
    from vibe.cardano.core_types import TxId, TxIn

    txs = list(preview_txs(immutable, snapshot_slot(snapshot_a), end_slot))
    later: dict[Any, Any] = {}
    wanted: set[Any] = set()
    for p in txs:
        for i in needed_inputs(p.tx):
            if i not in later:
                wanted.add(i)
        later.update(produced(p.tx))
    found = scan_tables(snapshot_a / "tables", {packed_key(i) for i in wanted})
    utxo: dict[Any, Any] = {}
    for k, v in found.items():
        utxo[TxIn(TxId(k[:32]), int.from_bytes(k[32:], "big"))] = decode_table_value(v)
    for p in txs:
        for i in needed_inputs(p.tx):
            if i in later and i not in utxo:
                utxo[i] = later[i]
    return txs, utxo


def with_fee(raw_tx: bytes, tx: Any, fee: int) -> bytes:
    """The transaction with its body's fee field (key 2) rewritten to ``fee`` in the same
    4-byte head, so the size is unchanged.
    """
    body = tx.body.original_bytes()
    old = tx.body.raw.fee
    needle = b"\x02\x1a" + int(old).to_bytes(4, "big")
    if body.count(needle) != 1:
        raise ValueError(f"fee {old} is not a unique 4-byte field in the body")
    new_body = body.replace(needle, b"\x02\x1a" + fee.to_bytes(4, "big"))
    i = raw_tx.index(body)
    return raw_tx[:i] + new_body + raw_tx[i + len(body) :]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def preview_inputs_digest(immutable: Path, snapshot_a: Path, end_slot: int) -> dict[str, Any]:
    """SHA-256 of every input file (no paths): snapshot A's files and the chunks read."""
    from vibe.tools.conformance.blockdiff import chunks_between

    out: dict[str, Any] = {
        "snapshot_a": {n: sha256_file(snapshot_a / n) for n in ("state", "tables", "meta")},
        "chunks": {},
    }
    for c in chunks_between(immutable, snapshot_slot(snapshot_a), end_slot):
        for ext in ("chunk", "secondary"):
            out["chunks"][f"{c}.{ext}"] = sha256_file(immutable / f"{c}.{ext}")
    return out


def preview_pparams(snapshot_a: Path) -> Any:
    """Snapshot A's current ``ConwayPParams`` as vibe decodes them."""
    from vibe.cardano.consensus.shelley.snapshot_codec import decode_snapshot_state
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state

    st = decode_snapshot_state((snapshot_a / "state").read_bytes())
    nes = st.ledger_state.current.current_state.shelley_ledger_state
    return cur_pparams_epoch_state(nes.nes_es)


def compute_preview(
    immutable: Path, snapshot_a: Path, end_slot: int, image: str | None = None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Every preview transaction, fee rewritten, through ``applyTx``; ``(rows, meta)``."""
    txs, utxo = preview_utxo(immutable, snapshot_a, end_slot)
    rows, meta = _apply_preview(txs, utxo, preview_pparams(snapshot_a), image)
    meta = {
        **meta,
        "start_slot": snapshot_slot(snapshot_a),
        "end_slot": end_slot,
        "inputs": preview_inputs_digest(immutable, snapshot_a, end_slot),
    }
    return rows, meta


def _apply_preview(
    txs: Sequence[PreviewTx], utxo: dict[Any, Any], pp: Any, image: str | None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """``txs``, fee rewritten, through ``applyTx`` on the devnet state with ``utxo`` added
    and ``pp`` as the current parameters; ``(rows, meta)`` without the inputs.
    """
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.eras.conway.rules.bbody import ref_script_original_size
    from vibe.cardano.ledger.eras.conway.utxo import tx_non_distinct_ref_scripts_size
    from vibe.tools.oracle.ledger import require_freezable

    u = UTxO(utxo)
    snap, cfg = devnet_snapshot()
    work = Path(tempfile.mkdtemp(prefix="vibe-min-fee-preview-"))
    rows: list[dict[str, Any]] = []
    try:
        with _oracle([str(dp.FIXTURE.resolve()), str(work.resolve())], image) as oracle:
            path = write_snapshot(snap, work / "s", utxo, pp.to_cbor())
            s = oracle.load_snapshot(str(path.resolve()), str(cfg.resolve()))
            t = oracle.tick(s)
            pparams_cbor = str(oracle.digests_detailed(t)["pparams_cbor"])
            for p in txs:
                tx = with_fee(p.raw, p.tx, PREVIEW_FEE)
                a = oracle.apply_tx_detailed(t, tx, intervene=True)
                if a.accepted and a.state_id is not None:
                    oracle.drop_state(a.state_id)
                fee = None if a.err_cbor is None else fee_too_small(a.err_cbor)
                rows.append(
                    {
                        "slot": p.slot,
                        "block_hash": p.block_hash.hex(),
                        "ix": p.ix,
                        "txid": bytes(p.tx.tx_id()).hex(),
                        "tx_sha256": hashlib.sha256(tx).hexdigest(),
                        "original_tx_sha256": hashlib.sha256(p.raw).hexdigest(),
                        "accepted": a.accepted,
                        "stage": a.stage,
                        "err_cbor_sha256": None
                        if a.err_cbor is None
                        else hashlib.sha256(a.err_cbor).hexdigest(),
                        "min_fee": None if fee is None else fee[0],
                        "supplied": None if fee is None else fee[1],
                        # vibe's reading, to show the tiers the set covers (the gated
                        # test recomputes it); every other field is Haskell's answer.
                        "vibe_ref_scripts_size": tx_non_distinct_ref_scripts_size(
                            u,
                            p.tx.body.raw.spend_inputs,
                            p.tx.body.raw.reference_inputs,
                            ref_script_original_size,
                        ),
                    }
                )
            iid = oracle.image_id
            target = oracle.version().get("target")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    meta = {
        "oracle": {"image_id": require_freezable(iid), "target": target},
        "fixture": dp.FIXTURE.relative_to(REPO).as_posix(),
        "fee": PREVIEW_FEE,
        "txs": len(rows),
        "pparams_sha256": hashlib.sha256(bytes.fromhex(pparams_cbor)).hexdigest(),
    }
    return rows, meta


# -- the preview tier set (M7.4.5: reference-script tiers 2 and up) -------------------------

#: Frozen under tests/conformance/vectors/ledger/min-fee-preview-tiers/. The window is
#: from db-analyser 11.2.4 snapshot B of the preview set (the end of A to B) to the
#: slot of a later 11.2.4 node snapshot of the same chain, in a later preview ChainDB
#: (``VIBE_PREVIEW_DB``; ``VIBE_PREVIEW_TIERS_SNAPSHOT`` names the start snapshot when it
#: is not at ``ledger/89771093_db-analyser``).
PREVIEW_TIERS_VECTORS = dp.LEDGER / "min-fee-preview-tiers"
TIERS_SNAPSHOT = "89771093_db-analyser"
TIERS_END_SLOT = 124_917_052
#: The transactions frozen: reference scripts of at least two tiers (``tierRefScriptFee``
#: charges the 25,600-byte tiers at growing prices, Conway/Tx.hs:105-145); every one of
#: tier 3 and up and every :data:`TIERS_SAMPLE`-th of tier 2, in chain order.
TIERS_MIN = 2 * STRIDE
TIERS_SAMPLE = 10


def tiers_paths() -> tuple[Path, Path] | None:
    """``(immutable, start snapshot)`` of the tier set.

    ``None`` without ``VIBE_PREVIEW_DB``, or when the start snapshot it names has no
    ``tables`` file: the preview database is external data, never committed evidence.
    """
    db = os.environ.get("VIBE_PREVIEW_DB")
    if not db:
        return None
    root = Path(db)
    immutable = root / "immutable" if (root / "immutable").is_dir() else root
    env_snap = os.environ.get("VIBE_PREVIEW_TIERS_SNAPSHOT")
    snap = Path(env_snap) if env_snap else root / "ledger" / TIERS_SNAPSHOT
    if not (snap / "tables").is_file():
        return None
    return immutable, snap


def table_ref_script_sizes(path: Path) -> dict[Any, int]:
    """``originalBytesSize`` of the reference script of every table entry holding one.

    Only a ``TxOutCompactRefScript`` carries a script (MemPack tag 5, the first byte of
    the value; ``referenceScriptBabbageTxOutL``, Babbage/TxOut.hs:274-286), so only those
    entries are decoded.
    """
    from vibe.cardano.core_types import TxId, TxIn
    from vibe.cardano.ledger.eras.conway.rules.bbody import ref_script_original_size

    out: dict[Any, int] = {}
    with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as buf:
        if buf[0] != 0x81:
            raise ValueError(f"{path}: not [map]")
        pos = 1
        indef = buf[pos] == 0xBF
        if indef:
            pos += 1
            count = None
        else:
            _major, count, pos = _head(buf, pos)
        i = 0
        while (buf[pos] != 0xFF) if indef else (i < count):  # type: ignore[operator]
            _major, n, p = _head(buf, pos)
            key = bytes(buf[p : p + n])
            pos = p + n
            vstart = pos
            _major, n, p = _head(buf, pos)
            pos = p + n
            if n and buf[p] == 5:
                size = ref_script_original_size(decode_table_value(bytes(buf[vstart:pos])))
                if size is not None:
                    out[TxIn(TxId(key[:32]), int.from_bytes(key[32:], "big"))] = size
            i += 1
    return out


def _fee_rewritable(tx: Any) -> bool:
    """Whether :func:`with_fee` can rewrite the fee in place (a unique 4-byte field)."""
    fee = int(tx.body.raw.fee)
    needle = b"\x02\x1a" + fee.to_bytes(4, "big") if fee < 1 << 32 else b""
    return bool(needle) and fee >= PREVIEW_FEE and tx.body.original_bytes().count(needle) == 1


def select_tier_txs(
    immutable: Path, snapshot: Path, end_slot: int
) -> tuple[list[tuple[int, int]], dict[str, Any]]:
    """The ``(slot, index)`` of the tier set's transactions, in chain order, and counts.

    Each transaction's ``txNonDistinctRefScriptsSize`` (UTxO.hs:160-170) is vibe's, over
    the start snapshot's table and the outputs of the earlier blocks of the window;
    only the reference scripts are kept, not the outputs. The set is applied with the
    start snapshot's parameters, and preview raised ``maxTxExUnits`` later in the window,
    so a transaction whose redeemers' total (``totExUnits``, Alonzo/Tx.hs:330-331) exceeds
    the start's limit is left out: Haskell's mempool refuses it in ``txMeasure``
    (``ExUnitsTooBigUTxO``) before the fee is looked at.
    """
    from vibe.cardano.ledger.eras.alonzo.tx import get_total_ex_units
    from vibe.cardano.ledger.eras.conway.rules.bbody import ref_script_original_size

    limit = preview_pparams(snapshot).cpp_max_tx_ex_units.un_ord_ex_units
    refs = table_ref_script_sizes(snapshot / "tables")
    tiers: dict[int, int] = {}
    keys: list[tuple[int, int]] = []
    seen2 = skipped = over = txs = 0
    for p in preview_txs(immutable, snapshot_slot(snapshot), end_slot):
        txs += 1
        raw = p.tx.body.raw
        size = sum(refs.get(i, 0) for i in set(raw.reference_inputs).union(raw.spend_inputs))
        for i, o in produced(p.tx).items():
            z = ref_script_original_size(o)
            if z is not None:
                refs[i] = z
        if size < TIERS_MIN:
            continue
        tier = size // STRIDE
        tiers[tier] = tiers.get(tier, 0) + 1
        if not _fee_rewritable(p.tx):
            skipped += 1
            continue
        ex = get_total_ex_units(p.tx.wits)
        if ex.mem > limit.mem or ex.steps > limit.steps:
            over += 1
            continue
        if tier == 2:
            seen2 += 1
            if (seen2 - 1) % TIERS_SAMPLE:
                continue
        keys.append((p.slot, p.ix))
    stats = {"window_txs": txs, "tiers": {str(k): v for k, v in sorted(tiers.items())}}
    return keys, {**stats, "fee_not_rewritable": skipped, "over_max_tx_ex_units": over}


def tier_txs_and_utxo(
    immutable: Path, snapshot: Path, end_slot: int, keys: Sequence[tuple[int, int]]
) -> tuple[list[PreviewTx], dict[Any, Any]]:
    """The transactions at ``keys`` and the restricted UTxO they read (spending, reference
    and collateral inputs), from vibe's decoding of the start snapshot's table and of the
    earlier blocks' outputs.
    """
    from vibe.cardano.core_types import TxId, TxIn

    want = set(keys)
    last = max(s for s, _ in keys)
    start = snapshot_slot(snapshot)
    txs = [p for p in preview_txs(immutable, start, last) if (p.slot, p.ix) in want]
    if [(p.slot, p.ix) for p in txs] != list(keys):
        raise ValueError("the selected transactions are not in the ChainDB")
    wanted = set().union(*(needed_inputs(p.tx) for p in txs))
    utxo: dict[Any, Any] = {}
    for p in preview_txs(immutable, start, last):
        for i, o in produced(p.tx).items():
            if i in wanted:
                utxo[i] = o
    found = scan_tables(snapshot / "tables", {packed_key(i) for i in wanted - set(utxo)})
    for k, v in found.items():
        utxo[TxIn(TxId(k[:32]), int.from_bytes(k[32:], "big"))] = decode_table_value(v)
    return txs, utxo


def tiers_inputs_digest(immutable: Path, snapshot: Path, end_slot: int) -> dict[str, Any]:
    """SHA-256 of every input file (no paths): the start snapshot's files and, for the
    chunks of the window, one SHA-256 over their ``<name> <sha256>`` lines (thousands of
    chunks), with the first and last chunk and the count.
    """
    from vibe.tools.conformance.blockdiff import chunks_between

    chunks = chunks_between(immutable, snapshot_slot(snapshot), end_slot)
    lines = "".join(
        f"{c}.{ext} {sha256_file(immutable / f'{c}.{ext}')}\n"
        for c in chunks
        for ext in ("chunk", "secondary")
    )
    return {
        "snapshot": {n: sha256_file(snapshot / n) for n in ("state", "tables", "meta")},
        "chunks": {
            "first": chunks[0],
            "last": chunks[-1],
            "count": len(chunks),
            "sha256": hashlib.sha256(lines.encode()).hexdigest(),
        },
    }


def compute_preview_tiers(
    immutable: Path, snapshot: Path, end_slot: int, image: str | None = None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The tier set through ``applyTx``; ``(rows, meta)``."""
    keys, stats = select_tier_txs(immutable, snapshot, end_slot)
    txs, utxo = tier_txs_and_utxo(immutable, snapshot, end_slot, keys)
    rows, meta = _apply_preview(txs, utxo, preview_pparams(snapshot), image)
    meta = {
        **meta,
        "start_slot": snapshot_slot(snapshot),
        "end_slot": end_slot,
        "selection": {"min_ref_scripts_size": TIERS_MIN, "tier2_every": TIERS_SAMPLE, **stats},
        "inputs": tiers_inputs_digest(immutable, snapshot, end_slot),
    }
    return rows, meta


# -- freezing ----------------------------------------------------------------------------------


def _rows_bytes(rows: Sequence[Mapping[str, Any]]) -> bytes:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode()


def _write(out: Path, rows: list[dict[str, Any]], meta: dict[str, Any]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    data = _rows_bytes(rows)
    (out / "cases.jsonl").write_bytes(data)
    # covers: the files this record vouches for, by path (the evidence gate, m7.0.15b).
    meta = {**meta, "cases_sha256": hashlib.sha256(data).hexdigest(), "covers": ["cases.jsonl"]}
    (out / "meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--run", action="store_true")
    mode.add_argument("--check", action="store_true")
    ap.add_argument("--set", choices=("devnet", "preview", "preview-tiers"), default="devnet")
    ap.add_argument("--image", default=None)
    args = ap.parse_args(argv)
    if args.set == "devnet":
        rows, meta = compute_devnet(args.image)
        out = VECTORS
    elif args.set == "preview":
        paths = preview_paths()
        if paths is None:
            print("VIBE_PREVIEW_DB is not set", file=sys.stderr)
            return 2
        immutable, snap_a, snap_b = paths
        rows, meta = compute_preview(immutable, snap_a, snapshot_slot(snap_b), args.image)
        out = PREVIEW_VECTORS
    else:
        tpaths = tiers_paths()
        if tpaths is None:
            print(
                "VIBE_PREVIEW_DB is not set, or its start snapshot has no tables file",
                file=sys.stderr,
            )
            return 2
        immutable, snap = tpaths
        rows, meta = compute_preview_tiers(immutable, snap, TIERS_END_SLOT, args.image)
        out = PREVIEW_TIERS_VECTORS
    if args.run:
        _write(out, rows, meta)
        print(f"wrote {len(rows)} rows to {out.relative_to(REPO)}")
        return 0
    frozen = (out / "cases.jsonl").read_bytes()
    if frozen != _rows_bytes(rows):
        print("the oracle's answers differ from the frozen rows", file=sys.stderr)
        return 1
    print(f"{len(rows)} rows match")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
