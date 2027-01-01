"""The prepared-chain injector's cases over the M7.0.11c chain (M7.3.8, M7.3.8c, M7.3.8h, M7.3.9b(b), M7.3.13c).

:mod:`vibe.tools.devnet.injector` serves these to a live Haskell node and to
vibe-node over N2N chain-sync and block-fetch. The header cases are the first blocks of the
re-signing chain (``tests/conformance/vectors/block/devnet-resign-chain``,
committed with its three pools' throwaway keys) and then one or two crafted
blocks. A crafted header is forged again by :mod:`vibe.tools.conformance.resign`
(vibe's port of ``forgePraosFields`` over the pool's KES ``HotKey``, the VRF
of ``mkInputVRF``, an opcert re-issued by the cold key), so its signatures
hold and only the field under test is wrong.

The cases and the Haskell check each one is aimed at, at the 11.2.4 pins
(ouroboros-consensus is ``ouroboros-consensus/src/ouroboros-consensus/...``
below, ``Praos.hs`` is
``ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos.hs``):

M7.3.8 (CPH-2, CPH-15, BHFC-M3; VNODE-645, VNODE-646):

* ``control``: the chain unchanged; adopted. ``rs_pv_minor`` and
  ``rs_ocert_n1``: re-signed mutants Haskell accepts (the e7 verdicts), so a
  re-signed header with a new hash is adopted live.
* ``rs_block_no``, ``rs_slot_parent``, ``rs_prev_hash``: the envelope's
  ``UnexpectedBlockNo``, ``UnexpectedSlotNo``, ``UnexpectedPrevHash``
  (``validateEnvelope``, Ouroboros/Consensus/HeaderValidation.hs:368-387).
* ``rs_header_size``, ``rs_block_size``: Praos's envelope check
  ``HeaderSizeTooLarge``, ``BlockSizeTooLarge`` (``envelopeCheck``,
  ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Protocol/EnvelopeChecks.hs:76-91),
  the header's size being its bytes' length and the body size the header's
  claim. The only field of a header body whose length is free is the VRF
  output: ``DecCBOR (OutputVRF v)`` checks it only from version 12
  (cardano-ledger-binary Decoding/DecCBOR.hs:627-638), and Conway headers
  decode at version 9, so the long output is what makes the header too big.
* ``body_swap``: an unchanged header with another block's body (the
  preview block body of ``devnet-conway-tx-chain/foreign-body.cbor``), and
  ``rs_body_hash``: the header's body hash flipped. The block-fetch client
  refuses both before the ledger sees them: ``blockMatchesHeader`` (the body
  hash, ouroboros-consensus-cardano Shelley/Ledger/Block.hs:218-223) fails and
  the client throws ``BlockFetchProtocolFailureInvalidBody`` (declared in
  ouroboros-network/lib/Ouroboros/Network/BlockFetch/Client.hs:52-57, thrown
  by ``blockFetchClient`` where it matches each received block).
  Offline, ``apply_block`` reports BBODY's ``InvalidBodyHashBBODY`` for the
  same block: the live path stops earlier.
* ``rs_body_size``: the header's body size + 1, the body hash right: the block
  is fetched and the ledger rejects it, BBODY's ``WrongBlockBodySizeBBODY``.

M7.3.9b(b) (VNODE-683; ``PraosValidationErr``, Praos.hs:345-383, raised by
``doValidateKESSignature``, Praos.hs:626-674, then ``doValidateVRFSignature``,
Praos.hs:576-606):

* ``kes_sig_truncated``: the KES signature one byte short. It never reaches
  Praos: ``DecCBOR (SignedKES)`` is ``decodeFixedSized`` (448 bytes), so the
  chain-sync codec fails with a ``DeserialiseFailure``.
* ``rs_vrf_output_foreign``: the issuer's VRF output for the parent's slot
  with this slot's proof: ``VRFKeyBadProof`` (``verifyCertified`` compares
  the output, cardano-crypto-class VRF/Class.hs:359-369).
* ``rs_ocert_n2``: ``CounterOverIncrementedOCERT``. ``ocert_counter_minus1``:
  block 4 with counter + 1 (accepted), then block 5 by the same pool with the
  old counter: ``CounterTooSmallOCERT``.
* ``rs_vrf_key_unregistered``: a VRF key no pool registers, with its own
  valid proof: ``VRFKeyWrongVRFKey``.
* The other re-signed kinds Haskell's e7 verdicts already class:
  ``rs_ocert_unsigned`` (``InvalidSignatureOCERT``), ``rs_ocert_period``
  (``KESBeforeStartOCERT``), ``rs_issuer_unregistered``
  (``NoCounterForKeyHashOCERT``), ``rs_slot_stale_vrf`` (``VRFKeyBadProof``),
  ``rs_vrf_vk_other`` (``VRFKeyWrongVRFKey``).
* A KES period past ``maxKESEvolutions`` (``KESAfterEndOCERT``) is not
  constructible on this chain: its every slot is in KES period 0
  (``slotsPerKESPeriod`` 129,600, the chain ends near slot 2,000) and an
  opcert's start period is at least 0, so ``kp < c0 + 60`` always holds.
  M7.3.9d builds it live instead, as ``kes_period_past_max``
  (:func:`vibe.tools.devnet.injector.kes_after_end_case`): on a chain forged
  at the battery step's start with 20 slots a KES period and 4 evolutions
  (``infra/devnet/batteries/injector-live.toml``), its last header copied into
  slot 80, KES period 4.

M7.3.8c (VNODE-645), prepared chains of several phases (``phases``: whole
chains from genesis, over the case's pool of blocks; the injector rolls a
victim back to the last shared block between them, see its docstring):

* ``fork_switch_depth3``: blocks 0-5, then a fork from block 2 of four
  re-signed blocks (3' to 6', each block's slot and issuer, ``rs_pv_minor``'s
  change on 3' so the hashes differ). Longer, within k = 5: Haskell switches
  (``chainSelectionForBlock``, ouroboros-consensus
  Storage/ChainDB/Impl/ChainSel.hs:618-632).
* ``fork_shorter_depth3``: the same fork, two blocks long (3', 4'): shorter,
  Haskell keeps block 5.
* ``fork_beyond_k``: blocks 0-7, then an eight-block fork from block 0, a
  rollback of 7 > k. Measured on 11.2.4 (M7.3.8c smoke): the rollback itself
  is accepted, because the candidate fragment of a victim that synced from
  genesis still holds block 0 (so ``RolledBackPastIntersection``,
  ouroboros-consensus MiniProtocol/ChainSync/Client.hs:1555-1590, does not
  fire); the next header, 1', fails ``checkTime``'s intersection check
  (``NoLongerIntersects``, the fork point is older than the immutable tip),
  ``findIntersectionTop`` finds no intersection, and the client terminates
  with ``NoMoreIntersection`` (Client.hs:1476-1515; ``findIntersectionTop``,
  Client.hs:1000-1081, terminates on ``MsgIntersectNotFound``; the
  constructor, Client.hs:2213-2218). The tip stays at block 7.
* ``dup_header_repeat``: block 5's header sent twice (the second held until
  the first is fetched): the ChainSync client's envelope check on the
  repeated header, ``UnexpectedBlockNo``; the tip stays at block 5. Pending
  M7.7.13 (see "Pending modules" below).
* ``dup_rollback_reserve``: blocks 0-5, a rollback to block 3, then blocks 4
  and 5 again: legal, the tip stays at block 5.

M7.3.5 (CPH-3; VNODE-554), the Praos chain order between forks of equal
length (``preferCandidate`` of ``SelectView``, ouroboros-consensus
Protocol/Abstract.hs:376-385: equal block numbers go to the tiebreaker,
``comparePraos``, ouroboros-consensus-protocol Praos/Common.hs:125-168;
Conway's flavour is ``RestrictedVRFTiebreaker 5``, ouroboros-consensus-cardano
Shelley/Ledger/Config.hs:87-93; the VRF compared is the header's certified
output, ``pTieBreakVRFValue``, Shelley/Protocol/Praos.hs:142). ChainSel keeps
only candidates ``preferAnchoredCandidate`` prefers (Util/AnchoredFragment.hs:186-203,
ChainSel.hs:780-781), so a tie the order does not break keeps the chain the
victim already has. Each fork is one block, a genuine block forged again at
the other's block number after their common parent:

* ``tie_vrf_switch_lower``: blocks 0-5 and 7' (block 7, slot 99, as block 6
  after block 5), then blocks 0-6 (block 6, slot 95): 4 slots apart, so the
  VRF compares, and block 6's is lower; the victim switches to block 6.
* ``tie_vrf_keep_lower``: the same two forks the other way round: the
  victim keeps block 6.
* ``tie_outside_window_keep_first``: blocks 0-5 (block 5, slot 73), then
  blocks 0-4 and 6' (block 6, slot 95, as block 5): 22 slots apart, outside
  the window, so there is no VRF comparison and the victim keeps block 5,
  although block 6's VRF is the lower one (an unrestricted tiebreaker would
  switch).
* ``tie_outside_window_keep_first_rev``: the other way round: the victim
  keeps 6'.
* ``tie_same_slot_higher_issue_no``: blocks 0-5, then blocks 0-4 and 5^
  (block 5 with its opcert issue number + 1, ``rs_ocert_n1``): the same
  issuer and slot, so the higher issue number wins; the victim switches.
* ``tie_same_slot_lower_issue_no``: 5^ first, then block 5: the victim
  keeps 5^.

Invalid blocks:

* ``foreign_tx_ledger``: block 5 re-signed over the foreign body (its hash,
  ``hashAlonzoSegWits``, cardano-ledger Alonzo/BlockBody/Internal.hs:189-210,
  and size in the header), so the body matches and the ledger rejects its
  transactions: ``LedgersFailure``.
* ``aligned_valid_flags_dup``: the same body with IsValid indices ``[0, 0]``:
  ``alignedValidFlags`` (Internal.hs:277-291) is ``replicate`` of a negative
  count, an exception in Haskell's lazy block value. An *observe* case: the
  run records what each node does (VNODE-679, ``gaps/serialization.md``).

M7.3.13c (VNODE-516), the hard-fork combinator's era checks:

* ``wrong_era_header``: the genuine block 5 with its header sent in the
  Babbage envelope ``[5, tag24(header)]``: ``HardForkEnvelopeErrWrongEra``
  (``additionalEnvelopeChecks``, HardFork/Combinator/Ledger.hs:384-404).
* ``wrong_era_block``: block 5 served under disk tag 6 (Babbage): the header
  is Conway, the block Babbage, ``blockMatchesHeader`` is False
  (HardFork/Combinator/Block.hs:62-71) and the block-fetch client throws
  ``BlockFetchProtocolFailureInvalidBody``.

M7.3.8h (VNODE-804), header cases for the ChainSync client's checks
(M7.7.13's devnet acceptance, VNODE-574):

* ``kes_sig_bitflip``: block 5's KES signature at its full 448 bytes with
  the first bit of its Ed25519 signature flipped, so the header decodes
  (unlike ``kes_sig_truncated``) and Praos's KES check refuses it:
  ``InvalidKesSignatureOCERT`` (``doValidateKESSignature``, Praos.hs:646;
  the constructor, Praos.hs:375).
* ``leader_value_too_big``: block 5 re-signed one slot later with its VRF
  evaluated for that slot (``rs_slot``), a slot its pool does not lead:
  ``VRFLeaderValueTooBig`` (``doValidateVRFSignature``, Praos.hs:600; the
  constructor, Praos.hs:356). Haskell's e7 verdict for ``rs_slot`` at block 5
  is that constructor (``offline_classes``).
* ``known_invalid_header``: block 5 with its body size + 1 (``rs_body_size``,
  which the ledger refuses: ``WrongBlockBodySizeBBODY``), then block 6
  re-signed on top of it, its header held until block 5 is fetched. With
  diffusion pipelining the tip of a candidate is forgiven for being invalid
  (``invalidBlockRejector`` drops it, ChainSync/Client.hs:2120-2150), so
  block 5 alone is no disconnect (the ``rs_body_size`` case). Block 6 is:
  ``checkKnownInvalid`` (Client.hs:1652-1692) finds its previous hash
  invalid, or the rejector finds block 5 below the tip, and the client
  disconnects with ``InvalidBlock`` (traced ``"exception":"InvalidBlock
  ..."``, ouroboros-consensus tracing/Ouroboros/Consensus/Tracing/Consensus.hs:273-276;
  ChainDB's own ``"kind":"InvalidBlock"`` trace is not that). The case
  expects the disconnect (``disconnect``: the injector counts the victim
  closing its connection after the crafted header), and the judge compares
  vibe's disconnect with Haskell's as well as the verdict and tip.

Pending modules (``pending``, M7.3.8g). A case may name the module whose
landing makes Haskell's rejection a must-pass for vibe; until the judge is
told it landed (``judge --landed M``), a vibe adoption of what Haskell
rejects there is ``expected-pending``, not ``fail``. The header-stage cases,
each by where Haskell rejects and whether vibe's C2 path reaches that check:

* ``dup_header_repeat``: ``pending = "M7.7.13"`` (chain-sync client header
  validation, VNODE-574). Haskell refuses the repeated header only in the
  ChainSync client: ``checkValid`` (Client.hs:1900-1933) runs
  ``HeaderStateHistory.validateHeader`` (HeaderStateHistory.hs:227-247) on
  the candidate, whose tip is already block 5, and ``validateEnvelope``
  (HeaderValidation.hs:377-380) throws ``UnexpectedBlockNo (BlockNo 6)
  (BlockNo 5)``; the client disconnects with ``HeaderError``. The block is
  valid, so no ChainDB check can refuse it: ``addBlock`` ignores a block
  already in the VolatileDB (``IgnoreBlockAlreadyInVolatileDB``,
  ChainDB/Impl/ChainSel.hs:436-438). vibe's chain-sync client runs
  ``UnvalidatedHeaderChecks`` until M7.7.13, so the C2 train leaves vibe
  adopting silently (the C2 battery measured it).
* ``rs_block_no``, ``rs_slot_parent``, ``rs_prev_hash``, ``rs_header_size``,
  ``rs_block_size`` and the M7.3.9b(b) Praos cases: no ``pending``. Haskell
  refuses them in the ChainSync client, but the same ``validateEnvelope``
  and Praos checks run again when ChainSel validates the block on top of
  its parent (the extended ledger's ``validateHeader``), and vibe's C2
  ChainDB rejects each one there with the same verdict and tip (the
  M7.3.8c smoke: all pass). A vibe adoption is a real disagreement.
* ``fork_beyond_k``: no ``pending``. ``NoMoreIntersection`` comes from
  ``checkTime``'s intersection check, which vibe's chain-sync client keeps
  without M7.7.13 (``UnvalidatedHeaderChecks.check_time``), and ChainSel
  never rolls back past k (the smoke: pass).
* ``wrong_era_header``: no ``pending``. The C2 battery measured vibe
  refusing it on the C2 path (pass), so ``--after-c2`` judges it.
* ``kes_sig_truncated`` (``decode``): no ``pending``; the strict chain-sync
  codec refuses it, as the smoke measured.
* ``kes_sig_bitflip``, ``leader_value_too_big``: no ``pending``, like the
  other Praos cases (ChainSel's ``validateHeader`` refuses them on vibe's C2
  path too).
* ``known_invalid_header``: ``pending = "M7.7.13"``. No ChainDB check
  disconnects a peer; vibe's ChainDB refuses block 6 (its parent is invalid)
  and keeps block 4, but only the ChainSync client's ``checkKnownInvalid``
  and ``invalidBlockRejector`` drop the connection, which is what the case
  judges.

``python -m vibe.tools.conformance.injector_cases`` writes
``tests/conformance/vectors/injector/cases.json``; ``--check`` rebuilds it
and compares. Test tooling only: nothing here is on the live path.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.cardano.crypto.vrf import CertifiedVRF
from vibe.tools.conformance import resign as R
from vibe.tools.conformance.blockdiff import KES_SIGNATURE_SIZE, foreign_body
from vibe.tools.devnet.injector import (
    BABBAGE_ERA_INDEX,
    CONWAY_ERA_INDEX,
    cbor_decode,
    cbor_encode,
)

REPO = Path(__file__).resolve().parents[6]
BLOCK_VECTORS = REPO / "tests/conformance/vectors/block"
CHAIN = BLOCK_VECTORS / "devnet-resign-chain"
FOREIGN_BODY = BLOCK_VECTORS / "devnet-conway-tx-chain/foreign-body.cbor"
RESIGN_VERDICTS = BLOCK_VECTORS / "resign-verdicts.jsonl"
OUT = REPO / "tests/conformance/vectors/injector/cases.json"

#: The block every single-block case crafts: block 5 (slot 73), issued by the
#: same pool as blocks 3 and 4 (so ``ocert_counter_minus1`` can raise the
#: counter on block 4 and fall back on block 5), its parent at slot 65.
TARGET = 5
#: The genuine blocks ``cases.json`` keeps as the shared prefix chain: enough
#: for the fork cases (``k`` is 5; ``fork_beyond_k`` serves blocks 0-7).
CHAIN_LEN = 10
#: The disk era tags of ``encodeDiskHfcBlock`` (ouroboros-consensus-cardano
#: Cardano/Node.hs: Byron EBB 0 and main 1, then Shelley 2 ... Babbage 6, Conway 7).
BABBAGE_DISK_TAG = 6
_MODULE_3_8 = ("M7.3.8", ["CPH-2", "CPH-15", "BHFC-M3", "VNODE-645"])
_MODULE_3_8_BODY = ("M7.3.8", ["CPH-2", "CPH-15", "BHFC-M3", "VNODE-646"])
_MODULE_3_9 = ("M7.3.9", ["VNODE-683"])
_MODULE_3_8C = ("M7.3.8c", ["VNODE-645"])
_MODULE_3_5 = ("M7.3.5", ["CPH-3", "VNODE-554"])
_MODULE_3_13C = ("M7.3.13c", ["VNODE-516"])
_MODULE_7_7_9 = ("M7.7.9", ["VNODE-679"])
_MODULE_3_8H = ("M7.3.8h", ["VNODE-804", "VNODE-574"])

HV = "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HeaderValidation.hs"
EC = "ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Protocol/EnvelopeChecks.hs"
PRAOS = (
    "ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/"
    "Ouroboros/Consensus/Protocol/Praos.hs"
)
BFC = "ouroboros-network/lib/Ouroboros/Network/BlockFetch/Client.hs"
BBODY = "eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Bbody.hs"
AVF = "eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:277-291 alignedValidFlags"
CSC = "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client.hs"
HSH = "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HeaderStateHistory.hs"
#: The module whose landing makes a ChainSync-client-only rejection must-pass:
#: M7.7.13, chain-sync client header validation (VNODE-574).
_PENDING_CHAIN_SYNC_HEADERS = "M7.7.13"
CHAINSEL = "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/ChainSel.hs"
HFC_LEDGER = (
    "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Ledger.hs"
)
ABSTRACT = "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Protocol/Abstract.hs"
PCOMMON = (
    "ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/"
    "Ouroboros/Consensus/Protocol/Praos/Common.hs"
)
AFRAG = "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Util/AnchoredFragment.hs"
SHELLEY_CONFIG = (
    "ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Config.hs"
)
#: The slot window of Conway's ``RestrictedVRFTiebreaker`` (Shelley/Ledger/Config.hs:87-93).
VRF_TIEBREAK_MAX_DIST = 5
HFC_BLOCK = (
    "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Block.hs"
)

#: The cases this chain cannot carry. ``kes_period_past_max`` (M7.3.9) left
#: the list in M7.3.9d: it is a live case now (see the module docstring).
NOT_CONSTRUCTIBLE: list[dict[str, str]] = []


# ---------------------------------------------------------------------------
# The mutations this module adds to resign.MUTATIONS
# ---------------------------------------------------------------------------


def _slot_parent(f: R.Forge, ctx: R.MutationContext) -> R.Forge:
    s = ctx.parent_slot
    return dataclasses.replace(
        f, slot_no=s, vrf_res=R.certified_vrf(f.pool.vrf_sk, s, ctx.nonce_at(s))
    )


def _vrf_output_foreign(f: R.Forge, ctx: R.MutationContext) -> R.Forge:
    s = ctx.parent_slot
    other = R.certified_vrf(f.pool.vrf_sk, s, ctx.nonce_at(s)).output
    vrf = CertifiedVRF(output=other, proof=f.vrf_res.proof)
    return dataclasses.replace(f, vrf_res=vrf)


def _vrf_key_unregistered(f: R.Forge, ctx: R.MutationContext) -> R.Forge:
    seeded = R.seeded_pool()
    vrf = R.certified_vrf(seeded.vrf_sk, f.slot_no, ctx.nonce_at(f.slot_no))
    vk = seeded.vrf_vk
    return dataclasses.replace(
        f, override=lambda hb: dataclasses.replace(hb, vrf_vk=vk, vrf_res=vrf)
    )


def _padded_output(pad: int) -> Callable[[R.Forge, R.MutationContext], R.Forge]:
    def apply(f: R.Forge, _ctx: R.MutationContext) -> R.Forge:
        def grow(hb: Any) -> Any:
            v = hb.vrf_res
            return dataclasses.replace(
                hb, vrf_res=CertifiedVRF(output=v.output + b"\x00" * pad, proof=v.proof)
            )

        return dataclasses.replace(f, override=grow)

    return apply


def _block_size(max_bb: int) -> Callable[[R.Forge, R.MutationContext], R.Forge]:
    return lambda f, _c: dataclasses.replace(f, body_size=max_bb + 1)


# ---------------------------------------------------------------------------
# Building blocks
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Crafted:
    """A served block: disk bytes, header location, and whether Haskell must accept it."""

    raw: bytes
    header_offset: int
    header_size: int
    valid: bool
    header_era: int = CONWAY_ERA_INDEX

    @property
    def header(self) -> bytes:
        return self.raw[self.header_offset : self.header_offset + self.header_size]

    def record(self) -> dict[str, Any]:
        """The ``cases.json`` entry: the fields :class:`vibe.tools.devnet.injector.Block` reads."""
        body, _ = cbor_decode(self.header)
        extra = {} if self.header_era == CONWAY_ERA_INDEX else {"header_era": self.header_era}
        return {
            **extra,
            "raw": self.raw.hex(),
            "header_offset": self.header_offset,
            "header_size": self.header_size,
            "hash": hashlib.blake2b(self.header, digest_size=32).hexdigest(),
            "block_no": body[0][0],
            "slot": body[0][1],
            "valid": self.valid,
        }

    @property
    def hash(self) -> bytes:
        return hashlib.blake2b(self.header, digest_size=32).digest()


def _genuine(b: Any) -> Crafted:
    return Crafted(b.raw, b.header_offset, b.header_size, True)


def resigned(
    chain: R.ResignChain,
    index: int,
    apply: Callable[[R.Forge, R.MutationContext], R.Forge] | None,
    *,
    valid: bool,
    prev_hash: bytes | None = None,
) -> Crafted:
    """Block ``index`` forged again: ``apply`` to the honest forge, after ``prev_hash`` (if given).

    ``apply`` ``None`` re-signs it unchanged (with a new previous hash, the
    block after a crafted one).
    """
    b = chain.blocks[index]
    hdr = R.decode_praos_header(b.header)
    honest = R.forge_of(hdr, chain.signer, chain.nonce_at(hdr.body.slot_no))
    if prev_hash is not None:
        honest = dataclasses.replace(honest, prev_hash=prev_hash)
    mutated = honest if apply is None else apply(honest, chain.context(index))
    new = R.header_bytes(R.forge_header(mutated, chain.signer))
    raw = R.replace_header(b.raw, b.header_offset, b.header_size, new)
    return Crafted(raw, b.header_offset, len(new), valid)


def kes_truncated(chain: R.ResignChain, index: int) -> Crafted:
    """Block ``index`` with its KES signature one byte short (the header stays well-formed CBOR)."""
    b = chain.blocks[index]
    h = b.header
    head = b"\x59\x01\xc0"
    sig_at = len(h) - KES_SIGNATURE_SIZE
    if h[sig_at - 3 : sig_at] != head:
        raise ValueError(f"block {index}: no 448-byte KES signature at the header's end")
    new = h[: sig_at - 3] + cbor_encode(h[sig_at:-1])
    raw = R.replace_header(b.raw, b.header_offset, b.header_size, new)
    return Crafted(raw, b.header_offset, len(new), False)


def kes_bitflip(chain: R.ResignChain, index: int) -> Crafted:
    """Block ``index`` with the first bit of its KES signature flipped (448 bytes, well-formed).

    The flipped bit is in the innermost Ed25519 signature (the Sum KES
    signature's first 64 bytes), so the signature still decodes and only
    its verification fails.
    """
    b = chain.blocks[index]
    h = b.header
    sig_at = len(h) - KES_SIGNATURE_SIZE
    if h[sig_at - 3 : sig_at] != b"\x59\x01\xc0":
        raise ValueError(f"block {index}: no 448-byte KES signature at the header's end")
    new = h[:sig_at] + bytes([h[sig_at] ^ 0x80]) + h[sig_at + 1 :]
    raw = R.replace_header(b.raw, b.header_offset, b.header_size, new)
    return Crafted(raw, b.header_offset, len(new), False)


def header_size_pad(chain: R.ResignChain, index: int, max_bh: int) -> int:
    """The VRF-output padding that makes block ``index``'s header just over ``max_bh`` bytes."""
    pad = max_bh + 1 - chain.blocks[index].header_size
    while True:
        c = resigned(chain, index, _padded_output(pad), valid=False)
        if c.header_size > max_bh:
            return pad
        pad += 1


def branch(chain: R.ResignChain, start: int, stop: int, prev_hash: bytes) -> list[Crafted]:
    """Blocks ``start .. stop - 1`` forged again as a fork after ``prev_hash``.

    The first block's protocol version minor goes up by one (``rs_pv_minor``,
    which Haskell accepts) so that it differs from the original even when
    ``prev_hash`` is its own parent; every later block follows the one before
    it. Same slots and issuers, so every leader check and opcert counter holds.
    """
    out: list[Crafted] = []
    prev = prev_hash
    for i in range(start, stop):
        c = resigned(
            chain, i, R.MUTATIONS["rs_pv_minor"].apply if i == start else None,
            valid=True, prev_hash=prev,
        )  # fmt: skip
        out.append(c)
        prev = c.hash
    return out


def moved(chain: R.ResignChain, index: int, block_no: int, prev_hash: bytes) -> Crafted:
    """Block ``index`` forged again as block ``block_no`` after ``prev_hash``: a one-block fork.

    Its slot, issuer, opcert, VRF and body stay the block's own, so its leader
    check and counter hold wherever its slot is after the parent's.
    """
    return resigned(
        chain, index, lambda f, _c: dataclasses.replace(f, block_no=block_no),
        valid=True, prev_hash=prev_hash,
    )  # fmt: skip


def body_segments(body: bytes) -> list[bytes]:
    """The four CBOR items of an Alonzo-family block body (bodies, witnesses, aux data, IsValid)."""
    out, off = [], 0
    while off < len(body):
        _, end = cbor_decode(body, off)
        out.append(body[off:end])
        off = end
    if len(out) != 4:
        raise ValueError(f"a block body has 4 segments, not {len(out)}")
    return out


def with_body(chain: R.ResignChain, index: int, body: bytes, *, valid: bool) -> Crafted:
    """Block ``index`` with ``body`` after its header, re-signed to name that body's hash and size.

    The body hash is ``hashAlonzoSegWits`` of the four segments (cardano-ledger
    eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:189-210),
    the size their total length, so the block-fetch body check and BBODY's
    size and hash checks hold and the ledger sees the transactions.
    """
    from vibe.cardano.ledger.eras.alonzo.block_body import hash_alonzo_seg_wits

    h = hash_alonzo_seg_wits(*body_segments(body))
    b = chain.blocks[index]
    hdr = R.decode_praos_header(b.header)
    honest = R.forge_of(hdr, chain.signer, chain.nonce_at(hdr.body.slot_no))
    forged = dataclasses.replace(honest, body_hash=h, body_size=len(body))
    new = R.header_bytes(R.forge_header(forged, chain.signer))
    raw = b.raw[: b.header_offset] + new + body
    return Crafted(raw, b.header_offset, len(new), valid)


def retagged(c: Crafted, disk_tag: int) -> Crafted:
    """``c`` with another era's tag in its disk envelope ``[tag, block]`` (the header is unchanged)."""
    if c.raw[0] != 0x82 or c.raw[1] >= 24 or disk_tag >= 24:
        raise ValueError("expected a [small tag, block] disk envelope")
    return dataclasses.replace(c, raw=bytes([0x82, disk_tag]) + c.raw[2:], valid=False)


def _pparams(chain_dir: Path) -> tuple[int, int, int]:
    g = json.loads((chain_dir / "env/shelley-genesis.json").read_text())
    pp = g["protocolParams"]
    return int(g["networkMagic"]), int(pp["maxBlockHeaderSize"]), int(pp["maxBlockBodySize"])


def offline_classes(path: Path = RESIGN_VERDICTS, block: int = TARGET) -> dict[str, str]:
    """Haskell's frozen e7 verdict of each re-signed kind at ``block``: the error constructor or ``accepted``."""
    out = {}
    for line in path.read_text().splitlines():
        v = json.loads(line)
        if v["block"] == block:
            p = v["err_path"]
            # The constructor: after HeaderEnvelopeError, or after the era's
            # four-step path (header protocol error or BBODY's), as the e7 tests class it.
            out[v["kind"]] = (
                "accepted" if v["accepted"] else p[2] if p[1] == "HeaderEnvelopeError" else p[4]
            )
    return out


def build(chain_dir: Path = CHAIN, foreign: Path = FOREIGN_BODY) -> dict[str, Any]:
    """The ``cases.json`` document."""
    chain = R.ResignChain(chain_dir)
    magic, max_bh, max_bb = _pparams(chain_dir)
    t = TARGET
    blocks = chain.blocks
    if not (
        R.decode_praos_header(blocks[t].header).body.issuer_vk
        == R.decode_praos_header(blocks[t - 1].header).body.issuer_vk
    ):
        raise ValueError(f"blocks {t - 1} and {t} must share an issuer")

    cases: list[dict[str, Any]] = []

    def add(
        name: str,
        mod: tuple[str, list[str]],
        what: str,
        prefix: int,
        crafted: list[Crafted],
        verdict: str,
        haskell: str,
        stage: str = "",
        needles: tuple[str, ...] = (),
        *,
        phases: list[list[int]] | None = None,
        holds: list[list[int]] | None = None,
        tip: int | None = None,
        pending: str = "",
        disconnect: str = "",
    ) -> None:
        expect: dict[str, Any] = {"verdict": verdict}
        if verdict in ("reject", "observe") and (stage or needles):
            expect.update(stage=stage, needles=list(needles))
        if tip is not None:
            expect["tip"] = tip
        if disconnect:
            expect["disconnect"] = disconnect
        row: dict[str, Any] = {
            "name": name,
            "module": mod[0],
            "findings": mod[1],
            "what": what,
            "prefix": prefix,
            "blocks": [c.record() for c in crafted],
            "expect": expect,
            "haskell": haskell,
        }
        if phases is not None:
            row["phases"] = phases
        if holds:
            row["holds"] = holds
        if pending:
            row["pending"] = pending
        cases.append(row)

    def mut(kind: str) -> Callable[[R.Forge, R.MutationContext], R.Forge]:
        return R.MUTATIONS[kind].apply

    # -- M7.3.8: controls ---------------------------------------------------
    add("control", _MODULE_3_8, f"blocks 0-{t} unchanged", t + 1, [], "accept",
        f"{HV}:513-534 validateHeader")  # fmt: skip
    for kind in ("rs_pv_minor", "rs_ocert_n1"):
        add(kind, _MODULE_3_8, R.MUTATIONS[kind].what + " (accepted: a re-signed control)", t,
            [resigned(chain, t, mut(kind), valid=True)], "accept",
            f"{PRAOS}:626-674 doValidateKESSignature")  # fmt: skip

    # -- M7.3.8: the envelope ------------------------------------------------
    env = f"{HV}:368-387 validateEnvelope"
    add("rs_block_no", _MODULE_3_8, R.MUTATIONS["rs_block_no"].what, t,
        [resigned(chain, t, mut("rs_block_no"), valid=False)], "reject", env,
        "header", ("UnexpectedBlockNo",))  # fmt: skip
    add("rs_slot_parent", _MODULE_3_8, "slot = the parent's slot, the VRF evaluated for it", t,
        [resigned(chain, t, _slot_parent, valid=False)], "reject", env,
        "header", ("UnexpectedSlotNo",))  # fmt: skip
    add("rs_prev_hash", _MODULE_3_8, R.MUTATIONS["rs_prev_hash"].what, t,
        [resigned(chain, t, mut("rs_prev_hash"), valid=False)], "reject", env,
        "header", ("UnexpectedPrevHash",))  # fmt: skip
    pad = header_size_pad(chain, t, max_bh)
    add("rs_header_size", _MODULE_3_8,
        f"VRF output + {pad} zero bytes: the header one past maxBlockHeaderSize {max_bh}", t,
        [resigned(chain, t, _padded_output(pad), valid=False)], "reject",
        f"{EC}:76-91 envelopeCheck", "header", ("HeaderSizeTooLarge",))  # fmt: skip
    add("rs_block_size", _MODULE_3_8, f"body size = maxBlockBodySize {max_bb} + 1", t,
        [resigned(chain, t, _block_size(max_bb), valid=False)], "reject",
        f"{EC}:76-91 envelopeCheck", "header", ("BlockSizeTooLarge",))  # fmt: skip

    # -- M7.3.8: the body ----------------------------------------------------
    swapped = foreign_body(blocks[t], foreign.read_bytes())
    add("body_swap", _MODULE_3_8_BODY,
        "the header unchanged, the body of a preview block with a transaction", t,
        [Crafted(swapped, blocks[t].header_offset, blocks[t].header_size, False)], "reject",
        f"{BFC}:52-57 BlockFetchProtocolFailure", "fetch",
        ("BlockFetchProtocolFailureInvalidBody",))  # fmt: skip
    add("rs_body_hash", _MODULE_3_8_BODY, R.MUTATIONS["rs_body_hash"].what, t,
        [resigned(chain, t, mut("rs_body_hash"), valid=False)], "reject",
        f"{BFC}:52-57 BlockFetchProtocolFailure", "fetch",
        ("BlockFetchProtocolFailureInvalidBody",))  # fmt: skip
    add("rs_body_size", _MODULE_3_8_BODY, R.MUTATIONS["rs_body_size"].what, t,
        [resigned(chain, t, mut("rs_body_size"), valid=False)], "reject",
        f"cardano-ledger {BBODY} bbodyTransition", "ledger",
        ("WrongBlockBodySizeBBODY",))  # fmt: skip

    # -- M7.3.9b(b): PraosValidationErr -------------------------------------
    kes = f"{PRAOS}:626-674 doValidateKESSignature"
    vrf = f"{PRAOS}:576-606 doValidateVRFSignature"
    add("kes_sig_truncated", _MODULE_3_9, "the KES signature one byte short (447 bytes)", t,
        [kes_truncated(chain, t)], "reject",
        "cardano-ledger-binary Decoding/DecCBOR.hs decodeFixedSized (SignedKES)", "decode",
        ("DeserialiseFailure",))  # fmt: skip
    add("rs_vrf_output_foreign", _MODULE_3_9,
        "the issuer's VRF output for the parent's slot, this slot's proof", t,
        [resigned(chain, t, _vrf_output_foreign, valid=False)], "reject", vrf,
        "header", ("VRFKeyBadProof",))  # fmt: skip
    add("rs_ocert_n2", _MODULE_3_9, R.MUTATIONS["rs_ocert_n2"].what, t,
        [resigned(chain, t, mut("rs_ocert_n2"), valid=False)], "reject", kes,
        "header", ("CounterOverIncrementedOCERT",))  # fmt: skip
    raised = resigned(chain, t - 1, mut("rs_ocert_n1"), valid=True)
    raised_hash = hashlib.blake2b(raised.header, digest_size=32).digest()
    add("ocert_counter_minus1", _MODULE_3_9,
        f"block {t - 1} with opcert counter + 1 (accepted), then block {t} by the same pool "
        "with the old counter", t - 1,
        [raised, resigned(chain, t, None, valid=False, prev_hash=raised_hash)], "reject", kes,
        "header", ("CounterTooSmallOCERT",))  # fmt: skip
    add("rs_vrf_key_unregistered", _MODULE_3_9,
        "a VRF key no pool registers, with its own valid proof", t,
        [resigned(chain, t, _vrf_key_unregistered, valid=False)], "reject", vrf,
        "header", ("VRFKeyWrongVRFKey",))  # fmt: skip
    for kind, needle, where in (
        ("rs_ocert_unsigned", "InvalidSignatureOCERT", kes),
        ("rs_ocert_period", "KESBeforeStartOCERT", kes),
        ("rs_issuer_unregistered", "NoCounterForKeyHashOCERT", kes),
        ("rs_slot_stale_vrf", "VRFKeyBadProof", vrf),
        ("rs_vrf_vk_other", "VRFKeyWrongVRFKey", vrf),
    ):
        add(kind, _MODULE_3_9, R.MUTATIONS[kind].what, t,
            [resigned(chain, t, mut(kind), valid=False)], "reject", where,
            "header", (needle,))  # fmt: skip

    # -- M7.3.8h: the ChainSync client's checks (M7.7.13's acceptance) -------
    add("kes_sig_bitflip", _MODULE_3_8H,
        "the KES signature at full length, the first bit of its Ed25519 signature flipped", t,
        [kes_bitflip(chain, t)], "reject", f"{PRAOS}:646 doValidateKESSignature", "header",
        ("InvalidKesSignatureOCERT",))  # fmt: skip
    add("leader_value_too_big", _MODULE_3_8H,
        R.MUTATIONS["rs_slot"].what + ": a slot the pool does not lead", t,
        [resigned(chain, t, mut("rs_slot"), valid=False)], "reject",
        f"{PRAOS}:600 doValidateVRFSignature (checkLeaderNatValue)", "header",
        ("VRFLeaderValueTooBig",))  # fmt: skip
    bad5 = resigned(chain, t, mut("rs_body_size"), valid=False)
    on_bad = resigned(chain, t + 1, None, valid=False, prev_hash=bad5.hash)
    exc = '"exception":"InvalidBlock'
    add("known_invalid_header", _MODULE_3_8H,
        f"block {t} with its body size + 1 (the ledger refuses it), then block {t + 1} "
        f"re-signed on top of it, held until block {t} is fetched: the victim drops the "
        "connection", t, [bad5, on_bad], "reject",
        f"{CSC}:1652-1692 checkKnownInvalid, 2103-2150 invalidBlockRejector (InvalidBlock)",
        "header", (exc, "WrongBlockBodySizeBBODY"), holds=[[0, t + 1]],
        pending=_PENDING_CHAIN_SYNC_HEADERS, disconnect=exc)  # fmt: skip

    # -- M7.3.8c: prepared chains (forks, duplicates, an invalid ledger block) --
    # Pool indices below: the genuine prefix first (0 .. prefix-1), then the
    # case's own blocks in order. k (securityParam) is 5.
    k = int(json.loads((chain_dir / "env/shelley-genesis.json").read_text())["securityParam"])
    cs = f"{CSC}:1495-1590 rollForward / rollBackward"
    nmi = (
        f"{CSC}:1476-1515 rollForward (checkTime: NoLongerIntersects), 1000-1081 "
        "findIntersectionTop (MsgIntersectNotFound), 2213-2218 NoMoreIntersection"
    )
    a5 = list(range(t + 1))  # the genuine chain 0..5
    b3 = branch(chain, 3, 7, blocks[2].hash)  # 3'..6' after block 2: pool 6..9
    add("fork_switch_depth3", _MODULE_3_8C,
        f"blocks 0-{t} adopted, then a fork after block 2 one block longer (3'-6'): "
        "the victim rolls back 3 blocks and switches", t + 1, b3, "accept",
        f"{CHAINSEL}:618-632 chainSelectionForBlock (a longer chain is preferred)",
        phases=[a5, [0, 1, 2, 6, 7, 8, 9]], tip=9)  # fmt: skip
    add("fork_shorter_depth3", _MODULE_3_8C,
        f"blocks 0-{t} adopted, then a shorter fork after block 2 (3'-4'): the victim keeps "
        f"block {t}", t + 1, b3[:2], "accept",
        f"{CHAINSEL}:618-632 chainSelectionForBlock (a shorter candidate is not preferred)",
        phases=[a5, [0, 1, 2, 6, 7]], tip=t)  # fmt: skip
    deep = k + 2
    a7 = list(range(deep + 1))  # genuine 0..7
    b1 = branch(chain, 1, deep + 2, blocks[0].hash)  # 1'..8' after block 0: pool 8..15
    add("fork_beyond_k", _MODULE_3_8C,
        f"blocks 0-{deep} adopted, then a longer fork after block 0 (1'-{deep + 1}'): "
        f"a rollback of {deep} blocks, past k = {k}; the victim keeps block {deep}",
        deep + 1, b1, "reject", nmi, "header", ("NoMoreIntersection",),
        phases=[a7, [0, *range(deep + 1, deep + 1 + len(b1))]], tip=deep)  # fmt: skip
    # Pending M7.7.13 (VNODE-574): only the ChainSync client's checkValid
    # (Client.hs:1900-1933, validateEnvelope on the candidate) refuses the
    # repeat; ChainSel ignores a block already in the VolatileDB
    # (ChainSel.hs:436-438). See "Pending modules" in the module docstring.
    add("dup_header_repeat", _MODULE_3_8C,
        f"blocks 0-{t}, then block {t}'s header again", t + 1, [], "reject",
        f"{CSC}:1900-1933 checkValid; {HSH}:227-247 validateHeader; {HV}:377-380 "
        "validateEnvelope", "header",
        ("UnexpectedBlockNo",), phases=[[*a5, t]], holds=[[0, t + 1]], tip=t,
        pending=_PENDING_CHAIN_SYNC_HEADERS)  # fmt: skip
    add("dup_rollback_reserve", _MODULE_3_8C,
        f"blocks 0-{t}, a rollback to block 3, then blocks 4-{t} served again: nothing changes",
        t + 1, [], "accept", cs, phases=[a5, a5[:4], a5], tip=t)  # fmt: skip
    foreign_body_bytes = foreign.read_bytes()
    add("foreign_tx_ledger", _MODULE_3_8C,
        "the body of a preview block with a transaction, the header re-signed to name its "
        "hash and size: the transaction spends inputs the devnet never had", t,
        [with_body(chain, t, foreign_body_bytes, valid=False)], "reject",
        f"cardano-ledger {BBODY} bbodyTransition (LEDGERS)", "ledger",
        ("LedgersFailure",))  # fmt: skip
    seg = body_segments(foreign_body_bytes)
    dup_flags = b"".join([*seg[:3], cbor_encode([0, 0])])
    add("aligned_valid_flags_dup", _MODULE_7_7_9,
        "the foreign body with its IsValid indices [0, 0] (repeated), the header re-signed "
        "to name it: Haskell's lazy alignedValidFlags calls error (gap entry "
        "serialization.md, IsValid); a measurement", t,
        [with_body(chain, t, dup_flags, valid=False)], "observe", f"cardano-ledger {AVF}",
        "decode", ("AlignedValidFlagsError", "replicate takes a nonnegative integer argument"))  # fmt: skip

    # -- M7.3.5: equal-length forks, the Praos tiebreaker ----------------------
    # Each pool: the genuine prefix, then the one crafted block.
    tie = (
        f"{ABSTRACT}:376-385 preferCandidate (SelectView); {PCOMMON}:125-168 comparePraos; "
        f"{SHELLEY_CONFIG}:87-93 RestrictedVRFTiebreaker {VRF_TIEBREAK_MAX_DIST}; "
        f"{AFRAG}:186-203 preferAnchoredCandidate; {CHAINSEL}:780-781"
    )
    near_a, near_b = 6, 7  # slots 95 and 99, one block each after block 5
    far_a, far_b = t, 6  # slots 73 and 95, one block each after block 4
    hb = {i: R.decode_praos_header(blocks[i].header).body for i in (far_a, near_a, near_b)}
    out = {i: h.vrf_res.output for i, h in hb.items()}
    if not (0 < hb[near_b].slot_no - hb[near_a].slot_no <= VRF_TIEBREAK_MAX_DIST):
        raise ValueError("the near pair must be inside the VRF window")
    if not hb[far_b].slot_no - hb[far_a].slot_no > VRF_TIEBREAK_MAX_DIST:
        raise ValueError("the far pair must be outside the VRF window")
    if not (out[near_a] < out[near_b] and out[far_b] < out[far_a]):
        raise ValueError("the forks' VRF order is not the one the cases assume")
    b7 = moved(chain, near_b, near_a, blocks[near_a - 1].hash)  # pool 7
    gen6 = list(range(near_a + 1))  # genuine 0..6
    alt7 = [*range(near_a), near_a + 1]  # 0..5, then 7'
    add("tie_vrf_switch_lower", _MODULE_3_5,
        f"blocks 0-{near_a - 1} and block {near_b} as block {near_a} (slot {hb[near_b].slot_no}), "
        f"then blocks 0-{near_a} (block {near_a} at slot {hb[near_a].slot_no}): equal length, "
        f"{hb[near_b].slot_no - hb[near_a].slot_no} slots apart, block {near_a}'s VRF is lower: "
        "the victim switches", near_a + 1, [b7], "accept",
        tie + " ((False, _, True, LT): VRFTiebreak)",
        phases=[alt7, gen6], tip=near_a)  # fmt: skip
    add("tie_vrf_keep_lower", _MODULE_3_5,
        f"blocks 0-{near_a}, then blocks 0-{near_a - 1} and block {near_b} as block {near_a}: "
        f"block {near_a}'s VRF is lower, the victim keeps it", near_a + 1, [b7], "accept",
        tie + " ((False, _, True, GT): ShouldNotSwitch)",
        phases=[gen6, alt7], tip=near_a)  # fmt: skip
    b6 = moved(chain, far_b, far_a, blocks[far_a - 1].hash)  # pool 6
    gen5 = list(range(far_a + 1))  # genuine 0..5
    alt6 = [*range(far_a), far_a + 1]  # 0..4, then 6'
    gap = hb[far_b].slot_no - hb[far_a].slot_no
    add("tie_outside_window_keep_first", _MODULE_3_5,
        f"blocks 0-{far_a} (block {far_a} at slot {hb[far_a].slot_no}), then blocks 0-{far_a - 1} "
        f"and block {far_b} as block {far_a} (slot {hb[far_b].slot_no}): {gap} slots apart, no VRF "
        f"comparison, the victim keeps block {far_a} (an unrestricted tiebreaker would take "
        "the other, whose VRF is lower)", far_a + 1, [b6], "accept",
        tie + " ((False, _, False, _): ShouldNotSwitch EQ)",
        phases=[gen5, alt6], tip=far_a)  # fmt: skip
    add("tie_outside_window_keep_first_rev", _MODULE_3_5,
        f"blocks 0-{far_a - 1} and block {far_b} as block {far_a}, then blocks 0-{far_a}: "
        f"{gap} slots apart, the victim keeps the fork it saw first", far_a + 1, [b6], "accept",
        tie + " ((False, _, False, _): ShouldNotSwitch EQ)",
        phases=[alt6, gen5], tip=far_a + 1)  # fmt: skip
    hi = resigned(chain, t, mut("rs_ocert_n1"), valid=True)  # pool 6
    add("tie_same_slot_higher_issue_no", _MODULE_3_5,
        f"blocks 0-{t}, then blocks 0-{t - 1} and block {t} with its opcert issue number + 1: "
        "the same issuer and slot, the higher issue number wins; the victim switches",
        t + 1, [hi], "accept", tie + " ((True, LT, _, _): HigherOCert)",
        phases=[gen5, [*range(t), t + 1]], tip=t + 1)  # fmt: skip
    add("tie_same_slot_lower_issue_no", _MODULE_3_5,
        f"blocks 0-{t - 1} and block {t} with its opcert issue number + 1, then blocks 0-{t}: "
        "the lower issue number loses; the victim keeps the first", t + 1, [hi], "accept",
        tie + " ((True, GT, _, _): ShouldNotSwitch GT)",
        phases=[[*range(t), t + 1], gen5], tip=t + 1)  # fmt: skip

    # -- M7.3.13c: wrong-era blocks ------------------------------------------
    genuine_t = _genuine(blocks[t])
    add("wrong_era_header", _MODULE_3_13C,
        f"block {t}'s Conway header in a Babbage chain-sync envelope "
        f"([{BABBAGE_ERA_INDEX}, tag24(header)])", t,
        [dataclasses.replace(genuine_t, valid=False, header_era=BABBAGE_ERA_INDEX)], "reject",
        f"{HFC_LEDGER}:391-404 additionalEnvelopeChecks", "header",
        ("HardForkEnvelopeErrWrongEra",))  # fmt: skip
    add("wrong_era_block", _MODULE_3_13C,
        f"block {t}'s header as is, its block tagged Babbage on the wire "
        f"([{BABBAGE_DISK_TAG}, block])", t, [retagged(genuine_t, BABBAGE_DISK_TAG)], "reject",
        f"{HFC_BLOCK}:62-71 blockMatchesHeader; {BFC}:52-57", "fetch",
        ("BlockFetchProtocolFailureInvalidBody",))  # fmt: skip

    return {
        "what": (
            "the prepared-chain injector's cases (M7.3.8c; M7.3.8, M7.3.8h, M7.3.9b(b), "
            "M7.3.13c, M7.3.5): the first blocks of the M7.0.11c re-signing chain, then each case's "
            "crafted blocks, re-signed with the chain's throwaway pool keys; a case's pending "
            "names the module whose landing makes its rejection must-pass for vibe"
        ),
        "generator": "python -m vibe.tools.conformance.injector_cases",
        "fixture": str(chain_dir.relative_to(REPO)),
        "fixture_meta_sha256": hashlib.sha256(
            (chain_dir / "chain.meta.json").read_bytes()
        ).hexdigest(),
        "foreign_body_sha256": hashlib.sha256(foreign.read_bytes()).hexdigest(),
        "network_magic": magic,
        "max_block_header_size": max_bh,
        "max_block_body_size": max_bb,
        "target_block": t,
        "chain": [_genuine(b).record() for b in blocks[:CHAIN_LEN]],
        "cases": cases,
        "not_constructible": NOT_CONSTRUCTIBLE,
    }


def render(doc: dict[str, Any]) -> str:
    return json.dumps(doc, indent=1, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m vibe.tools.conformance.injector_cases")
    ap.add_argument("--check", action="store_true", help="rebuild and compare, write nothing")
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args(argv)
    text = render(build())
    if a.check:
        same = a.out.is_file() and a.out.read_text() == text
        print("cases.json is current" if same else f"{a.out} differs from a rebuild")
        return 0 if same else 1
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(text)
    print(f"wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
