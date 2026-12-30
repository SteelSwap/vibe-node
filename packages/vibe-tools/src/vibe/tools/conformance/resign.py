"""Re-signed header mutations: a KES and VRF signing path for test chains (M7.0.11c; VNODE-748).

A byte-level mutation of a Praos header breaks its KES signature, so Haskell
answers ``InvalidKesSignatureOCERT`` and never looks at the field that
changed. This module re-signs a mutated header with the pool's own keys, as
the forging node would have, so Haskell's verdict is on the mutation itself
(EVID-MISS-1, the M7.0.11c held row "re-signed header mutations").

* **Keys** (:class:`PoolKeys`, :class:`Signer`). A test chain kept with its
  pools' keys, as cardano-cli wrote them for ``cardano-testnet create-env``
  (``infra/devnet/scripts/block_chain.py --keep-keys``): the cold signing
  key, the VRF signing key, the KES signing key (evolution 0, as ``node
  key-gen-KES`` writes it) and the operational certificate. They are
  throwaway keys of a chain no network runs. :func:`seeded_pool` derives an
  unregistered pool's keys from a fixed seed.
* **Signing** (:func:`forge_header`). The header is assembled and signed by
  vibe's port of ``forgePraosFields``
  (:func:`vibe.cardano.consensus.protocol.praos.forge_praos_fields`, Haskell
  Ouroboros/Consensus/Protocol/Praos.hs:172-205): ``PraosToSign`` holds the
  cold verification key, the VRF verification key, the certified VRF output
  and the hot key's opcert; the KES ``HotKey``
  (``instantiatePraosCredentials``, ``mkHotKey``, ``evolveKey``) signs the
  ``HeaderBody``'s signable representation at the evolution of the header's
  slot; the ``Header`` pattern memoizes it at ``pvMajor``. The VRF output is
  ``evalCertified () (mkInputVRF slot eta0) skVRF`` (:func:`certified_vrf`,
  Praos/VRF.hs:64-78 and cardano-crypto-class VRF/Class.hs:320-326), the
  epoch nonce ``eta0`` being the one in force at the header's slot. An opcert
  that changes is re-issued with the cold key (:func:`issue_ocert`:
  ``signedDSIGN`` of ``OCertSignable``, cardano-protocol-tpraos OCert.hs:138-156).
* **The strict control** (:func:`resign_unchanged`). Ed25519, Sum6KES (an
  Ed25519 signature at the leaf) and the ietfdraft03 VRF proof are all
  deterministic, so re-signing a header with no mutation must give back its
  original bytes. The re-signing path is trusted on a chain only where that
  holds for every block.
* **Mutations** (:data:`MUTATIONS`). Each takes the inputs of the honest
  forge (:class:`Forge`, rebuilt from the original header by
  :func:`forge_of`) and returns the inputs of a mutated one: a field that the
  forger chooses (slot, block number, previous hash, body size and hash,
  protocol version, opcert counter and start period, the issuing pool) or one
  it never would (a stale VRF proof, another pool's VRF key, an opcert whose
  cold signature is the old one), all KES-signed. :func:`mutant_block`
  rebuilds the disk block around the new header.

Test tooling only: nothing here is on the live path. The frozen Haskell
verdicts of these mutations are ``vibe.tools.oracle.resign_vectors``'s.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, Version, decode_full_decoder
from vibe.cardano.binary.encoder import serialize_encoding
from vibe.cardano.consensus.protocol.leader import mk_input_vrf
from vibe.cardano.consensus.protocol.praos import PraosIsLeader, forge_praos_fields
from vibe.cardano.consensus.protocol.praos_common import (
    PraosCanBeLeader,
    PraosCredentialsUnsound,
    instantiate_praos_credentials,
)
from vibe.cardano.crypto.dsign import SignKeyDSIGN, ed25519_derive_vk, ed25519_sign
from vibe.cardano.crypto.kes import KesSecretKey, kes_derive_vk, kes_keygen_from_seed
from vibe.cardano.crypto.ocert import verify_ocert_cold_sig
from vibe.cardano.crypto.text_envelope import (
    decode_kes_signing_key,
    decode_operational_certificate,
    decode_vrf_signing_key,
    parse_text_envelope,
)
from vibe.cardano.crypto.vrf import (
    CertifiedVRF,
    vrf_keypair_from_seed,
    vrf_proof_to_hash,
    vrf_prove,
)
from vibe.cardano.ledger.core.base_types import Nonce
from vibe.cardano.protocol.praos.header import (
    Header,
    HeaderBody,
    OCert,
    ProtVer,
    decode_header,
    mk_header,
    ocert_signable,
)

__all__ = [
    "CARDANO_KES_DEPTH",
    "COLD_SIGNING_KEY_TYPE",
    "MUTATIONS",
    "UNREGISTERED_SEED",
    "Forge",
    "Mutation",
    "MutationContext",
    "NotApplicable",
    "ResignChain",
    "PoolKeys",
    "Signer",
    "certified_vrf",
    "decode_praos_header",
    "forge_header",
    "forge_of",
    "header_bytes",
    "header_level_kinds",
    "issue_ocert",
    "mutant_block",
    "replace_header",
    "resign_unchanged",
    "seeded_pool",
]

CARDANO_KES_DEPTH = 6
"""Sum6KES: ``KES (StandardCrypto) = Sum6KES Ed25519DSIGN Blake2b_256``."""
COLD_SIGNING_KEY_TYPE = "StakePoolSigningKey_ed25519"
"""cardano-api's text envelope type of a pool's cold signing key."""
UNREGISTERED_SEED = hashlib.blake2b(
    b"vibe-node M7.0.11c unregistered pool", digest_size=32
).digest()
"""The seed of :func:`seeded_pool`'s keys: a pool no genesis registers."""
_HEADER_DECODE_VERSION = ERA_PROT_VER_LOW["Conway"]


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------


