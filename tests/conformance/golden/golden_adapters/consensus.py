"""Consensus system (S3a/S3b) adapters: ExtLedgerState and AnnTip contract entry points.

* ``cardano/disk/ExtLedgerState``: ``decode_disk_ext_ledger_state`` /
  ``encode_disk_ext_ledger_state`` (``vibe.cardano.consensus.ledger.extended``;
  Haskell ``encodeDiskExtLedgerState``/``decodeDiskExtLedgerState``,
  Ledger/Extended.hs:440-453, 507-520), stubs until m7.3.14.
* ``shelley/disk/AnnTip``: ``encode_ann_tip``/``decode_ann_tip``
  (``defaultEncodeAnnTip``/``defaultDecodeAnnTip``, HeaderValidation.hs:672-693),
  stubs until m7.3.8.

The HFC telescope (``LedgerState_*``, ``ChainDepState_*``) and the
NS-wrapped Cardano ``AnnTip_*`` have no single entry point in the contracts
yet, so they have no adapter.
"""

from __future__ import annotations

from golden_adapters._base import Adapter
from vibe.cardano.consensus.header_validation import decode_ann_tip, encode_ann_tip
from vibe.cardano.consensus.ledger.extended import (
    decode_disk_ext_ledger_state,
    encode_disk_ext_ledger_state,
)
from vibe.tools.oracle.types import register_codec

register_codec(
    Adapter(
        kinds=frozenset({"cardano/disk/ExtLedgerState"}),
        dec=lambda case: decode_disk_ext_ledger_state(None, case.data),
        enc=lambda value, _case: encode_disk_ext_ledger_state(None, value),  # type: ignore[arg-type]
    )
)
register_codec(
    Adapter(
        kinds=frozenset({"shelley/disk/AnnTip"}),
        dec=lambda case: decode_ann_tip(case.data),
        enc=lambda value, _case: encode_ann_tip(value),  # type: ignore[arg-type]
    )
)
