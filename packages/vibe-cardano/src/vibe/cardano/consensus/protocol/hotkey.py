"""The KES hot key: contract for ``Ouroboros.Consensus.Protocol.Ledger.HotKey``.

Contract module (M7 rework plan §2.2, S3a row; plan module 3.0a; plan §2.3 #4:
``HotKey`` has this one owner). The ``HotKey`` record evolves the KES signing
key to the wall-clock KES period, poisons (erases) it once it cannot evolve any
further, and signs header bodies. Expiry is not fatal: ``evolve`` returns
``UpdateFailed KESCouldNotEvolve`` and the node keeps running without forging.

Haskell source (ouroboros-consensus 5.5.0.0, cardano-node 11.2.4), ``HK`` =
vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Ledger/HotKey.hs.

Python representation: the record's ``m`` actions are synchronous methods (the
implementation guards its state with a lock, as Haskell's ``StrictMVar``).
KES periods (``Absolute.KESPeriod``, a ``Word``) and evolutions
(``KESEvolution`` = ``Relative.Period``) are ``int``.

Not mirrored, with the reason: ``mkDynamicHotKey`` with a ``KeyProducer``
(HK:270-288): the producer is the KES agent, which is NEW (plan §7.2).
``mk_empty_hot_key`` keeps its Haskell meaning (``mkDynamicHotKey n Nothing``).

Forward references (contracts not on this PR's base; named in annotations only,
never imported until the branch is rebased onto them): ``OCert`` (m7.1.0 ``protocol.praos.header``);
``KesSecretKey`` (m7.1.0 ``crypto.kes``: ``SignKeyKES``); ``UpdateInfo`` (m7.8.0b ``forge.api``:
``Updated`` / ``UpdateFailed``).

Filled in by plan module 3.10 (``m7.3.10-hotkey``).
"""

# ruff: noqa: F821

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

__haskell_api__ = "Ouroboros.Consensus.Protocol.Ledger.HotKey"

_OWNER = "m7.3.10-hotkey"

__all__ = [
    "AfterKESEnd",
    "BeforeKESStart",
    "HotKey",
    "InKESRange",
    "KESCouldNotEvolve",
    "KESEvolutionError",
    "KESEvolutionInfo",
    "KESInfo",
    "KESKeyAlreadyPoisoned",
    "KESStatus",
    "get_ocert",
    "kes_absolute_period",
    "kes_status",
    "mk_empty_hot_key",
    "mk_hot_key",
    "mk_hot_key_at_evolution",
    "sign",
]


# ---------------------------------------------------------------------------
# KES info and status
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KESInfo:
    """Where a KES key is in its life.

    Invariant: ``kes_start_period + kes_evolution`` is in
    ``[kes_start_period, kes_end_period)``.

    Haskell: ``data KESInfo`` (HK:61-72).

    Attributes:
        kes_start_period: ``kesStartPeriod``: the opcert's start KES period.
        kes_end_period: ``kesEndPeriod``: ``kesStartPeriod + maxKESEvolutions`` (exclusive).
        kes_evolution: ``kesEvolution``: the current relative period.
    """

    kes_start_period: int
    kes_end_period: int
    kes_evolution: int


def kes_absolute_period(info: KESInfo) -> int:
    """``kesStartPeriod + kesEvolution``.

    Haskell: ``kesAbsolutePeriod`` (HK:75-79).
    """
    raise NotImplementedError(_OWNER)


@dataclass(frozen=True, slots=True)
class BeforeKESStart:
    """The given period is before the key's start period.

    Haskell: constructor ``BeforeKESStart`` of ``KESStatus`` (HK:86-91).
    """

    given_period: int
    start_period: int


@dataclass(frozen=True, slots=True)
class InKESRange:
    """The given period is in range; ``evolution`` is its relative period.

    Haskell: constructor ``InKESRange`` of ``KESStatus`` (HK:92-96).
    """

    evolution: int


@dataclass(frozen=True, slots=True)
class AfterKESEnd:
    """The given period is at or after the key's (exclusive) end period.

    Haskell: constructor ``AfterKESEnd`` of ``KESStatus`` (HK:97-102).
    """

    given_period: int
    end_period: int


type KESStatus = BeforeKESStart | InKESRange | AfterKESEnd
"""Haskell: ``data KESStatus`` (HK:85-102)."""


