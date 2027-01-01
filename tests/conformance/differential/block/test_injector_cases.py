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
  live block-fetch client refuses it before BBODY);
* M7.3.8h's cases are what they claim: one bit of the KES signature, the
  ``rs_slot`` re-sign Haskell classes ``VRFLeaderValueTooBig``, and a valid
  block 6 on top of ``rs_body_size``'s invalid block 5;
* M7.3.9d's live ``kes_period_past_max``, built by the injector's
  ``live-cases`` on this chain with short KES knobs, is refused by vibe's
  ``do_validate_kes_signature`` with the ``KESAfterEndOCERT`` Haskell's
  ``doValidateKESSignature`` gives (Praos.hs:637), before any signature.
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
    from vibe.tools.devnet.injector import Block

    return [Block.of_json(b) for b in _doc()["chain"]]


#: The prepared-chain cases (M7.3.8c, M7.3.13c, the IsValid measurement).
PREPARED = {
    "fork_switch_depth3",
    "fork_shorter_depth3",
    "fork_beyond_k",
    "dup_header_repeat",
    "dup_rollback_reserve",
    "foreign_tx_ledger",
    "aligned_valid_flags_dup",
    "wrong_era_header",
    "wrong_era_block",
}

#: M7.3.8h's cases for the ChainSync client's checks (VNODE-804, M7.7.13's acceptance).
CLIENT = {"kes_sig_bitflip", "leader_value_too_big", "known_invalid_header"}

#: The M7.3.5 equal-length forks (the Praos tiebreaker, VNODE-554).
TIES = {
    "tie_vrf_switch_lower",
    "tie_vrf_keep_lower",
    "tie_outside_window_keep_first",
    "tie_outside_window_keep_first_rev",
    "tie_same_slot_higher_issue_no",
    "tie_same_slot_lower_issue_no",
}


def test_frozen_cases_are_a_rebuild() -> None:
    assert C.render(C.build()) == C.OUT.read_text()


def test_prefix_is_the_chains_and_every_case_is_listed() -> None:
    chain = _chain()
    for i, b in enumerate(_genuine()):
        assert b.raw == chain.blocks[i].raw and b.hash == chain.blocks[i].hash
    assert len(_genuine()) == C.CHAIN_LEN
    assert set(_cf().cases) == set(CHANGED) | PREPARED | TIES | CLIENT | {"control", "body_swap",
                                                          "kes_sig_truncated",
                                                          "ocert_counter_minus1"}  # fmt: skip
    # KESAfterEndOCERT left the list in M7.3.9d: kes_period_past_max is a live
    # case (test_kes_end_case_is_vibes_kes_after_end below).
    assert _doc()["not_constructible"] == []


def test_every_crafted_header_is_validly_signed() -> None:
    spkp = _chain().signer.slots_per_kes_period
    checked = 0
    none = set()
    for name, case in _cf().cases.items():
        if not _crafted(name):
            none.add(name)
        for b in _crafted(name):
            if name == "kes_sig_truncated":
                continue
            h = _hdr(b.header)
            t = h.body.slot_no // spkp - h.body.ocert.kes_period
            if t < 0:
                assert name == "rs_ocert_period"
                continue
            msg = signable_representation(h.body)
            ok = kes_verify(h.body.ocert.vk_hot, R.CARDANO_KES_DEPTH, t, h.sig, msg)
            assert ok == (name != "kes_sig_bitflip"), name
            checked += 1
    # No new header: control, the duplicates, the wrong-era cases (body_swap's header is the
    # genuine one). Signed: each CHANGED mutant but rs_ocert_period (KESBeforeStartOCERT comes
    # before the signature), ocert_counter_minus1's two, the forks' branches (4, 2 and 8)
    # the two body cases, the six ties' one fork block each, and M7.3.8h's leader case
    # and known-invalid pair; the truncated signature is skipped, the flipped one fails.
    assert none == {"control", "dup_header_repeat", "dup_rollback_reserve", "wrong_era_header",
                    "wrong_era_block", "body_swap"}  # fmt: skip
    assert checked == (len(CHANGED) - 1) + 2 + (4 + 2 + 8) + 2 + len(TIES) + 1 + 1 + 2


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


