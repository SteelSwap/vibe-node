"""Read cardano-ledger's ``translations.cbor`` goldens into vibe's ledger inputs.

The goldens (``vendor/cardano-ledger/eras/{babbage,conway}/impl/golden/translations.cbor``
at the 11.2.4 pin 8af7a3a9; byte-identical to the copies the uplc fork tests under
``tests/cardano_ledger_sources/8af7a3a/``) are a CBOR list of ``TranslationInstance``
records (``eras/alonzo/impl/testlib/Test/Cardano/Ledger/Alonzo/Translation/
TranslationInstance.hs``)::

    encodeListLen 6 <> tiProtVer <> tiLanguage <> tiUtxo <> tiTx <> tiPlutusPurpose <> tiResult

decoded at the era's ``eraProtVerHigh`` (``deserializeTranslationInstances``). The
shape follows the uplc fork's ``tests/translation_instance.py`` (one ``Instance`` per
record, with its era, index, result version and the ``tiResult`` bytes); this reader
also decodes the first five fields with vibe's and the facade's decoders:

* ``tiProtVer``: ``ProtVer`` (``[major, minor]``);
* ``tiLanguage``: the ``Language`` enum (0 V1, 1 V2, 2 V3);
* ``tiUtxo``: ``UTxO era`` as a map from ``TxIn`` (vibe's ``decode_tx_in``) to the
  facade ``TxOut`` (``decode_tx_out_bytes``);
* ``tiTx``: the facade ``Tx`` (``Tx.from_cbor``);
* ``tiPlutusPurpose``: ``PlutusPurpose AsIx`` (``[tag, index]``).

``tiResult`` is a ``VersionedTxInfo`` in Generic ``Serialise``; it is kept as bytes:
the pinned 11.2.4 oracle's ``plutus.tx_info_to_data`` turns it into the ``toData``
bytes the translation is compared to.

Every instance is a successful translation: the generator keeps only those
(``mkPlutusTxInfo``, ``Translation/Golden.hs``), with ``epochInfo =
fixedEpochInfo (EpochSize 100) (mkSlotLength 1)`` and ``systemStart =
posixSecondsToUTCTime 1684445839000`` (TranslatableGen.hs; the value is in seconds).
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from functools import cache
from pathlib import Path

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import Version
from vibe.cardano.core_types import Tx, TxIn, TxOut
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.core.tx_in import decode_tx_in
from vibe.cardano.ledger.eras.alonzo.plutus.context import PlutusPurpose, PurposeTag
from vibe.cardano.ledger.eras.conway.tx_out import decode_tx_out_bytes

ROOT = Path(__file__).resolve().parents[5]
GOLDENS = {
    era: ROOT
    / "vendor"
    / "cardano-ledger"
    / "eras"
    / era
    / "impl"
    / "golden"
    / "translations.cbor"
    for era in ("babbage", "conway")
}
#: ``eraProtVerHigh`` of each era: the version the golden file is decoded at.
ERA_PROT_VER_HIGH = {"babbage": 8, "conway": 11}
#: The generator's ``systemStart``, in POSIX seconds (beyond Python's ``datetime``).
SYSTEM_START_POSIX_SECONDS = Fraction(1684445839000)
#: The generator's ``fixedEpochInfo``: epoch size 100 slots, slot length 1 s.
EPOCH_SIZE = 100
SLOT_LENGTH_SECONDS = 1

VERSIONS = ("PV1", "PV2", "PV3", "PV4")


@dataclass(frozen=True)
class Instance:
    """One ``TranslationInstance``.

    Attributes:
        era: ``"babbage"`` or ``"conway"``.
        index: position in the golden list.
        prot_ver: ``tiProtVer``.
        language: ``tiLanguage``.
        utxo: ``tiUtxo``.
        tx: ``tiTx``, or ``None`` when the facade cannot decode it (``tx_error``).
        tx_bytes: ``tiTx``'s bytes.
        purpose: ``tiPlutusPurpose`` (``AsIx``).
        version: ``"PV1"`` .. ``"PV4"``: the ``VersionedTxInfo`` constructor.
        result: the ``tiResult`` bytes (Generic ``Serialise``).
        tx_error: why ``tx`` is ``None``. No golden instance has one since the
            M7.1.4e repin (the fork decodes genesis delegation and MIR certificates).
        spans: the offsets in the golden of the instance's start, of ``tiResult``
            and of its end.
    """

    era: str
    index: int
    prot_ver: ProtVer
    language: Language
    utxo: dict[TxIn, TxOut]
    tx: Tx | None
    tx_bytes: bytes
    purpose: PlutusPurpose
    version: str
    result: bytes
    tx_error: str | None = None
    spans: tuple[int, int, int] = (0, 0, 0)

    @property
    def key(self) -> str:
        """``"era/index"``, the key of the fork's frozen oracle answers."""
        return f"{self.era}/{self.index}"


def _item(d: VersionedDecoder, raw: bytes) -> bytes:
    start = d.offset()
    d.skip_term()
    return raw[start : d.offset()]


def _loop(d: VersionedDecoder, n: int | None):
    i = 0
    while (i < n) if n is not None else not d.decode_break_or():
        yield i
        i += 1


