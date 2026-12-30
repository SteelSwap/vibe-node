"""Decode-edge probes against the ledger oracle's decode op (module m7.0.8c, audit gap G3).

The cases (``tests/conformance/vectors/oracle-decode/edges/cases.jsonl.gz``,
:mod:`vibe.tools.oracle.decode_edge_vectors`) are the four G3 probes (redeemer
record length, wire-113; address header and network nibble, wire-104; nested
duplicate metadata keys, wire-109; a tag-258 IsValid set, blocks-body-12) and the
generic structural sweep of the audit's section 4.1 over every corpus kind
Haskell accepted, with and without re-signing, and the hard-fork envelope's era
index and edits. Both directions are checked: vibe accepting what Haskell
refuses, and vibe refusing what Haskell accepts (a chain split once a Haskell
pool forges the bytes).

What runs now:

* the committed inputs are the generator's, byte for byte (Antithesis
  determinism: a case depends only on the seed, the committed corpus and the
  vendored goldens), and the manifest names them;
* the re-signing reproduces every signable base exactly (Ed25519 is
  deterministic, so the key map and the signing are the generator's);
* each probe has the shape its name says.

What waits for the freeze (``require_frozen``): vibe's verdict on every request
against the pinned oracle's (``answers.jsonl.gz``). The freezing PR deletes the
``require_frozen`` call (the gate then reads the file directly) and registers
each disagreement it finds as a strict xfail with a gap entry.

Haskell sites: Alonzo ``TxWits.hs:569-614`` (redeemers), cardano-ledger-core
``Address.hs:459-475, 554-561, 655-700, 919-955`` (addresses and account
addresses), ``Metadata.hs:154-215`` (metadata), Alonzo
``BlockBody/Internal.hs:214-255`` (the IsValid segment), ouroboros-consensus
``SerialiseNodeToClient.hs:362-385`` (the ``GenTx`` envelope at
``CardanoNodeToClientVersion19``); paths under ``vendor/`` at the pinned commits.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from collections import defaultdict
from pathlib import Path

import pytest

from vibe.tools.conformance.divergences import require_frozen
from vibe.tools.conformance.mutations import encode, parse
from vibe.tools.oracle import decode_edge_vectors as dev

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[2]
CASES = dev.load_cases()
MANIFEST = json.loads(dev.MANIFEST.read_text())
BY_ID = {r["id"]: r for r in CASES}


def _chunks() -> dict[str, list[dict]]:
    """Cases per comparison test: one per group, the structural sweep one per kind."""
    out: dict[str, list[dict]] = defaultdict(list)
    for r in CASES:
        key = f"structural/{r['base']}" if r["group"] == "structural" else r["group"]
        out[key].append(r)
    return dict(out)


CHUNKS = _chunks()


# ---------------------------------------------------------------------------
# The inputs
# ---------------------------------------------------------------------------


def test_the_inputs_are_the_generators() -> None:
    """Rebuilding gives the committed cases byte for byte, and the manifest's counts."""
    rows, manifest = dev.build()
    assert dev.gzip_jsonl(rows) == dev.CASES.read_bytes()
    manifest["cases_sha256"] = MANIFEST["cases_sha256"]
    assert manifest == MANIFEST


def test_the_manifest_names_the_cases() -> None:
    assert hashlib.sha256(dev.CASES.read_bytes()).hexdigest() == MANIFEST["cases_sha256"]
    assert MANIFEST["cases"] == len(CASES) == len(BY_ID)
    assert MANIFEST["requests"] == sum(len(dev.requests_of(r)) for r in CASES)
    assert set(MANIFEST["by_group"]) == set(dev.GROUPS)
    for path, sha in MANIFEST["sources"].items():
        assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == sha, path


def test_every_accepted_corpus_kind_is_swept() -> None:
    """Each kind Haskell accepted (its frozen ``applyTx`` stages) has structural cases."""
    stages = {
        pv: {
            v["n"]: v["stage"]
            for v in map(json.loads, gzip.open(dev.CORPUS / pv / "verdicts.jsonl.gz", "rt"))
        }
        for pv in ("pv10", "pv11")
    }
    for kind, n in MANIFEST["accepted_kinds"].items():
        assert "accepted" in (stages["pv10"][n], stages["pv11"][n]), kind
        assert any(r["base"] == kind for r in CHUNKS[f"structural/{kind}"])
    assert len(MANIFEST["accepted_kinds"]) == len({k for k in MANIFEST["structural_selection"]})


def test_resigning_reproduces_every_signable_base() -> None:
    signable = [k for k, s in MANIFEST["structural_selection"].items() if s["signable"]]
    assert len(signable) >= 80
    for kind in signable:
        base = dev._base(kind)
        assert dev.resign(base) == base, kind


def test_resigned_cases_carry_valid_signatures() -> None:
    """A re-signed case's vkey witnesses sign its own body (``txIdTx``), for the first 300."""
    from vibe.cardano.crypto.dsign import ed25519_verify

    rows = [r for r in CASES if r["resigned"] and r["group"] == "structural"][:300]
    assert len(rows) == 300
    for r in rows:
        top = parse(bytes.fromhex(r["cbor"]))
        txid = hashlib.blake2b(encode(top.children[0]), digest_size=32).digest()
        vk = next(v for k, v in top.children[1].pairs() if k.major == 0 and k.arg == 0)
        for w in (vk.children[0] if vk.major == 6 else vk).children:
            assert ed25519_verify(w.children[0].payload, txid, w.children[1].payload), r["id"]


