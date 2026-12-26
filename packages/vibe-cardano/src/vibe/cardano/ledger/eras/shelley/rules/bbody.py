"""Shelley's BBODY pieces: the body size and hash checks, the BBODY state and environment.

Every later era's BBODY (Alonzo's, which Conway's runs) calls Shelley's two body checks
and keeps Shelley's state, environment and event; only the failure type changes, each
era injecting Shelley's constructors into its own (``injectFailure``).

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Shelley.Rules.Bbody``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Bbody.hs,
``B`` below): ``ShelleyBbodyState`` B:86-88, ``BbodyEnv`` B:94-97,
``ShelleyBbodyPredFailure`` B:99-107 with its ``EncCBOR`` B:142-152, ``ShelleyBbodyEvent``
B:166-168, ``validateBlockBodySize`` B:250-272, ``validateBlockBodyHash`` B:274-295.

The Shelley era's own BBODY STS (``bbodyTransition``, B:217-248, with the TPraos
signal) is not ported: only Conway is in scope (plan §2.4), and Conway's rule
(:mod:`vibe.cardano.ledger.eras.conway.rules.bbody`) runs Alonzo's transition.

Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar

from vibe.cardano.binary.encoder import Encoder, enc_cbor
from vibe.cardano.ledger.core.base_types import Mismatch
from vibe.cardano.ledger.small_steps import Rule

__all__ = [
    "BbodyEnv",
    "InvalidBodyHashBBODY",
    "LedgersEvent",
    "LedgersFailure",
    "ShelleyBbodyEvent",
    "ShelleyBbodyPredFailure",
    "ShelleyBbodyState",
    "WrongBlockBodySizeBBODY",
    "validate_block_body_hash",
    "validate_block_body_size",
]


@dataclass(frozen=True, slots=True)
class ShelleyBbodyState:
    """``data ShelleyBbodyState era = BbodyState !(State (EraRule "LEDGERS" era)) !BlocksMade`` (B:86-88).

    Attributes:
        ls: the ``LedgerState`` (LEDGERS' state).
        blocks_made: the ``BlocksMade`` of the current epoch (``nesBcur``).
    """

    ls: Any
    blocks_made: Any


#: Haskell's constructor name for :class:`ShelleyBbodyState`.
BbodyState = ShelleyBbodyState


@dataclass(frozen=True, slots=True)
class BbodyEnv:
    """``data BbodyEnv era = BbodyEnv {bbodyPp, bbodyAccount}`` (B:94-97).

    Attributes:
        bbody_pp: the protocol parameters in force (``ConwayPParams``).
        bbody_account: the ``ChainAccountState`` (treasury and reserves).
    """

    bbody_pp: Any
    bbody_account: Any


# ---------------------------------------------------------------------------
# ShelleyBbodyPredFailure (B:99-107), CBOR (B:142-152)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WrongBlockBodySizeBBODY:
    """``WrongBlockBodySizeBBODY (Mismatch RelEQ Int)``: tag 0, ``[0, supplied, expected]``.

    ``supplied`` is the body's actual size, ``expected`` the size the header claims.
    CBOR: ``Sum WrongBlockBodySizeBBODY 0 !> ToGroup mm`` (the two ``Int`` fields inline).
    """

    TAG: ClassVar[int] = 0
    mismatch: Mismatch[int]

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        e.encode_int(self.mismatch.supplied)
        e.encode_int(self.mismatch.expected)


@dataclass(frozen=True, slots=True)
class InvalidBodyHashBBODY:
    """``InvalidBodyHashBBODY (Mismatch RelEQ (Hash HASH EraIndependentBlockBody))``: tag 1.

    ``supplied`` is the body's actual hash, ``expected`` the hash the header claims.
    CBOR: ``[1, supplied, expected]``, each hash a 32-byte string (``ToGroup``).
    """

    TAG: ClassVar[int] = 1
    mismatch: Mismatch[bytes]

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        e.encode_bytes(self.mismatch.supplied)
        e.encode_bytes(self.mismatch.expected)


@dataclass(frozen=True, slots=True)
class LedgersFailure:
    """``LedgersFailure (PredicateFailure (EraRule "LEDGERS" era))``: tag 2, ``[2, failure]``."""

    TAG: ClassVar[int] = 2
    failure: Any

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        enc_cbor(e, self.failure)


#: ``data ShelleyBbodyPredFailure era`` (B:99-107), constructors in Haskell order.
ShelleyBbodyPredFailure = WrongBlockBodySizeBBODY | InvalidBodyHashBBODY | LedgersFailure


@dataclass(frozen=True, slots=True)
class LedgersEvent:
    """``newtype ShelleyBbodyEvent era = LedgersEvent (Event (EraRule "LEDGERS" era))`` (B:166-168)."""

    event: Any


ShelleyBbodyEvent = LedgersEvent


# ---------------------------------------------------------------------------
# The two body checks (B:250-295)
# ---------------------------------------------------------------------------

#: ``injectFailure :: ShelleyBbodyPredFailure era -> PredicateFailure (EraRule "BBODY" era)``.
Inject = Callable[[Any], Any]


def validate_block_body_size(r: Rule, block: Any, prot_ver: Any, inject: Inject) -> None:
    """``actualSize == sizeInBlockHeader ?! injectFailure (WrongBlockBodySizeBBODY …)``.

    ``actualSize = blockBodySize protVer (blockBody block)`` (the length of the
    body's segments as they arrived) and ``sizeInBlockHeader`` the header's
    ``hbBodySize`` (a ``Word32``, read as ``Int``).

    Haskell: ``validateBlockBodySize`` (B:250-272).
    """
    from vibe.cardano.ledger.eras.block import block_body_size, block_body_size_block_header

    actual = block_body_size(block.block_body, prot_ver)
    claimed = block_body_size_block_header(block)
    r.check(actual == claimed, inject(WrongBlockBodySizeBBODY(Mismatch(actual, claimed))))


def validate_block_body_hash(r: Rule, block: Any, inject: Inject) -> None:
    """``actualHash == hashInBlockHeader ?! injectFailure (InvalidBodyHashBBODY …)``.

    ``actualHash = hashBlockBody (blockBody block)`` (over the segments' original
    bytes) and ``hashInBlockHeader`` the header's ``hbBodyHash``.

    Haskell: ``validateBlockBodyHash`` (B:274-295).
    """
    from vibe.cardano.ledger.eras.block import block_body_hash_block_header, hash_block_body

    actual = bytes(hash_block_body(block.block_body))
    claimed = block_body_hash_block_header(block)
    r.check(actual == claimed, inject(InvalidBodyHashBBODY(Mismatch(actual, claimed))))
