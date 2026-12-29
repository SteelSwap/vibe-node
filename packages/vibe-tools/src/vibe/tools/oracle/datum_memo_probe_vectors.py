"""Freeze Haskell's era translation of UTxO outputs with datums and scripts (plan module m7.3.15).

The golden ``LedgerState_Alonzo`` and ``LedgerState_Babbage`` each hold one
plain output in ``utxosUtxo``. This tool replaces that UTxO with probe outputs
(MemPack-encoded, as ``UTxOState`` stores them) and asks the ledger oracle's
``translate_era`` (infra/ledger-oracle/README.md, "Era translation"), keeping
Haskell's answer:

* accepted: ``decodeDisk`` unpacked every output at the source era and
  ``translateEra`` ran ``upgradeTxOut`` on it, so ``ledger_state_cbor`` holds
  the translated output packed at the target era, with the diff counts;
* refused: ``decodeDisk``'s error and its byte offset.

What the probes exercise:

* **memoised datum bytes**: an inline datum (``TxOutCompactDatum``,
  ``TxOutCompactRefScript`` with ``Datum``) written with non-canonical CBOR
  (indefinite lists, non-minimal integers) and one that is not ``Data`` at all.
  ``MemPack BinaryData`` is the newtype-derived ``ShortByteString``, and
  ``upgradeBabbageTxOut`` keeps it (``coerce``, ``translateDatum``), so the
  bytes must come out unchanged;
* **datum hashes** (``TxOutCompactDH'``) in both eras;
* **reference scripts**: a native script with non-canonical CBOR
  (``translateTimelock`` keeps the memoised bytes) and Plutus V1/V2 scripts
  (``ConwayPlutusV1``/``V2`` of the same ``Plutus`` bytes);
* **refusals**: an unknown ``Datum``, ``AlonzoScript`` or ``TxOut`` tag, Plutus V3
  in Babbage, an undecodable native script, and the Babbage-only constructors
  (tags 4 and 5) in an Alonzo state.

``tests/conformance/test_datum_memo_probe_vectors.py`` runs vibe's decode,
translation and encoding on the same inputs and must give the same answers.

Haskell (cardano-ledger 8af7a3a9):

* ``upgradeBabbageTxOut`` (eras/conway/impl/src/Cardano/Ledger/Conway/TxOut.hs:68-83),
  ``upgradeAlonzoTxOut`` (eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs:233-238);
* ``translateDatum`` and ``MemPack (Datum era)``, ``BinaryData``
  (libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/Data.hs:211-213, 278-296, 344-350);
* ``MemPack (AlonzoScript era)`` (eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Scripts.hs:513-532),
  ``MemPack (PlutusScript BabbageEra)`` (eras/babbage/impl/src/Cardano/Ledger/Babbage/Scripts.hs:134-147),
  ``upgradeScript`` (eras/conway/impl/src/Cardano/Ledger/Conway/Scripts.hs:76-80);
* ``translateTimelock``, ``MemPack (Timelock era)``
  (eras/allegra/impl/src/Cardano/Ledger/Allegra/Scripts.hs:214-230, 277-280);
* ``MemPack (BabbageTxOut era)`` (eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs:163-218).

Usage (needs the pinned e3 oracle image)::

    python -m vibe.tools.oracle.datum_memo_probe_vectors          # write
    python -m vibe.tools.oracle.datum_memo_probe_vectors --check  # compare
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
DISK = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
GOLDENS = ("LedgerState_Alonzo", "LedgerState_Babbage")
ENV = REPO / "tests/conformance/vectors/ledger/devnet-conway/env"
CONFIG = ENV / "configuration.yaml"
OUT = REPO / "tests/conformance/vectors/consensus/era-translation/datum_memo_probes.json"

# ---------------------------------------------------------------------------
# MemPack pieces (hand-written; lengths below 128 are one VarLen byte)
# ---------------------------------------------------------------------------


def _sbs(b: bytes) -> bytes:
    """``packM ShortByteString``: ``VarLen`` length, then the bytes (lengths below 128)."""
    assert len(b) < 128
    return bytes([len(b)]) + b


def _cbor_bytes(b: bytes) -> bytes:
    """A CBOR byte string (the map keys and values of ``utxosUtxo`` are MemPack bytes)."""
    n = len(b)
    if n < 24:
        return bytes([0x40 + n]) + b
    if n < 256:
        return b"\x58" + bytes([n]) + b
    return b"\x59" + n.to_bytes(2, "big") + b


#: ``Constr 0 [I 1, B ""]`` with an indefinite list and a non-minimal ``I 1``
#: (canonical: ``d8 79 82 01 40``).
DATUM_NONCANONICAL = bytes.fromhex("d8799f180140ff")
#: Not ``Data`` (a lone break byte): ``MemPack BinaryData`` does not decode it.
DATUM_NOT_DATA = b"\xff"
DATA_HASH = bytes(range(32, 64))
#: ``RequireAllOf [RequireTimeStart 5]`` with an indefinite list and a 4-byte ``5``
#: (canonical: ``82 01 81 82 04 05``).
TIMELOCK_NONCANONICAL = bytes.fromhex("82019f82041a00000005ff")
#: ``TimelockRaw`` tag 9: ``decodeMemoBytes`` fails, so ``unpackM`` does.
TIMELOCK_BAD_TAG = bytes.fromhex("820900")
PLUTUS = bytes.fromhex("4e4d01000033222220051200120011")


def _datum(tag: int, body: bytes = b"") -> bytes:
    """``MemPack (Datum era)``: 0 ``NoDatum``, 1 ``DatumHash``, 2 ``Datum`` (``BinaryData``)."""
    if tag == 1:
        return b"\x01" + body
    if tag == 2:
        return b"\x02" + _sbs(body)
    return bytes([tag]) + body


def _native(raw: bytes) -> bytes:
    """``MemPack (AlonzoScript era)`` tag 0: ``Timelock``'s memoised bytes."""
    return b"\x00" + _sbs(raw)


