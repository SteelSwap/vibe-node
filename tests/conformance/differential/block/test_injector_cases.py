"""The crafted-header injector's mutants (M7.3.8, M7.3.9b(b); VNODE-645, 646, 683), Docker-free.

``tests/conformance/vectors/injector/cases.json`` is what the devnet battery
step serves to a live Haskell node (``vibe.tools.devnet.injector``). It is
built by ``vibe.tools.conformance.injector_cases`` from the M7.0.11c
re-signing chain and its throwaway keys. These tests check the mutants
themselves, before any node sees them:

* the frozen file is a rebuild, byte for byte, and its prefix is the chain's;
* every crafted header but the truncated one decodes, and its KES signature
  verifies at its period (the opcert-period mutant excepted, as Haskell's
  ``KESBeforeStartOCERT`` comes before the signature), so only the field
  under test is wrong;
* each mutant differs from the honest header in exactly the fields it names;
* the size, VRF, opcert and body facts each case depends on hold (the header
  one past ``maxBlockHeaderSize``, the foreign VRF output that its proof does
  not give, a VRF key no pool registers, the counter going up then back);
* where Haskell's frozen e7 ``apply_block`` verdicts class the same kind at
  the same block, the expectation is that class (the body hash excepted: the
  live block-fetch client refuses it before BBODY).
"""

from __future__ import annotations

import functools
import hashlib
import json

import pytest

from vibe.cardano.consensus.protocol.leader import mk_input_vrf
from vibe.cardano.crypto.kes import kes_verify
from vibe.cardano.crypto.ocert import verify_ocert_cold_sig
from vibe.cardano.crypto.vrf import vrf_verify
from vibe.cardano.protocol.praos.header import signable_representation
from vibe.tools.conformance import injector_cases as C
from vibe.tools.conformance import resign as R
from vibe.tools.devnet.injector import CaseFile

pytestmark = pytest.mark.conformance

FIELDS = ("block_no", "slot_no", "prev_hash", "issuer_vk", "vrf_vk", "vrf_res", "body_size",
          "body_hash", "ocert", "prot_ver")  # fmt: skip

#: The header-body fields each single-block mutant changes (block 5 against its honest forge).
CHANGED: dict[str, set[str]] = {
    "rs_pv_minor": {"prot_ver"},
    "rs_ocert_n1": {"ocert"},
    "rs_block_no": {"block_no"},
    "rs_slot_parent": {"slot_no", "vrf_res"},
    "rs_prev_hash": {"prev_hash"},
    "rs_header_size": {"vrf_res"},
    "rs_block_size": {"body_size"},
    "rs_body_hash": {"body_hash"},
    "rs_body_size": {"body_size"},
    "rs_vrf_output_foreign": {"vrf_res"},
    "rs_ocert_n2": {"ocert"},
    "rs_vrf_key_unregistered": {"vrf_vk", "vrf_res"},
    "rs_ocert_unsigned": {"ocert"},
    "rs_ocert_period": {"ocert"},
    "rs_issuer_unregistered": {"issuer_vk", "vrf_vk", "vrf_res", "ocert"},
    "rs_slot_stale_vrf": {"slot_no"},
    "rs_vrf_vk_other": {"vrf_vk"},
}


@functools.cache
def _chain() -> R.ResignChain:
    return R.ResignChain(C.CHAIN)


@functools.cache
def _doc() -> dict:
    return json.loads(C.OUT.read_text())


@functools.cache
def _cf() -> CaseFile:
    return CaseFile.load(C.OUT)


def _hdr(raw: bytes):
    return R.decode_praos_header(raw)


def _crafted(name: str):
    return [b for b in _cf().cases[name].blocks if b.hash not in {g.hash for g in _genuine()}]


def _genuine():
    return [_cf().cases["control"].blocks[i] for i in range(C.TARGET + 1)]


def test_frozen_cases_are_a_rebuild() -> None:
    assert C.render(C.build()) == C.OUT.read_text()


def test_prefix_is_the_chains_and_every_case_is_listed() -> None:
    chain = _chain()
    for i, b in enumerate(_genuine()):
        assert b.raw == chain.blocks[i].raw and b.hash == chain.blocks[i].hash
    assert set(_cf().cases) == set(CHANGED) | {"control", "body_swap", "kes_sig_truncated",
                                               "ocert_counter_minus1"}  # fmt: skip
    assert [n["aims_at"] for n in _doc()["not_constructible"]] == ["KESAfterEndOCERT"]


