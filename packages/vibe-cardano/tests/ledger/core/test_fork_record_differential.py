"""vibe through the pycardano fork agrees with the fork's frozen Haskell verdicts.

The vibe side of fork PR #16 (M7.1.4c, VNODE-674), run after the repin to the fork's
``main``. The verdicts are the fork's frozen ``conway_tx_decode.json``
(``vendor/pycardano/test/resources/haskell/ledger_oracle``), recorded by
``gen_conway_tx_vectors.py`` from the 11.2.4 ledger oracle's ``decode`` op. The tests
read the fork's file, so they never go stale against the pin.

The paths vibe uses:

* the mempool admission path that N2C local tx submission feeds
  (``LedgerTxValidator.validate_tx`` and ``Mempool.add_tx``);
* vibe's own record decoders over ``vibe.cardano.binary``: ``decode_credential``
  (``decodeRecordSum "Credential"``) and ``decode_tx_in``
  (``decodeRecordNamed "TxIn"``), definite, indefinite and malformed, as the fork's
  stage-6 rows put them inside a transaction;
* vibe's CBOR address decoders ``from_cbor_both_addr`` and
  ``from_cbor_account_address`` on every address row: the item where address bytes
  are due (``decCBOR @ShortByteString``, cborg's ``decodeByteArray``), the Shelley and
  account address checks, and the Byron address attributes;
* the CIP-19 address test vectors through ``decode_addr`` and ``serialise_addr``.

The facade's ``Tx`` itself runs every row in ``test_core_types_swap.py``. The six
genesis-delegation and MIR rows at Babbage are the only verdicts that differ: Haskell
accepts them and the fork does not implement those certificates yet (M7.1.4e,
VNODE-687). ``test_pre_conway_certificate_rows_are_still_refused`` fails as soon as
they are fixed, so they are taken off the list then.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import (
    DecoderError,
    DecoderErrorCustom,
    DecoderErrorDeserialiseFailure,
    DecoderErrorSizeMismatch,
    Version,
)
from vibe.cardano.core_types import Tx
from vibe.cardano.ledger.core.address import (
    AccountAddress,
    AccountId,
    AddrBootstrap,
    ShelleyAddr,
    decode_account_address,
    decode_addr,
    from_cbor_account_address,
    from_cbor_both_addr,
    serialise_account_address,
    serialise_addr,
)
from vibe.cardano.ledger.core.base_types import Network
from vibe.cardano.ledger.core.credential import (
    Ptr,
    StakeRefBase,
    StakeRefNull,
    StakeRefPtr,
    decode_credential,
    key_hash_obj,
    script_hash_obj,
)
from vibe.cardano.ledger.core.tx_in import decode_tx_in
from vibe.cardano.mempool.mempool import Mempool, MempoolValidationError
from vibe.cardano.mempool.types import MempoolConfig
from vibe.cardano.mempool.validator import LedgerTxValidator

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[5]
FORK_VECTORS = REPO / "vendor/pycardano/test/resources/haskell/ledger_oracle/conway_tx_decode.json"

#: Genesis delegation and MIR certificates at Babbage (M7.1.4e, VNODE-687).
PRE_CONWAY_CERT_ROWS = ("s6 genesis delegation at babbage", "s6 mir to ")


def _vectors() -> list[dict]:
    if not FORK_VECTORS.is_file():
        pytest.fail(
            f"{FORK_VECTORS.relative_to(REPO)} is missing: run `git submodule update --init` "
            "(missing oracle data is an error)"
        )
    return json.loads(FORK_VECTORS.read_text())["vectors"]


VECTORS = _vectors() if FORK_VECTORS.is_file() else []
BY_NAME = {v["name"]: v for v in VECTORS}


def _ok(v: dict) -> bool:
    return v["haskell_ok"] in (True, "True")


def _version(v: dict) -> int:
    return v.get("protocol_version", 10)


# --- Haskell's error text -------------------------------------------------------------

# GHC.Show.showLitString, read back: the escapes ``show`` of a String writes.
_NAMED = {
    name: code
    for code, name in enumerate(
        "NUL SOH STX ETX EOT ENQ ACK BEL BS HT LF VT FF CR SO SI DLE DC1 DC2 DC3 "
        "DC4 NAK SYN ETB CAN EM SUB ESC FS GS RS US SP".split()
    )
}
_NAMED["DEL"] = 127
_SINGLE = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, '"': 34, "\\": 92, "'": 39}


def read_haskell_string(literal: str) -> str:
    """The String a Haskell string literal (as ``show`` writes it) stands for."""
    assert literal[0] == literal[-1] == '"'
    s, out, i = literal[1:-1], [], 0
    while i < len(s):
        if s[i] != "\\":
            out.append(s[i])
            i += 1
            continue
        i += 1
        if s[i] == "&":
            i += 1
        elif s[i] in _SINGLE:
            out.append(chr(_SINGLE[s[i]]))
            i += 1
        elif s[i].isdigit():
            j = i
            while j < len(s) and s[j].isdigit():
                j += 1
            out.append(chr(int(s[i:j])))
            i = j
        else:
            name = max((n for n in _NAMED if s.startswith(n, i)), key=len)
            out.append(chr(_NAMED[name]))
            i += len(name)
    return "".join(out)


_TX_FAILURE = re.compile(
    r'DecoderErrorDeserialiseFailure "Tx" \(DeserialiseFailure (\d+) (".*")\)', re.S
)


def haskell_failure(v: dict) -> tuple[int, str] | None:
    """``(offset, text)`` of a refused row's ``DeserialiseFailure``, else ``None``."""
    m = _TX_FAILURE.fullmatch(v.get("haskell_error") or "")
    return (int(m.group(1)), read_haskell_string(m.group(2))) if m else None


