"""Phase-2 transactions on the Conway devnet snapshot, for the 11.2.4 ledger oracle.

The committed devnet snapshot (``tests/conformance/vectors/ledger/devnet-conway``,
module m7.0.10: a real ``db-analyser --store-ledger`` snapshot at slot 1349) holds no
Plutus script output, and the keys of its outputs were never kept. To send the same
script transactions to Haskell and vibe, this module derives a snapshot from it:

* **UTxO** (the ``tables`` file, a CBOR map from MemPack ``TxIn`` to MemPack
  ``TxOut``, written by ``valuesMKEncoder``): new entries are added, outputs at an
  address of a key made here (``seed``) and at script addresses, built with vibe's
  ``mk_tx_out`` (the in-memory ``TxOut`` MemPack layout, Babbage/TxOut.hs:163-218);
* **protocol parameters** (in the ``state`` file): each copy of the Conway
  ``PParams`` (current, previous, and the two the DRep pulser holds) is decoded with
  vibe's ``ConwayPParams`` decoder, changed (protocol version, cost models) and
  re-encoded in place; an unchanged re-encoding equals the original bytes (checked);
* **checksum** (``meta``): ``crcOfConcat (crc state) (crc tables)``
  (ouroboros-consensus ``Util/CRC.hs:20-27``, ``V2/InMemory.hs:218-275``): the CRC32
  of the decimal digits of both CRCs.

The oracle then runs the node's own path on it: ``load_snapshot`` (the LedgerDB V2
in-memory loader, which checks the CRC), ``tick`` to slot 1350 and ``apply_tx``
(the mempool's ``applyTx``), so a transaction meets every UTXOW/UTXO/UTXOS rule of
11.2.4, phase 1 included: signatures, fees, collateral, the script integrity hash.

Transactions are built here as raw CBOR (body map, witness map, ``is_valid``,
``null`` metadata), signed with vibe's Ed25519 (``ed25519_sign`` of the body hash).
Their script integrity hash uses vibe's ``get_language_view``/``encode_lang_views``
(module 5.8), which the oracle checks.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import shutil
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

import cbor2

from vibe.cardano.binary.decoding import Version
from vibe.cardano.core_types import PlutusData, Tx, TxIn, TxOut, encode_data
from vibe.cardano.crypto.dsign import ed25519_derive_vk, ed25519_sign, gen_key_dsign
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.ledger.core.plutus.cost_models import (
    CostModels,
    encode_lang_views,
    get_language_view,
    mk_cost_model_lazy,
)
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.core.tx_in import decode_tx_in
from vibe.cardano.ledger.core.tx_out import pack_tx_in, tx_out_from_wire
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.ledger.eras.conway.tx_out import decode_tx_out_bytes

if TYPE_CHECKING:
    from vibe.cardano.ledger.eras.conway.tx import ConwayTx

ROOT = Path(__file__).resolve().parents[5]
DEVNET = ROOT / "tests/conformance/vectors/ledger/devnet-conway"
SNAPSHOT = "1349_db-analyser"
CONFIG = DEVNET / "env" / "configuration.yaml"
#: The devnet's network id (testnet magic 42) as the address header's low nibble.
NETWORK = 0
CONWAY = Version(9)
ADA = 1_000_000


# --- a minimal CBOR item walker (offsets only) -------------------------------------


def _head(raw: bytes, i: int) -> tuple[int, int | None, int]:
    ib = raw[i]
    mt, ai = ib >> 5, ib & 31
    i += 1
    if ai < 24:
        return mt, ai, i
    if ai == 31:
        return mt, None, i
    n = {24: 1, 25: 2, 26: 4, 27: 8}[ai]
    return mt, int.from_bytes(raw[i : i + n], "big"), i + n


def _skip(raw: bytes, i: int) -> int:
    mt, val, j = _head(raw, i)
    if mt in (0, 1, 7):
        return j
    if mt in (2, 3):
        if val is None:
            while raw[j] != 0xFF:
                j = _skip(raw, j)
            return j + 1
        return j + val
    if mt == 6:
        return _skip(raw, j)
    count = val if mt == 4 else (None if val is None else 2 * val)
    if count is None:
        while raw[j] != 0xFF:
            j = _skip(raw, j)
        return j + 1
    for _ in range(count):
        j = _skip(raw, j)
    return j


def _children(raw: bytes, i: int) -> list[int]:
    """Start offsets of an array's elements (or a map's keys and values, flattened)."""
    mt, val, j = _head(raw, i)
    while mt == 6:
        mt, val, j = _head(raw, j)
    if mt not in (4, 5):
        return []
    out = []
    count = None if val is None else (val if mt == 4 else 2 * val)
    k = 0
    while (k < count) if count is not None else raw[j] != 0xFF:
        out.append(j)
        j = _skip(raw, j)
        k += 1
    return out


def _find_pparams(raw: bytes) -> list[tuple[int, int]]:
    """Spans of every 31-element array whose element 12 is ``[10, 0]``-shaped and whose
    element 15 is a cost-model map: the Conway ``PParams`` copies of the state.
    """
    spans: list[tuple[int, int]] = []
    stack = [0]
    while stack:
        i = stack.pop()
        kids = _children(raw, i)
        mt = raw[i] >> 5
        if mt == 4 and len(kids) == 31:
            pv = raw[kids[12] : kids[13]]
            if len(pv) == 3 and pv[0] == 0x82 and raw[kids[15]] >> 5 == 5:
                spans.append((i, _skip(raw, i)))
                continue
        stack.extend(kids)
    return sorted(spans)


# --- the derived snapshot -----------------------------------------------------------


def _crc_of_concat(state: bytes, tables: bytes) -> int:
    return zlib.crc32((str(zlib.crc32(state)) + str(zlib.crc32(tables))).encode())


@dataclass
class Snapshot:
    """A derived snapshot on disk, and the inputs vibe needs for the same transactions.

    ``utxo`` holds the decoded wire outputs; :attr:`state_utxo` is the ledger's view of
    the same entries, the compact in-state outputs the oracle's snapshot holds (UTXOS
    and ``collectPlutusScriptsWithContext`` read this one, M7.4.9b).
    """

    path: Path
    pparams: ConwayPParams
    utxo: dict[TxIn, TxOut]

    @property
    def state_utxo(self) -> UTxO:
        return UTxO(MappingProxyType({k: tx_out_from_wire(v) for k, v in self.utxo.items()}))


def original_pparams() -> ConwayPParams:
    """The current ``PParams`` of the committed snapshot (protocol version 10.0)."""
    raw = (DEVNET / "snapshot" / SNAPSHOT / "state").read_bytes()
    s, e = _find_pparams(raw)[0]
    return ConwayPParams.from_cbor(raw[s:e], 9)


def write_snapshot(
    out_dir: Path,
    outputs: Mapping[TxIn, bytes],
    *,
    protocol_version: int | None = None,
    cost_models: Mapping[Language, Sequence[int] | None] | None = None,
) -> Snapshot:
    """Write ``out_dir/<SNAPSHOT>``: the devnet snapshot plus ``outputs`` (wire ``TxOut`` CBOR).

    ``protocol_version`` replaces the major version of every ``PParams`` copy;
    ``cost_models`` replaces those languages' parameters (``None`` removes the language).
    """
    src = DEVNET / "snapshot" / SNAPSHOT
    state = src.joinpath("state").read_bytes()
    tables = src.joinpath("tables").read_bytes()

    # PParams, rewritten from the end so earlier offsets stay valid.
    new_state = state
    pparams: ConwayPParams | None = None
    for s, e in reversed(_find_pparams(state)):
        pp = ConwayPParams.from_cbor(state[s:e], 9)
        assert pp.to_cbor() == state[s:e], "ConwayPParams does not re-encode the snapshot's bytes"
        if protocol_version is not None:
            pp = dataclasses.replace(pp, cpp_protocol_version=ProtVer(protocol_version, 0))
        if cost_models:
            valid = dict(pp.cpp_cost_models.valid)
            for lang, params in cost_models.items():
                if params is None:
                    valid.pop(Language(lang), None)
                else:
                    valid[Language(lang)] = mk_cost_model_lazy(Language(lang), params)
            pp = dataclasses.replace(
                pp, cpp_cost_models=CostModels(valid, dict(pp.cpp_cost_models.unknown))
            )
        new_state = new_state[:s] + pp.to_cbor() + new_state[e:]
        pparams = pp
    assert pparams is not None

    # UTxO table: ``[ {txin: txout, ...} ]`` with the new entries appended.
    assert tables[0] == 0x81
    mt, n, j = _head(tables, 1)
    assert mt == 5 and n is not None
    body = tables[j:]
    extra = b"".join(
        cbor2.dumps(pack_tx_in(txin)) + cbor2.dumps(tx_out_from_wire(_wire(raw)).packed)
        for txin, raw in outputs.items()
    )
    new_tables = b"\x81" + _map_head(n + len(outputs)) + body + extra

    dest = out_dir / SNAPSHOT
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    dest.joinpath("state").write_bytes(new_state)
    dest.joinpath("tables").write_bytes(new_tables)
    meta = json.loads(src.joinpath("meta").read_text())
    meta["checksum"] = _crc_of_concat(new_state, new_tables)
    dest.joinpath("meta").write_text(json.dumps(meta, separators=(",", ":")))
    utxo = {txin: _wire(raw) for txin, raw in outputs.items()}
    return Snapshot(dest, pparams, utxo)


def offline_snapshot(outputs: Mapping[TxIn, bytes]) -> Snapshot:
    """Vibe's inputs for ``outputs`` under the committed snapshot's ``PParams``, nothing written."""
    return Snapshot(
        Path(), original_pparams(), {txin: _wire(raw) for txin, raw in outputs.items()}
    )


def _map_head(n: int) -> bytes:
    if n < 24:
        return bytes([0xA0 | n])
    if n < 256:
        return bytes([0xB8, n])
    return bytes([0xB9]) + n.to_bytes(2, "big")


def _wire(raw: bytes) -> TxOut:
    return decode_tx_out_bytes(raw, 9)


# --- keys, addresses, scripts -------------------------------------------------------


@dataclass(frozen=True)
class Key:
    """An Ed25519 payment key made from a fixed seed."""

    seed: bytes

    @property
    def vkey(self) -> bytes:
        return bytes(ed25519_derive_vk(gen_key_dsign(self.seed)))

    @property
    def key_hash(self) -> bytes:
        return hashlib.blake2b(self.vkey, digest_size=28).digest()

    @property
    def address(self) -> bytes:
        """An enterprise address (header ``0x60 | network``) of the key."""
        return bytes([0x60 | NETWORK]) + self.key_hash

    def sign(self, body_hash: bytes) -> bytes:
        return bytes(ed25519_sign(gen_key_dsign(self.seed), body_hash))


KEY = Key(hashlib.sha256(b"vibe-node m7.5.10 phase-2 devnet key").digest())

_LANG_TAG = {Language.PlutusV1: 1, Language.PlutusV2: 2, Language.PlutusV3: 3}
_WITS_KEY = {Language.PlutusV1: 3, Language.PlutusV2: 6, Language.PlutusV3: 7}


@dataclass(frozen=True)
class Script:
    """A Plutus script: its language and its serialised bytes (``PlutusBinary``)."""

    language: Language
    binary: bytes

    @classmethod
    def from_uplc(cls, language: Language, text: str) -> Script:
        """Parse UPLC text with the uplc fork's tooling (test only) and flatten it."""
        from uplc.tools import flatten, parse

        return cls(Language(language), flatten(parse(text)))

    @property
    def hash(self) -> bytes:
        return hashlib.blake2b(
            bytes([_LANG_TAG[self.language]]) + self.binary, digest_size=28
        ).digest()

    @property
    def address(self) -> bytes:
        """An enterprise script address (header ``0x70 | network``)."""
        return bytes([0x70 | NETWORK]) + self.hash


