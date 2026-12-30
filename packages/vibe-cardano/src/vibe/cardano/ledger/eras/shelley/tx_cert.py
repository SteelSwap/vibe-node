"""Shelley to Babbage certificates: ``Cardano.Ledger.Shelley.TxCert`` (M7.1.15).

Every era from Shelley to Babbage has ``TxCert era = ShelleyTxCert era``. The pre-Conway
transaction decoders take a body's key 4 from the pycardano fork (design D-I1, the
fork's ``certificate.py`` since pycardano PR #18, M7.1.4e); this module is vibe's own
field-level decoder of the same certificates, the counterpart of
``eras/conway/tx_cert.py`` for Conway. ``test_pre_conway_certs.py`` runs it on the
certificates of the fork's frozen 11.2.4 verdicts at versions 2 to 8: each one Haskell
accepts gives the fork's value, and each one it refuses fails at Haskell's offset with
Haskell's text.

Haskell counterparts (11.2.4 pins, ``T`` =
vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/TxCert.hs):

* ``data ShelleyTxCert era`` (T:428-433), ``ShelleyDelegCert`` (T:569-576),
  ``GenesisDelegCert`` (T:294-299), ``MIRCert`` (T:396-401), ``MIRTarget`` (T:359-361),
  ``MIRPot`` (T:329-330); ``PoolCert`` is the ledger core's
  (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core/TxCert.hs:131-136),
  vibe's ``RegPool`` / ``RetirePool`` of ``eras/conway/tx_cert.py``;
* ``DecCBOR (ShelleyTxCert era)`` (T:518-537), ``shelleyTxCertDelegDecoder``
  (T:539-555), ``poolTxCertDecoder`` (T:557-567), ``DecCBOR MIRPot`` (T:338-343),
  ``DecCBOR MIRTarget`` (T:366-371), ``DecCBOR MIRCert`` (T:404-406).

``Coin`` is ``int`` here as in Conway's module; a ``DeltaCoin`` is an ``int`` too.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.eras.conway.tx_cert import PoolCert, RegPool, RetirePool

if TYPE_CHECKING:
    from vibe.cardano.binary.decoding import Version

__all__ = [
    "GenesisDelegCert",
    "MIRCert",
    "MIRTarget",
    "RegPool",
    "RetirePool",
    "SendToOppositePotMIR",
    "ShelleyDelegCertT",
    "ShelleyDelegCertV",
    "ShelleyRegCert",
    "ShelleyTxCert",
    "ShelleyUnRegCert",
    "StakeAddressesMIR",
    "decode_shelley_tx_cert",
    "decode_shelley_tx_certs",
    "era_name_at",
]


@dataclass(frozen=True, slots=True)
class ShelleyRegCert:
    """Haskell: ``ShelleyRegCert !(Credential Staking)`` (T:571). Tag 0."""

    credential: Credential


@dataclass(frozen=True, slots=True)
class ShelleyUnRegCert:
    """Haskell: ``ShelleyUnRegCert !(Credential Staking)`` (T:573). Tag 1."""

    credential: Credential


@dataclass(frozen=True, slots=True)
class ShelleyDelegCertV:
    """Haskell: ``ShelleyDelegCert !(Credential Staking) !(KeyHash StakePool)`` (T:575). Tag 2.

    (Suffixed ``V`` because ``ShelleyDelegCertT`` names the sum, as in Conway's module.)
    """

    credential: Credential
    pool: KeyHash


ShelleyDelegCertT = ShelleyRegCert | ShelleyUnRegCert | ShelleyDelegCertV
"""Haskell: ``data ShelleyDelegCert`` (T:569-576)."""


@dataclass(frozen=True, slots=True)
class GenesisDelegCert:
    """Haskell: ``GenesisDelegCert !(KeyHash GenesisRole) !(KeyHash GenesisDelegate)
    !(VRFVerKeyHash GenDelegVRF)`` (T:294-299). Tag 5.
    """

    genesis: KeyHash
    delegate: KeyHash
    vrf: bytes


@dataclass(frozen=True, slots=True)
class StakeAddressesMIR:
    """Haskell: ``StakeAddressesMIR !(Map (Credential Staking) DeltaCoin)`` (T:360)."""

    rewards: dict[Credential, int]


@dataclass(frozen=True, slots=True)
class SendToOppositePotMIR:
    """Haskell: ``SendToOppositePotMIR !Coin`` (T:361)."""

    coin: int


MIRTarget = StakeAddressesMIR | SendToOppositePotMIR
"""Haskell: ``data MIRTarget`` (T:359-361)."""


@dataclass(frozen=True, slots=True)
class MIRCert:
    """Haskell: ``MIRCert {mirPot :: !MIRPot, mirRewards :: !MIRTarget}`` (T:396-401). Tag 6.

    ``pot`` is the ``MIRPot`` constructor's index: 0 ``ReservesMIR``, 1 ``TreasuryMIR``
    (T:329-330).
    """

    pot: int
    target: MIRTarget


ShelleyTxCert = ShelleyDelegCertT | PoolCert | GenesisDelegCert | MIRCert
"""A Shelley to Babbage certificate.

Haskell: ``data ShelleyTxCert era = ShelleyTxCertDelegCert !ShelleyDelegCert |
ShelleyTxCertPool !(PoolCert era) | ShelleyTxCertGenesisDeleg !GenesisDelegCert |
ShelleyTxCertMir !MIRCert`` (T:428-433), flattened as Conway's ``ConwayTxCert`` is.
"""

#: The era a transaction decoder runs in at each pre-Conway version (``ProtVerLow`` to
#: ``ProtVerHigh`` of each era: vendor/cardano-ledger/libs/cardano-ledger-core/internal/
#: Cardano/Ledger/Internal/Definition/Era.hs:95-132).
_ERA_AT: dict[int, str] = {
    2: "ShelleyEra",
    3: "AllegraEra",
    4: "MaryEra",
    5: "AlonzoEra",
    6: "AlonzoEra",
    7: "BabbageEra",
    8: "BabbageEra",
}


def era_name_at(version: Version | int) -> str:
    """The ``era`` type of ``ShelleyTxCert era`` a decoder at ``version`` names."""
    return _ERA_AT[int(version)]


def decode_shelley_tx_cert(d: Decoder, era: str = "ShelleyEra") -> ShelleyTxCert:
    """Decode one certificate, as ``decCBOR @(ShelleyTxCert era)`` does.

    ``decodeRecordSum "ShelleyTxCert"`` (T:518-537): tags 0-2 the delegation
    certificates (``shelleyTxCertDelegDecoder``, T:539-555), 3-4 the pool certificates
    (``poolTxCertDecoder``, T:557-567, ``decodeStakePoolParamsFlat``), 5 the genesis
    delegation (three hashes: 28, 28 and 32 bytes), 6 the MIR certificate
    (``decodeRecordNamed "MIRCert" (const 2)``, T:404-406); any other tag is
    ``invalidKey``, whose text names the ``(Int,(ShelleyTxCert <era>))`` type. The record
    length is the size each branch returns.

    The leaves are vibe's, as in ``decode_conway_tx_cert``: ``decCBOR @(Credential _)``
    (``decode_credential``), ``decCBOR @(KeyHash _)`` (``dec_key_hash``),
    ``decodeWord64`` for ``Coin`` and ``EpochNo``; ``DeltaCoin`` is ``decCBOR @Integer``
    (``decodeInteger``, Coin.hs:115-119), the pot ``decodeWord`` then 0 or 1 (T:338-343),
    the target a map (``decodeMap``: below version 9 a repeated credential keeps the last
    value) or else a ``Coin`` (T:366-371).
    """
    from vibe.cardano.binary.coders import invalid_key
    from vibe.cardano.binary.decoder import decode_map, decode_record_named, decode_record_sum
    from vibe.cardano.binary.decoding import TokenType
    from vibe.cardano.ledger.core.credential import decode_credential
    from vibe.cardano.ledger.core.state_codec import dec_stake_pool_params_flat
    from vibe.cardano.ledger.eras.conway.governance._wire import dec_key_hash

    type_rep = f"(Int,(ShelleyTxCert {era}))"
    maps = (TokenType.MAP_LEN, TokenType.MAP_LEN64, TokenType.MAP_LEN_INDEF)

    def pot(d: Decoder) -> int:
        k = d.decode_word()
        if k not in (0, 1):
            invalid_key(k, "MIRPot")
        return k

    def target(d: Decoder) -> MIRTarget:
        if d.peek_token_type() in maps:
            return StakeAddressesMIR(
                decode_map(d, decode_credential, lambda d: d.decode_integer())
            )
        return SendToOppositePotMIR(d.decode_word64())

    def mir(d: Decoder) -> MIRCert:
        def body(d: Decoder) -> MIRCert:
            p = pot(d)
            return MIRCert(p, target(d))

        return decode_record_named(d, "MIRCert", lambda _m: 2, body)

    def by_tag(d: Decoder, tag: int) -> tuple[int, ShelleyTxCert]:
        if tag < 3:
            # shelleyTxCertDelegDecoder (T:539-555).
            cred = decode_credential(d)
            if tag == 0:
                return 2, ShelleyRegCert(cred)
            if tag == 1:
                return 2, ShelleyUnRegCert(cred)
            return 3, ShelleyDelegCertV(cred, dec_key_hash(d))
        if tag == 3:
            # poolTxCertDecoder (T:557-567).
            n, params = dec_stake_pool_params_flat(d)
            return 1 + n, RegPool(params)
        if tag == 4:
            pool_id = dec_key_hash(d)
            return 3, RetirePool(pool_id, d.decode_word64())
        if tag == 5:
            genesis = dec_key_hash(d)
            delegate = dec_key_hash(d)
            return 4, GenesisDelegCert(genesis, delegate, d.decode_fixed_sized(32))
        if tag == 6:
            return 2, mir(d)
        invalid_key(tag, type_rep)

    return decode_record_sum(d, "ShelleyTxCert", by_tag)


def decode_shelley_tx_certs(d: Decoder) -> list[ShelleyTxCert]:
    """A body's key 4 before Conway: ``decCBOR @(StrictSeq (TxCert era))``.

    Key 4's field of the certificate sequence in ``boxBody`` (Shelley/TxBody.hs:194-203)
    and ``bodyFields`` (Allegra/TxBody.hs:197-225, Alonzo/TxBody.hs:472-480,
    Babbage/TxBody.hs:534-546): ``decodeStrictSeq
    decCBOR``, a plain list, definite or indefinite (no tag 258 and no non-empty check
    before Conway's ``OSet``). The era in failure texts is the decoder version's.
    """
    from vibe.cardano.binary.decoder import decode_list

    era = era_name_at(d.version)  # type: ignore[attr-defined]
    return decode_list(d, lambda d: decode_shelley_tx_cert(d, era))
