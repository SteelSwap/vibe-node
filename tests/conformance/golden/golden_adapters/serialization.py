"""Serialization system (S1) adapters: the Cardano envelopes, GenTx/GenTxId and ledger txs.

All of these wire the contract entry points of m7.1.0, which are stubs until
their modules land (their ``NotImplementedError`` names the module):

* ``cardano/{disk,n2n,n2c}/Block``: the m7.1.7 strict codecs of
  ``vibe.cardano.serialization.cardano_block`` (``encodeDiskHfcBlock`` /
  ``decodeDiskHfcBlock``, Cardano/Node.hs:159-207; N2N/N2C
  ``wrapCBORinCBOR``), which run the era block's decoder where Haskell runs
  it (the Shelley-based ones registered here from m7.1.12a's
  ``vibe.cardano.ledger.eras.block``, with Conway's transaction parts from
  m7.1.12b; the pre-Conway parts wait on m7.1.15; Byron m7.2.13); a
  block's hash is ``blockHash`` (``vibe.cardano.network.block.block_hash``)
  of the decoded era block, which must equal ``HeaderHash_Byron`` for
  ``Block_Byron_regular`` (Byron/Examples.hs:259-260);
* ``cardano/n2n/Header``: the m7.1.7 strict header codec (``dispatchDecoder``,
  SerialiseNodeToNode.hs), which runs the era header's decoder inside
  ``fromSerialised``, as Haskell does. The Praos header of m7.1.5
  (``vibe.cardano.protocol.praos.header.decode_header``) is registered here
  for Babbage and Conway and the TPraos header of m7.1.5b
  (``vibe.cardano.protocol.tpraos.header.decode_bheader``) for Shelley,
  Allegra, Mary and Alonzo (:func:`_register_shelley_headers`), and Byron's
  ``decodeDiskDep`` (m7.2.13a, :func:`_register_byron`);
* ``shelley/n2n/Header``: the Shelley-only block's header codec,
  ``wrapCBORinCBOR encodeShelleyHeader`` / ``unwrapCBORinCBOR
  decodeShelleyHeader`` (SS:206-212): the TPraos header inside tag 24,
  decoded at Shelley's ``eraProtVerLow`` (2);
* ``{cardano,shelley}/{n2n,n2c}/SerialisedBlock`` and
  ``shelley/n2n/SerialisedHeader``: ``Serialised``, the bytes inside tag 24
  and nothing more (``instance Serialise (Serialised a)``,
  ouroboros-network Block.hs:495-504), which is all Haskell decodes;
* ``cardano/n2n/SerialisedHeader``: the HFC ``SerialisedHeader`` (``NS`` of
  the era's serialised header, Byron with its nested context;
  ``distribSerialisedHeader``, HardFork/Combinator/Serialisation/Common.hs:593-620),
  whose era index must be the era the file names;
* ``cardano/{n2n,n2c}/GenTx`` and ``GenTxId``: ``vibe.cardano.serialization.gentx``
  (Shelley/Ledger/Mempool.hs:241-290); a GenTx's hash is its ``tx_id``, taken
  from the original body bytes (``txIdTx``), and must equal ``GenTxId_*``;
* ``ledger/tx``: ``decode_conway_tx`` (Conway only; ``cborAnnGoldenSpec`` at
  ``eraProtVerLow`` = 9). Its hash is the one ``hashtx.hex`` holds: Dijkstra's
  ``hashTx`` (:func:`_hash_tx`), not ``txId``.

* ``byron/{disk,n2n,n2c}/Block``, ``byron/n2n/Header`` and
  ``byron/n2n/SerialisedHeader``: Byron's own codecs
  (``vibe.cardano.consensus.byron.serialisation``; Byron/Node/Serialisation.hs:50-140)
  with the goldens' epoch size, 100 (``codecConfig = mkByronCodecConfig
  CC.dummyConfig``, Byron/Examples.hs:110-111; ``dummyK = 10``); a Byron
  block's hash is ``byronBlockHash``, which ``HeaderHash`` holds
  (Byron/Examples.hs:259-260). The Byron ledger goldens (``byron-ledger/*``)
  stay unwired (``byron-deferred.toml``).

"Decode" means the full strict decode, payload included: an envelope that
passes the era's payload through as opaque bytes would make the re-encoding
check trivial. The ``Serialised`` kinds are the exception, because Haskell's
codec of them is itself opaque.
"""