def test_every_crafted_header_is_validly_signed() -> None:
    spkp = _chain().signer.slots_per_kes_period
    checked = 0
    for name, case in _cf().cases.items():
        for b in _crafted(name):
            if name == "kes_sig_truncated":
                continue
            h = _hdr(b.header)
            t = h.body.slot_no // spkp - h.body.ocert.kes_period
            if t < 0:
                assert name == "rs_ocert_period"
                continue
            msg = signable_representation(h.body)
            assert kes_verify(h.body.ocert.vk_hot, R.CARDANO_KES_DEPTH, t, h.sig, msg), name
            checked += 1
    # No new header: control, body_swap; not signed: the truncated one and the opcert-period one;
    # two new headers: ocert_counter_minus1.
    assert checked == len(_cf().cases) - 3


@pytest.mark.parametrize("name", sorted(CHANGED))
def test_each_mutant_changes_only_its_fields(name: str) -> None:
    (b,) = _crafted(name)
    new = _hdr(b.header).body
    old = _hdr(_chain().blocks[C.TARGET].header).body
    diff = {f for f in FIELDS if getattr(new, f) != getattr(old, f)}
    assert diff == CHANGED[name]


def test_truncated_kes_signature() -> None:
    (b,) = _crafted("kes_sig_truncated")
    honest = _chain().blocks[C.TARGET].header
    assert b.header_size == len(honest) - 1
    assert b.header[:-450] == honest[:-451] and b.header[-450:-447] == b"\x59\x01\xbf"
    assert b.header[-447:] == honest[-448:-1]
    with pytest.raises(Exception):  # vibe's decodeFixedSized refuses it too
        _hdr(b.header)


def test_size_cases() -> None:
    doc = _doc()
    max_bh, max_bb = doc["max_block_header_size"], doc["max_block_body_size"]
    for name, case in _cf().cases.items():
        for b in case.blocks:
            assert (b.header_size > max_bh) == (name == "rs_header_size" and not b.valid), name
    (hs,) = _crafted("rs_header_size")
    v = _hdr(hs.header).body.vrf_res
    honest = _hdr(_chain().blocks[C.TARGET].header).body.vrf_res
    assert v.proof == honest.proof and v.output[:64] == honest.output and len(v.output) > 64
    (bs,) = _crafted("rs_block_size")
    assert _hdr(bs.header).body.body_size == max_bb + 1


def test_vrf_cases() -> None:
    chain = _chain()
    slot = chain.blocks[C.TARGET].slot
    alpha = mk_input_vrf(slot, chain.nonce_at(slot))
    (fo,) = _crafted("rs_vrf_output_foreign")
    body = _hdr(fo.header).body
    out = vrf_verify(body.vrf_vk, body.vrf_res.proof, alpha)
    assert (
        out is not None and out != body.vrf_res.output
    )  # verifyCertified: Nothing to Just mismatch
    (uk,) = _crafted("rs_vrf_key_unregistered")
    body = _hdr(uk.header).body
    assert vrf_verify(body.vrf_vk, body.vrf_res.proof, alpha) == body.vrf_res.output
    assert body.vrf_vk not in {p.vrf_vk for p in chain.signer.pools.values()}
    assert body.issuer_vk == _hdr(chain.blocks[C.TARGET].header).body.issuer_vk


def test_counter_goes_up_then_back() -> None:
    raised, back = _crafted("ocert_counter_minus1")
    h4, h5 = _hdr(raised.header).body, _hdr(back.header).body
    o4 = _hdr(_chain().blocks[C.TARGET - 1].header).body
    assert raised.valid and not back.valid
    assert h4.ocert.n == o4.ocert.n + 1 and h5.ocert.n == o4.ocert.n
    assert verify_ocert_cold_sig(bytes(h4.issuer_vk), h4.ocert)
    assert h5.prev_hash == raised.hash and h4.issuer_vk == h5.issuer_vk


def test_body_swap_keeps_the_header() -> None:
    (sw,) = _crafted("body_swap") or [_cf().cases["body_swap"].blocks[-1]]
    g = _chain().blocks[C.TARGET]
    assert sw.header == g.header and sw.hash == g.hash
    assert sw.raw[g.header_offset + g.header_size :] == C.FOREIGN_BODY.read_bytes() != g.body
    assert hashlib.sha256(C.FOREIGN_BODY.read_bytes()).hexdigest() == _doc()["foreign_body_sha256"]


def test_expectations_follow_haskells_frozen_verdicts() -> None:
    offline = C.offline_classes()
    seen = 0
    for name, case in _cf().cases.items():
        if name not in offline:
            continue
        seen += 1
        if case.verdict == "accept":
            assert offline[name] == "accepted", name
        elif name == "rs_body_hash":
            # apply_block runs BBODY; the live block-fetch client refuses the body first.
            assert offline[name] == "InvalidBodyHashBBODY"
            assert case.needles == ("BlockFetchProtocolFailureInvalidBody",)
        else:
            assert case.needles == (offline[name],), name
    assert seen == 12