def _plutus(lang: int, raw: bytes = PLUTUS) -> bytes:
    """``MemPack (AlonzoScript era)`` tag 1, then ``MemPack (PlutusScript era)``'s language tag."""
    return b"\x01" + bytes([lang]) + _sbs(raw)


class _Golden:
    """One golden ledger state: its ``utxosUtxo`` term and the address and value of its output."""

    def __init__(self, name: str) -> None:
        from vibe.cardano.binary.decoding import Version
        from vibe.cardano.binary.encoder import Encoder
        from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
        from vibe.cardano.ledger.eras.shelley.ledger_state_codec import enc_utxo_mempack

        self.name = name
        self.data = (DISK / name).read_bytes()
        st = sd.decode_disk_ledger_state(self.data).current.current_state
        self.epoch = int(st.shelley_ledger_state.nes_el) + 1
        utxo = st.shelley_ledger_state.nes_es.es_l_state.ls_utxo_state.utxos_utxo
        e = Encoder(Version(7))
        enc_utxo_mempack(e, utxo)
        self.term = e.result()
        if self.data.count(self.term) != 1:
            raise RuntimeError(f"{name}: utxosUtxo term not found once")
        self.at = self.data.index(self.term)
        ((txin, txout),) = utxo.un_utxo.items()
        packed = txout.mempack()
        # TxOutCompact' (tag 0): CompactAddr (VarLen length < 128), then CompactForm Value.
        assert packed[0] == 0 and packed[1] < 0x80
        self.addr = packed[1 : 2 + packed[1]]  # the ShortByteString with its length
        self.value = packed[2 + packed[1] :]
        from vibe.cardano.ledger.core.tx_out import pack_tx_in

        self.txin = pack_tx_in(txin)

    def txin_n(self, n: int) -> bytes:
        """The golden ``TxIn`` with its transaction id's last byte raised by ``n`` (ascending ``Ord``)."""
        tid = bytearray(self.txin[:32])
        tid[31] = (tid[31] + n) % 256
        assert n == 0 or tid[31] > self.txin[31]
        return bytes(tid) + self.txin[32:]

    def out(self, tag: int, *rest: bytes) -> bytes:
        """``MemPack (BabbageTxOut era)`` with the golden address and value."""
        return bytes([tag]) + self.addr + self.value + b"".join(rest)

    def utxo(self, *outs: bytes) -> bytes:
        """The ``utxosUtxo`` term: ``encodeMap encodeMemPack encodeMemPack`` of the outputs."""
        assert len(outs) < 24
        return bytes([0xA0 + len(outs)]) + b"".join(
            _cbor_bytes(self.txin_n(i)) + _cbor_bytes(o) for i, o in enumerate(outs)
        )

    def splice(self, term: bytes) -> bytes:
        return splice(self.data, self.at, len(self.term), term)