from __future__ import annotations

from golden_adapters._base import Adapter
from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
from vibe.cardano.consensus.byron import serialisation as bs
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, era_name
from vibe.cardano.ledger.eras.block import register_block_decoders
from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx
from vibe.cardano.network.block import block_hash
from vibe.cardano.protocol.praos.header import decode_header
from vibe.cardano.protocol.tpraos.header import decode_bheader
from vibe.cardano.serialization import cardano_block as cb
from vibe.cardano.serialization import gentx as gt
from vibe.tools.oracle.types import GoldenCase, register_codec

_BLOCK = {
    "cardano/disk/Block": (cb.decode_disk_block_strict, cb.encode_disk_block),
    "cardano/n2n/Block": (cb.decode_n2n_block_strict, cb.encode_n2n_block),
    "cardano/n2c/Block": (cb.decode_n2c_block_strict, cb.encode_n2c_block),
}


def _full(label: str, dec, case: GoldenCase) -> object:  # type: ignore[no-untyped-def]
    # The outer envelope is version-independent; payload decoders pick the
    # era's eraProtVerLow themselves.
    return decode_full(0, label, dec, case.data)


def _block(dec, case: GoldenCase) -> tuple[cb.CardanoBlock, object]:  # type: ignore[no-untyped-def]
    return _full("CardanoBlock", dec, case)  # type: ignore[return-value]


def _header(case: GoldenCase) -> tuple[int, cb.SerialisedHeader]:
    hdr, _ = _full("Header", cb.decode_n2n_header_strict, case)  # type: ignore[misc]
    return hdr.era_index, hdr


def _serialised_header(case: GoldenCase) -> cb.SerialisedHeader:
    hdr = _full("SerialisedHeader", cb.decode_serialised_header, case)
    if case.era is not None and era_name(hdr.era_index).lower() != case.era:  # type: ignore[attr-defined]
        raise AssertionError(f"era index {hdr.era_index} in a {case.era} golden")  # type: ignore[attr-defined]
    return hdr  # type: ignore[return-value]


for _kind, (_dec, _enc) in _BLOCK.items():
    register_codec(
        Adapter(
            kinds=frozenset({_kind}),
            dec=lambda case, _d=_dec: _block(_d, case),
            enc=lambda value, _case, _e=_enc: _e(value[0]),  # type: ignore[index]
            hsh=lambda value: bytes(block_hash(value[1])),  # type: ignore[index]
        )
    )


def _praos_header(d, _ctxt):  # type: ignore[no-untyped-def]
    return decode_header(d)


def _tpraos_header(d, _ctxt):  # type: ignore[no-untyped-def]
    return decode_bheader(d)


def _register_shelley_headers() -> None:
    """Install the header decoder of every Shelley-based era, once per process.

    Haskell: ``decodeShelleyHeader`` (Shelley/Ledger/Block.hs), ``eraDecoder
    @era`` over ``DecCBOR (Annotator (ShelleyProtocolHeader proto))``: the
    TPraos ``BHeader`` for Shelley to Alonzo and the Praos ``Header`` for
    Babbage and Conway (``ProtocolHeader``, Shelley/Protocol/{TPraos,Praos}.hs).
    The registry runs it at the era's ``eraProtVerLow`` (Shelley 2, Allegra
    3, Mary 4, Alonzo 5, Babbage 7, Conway 9). The node's own wiring of the
    strict codecs (m7.1.12, m7.3.9) takes this registration over when it
    lands; until then only this adapter uses them.
    """
    eras = {
        CardanoEra.SHELLEY: _tpraos_header,
        CardanoEra.ALLEGRA: _tpraos_header,
        CardanoEra.MARY: _tpraos_header,
        CardanoEra.ALONZO: _tpraos_header,
        CardanoEra.BABBAGE: _praos_header,
        CardanoEra.CONWAY: _praos_header,
    }
    for era, dec in eras.items():
        if cb._HEADER_DECODERS[era] is cb._DEFAULT_HEADER_DECODERS[era]:
            cb.register_header_decoder(era, dec)


_register_shelley_headers()

