"""Crafted TPraos headers for the 11.2.4 ledger oracle (module m7.1.5b).

Every case is a byte string the oracle decodes as a ``BHeader`` of
``Cardano.Protocol.TPraos.BlockHeader`` (kind ``header``, ``ViaTPraos``) at
five decoder versions: the ``eraProtVerLow`` of Shelley (2), Allegra (3),
Mary (4) and Alonzo (5), which is what the node runs, and Alonzo's
``eraProtVerHigh`` (6). ``python -m vibe.tools.oracle.header_vectors --protocol
tpraos`` freezes the answers in ``../golden/tpraos_header.oracle.jsonl``;
``test_header_oracle.py`` checks vibe against them offline.

The bases are real Haskell-written headers: the second header of the preview
ImmutableDB chunk ``00000`` (Alonzo era, KES-signed by a real issuer; the
mutations are of it), the first one (whose ``bheaderPrev`` is
``GenesisHash``) and the
inner headers of the ouroboros-consensus goldens ``Header_Shelley``,
``Header_Allegra``, ``Header_Mary`` and ``Header_Alonzo``. The mutations
change one encoding detail each: field counts, indefinite lengths, integer
head widths, fixed-size lengths, inline groups written as nested lists,
trailing bytes.

This module is loaded by file path from the oracle tool, so it imports only
the standard library; it reuses the few CBOR lines of the Praos corpus
(``../praos/header_corpus.py``), loaded the same way, and shares no code with
the decoder under test.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[4]
IMMUTABLE = HERE.parents[1] / "fixtures" / "haskell-db" / "preview" / "immutable"
GOLDEN_N2N = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2"
)


def _load_cbor_helpers():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(
        "praos_header_corpus_cbor", HERE.parent / "praos" / "header_corpus.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


_c = _load_cbor_helpers()
head, skip, items, lst, indef, bstr, unbstr, uint = (
    _c.head,
    _c.skip,
    _c.items,
    _c.lst,
    _c.indef,
    _c.bstr,
    _c.unbstr,
    _c.uint,
)

#: ``(era, protocol_version)`` the oracle decodes at (``None``: the era's
#: ``eraProtVerLow``) and the decoder version that means.
VERSIONS: tuple[tuple[str, tuple[int, int] | None, int], ...] = (
    ("shelley", None, 2),
    ("allegra", None, 3),
    ("mary", None, 4),
    ("alonzo", None, 5),
    ("alonzo", (6, 0), 6),
)

# BHBody field positions (BlockHeader.hs:144-167, 179-195): nine fields, then
# the OCert group (4) and the ProtVer group (2), inline.
(
    BLOCK_NO,
    SLOT,
    PREV,
    VK,
    VRF_VK,
    ETA,
    LEADER,
    BODY_SIZE,
    BODY_HASH,
    OC_VK_HOT,
    OC_N,
    OC_KES_PERIOD,
    OC_SIGMA,
    PV_MAJOR,
    PV_MINOR,
) = range(15)


# ---------------------------------------------------------------------------
# Bases
# ---------------------------------------------------------------------------


def chunk_headers(chunk: int) -> list[tuple[bytes, bytes, int]]:
    """``(header bytes, index hash, index header size)`` per secondary entry of a chunk."""
    data = (IMMUTABLE / f"{chunk:05d}.chunk").read_bytes()
    sec = (IMMUTABLE / f"{chunk:05d}.secondary").read_bytes()
    assert len(sec) % 56 == 0
    out = []
    for i in range(0, len(sec), 56):
        e = sec[i : i + 56]  # Secondary.Entry (Secondary.hs:60-104)
        block_offset = int.from_bytes(e[0:8])
        header_offset = int.from_bytes(e[8:10])
        size = int.from_bytes(e[10:12])
        assert data[block_offset : block_offset + 2] == b"\x82\x05"  # Alonzo disk tag
        start = block_offset + header_offset
        out.append((data[start : start + size], e[16:48], size))
    return out


def n2n_inner(name: str) -> bytes:
    """The header bytes inside a ``[era_index, #6.24(bytes)]`` N2N golden."""
    raw = (GOLDEN_N2N / name).read_bytes()
    outer = items(raw)
    assert outer[1][:2] == b"\xd8\x18"
    return unbstr(outer[1][2:])


def bases() -> dict[str, bytes]:
    """The real headers the cases are built from."""
    first, second = chunk_headers(0)[:2]
    return {
        "preview": second[0],
        "preview_first": first[0],
        **{f"golden_{era.lower()}": n2n_inner(f"Header_{era}") for era in GOLDEN_ERAS},
    }


GOLDEN_ERAS = ("Shelley", "Allegra", "Mary", "Alonzo")


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    """One crafted header: ``id``, its bytes and what it probes."""

    id: str
    cbor: bytes
    why: str


def _header(body: bytes, sig: bytes) -> bytes:
    return lst([body, sig])


def _cases_for(base_id: str, base: bytes) -> list[Case]:
    body_raw, sig = items(base)
    body = items(body_raw)
    assert len(body) == 15
    sig_bytes = unbstr(sig)
    out: list[Case] = []

    def add(name: str, cbor: bytes, why: str) -> None:
        out.append(Case(f"{base_id}/{name}", cbor, why))

    def field(i: int, new: bytes) -> bytes:
        b = list(body)
        b[i] = new
        return _header(lst(b), sig)

    add("canonical", base, "the header as Haskell wrote it")
    if base_id != "preview":
        return out

    # The records: decodeRecordNamed at every version (no RecD path).
    add("body_14_fields", _header(lst(body[:14]), sig), "length checked after the fields")
    add("body_16_fields", _header(lst([*body, b"\x00"]), sig), "15 fields, one extra")
    add("body_indef", _header(indef(body), sig), "decodeRecordNamed: indefinite accepted")
    add("body_indef_14", _header(indef(body[:14]), sig), "indefinite, a field short")
    add("body_indef_16", _header(indef([*body, b"\x00"]), sig), "indefinite, no break")
    add("header_indef", indef([body_raw, sig]), "BHeaderRaw: indefinite accepted")
    add("header_indef_3", indef([body_raw, sig, b"\x00"]), "BHeaderRaw: no break")
    add("header_3_fields", lst([body_raw, sig, b"\x00"]), "BHeaderRaw length 2: one extra")
    add("header_1_field", lst([body_raw]), "BHeaderRaw length 2: no signature")
    add("trailing_byte", base + b"\x00", "decodeFullDecoder: leftover bytes")
    add("tag24_wrapped", b"\xd8\x18" + bstr(base), "a tag-24 envelope is not a header")
    add("empty", b"", "no input")

    # The inline groups.
    add(
        "ocert_nested",
        _header(lst([*body[:OC_VK_HOT], lst(body[OC_VK_HOT:PV_MAJOR]), *body[PV_MAJOR:]]), sig),
        "the OCert is decCBORGroup (inline), not a CBORGroup list",
    )
    add(
        "protver_nested",
        _header(lst([*body[:PV_MAJOR], lst(body[PV_MAJOR:])]), sig),
        "the ProtVer is decCBORGroup (inline), not a CBORGroup list",
    )

    def wide(i: int, width: int = 8) -> bytes:
        return field(i, head(0, uint(body[i]), width))

    add("block_no_wide", wide(BLOCK_NO), "non-minimal Word64 head (accepted)")
    add("slot_wide", wide(SLOT), "non-minimal Word64 head (accepted)")
    add("body_size_wide", wide(BODY_SIZE), "non-minimal Word32 head (accepted)")
    add("ocert_counter_wide", wide(OC_N), "non-minimal Word64 head (accepted)")
    add("ocert_kes_period_wide", wide(OC_KES_PERIOD), "non-minimal Word head (accepted)")
    add("protver_major_wide", wide(PV_MAJOR), "non-minimal Word32 head (accepted)")
    add("protver_minor_wide", wide(PV_MINOR, 4), "non-minimal Word32 head (accepted)")
    add("body_size_2_32", field(BODY_SIZE, head(0, 2**32)), "Word32 overflow")
    add("body_size_negative", field(BODY_SIZE, b"\x20"), "negative Word32")
    add("protver_major_13", field(PV_MAJOR, head(0, 13)), "mkVersion32: MaxVersion 13")
    add("protver_major_14", field(PV_MAJOR, head(0, 14)), "mkVersion32: above MaxVersion")
    add("protver_minor_2_32", field(PV_MINOR, head(0, 2**32)), "pvMinor is a Word32")

    add("kes_sig_447", _header(body_raw, bstr(sig_bytes[:-1])), "SignedKES: decodeFixedSized 448")
    add("kes_sig_449", _header(body_raw, bstr(sig_bytes + b"\x00")), "SignedKES: 449 bytes")
    chunked = b"\x5f" + bstr(sig_bytes[:224]) + bstr(sig_bytes[224:]) + b"\xff"
    add("kes_sig_chunked", _header(body_raw, chunked), "indefinite bytes: decodeBytes from 12")

    vrf_vk = unbstr(body[VRF_VK])
    add("vrf_vk_31", field(VRF_VK, bstr(vrf_vk[:31])), "VerKeyVRF: 32 bytes")
    add("vrf_vk_33", field(VRF_VK, bstr(vrf_vk + b"\x00")), "VerKeyVRF: 33 bytes")
    vk = unbstr(body[VK])
    add("issuer_vk_31", field(VK, bstr(vk[:31])), "VKey: 32 bytes")
    hot = unbstr(body[OC_VK_HOT])
    add("ocert_vk_hot_31", field(OC_VK_HOT, bstr(hot[:31])), "VerKeyKES: 32 bytes")
    sigma = unbstr(body[OC_SIGMA])
    add("ocert_sigma_63", field(OC_SIGMA, bstr(sigma[:63])), "SignedDSIGN: 64 bytes")

    for name, i in (("eta", ETA), ("leader", LEADER)):
        out_, proof = items(body[i])
        out_b, proof_b = unbstr(out_), unbstr(proof)
        add(
            f"{name}_output_63",
            field(i, lst([bstr(out_b[:63]), proof])),
            "OutputVRF: any length below 12",
        )
        add(
            f"{name}_output_65",
            field(i, lst([bstr(out_b + b"\x00"), proof])),
            "OutputVRF: any length below 12",
        )
        add(f"{name}_proof_79", field(i, lst([out_, bstr(proof_b[:79])])), "CertVRF: 80 bytes")
        add(f"{name}_cert_indef", field(i, indef([out_, proof])), "CertifiedVRF: enforceSize")
        add(f"{name}_cert_3_fields", field(i, lst([out_, proof, b"\x00"])), "CertifiedVRF: size 2")

    add("prev_null", field(PREV, b"\xf6"), "PrevHash: GenesisHash")
    prev = unbstr(body[PREV])
    add("prev_31", field(PREV, bstr(prev[:31])), "HashHeader: 32 bytes")
    add("prev_undef", field(PREV, b"\xf7"), "undefined is not null")
    bh = unbstr(body[BODY_HASH])
    add("body_hash_33", field(BODY_HASH, bstr(bh + b"\x00")), "Hash: 32 bytes")

    # Added in review: list and byte-string heads, and the integer widths.
    def chunked(x: bytes) -> bytes:
        return b"\x5f" + bstr(x[: len(x) // 2]) + bstr(x[len(x) // 2 :]) + b"\xff"

    add("prev_chunked", field(PREV, chunked(prev)), "HashHeader: indefinite bytes below 12")
    add("prev_null_2byte", field(PREV, b"\xf8\x16"), "null only as the one-byte simple 22")
    eta_out, eta_proof = items(body[ETA])
    add(
        "eta_output_chunked",
        field(ETA, lst([chunked(unbstr(eta_out)), eta_proof])),
        "OutputVRF: decodeBytes, indefinite below 12",
    )
    add(
        "eta_output_empty",
        field(ETA, lst([bstr(b""), eta_proof])),
        "OutputVRF: any length below 12, even 0",
    )
    add("body_list_wide", _header(b"\x98\x0f" + b"".join(body), sig), "non-minimal list head")
    add("header_list_wide", b"\x98\x02" + body_raw + sig, "non-minimal list head")
    add("protver_major_2_32", field(PV_MAJOR, head(0, 2**32)), "decodeVersion: Word32 first")
    add(
        "ocert_kes_period_2_32",
        field(OC_KES_PERIOD, head(0, 2**32)),
        "KESPeriod is a Word (64-bit), not a Word32",
    )
    return out


def cases() -> list[Case]:
    """Every case, in a stable order."""
    out: list[Case] = []
    for base_id, base in bases().items():
        out.extend(_cases_for(base_id, base))
    return out


def to_jsonl() -> str:
    """One oracle request per (case, version)."""
    lines = []
    for c in cases():
        for era, pv, version in VERSIONS:
            lines.append(
                json.dumps(
                    {
                        "id": c.id,
                        "kind": "header",
                        "era": era,
                        "protocol_version": list(pv) if pv else None,
                        "version": version,
                        "cbor": c.cbor.hex(),
                    },
                    sort_keys=True,
                )
            )
    return "\n".join(lines) + "\n"