def test_flipped_kes_signature_is_one_bit_of_a_whole_signature() -> None:
    (b,) = _crafted("kes_sig_bitflip")
    g = _chain().blocks[C.TARGET]
    honest = g.header
    assert b.header_size == len(honest) and not b.valid
    diff = [i for i, (x, y) in enumerate(zip(b.header, honest)) if x != y]
    assert diff == [len(honest) - 448] and b.header[diff[0]] ^ honest[diff[0]] == 0x80
    assert _hdr(b.header).body == _hdr(honest).body  # the signed part is untouched
    assert b.raw[b.header_offset + b.header_size :] == g.raw[g.header_offset + g.header_size :]


def test_leader_value_case_is_rs_slot_which_haskell_classes_leader_value_too_big() -> None:
    (b,) = _crafted("leader_value_too_big")
    chain = _chain()
    want = C.resigned(chain, C.TARGET, R.MUTATIONS["rs_slot"].apply, valid=False)
    assert b.raw == want.raw
    h, g = _hdr(b.header).body, _hdr(chain.blocks[C.TARGET].header).body
    assert h.slot_no == g.slot_no + 1 and h.issuer_vk == g.issuer_vk
    alpha = mk_input_vrf(h.slot_no, chain.nonce_at(h.slot_no))
    assert vrf_verify(h.vrf_vk, h.vrf_res.proof, alpha) == h.vrf_res.output  # a correct proof
    assert C.offline_classes()["rs_slot"] == "VRFLeaderValueTooBig"
    assert _cf().cases["leader_value_too_big"].needles == ("VRFLeaderValueTooBig",)


def test_known_invalid_header_is_block_6_on_the_ledger_invalid_block_5() -> None:
    case = _cf().cases["known_invalid_header"]
    bad, on_bad = _crafted("known_invalid_header")
    (body_size,) = _crafted("rs_body_size")
    assert bad.raw == body_size.raw and not bad.valid and not on_bad.valid
    chain = _chain()
    g6 = chain.blocks[C.TARGET + 1]
    h, o = _hdr(on_bad.header).body, _hdr(g6.header).body
    assert h.prev_hash == bad.hash and h.block_no == C.TARGET + 1
    assert {f for f in FIELDS if getattr(h, f) != getattr(o, f)} == {"prev_hash"}
    assert (
        on_bad.raw[on_bad.header_offset + on_bad.header_size :]
        == (g6.raw[g6.header_offset + g6.header_size :])
    )
    # block 5 waits for block 4's fetch (the default), block 6 for block 5's
    assert case.holds == frozenset({(0, C.TARGET), (0, C.TARGET + 1)})
    assert case.expect_tip == case.blocks[C.TARGET - 1] and case.pending == "M7.7.13"
    assert case.disconnect == '"exception":"InvalidBlock'
    assert case.needles == (case.disconnect, "WrongBlockBodySizeBBODY")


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


# ---------------------------------------------------------------------------
# M7.3.8c: the prepared chains
# ---------------------------------------------------------------------------


def _pool(name: str):
    return _cf().cases[name].blocks


