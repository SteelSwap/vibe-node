"""A minimal MemPack reader for the UTxO tables of a Haskell LedgerDB snapshot.

Benchmark-only. It splits a Babbage/Conway ``TxOut`` into its fields so that the
structured candidates in ``value_types.py`` can be built from real outputs; it is not
the node's codec (that is m7.4.4's ``mk_tx_out`` / MemPack module).

Haskell (11.2.4 pins, vendor/cardano-ledger at the gitlink commit):

* ``MemPack TxIn``: TxId (32 bytes) then TxIx (Word16, little endian)
  (libs/cardano-ledger-core/src/Cardano/Ledger/TxIn.hs:73-80).
* ``MemPack (BabbageTxOut era)``: tag 0-5 then the constructor fields
  (eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs:193-215).
* ``MemPack CompactValue``: tag 0 ada-only ``VarLen`` coin; tag 1 coin, ``VarLen`` asset
  count, packed multi-asset ``ShortByteString`` (eras/mary/impl/src/Cardano/Ledger/Mary/Value.hs:462-491).
* ``MemPack (CompactForm Coin)``: tag 0 then ``VarLen`` (libs/cardano-ledger-core/src/Cardano/Ledger/Coin.hs:157-167).
* ``MemPack (Credential kr)``: tag 0 script / 1 key, 28-byte hash
  (libs/cardano-ledger-core/src/Cardano/Ledger/Credential.hs:105-120).
* ``MemPack Addr28Extra`` / ``DataHash32``: four Word64 (eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxOut.hs:105-125).
* Tag 4 (``TxOutCompactDatum``) holds the inline ``BinaryData`` itself; tag 5
  (``TxOutCompactRefScript``) holds a ``Datum``:
  ``MemPack (Datum era)``: tag 0 none / 1 hash (32) / 2 inline ``BinaryData``
  (libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/Data.hs:278-295).
* ``MemPack (AlonzoScript era)``: tag 0 native (MemoBytes) / 1 Plutus (language tag + bytes)
  (eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Scripts.hs:518-532;
  eras/conway/impl/src/Cardano/Ledger/Conway/Scripts.hs:184-200).

``ShortByteString`` / ``MemoBytes`` pack as a ``VarLen`` length then the bytes;
``VarLen`` is big-endian base-128 with the high bit set on every byte but the last
(the ``mempack`` package). ``read_tx_out`` checks it consumed the whole entry, so a
misread shape fails loudly instead of skewing the benchmark.
"""

from __future__ import annotations

from typing import NamedTuple


class TxOutFields(NamedTuple):
    """The parts of one output, kept as bytes the way Haskell's compact forms keep them."""

    tag: int
    address: bytes  # raw address bytes, or cred(29)+Addr28Extra(32) for tags 2/3
    coin: int
    multi_asset: bytes | None  # asset count (Word16 LE) + packed multi-asset rep, opaque
    datum: bytes | None  # 32-byte hash (tags 1, 3), inline bytes (4), packed Datum (5)
    script: bytes | None  # packed script, opaque


def _varlen(buf: bytes, i: int) -> tuple[int, int]:
    n = 0
    while True:
        b = buf[i]
        i += 1
        n = (n << 7) | (b & 0x7F)
        if not b & 0x80:
            return n, i


def _sbs(buf: bytes, i: int) -> tuple[bytes, int]:
    n, i = _varlen(buf, i)
    return buf[i : i + n], i + n


def _value(buf: bytes, i: int) -> tuple[int, bytes | None, int]:
    tag = buf[i]
    coin, i = _varlen(buf, i + 1)
    if tag == 0:
        return coin, None, i
    if tag != 1:
        raise ValueError(f"CompactValue tag {tag}")
    num, i = _varlen(buf, i)
    rep, i = _sbs(buf, i)
    return coin, num.to_bytes(2, "little") + rep, i


def _datum(buf: bytes, i: int) -> tuple[bytes | None, int]:
    tag = buf[i]
    i += 1
    if tag == 0:
        return None, i
    if tag == 1:
        return buf[i : i + 32], i + 32
    if tag == 2:
        return _sbs(buf, i)
    raise ValueError(f"Datum tag {tag}")


def _script(buf: bytes, i: int) -> tuple[bytes, int]:
    start = i
    tag = buf[i]
    i += 1
    if tag == 1:  # Plutus: language tag first
        i += 1
    elif tag != 0:
        raise ValueError(f"AlonzoScript tag {tag}")
    _, i = _sbs(buf, i)
    return buf[start:i], i


