"""Codec adapters for the golden corpus (m7.0.4), one module per owning system.

Each module wraps codecs that already exist in vibe (or the contract entry
points that will hold them) as :class:`vibe.tools.oracle.types.CodecAdapter`
and registers them with :func:`~vibe.tools.oracle.types.register_codec`.
Importing this package registers all of them; ``conftest.py`` does it once
per pytest process.

Ownership: a system edits only its own module (and its own divergence file).
When a system lands a codec for a kind, it adds or fixes the adapter here,
and the strict xfails of the cases it fixes turn into XPASS failures until
the PR deletes their registry entries.

An adapter whose entry point is still a contract stub raises the stub's
``NotImplementedError`` (which names the module that implements it); a kind
with no adapter fails with "no vibe codec registered". Either way the case is
a registered divergence, never a skip.
"""

from golden_adapters import (
    consensus,
    genesis,
    ledger_state,
    ledger_tx,
    network,
    plutus,
    serialization,
)

__all__ = [
    "consensus",
    "genesis",
    "ledger_state",
    "ledger_tx",
    "network",
    "plutus",
    "serialization",
]