# The Buildable texts of cardano-binary's DecoderError (FromCBOR.hs) that a ``fail``
# inside a ledger decoder carries.
_CUSTOM = re.compile(r"An error occured while decoding (.*)\.\nError: (.*)", re.S)
_SIZE = re.compile(r"Size mismatch when decoding (.*)\.\nExpected (\d+), but found (\d+)\.")


def same_error(e: DecoderError, text: str) -> bool:
    """Whether vibe's typed error is the Haskell error ``text`` renders.

    vibe keeps Haskell's constructor and fields (``DecoderError``'s classes), not
    the rendered text, so the comparison is by constructor and fields.
    """
    if m := _CUSTOM.fullmatch(text):
        return isinstance(e, DecoderErrorCustom) and (e.label, e.message) == m.groups()
    if m := _SIZE.fullmatch(text):
        return isinstance(e, DecoderErrorSizeMismatch) and (
            e.label,
            e.expected,
            e.actual,
        ) == (m.group(1), int(m.group(2)), int(m.group(3)))
    return isinstance(e, DecoderErrorDeserialiseFailure) and e.message == text


# --- the fixture covers what these tests assume ---------------------------------------


def test_fixture_covers_the_vibe_paths() -> None:
    names = set(BY_NAME)
    assert len(VECTORS) >= 1500
    assert "s6 whole tx of indefinite records" in names
    assert sum(n.startswith("s6 byron fuzz") for n in names) == 300
    assert sum(n.startswith("s6 review legacy output") for n in names) == 40
    assert sum(n.startswith("s6 review map") for n in names) == 3
    pending = [v for v in VECTORS if v["name"].startswith(PRE_CONWAY_CERT_ROWS)]
    assert len(pending) == 6 and all(_ok(v) for v in pending)


def test_pre_conway_certificate_rows_are_still_refused() -> None:
    """Strict: Haskell accepts these six, the fork refuses them (M7.1.4e, VNODE-687).

    When the fork decodes genesis delegation and MIR certificates this fails; then
    drop ``PRE_CONWAY_CERT_ROWS`` here and in ``test_core_types_swap.py``.
    """
    for v in VECTORS:
        if v["name"].startswith(PRE_CONWAY_CERT_ROWS):
            with pytest.raises(Exception, match="not a valid key"):
                Tx.from_cbor(bytes.fromhex(v["cbor"]), protocol_version=_version(v))


# --- mempool admission (the N2C local tx-submission path) ------------------------------


def _conway_rows() -> list[dict]:
    """The rows recorded as Conway transactions at Haskell's default version.

    The oracle decoded them at version 10; vibe's mempool decodes at the fork's
    default, 9 (Conway's ``eraProtVerLow``, the version Haskell's N2C ``GenTx``
    decoder uses). No decoder in cardano-ledger 8af7a3a9 is gated at version 10 or
    11 (the gates are at 2, 7, 9 and 12), so the verdict is the same.
    """
    return [v for v in VECTORS if "era" not in v and "protocol_version" not in v]