def tx_out(
    address: bytes,
    coin: int,
    *,
    datum_hash: bytes | None = None,
    inline_datum: PlutusData | None = None,
    multi_asset: Mapping[bytes, Mapping[bytes, int]] | None = None,
    script_ref: Script | None = None,
) -> bytes:
    """A Babbage-form (map) output: ``{0: addr, 1: value, ?2: datum, ?3: script_ref}``.

    ``script_ref`` is ``#6.24(bytes .cbor script)`` with ``script = [tag, bytes]``, the
    tag the language's (1 V1, 2 V2, 3 V3; Babbage/Scripts.hs ``EncCBOR AlonzoScript``).
    """
    value: object = coin
    if multi_asset:
        value = [coin, {pid: dict(assets) for pid, assets in multi_asset.items()}]
    m: dict[int, object] = {0: address, 1: value}
    if datum_hash is not None:
        m[2] = [0, datum_hash]
    elif inline_datum is not None:
        m[2] = [1, cbor2.CBORTag(24, encode_data(inline_datum))]
    if script_ref is not None:
        script = _dumps([_LANG_TAG[script_ref.language], script_ref.binary])
        m[3] = cbor2.CBORTag(24, script)
    return _dumps(m)


def hash_data(d: PlutusData) -> bytes:
    """``hashData`` (Plutus/Data.hs): Blake2b-256 of the ``Data`` CBOR."""
    return hashlib.blake2b(encode_data(d), digest_size=32).digest()


