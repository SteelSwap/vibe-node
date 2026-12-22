"""The Cardano era index: ``CardanoEras`` positions and the on-disk/wire block tags.

There is exactly one era numbering in vibe (rework plan §2.3, conflict 1):
:class:`CardanoEra` is the position of an era in Haskell's ``CardanoEras`` type
list, which is the index the hard fork combinator uses everywhere an ``NS`` or
a ``Telescope`` is encoded (telescope length − 1, ``EraIndex`` in queries,
``MismatchEraInfo``, the ``GenTx``/``Header`` envelopes). Block *tags* on disk
and on the wire are a different numbering (Byron has two tags, EBB and main),
so they are only reached through :func:`era_of_block_tag` and
:func:`block_tag_of_era`.

Haskell:

* ``Ouroboros.Consensus.Cardano.Block.CardanoEras``
  (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/
  Ouroboros/Consensus/Cardano/Block.hs:245-257): Byron, Shelley, Allegra, Mary,
  Alonzo, Babbage, Conway, Dijkstra.
* ``encodeDiskHfcBlock``/``decodeDiskHfcBlock`` for ``CardanoBlock``
  (.../Ouroboros/Consensus/Cardano/Node.hs:159-205): tag 0 = Byron EBB, 1 = Byron
  main block, 2 = Shelley … 7 = Conway, 8 = Dijkstra; any other tag is
  ``DecoderErrorUnknownTag "CardanoBlock"``.

Dijkstra (NS index 7, block tag 8) is protocol version 12 and belongs to the
upgrade track (rework plan §7.1, decision D1). In the repair it is not a
:class:`CardanoEra` member: meeting it raises :class:`UnsupportedEra`, which
is the "fail loudly on a real Dijkstra transition" rule of plan §2.4.

Contract module (rework plan §2.2, S3b row): imports only the standard library.
Implementation: plan module 3.2 (m7.3.2-cardano-era-index) wires these into
the decoders and deletes the other numberings.
"""

from __future__ import annotations

from enum import IntEnum

__haskell_api__ = "Ouroboros.Consensus.Cardano.Block"

__all__ = [
    "BLOCK_TAG_BYRON_EBB",
    "BLOCK_TAG_BYRON_MAIN",
    "DIJKSTRA_BLOCK_TAG",
    "DIJKSTRA_ERA_INDEX",
    "CardanoEra",
    "UnknownBlockTag",
    "UnsupportedEra",
    "block_tag_of_era",
    "era_of_block_tag",
    "era_of_index",
]


class CardanoEra(IntEnum):
    """Position of an era in Haskell's ``CardanoEras`` (the HFC ``EraIndex``).

    The value is the ``NS``/``Telescope`` index: a Conway ledger state's
    telescope has ``CONWAY + 1 = 7`` entries, as in the
    ``ExtLedgerState_Conway`` golden.

    Haskell: ``Ouroboros.Consensus.Cardano.Block.CardanoEras``
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/
    Ouroboros/Consensus/Cardano/Block.hs:245-257). The member names are Haskell's
    ``singleEraName`` values in upper case.
    """

    BYRON = 0
    SHELLEY = 1
    ALLEGRA = 2
    MARY = 3
    ALONZO = 4
    BABBAGE = 5
    CONWAY = 6


DIJKSTRA_ERA_INDEX = 7
"""``CardanoEras`` position of Dijkstra (protocol version 12; upgrade track)."""

BLOCK_TAG_BYRON_EBB = 0
"""Disk/wire tag of a Byron epoch boundary block (``Node.hs:194``)."""

BLOCK_TAG_BYRON_MAIN = 1
"""Disk/wire tag of a Byron main ("regular") block (``Node.hs:195``)."""

DIJKSTRA_BLOCK_TAG = 8
"""Disk/wire tag of a Dijkstra block (``Node.hs:180,204``)."""


class UnsupportedEra(Exception):
    """An era Haskell 11.2.4 knows but the repair target does not (Dijkstra).

    Raised wherever a Dijkstra era index (7) or block tag (8) is met. This is
    not a validity verdict: the block or state is well formed for Haskell, and
    vibe stops instead of guessing (rework plan §2.4, D1).
    """

    def __init__(self, era_name: str) -> None:
        super().__init__(f"unsupported era: {era_name} (upgrade track, rework plan §7.1)")
        self.era_name = era_name


class UnknownBlockTag(ValueError):
    """A block tag outside ``0..8``.

    Haskell: ``cborError $ DecoderErrorUnknownTag "CardanoBlock" t``
    (.../Ouroboros/Consensus/Cardano/Node.hs:205). The decoder raises it as a
    decode error, exactly where Haskell's decoder fails.
    """

    def __init__(self, tag: int) -> None:
        super().__init__(f"DecoderErrorUnknownTag CardanoBlock {tag}")
        self.tag = tag


def era_of_index(index: int) -> CardanoEra:
    """The era at ``CardanoEras`` position ``index`` (an ``NS``/telescope index).

    Index 7 raises :class:`UnsupportedEra` ("Dijkstra"); anything else outside
    ``0..6`` raises ``ValueError`` (Haskell: ``decodeAnnNS: invalid index``,
    vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
    Ouroboros/Consensus/HardFork/Combinator/Serialisation/Common.hs:426).
    """
    if index == DIJKSTRA_ERA_INDEX:
        raise UnsupportedEra("Dijkstra")
    try:
        return CardanoEra(index)
    except ValueError:
        raise ValueError(f"invalid CardanoEras index: {index}") from None


def era_of_block_tag(tag: int) -> tuple[CardanoEra, bool]:
    """Map a disk/wire block tag to ``(era, is_ebb)``.

    0 → ``(BYRON, True)``, 1 → ``(BYRON, False)``, 2..7 → Shelley..Conway,
    8 → :class:`UnsupportedEra` ("Dijkstra"), anything else →
    :class:`UnknownBlockTag`.

    Haskell: ``decodeDiskHfcBlock`` for ``CardanoBlock``
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/
    Ouroboros/Consensus/Cardano/Node.hs:181-205).
    """
    if tag == BLOCK_TAG_BYRON_EBB:
        return CardanoEra.BYRON, True
    if tag == BLOCK_TAG_BYRON_MAIN:
        return CardanoEra.BYRON, False
    if tag == DIJKSTRA_BLOCK_TAG:
        raise UnsupportedEra("Dijkstra")
    if 2 <= tag <= 7:
        return CardanoEra(tag - 1), False
    raise UnknownBlockTag(tag)


def block_tag_of_era(era: CardanoEra, is_ebb: bool = False) -> int:
    """Map ``(era, is_ebb)`` to the disk/wire block tag.

    Only Byron has boundary blocks; ``is_ebb`` for any other era raises
    ``ValueError``.

    Haskell: ``encodeDiskHfcBlock`` for ``CardanoBlock`` (``prependTag 2`` …
    ``prependTag 7``; Byron's own encoding carries tag 0 or 1)
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/
    Ouroboros/Consensus/Cardano/Node.hs:159-180).
    """
    era = CardanoEra(era)
    if era is CardanoEra.BYRON:
        return BLOCK_TAG_BYRON_EBB if is_ebb else BLOCK_TAG_BYRON_MAIN
    if is_ebb:
        raise ValueError(f"only Byron has epoch boundary blocks, not {era.name}")
    return int(era) + 1