# The Shelley-based era blocks (m7.1.12a): header, then the body segments; each
# transaction part goes to its era's strict decoder: Conway's (m7.1.12b) are
# installed here too; until m7.1.15 registers Shelley to Babbage's the first
# part raises NotImplementedError naming it (vibe.cardano.ledger.eras.block).
register_block_decoders()


#: The Byron goldens' ``CodecConfig``: ``kEpochSlots dummyK`` = 10 * 10
#: (cardano-ledger eras/byron/ledger/impl/testlib/Test/Cardano/Chain/Genesis/Dummy.hs:67-71).
_BYRON_CFG = bs.ByronCodecConfig(100)


def _register_byron() -> None:
    """Install Byron's block and header decoders in the HFC registry, once per process.

    Haskell: the Byron entry of ``CardanoCodecConfig`` (``Byron.codecConfig``,
    Test/Consensus/Cardano/Examples.hs:380-383). The node's own registration
    (with the epoch size of its Byron genesis) is part b of m7.2.13.
    """
    tags = (0, 1)
    if all(cb._BLOCK_DECODERS[t] is cb._DEFAULT_BLOCK_DECODERS[t] for t in tags) and (
        cb._HEADER_DECODERS[CardanoEra.BYRON] is cb._DEFAULT_HEADER_DECODERS[CardanoEra.BYRON]
    ):
        bs.register_byron_codecs(_BYRON_CFG)


_register_byron()


def _byron(label: str, dec, case: GoldenCase) -> object:  # type: ignore[no-untyped-def]
    return _full(label, lambda d: dec(_BYRON_CFG, d), case)


_BYRON_BLOCK = {
    "byron/disk/Block": (bs.decode_byron_block, bs.encode_byron_block),
    "byron/n2n/Block": (bs.decode_byron_n2n_block, bs.encode_byron_n2n_block),
    "byron/n2c/Block": (bs.decode_byron_n2n_block, bs.encode_byron_n2n_block),
}
for _kind, (_dec, _enc) in _BYRON_BLOCK.items():
    register_codec(
        Adapter(
            kinds=frozenset({_kind}),
            dec=lambda case, _d=_dec: _byron("ByronBlock", _d, case),
            enc=lambda value, _case, _e=_enc: _e(value),
            hsh=lambda value: bytes(block_hash(value)),  # type: ignore[arg-type]
        )
    )

register_codec(
    Adapter(
        kinds=frozenset({"byron/n2n/Header"}),
        dec=lambda case: _byron("Header", bs.decode_byron_n2n_header, case),
        enc=lambda value, _case: bs.encode_byron_n2n_header(value),  # type: ignore[arg-type]
    )
)
register_codec(
    Adapter(
        kinds=frozenset({"byron/n2n/SerialisedHeader"}),
        dec=lambda case: _full("SerialisedHeader", bs.decode_gen_dep_pair, case),
        enc=lambda value, _case: bs.encode_gen_dep_pair(*value),  # type: ignore[misc]
    )
)


def _shelley_n2n_header(case: GoldenCase) -> object:
    inner = _full("Header", cb.decode_serialised, case)
    return decode_full(ERA_PROT_VER_LOW["Shelley"], "BHeader", decode_bheader, inner)  # type: ignore[arg-type]


register_codec(
    Adapter(
        kinds=frozenset({"shelley/n2n/Header"}),
        dec=_shelley_n2n_header,
        enc=lambda value, _case: cb.encode_serialised(value.memo.original_bytes),  # type: ignore[attr-defined]
    )
)

register_codec(
    Adapter(
        kinds=frozenset({"cardano/n2n/Header"}),
        dec=_header,
        enc=lambda value, _case: cb.encode_n2n_header(*value),  # type: ignore[misc]
    )
)

register_codec(
    Adapter(
        kinds=frozenset(
            {
                "cardano/n2n/SerialisedBlock",
                "cardano/n2c/SerialisedBlock",
                "shelley/n2n/SerialisedBlock",
                "shelley/n2c/SerialisedBlock",
                "shelley/n2n/SerialisedHeader",
                "byron/n2n/SerialisedBlock",
                "byron/n2c/SerialisedBlock",
            }
        ),
        dec=lambda case: _full("Serialised", cb.decode_serialised, case),
        enc=lambda value, _case: cb.encode_serialised(value),  # type: ignore[arg-type]
    )
)

