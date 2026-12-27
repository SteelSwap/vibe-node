"""The fields of an Alonzo-family witness set that UTXOW reads, as Haskell's ``Set``s and ``Map``s.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9), the lenses of
``AlonzoTxWits`` (vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxWits.hs,
``TxWits.hs`` below) that the Shelley, Alonzo and Babbage UTXOW helpers read
(``addrTxWitsL``, ``bootAddrTxWitsL``, ``scriptTxWitsL``, ``datsTxWitsL``,
``rdmrsTxWitsL``) and ``keyHashWitnessesTxWits``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:548-555).

The pycardano fork decodes and judges the witness set (``Tx.from_cbor``, m7.1.10); this
module re-reads the bytes it accepted to rebuild the values with Haskell's collection
semantics, which the fork's lists do not carry:

* ``atwrAddrTxWits :: Set (WitVKey Witness)``: below version 12 the decoder is
  ``Set.fromList`` of the list (TxWits.hs:630-649), and ``Ord (WitVKey kr)`` compares the
  key hash, then the Blake2b-256 of the signature (``hashTxBodySignature``,
  libs/cardano-ledger-core/src/Cardano/Ledger/Keys/WitVKey.hs:71-80). So the set is in
  that order, and an exact repeat collapses.
* ``atwrBootAddrTxWits :: Set BootstrapWitness``: ``Ord BootstrapWitness`` is
  ``comparing bootstrapWitKeyHash`` alone (libs/cardano-ledger-core/src/Cardano/Ledger/Keys/Bootstrap.hs:115-116),
  so two witnesses for the same Byron root with different signatures are one element:
  ``Set.fromList`` keeps the last (``Set.insert`` replaces an equal element). Only that
  one is verified (``validateVerifiedWits``).
* ``atwrScriptTxWits :: Map ScriptHash (Script era)``: keys 1, 3, 6 and 7 merged, each
  script keyed by ``hashScript`` of its original bytes (``addScriptsTxWitsRaw``).
* ``atwrDatsTxWits``: ``TxDats``, ``Map DataHash (Data era)`` keyed by ``hashData`` of
  each datum's original bytes (TxWits.hs:344-364).
* ``atwrRdmrsTxWits``: the keys of ``Redeemers`` (``Map (PlutusPurpose AsIx era) ...``),
  from the list or the map form (TxWits.hs:566-615); ``ConwayPlutusPurpose AsIx`` orders
  by constructor, then index, which is the ``(tag, index)`` pair.

Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass

from vibe.cardano.binary.decoder import allow_tag, decode_record_named
from vibe.cardano.binary.decoding import Decoder, TokenType, Version
from vibe.cardano.binary.decoding import decode_full_decoder as decode_full
from vibe.cardano.core_types import BootstrapWitness, DataHash, ScriptHash, WitVKey
from vibe.cardano.ledger.core.keys import bootstrap_wit_key_hash, hash_key
from vibe.cardano.ledger.core.plutus.language import Language, Plutus
from vibe.cardano.ledger.eras.allegra.scripts import dec_timelock
from vibe.cardano.ledger.eras.alonzo.scripts import (
    AlonzoScript,
    PlutusScript,
    TimelockScript,
    dec_plutus_binary,
    hash_script,
)

__all__ = [
    "AlonzoTxWitsFields",
    "alonzo_tx_wits_fields",
    "key_hash_witnesses_tx_wits",
    "wit_vkey_hash",
]

_SET_TAG = 258
#: Witness-set keys of the Plutus script lists and their languages (TxWits.hs:657-663, 678-690).
_PLUTUS_KEYS = {3: Language.PlutusV1, 6: Language.PlutusV2, 7: Language.PlutusV3}


def wit_vkey_hash(w: WitVKey) -> bytes:
    """``witVKeyHash``: ``hashKey`` of the witness's key (WitVKey.hs:126-127)."""
    return hash_key(w.vkey.payload)


def _signature_hash(sig: bytes) -> bytes:
    """``hashTxBodySignature``: Blake2b-256 of the raw signature (Hashes.hs:165-169)."""
    return hashlib.blake2b(sig, digest_size=32).digest()