def read_golden(era: str) -> list[Instance]:
    """Every ``TranslationInstance`` of ``era``'s golden, in order."""
    return read_instances(GOLDENS[era].read_bytes(), era)


@cache
def golden(era: str) -> tuple[Instance, ...]:
    """``era``'s instances, decoded once and shared by the txinfo test modules.

    A test that reads an instance several times gets the same objects. The modules
    parametrize over ``Instance.key`` only, and clear this cache when collection has
    taken the keys and again at each module's teardown, so the decoded transactions
    and UTxOs are not held for the whole session.
    """
    return tuple(read_golden(era))


def instance(key: str) -> Instance:
    """The instance of ``key`` (``"era/index"``), from :func:`golden`."""
    era, index = key.split("/")
    inst = golden(era)[int(index)]
    assert inst.key == key, (inst.key, key)
    return inst


def read_instances(raw: bytes, era: str) -> list[Instance]:
    """Every ``TranslationInstance`` of the golden bytes ``raw`` of ``era``, in order.

    ``deserializeTranslationInstances`` (TranslationInstance.hs) at ``eraProtVerHigh``;
    ``Instance.spans`` keeps each field's byte range for a re-encoding.
    """
    version = Version(ERA_PROT_VER_HIGH[era])
    d = VersionedDecoder(raw, version)
    out: list[Instance] = []
    for i in _loop(d, d.decode_list_len_or_indef()):
        inst_start = d.offset()
        if d.decode_list_len() != 6:
            raise ValueError(f"{era}/{i}: TranslationInstance is not a 6-element list")
        d.decode_list_len_of(2)
        pv = ProtVer(d.decode_word(), d.decode_word())
        lang = Language(d.decode_word())
        utxo: dict[TxIn, TxOut] = {}
        for _ in _loop(d, d.decode_map_len_or_indef()):
            tx_in = decode_tx_in(d)
            start = d.offset()
            utxo[tx_in] = decode_tx_out_bytes(_item(d, raw), int(version), start)
        tx_bytes = _item(d, raw)
        try:
            tx: Tx | None = Tx.from_cbor(tx_bytes, protocol_version=int(version))
            tx_error = None
        except Exception as e:  # the fork's DeserializeException / ValueError
            # Before the M7.1.4e repin the fork refused the 90 Babbage instances with
            # a genesis-delegation or MIR certificate; an instance the facade cannot
            # decode is still kept, untranslated.
            tx, tx_error = None, str(e)[:200]
        d.decode_list_len_of(2)
        purpose = PlutusPurpose(PurposeTag(d.decode_word()), d.decode_word32())
        result_start = d.offset()
        result = _item(d, raw)
        spans = (inst_start, result_start, d.offset())
        rv = VersionedDecoder(result, version)
        rv.decode_list_len()
        out.append(
            Instance(
                era,
                i,
                pv,
                lang,
                utxo,
                tx,
                tx_bytes,
                purpose,
                VERSIONS[rv.decode_word()],
                result,
                tx_error,
                spans,
            )
        )
    if not d.at_end():
        raise ValueError(f"{era}: trailing bytes after the instance list")
    return out


def ledger_tx_info(inst: Instance) -> object:
    """The ``LedgerTxInfo`` of the instance, with the generator's time parameters."""
    from vibe.cardano.consensus.blockchain_time import slot_length_from_sec
    from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info
    from vibe.cardano.ledger.eras.conway.tx_info import LedgerTxInfo

    return LedgerTxInfo(
        prot_ver=inst.prot_ver,
        epoch_info=fixed_epoch_info(EPOCH_SIZE, slot_length_from_sec(SLOT_LENGTH_SECONDS)),
        system_start=SYSTEM_START_POSIX_SECONDS,
        utxo=inst.utxo,
        tx=inst.tx,
        scripts_used={},
    )


def _map_header(n: int) -> bytes:
    return bytes([0xA0 + n]) if n < 24 else bytes([0xB8, n])


def uint(n: int) -> bytes:
    """The shortest CBOR head of the unsigned integer ``n`` (below 2^32)."""
    if n < 24:
        return bytes([n])
    if n < 256:
        return bytes([0x18, n])
    if n < 65536:
        return bytes([0x19]) + n.to_bytes(2, "big")
    return bytes([0x1A]) + n.to_bytes(4, "big")


def rewrite_tx(
    raw: bytes, version: int, drop: set[int] = frozenset(), add: dict | None = None
) -> bytes:
    """The transaction ``raw`` with body keys ``drop`` removed and ``add`` (key -> CBOR bytes) set.

    The body map is re-emitted in ascending key order; the witnesses and the rest are
    the original bytes (so the body hash, ``txInfoId``, changes with the body).
    """
    v = Version(version)
    d = VersionedDecoder(raw, v)
    d.decode_list_len()
    body_start = d.offset()
    n = d.decode_map_len()
    entries: dict[int, bytes] = {}
    for _ in range(n):
        key = d.decode_word()
        s = d.offset()
        d.skip_term()
        entries[key] = raw[s : d.offset()]
    body_end = d.offset()
    for k in drop:
        entries.pop(k, None)
    entries.update(add or {})
    body = _map_header(len(entries)) + b"".join(uint(k) + entries[k] for k in sorted(entries))
    return raw[:body_start] + body + raw[body_end:]