def _envelope(path: Path) -> Any:
    return parse_text_envelope(path.read_bytes())


def _cold_signing_key(path: Path) -> bytes:
    """A ``StakePoolSigningKey_ed25519`` envelope: the 32-byte Ed25519 seed (``decodeFixedSized``)."""
    env = _envelope(path)
    if env.type != COLD_SIGNING_KEY_TYPE:
        raise ValueError(f"{path}: expected {COLD_SIGNING_KEY_TYPE}, got {env.type}")
    return decode_full_decoder(
        Version(0), "SignKeyDSIGN", lambda d: d.decode_fixed_sized(32), env.cbor
    )


@dataclass(frozen=True, slots=True)
class PoolKeys:
    """A pool's forging credentials: cold, VRF and KES signing keys and the opcert.

    ``kes_sk`` is at evolution 0 and ``ocert`` certifies its verification key
    (``ocertVkHot``), signed by ``cold_sk``.
    """

    name: str
    cold_sk: bytes
    vrf_sk: bytes
    kes_sk: KesSecretKey
    ocert: OCert

    @property
    def cold_vk(self) -> bytes:
        """The cold verification key (``deriveVerKeyDSIGN``)."""
        return bytes(ed25519_derive_vk(SignKeyDSIGN(self.cold_sk)))

    @property
    def vrf_vk(self) -> bytes:
        """The VRF verification key: the last 32 bytes of ``seed || pk``."""
        return bytes(self.vrf_sk[32:])

    @property
    def pool_id(self) -> bytes:
        """``hashKey`` of the cold key: Blake2b-224."""
        return hashlib.blake2b(self.cold_vk, digest_size=28).digest()

    @classmethod
    def load(cls, directory: Path) -> PoolKeys:
        """Read ``cold.skey``, ``vrf.skey``, ``kes.skey`` and ``opcert.cert`` (cardano-cli's files).

        Raises ``ValueError`` unless the opcert is the cold key's and certifies
        the KES key.
        """
        cold = _cold_signing_key(directory / "cold.skey")
        oc = decode_operational_certificate(_envelope(directory / "opcert.cert"))
        keys = cls(
            directory.name,
            cold,
            decode_vrf_signing_key(_envelope(directory / "vrf.skey")),
            decode_kes_signing_key(_envelope(directory / "kes.skey")),
            oc.ocert,
        )
        if oc.cold_vk != keys.cold_vk or not verify_ocert_cold_sig(keys.cold_vk, oc.ocert):
            raise ValueError(f"{directory}: the opcert is not signed by the cold key")
        if kes_derive_vk(keys.kes_sk) != oc.ocert.vk_hot:
            raise ValueError(f"{directory}: the opcert does not certify the KES key")
        return keys


