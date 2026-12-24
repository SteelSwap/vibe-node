"""Consensus system (S3a/S3b) adapters: ExtLedgerState and AnnTip contract entry points.

* ``cardano/disk/ExtLedgerState``: ``decode_disk_ext_ledger_state`` /
  ``encode_disk_ext_ledger_state`` (``vibe.cardano.consensus.ledger.extended``;
  Haskell ``encodeDiskExtLedgerState``/``decodeDiskExtLedgerState``,
  Ledger/Extended.hs:440-453, 507-520), stubs until m7.3.14.
* ``shelley/disk/AnnTip``: ``encode_ann_tip``/``decode_ann_tip``
  (``defaultEncodeAnnTip``/``defaultDecodeAnnTip``, HeaderValidation.hs:672-693;
  m7.3.8a).
* ``cardano/disk/AnnTip``: the NS-wrapped hard fork ``AnnTip``
  (``serialise_disk.encode_disk_ann_tip``/``decode_disk_ann_tip``; Haskell
  SerialiseDisk.hs:100-120, ``distribAnnTip``/``undistribAnnTip``; m7.3.8a).
  Byron's ``TipInfoIsEBB`` tip raises ``ByronBlockNotSupported`` (DEFER-LOW,
  byron-deferred.toml) and Dijkstra ``UnsupportedEra``.

* ``cardano/disk/LedgerState`` and ``cardano/disk/ChainDepState``: the HFC
  telescopes (``vibe.cardano.consensus.hardfork.combinator.serialise_disk``,
  m7.3.12; Haskell SerialiseDisk.hs:111-160 with ``encodeTelescope``).
  vibe keeps a current Byron ledger state and a current Byron (PBFT) or
  Shelley..Alonzo (TPraos) ``ChainDepState`` as one undecoded term (DEFER-LOW,
  m7.4.27 and m7.3.18), so the adapter refuses those cases rather than pass a
  byte copy as a codec (byron-deferred.toml keeps them).
* ``shelley/disk/LedgerState``: the Shelley-era ``ShelleyLedgerState`` codec
  (``vibe.cardano.consensus.shelley.ledger``, m7.3.12; Shelley/Ledger/Ledger.hs:836-868).
"""

from __future__ import annotations

from typing import Any

from golden_adapters._base import Adapter
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.header_validation import decode_ann_tip, encode_ann_tip
from vibe.cardano.consensus.ledger.extended import (
    decode_disk_ext_ledger_state,
    encode_disk_ext_ledger_state,
)
from vibe.cardano.consensus.protocol.praos import PraosState
from vibe.cardano.consensus.shelley.ledger import (
    decode_shelley_ledger_state,
    encode_shelley_ledger_state,
)
from vibe.cardano.ledger.core.state_codec import UndecodedTerm
from vibe.tools.oracle.types import register_codec


def _typed_current(st: Any) -> Any:
    """Refuse a telescope whose current state vibe holds undecoded (Byron, TPraos)."""
    cur = st.current.current_state
    if isinstance(cur, UndecodedTerm):
        raise NotImplementedError(f"current {st.era.name} state is undecoded ({cur.owner})")
    return st


def _decode_chain_dep(data: bytes) -> Any:
    st = _typed_current(sd.decode_disk_chain_dep_state(data))
    assert isinstance(st.current.current_state, PraosState)
    return st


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
register_codec(
    Adapter(
        kinds=frozenset({"cardano/disk/AnnTip"}),
        dec=lambda case: sd.decode_disk_ann_tip(case.data),
        enc=lambda value, _case: sd.encode_disk_ann_tip(value),  # type: ignore[arg-type]
    )
)
register_codec(
    Adapter(
        kinds=frozenset({"cardano/disk/LedgerState"}),
        dec=lambda case: _typed_current(sd.decode_disk_ledger_state(case.data)),
        enc=lambda value, _case: sd.encode_disk_ledger_state(value),  # type: ignore[arg-type]
    )
)
register_codec(
    Adapter(
        kinds=frozenset({"cardano/disk/ChainDepState"}),
        dec=lambda case: _decode_chain_dep(case.data),
        enc=lambda value, _case: sd.encode_disk_chain_dep_state(value),  # type: ignore[arg-type]
    )
)
register_codec(
    Adapter(
        kinds=frozenset({"shelley/disk/LedgerState"}),
        # ouroboros-consensus-cardano golden/shelley: ShelleyBlock (TPraos c) ShelleyEra.
        dec=lambda case: decode_shelley_ledger_state(CardanoEra.SHELLEY, case.data),
        enc=lambda value, _case: encode_shelley_ledger_state(CardanoEra.SHELLEY, value),  # type: ignore[arg-type]
    )
)
