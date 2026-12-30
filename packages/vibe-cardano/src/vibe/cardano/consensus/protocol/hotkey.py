"""The KES hot key: ``Ouroboros.Consensus.Protocol.Ledger.HotKey``.

Plan module 3.10 (``m7.3.10-hotkey``; plan §2.3 #4: ``HotKey`` has this one
owner). The ``HotKey`` record evolves the KES signing key to the wall-clock KES
period, poisons (erases) it once it cannot evolve any further, and signs header
bodies. Expiry is not fatal: ``evolve`` returns ``UpdateFailed
KESCouldNotEvolve`` and the node keeps running without forging.

Haskell source (ouroboros-consensus 5.5.0.0, cardano-node 11.2.4), ``HK`` =
vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Ledger/HotKey.hs.

Python representation: the record's ``m`` actions are synchronous methods; the
state (``KESState``: the ``KESInfo`` and the key or the poison) sits behind a
``threading.Lock``, as Haskell's ``StrictMVar``. KES periods
(``Absolute.KESPeriod``, a ``Word``) and evolutions (``KESEvolution`` =
``Relative.Period``) are ``int``. A Haskell ``error`` (signing with or reading
the opcert of a poisoned key, ``updateKES`` failing) is a ``RuntimeError`` with
the same message.

Evolution goes through ``Cardano.Crypto.KES.updateKES``
(:func:`vibe.cardano.crypto.kes.kes_update`), signing through ``signedKES``
(:func:`vibe.cardano.crypto.kes.kes_sign`) at the current evolution.
``forgetSignKeyKES`` zeroes mlocked memory in Haskell; Python cannot zero an
immutable key, so forgetting drops the last reference (gap entry "Forging — KES
secret keys live in ordinary Python memory, with no kes-agent" in
docs/specs/gaps/block_production.md).

Verified against Haskell: tests/conformance/vectors/consensus/hotkey/hotkey.json
is what Haskell's own ``HotKey`` (through ``instantiatePraosCredentials``,
``mkHotKeyAtEvolution`` and ``mkEmptyHotKey``), ``praosCheckCanForge`` and
``forgePraosFields`` return on the cardano-cli KES fixtures, call by call
(infra/ledger-oracle/README.md, "HotKey vectors").

Not mirrored, with the reason: ``mkDynamicHotKey`` with a ``KeyProducer``
(HK:270-288): the producer is the KES agent, which is NEW (plan §7.2).
``mk_empty_hot_key`` keeps its Haskell meaning (``mkDynamicHotKey n Nothing``).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Protocol

from vibe.cardano.crypto.kes import kes_sign, kes_update
from vibe.cardano.forge.api import Updated, UpdateFailed

if TYPE_CHECKING:
    from vibe.cardano.crypto.kes import KesSecretKey
    from vibe.cardano.forge.api import UpdateInfo
    from vibe.cardano.protocol.praos.header import OCert

__haskell_api__ = "Ouroboros.Consensus.Protocol.Ledger.HotKey"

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
    return info.kes_start_period + info.kes_evolution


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

    The upper bound is exclusive (the spec's ``c0 <= kesPeriod s < c0 + MaxKESEvo``).

    Haskell: ``kesStatus`` (HK:109-118).
    """
    lo = info.kes_start_period
    hi = info.kes_end_period
    if period < lo:
        return BeforeKESStart(given_period=period, start_period=lo)
    if period >= hi:
        return AfterKESEnd(given_period=period, end_period=hi)
    return InKESRange(evolution=period - lo)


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

    Raises:
        RuntimeError: ``"trying to read OpCert for poisoned key"`` (Haskell's ``error``).
    """
    ocert = hot_key.get_ocert_maybe()
    if ocert is None:
        raise RuntimeError("trying to read OpCert for poisoned key")
    return ocert


def sign(hot_key: HotKey, to_sign: bytes) -> bytes:
    """Haskell: ``sign = sign_`` (HK:184-189)."""
    return hot_key.sign_(to_sign)


def mk_hot_key(
    ocert: OCert, sign_key: KesSecretKey, start_period: int, max_kes_evolutions: int
) -> HotKey:
    """A hot key holding a fresh (evolution 0) KES signing key.

    Haskell: ``mkHotKey = mkHotKeyAtEvolution 0`` (HK:215-225).
    """
    return mk_hot_key_at_evolution(0, ocert, sign_key, start_period, max_kes_evolutions)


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
    hot_key = _HotKey(max_kes_evolutions)
    hot_key._set(ocert, sign_key, evolution, start_period)
    return hot_key


def mk_empty_hot_key(max_kes_evolutions: int) -> HotKey:
    """A poisoned hot key (no signing key yet).

    Haskell: ``mkEmptyHotKey`` (HK:248-255).
    """
    return _HotKey(max_kes_evolutions)


# ---------------------------------------------------------------------------
# The implementation (mkHotKeyWith without a key producer)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _KESKey:
    """``KESKey ocert sk``; the poison (``KESKeyPoisoned``) is ``None`` (HK:193-202)."""

    ocert: OCert
    sign_key: KesSecretKey


@dataclass(frozen=True, slots=True)
class _KESState:
    """``data KESState c = KESState {kesStateInfo, kesStateKey}`` (HK:204-208)."""

    info: KESInfo
    key: _KESKey | None


# ``initKESState`` (HK:347-357): periods 0, poisoned.
_INIT_KES_STATE = _KESState(KESInfo(0, 0, 0), None)


def _forget_sign_key_kes(sign_key: KesSecretKey) -> None:
    """``forgetSignKeyKES``: Haskell zeroes the mlocked key; here the caller drops it."""
    del sign_key


def _poison_state(state: _KESState) -> _KESState:
    """Forget the key, if any, and poison the state.

    Haskell: ``poisonState`` (HK:359-370).
    """
    if state.key is None:
        return state
    _forget_sign_key_kes(state.key.sign_key)
    return replace(state, key=None)


class _HotKey:
    """The ``HotKey`` record that ``mkHotKeyWith`` builds with no key producer.

    Haskell: ``mkHotKeyWith`` (HK:292-357) with ``keyThreadMay = Nothing``, so its
    ``finalize`` field (HK:170) is ``pure ()``: a finalized static key still signs.
    """

    __slots__ = ("_lock", "_max_kes_evolutions", "_state")

    def __init__(self, max_kes_evolutions: int) -> None:
        self._max_kes_evolutions = max_kes_evolutions
        self._lock = threading.Lock()
        self._state = _INIT_KES_STATE

    def _set(self, ocert: OCert, sign_key: KesSecretKey, evolution: int, start: int) -> None:
        """``set``: poison the old state, then ``mkKESState`` (HK:303-306, 257-268)."""
        with self._lock:
            _poison_state(self._state)
            info = KESInfo(
                kes_start_period=start,
                kes_end_period=start + self._max_kes_evolutions,
                kes_evolution=evolution,
            )
            self._state = _KESState(info, _KESKey(ocert, sign_key))

    def evolve(self, target_period: int) -> KESEvolutionInfo:
        """Haskell: ``evolveKey`` (HK:385-418)."""
        with self._lock:
            state = self._state
            info = state.info
            if state.key is None:
                return UpdateFailed(KESKeyAlreadyPoisoned(info, target_period))
            status = kes_status(info, target_period)
            if isinstance(status, BeforeKESStart):
                return Updated(info)
            if isinstance(status, AfterKESEnd):
                self._state = _poison_state(state)
                return UpdateFailed(KESCouldNotEvolve(info, target_period))
            if status.evolution <= info.kes_evolution:
                return Updated(info)
            self._state = self._go(status.evolution, info, state.key)
            return Updated(self._state.info)

    @staticmethod
    def _go(target_evolution: int, info: KESInfo, key: _KESKey) -> _KESState:
        """Evolve one period at a time, forgetting each old key (``go``, HK:423-440).

        Raises:
            RuntimeError: ``"Could not update KES key"`` when ``updateKES`` gives
                ``Nothing``: only if ``maxKESEvolutions`` exceeds the 64 periods of
                Sum6KES. The state is left as it was.
        """
        sign_key = key.sign_key
        cur = info.kes_evolution
        while cur < target_evolution:
            evolved = kes_update(sign_key, cur)
            if evolved is None:
                raise RuntimeError("Could not update KES key")
            _forget_sign_key_kes(sign_key)
            sign_key = evolved
            cur += 1
        return _KESState(replace(info, kes_evolution=cur), _KESKey(key.ocert, sign_key))

    def get_info(self) -> KESInfo:
        """Haskell: the ``getInfo`` field (HK:149).

        ``mkHotKeyWith`` sets it to ``kesStateInfo <$> readMVar varKESState`` (HK:292-357).
        """
        with self._lock:
            return self._state.info

    def get_ocert_maybe(self) -> OCert | None:
        """Haskell: the ``getOCertMaybe`` field (HK:151), as ``mkHotKeyWith`` sets it (HK:292-357)."""
        with self._lock:
            key = self._state.key
            return None if key is None else key.ocert

    def is_poisoned(self) -> bool:
        """Haskell: the ``isPoisoned`` field (HK:153).

        ``mkHotKeyWith`` sets it to ``kesKeyIsPoisoned . kesStateKey`` (HK:292-357).
        """
        with self._lock:
            return self._state.key is None

    def sign_(self, to_sign: bytes) -> bytes:
        """``signedKES () evolution toSign key`` at the current evolution (HK:336-343).

        Raises:
            RuntimeError: ``"trying to sign with a poisoned key"``.
        """
        with self._lock:
            state = self._state
            if state.key is None:
                raise RuntimeError("trying to sign with a poisoned key")
            return kes_sign(state.key.sign_key, state.info.kes_evolution, to_sign)

    def finalize(self) -> None:
        """No key producer, so nothing to release.

        Haskell: the ``finalize`` field (HK:170), ``pure ()`` when ``mkHotKeyWith`` has no
        ``keyThreadMay`` (HK:292-357).
        """
