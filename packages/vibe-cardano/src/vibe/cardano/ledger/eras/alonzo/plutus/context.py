"""The era-generic frame of the Plutus translation: ``Cardano.Ledger.Alonzo.Plutus.Context``.

Ports the parts of cardano-ledger-alonzo at the cardano-node 11.2.4 pins
(cardano-ledger 8af7a3a9),
``vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Plutus/Context.hs``
(``Context.hs`` below), that the PlutusV1/V2 translation needs (module 5.9a):

* the language-indexed type families ``PlutusTxInfo``, ``PlutusScriptPurpose`` and
  ``PlutusScriptContext`` (Context.hs:282-311) as :func:`plutus_tx_info_type` and
  :func:`plutus_script_context_type`, for V1 and V2 (module 5.9a) and V3 (module
  5.9b); V4 is Dijkstra's (upgrade track);
* ``Either (ContextError era)``: a translation step that fails raises
  :class:`ContextFailure` carrying the era's ``ContextError`` value; the public
  entry points catch it and return the error value, as Haskell returns ``Left``;
* :class:`PlutusEra`: what a class instance fixes per era in Haskell, here passed
  as a value: the era name (the version its ledger types decode at) and the two
  ``Inject`` instances that turn an Alonzo or a Babbage context error into the
  era's own ``ContextError`` (``Inject (AlonzoContextError era) (ContextError
  era)``, ``Inject (BabbageContextError era) (ContextError era)``).

``LedgerTxInfo`` (Context.hs:116-128) is the contract's,
:class:`vibe.cardano.ledger.eras.conway.tx_info.LedgerTxInfo`.

The ``PlutusPurpose`` values (``AlonzoPlutusPurpose``, Alonzo/Scripts.hs, and
``ConwayPlutusPurpose``, Conway/Scripts.hs:202-209) are kept here as one shape for
every era: :class:`PlutusPurpose`, a tag (the constructor, in Conway's constructor
and CBOR order: spending 0, minting 1, certifying 2, rewarding 3, voting 4,
proposing 5; Alonzo and Babbage have the first four with the same tags) with the
``AsIx`` index and, once resolved by ``redeemerPointerInverse``, the ``AsItem``
item. The derived ``Ord`` of ``PlutusPurpose AsIx`` is (tag, index).

Not here: the ``EraPlutusContext`` instances of Alonzo and Babbage
(``mkSupportedLanguage``, ``mkTxInfoResult``, ``lookupTxInfoResult``,
``mkSupportedPlutusRunnable``), which are module 5.11 (DEFER-LOW), and
``SupportedPlutusRunnable``/``ltiScriptsUsed`` handling, which is 5.10's.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum

from vibe.cardano.core_types import ledger_api_v1, ledger_api_v2, ledger_api_v3

__all__ = [
    "ContextFailure",
    "PlutusEra",
    "PlutusPurpose",
    "PurposeTag",
    "plutus_script_context_type",
    "plutus_tx_info_type",
]


class PurposeTag(IntEnum):
    """The constructors of ``ConwayPlutusPurpose`` (Conway/Scripts.hs:202-209), in order.

    ``AlonzoPlutusPurpose`` (Alonzo/Scripts.hs) has the first four, with the same
    CBOR tags (``Spend`` 0, ``Mint`` 1, ``Cert`` 2, ``Reward`` 3).
    """

    SPENDING = 0
    MINTING = 1
    CERTIFYING = 2
    REWARDING = 3
    VOTING = 4
    PROPOSING = 5


@dataclass(frozen=True, slots=True)
class PlutusPurpose:
    """A ``PlutusPurpose f era`` for ``f`` = ``AsIx``, ``AsItem`` or ``AsIxItem``.

    Attributes:
        tag: the constructor (:class:`PurposeTag`).
        index: the ``AsIx`` ``Word32`` index, or ``None`` for ``AsItem``.
        item: the ``AsItem`` item (a ``TxIn``, a policy id, a certificate, an
            account address, a voter or a proposal), or ``None`` for ``AsIx``.
    """

    tag: PurposeTag
    index: int | None = None
    item: object = None

    def to_as_item(self) -> PlutusPurpose:
        """``hoistPlutusPurpose toAsItem``: keep the item, drop the index."""
        return PlutusPurpose(self.tag, None, self.item)

    def to_as_ix(self) -> PlutusPurpose:
        """``hoistPlutusPurpose toAsIx``: keep the index, drop the item."""
        return PlutusPurpose(self.tag, self.index, None)


class ContextFailure(Exception):
    """A ``Left (ContextError era)`` on its way out of a translation.

    Attributes:
        error: the era's ``ContextError`` value.
    """

    def __init__(self, error: object) -> None:
        super().__init__(repr(error))
        self.error = error


@dataclass(frozen=True, slots=True)
class PlutusEra:
    """The per-era instances the shared Alonzo/Babbage helpers are polymorphic over.

    Attributes:
        name: the era (``"Babbage"``, ``"Conway"``), as in
            :data:`vibe.cardano.binary.decoding.ERA_PROT_VER_LOW`: the version the
            era's ledger types are decoded at.
        inject_alonzo: ``inject :: AlonzoContextError era -> ContextError era``.
        inject_babbage: ``inject :: BabbageContextError era -> ContextError era``.
    """

    name: str
    inject_alonzo: Callable[[object], object]
    inject_babbage: Callable[[object], object]

    def fail_alonzo(self, err: object) -> ContextFailure:
        """``Left $ inject err`` for an Alonzo context error."""
        return ContextFailure(self.inject_alonzo(err))

    def fail_babbage(self, err: object) -> ContextFailure:
        """``Left $ inject err`` for a Babbage context error."""
        return ContextFailure(self.inject_babbage(err))


def plutus_tx_info_type(lang: int) -> type:
    """``type family PlutusTxInfo l`` (Context.hs:294-298) for PlutusV1 (0), V2 (1) and V3 (2)."""
    if lang == 0:
        return ledger_api_v1.TxInfo
    if lang == 1:
        return ledger_api_v2.TxInfo
    if lang == 2:
        return ledger_api_v3.TxInfo
    raise NotImplementedError("PlutusV4 TxInfo: Dijkstra, upgrade track (VNODE-598)")


def plutus_script_context_type(lang: int) -> type:
    """``type family PlutusScriptContext l`` (cardano-ledger-core Plutus/Language.hs) for V1-V3."""
    if lang == 0:
        return ledger_api_v1.ScriptContext
    if lang == 1:
        return ledger_api_v2.ScriptContext
    if lang == 2:
        return ledger_api_v3.ScriptContext
    raise NotImplementedError("PlutusV4 ScriptContext: Dijkstra, upgrade track (VNODE-598)")