@dataclass(frozen=True, slots=True)
class AlonzoTxWitsFields:
    """The witness set's fields with Haskell's collection semantics.

    Attributes:
        addr_tx_wits: ``addrTxWitsL``, in ``Set`` order.
        boot_addr_tx_wits: ``bootAddrTxWitsL``, in ``Set`` order (one per Byron root).
        script_tx_wits: ``scriptTxWitsL``.
        dats_tx_wits: ``datsTxWitsL . unTxDatsL``: data hash to the datum's original bytes.
        rdmrs_keys: ``Map.keys (rdmrsTxWitsL . unRedeemersL)``, ascending ``(tag, index)``.
    """

    addr_tx_wits: tuple[WitVKey, ...]
    boot_addr_tx_wits: tuple[BootstrapWitness, ...]
    script_tx_wits: Mapping[ScriptHash, AlonzoScript]
    dats_tx_wits: Mapping[DataHash, bytes]
    rdmrs_keys: tuple[tuple[int, int], ...]


def key_hash_witnesses_tx_wits(wits: AlonzoTxWitsFields) -> frozenset[bytes]:
    """``Set.map witVKeyHash addrTxWits ∪ Set.map bootstrapWitKeyHash bootAddrTxWits``.

    Haskell: ``keyHashWitnessesTxWits`` (Core.hs:548-555).
    """
    return frozenset(wit_vkey_hash(w) for w in wits.addr_tx_wits) | frozenset(
        bootstrap_wit_key_hash(w) for w in wits.boot_addr_tx_wits
    )


def _raw(d: Decoder) -> bytes:
    return d.with_slice(lambda d: d.skip_well_formed())[1]  # type: ignore[attr-defined]


def _elements(d: Decoder) -> list[bytes]:
    """A set-or-list of witnesses: optional tag 258, definite or indefinite list."""
    allow_tag(d, _SET_TAG)
    n = d.decode_list_len_or_indef()
    if n is not None:
        return [_raw(d) for _ in range(n)]
    out = []
    while not d.decode_break_or():
        out.append(_raw(d))
    return out


def _wit_vkey(version: Version, raw: bytes) -> WitVKey:
    """``[vkey, signature]``: ``decodeRecordNamed "WitVKey" (const 2)`` (WitVKey.hs:106-110),
    so a definite or an indefinite array (whose break is read here).
    """

    def fields(d: Decoder) -> WitVKey:
        vk = d.decode_bytes()
        sig = d.decode_bytes()
        return WitVKey.from_primitive([vk, sig])

    def go(d: Decoder) -> WitVKey:
        return decode_record_named(d, "WitVKey", lambda _: 2, fields)

    return decode_full(version, "WitVKey", go, raw)


def _bootstrap_wit(version: Version, raw: bytes) -> BootstrapWitness:
    """``[vkey, signature, chain code, attributes]``: ``decodeRecordNamed "BootstrapWitness"
    (const 4)`` (Bootstrap.hs:110-113), so a definite or an indefinite array.
    """

    def fields(d: Decoder) -> BootstrapWitness:
        vk = d.decode_bytes()
        sig = d.decode_bytes()
        cc = d.decode_bytes()
        attrs = d.decode_bytes()
        return BootstrapWitness.from_primitive([vk, sig, cc, attrs])

    def go(d: Decoder) -> BootstrapWitness:
        return decode_record_named(d, "BootstrapWitness", lambda _: 4, fields)

    return decode_full(version, "BootstrapWitness", go, raw)


def _purpose(d: Decoder) -> tuple[int, int]:
    return d.decode_word(), d.decode_word()