def probes(g: _Golden) -> dict[str, bytes]:
    """Probe name to the whole ``utxosUtxo`` term."""
    o = g.out
    inline = o(4, _sbs(DATUM_NONCANONICAL))
    dh = o(1, DATA_HASH)
    ref_native = o(5, _datum(2, DATUM_NONCANONICAL), _native(TIMELOCK_NONCANONICAL))
    ref_v2 = o(5, _datum(1, DATA_HASH), _plutus(1))
    common = {
        "golden": g.term,
        "datum_hash": g.utxo(dh),
    }
    if g.name == "LedgerState_Alonzo":
        return {
            **common,
            # AlonzoTxOut has tags 0-3 (Alonzo/TxOut.hs:164-206).
            "inline_datum_refused_in_alonzo": g.utxo(inline),
            "ref_script_refused_in_alonzo": g.utxo(ref_v2),
        }
    return {
        **common,
        "inline_datum_noncanonical": g.utxo(inline),
        "inline_datum_not_data": g.utxo(o(4, _sbs(DATUM_NOT_DATA))),
        "inline_datum_length_varlen_two_bytes": g.utxo(
            o(4, b"\x80" + bytes([len(DATUM_NONCANONICAL)]) + DATUM_NONCANONICAL)
        ),
        "ref_script_inline_datum_native_noncanonical": g.utxo(ref_native),
        "ref_script_datum_hash_plutus_v2": g.utxo(ref_v2),
        "ref_script_no_datum_plutus_v1": g.utxo(o(5, _datum(0), _plutus(0))),
        "all_kinds": g.utxo(inline, dh, ref_native, ref_v2),
        "datum_tag_3_refused": g.utxo(o(5, _datum(3), _plutus(0))),
        "script_tag_2_refused": g.utxo(o(5, _datum(0), b"\x02" + _sbs(PLUTUS))),
        "plutus_v3_refused_in_babbage": g.utxo(o(5, _datum(0), _plutus(2))),
        "native_script_undecodable_refused": g.utxo(o(5, _datum(0), _native(TIMELOCK_BAD_TAG))),
        "txout_tag_6_refused": g.utxo(o(6)),
    }


def splice(data: bytes, at: int, length: int, term: bytes) -> bytes:
    """``data`` with the ``length`` bytes at ``at`` (the golden ``utxosUtxo``) replaced by ``term``."""
    return data[:at] + term + data[at + length :]


def run(image: str = DEFAULT_IMAGE) -> tuple[dict, str]:  # type: ignore[type-arg]
    """Ask the oracle about every probe; returns the file body (without the oracle) and the image ID."""
    goldens = [_Golden(n) for n in GOLDENS]
    rows = []
    with SubprocessLedgerOracle(image=image, mounts=[str(ENV)]) as oracle:
        iid = oracle.image_id
        for g in goldens:
            for name, term in probes(g).items():
                answer = oracle.request(
                    {
                        "op": "translate_era",
                        "config": str(CONFIG),
                        "cbor": g.splice(term).hex(),
                        "epoch": g.epoch,
                    }
                )
                row = {
                    "golden": g.name,
                    "name": name,
                    "utxo": term.hex(),
                    "ok": bool(answer.get("ok")),
                }
                if row["ok"]:
                    for k in (
                        "from_era",
                        "to_era",
                        "ledger_state_cbor",
                        "diff_inserts",
                        "diff_deletes",
                    ):
                        row[k] = answer[k]
                else:
                    row["error_text"] = answer.get("error_text")
                rows.append(row)
    assert iid is not None
    body = {
        "golden_dir": str(DISK.relative_to(REPO)),
        "config": str(CONFIG.relative_to(REPO)),
        "goldens": {
            g.name: {"epoch": g.epoch, "utxo_at": g.at, "utxo_length": len(g.term)}
            for g in goldens
        },
        "generator": "python -m vibe.tools.oracle.datum_memo_probe_vectors",
        "rows": rows,
    }
    return body, iid


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--check", action="store_true", help="compare the frozen vectors with the oracle"
    )
    ap.add_argument("--image", default=DEFAULT_IMAGE)
    args = ap.parse_args(argv)
    body, iid = run(args.image)
    if args.check:
        if not OUT.exists():
            print(f"{OUT.relative_to(REPO)} is not frozen", file=sys.stderr)
            return 1
        frozen = json.loads(OUT.read_text())
        frozen.pop("oracle", None)
        if frozen != body:
            print("datum memo probe vectors differ from the oracle", file=sys.stderr)
            return 1
        print(f"{len(body['rows'])} datum memo probes agree with the oracle ({iid})")
        return 0
    require_freezable(iid)
    out = {
        "oracle": {"image_id": iid, "target": "cardano-node 11.2.4", "ops": ["translate_era"]},
        **body,
    }
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
    print(f"wrote {len(body['rows'])} datum memo probes with {iid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