def tx_in(n: int) -> TxIn:
    """A fresh input of the derived UTxO: a made-up transaction id, index 0."""
    tid = hashlib.sha256(b"vibe-node m7.5.10 utxo %d" % n).digest()
    return decode_tx_in_bytes(tid, 0)


def decode_tx_in_bytes(tid: bytes, ix: int) -> TxIn:
    from vibe.cardano.binary.decoder import VersionedDecoder

    return decode_tx_in(VersionedDecoder(cbor2.dumps([tid, ix]), CONWAY))


# --- transactions -------------------------------------------------------------------


@dataclass
class Redeemer:
    """One redeemer: purpose tag and index, data and ex units ``(mem, steps)``."""

    tag: int
    index: int
    data: PlutusData
    ex_units: tuple[int, int]


@dataclass
class TxSpec:
    """What a transaction holds; :func:`build_tx` turns it into signed CBOR."""

    inputs: list[TxIn]
    outputs: list[bytes]
    fee: int
    collateral: list[TxIn] = field(default_factory=list)
    mint: dict[bytes, dict[bytes, int]] = field(default_factory=dict)
    scripts: list[Script] = field(default_factory=list)
    datums: list[PlutusData] = field(default_factory=list)
    redeemers: list[Redeemer] = field(default_factory=list)
    is_valid: bool = True
    reference_inputs: list[TxIn] = field(default_factory=list)
    #: Further body fields (certificates 4, withdrawals 5, votes 19, proposals 20), as
    #: CBOR-ready values.
    extra_body: dict[int, object] = field(default_factory=dict)
    #: Languages of scripts run from reference inputs (not in the witnesses): their
    #: language views go into the script integrity hash too.
    reference_script_languages: set[Language] = field(default_factory=set)