def test_mempool_validator_gives_haskells_verdict() -> None:
    rows = _conway_rows()
    assert len(rows) > 1000
    validator = LedgerTxValidator(None)
    wrong = []
    for v in rows:
        errors = validator.validate_tx(bytes.fromhex(v["cbor"]), 0)
        if (errors == []) != _ok(v):
            wrong.append((v["name"], v["haskell_ok"], errors))
    assert not wrong, wrong[:10]


def test_mempool_add_tx_admits_and_refuses_as_haskell() -> None:
    """``Mempool.add_tx``, the body of the N2C server's ``_validate_and_add_tx``.

    Only the verdict is compared: the mempool's ``tx_id`` is still a hash of the
    whole transaction (``_compute_tx_id``), not ``txIdTx`` (the mempool rework).
    """
    names = [
        "s6 whole tx of indefinite records",
        "s6 cert 0 indef",
        "s6 voting procedure def",
        "s6 txin indef extra",
        "s6 voting procedure indef",
        "s6 legacy output indef short",
    ]

    async def run() -> list[bool]:
        mempool = Mempool(MempoolConfig(), LedgerTxValidator(None), current_slot=0)
        out = []
        for name in names:
            try:
                await mempool.add_tx(bytes.fromhex(BY_NAME[name]["cbor"]))
                out.append(True)
            except MempoolValidationError:
                out.append(False)
        return out

    assert asyncio.run(run()) == [_ok(BY_NAME[n]) for n in names]
    assert [_ok(BY_NAME[n]) for n in names] == [True, True, True, False, False, False]


# --- vibe's own record decoders --------------------------------------------------------

_H28 = bytes(range(28))
_H32 = bytes(range(32))


def _bs(b: bytes) -> bytes:
    return bytes((0x58, len(b))) + b


def _arr(*xs: bytes) -> bytes:
    return bytes((0x80 + len(xs),)) + b"".join(xs)


def _indef(*xs: bytes) -> bytes:
    return b"\x9f" + b"".join(xs) + b"\xff"


def _forms(xs: list[bytes], bad_tag: int | None = None) -> dict[str, bytes]:
    """The generator's stage-6 forms of one record (``stage6_vectors.forms``)."""
    out = {
        "def": _arr(*xs),
        "indef": _indef(*xs),
        "indef extra": _indef(*xs, b"\x00"),
        "def extra": _arr(*xs, b"\x00"),
    }
    if len(xs) > 1:
        out["indef short"] = _indef(*xs[:-1])
    if bad_tag is not None:
        out["indef bad tag"] = _indef(bytes((bad_tag,)), *xs[1:])
    return out


# Each site of the fork's stage 6: the row prefix, vibe's decoder, the record's fields.
_KEY_CRED = [b"\x00", _bs(_H28)]
_SCRIPT_CRED = [b"\x01", _bs(_H28)]
_TX_IN = [_bs(_H32), b"\x00"]
RECORD_SITES: list[tuple[str, Callable[[Any], Any], list[bytes], int | None]] = [
    ("s6 cred key", decode_credential, _KEY_CRED, 2),
    ("s6 cred script", decode_credential, _SCRIPT_CRED, None),
    ("s6 cred at babbage", decode_credential, _KEY_CRED, None),
    ("s6 cold cred", decode_credential, _KEY_CRED, None),
    ("s6 hot cred", decode_credential, _SCRIPT_CRED, None),
    ("s6 drep cred", decode_credential, _KEY_CRED, 2),
    ("s6 cred in committee removal", decode_credential, _KEY_CRED, None),
    ("s6 cred in committee addition", decode_credential, _KEY_CRED, None),
    ("s6 txin", decode_tx_in, _TX_IN, None),
    ("s6 collateral txin", decode_tx_in, _TX_IN, None),
]

#: ``invalidKey``'s text names the credential's role (``(Int,(Credential Staking))``),
#: which vibe's role-blind ``decode_credential`` does not know; it fails with its
#: own text. Same verdict; recorded in docs/specs/gaps/serialization.md.
TEXT_GAPS = {"indef bad tag"}