def seeded_pool(seed: bytes = UNREGISTERED_SEED, name: str = "unregistered") -> PoolKeys:
    """Keys derived from ``seed``: cold, VRF and KES keys and an opcert (counter 0, period 0).

    ``genKeyDSIGN``, ``keypairFromSeed`` and ``genKeyKES`` of the seed and of
    two Blake2b-256 derivations of it; no genesis registers the pool.
    """

    def sub(tag: bytes) -> bytes:
        return hashlib.blake2b(tag + seed, digest_size=32).digest()

    cold = sub(b"cold")
    _vk, vrf_sk = vrf_keypair_from_seed(sub(b"vrf"))
    kes = kes_keygen_from_seed(sub(b"kes"), CARDANO_KES_DEPTH)
    unsigned = OCert(kes_derive_vk(kes), 0, 0, b"\x00" * 64)
    keys = PoolKeys(name, cold, vrf_sk, kes, unsigned)
    return dataclasses.replace(keys, ocert=issue_ocert(keys, unsigned))


def issue_ocert(
    pool: PoolKeys, base: OCert, *, n: int | None = None, kes_period: int | None = None
) -> OCert:
    """``base`` with a new counter or start period, signed again by the pool's cold key.

    ``OCert vkHot n c0 (signedDSIGN () (OCertSignable vkHot n c0) skCold)``
    (cardano-cli ``node issue-op-cert``; ``OCertSignable``, OCert.hs:138-156).
    """
    n = base.n if n is None else n
    kes_period = base.kes_period if kes_period is None else kes_period
    sigma = ed25519_sign(SignKeyDSIGN(pool.cold_sk), ocert_signable(base.vk_hot, n, kes_period))
    return OCert(base.vk_hot, n, kes_period, bytes(sigma))


@dataclass(frozen=True, slots=True)
class Signer:
    """The pools of a test chain, by cold verification key, and the KES parameters.

    ``slots_per_kes_period`` and ``max_kes_evolutions`` are the Shelley
    genesis ``slotsPerKESPeriod`` and ``maxKESEvolutions`` (``praosParams``).
    """

    pools: Mapping[bytes, PoolKeys]
    slots_per_kes_period: int
    max_kes_evolutions: int
    epoch_length: int

    @classmethod
    def load(cls, keys: Path, shelley_genesis: Path) -> Signer:
        """Every ``pool*`` directory of ``keys``, and the genesis's KES parameters."""
        sg = json.loads(shelley_genesis.read_text())
        pools = [PoolKeys.load(d) for d in sorted(keys.iterdir()) if d.is_dir()]
        return cls(
            {p.cold_vk: p for p in pools},
            int(sg["slotsPerKESPeriod"]),
            int(sg["maxKESEvolutions"]),
            int(sg["epochLength"]),
        )

    def pool_of(self, hdr: Header) -> PoolKeys:
        """The pool whose cold key issued ``hdr``."""
        try:
            return self.pools[bytes(hdr.body.issuer_vk)]
        except KeyError:
            raise ValueError("the header's issuer is none of the kept pools") from None

    def others(self, pool: PoolKeys) -> list[PoolKeys]:
        """The other kept pools, in name order."""
        return sorted((p for p in self.pools.values() if p is not pool), key=lambda p: p.name)


# ---------------------------------------------------------------------------
# Signing
# ---------------------------------------------------------------------------


def decode_praos_header(raw: bytes) -> Header:
    """A Praos header from its bytes (memoized as received), at Conway's ``eraProtVerLow``."""
    return decode_full_decoder(_HEADER_DECODE_VERSION, "Header", decode_header, raw)


def header_bytes(hdr: Header) -> bytes:
    """The header's memoized bytes."""
    return serialize_encoding(_HEADER_DECODE_VERSION, hdr.enc_cbor)