def _txin_cbor(t: TxIn) -> list[object]:
    return [bytes(t.transaction_id), int(t.index)]


def _set(items: list[object]) -> cbor2.CBORTag:
    return cbor2.CBORTag(258, items)


def _sorted_ins(ins: Sequence[TxIn]) -> list[TxIn]:
    return sorted(ins, key=lambda t: (bytes(t.transaction_id), int(t.index)))


class _Pre:
    """Pre-encoded CBOR, written as is (cbor2's ``default`` hook)."""

    def __init__(self, b: bytes) -> None:
        self.b = b


def _uint_head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * size):
            return bytes([major << 5 | ai]) + n.to_bytes(size, "big")
    raise ValueError(n)


def _dumps(obj: object) -> bytes:
    """Canonical-length CBOR of ``obj``; dict keys in insertion order, tuples as arrays."""
    if isinstance(obj, _Pre):
        return obj.b
    if obj is None:
        return b"\xf6"
    if isinstance(obj, bool):
        return b"\xf5" if obj else b"\xf4"
    if isinstance(obj, int):
        return _uint_head(0, obj) if obj >= 0 else _uint_head(1, -1 - obj)
    if isinstance(obj, (bytes, bytearray)):
        return _uint_head(2, len(obj)) + bytes(obj)
    if isinstance(obj, str):
        b = obj.encode()
        return _uint_head(3, len(b)) + b
    if isinstance(obj, (list, tuple)):
        return _uint_head(4, len(obj)) + b"".join(_dumps(x) for x in obj)
    if isinstance(obj, dict):
        return _uint_head(5, len(obj)) + b"".join(_dumps(k) + _dumps(v) for k, v in obj.items())
    if isinstance(obj, cbor2.CBORTag):
        return _uint_head(6, obj.tag) + _dumps(obj.value)
    raise TypeError(type(obj))


