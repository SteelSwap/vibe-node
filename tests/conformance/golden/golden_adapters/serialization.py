"""Serialization system (S1) adapters: the Cardano envelopes, GenTx/GenTxId and ledger txs.

All of these wire the contract entry points of m7.1.0, which are stubs until
their modules land (their ``NotImplementedError`` names the module):

* ``cardano/{disk,n2n,n2c}/Block``: ``vibe.cardano.serialization.cardano_block``
  ``decode_*_block``/``encode_*_block`` (``encodeDiskHfcBlock``,
  Cardano/Node.hs:159-207; N2N/N2C ``wrapCBORinCBOR``);
* ``cardano/n2n/Header``: ``decode_n2n_header``/``encode_n2n_header``
  (``dispatchEncoder``/``dispatchDecoder``, SerialiseNodeToNode.hs);
* ``cardano/{n2n,n2c}/GenTx`` and ``GenTxId``: ``vibe.cardano.serialization.gentx``
  (Shelley/Ledger/Mempool.hs:241-290); a GenTx's hash is its ``tx_id``, taken
  from the original body bytes (``txIdTx``), and must equal ``GenTxId_*``;
* ``ledger/tx``: ``decode_conway_tx`` (Conway only; ``cborAnnGoldenSpec`` at
  ``eraProtVerLow`` = 9), hashed by ``ConwayTx.tx_id``.

"Decode" means the full strict decode, payload included: an envelope that
passes the era's payload through as opaque bytes would make the re-encoding
check trivial.
"""

from __future__ import annotations

from golden_adapters._base import Adapter
from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx
from vibe.cardano.serialization import cardano_block as cb
from vibe.cardano.serialization import gentx as gt
from vibe.tools.oracle.types import GoldenCase, register_codec

_BLOCK = {
    "cardano/disk/Block": (cb.decode_disk_block, cb.encode_disk_block),
    "cardano/n2n/Block": (cb.decode_n2n_block, cb.encode_n2n_block),
    "cardano/n2c/Block": (cb.decode_n2c_block, cb.encode_n2c_block),
}


def _full(label: str, dec, case: GoldenCase) -> object:  # type: ignore[no-untyped-def]
    # The outer envelope is version-independent; payload decoders pick the
    # era's eraProtVerLow themselves.
    return decode_full(0, label, dec, case.data)


for _kind, (_dec, _enc) in _BLOCK.items():
    register_codec(
        Adapter(
            kinds=frozenset({_kind}),
            dec=lambda case, _d=_dec: _full("CardanoBlock", _d, case),
            enc=lambda value, _case, _e=_enc: _e(value),
        )
    )

register_codec(
    Adapter(
        kinds=frozenset({"cardano/n2n/Header"}),
        dec=lambda case: _full("Header", cb.decode_n2n_header, case),
        enc=lambda value, _case: cb.encode_n2n_header(*value),  # type: ignore[misc]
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


def _dec_tx(case: GoldenCase) -> object:
    if case.era != "conway":
        raise NotImplementedError(f"no vibe tx decoder for the {case.era} era")
    return decode_full(9, "Tx", decode_conway_tx, case.data)


def _enc_tx(_value: object, _case: GoldenCase) -> bytes:
    # ToCBOR of an annotated tx writes its memoized original bytes; the
    # m7.1.11 ConwayTx contract has no field or encoder for them yet.
    raise NotImplementedError("ConwayTx has no encoder or original bytes (m7.1.11 conway-tx)")


register_codec(
    Adapter(
        kinds=frozenset({"ledger/tx"}),
        dec=_dec_tx,
        enc=_enc_tx,
        hsh=lambda value: bytes(value.tx_id()),  # type: ignore[attr-defined]
    )
)