@pytest.mark.parametrize(
    ("name", "fork_after", "length"),
    [("fork_switch_depth3", 2, 4), ("fork_shorter_depth3", 2, 2), ("fork_beyond_k", 0, 8)],
)
def test_each_fork_is_a_chain_of_resigned_blocks(name: str, fork_after: int, length: int) -> None:
    case = _cf().cases[name]
    first, second = case.phases
    genuine = _genuine()
    assert [case.blocks[i].hash for i in first] == [g.hash for g in genuine[: len(first)]]
    fork = [case.blocks[i] for i in second[fork_after + 1 :]]
    assert second[: fork_after + 1] == first[: fork_after + 1] and len(fork) == length
    prev = genuine[fork_after].hash
    for b in fork:
        h = _hdr(b.header).body
        g = genuine[b.block_no]
        assert h.prev_hash == prev and b.hash != g.hash
        assert (b.slot, h.issuer_vk, h.ocert) == (g.slot, _hdr(g.header).body.issuer_vk,
                                                  _hdr(g.header).body.ocert)  # fmt: skip
        prev = b.hash
    k = json.loads((C.CHAIN / "env/shelley-genesis.json").read_text())["securityParam"]
    depth = len(first) - 1 - fork_after
    assert (depth > k) == (name == "fork_beyond_k")
    longer = fork[-1].block_no > case.blocks[first[-1]].block_no
    assert longer == (name != "fork_shorter_depth3")
    want = case.served_tip if name == "fork_switch_depth3" else case.blocks[first[-1]]
    assert case.expect_tip == want


@pytest.mark.parametrize("name", sorted(TIES))
def test_each_tie_is_two_equal_length_forks_whose_order_vibe_agrees_on(name: str) -> None:
    """Two one-block forks of the same length after a common parent.

    The expected tip is the one Haskell's ``comparePraos`` under
    ``RestrictedVRFTiebreaker 5`` keeps (vibe's port, replayed on Haskell-computed
    vectors in test_chain_order_vectors.py, agrees).
    """
    from vibe.cardano.consensus.protocol.abstract import ShouldSwitch
    from vibe.cardano.consensus.protocol.praos_common import (
        PraosTiebreakerView,
        RestrictedVRFTiebreaker,
        compare_praos,
    )

    case = _cf().cases[name]
    first, second = case.phases
    genuine = _genuine()
    assert len(first) == len(second) and first[:-1] == second[:-1]
    ours, cand = case.blocks[first[-1]], case.blocks[second[-1]]
    assert ours.block_no == cand.block_no == len(first) - 1
    parent = genuine[len(first) - 2].hash
    for b in (ours, cand):
        h = _hdr(b.header).body
        assert h.prev_hash == parent and h.block_no == b.block_no

    def view(b) -> PraosTiebreakerView:
        h = _hdr(b.header).body
        return PraosTiebreakerView(
            ptv_slot_no=h.slot_no,
            ptv_issuer=h.issuer_vk,
            ptv_issue_no=h.ocert.n,
            ptv_tie_break_vrf=h.vrf_res.output,
        )

    switch = compare_praos(
        RestrictedVRFTiebreaker(C.VRF_TIEBREAK_MAX_DIST), view(ours), view(cand)
    )
    kept = cand if isinstance(switch, ShouldSwitch) else ours
    assert case.expect_tip == kept
    assert (kept is cand) == name.endswith(("switch_lower", "higher_issue_no"))
    dist = abs(ours.slot - cand.slot)
    if "_vrf_" in name:
        assert 0 < dist <= C.VRF_TIEBREAK_MAX_DIST
    elif "outside_window" in name:
        assert dist > C.VRF_TIEBREAK_MAX_DIST
    else:
        assert dist == 0 and view(ours).ptv_issuer == view(cand).ptv_issuer


def test_the_duplicates_repeat_genuine_blocks() -> None:
    dup = _cf().cases["dup_header_repeat"]
    assert dup.phases == ((0, 1, 2, 3, 4, 5, 5),) and (0, 6) in dup.holds
    rr = _cf().cases["dup_rollback_reserve"]
    assert [len(p) for p in rr.phases] == [6, 4, 6] and rr.expect_tip == rr.served_tip


def _segments(b) -> list[bytes]:
    return C.body_segments(b.raw[b.header_offset + b.header_size :])


