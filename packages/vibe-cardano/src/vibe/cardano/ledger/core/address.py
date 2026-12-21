"""Addresses and account (reward) addresses: the contract for ``Cardano.Ledger.Address``.

Module m7.1.4 (ledger-core-types) fills the stubs in place.

Haskell counterpart (11.2.4 pins, ``A`` =
vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Address.hs).

The ``Network`` type (``Testnet`` = 0, ``Mainnet`` = 1) is ledger base types'
(m7.4.1, ``vibe.cardano.ledger.core.base_types``). Until that contract merges,
network ids here are the plain ``int`` network id; the field types switch to
``Network`` in the PR that lands it.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.ledger.core.credential import Credential, StakeReference

__haskell_api__ = "Cardano.Ledger.Address"


@dataclass(frozen=True, slots=True)
class ShelleyAddr:
    """A Shelley-family address: network, payment credential and stake reference.

    Haskell: the ``Addr Network (Credential Payment) StakeReference`` constructor of
    ``data Addr`` (A:167-170). Named ``ShelleyAddr`` here because ``Addr`` is the
    name of the sum type below.
    """

    network: int
    payment: Credential
    stake: StakeReference


@dataclass(frozen=True, slots=True)
class BootstrapAddress:
    """A Byron address, kept as its serialised bytes.

    Haskell: ``newtype BootstrapAddress = BootstrapAddress {unBootstrapAddress ::
    Byron.Address}`` (A:391-395). The Byron address structure is Byron ledger's
    (DEFER-LOW); only its bytes (``putAddr``, A:278-280) and its network matter
    to the Shelley-based ledger.
    """

    raw: bytes


@dataclass(frozen=True, slots=True)
class AddrBootstrap:
    """Haskell: the ``AddrBootstrap BootstrapAddress`` constructor of ``data Addr`` (A:169)."""

    bootstrap: BootstrapAddress


Addr = ShelleyAddr | AddrBootstrap
"""An address that can own a UTxO entry.

Haskell: ``data Addr = Addr Network (Credential Payment) StakeReference |
AddrBootstrap BootstrapAddress`` (A:167-170).
"""


@dataclass(frozen=True, slots=True)
class AccountId:
    """The staking credential that identifies an account.

    Haskell: ``newtype AccountId = AccountId {unAccountId :: Credential Staking}``
    (A:189-191); its CBOR is the credential's (``deriving newtype``).

    Attributes:
        credential: ``unAccountId``.
    """

    credential: Credential


@dataclass(frozen=True, slots=True)
class AccountAddress:
    """A reward (account) address.

    Haskell: ``data AccountAddress = AccountAddress {aaNetworkId :: !Network, aaId ::
    !AccountId}`` (A:183-187); the deprecated ``RewardAccount`` pattern is the same
    value, with ``raCredential = unAccountId . aaId`` (A:193-195).
    """

    network_id: int
    account_id: AccountId


RewardAccount = AccountAddress
"""Haskell: ``pattern RewardAccount`` (deprecated alias of ``AccountAddress``, A:194-195)."""


def get_network(addr: Addr) -> int:
    """Haskell: ``getNetwork`` (A:173-178)."""
    raise NotImplementedError("m7.1.4 ledger-core-types")


def serialise_addr(addr: Addr) -> bytes:
    """The address bytes (header byte, credentials, pointer or Byron CBOR).

    Haskell: ``serialiseAddr = toStrict . runPut . putAddr`` (A:142-143, 278-304).
    """
    raise NotImplementedError("m7.1.4 ledger-core-types")


def decode_addr(raw: bytes) -> Addr:
    """Parse address bytes strictly (trailing bytes fail).

    Haskell: ``decodeAddr`` (A:589-594).

    Raises:
        DecoderError: on malformed bytes (Haskell ``fail``s in ``MonadFail``).
    """
    raise NotImplementedError("m7.1.4 ledger-core-types")


def from_cbor_both_addr(d: Decoder) -> tuple[Addr, bytes]:
    """Decode a CBOR address and also return its compact bytes.

    Version-gated: from 9 rigorous with garbage pointers rejected, at 7-8
    rigorous with pointers normalised, below 7 the backwards-compatible decoder.

    Haskell: ``fromCborBothAddr`` (A:459-476); ``DecCBOR Addr`` = ``fromCborAddr``
    (A:379-381, 447-449).
    """
    raise NotImplementedError("m7.1.4 ledger-core-types")


def serialise_account_address(acct: AccountAddress) -> bytes:
    """Haskell: ``serialiseAccountAddress`` (A:146-148), ``putAccountAddress`` (A:306-316)."""
    raise NotImplementedError("m7.1.4 ledger-core-types")


def decode_account_address(raw: bytes) -> AccountAddress:
    """Parse reward-account bytes strictly.

    Haskell: ``decodeAccountAddress`` (A:906-911); ``decodeRewardAccount`` is its
    deprecated alias (A:919-924).
    """
    raise NotImplementedError("m7.1.4 ledger-core-types")


def from_cbor_account_address(d: Decoder) -> AccountAddress:
    """Haskell: ``DecCBOR AccountAddress`` = ``fromCborAccountAddress`` (A:387-389, 913-916)."""
    raise NotImplementedError("m7.1.4 ledger-core-types")
