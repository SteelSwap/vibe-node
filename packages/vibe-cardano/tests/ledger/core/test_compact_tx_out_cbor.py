"""The in-state output written back as CBOR (M7.4.9b): ``fromCompact`` and ``EncCBOR (BabbageTxOut era)``.

Haskell, cardano-ledger 8af7a3a9: ``from`` of ``CompactValue`` (Mary/Value.hs:763-830),
``EncCBOR (BabbageTxOut era)`` and ``encodeTxOut`` (Babbage/TxOut.hs:514-519, 594-609).
The UTXOS translation reads the spent outputs through these (``FacadeUTxO``), so the trip
compact -> CBOR -> decode -> compact must be the identity, and the fields must be the
ones Haskell's ``viewTxOut`` gives.

Evidence: the 18 preview MemPack outputs written by a Haskell node (every constructor
tag, multi-assets, datums, native and Plutus reference scripts; their fields are
Haskell's ``viewTxOut``), and a property over ``mk_tx_out``'s constructors.
"""

from __future__ import annotations

import json
import zlib
from pathlib import Path

import cbor2
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.ledger.core.tx_out import (
    CompactTxOut,
    DatumHash,
    InlineDatum,
    NativeScript,
    PlutusScript,
    compact_multi_asset_rep,
    enc_compact_tx_out,
    from_compact_multi_asset,
    mk_tx_out,
    tx_out_from_wire,
)
from vibe.cardano.ledger.eras.conway.tx_out import decode_tx_out_bytes

GOLDEN = Path(__file__).resolve().parents[1] / "golden" / "tx_out_mempack_preview.json"
VECTORS = json.loads(GOLDEN.read_text())["vectors"]


def _round_trip(out: CompactTxOut) -> CompactTxOut:
    return tx_out_from_wire(decode_tx_out_bytes(enc_compact_tx_out(out), 9))


@pytest.mark.parametrize("v", VECTORS, ids=[v["case"] for v in VECTORS])
def test_a_haskell_written_output_survives_the_trip(v: dict) -> None:
    out = CompactTxOut.from_mempack(bytes.fromhex(v["tx_out"]))
    coin, ma = out.value()
    assert coin == v["coin"]
    want_ma = {
        bytes.fromhex(p): {bytes.fromhex(n): q for n, q in a.items()}
        for p, a in (v["multi_asset"] or {}).items()
    }
    assert ma == want_ma
    assert _round_trip(out) == out


@pytest.mark.parametrize("v", VECTORS, ids=[v["case"] for v in VECTORS])
def test_the_cbor_form_is_the_constructors(v: dict) -> None:
    """Tags 4 and 5: the map form; 1 and 3: ``[addr, value, hash]``; 0 and 2: ``[addr, value]``."""
    out = CompactTxOut.from_mempack(bytes.fromhex(v["tx_out"]))
    item = cbor2.loads(enc_compact_tx_out(out))
    if out.tag in (4, 5):
        assert isinstance(item, dict) and set(item) >= {0, 1}
        assert (2 in item) == (v["datum"] is not None)
        assert (3 in item) == (v["script"] is not None)
    else:
        assert isinstance(item, list) and len(item) == (3 if out.tag in (1, 3) else 2)
    addr = item[0]
    assert addr == bytes.fromhex(v["address"])
    value = item[1]
    if v["multi_asset"]:
        assert value[0] == v["coin"]
        assert list(value[1]) == sorted(value[1])  # Map's ascending keys
    else:
        assert value == v["coin"]


_HASH = st.binary(min_size=28, max_size=28)
_NAMES = st.binary(max_size=32)
_MA = st.dictionaries(
    _HASH, st.dictionaries(_NAMES, st.integers(1, 2**64 - 1), min_size=1, max_size=4), max_size=4
)


@st.composite
def _outputs(draw: st.DrawFn) -> CompactTxOut:
    kind = draw(st.sampled_from(["base", "enterprise", "script", "byron"]))
    net = draw(st.integers(0, 1))
    if kind == "base":
        addr = bytes([0x00 | net]) + draw(_HASH) + draw(_HASH)
    elif kind == "enterprise":
        addr = bytes([0x60 | net]) + draw(_HASH)
    elif kind == "script":
        addr = bytes([0x70 | net]) + draw(_HASH)
    else:
        payload = cbor2.dumps([draw(_HASH), {}, 0])
        addr = cbor2.dumps([cbor2.CBORTag(24, payload), zlib.crc32(payload)])
    datum = draw(
        st.one_of(
            st.none(),
            st.binary(min_size=32, max_size=32).map(DatumHash),
            st.sampled_from([b"\x01", b"\x9f\x01\x02\xff", b"\x43abc"]).map(InlineDatum),
        )
    )
    script = draw(
        st.one_of(
            st.none(),
            st.just(NativeScript(b"\x82\x01\x80")),
            st.builds(PlutusScript, st.integers(0, 2), st.binary(min_size=1, max_size=40)),
        )
    )
    from vibe.cardano.ledger.core.tx_out import NO_DATUM

    return mk_tx_out(
        addr,
        draw(st.integers(0, 2**64 - 1)),
        draw(_MA),
        NO_DATUM if datum is None else datum,
        script,
    )


@settings(max_examples=300, deadline=None)
@given(_outputs())
def test_every_constructor_survives_the_trip(out: CompactTxOut) -> None:
    assert _round_trip(out) == out


@settings(max_examples=300, deadline=None)
@given(_MA.filter(bool))
def test_from_compact_inverts_to(ma: dict) -> None:
    n, rep = compact_multi_asset_rep(ma)
    assert from_compact_multi_asset(n, rep) == ma


def test_an_alonzo_output_is_not_written() -> None:
    from vibe.cardano.ledger.core.tx_out import TxOutEra

    with pytest.raises(ValueError, match="BabbageTxOut"):
        enc_compact_tx_out(mk_tx_out(b"\x61" + b"\x00" * 28, 1), TxOutEra.ALONZO)
