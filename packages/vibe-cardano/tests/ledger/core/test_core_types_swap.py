"""The ledger's shared wire types are the pycardano fork's, with Haskell's semantics.

m7.1.4 (VNODE-492) moved ``KeyHash``, ``ScriptHash``, the other 28/32-byte hashes,
``Credential``, ``TxIn``/``TxId``, ``WitVKey`` and ``BootstrapWitness`` onto the
lean, immutable fork types re-exported by ``vibe.cardano.core_types``. These tests
pin what vibe relies on:

* the slot layout the ledger-state code reads (``Credential._CODE``/``_raw``,
  ``TxIn._txid``/``index``) and that none of them carries a ``__dict__``;
* Haskell's ``Eq``/``Ord``: a key hash and a script hash with the same bytes are
  different credentials, ``ScriptHashObj`` sorts first (derived ``Ord Credential``,
  libs/cardano-ledger-core/src/Cardano/Ledger/Credential.hs:91-101), ``TxIn`` orders
  by ``(TxId, TxIx)`` (TxIn.hs:76-80), and a hash equals its raw bytes (decision E3);
* the CBOR decoders of ``Credential`` and ``TxIn`` (Credential.hs:327-344,
  TxIn.hs:96-103);
* ``bootstrapWitKeyHash`` against the Alonzo golden block (Keys/Bootstrap.hs:158-178);
* the brief's frozen-oracle checks (a) and (f): every Conway tx-decode verdict the
  fork recorded from the 11.2.4 ledger, through the facade's ``Tx``;
* (c) Haskell's address goldens (Shelley Serialisation/Golden/Address.hs) through
  vibe's ``serialise_addr``/``decode_addr``;
* (e) every Conway transaction in the Haskell-written preview chunks decodes, keeps
  its bytes and has the tx id of its body bytes.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import DecoderError, DecoderErrorCustom
from vibe.cardano.core_types import (
    Address,
    BootstrapWitness,
    Credential,
    KeyHash,
    ScriptHash,
    Tx,
    TxId,
    TxIn,
)
from vibe.cardano.ledger.core.address import (
    AccountAddress,
    AccountId,
    AddrBootstrap,
    ShelleyAddr,
    decode_account_address,
    decode_addr,
    from_cbor_both_addr,
    get_network,
    serialise_account_address,
    serialise_addr,
)
from vibe.cardano.ledger.core.credential import (
    Ptr,
    StakeRefBase,
    StakeRefNull,
    StakeRefPtr,
    cred_key_hash,
    cred_ord,
    cred_script_hash,
    credential_hash,
    decode_credential,
    is_key_hash_obj,
    is_script_hash_obj,
    key_hash_obj,
    script_hash_obj,
)
from vibe.cardano.ledger.core.keys import bootstrap_wit_key_hash
from vibe.cardano.ledger.core.tx_in import decode_tx_in, tx_in_id_bytes
from vibe.cardano.ledger.eras.conway.governance import _wire

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[5]
PKG_TESTS = Path(__file__).resolve().parents[2]
IMMUTABLE = PKG_TESTS / "fixtures/haskell-db/preview/immutable"
ALONZO_BLOCK = REPO / "vendor/cardano-ledger/eras/alonzo/test-suite/golden/block.cbor"
FORK_VECTORS = REPO / "vendor/pycardano/test/resources/haskell/ledger_oracle/conway_tx_decode.json"

H28A = bytes(range(28))
H28B = bytes(range(1, 29))


def _require(path: Path) -> Path:
    if not path.is_file():
        pytest.fail(
            f"{path.relative_to(REPO)} is missing: run `git submodule update --init` "
            "(missing oracle data is an error)"
        )
    return path


# --- slot layout and immutability --------------------------------------------------


def test_slot_layout_the_state_code_reads() -> None:
    k, s = key_hash_obj(H28A), script_hash_obj(H28A)
    assert (k._CODE, s._CODE) == (0, 1)
    assert type(k._raw) is bytes and k._raw == H28A
    t = TxIn(bytes(32), 7)
    assert type(t._txid) is bytes and t.index == 7
    assert tx_in_id_bytes(t) == bytes(32)
    for v in (k, s, t, KeyHash(H28A), ScriptHash(H28A), TxId(bytes(32))):
        assert not hasattr(v, "__dict__"), type(v)


def test_credentials_are_immutable_and_refuse_raw_bytes() -> None:
    k = key_hash_obj(H28A)
    with pytest.raises(Exception):
        k._raw = H28B  # type: ignore[misc]
    with pytest.raises(Exception):
        Credential(H28A)  # type: ignore[arg-type]


def test_constructors_check_the_hash_size() -> None:
    with pytest.raises(Exception):
        key_hash_obj(b"\x00" * 27)
    with pytest.raises(Exception):
        script_hash_obj(b"\x00" * 29)


# --- Haskell Eq and Ord ------------------------------------------------------------


def test_key_and_script_credentials_with_the_same_bytes_differ() -> None:
    k, s = key_hash_obj(H28A), script_hash_obj(H28A)
    assert k != s
    assert len({k, s}) == 2
    assert {k: 1}.get(key_hash_obj(H28A)) == 1
    assert is_key_hash_obj(k) and is_script_hash_obj(s)
    assert credential_hash(k) == credential_hash(s) == H28A
    assert (cred_key_hash(k), cred_script_hash(k)) == (H28A, None)
    assert (cred_key_hash(s), cred_script_hash(s)) == (None, H28A)


def test_a_hash_equals_its_bytes() -> None:
    """Decision E3: ``KeyHash(b) == b`` and they hash alike, so mixed lookups hit."""
    assert KeyHash(H28A) == H28A and hash(KeyHash(H28A)) == hash(H28A)
    assert {H28A: 1}[KeyHash(H28A)] == 1
    assert {KeyHash(H28A): 1}[H28A] == 1
    assert TxId(bytes(32)) == bytes(32)


def test_credential_order_is_haskells_derived_ord() -> None:
    creds = [key_hash_obj(H28A), script_hash_obj(H28B), key_hash_obj(H28B), script_hash_obj(H28A)]
    want = [script_hash_obj(H28A), script_hash_obj(H28B), key_hash_obj(H28A), key_hash_obj(H28B)]
    assert sorted(creds, key=cred_ord) == want
    assert sorted(creds) == want


def test_tx_in_order_is_tx_id_then_index() -> None:
    ins = [TxIn(b"\x01" * 32, 0), TxIn(b"\x00" * 32, 5), TxIn(b"\x00" * 32, 1)]
    want = [TxIn(b"\x00" * 32, 1), TxIn(b"\x00" * 32, 5), TxIn(b"\x01" * 32, 0)]
    assert sorted(ins) == want
    assert sorted(ins, key=lambda t: (tx_in_id_bytes(t), t.index)) == want


# --- CBOR decoders -----------------------------------------------------------------


def _cbor_cred(tag: int, h: bytes) -> bytes:
    return bytes((0x82, tag, 0x58, len(h))) + h


@pytest.mark.parametrize("version", [2, 9, 10, 11])
def test_decode_credential(version: int) -> None:
    for tag, make in ((0, key_hash_obj), (1, script_hash_obj)):
        got = decode_full(version, "Credential", decode_credential, _cbor_cred(tag, H28A))
        assert got == make(H28A)
        assert _wire.enc_credential(got) == _cbor_cred(tag, H28A)


@pytest.mark.parametrize(
    "raw",
    [
        _cbor_cred(2, H28A),  # unknown tag
        _cbor_cred(0, H28A[:27]),  # short hash
        bytes((0x83, 0, 0x58, 28)) + H28A + b"\x00",  # wrong record length
    ],
    ids=["tag-2", "hash-27", "len-3"],
)
def test_decode_credential_refuses(raw: bytes) -> None:
    with pytest.raises(DecoderError):
        decode_full(9, "Credential", decode_credential, raw)


def test_decode_tx_in() -> None:
    raw = bytes((0x82, 0x58, 32)) + bytes(range(32)) + b"\x19\x01\x00"
    got = decode_full(9, "TxIn", decode_tx_in, raw)
    assert got == TxIn(bytes(range(32)), 256)
    with pytest.raises(DecoderError):  # TxIx is a Word16
        decode_full(9, "TxIn", decode_tx_in, raw[:-3] + b"\x1a\x00\x01\x00\x00")


# --- bootstrap witnesses -----------------------------------------------------------


def test_bootstrap_wit_key_hash_is_the_golden_byron_address_root() -> None:
    """The Alonzo golden block pays ``exampleByronAddress`` and carries
    ``exampleBootstrapWitness`` for the same key (Shelley Examples.hs:528-542):
    ``bootstrapWitKeyHash`` of the witness is the address root Haskell put in the
    output, the property ``AddressSpec`` checks (libs/cardano-ledger-core/test/
    Test/Cardano/Ledger/AddressSpec.hs:59-75).
    """
    import cbor2

    blk = cbor2.loads(_require(ALONZO_BLOCK).read_bytes())
    (wit,) = blk[2][0][2]
    w = BootstrapWitness.from_primitive(wit)
    roots = []
    for out in blk[1][0][1]:
        addr = out[0]
        if addr[0] == 0x82:
            wire = Address.from_primitive(addr)
            roots.append(wire.payload_hash)
            assert isinstance(decode_addr(addr), AddrBootstrap)
            assert get_network(decode_addr(addr)) == 0
    assert roots == [bootstrap_wit_key_hash(w)]


# --- (a), (f): the fork's frozen Conway tx-decode verdicts ---------------------------


#: Genesis delegation and MIR certificates at Babbage: Haskell accepts them, the fork
#: does not implement them yet (M7.1.4e, VNODE-687).
PRE_CONWAY_CERT_ROWS = ("s6 genesis delegation at babbage", "s6 mir to ")


def _vectors() -> list[dict]:
    return json.loads(_require(FORK_VECTORS).read_text())["vectors"]


def test_fork_tx_verdicts_through_the_facade() -> None:
    """Every frozen verdict of the 11.2.4 ledger (``haskell_ok``) through ``Tx``.

    Each vector decodes at the version Haskell decoded it at (10 when unset). An
    accepted tx has Haskell's tx id over its original body bytes, re-encodes byte
    for byte (or to Haskell's re-encoding) and, when recorded, the witness-set hash.
    The WitVKey rows (31/33-byte key, 63/65-byte or empty signature, wrong arity)
    are among the refusals (brief item f).
    """
    vectors = _vectors()
    wit_rows = [v for v in vectors if v["name"].startswith("vkey-wit")]
    assert len(wit_rows) >= 10
    accepted = refused = pending = 0
    for v in vectors:
        if v["name"].startswith(PRE_CONWAY_CERT_ROWS):
            pending += 1  # M7.1.4e (VNODE-687); test_fork_record_differential.py
            continue
        raw = bytes.fromhex(v["cbor"])
        version = v.get("protocol_version", 10)
        ok = v["haskell_ok"] in (True, "True")
        if not ok:
            with pytest.raises(Exception):
                Tx.from_cbor(raw, protocol_version=version)
            refused += 1
            continue
        tx = Tx.from_cbor(raw, protocol_version=version)
        assert str(tx.id) == v["haskell_txid"], v["name"]
        body = tx.transaction_body.original_cbor
        assert hashlib.blake2b(body, digest_size=32).hexdigest() == v["haskell_txid"]
        assert tx.to_cbor() == bytes.fromhex(v.get("haskell_reencode", v["cbor"])), v["name"]
        if "haskell_witnesses_hash" in v:
            wits = tx.transaction_witness_set.to_cbor()
            assert hashlib.blake2b(wits, digest_size=32).hexdigest() == v["haskell_witnesses_hash"]
        accepted += 1
    assert accepted + refused + pending == len(vectors)
    assert accepted and refused and pending == 6


def test_wit_vkey_rows_are_refused_as_haskell_refuses() -> None:
    by_name = {v["name"]: v for v in _vectors()}
    for name in (
        "vkey-wit sig 63 bytes (short-signature case)",
        "vkey-wit sig 65 bytes",
        "vkey-wit vkey 31 bytes",
        "vkey-wit vkey 33 bytes",
        "vkey-wit 3-element array",
    ):
        v = by_name[name]
        assert v["haskell_ok"] in (False, "False"), name
        with pytest.raises(Exception):
            Tx.from_cbor(bytes.fromhex(v["cbor"]), protocol_version=v.get("protocol_version", 10))


# --- (c): Haskell's address goldens --------------------------------------------------

_KH = bytes.fromhex("01020304a1a2a3a4a5a6a7a8a9b0b1b2b3b4b5b6b7b8b9c0c1c2c3c4")
_SH = bytes.fromhex("05060708b5b6b7b8d5d6d7d8d9e0e1e2e3e4e5e6e7e8e9f0f1f2f3f4")
_PTR = Ptr(128, 2, 3)
_K, _S = key_hash_obj(_KH), script_hash_obj(_SH)

# Test.Cardano.Ledger.Shelley.Serialisation.Golden.Address, goldenTests_MockCrypto.
ADDRESS_GOLDENS = [
    ("addrBaseKK", ShelleyAddr(0, _K, StakeRefBase(_K)), "00" + _KH.hex() + _KH.hex()),
    ("addrBaseSK", ShelleyAddr(0, _S, StakeRefBase(_K)), "10" + _SH.hex() + _KH.hex()),
    ("addrBaseKS", ShelleyAddr(0, _K, StakeRefBase(_S)), "20" + _KH.hex() + _SH.hex()),
    ("addrBaseSS", ShelleyAddr(0, _S, StakeRefBase(_S)), "30" + _SH.hex() + _SH.hex()),
    ("addrPtrK", ShelleyAddr(0, _K, StakeRefPtr(_PTR)), "40" + _KH.hex() + "81000203"),
    ("addrPtrS", ShelleyAddr(0, _S, StakeRefPtr(_PTR)), "50" + _SH.hex() + "81000203"),
    ("addrEnterpriseK", ShelleyAddr(0, _K, StakeRefNull()), "60" + _KH.hex()),
    ("addrEnterpriseS", ShelleyAddr(0, _S, StakeRefNull()), "70" + _SH.hex()),
    ("addrPtrK mainnet", ShelleyAddr(1, _K, StakeRefPtr(_PTR)), "41" + _KH.hex() + "81000203"),
]


@pytest.mark.parametrize(
    ("name", "addr", "hexs"), ADDRESS_GOLDENS, ids=[r[0] for r in ADDRESS_GOLDENS]
)
def test_address_goldens(name: str, addr: ShelleyAddr, hexs: str) -> None:
    raw = bytes.fromhex(hexs)
    assert serialise_addr(addr) == raw
    assert decode_addr(raw) == addr
    assert get_network(addr) == addr.network


def test_bootstrap_address_golden() -> None:
    """``bootstrapAddr for network id = 1`` (goldenTests_ShelleyCrypto)."""
    raw = bytes.fromhex(
        "82d818582183581c4bf3c2ee56bfef278d65f7388c46efa12a1069698e474f77adf0cf6aa0001ab4aad9a5"
    )
    addr = decode_addr(raw)
    assert isinstance(addr, AddrBootstrap)
    assert serialise_addr(addr) == raw
    assert get_network(addr) == 1


@pytest.mark.parametrize(
    ("cred", "hexs"), [(_K, "e0" + _KH.hex()), (_S, "f0" + _SH.hex())], ids=["key", "script"]
)
def test_account_address_goldens(cred: object, hexs: str) -> None:
    acct = AccountAddress(0, AccountId(cred))  # type: ignore[arg-type]
    assert serialise_account_address(acct) == bytes.fromhex(hexs)
    assert decode_account_address(bytes.fromhex(hexs)) == acct


@pytest.mark.parametrize(
    ("hexs", "message"),
    [
        ("00", "Decoding Hash: Not enough bytes supplied: 0. Expected: 28"),
        ("60" + _KH.hex() + "00", None),  # extraneous bytes (AddressSpec.hs:99)
        ("e0" + _KH.hex(), None),  # a reward address is not an address
        ("40" + _KH.hex() + "9080808000" + "0203", None),  # slot over Word32
        # Show Header has no leading zeros (Address.hs:543-544); text recorded from the
        # 11.2.4 ledger oracle (fork vector "s5 shelley header 0x02").
        (
            "02" + _KH.hex() + _KH.hex(),
            "Decoding Shelley Address: Invalid header. Unused bits are not suppose to be set: 0b10",
        ),
        # Header 0x82 selects the Byron decoder (Address.hs:659-660, 700-703); fork
        # vector "s5 byron lone header".
        (
            "82",
            'DecoderErrorDeserialiseFailure "Address" (DeserialiseFailure 1 "end of input")',
        ),
    ],
    ids=[
        "header-only",
        "extra-byte",
        "reward-header",
        "ptr-slot-word32",
        "header-0x02-text",
        "lone-byron-header-text",
    ],
)
def test_decode_addr_refuses(hexs: str, message: str | None) -> None:
    with pytest.raises(DecoderErrorCustom) as e:
        decode_addr(bytes.fromhex(hexs))
    if message is not None:
        assert e.value.message == message


def _cbor_bytes(raw: bytes) -> bytes:
    assert len(raw) < 256
    return (bytes((0x40 + len(raw),)) if len(raw) < 24 else bytes((0x58, len(raw)))) + raw


@pytest.mark.parametrize("version", [2, 6])
@pytest.mark.parametrize(
    ("hexs", "consumed"),
    [("00" + _KH.hex() + _KH.hex() + "dead", 57), ("60" + _KH.hex() + "00", 29)],
    ids=["base+2", "enterprise+1"],
)
def test_backwards_addr_compact_bytes_drop_the_garbage(
    version: int, hexs: str, consumed: int
) -> None:
    """Below version 7 trailing bytes are accepted and cropped from the compact form.

    ``fromCborBackwardsBothAddr`` keeps ``BS.take bytesConsumed sbs`` (Address.hs:495-502).
    """
    raw = bytes.fromhex(hexs)
    addr, compact = decode_full(version, "Addr", from_cbor_both_addr, _cbor_bytes(raw))
    assert compact == raw[:consumed]
    assert addr == decode_addr(raw[:consumed])
    for rigorous in (7, 9):
        with pytest.raises(DecoderError):
            decode_full(rigorous, "Addr", from_cbor_both_addr, _cbor_bytes(raw))


def test_addr_compact_bytes_keep_the_wire_bytes() -> None:
    raw = bytes.fromhex("00" + _KH.hex() + _KH.hex())
    for version in (6, 7, 9):
        assert decode_full(version, "Addr", from_cbor_both_addr, _cbor_bytes(raw))[1] == raw


def test_decode_account_address_refuses() -> None:
    with pytest.raises(DecoderErrorCustom, match="Invalid header for the account address: 0b0"):
        decode_account_address(bytes.fromhex("00" + _KH.hex()))
    with pytest.raises(DecoderErrorCustom, match="Left over bytes: 1"):
        decode_account_address(bytes.fromhex("e0" + _KH.hex() + "00"))


def test_state_codec_account_address_is_the_address_port() -> None:
    """The ledger-state codec reads an account address with ``fromCborAccountAddress``.

    One port (``from_cbor_account_address``): a malformed one is ``fail`` in the CBOR
    decoder, ``DeserialiseFailure`` with Haskell's text just after the bytes, and the
    bytes are a ``ShortByteString`` (``expected string`` on any other item).
    """
    from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure
    from vibe.cardano.ledger.core._encoder import Enc
    from vibe.cardano.ledger.core.state_codec import dec_account_address, enc_account_address

    good = bytes.fromhex("e1" + _KH.hex())
    acct = decode_full(10, "AccountAddress", dec_account_address, _cbor_bytes(good))
    assert acct == decode_account_address(good)
    e = Enc(10)
    enc_account_address(e, acct)
    assert e.result() == _cbor_bytes(good)
    bad = _cbor_bytes(bytes.fromhex("e2" + _KH.hex()))
    with pytest.raises(DecoderErrorDeserialiseFailure) as err:
        decode_full(10, "AccountAddress", dec_account_address, bad)
    assert (err.value.offset, err.value.message) == (
        len(bad),
        "Invalid header for the account address: 0b11100010",
    )
    with pytest.raises(DecoderErrorDeserialiseFailure, match="expected string"):
        decode_full(10, "AccountAddress", dec_account_address, b"\x60")


# --- (e): the Haskell-written preview chunks -----------------------------------------


def _chunk_txs(chunk: int) -> list[tuple[str, bytes, bytes]]:
    """``(id, tx bytes as [body, wits, valid, aux], body bytes)`` of each Conway tx."""
    from vibe.cardano.testing.tx_walk import _items, _pairs, _skip, _uint  # CBOR heads

    data = (_require(IMMUTABLE / f"{chunk:05d}.chunk")).read_bytes()
    sec = (IMMUTABLE / f"{chunk:05d}.secondary").read_bytes()
    out = []
    for b, i in enumerate(range(0, len(sec), 56)):
        off = int.from_bytes(sec[i : i + 8])
        if data[off] != 0x82 or data[off + 1] != 7:
            continue
        parts, _ = _items(data, off + 2)
        bodies, _ = _items(data, parts[1])
        wits, _ = _items(data, parts[2])
        aux = {_uint(data, k): data[v : _skip(data, v)] for k, v in _pairs(data, parts[3])}
        invalid = {_uint(data, p) for p in _items(data, parts[4])[0]}
        for t, (body, w) in enumerate(zip(bodies, wits, strict=True)):
            body_raw = data[body : _skip(data, body)]
            wits_raw = data[w : _skip(data, w)]
            valid = b"\xf4" if t in invalid else b"\xf5"
            raw = b"\x84" + body_raw + wits_raw + valid + aux.get(t, b"\xf6")
            out.append((f"{chunk}/{b}/{t}", raw, body_raw))
    return out


def test_preview_chunks_decode_with_haskells_tx_ids() -> None:
    n = 0
    for chunk in (30380, 30381, 30382):
        for tid, raw, body in _chunk_txs(chunk):
            tx = Tx.from_cbor(raw, protocol_version=10)
            assert bytes(tx.id) == hashlib.blake2b(body, digest_size=32).digest(), tid
            assert tx.transaction_body.original_cbor == body, tid
            assert tx.to_cbor() == raw, tid
            for txin in tx.transaction_body.inputs:
                assert type(tx_in_id_bytes(txin)) is bytes
            n += 1
    assert n == 418