register_codec(
    Adapter(
        kinds=frozenset({"cardano/n2n/SerialisedHeader"}),
        dec=_serialised_header,
        enc=lambda value, _case: cb.encode_serialised_header(value),  # type: ignore[arg-type]
    )
)

register_codec(
    Adapter(
        kinds=frozenset({"cardano/n2n/GenTx", "cardano/n2c/GenTx"}),
        dec=lambda case: _full("GenTx", gt.decode_gentx, case),
        enc=lambda value, _case: gt.encode_gentx(value),  # type: ignore[arg-type]
        hsh=lambda value: bytes(value.tx_id),  # type: ignore[attr-defined]
    )
)
register_codec(
    Adapter(
        kinds=frozenset({"cardano/n2n/GenTxId", "cardano/n2c/GenTxId"}),
        dec=lambda case: _full("GenTxId", gt.decode_gentxid, case),
        enc=lambda value, _case: gt.encode_gentxid(value),  # type: ignore[arg-type]
        hsh=lambda value: bytes(value.tx_id),  # type: ignore[attr-defined]
    )
)


def _era_tx_decoders() -> dict[str, tuple[int, object]]:
    """Each era's ``DecCBOR (Annotator (Tx TopTx era))`` and its ``eraProtVerLow``
    (m7.1.11 Conway, m7.1.15a Shelley to Babbage).
    """
    from vibe.cardano.ledger.eras.allegra.tx import decode_allegra_era_tx
    from vibe.cardano.ledger.eras.alonzo.tx import decode_alonzo_era_tx
    from vibe.cardano.ledger.eras.babbage.tx import decode_babbage_era_tx
    from vibe.cardano.ledger.eras.mary.tx import decode_mary_era_tx
    from vibe.cardano.ledger.eras.shelley.tx import decode_shelley_era_tx

    return {
        "shelley": (2, decode_shelley_era_tx),
        "allegra": (3, decode_allegra_era_tx),
        "mary": (4, decode_mary_era_tx),
        "alonzo": (5, decode_alonzo_era_tx),
        "babbage": (7, decode_babbage_era_tx),
        "conway": (9, decode_conway_tx),
    }


def _dec_tx(case: GoldenCase) -> object:
    era = _era_tx_decoders().get(case.era)
    if era is None:
        raise NotImplementedError(f"no vibe tx decoder for the {case.era} era")
    version, dec = era
    return decode_full(version, "Tx", dec, case.data)  # type: ignore[arg-type]


def _enc_tx(value: object, _case: GoldenCase) -> bytes:
    # ``toCBORForMempoolSubmission`` (Alonzo/Tx.hs:530-566) from Alonzo, ``ShelleyTx``'s
    # ``EncCBOR`` (Shelley/Tx.hs:294-303) before: the body, the witness set and the
    # auxiliary data write their memoized original bytes.
    return value.to_cbor()  # type: ignore[attr-defined]


def _hash_tx(value: object) -> bytes:
    """``hashTx`` (``DijkstraEraTx``, eras/dijkstra/impl/src/Cardano/Ledger/Dijkstra/Tx.hs:444-470).

    Blake2b-256 of the body, witness-set and (if present) auxiliary-data
    hashes, each over its memoized original bytes, followed by the CBOR of
    the is-valid flag. It is not ``txIdTx`` (the body hash alone), which is
    what ``hashtx.hex`` would be compared with if this were ``tx_id``.
    """
    hash_tx = getattr(value, "hash_tx", None)
    if hash_tx is None:
        raise NotImplementedError("no vibe hashTx (DijkstraEraTx): Dijkstra is upgrade track")
    return bytes(hash_tx())


register_codec(Adapter(kinds=frozenset({"ledger/tx"}), dec=_dec_tx, enc=_enc_tx, hsh=_hash_tx))