def build_tx(spec: TxSpec, pparams: ConwayPParams, signers: Sequence[Key] = (KEY,)) -> bytes:
    """The transaction's CBOR: ``[body, witnesses, is_valid, null]``, signed by ``signers``."""
    redeemers: dict[object, object] = {}
    for r in sorted(spec.redeemers, key=lambda r: (r.tag, r.index)):
        redeemers[(r.tag, r.index)] = [_Pre(encode_data(r.data)), list(r.ex_units)]
    rdmrs_bytes = _dumps(redeemers) if redeemers else b""
    dats_bytes = _dumps(_set([_Pre(encode_data(d)) for d in spec.datums])) if spec.datums else b""

    body: dict[int, object] = {
        0: _set([_txin_cbor(t) for t in _sorted_ins(spec.inputs)]),
        1: [_Pre(o) for o in spec.outputs],
        2: spec.fee,
    }
    if spec.mint:
        body[9] = {pid: dict(a) for pid, a in sorted(spec.mint.items())}
    if spec.redeemers:
        langs = {s.language for s in spec.scripts} | spec.reference_script_languages
        pv = int(pparams.cpp_protocol_version.major)
        views = encode_lang_views(
            [get_language_view(pv, pparams.cpp_cost_models, lang) for lang in langs]
        )
        body[11] = hashlib.blake2b(rdmrs_bytes + dats_bytes + views, digest_size=32).digest()
    if spec.collateral:
        body[13] = _set([_txin_cbor(t) for t in _sorted_ins(spec.collateral)])
    if spec.reference_inputs:
        body[18] = _set([_txin_cbor(t) for t in _sorted_ins(spec.reference_inputs)])
    body.update(spec.extra_body)
    body = dict(sorted(body.items()))
    body_bytes = _dumps(body)
    body_hash = hashlib.blake2b(body_bytes, digest_size=32).digest()

    wits: dict[int, object] = {}
    if signers:
        wits[0] = _set([[k.vkey, k.sign(body_hash)] for k in signers])
    by_lang: dict[int, list[bytes]] = {}
    for s in spec.scripts:
        by_lang.setdefault(_WITS_KEY[s.language], []).append(s.binary)
    for key in sorted(by_lang):
        wits[key] = _set(by_lang[key])
    if spec.datums:
        wits[4] = _Pre(dats_bytes)
    if redeemers:
        wits[5] = _Pre(rdmrs_bytes)
    return b"\x84" + body_bytes + _dumps(wits) + (b"\xf5" if spec.is_valid else b"\xf4") + b"\xf6"


def facade_tx(tx_bytes: bytes) -> Tx:
    """The facade ``Tx`` of the bytes, as vibe's translation reads it."""
    return Tx.from_cbor(tx_bytes, protocol_version=9)


def conway_tx(tx_bytes: bytes) -> ConwayTx:
    """The ledger's ``ConwayTx`` of the bytes (``decCBOR`` at ``eraProtVerLow`` 9), as UTXOS has it."""
    from vibe.cardano.binary.decoding import decode_full_decoder
    from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx

    return decode_full_decoder(CONWAY, "Tx", decode_conway_tx, tx_bytes)