def certified_vrf(vrf_sk: bytes, slot: int, epoch_nonce: Nonce) -> CertifiedVRF:
    """``evalCertified () (mkInputVRF slot eta0) skVRF``: the proof and the output it certifies.

    Haskell: ``mkInputVRF`` (Ouroboros/Consensus/Protocol/Praos/VRF.hs:64-78),
    ``evalCertified`` (cardano-crypto-class VRF/Class.hs:320-326) with
    ``PraosVRF``'s ``evalVRF`` (prove, then ``outputFromProof``), as
    ``checkIsLeader`` evaluates it (Praos.hs:408-430).
    """
    proof = vrf_prove(vrf_sk, mk_input_vrf(slot, epoch_nonce))
    return CertifiedVRF(output=vrf_proof_to_hash(proof), proof=proof)


@dataclass(frozen=True, slots=True)
class Forge:
    """What ``forgeShelleyBlock`` and ``forgePraosFields`` take for one header.

    ``pool`` signs (its cold and VRF verification keys go into
    ``PraosToSign``, its KES key signs); ``ocert`` is the hot key's opcert;
    ``vrf_res`` is ``PraosIsLeader``'s certified VRF output. ``override``
    edits the assembled ``HeaderBody`` before it is signed: a field the
    forger would never write (another pool's VRF key, a stale proof).
    """

    pool: PoolKeys
    block_no: int
    slot_no: int
    prev_hash: bytes | None
    body_size: int
    body_hash: bytes
    prot_ver: ProtVer
    ocert: OCert
    vrf_res: CertifiedVRF
    override: Callable[[HeaderBody], HeaderBody] | None = None


