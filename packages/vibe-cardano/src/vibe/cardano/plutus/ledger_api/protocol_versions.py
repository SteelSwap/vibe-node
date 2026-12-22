"""Names for the major protocol versions that Plutus cares about.

Port of ``PlutusLedgerApi.Common.ProtocolVersions`` (plutus-ledger-api 1.71.0.0,
``vendor/plutus/plutus-ledger-api/src/PlutusLedgerApi/Common/ProtocolVersions.hs``,
written ``ProtocolVersions.hs`` below).

Haskell's ``newtype MajorProtocolVersion = MajorProtocolVersion Int`` derives
``Eq``/``Ord``/``Enum`` from ``Int`` (ProtocolVersions.hs:42-44), so a plain
Python ``int`` carries it here: it is the ledger's ``pvMajor``, which is also
what the 5.0 contracts take as ``pv_major``.
"""

from __future__ import annotations

from typing import NewType

__all__ = [
    "INT_MAX_BOUND",
    "KNOWN_PVS",
    "MajorProtocolVersion",
    "allegra_pv",
    "alonzo_pv",
    "chang_pv",
    "dijkstra_pv",
    "future_pv",
    "mary_pv",
    "newest_pv",
    "plomin_pv",
    "shelley_pv",
    "valentine_pv",
    "van_rossem_pv",
    "vasil_pv",
]

MajorProtocolVersion = NewType("MajorProtocolVersion", int)
"""``newtype MajorProtocolVersion = MajorProtocolVersion {getMajorProtocolVersion :: Int}``
(ProtocolVersions.hs:42-44)."""

INT_MAX_BOUND = 2**63 - 1
"""``maxBound :: Int`` on the 64-bit platforms cardano-node ships for."""

shelley_pv = MajorProtocolVersion(2)
"""``shelleyPV``: the Shelley era (ProtocolVersions.hs:50-51)."""

allegra_pv = MajorProtocolVersion(3)
"""``allegraPV``: the Allegra era (ProtocolVersions.hs:54-55)."""

mary_pv = MajorProtocolVersion(4)
"""``maryPV``: the Mary era (ProtocolVersions.hs:58-59)."""

alonzo_pv = MajorProtocolVersion(5)
"""``alonzoPV``: the Alonzo era and PlutusV1 (ProtocolVersions.hs:62-63)."""

vasil_pv = MajorProtocolVersion(7)
"""``vasilPV``: the Babbage era and PlutusV2 (ProtocolVersions.hs:68-69). PV 6 has no name."""

valentine_pv = MajorProtocolVersion(8)
"""``valentinePV``: intra-era HF enabling the SECP256k1 builtins (ProtocolVersions.hs:73-74)."""

chang_pv = MajorProtocolVersion(9)
"""``changPV``: the Conway era and PlutusV3 (ProtocolVersions.hs:77-78)."""

plomin_pv = MajorProtocolVersion(10)
"""``plominPV``: intra-era HF with new builtins in PlutusV2 and V3 (ProtocolVersions.hs:82-83)."""

van_rossem_pv = MajorProtocolVersion(11)
"""``vanRossemPV``: intra-era HF (ProtocolVersions.hs:86-87)."""

dijkstra_pv = MajorProtocolVersion(12)
"""``dijkstraPV``: the Dijkstra era and PlutusV4 (ProtocolVersions.hs:90-91). Upgrade track only."""

KNOWN_PVS: tuple[MajorProtocolVersion, ...] = (
    shelley_pv,
    allegra_pv,
    mary_pv,
    alonzo_pv,
    vasil_pv,
    valentine_pv,
    chang_pv,
    plomin_pv,
    van_rossem_pv,
    dijkstra_pv,
)
"""``knownPVs`` (ProtocolVersions.hs:96-108): released versions with differences attached."""

newest_pv = dijkstra_pv
"""``newestPV = dijkstraPV`` (ProtocolVersions.hs:114-115); the test suites enumerate up to it."""

future_pv = MajorProtocolVersion(INT_MAX_BOUND)
"""``futurePV = MajorProtocolVersion maxBound`` (ProtocolVersions.hs:124-125).

Features keyed at ``futurePV`` (batch 7) are implemented in plutus 1.71 but
never available on any real chain.
"""
