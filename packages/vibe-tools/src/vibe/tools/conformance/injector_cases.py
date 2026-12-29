"""The crafted-header injector's cases: re-signed mutants of the M7.0.11c chain (M7.3.8, M7.3.9b(b)).

:mod:`vibe.tools.devnet.injector` serves these to a live Haskell node over
N2N chain-sync and block-fetch. Each case is the first blocks of the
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
* Not constructible here: a KES period past ``maxKESEvolutions``
  (``KESAfterEndOCERT``). The chain's every slot is in KES period 0
  (``slotsPerKESPeriod`` 129,600, the chain ends near slot 2,000) and an
  opcert's start period is at least 0, so ``kp < c0 + 60`` always holds.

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
from vibe.tools.devnet.injector import cbor_decode, cbor_encode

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
_MODULE_3_8 = ("M7.3.8", ["CPH-2", "CPH-15", "BHFC-M3", "VNODE-645"])
_MODULE_3_8_BODY = ("M7.3.8", ["CPH-2", "CPH-15", "BHFC-M3", "VNODE-646"])
_MODULE_3_9 = ("M7.3.9", ["VNODE-683"])

HV = "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HeaderValidation.hs"
EC = "ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Protocol/EnvelopeChecks.hs"
PRAOS = (
    "ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/"
    "Ouroboros/Consensus/Protocol/Praos.hs"
)
BFC = "ouroboros-network/lib/Ouroboros/Network/BlockFetch/Client.hs"
BBODY = "eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Bbody.hs"

NOT_CONSTRUCTIBLE = [
    {
        "name": "kes_period_past_max",
        "module": "M7.3.9",
        "aims_at": "KESAfterEndOCERT",
        "reason": (
            "every slot of the chain is in KES period 0 (slotsPerKESPeriod 129600, "
            "maxKESEvolutions 60) and an opcert's start period is at least 0, so "
            "kp < c0 + maxKESEvo always holds (Praos.hs doValidateKESSignature); it "
            "needs a chain at least 60 KES periods past an opcert's start"
        ),
    }
]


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

    @property
    def header(self) -> bytes:
        return self.raw[self.header_offset : self.header_offset + self.header_size]

    def record(self) -> dict[str, Any]:
        """The ``cases.json`` entry: the fields :class:`vibe.tools.devnet.injector.Block` reads."""
        body, _ = cbor_decode(self.header)
        return {
            "raw": self.raw.hex(),
            "header_offset": self.header_offset,
            "header_size": self.header_size,
            "hash": hashlib.blake2b(self.header, digest_size=32).hexdigest(),
            "block_no": body[0][0],
            "slot": body[0][1],
            "valid": self.valid,
        }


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


def header_size_pad(chain: R.ResignChain, index: int, max_bh: int) -> int:
    """The VRF-output padding that makes block ``index``'s header just over ``max_bh`` bytes."""
    pad = max_bh + 1 - chain.blocks[index].header_size
    while True:
        c = resigned(chain, index, _padded_output(pad), valid=False)
        if c.header_size > max_bh:
            return pad
        pad += 1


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
    ) -> None:
        expect: dict[str, Any] = {"verdict": verdict}
        if verdict == "reject":
            expect.update(stage=stage, needles=list(needles))
        cases.append(
            {
                "name": name,
                "module": mod[0],
                "findings": mod[1],
                "what": what,
                "prefix": prefix,
                "blocks": [c.record() for c in crafted],
                "expect": expect,
                "haskell": haskell,
            }
        )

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

    return {
        "what": (
            "the crafted-header injector's cases (M7.3.8, M7.3.9b(b)): the first blocks of the "
            "M7.0.11c re-signing chain, then each case's crafted blocks, re-signed with the "
            "chain's throwaway pool keys"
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
        "chain": [_genuine(b).record() for b in blocks[: t + 1]],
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