def forge_header(f: Forge, signer: Signer) -> Header:
    """Assemble and KES-sign a Praos header: ``forgePraosFields`` and the ``Header`` pattern.

    The hot key is ``instantiatePraosCredentials`` of ``(f.ocert, kes key)``
    (``mkHotKey ocert sk (ocertKESPeriod ocert) maxKESEvolutions``), evolved to
    the KES period of the header's slot (``updateForgeState`` ->
    ``evolveKey``); a slot before the opcert's start period leaves the key at
    evolution 0 (``BeforeKESStart``: Haskell's header check refuses such a
    header with ``KESBeforeStartOCERT`` before looking at the signature).
    ``mkBhBodyBytes`` (Protocol/Praos.hs:101-119 of the Shelley block) builds
    the body from ``PraosToSign``; ``mk_header`` memoizes it at ``pvMajor``.

    Raises:
        ValueError: the KES key cannot evolve to the slot's period.
    """
    from vibe.cardano.consensus.protocol.hotkey import UpdateFailed

    source = PraosCredentialsUnsound(ocert=f.ocert, sign_key=f.pool.kes_sk)
    can_be_leader = PraosCanBeLeader(f.pool.cold_vk, f.pool.vrf_sk, source)
    hot = instantiate_praos_credentials(signer.max_kes_evolutions, source)
    try:
        evolved = hot.evolve(f.slot_no // signer.slots_per_kes_period)
        if isinstance(evolved, UpdateFailed):
            raise ValueError(f"the KES key cannot sign slot {f.slot_no}: {evolved}")

        def mk_bh_body(ts: Any) -> HeaderBody:
            hb = HeaderBody(
                block_no=f.block_no,
                slot_no=f.slot_no,
                prev_hash=f.prev_hash,
                issuer_vk=ts.praos_to_sign_issuer_vk,
                vrf_vk=ts.praos_to_sign_vrf_vk,
                vrf_res=ts.praos_to_sign_vrf_res,
                body_size=f.body_size,
                body_hash=f.body_hash,
                ocert=ts.praos_to_sign_ocert,
                prot_ver=f.prot_ver,
            )
            return hb if f.override is None else f.override(hb)

        fields = forge_praos_fields(hot, can_be_leader, PraosIsLeader(f.vrf_res), mk_bh_body)
    finally:
        hot.finalize()
    return mk_header(fields.praos_to_sign, fields.praos_signature)


def forge_of(hdr: Header, signer: Signer, epoch_nonce: Nonce) -> Forge:
    """The honest forge inputs that reproduce ``hdr``: its fields, its pool, the VRF re-evaluated."""
    b = hdr.body
    pool = signer.pool_of(hdr)
    return Forge(
        pool,
        b.block_no,
        b.slot_no,
        b.prev_hash,
        b.body_size,
        b.body_hash,
        b.prot_ver,
        b.ocert,
        certified_vrf(pool.vrf_sk, b.slot_no, epoch_nonce),
    )


def resign_unchanged(raw_header: bytes, signer: Signer, epoch_nonce: Nonce) -> bytes:
    """The strict control: ``raw_header`` decoded, forged again with no mutation, encoded."""
    return header_bytes(
        forge_header(forge_of(decode_praos_header(raw_header), signer, epoch_nonce), signer)
    )


def replace_header(block: bytes, header_offset: int, header_size: int, new_header: bytes) -> bytes:
    """A disk block (``[era, [header, ...]]``) with its header item replaced.

    The enclosing arrays count items, not bytes, so the rest stays as it was.
    """
    return block[:header_offset] + new_header + block[header_offset + header_size :]


# ---------------------------------------------------------------------------
# Mutations
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MutationContext:
    """What a mutation may read besides the honest forge.

    ``signer`` holds the chain's pools; ``nonce_at`` gives the epoch nonce in
    force at a slot (Haskell's ``praosStateEpochNonce`` after the tick);
    ``grandparent`` is the header hash two blocks back (``None`` for the
    chain's second block: its grandparent is genesis); ``parent_slot`` the
    parent block's slot.
    """

    signer: Signer
    nonce_at: Callable[[int], Nonce]
    grandparent: bytes | None
    parent_slot: int


class NotApplicable(ValueError):
    """The mutation has no form for this block (see the mutation's ``what``)."""


@dataclass(frozen=True, slots=True)
class Mutation:
    """A named re-signed mutation and the Haskell check it is aimed at."""

    name: str
    what: str
    aims_at: str
    apply: Callable[[Forge, MutationContext], Forge]
    header_level: bool = True
    """Whether the field is checked by the header (Praos and envelope checks)
    rather than the era ledger's BBODY: the frozen chain-selection scenarios
    use the header-level ones only, chosen when the vibe ChainSel library sink
    ran a stand-in era ledger (``chainsel_library`` runs the real Conway era
    ledger since M7.0.11d)."""


def _flip_last(b: bytes) -> bytes:
    return b[:-1] + bytes([b[-1] ^ 0x01])


def _moved_slot(f: Forge, ctx: MutationContext) -> int:
    """The next slot, or the previous one when the next starts another epoch.

    The new slot stays in the original block's epoch, so the epoch nonce of
    the original block is the one in force (the tick of the parent into that
    epoch does not depend on the slot), and after the parent's slot.

    Raises:
        NotApplicable: neither neighbour qualifies.
    """
    el = ctx.signer.epoch_length
    for slot in (f.slot_no + 1, f.slot_no - 1):
        if slot // el == f.slot_no // el and slot > ctx.parent_slot:
            return slot
    raise NotApplicable(f"no slot next to {f.slot_no} in its epoch after {ctx.parent_slot}")


def _reslot(f: Forge, ctx: MutationContext) -> Forge:
    slot = _moved_slot(f, ctx)
    return dataclasses.replace(
        f, slot_no=slot, vrf_res=certified_vrf(f.pool.vrf_sk, slot, ctx.nonce_at(slot))
    )


def _reslot_stale_vrf(f: Forge, ctx: MutationContext) -> Forge:
    return dataclasses.replace(f, slot_no=_moved_slot(f, ctx))


def _other_pool(f: Forge, ctx: MutationContext) -> Forge:
    other = ctx.signer.others(f.pool)[0]
    return dataclasses.replace(
        f,
        pool=other,
        ocert=other.ocert,
        vrf_res=certified_vrf(other.vrf_sk, f.slot_no, ctx.nonce_at(f.slot_no)),
    )


def _unregistered(f: Forge, ctx: MutationContext) -> Forge:
    pool = seeded_pool()
    return dataclasses.replace(
        f,
        pool=pool,
        ocert=pool.ocert,
        vrf_res=certified_vrf(pool.vrf_sk, f.slot_no, ctx.nonce_at(f.slot_no)),
    )


def _other_vrf_vk(f: Forge, ctx: MutationContext) -> Forge:
    vk = ctx.signer.others(f.pool)[0].vrf_vk
    return dataclasses.replace(f, override=lambda hb: dataclasses.replace(hb, vrf_vk=vk))


def _stale_ocert(f: Forge, _ctx: MutationContext) -> Forge:
    # The counter moves on, the cold signature stays the old one.
    return dataclasses.replace(f, ocert=dataclasses.replace(f.ocert, n=f.ocert.n + 1))


MUTATIONS: Mapping[str, Mutation] = {
    m.name: m
    for m in (
        Mutation(
            "rs_block_no",
            "block number + 1000",
            "the envelope's UnexpectedBlockNo (validateEnvelope)",
            lambda f, _c: dataclasses.replace(f, block_no=f.block_no + 1000),
        ),
        Mutation(
            "rs_slot",
            "slot + 1 (- 1 at an epoch's last slot), the VRF evaluated again for the new slot",
            "the leader check at another slot (VRFLeaderValueTooBig unless the pool leads it too)",
            _reslot,
        ),
        Mutation(
            "rs_slot_stale_vrf",
            "the slot moved as rs_slot, the VRF proof of the original slot kept",
            "VRFKeyBadProof: the proof is not for mkInputVRF of the header's slot",
            _reslot_stale_vrf,
        ),
        Mutation(
            "rs_prev_hash",
            "previous hash: the grandparent's (genesis for the second block)",
            "the envelope's UnexpectedPrevHash",
            lambda f, c: dataclasses.replace(f, prev_hash=c.grandparent),
        ),
        Mutation(
            "rs_body_hash",
            "body hash with its last bit flipped",
            "BBODY's InvalidBodyHashBBODY",
            lambda f, _c: dataclasses.replace(f, body_hash=_flip_last(f.body_hash)),
            header_level=False,
        ),
        Mutation(
            "rs_body_size",
            "body size + 1",
            "BBODY's WrongBlockBodySizeBBODY",
            lambda f, _c: dataclasses.replace(f, body_size=f.body_size + 1),
            header_level=False,
        ),
        Mutation(
            "rs_pv_major",
            "protocol version major + 1",
            "the header's protocol version (Haskell 11.2.4 accepts major 12 in a Conway header)",
            lambda f, _c: dataclasses.replace(
                f, prot_ver=ProtVer(f.prot_ver.major + 1, f.prot_ver.minor)
            ),
        ),
        Mutation(
            "rs_pv_minor",
            "protocol version minor + 1",
            "no check on the minor version in a header",
            lambda f, _c: dataclasses.replace(
                f, prot_ver=ProtVer(f.prot_ver.major, f.prot_ver.minor + 1)
            ),
        ),
        Mutation(
            "rs_ocert_n1",
            "opcert counter + 1, issued again with the cold key",
            "the OCERT counter rule: one more than the last counter is allowed",
            lambda f, _c: dataclasses.replace(
                f, ocert=issue_ocert(f.pool, f.ocert, n=f.ocert.n + 1)
            ),
        ),
        Mutation(
            "rs_ocert_n2",
            "opcert counter + 2, issued again with the cold key",
            "CounterOverIncrementedOCERT",
            lambda f, _c: dataclasses.replace(
                f, ocert=issue_ocert(f.pool, f.ocert, n=f.ocert.n + 2)
            ),
        ),
        Mutation(
            "rs_ocert_period",
            "opcert start period + 1, issued again with the cold key",
            "KESBeforeStartOCERT",
            lambda f, _c: dataclasses.replace(
                f, ocert=issue_ocert(f.pool, f.ocert, kes_period=f.ocert.kes_period + 1)
            ),
        ),
        Mutation(
            "rs_ocert_unsigned",
            "opcert counter + 1, the old cold signature kept",
            "InvalidSignatureOCERT",
            _stale_ocert,
        ),
        Mutation(
            "rs_issuer_other",
            "issued by another kept pool: its cold key, VRF, opcert and KES key",
            "the leader check for that pool (VRFLeaderValueTooBig unless it leads the slot too)",
            _other_pool,
        ),
        Mutation(
            "rs_issuer_unregistered",
            "issued by a seeded pool no genesis registers",
            "an issuer with no opcert counter: NoCounterForKeyHashOCERT (checked before the VRF)",
            _unregistered,
        ),
        Mutation(
            "rs_vrf_vk_other",
            "another kept pool's VRF verification key, the proof the issuer's",
            "VRFKeyWrongVRFKey: the key's hash is not the registered one",
            _other_vrf_vk,
        ),
    )
}
"""The re-signed header mutations, by case kind."""


def mutant_block(
    block: bytes,
    header_offset: int,
    header_size: int,
    kind: str,
    ctx: MutationContext,
) -> bytes:
    """The disk block with its header forged again under mutation ``kind`` (:data:`MUTATIONS`).

    Raises:
        NotApplicable: the mutation has no form for this block.
    """
    hdr = decode_praos_header(block[header_offset : header_offset + header_size])
    honest = forge_of(hdr, ctx.signer, ctx.nonce_at(hdr.body.slot_no))
    mutated = MUTATIONS[kind].apply(honest, ctx)
    new = header_bytes(forge_header(mutated, ctx.signer))
    return replace_header(block, header_offset, header_size, new)


def header_level_kinds() -> Sequence[str]:
    """The mutations checked by the header, in :data:`MUTATIONS` order."""
    return [n for n, m in MUTATIONS.items() if m.header_level]


# ---------------------------------------------------------------------------
# A frozen chain kept with its keys
# ---------------------------------------------------------------------------


class ResignChain:
    """A block differential chain kept with its pools' keys (``keys/pool<i>/``).

    ``directory`` holds ``env/`` (the genesis files), ``immutable/``,
    ``snapshot/<slot>_db-analyser`` (db-analyser's ledger states, one per
    epoch of the chain at least), ``chain.json`` and ``keys/``. The epoch
    nonce of each epoch is read from the db-analyser snapshot taken in it:
    ``praosStateEpochNonce`` of the snapshot's ``HeaderState`` (Haskell's
    own state, after the tick into that epoch).

    Raises ``ValueError`` (from :meth:`check`) unless every block re-signs to
    its own bytes.
    """

    def __init__(self, directory: Path) -> None:
        from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state
        from vibe.tools.conformance.blockdiff import read_immutable

        self.directory = directory
        self.blocks = read_immutable(directory / "immutable")
        self.signer = Signer.load(directory / "keys", directory / "env/shelley-genesis.json")
        listed = json.loads((directory / "chain.json").read_text())
        self.nonces: dict[int, Nonce] = {}
        for s in listed["snapshots"]:
            state = decode_ext_ledger_state(
                (directory / "snapshot" / s["snapshot"] / "state").read_bytes()
            )
            praos = state.header_state.header_state_chain_dep.current.current_state
            self.nonces[int(s["slot"]) // self.signer.epoch_length] = praos.praos_state_epoch_nonce

    def nonce_at(self, slot: int) -> Nonce:
        """The epoch nonce of ``slot``'s epoch."""
        try:
            return self.nonces[slot // self.signer.epoch_length]
        except KeyError:
            raise ValueError(f"no snapshot in the epoch of slot {slot}") from None

    def check(self) -> int:
        """The strict control: every block's header re-signed unchanged is its own bytes."""
        for b in self.blocks:
            if resign_unchanged(b.header, self.signer, self.nonce_at(b.slot)) != b.header:
                raise ValueError(f"block {b.index}: re-signing it unchanged changes its bytes")
        return len(self.blocks)

    def context(self, index: int) -> MutationContext:
        """The mutation context of block ``index`` (at least 1)."""
        if index < 1:
            raise ValueError("the chain's first block has no parent in the chain")
        return MutationContext(
            self.signer,
            self.nonce_at,
            self.blocks[index - 2].hash if index >= 2 else None,
            self.blocks[index - 1].slot,
        )

    def mutant(self, index: int, kind: str) -> bytes:
        """Block ``index`` with its header forged again under ``kind``.

        Raises:
            NotApplicable: the mutation has no form for this block.
        """
        b = self.blocks[index]
        return mutant_block(b.raw, b.header_offset, b.header_size, kind, self.context(index))