def _record_cases() -> Iterator[tuple[str, Callable[[Any], Any], bytes]]:
    for prefix, dec, xs, bad_tag in RECORD_SITES:
        for form, raw in _forms(xs, bad_tag).items():
            name = f"{prefix} {form}"
            if name in BY_NAME:
                yield name, dec, raw


RECORD_CASES = list(_record_cases())


def test_record_cases_cover_every_site() -> None:
    assert len(RECORD_CASES) == 50
    for prefix, *_ in RECORD_SITES:
        assert {f"{prefix} def", f"{prefix} indef", f"{prefix} indef extra"} <= set(BY_NAME)


@pytest.mark.parametrize(("name", "dec", "raw"), RECORD_CASES, ids=[c[0] for c in RECORD_CASES])
def test_vibe_record_decoders_agree_with_haskell(
    name: str, dec: Callable[[Any], Any], raw: bytes
) -> None:
    """Definite or indefinite, an extra or a missing field, a bad tag: Haskell's verdict.

    A refusal has Haskell's constructor and fields (``Size mismatch ... Expected 2,
    but found 3`` is ``DecoderErrorSizeMismatch``, ``Excess terms in array`` a
    ``DecoderErrorCustom``, cborg's ``expected bytes`` a ``DeserialiseFailure``).
    """
    v = BY_NAME[name]
    d = VersionedDecoder(raw, Version(_version(v)))
    if _ok(v):
        dec(d)
        assert d.at_end()
        return
    with pytest.raises(DecoderError) as e:
        dec(d)
    failure = haskell_failure(v)
    assert failure is not None
    if name.endswith(tuple(f" {form}" for form in TEXT_GAPS)):
        return
    assert same_error(e.value, failure[1]), (type(e.value).__name__, str(e.value), failure[1])


# --- vibe's CBOR address decoders ------------------------------------------------------

_ADDRESS_TEXT = re.compile(
    r"Decoding (Header|Hash|Shelley Address|Addr|AccountAddress|SlotNo|TxIx|CertIx): "
    r"|Invalid header for the account address: "
    r'|DecoderError(DeserialiseFailure|Leftover) "Address" '
)
# The rows where another item stands where address bytes are due.
_ITEM_ROWS = (
    "s5 address item ",
    "output address as ",
    "withdrawal reward addr as text",
)


def _account_site(name: str) -> bool:
    """Whether the row's address is an ``AccountAddress`` (withdrawals, reward accounts)."""
    return "withdrawal" in name.lower() or "account" in name


def _definite_bytes_tokens(raw: bytes, version: int) -> list[tuple[int, int, bytes]]:
    """``(start, end, payload)`` of every definite byte string token, in wire order."""
    r = VersionedDecoder(raw, Version(version))
    out = []
    while not r.at_end():
        try:
            t = r.read_token()
        except DecoderError:
            break
        if t.major_type == 2 and not t.indefinite and isinstance(t.value, bytes):
            out.append((t.start, t.end, t.value))
    return out


def _address_rows() -> list[tuple[dict, int, str]]:
    rows = []
    for v in VECTORS:
        if _ok(v) or (failure := haskell_failure(v)) is None:
            continue
        offset, text = failure
        if v["name"].startswith(_ITEM_ROWS) or _ADDRESS_TEXT.match(text):
            rows.append((v, offset, text))
    return rows


ADDRESS_ROWS = _address_rows()


def test_address_rows_cover_the_address_sites() -> None:
    names = [v["name"] for v, _, _ in ADDRESS_ROWS]
    assert len(ADDRESS_ROWS) > 400
    assert sum(n.startswith("s5 address item ") for n in names) == 14
    assert sum(n.startswith("s6 byron ") for n in names) > 100
    assert sum(_account_site(n) for n in names) > 15