def read_tx_out(buf: bytes) -> TxOutFields:
    """Split one MemPack ``BabbageTxOut`` into fields; raises if bytes are left over."""
    tag = buf[0]
    i = 1
    ma = datum = script = None
    if tag in (0, 1, 4, 5):
        address, i = _sbs(buf, i)
        coin, ma, i = _value(buf, i)
        if tag == 1:
            datum, i = buf[i : i + 32], i + 32
        elif tag == 4:  # TxOutCompactDatum: inline BinaryData, no Datum tag
            datum, i = _sbs(buf, i)
        elif tag == 5:  # TxOutCompactRefScript: a tagged Datum, then the script
            start = i
            _, i = _datum(buf, i)
            datum = buf[start:i]  # kept packed, tag included
            script, i = _script(buf, i)
    elif tag in (2, 3):
        # Credential Staking (tag + 28) and Addr28Extra (32): kept as the 61 bytes
        # they are in memory, as Haskell keeps them unpacked.
        address = buf[1:62]
        i = 62
        if buf[i] != 0:
            raise ValueError("CompactForm Coin tag")
        coin, i = _varlen(buf, i + 1)
        if tag == 3:
            datum, i = buf[i : i + 32], i + 32
    else:
        raise ValueError(f"BabbageTxOut tag {tag}")
    if i != len(buf):
        raise ValueError(f"{len(buf) - i} bytes left after tag-{tag} TxOut")
    return TxOutFields(tag, address, coin, ma, datum, script)


def read_tx_in(buf: bytes) -> tuple[bytes, int]:
    """``MemPack TxIn``: 32-byte TxId then little-endian Word16 TxIx."""
    if len(buf) != 34:
        raise ValueError(f"TxIn of {len(buf)} bytes")
    return buf[:32], int.from_bytes(buf[32:34], "little")


def unpack_multi_asset(ma: bytes) -> dict[bytes, dict[bytes, int]]:
    """Expand a packed multi-asset rep (as stored in ``TxOutFields.multi_asset``).

    Haskell: the five-region representation documented in
    eras/mary/impl/src/Cardano/Ledger/Mary/Value.hs:545-612 (quantities Word64, policy
    offsets Word16, asset-name offsets Word16, policy ids, asset names; offsets relative
    to the whole rep; a name ends at the next greater offset or the end of the rep).
    """
    n = int.from_bytes(ma[:2], "little")
    rep = ma[2:]
    qs = [int.from_bytes(rep[8 * j : 8 * j + 8], "little") for j in range(n)]
    po = [int.from_bytes(rep[8 * n + 2 * j : 8 * n + 2 * j + 2], "little") for j in range(n)]
    no = [int.from_bytes(rep[10 * n + 2 * j : 10 * n + 2 * j + 2], "little") for j in range(n)]
    ends = sorted(set(no)) + [len(rep)]
    out: dict[bytes, dict[bytes, int]] = {}
    for q, p, o in zip(qs, po, no, strict=True):
        end = next(e for e in ends if e > o) if o < len(rep) else o
        out.setdefault(rep[p : p + 28], {})[rep[o:end]] = q
    return out


def address28(stake_and_extra: bytes) -> bytes:
    """The 57-byte base address of a tag-2/3 output (``decodeAddress28``).

    ``stake_and_extra`` is the staking ``Credential`` (tag + 28) then ``Addr28Extra``
    (four little-endian Word64; the payment hash is the big-endian bytes of the first
    three words and the top half of the fourth; bit 0 of the fourth is key/script,
    bit 1 mainnet/testnet). Haskell: eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxOut.hs:127-141.
    """
    stake_tag = stake_and_extra[0]
    stake_hash = stake_and_extra[1:29]
    w = [int.from_bytes(stake_and_extra[29 + 8 * j : 37 + 8 * j], "little") for j in range(4)]
    pay = b"".join(x.to_bytes(8, "big") for x in w[:3]) + (w[3] >> 32).to_bytes(4, "big")
    pay_script = not (w[3] & 1)
    network = (w[3] >> 1) & 1
    stake_script = stake_tag == 0
    header = ((int(stake_script) << 1 | int(pay_script)) << 4) | network
    return bytes([header]) + pay + stake_hash


def _put_varlen(n: int) -> bytes:
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append(0x80 | (n & 0x7F))
        n >>= 7
    return bytes(reversed(out))


def _put_sbs(b: bytes) -> bytes:
    return _put_varlen(len(b)) + b


def write_tx_out(f: TxOutFields | tuple) -> bytes:
    """Inverse of ``read_tx_out`` (``packM``, Babbage/TxOut.hs:193-205)."""
    tag, address, coin, ma, datum, script = f
    if tag in (2, 3):
        out = bytes([tag]) + address + b"\x00" + _put_varlen(coin)
        return out + datum if tag == 3 else out
    if ma is None:
        value = b"\x00" + _put_varlen(coin)
    else:
        value = (
            b"\x01"
            + _put_varlen(coin)
            + _put_varlen(int.from_bytes(ma[:2], "little"))
            + _put_sbs(ma[2:])
        )
    out = bytes([tag]) + _put_sbs(address) + value
    if tag == 1:
        return out + datum
    if tag == 4:
        return out + _put_sbs(datum)
    if tag == 5:
        return out + datum + script
    return out


def tx_out_coin(buf: bytes) -> int:
    """The coin of a packed ``TxOut`` without unpacking the rest (thin accessor)."""
    if buf[0] in (2, 3):
        return _varlen(buf, 63)[0]
    n, i = _varlen(buf, 1)
    return _varlen(buf, i + n + 1)[0]