def _redeemer_keys(d: Decoder) -> list[tuple[int, int]]:
    """The ``(tag, index)`` of each redeemer: the map form ``{[tag, ix] => [data, ex]}``
    or the list form ``[[tag, ix, data, ex], ...]`` (TxWits.hs:566-615).

    Both arrays may be indefinite, as Haskell reads them: the map key is
    ``PlutusPurpose AsIx`` through ``CBORGroup``'s ``groupRecord``
    (``decodeRecordNamed "CBORGroup"``, libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Group.hs:33-35),
    the list entry ``decodeRecordNamed "Redeemer"`` (TxWits.hs:604-612).
    """
    tt = d.peek_token_type()
    keys: list[tuple[int, int]] = []
    if tt in (TokenType.MAP_LEN, TokenType.MAP_LEN64, TokenType.MAP_LEN_INDEF):
        n = d.decode_map_len_or_indef()
        i = 0
        while (i < n) if n is not None else not d.decode_break_or():
            keys.append(decode_record_named(d, "CBORGroup", lambda _: 2, _purpose))
            d.skip_well_formed()  # type: ignore[attr-defined]
            i += 1
        return keys
    for raw in _elements(d):

        def fields(d: Decoder) -> tuple[int, int]:
            k = _purpose(d)
            d.skip_well_formed()  # type: ignore[attr-defined]
            d.skip_well_formed()  # type: ignore[attr-defined]
            return k

        def entry(d: Decoder) -> tuple[int, int]:
            return decode_record_named(d, "Redeemer", lambda _: 4, fields)

        keys.append(decode_full(d.version, "Redeemer", entry, raw))
    return keys


def alonzo_tx_wits_fields(
    wits_bytes: bytes, version: Version, era: str = "Conway"
) -> AlonzoTxWitsFields:
    """Rebuild the witness set's fields from the bytes the decoder accepted at ``version``.

    The bytes must be a witness set the decoder (the pycardano fork's
    ``TransactionWitnessSet``) accepted at ``version``: this reads, it does not judge.

    Haskell: the fields of ``AlonzoTxWitsRaw`` as ``DecCBOR (Annotator (AlonzoTxWitsRaw
    era))`` builds them (TxWits.hs:619-721).
    """

    def walk(d: Decoder) -> AlonzoTxWitsFields:
        vkeys: dict[tuple[bytes, bytes], WitVKey] = {}
        boots: dict[bytes, BootstrapWitness] = {}
        scripts: dict[ScriptHash, AlonzoScript] = {}
        dats: dict[DataHash, bytes] = {}
        rdmrs: set[tuple[int, int]] = set()
        n = d.decode_map_len_or_indef()
        i = 0
        while (i < n) if n is not None else not d.decode_break_or():
            key = d.decode_word()
            if key == 0:
                for raw in _elements(d):
                    w = _wit_vkey(version, raw)
                    vkeys[(wit_vkey_hash(w), _signature_hash(w.signature))] = w
            elif key == 2:
                for raw in _elements(d):
                    b = _bootstrap_wit(version, raw)
                    boots[bootstrap_wit_key_hash(b)] = b  # Set.insert: the last one stays
            elif key == 1:
                for raw in _elements(d):
                    t = TimelockScript(decode_full(version, "Timelock", dec_timelock, raw))
                    scripts[hash_script(t)] = t
            elif key in _PLUTUS_KEYS:
                for raw in _elements(d):
                    binary = decode_full(version, "PlutusBinary", dec_plutus_binary, raw)
                    p = PlutusScript(era, Plutus(_PLUTUS_KEYS[key], binary))
                    scripts[hash_script(p)] = p
            elif key == 4:
                for raw in _elements(d):
                    dats[DataHash(hashlib.blake2b(raw, digest_size=32).digest())] = raw
            elif key == 5:
                rdmrs.update(_redeemer_keys(d))
            else:
                d.skip_well_formed()  # type: ignore[attr-defined]
            i += 1
        return AlonzoTxWitsFields(
            addr_tx_wits=tuple(vkeys[k] for k in sorted(vkeys)),
            boot_addr_tx_wits=tuple(boots[k] for k in sorted(boots)),
            script_tx_wits=scripts,
            dats_tx_wits=dats,
            rdmrs_keys=tuple(sorted(rdmrs)),
        )

    return decode_full(version, "TxWits", walk, wits_bytes)