def _ledger_block(case: GoldenCase, data: bytes) -> object:
    """``decodeFullAnnotator`` of ``Block (BHeader StandardCrypto) AlonzoEra`` at the case's
    version (``pv5`` / ``pv6``), the transaction parts through m7.1.15a's Alonzo decoders.
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.eras import block as lb

    version = int(case.version.removeprefix("pv"))
    return decode_full(
        Version(version),
        "Block",
        lambda d: lb.decode_block(d, "Alonzo", lb._TX_PARTS["Alonzo"]),
        data,
    )


def _enc_ledger_block(value: object, _case: GoldenCase) -> bytes:
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import serialize_encoding
    from vibe.cardano.ledger.eras import block as lb

    return serialize_encoding(Version(5), lambda e: lb.encode_block(e, value))  # type: ignore[arg-type]


#: ``goldenMinFee``'s parameters and answer (Alonzo/Golden.hs:257-268): ``txFeePerByte``
#: 44, ``txFeeFixed`` 155381, prices 0.0577 / 0.0000721, and ``Coin 1006053 `shouldBe`
#: alonzoMinFeeTx pp firstTx``.
ALONZO_4228_MIN_FEE = 1_006_053


def _min_fee_block(case: GoldenCase) -> object:
    """The 4228 block, decoded as Haskell's ``goldenMinFee`` decodes it, and its first
    transaction's ``alonzoMinFeeTx`` checked against Haskell's 1006053 (M7.4.5).

    ``alonzoMinFeeTx`` (Alonzo/Tx.hs:498-508) over ``sizeTxF`` (``toCBORForSizeComputation``,
    :377-385, 485-496) and ``getTotalExUnits`` (:330-331): vibe's
    :func:`~vibe.cardano.ledger.eras.alonzo.tx.alonzo_min_fee_tx`,
    :meth:`~vibe.cardano.ledger.eras.alonzo.tx.AlonzoTx.size` and
    :func:`~vibe.cardano.ledger.eras.alonzo.tx.get_total_ex_units`.
    """
    from dataclasses import replace
    from fractions import Fraction

    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.core.base_types import NonNegativeInterval
    from vibe.cardano.ledger.core.coin import CoinPerByte, CompactCoin
    from vibe.cardano.ledger.core.plutus.ex_units import Prices
    from vibe.cardano.ledger.eras.alonzo.pparams import AlonzoPParams
    from vibe.cardano.ledger.eras.alonzo.tx import (
        alonzo_min_fee_tx,
        decode_alonzo_era_tx,
        get_total_ex_units,
    )

    blk = _ledger_block(case, case.data)
    first = blk.block_body.txs()[0]  # type: ignore[attr-defined]  # ``tx :<| _`` (:252-255)
    raw = (
        b"\x84"
        + first.body
        + first.wits
        + (b"\xf5" if first.is_valid else b"\xf4")
        + (b"\xf6" if first.aux_data is None else first.aux_data)
    )
    tx = decode_full(
        Version(int(case.version.removeprefix("pv"))), "Tx", decode_alonzo_era_tx, raw
    )
    pp = replace(
        AlonzoPParams.empty(),
        app_tx_fee_per_byte=CoinPerByte(CompactCoin(44)),
        app_tx_fee_fixed=CompactCoin(155_381),
        app_prices=Prices(
            NonNegativeInterval.bound_rational(Fraction(577, 10_000)),
            NonNegativeInterval.bound_rational(Fraction(721, 10_000_000)),
        ),
    )
    fee = alonzo_min_fee_tx(pp, tx.size(), get_total_ex_units(tx.wits)).un_coin
    if fee != ALONZO_4228_MIN_FEE:
        raise AssertionError(
            f"{case.path}: alonzoMinFeeTx of the first tx is {fee}, Haskell's 1006053"
        )
    return blk


# The Alonzo test-suite blocks (m7.1.15a): ``cborAnnGoldenSpec`` of ``pleBlock
# ledgerExamplesAlonzo`` at eraProtVerLow (Alonzo/Golden.hs:181-188), and the mainnet
# block of node issue 4228 (hex text, read as bytes by the loader) decoded at eraProtVerHigh
# (:230-262) with its first transaction's minimum fee checked (:257-268, M7.4.5).
register_codec(
    Adapter(
        kinds=frozenset({"alonzo-suite/block"}),
        dec=lambda case: _ledger_block(case, case.data),
        enc=_enc_ledger_block,
    )
)
register_codec(
    Adapter(
        kinds=frozenset({"alonzo-suite/min-fee-block"}),
        dec=_min_fee_block,
        enc=_enc_ledger_block,
    )
)