def test_redeemer_probes_have_their_record_lengths() -> None:
    for r in CHUNKS["redeemer"]:
        label = r["id"].removeprefix("redeemer/")
        wits = parse(bytes.fromhex(r["cbor"])).children[1]
        red = next(v for k, v in wits.pairs() if k.arg == 5)
        if label.startswith("list_entry_len_"):
            assert len(red.children[0].children) == int(label.rsplit("_", 1)[1]), label
        if label in ("map_key_len_1", "map_key_len_3"):
            assert len(red.children[0].children) == int(label[-1]), label
        if label in ("map_value_len_1", "map_value_len_3"):
            assert len(red.children[1].children) == int(label[-1]), label


def test_address_probes_cover_every_header_byte() -> None:
    headers: dict[str, set[int]] = defaultdict(set)
    for r in CHUNKS["address"]:
        _, site, which = r["id"].split("/")
        headers[site].add(int(which.split("_")[1], 16))
    for site in ("output_legacy", "output_map", "withdrawal"):
        assert headers[site] == set(range(256)), site
    for site in (
        "collateral_return",
        "pool_reward_account",
        "proposal_return",
        "treasury_withdrawal",
    ):
        assert headers[site] == set(range(16)), site


def test_isvalid_probes_tag_the_segment() -> None:
    rows = [r for r in CHUNKS["isvalid"] if r["id"].endswith("/tag258_first")]
    assert len(rows) == 6  # every Alonzo-and-later base block
    for r in rows:
        blk = parse(bytes.fromhex(r["cbor"]))
        seg = blk.children[4]
        assert (seg.major, seg.arg) == (6, 258), r["id"]


def test_every_tx_case_is_also_asked_as_a_gentx() -> None:
    for r in CASES:
        names = [n for n, _ in dev.requests_of(r)]
        if r["kind"] == "tx":
            assert names == ["tx", "n2c-gentx"], r["id"]
        else:
            assert names == [r["kind"]], r["id"]


# ---------------------------------------------------------------------------
# vibe against Haskell (pending the freeze)
# ---------------------------------------------------------------------------


def vibe_verdict(request: str, data: bytes, era: str | None) -> tuple[str, str | None]:
    """``("ok", hash)``, ``("reject", error class)`` or ``("exception", class)``.

    ``tx``: ``decode_conway_tx`` at Conway's ``eraProtVerLow`` (9), the TxId;
    ``n2c-gentx``: the node's LocalTxSubmission ``GenTx`` decoder, the TxId;
    ``block``: the era's block decoder, and the Alonzo body's transactions (Haskell
    builds them while it forces the block).
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import MIN_VERSION, DecoderError, Version
    from vibe.cardano.ledger.eras import block as lb
    from vibe.cardano.ledger.eras.alonzo.block_body import AlonzoBlockBody
    from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx
    from vibe.cardano.serialization import gentx

    try:
        if request == "tx":
            tx = decode_full(Version(9), "Tx", decode_conway_tx, data)
            return "ok", tx.tx_id().hex()
        if request == "n2c-gentx":
            g = decode_full(MIN_VERSION, "GenTx", gentx.decode_gentx, data)
            return "ok", bytes(g.tx_id).hex()
        assert era is not None
        name = era.capitalize()
        blk = decode_full(lb.era_version(name), "Block", lambda d: lb.decode_block(d, name), data)
        if isinstance(blk.block_body, AlonzoBlockBody):
            blk.block_body.txs()
        return "ok", None
    except DecoderError as e:
        return "reject", type(e).__name__
    except Exception as e:  # noqa: BLE001 - a crash is its own verdict
        return "exception", type(e).__name__


def _haskell(answer: dict) -> tuple[str, str | None]:
    if answer["ok"] is None:
        return "exception", answer["exception"]
    if answer["ok"]:
        return "ok", answer["hash"] if answer["request"] != "block" else None
    return "reject", None


@pytest.mark.parametrize("chunk", sorted(CHUNKS))
def test_vibe_decodes_as_haskell(chunk: str) -> None:
    """Same accept/reject on every request of the chunk, and on acceptance the TxId."""
    require_frozen(
        dev.ANSWERS,
        "M7.0.8c (VNODE-488): the decode-edge inputs are committed; Haskell's answers "
        "come from one freeze of the pinned ledger-oracle e7 image on the devnet host",
    )
    answers: dict[tuple[str, str], dict] = {}
    for a in map(json.loads, gzip.open(dev.ANSWERS, "rt")):
        answers[a["id"], a["request"]] = a
    laxer, stricter, other = [], [], []
    for r in CHUNKS[chunk]:
        for request, payload in dev.requests_of(r):
            want = _haskell(answers[r["id"], request])
            got = vibe_verdict(request, bytes.fromhex(payload["cbor"]), r["era"])
            if want[0] == "exception":
                # Haskell decoded the bytes and then failed to build the value
                # (block_body_vectors: alignedValidFlags); vibe must not accept them.
                if got[0] == "ok":
                    laxer.append((r["id"], request, want[1]))
                continue
            if got[0] == want[0] and (got[0] != "ok" or got[1] == want[1]):
                continue
            if got[0] == "ok" and want[0] == "reject":
                laxer.append((r["id"], request))
            elif want[0] == "ok" and got[0] != "ok":
                stricter.append((r["id"], request, got[1]))
            else:
                other.append((r["id"], request, got, want))
    assert not (laxer or stricter or other), (
        f"vibe accepts what Haskell refuses: {laxer[:10]} ({len(laxer)}); "
        f"vibe refuses what Haskell accepts: {stricter[:10]} ({len(stricter)}); "
        f"other (TxId or crash): {other[:10]} ({len(other)})"
    )