@pytest.mark.parametrize(
    ("v", "offset", "text"), ADDRESS_ROWS, ids=[r[0]["name"] for r in ADDRESS_ROWS]
)
def test_vibe_address_decoders_fail_as_haskell(v: dict, offset: int, text: str) -> None:
    """The vibe decoder, run on the item Haskell failed on, fails with Haskell's text.

    ``expected string`` is cborg's ``decodeByteArray`` failing at the item itself,
    so the item starts at Haskell's offset and vibe fails at the same offset. Every
    other text is a ``fail`` after the bytes were read, so the address is the byte
    string that ends at Haskell's offset.
    """
    raw, version = bytes.fromhex(v["cbor"]), _version(v)
    dec = from_cbor_account_address if _account_site(v["name"]) else from_cbor_both_addr
    if text == "expected string":
        d = VersionedDecoder(raw, Version(version), offset=offset)
        with pytest.raises(DecoderErrorDeserialiseFailure) as e:
            dec(d)
        assert (e.value.message, e.value.offset) == (text, offset)
        return
    (start,) = [s for s, end, _ in _definite_bytes_tokens(raw, version) if end == offset]
    with pytest.raises(DecoderErrorCustom) as e:
        dec(VersionedDecoder(raw, Version(version), offset=start))
    assert e.value.message == text


def _byron_rows() -> list[dict]:
    """Accepted rows that carry a Byron address (stages 5 and 6, the seeded fuzz)."""
    return [
        v
        for v in VECTORS
        if _ok(v)
        and v["name"].startswith(("s5 byron", "s6 byron"))
        and not _account_site(v["name"])
    ]


def test_byron_addresses_haskell_accepts_decode_in_vibe() -> None:
    """Every Byron address in an accepted row decodes and keeps its bytes as compact form.

    A Byron address is a byte string whose payload is ``[tag 24 (bytes), crc]``
    (``82 d8 18``); ``decodeBootstrapAddress`` consumes the whole buffer, so the
    ``CompactAddr`` is the payload (Address.hs:700-703).
    """
    rows = _byron_rows()
    assert len(rows) == 94
    seen = 0
    for v in rows:
        raw, version = bytes.fromhex(v["cbor"]), _version(v)
        found = [
            (s, p) for s, _, p in _definite_bytes_tokens(raw, version) if p[:3] == b"\x82\xd8\x18"
        ]
        assert found, v["name"]
        for start, payload in found:
            addr, compact = from_cbor_both_addr(
                VersionedDecoder(raw, Version(version), offset=start)
            )
            assert isinstance(addr, AddrBootstrap) and compact == payload, v["name"]
            seen += 1
    assert seen >= len(rows)


# --- CIP-19 test vectors ---------------------------------------------------------------

# CIP-0019 "Cardano Addresses", section "Test Vectors" (CC-BY-4.0), verbatim.
CIP19_PAYMENT_VK = "addr_vk1w0l2sr2zgfm26ztc6nl9xy8ghsk5sh6ldwemlpmp9xylzy4dtf7st80zhd"
CIP19_STAKE_VK = "stake_vk1px4j0r2fk7ux5p23shz8f3y5y2qam7s954rgf3lg5merqcj6aetsft99wu"
CIP19_SCRIPT = "script1cda3khwqv60360rp5m7akt50m6ttapacs8rqhn5w342z7r35m37"
CIP19_POINTER = Ptr(2498243, 27, 3)
CIP19 = {
    "mainnet": {
        0: "addr1qx2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzer3n0d3vllmyqwsx5wktcd8cc3sq835lu7drv2xwl2wywfgse35a3x",
        1: "addr1z8phkx6acpnf78fuvxn0mkew3l0fd058hzquvz7w36x4gten0d3vllmyqwsx5wktcd8cc3sq835lu7drv2xwl2wywfgs9yc0hh",
        2: "addr1yx2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzerkr0vd4msrxnuwnccdxlhdjar77j6lg0wypcc9uar5d2shs2z78ve",
        3: "addr1x8phkx6acpnf78fuvxn0mkew3l0fd058hzquvz7w36x4gt7r0vd4msrxnuwnccdxlhdjar77j6lg0wypcc9uar5d2shskhj42g",
        4: "addr1gx2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzer5pnz75xxcrzqf96k",
        5: "addr128phkx6acpnf78fuvxn0mkew3l0fd058hzquvz7w36x4gtupnz75xxcrtw79hu",
        6: "addr1vx2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzers66hrl8",
        7: "addr1w8phkx6acpnf78fuvxn0mkew3l0fd058hzquvz7w36x4gtcyjy7wx",
        14: "stake1uyehkck0lajq8gr28t9uxnuvgcqrc6070x3k9r8048z8y5gh6ffgw",
        15: "stake178phkx6acpnf78fuvxn0mkew3l0fd058hzquvz7w36x4gtcccycj5",
    },
    "testnet": {
        0: "addr_test1qz2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzer3n0d3vllmyqwsx5wktcd8cc3sq835lu7drv2xwl2wywfgs68faae",
        1: "addr_test1zrphkx6acpnf78fuvxn0mkew3l0fd058hzquvz7w36x4gten0d3vllmyqwsx5wktcd8cc3sq835lu7drv2xwl2wywfgsxj90mg",
        2: "addr_test1yz2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzerkr0vd4msrxnuwnccdxlhdjar77j6lg0wypcc9uar5d2shsf5r8qx",
        3: "addr_test1xrphkx6acpnf78fuvxn0mkew3l0fd058hzquvz7w36x4gt7r0vd4msrxnuwnccdxlhdjar77j6lg0wypcc9uar5d2shs4p04xh",
        4: "addr_test1gz2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzer5pnz75xxcrdw5vky",
        5: "addr_test12rphkx6acpnf78fuvxn0mkew3l0fd058hzquvz7w36x4gtupnz75xxcryqrvmw",
        6: "addr_test1vz2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzerspjrlsz",
        7: "addr_test1wrphkx6acpnf78fuvxn0mkew3l0fd058hzquvz7w36x4gtcl6szpr",
        14: "stake_test1uqehkck0lajq8gr28t9uxnuvgcqrc6070x3k9r8048z8y5gssrtvn",
        15: "stake_test17rphkx6acpnf78fuvxn0mkew3l0fd058hzquvz7w36x4gtcljw6kf",
    },
}

_BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _bech32_decode(text: str) -> bytes:
    """The data of a bech32 string (BIP-173: checksum constant 1, 5-bit groups)."""
    hrp, data = text.rsplit("1", 1)
    values = [_BECH32.index(c) for c in data]
    gen = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    chk = 1
    for x in [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp] + values:
        top, chk = chk >> 25, (chk & 0x1FFFFFF) << 5 ^ x
        for i in range(5):
            chk ^= gen[i] if (top >> i) & 1 else 0
    assert chk == 1, text
    acc = bits = 0
    out = bytearray()
    for x in values[:-6]:
        acc, bits = (acc << 5) | x, bits + 5
        while bits >= 8:
            bits -= 8
            out.append((acc >> bits) & 0xFF)
    return bytes(out)


def _blake2b_224(b: bytes) -> bytes:
    return hashlib.blake2b(b, digest_size=28).digest()


def _cip19_addr(kind: int, network: int) -> object:
    pay = key_hash_obj(_blake2b_224(_bech32_decode(CIP19_PAYMENT_VK)))
    stake = key_hash_obj(_blake2b_224(_bech32_decode(CIP19_STAKE_VK)))
    script = script_hash_obj(_bech32_decode(CIP19_SCRIPT))
    if kind >= 14:
        return AccountAddress(Network(network), AccountId(stake if kind == 14 else script))
    payment = script if kind & 1 else pay
    ref = [
        StakeRefBase(stake),
        StakeRefBase(stake),
        StakeRefBase(script),
        StakeRefBase(script),
        StakeRefPtr(CIP19_POINTER),
        StakeRefPtr(CIP19_POINTER),
        StakeRefNull(),
        StakeRefNull(),
    ][kind]
    return ShelleyAddr(Network(network), payment, ref)


CIP19_CASES = [(net, kind, text) for net, rows in CIP19.items() for kind, text in rows.items()]


@pytest.mark.parametrize(
    ("net", "kind", "text"), CIP19_CASES, ids=[f"{n}-type-{k:02d}" for n, k, _ in CIP19_CASES]
)
def test_cip19_vectors(net: str, kind: int, text: str) -> None:
    """Each CIP-19 address is the one vibe builds from the CIP's keys, both ways."""
    raw = _bech32_decode(text)
    assert raw[0] >> 4 == kind and raw[0] & 0x0F == (1 if net == "mainnet" else 0)
    want = _cip19_addr(kind, raw[0] & 0x0F)
    if kind >= 14:
        assert decode_account_address(raw) == want
        assert serialise_account_address(want) == raw  # type: ignore[arg-type]
    else:
        assert decode_addr(raw) == want
        assert serialise_addr(want) == raw  # type: ignore[arg-type]