@pytest.mark.parametrize("name", ["foreign_tx_ledger", "aligned_valid_flags_dup"])
def test_a_body_case_names_its_body_hash_and_size(name: str) -> None:
    from vibe.cardano.ledger.eras.alonzo.block_body import hash_alonzo_seg_wits

    (b,) = _crafted(name)
    h = _hdr(b.header).body
    seg = _segments(b)
    assert h.body_hash == hash_alonzo_seg_wits(*seg)
    assert h.body_size == sum(map(len, seg))
    foreign = C.body_segments(C.FOREIGN_BODY.read_bytes())
    assert seg[:3] == foreign[:3]
    assert (seg[3] == foreign[3]) == (name == "foreign_tx_ledger")


def test_the_repeated_is_valid_index_is_vibes_aligned_valid_flags_error() -> None:
    """The block decodes; its transactions fail to align (vibe's port of the lazy
    ``alignedValidFlags``, gap entry serialization.md "IsValid").
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.ledger.eras import block as lb
    from vibe.cardano.ledger.eras.alonzo.block_body import AlignedValidFlagsError
    from vibe.cardano.serialization.cardano_block import decode_disk_block_bytes

    (b,) = _crafted("aligned_valid_flags_dup")
    assert _segments(b)[3] == bytes.fromhex("820000")
    env = decode_disk_block_bytes(b.raw)
    blk = decode_full(
        lb.era_version("Conway"), "Block", lambda d: lb.decode_block(d, "Conway"), env.raw
    )
    with pytest.raises(AlignedValidFlagsError):
        blk.block_body.txs()


def test_the_wrong_era_cases_change_only_the_era() -> None:
    g = _genuine()[C.TARGET]
    (we,) = [b for b in _pool("wrong_era_header") if not b.valid]
    assert (we.raw, we.header_era) == (g.raw, 5)
    (wb,) = [b for b in _pool("wrong_era_block") if not b.valid]
    assert wb.header_era == 6 and wb.raw[:2] == bytes([0x82, C.BABBAGE_DISK_TAG])
    assert wb.raw[2:] == g.raw[2:] and wb.hash == g.hash


def test_kes_end_case_is_vibes_kes_after_end(tmp_path) -> None:
    """kes_period_past_max (M7.3.9d), built on this chain as the live step
    builds it on its 80-slot one: 500 slots a KES period and 4 evolutions put
    period 4 at slot 2000, the chain's chain_slots. vibe's port of
    ``doValidateKESSignature`` (Praos.hs:634-671) refuses the crafted header
    with ``KESAfterEndOCERT kp c0 maxKESEvo`` = (4, 0, 4), the window check
    (Praos.hs:637) coming before the opcert and KES signatures it leaves stale.
    """
    import shutil

    from vibe.cardano.consensus.protocol import praos as P
    from vibe.cardano.consensus.shelley.block import protocol_header_view
    from vibe.tools.devnet import injector as I

    d = tmp_path / "chain"
    shutil.copytree(C.CHAIN / "immutable", d / "immutable")
    shutil.copytree(C.CHAIN / "env", d / "env")
    sg = json.loads((d / "env/shelley-genesis.json").read_text())
    sg.update(slotsPerKESPeriod=500, maxKESEvolutions=4)
    (d / "env/shelley-genesis.json").write_text(json.dumps(sg))
    (d / "chain.json").write_text(json.dumps({"chain_slots": 2000}))
    row = I.live_case_file(d)["cases"][-1]
    assert row["name"] == "kes_period_past_max"
    crafted = I.Block.of_json(row["blocks"][0])
    view = protocol_header_view(R.decode_praos_header(crafted.header))
    assert view.hv_slot_no == 2000 and view.hv_ocert.kes_period == 0
    with pytest.raises(P.KESAfterEndOCERT) as err:
        P.do_validate_kes_signature(4, 500, {}, {}, view)
    assert err.value == P.KESAfterEndOCERT(4, 0, 4)
    # The honest header it copies passes the window at its own slot (period 3).
    honest = protocol_header_view(R.decode_praos_header(_chain().blocks[-1].header))
    assert honest.hv_slot_no // 500 == 3