def kes_status(info: KESInfo, period: int) -> KESStatus:
    """Classify an absolute KES period against ``[kes_start_period, kes_end_period)``.

    Haskell: ``kesStatus`` (HK:109-118).
    """
    raise NotImplementedError(_OWNER)


# ---------------------------------------------------------------------------
# Evolution errors
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KESCouldNotEvolve:
    """The key could not be evolved to ``target_period`` (past its end); it is now poisoned.

    Haskell: constructor ``KESCouldNotEvolve`` of ``KESEvolutionError`` (HK:127-131).
    """

    info: KESInfo
    target_period: int


@dataclass(frozen=True, slots=True)
class KESKeyAlreadyPoisoned:
    """The key was already poisoned.

    Haskell: constructor ``KESKeyAlreadyPoisoned`` of ``KESEvolutionError`` (HK:132-137).
    """

    info: KESInfo
    target_period: int


type KESEvolutionError = KESCouldNotEvolve | KESKeyAlreadyPoisoned
"""Haskell: ``data KESEvolutionError`` (HK:125-138)."""

type KESEvolutionInfo = UpdateInfo
"""``UpdateInfo KESInfo KESEvolutionError``: ``Updated KESInfo`` or
``UpdateFailed KESEvolutionError``.

Haskell: ``type KESEvolutionInfo`` (HK:141).
"""


# ---------------------------------------------------------------------------
# The HotKey record
# ---------------------------------------------------------------------------


class HotKey(Protocol):
    """The API of a KES hot key.

    Haskell: ``data HotKey c m`` (HK:144-173), field by field.
    """

    def evolve(self, target_period: int) -> KESEvolutionInfo:
        """Evolve the key to the absolute KES period; poison it when it cannot evolve.

        Before the start period or at/below the current evolution: unchanged,
        ``Updated``. After the end: poisoned, ``UpdateFailed KESCouldNotEvolve``.
        Already poisoned: ``UpdateFailed KESKeyAlreadyPoisoned``.

        Haskell: field ``evolve`` (HK:145-148), implemented by ``evolveKey`` (HK:385-440).
        """
        ...

    def get_info(self) -> KESInfo:
        """Haskell: field ``getInfo`` (HK:149-150)."""
        ...

    def get_ocert_maybe(self) -> OCert | None:
        """The opcert of the current key, ``None`` when poisoned.

        Haskell: field ``getOCertMaybe`` (HK:151-152).
        """
        ...

    def is_poisoned(self) -> bool:
        """Whether no valid signing key exists (none set, forgotten, or evolved past the end).

        Haskell: field ``isPoisoned`` (HK:153-159).
        """
        ...

    def sign_(self, to_sign: bytes) -> bytes:
        """KES-sign ``to_sign`` at the current evolution. Precondition: not poisoned.

        Haskell: field ``sign_`` (HK:160-169).
        """
        ...

    def finalize(self) -> None:
        """Release the key and any resources; call exactly once.

        Haskell: field ``finalize`` (HK:170-172).
        """
        ...


def get_ocert(hot_key: HotKey) -> OCert:
    """The current opcert; reading it from a poisoned key is a programming error.

    Haskell: ``getOCert`` (HK:177-182).
    """
    raise NotImplementedError(_OWNER)


def sign(hot_key: HotKey, to_sign: bytes) -> bytes:
    """Haskell: ``sign = sign_`` (HK:184-189)."""
    raise NotImplementedError(_OWNER)


def mk_hot_key(
    ocert: OCert, sign_key: KesSecretKey, start_period: int, max_kes_evolutions: int
) -> HotKey:
    """A hot key holding a fresh (evolution 0) KES signing key.

    Haskell: ``mkHotKey = mkHotKeyAtEvolution 0`` (HK:215-225).
    """
    raise NotImplementedError(_OWNER)


def mk_hot_key_at_evolution(
    evolution: int,
    ocert: OCert,
    sign_key: KesSecretKey,
    start_period: int,
    max_kes_evolutions: int,
) -> HotKey:
    """A hot key whose signing key is already at ``evolution``.

    Haskell: ``mkHotKeyAtEvolution`` (HK:229-243); ``mkKESState`` (HK:257-268).
    """
    raise NotImplementedError(_OWNER)


def mk_empty_hot_key(max_kes_evolutions: int) -> HotKey:
    """A poisoned hot key (no signing key yet).

    Haskell: ``mkEmptyHotKey`` (HK:248-255).
    """
    raise NotImplementedError(_OWNER)
