"""The frozen apply_tx vectors, read with vibe's CBOR decoder for the fee and UTXO tests.

``tests/conformance/vectors/ledger/apply_tx.jsonl`` holds 500 devnet transactions judged
by cardano-node 11.2.4 and the 11.2.4 ledger oracle (see
``tests/conformance/test_ledger_apply_tx_vectors.py``). The helpers split a transaction
into the original bytes of its parts and peel an N2C ``ApplyTxErr`` down to the
``ConwayUtxoPredFailure`` items, so tests can compare vibe's arithmetic and encodings
with the values Haskell put in its failures.

Envelope of a frozen ``err_cbor`` (all Haskell, 11.2.4 pins):

* ``[[6, payload]]``: the HFC ``encodeEitherMismatch`` 1-list around ``encodeNS``'s
  ``[era index, payload]`` (ouroboros-consensus HardFork/Combinator/Serialisation
  Common.hs:540-550, SerialiseNodeToClient.hs:304-306);
* payload: ``ApplyTxError``, the ``NonEmpty`` list of ``ConwayLedgerPredFailure``
  (cardano-ledger-conway Conway.hs:48-51);
* ``[1, utxow]``: ``ConwayUtxowFailure`` (Conway/Rules/Ledger.hs ``EncCBOR``);
* ``[0, utxo]``: ``UtxoFailure`` of ``ConwayUtxowPredFailure`` (Conway/Rules/Utxow.hs
  ``EncCBOR``);
* ``utxo``: ``ConwayUtxoPredFailure`` (Conway/Rules/Utxo.hs:322-348).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.cardano.binary.decoding import Decoder, TokenType, Version, decode_full_decoder

REPO = Path(__file__).resolve().parents[6]
VECTORS = REPO / "tests" / "conformance" / "vectors" / "ledger"
ROWS: list[dict[str, Any]] = [
    json.loads(x) for x in (VECTORS / "apply_tx.jsonl").read_text().splitlines() if x
]
META: dict[str, Any] = json.loads((VECTORS / "apply_tx.meta.json").read_text())
#: Conway's ``eraProtVerLow``: the node decodes a ``GenTx`` and encodes an
#: ``ApplyTxErr`` at this version (consensus Shelley/Ledger/Mempool.hs:285-290;
#: Shelley/Node/Serialisation.hs:398-401).
CONWAY = Version(9)
CONWAY_INDEX = 6


def raw(d: Decoder) -> bytes:
    """One CBOR item, as its original bytes."""
    return d.with_slice(lambda d: d.skip_term())[1]  # type: ignore[attr-defined]


@dataclass(frozen=True, slots=True)
class TxParts:
    """A transaction's parts, each as its original bytes."""

    body: bytes
    wits: bytes
    is_valid: bool
    aux_data: bytes | None


def tx_parts(cbor_hex: str) -> TxParts:
    """``[body, wits, is_valid?, aux_data / null]`` (Alonzo/Tx.hs:577-604)."""

    def go(d: Decoder) -> TxParts:
        n = d.decode_list_len()
        body, wits = raw(d), raw(d)
        valid = d.decode_bool() if n == 4 else True
        if d.peek_token_type() is TokenType.NULL:
            d.decode_null()
            return TxParts(body, wits, valid, None)
        return TxParts(body, wits, valid, raw(d))

    return decode_full_decoder(CONWAY, "Tx", go, bytes.fromhex(cbor_hex))


def map_items(data: bytes) -> dict[int, bytes]:
    """A CBOR map with unsigned keys, as ``key -> original value bytes``."""

    def go(d: Decoder) -> dict[int, bytes]:
        n = d.decode_map_len()
        return {d.decode_word(): raw(d) for _ in range(n)}

    return decode_full_decoder(CONWAY, "map", go, data)


def list_items(data: bytes) -> list[bytes]:
    """A CBOR list, definite or indefinite (optionally under tag 258), as each element's bytes."""

    def go(d: Decoder) -> list[bytes]:
        if d.peek_token_type() is TokenType.TAG:
            d.decode_tag()
        n = d.decode_list_len_or_indef()
        if n is not None:
            return [raw(d) for _ in range(n)]
        out = []
        while not d.decode_break_or():
            out.append(raw(d))
        return out

    return decode_full_decoder(CONWAY, "list", go, data)


def decode(data: bytes, f: Callable[[Decoder], Any]) -> Any:
    return decode_full_decoder(CONWAY, "item", f, data)


def _peek(d: Decoder) -> TokenType:
    t = d.peek_token_type()
    d.skip_term()  # type: ignore[attr-defined]
    return t


def output_coin(out: bytes) -> int:
    """The ada of a Babbage output: legacy ``[addr, value, …]`` or the ``{0: addr, 1: value}`` map."""

    def value_coin(v: bytes) -> int:
        def go(d: Decoder) -> int:
            if d.peek_token_type() in (TokenType.UINT, TokenType.UINT64):
                return d.decode_word64()
            d.decode_list_len_of(2)
            c = d.decode_word64()
            d.skip_term()  # type: ignore[attr-defined]
            return c

        return decode(v, go)

    if decode(out, _peek) in (TokenType.MAP_LEN, TokenType.MAP_LEN64):
        return value_coin(map_items(out)[1])
    return value_coin(list_items(out)[1])


def ledger_failures(err_cbor_hex: str) -> list[bytes]:
    """The ``ConwayLedgerPredFailure`` items of a frozen N2C ``ApplyTxErr``, in order."""

    def go(d: Decoder) -> list[bytes]:
        d.decode_list_len_of(1)
        d.decode_list_len_of(2)
        assert d.decode_word8() == CONWAY_INDEX
        return [raw(d) for _ in range(d.decode_list_len())]

    return decode_full_decoder(CONWAY, "ApplyTxErr", go, bytes.fromhex(err_cbor_hex))


def utxo_failures(err_cbor_hex: str) -> list[bytes]:
    """The ``ConwayUtxoPredFailure`` items under ``[1, [0, …]]``, in ``ApplyTxError`` order."""
    out = []
    for item in ledger_failures(err_cbor_hex):

        def peel(d: Decoder) -> bytes | None:
            d.decode_list_len_of(2)
            if d.decode_word() != 1:  # ConwayUtxowFailure
                d.skip_term()  # type: ignore[attr-defined]
                return None
            d.decode_list_len_of(2)
            if d.decode_word() != 0:  # UtxoFailure
                d.skip_term()  # type: ignore[attr-defined]
                return None
            return raw(d)

        got = decode(item, peel)
        if got is not None:
            out.append(got)
    return out


def snapshot_pparams() -> Any:
    """The Conway ``PParams`` the mempool ran with: the snapshot's ``curPParams``.

    No epoch boundary falls inside the mempool run, so the frozen final mempool
    digest's parameters are the ones every transaction saw.
    """
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

    return ConwayPParams.from_cbor(bytes.fromhex(META["mempool_digests"]["pparams_cbor"]), 9)
