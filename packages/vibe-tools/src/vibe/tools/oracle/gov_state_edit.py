"""The Conway gov state as bytes, for the vector tools that edit it (M7.4.3b).

The ``NewEpochState`` codec decodes the Conway ``GovState`` into a typed
``ConwayGovState`` at load (``decShareCBOR`` in place, Shelley
LedgerState/Types.hs:268-284). Some vector tools edit it by splicing the record's
CBOR fields (``curPParams``, ``futurePParams``, the proposals); they take the
record's bytes with :func:`gov_state_bytes` (``EncCBOR``, which writes back the
loaded bytes: the codec's snapshot round trip) and put the edited bytes back typed
with :func:`gov_state_from_bytes`, which refuses an edit that would not be written
back byte for byte. So the states these tools write, and the vectors frozen from
them, are the bytes the splices produced before the gov state was typed at load.
"""

from __future__ import annotations

from typing import Any

__all__ = ["gov_state_bytes", "gov_state_from_bytes", "with_gov_state"]


def gov_state_bytes(gov: Any) -> bytes:
    """``EncCBOR (ConwayGovState era)`` (Conway Governance.hs:358-368) of a typed gov state.

    Raises:
        TypeError: ``gov`` is not a ``ConwayGovState`` (a state loaded through the
            ``NewEpochState`` codec without a store always holds one).
    """
    from vibe.cardano.ledger.eras.conway.governance.state import (
        ConwayGovState,
        encode_conway_gov_state,
    )

    if not isinstance(gov, ConwayGovState):
        raise TypeError(f"expected a ConwayGovState, not {type(gov).__name__}")
    return encode_conway_gov_state(gov)


def gov_state_from_bytes(raw: bytes) -> Any:
    """``raw`` decoded as ``DecCBOR (ConwayGovState era)`` (Governance.hs:341-356) at
    Conway's version, the version the ``NewEpochState`` codec reads it at.

    Raises:
        ValueError: the record does not re-encode to ``raw`` (the edited state would
            not be written with the edit's bytes).
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.ledger.eras.conway.governance.state import (
        decode_conway_gov_state,
        encode_conway_gov_state,
    )
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import CONWAY

    gov = decode_full(CONWAY.version, "ConwayGovState", decode_conway_gov_state, raw)
    if encode_conway_gov_state(gov) != raw:
        raise ValueError("the edited ConwayGovState does not re-encode to its bytes")
    return gov


def with_gov_state(nes: Any, gov: Any) -> Any:
    """``nes`` with ``nesEs . esLState . lsUTxOState . utxosGovState`` set to ``gov``."""
    import dataclasses as dc

    es = nes.nes_es
    ls = es.es_l_state
    us = dc.replace(ls.ls_utxo_state, utxos_gov_state=gov)
    return dc.replace(nes, nes_es=dc.replace(es, es_l_state=dc.replace(ls, ls_utxo_state=us)))
