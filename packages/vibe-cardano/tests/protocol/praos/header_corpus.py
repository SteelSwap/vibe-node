"""Crafted Praos headers for the 11.2.4 ledger oracle (module m7.1.5).

Every case is a byte string the oracle decodes as a ``Header`` of
``Cardano.Protocol.Praos.BlockHeader`` (kind ``header``) at three decoder
versions: Babbage's ``eraProtVerLow`` (7), Conway's (9), which is what the
node runs, and 12, the first version with the ``decodeRecordNamed`` path
(BlockHeader.hs:207-251). ``python -m vibe.tools.oracle.header_vectors``
freezes the answers in ``../golden/praos_header.oracle.jsonl``;
``test_header_oracle.py`` checks vibe against them offline.

The bases are real Haskell-written headers: the first of the 100 preview
headers in ``../fixtures/preview_headers.json`` (KES-signed by a real pool,
accepted by the Haskell preview node) and the inner headers of the
ouroboros-consensus goldens ``Header_Babbage`` and ``Header_Conway``. The
mutations change one encoding detail each: field counts, indefinite
lengths, integer head widths, fixed-size lengths, trailing bytes.

This module is loaded by file path from the oracle tool, so it imports only
the standard library and splits CBOR with its own few lines (it shares no
code with the decoder under test).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[4]
PREVIEW = HERE.parent / "fixtures" / "preview_headers.json"
GOLDEN_N2N = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2"
)

#: ``(era, protocol_version)`` the oracle decodes at (``None``: the era's
#: ``eraProtVerLow``) and the decoder version that means.
VERSIONS: tuple[tuple[str, tuple[int, int] | None, int], ...] = (
    ("babbage", None, 7),
    ("conway", None, 9),
    ("conway", (12, 0), 12),
)

# HeaderBody field positions (BlockHeader.hs:90-112).
BLOCK_NO, SLOT, PREV, VK, VRF_VK, VRF_RES, BODY_SIZE, BODY_HASH, OCERT, PROT_VER = range(10)


# ---------------------------------------------------------------------------
# Minimal CBOR (heads and item boundaries only)
# ---------------------------------------------------------------------------


def head(major: int, n: int, width: int | None = None) -> bytes:
    """A CBOR head; ``width`` (1, 2, 4, 8) forces a non-minimal argument."""
    if width is None:
        if n < 24:
            return bytes([major << 5 | n])
        width = 1 if n < 2**8 else 2 if n < 2**16 else 4 if n < 2**32 else 8
    ai = {1: 24, 2: 25, 4: 26, 8: 27}[width]
    return bytes([major << 5 | ai]) + n.to_bytes(width, "big")


def _arg(b: bytes, i: int) -> tuple[int, int | None, int]:
    ib = b[i]
    major, ai = ib >> 5, ib & 0x1F
    i += 1
    if ai < 24:
        return major, ai, i
    if ai == 31:
        return major, None, i
    w = {24: 1, 25: 2, 26: 4, 27: 8}[ai]
    return major, int.from_bytes(b[i : i + w], "big"), i + w


def skip(b: bytes, i: int) -> int:
    """The offset just past the item at ``i``."""
    major, arg, i = _arg(b, i)
    if arg is None:
        while b[i] != 0xFF:
            i = skip(b, i)
        return i + 1
    if major in (0, 1, 7):
        return i
    if major in (2, 3):
        return i + arg
    if major == 4:
        for _ in range(arg):
            i = skip(b, i)
        return i
    if major == 5:
        for _ in range(2 * arg):
            i = skip(b, i)
        return i
    return skip(b, i)


def items(b: bytes) -> list[bytes]:
    """The raw items of the definite list ``b``."""
    major, n, i = _arg(b, 0)
    assert major == 4 and n is not None
    out = []
    for _ in range(n):
        j = skip(b, i)
        out.append(b[i:j])
        i = j
    assert i == len(b)
    return out


def lst(xs: list[bytes]) -> bytes:
    return head(4, len(xs)) + b"".join(xs)


def indef(xs: list[bytes]) -> bytes:
    return b"\x9f" + b"".join(xs) + b"\xff"


def bstr(x: bytes) -> bytes:
    return head(2, len(x)) + x


def unbstr(item: bytes) -> bytes:
    major, n, i = _arg(item, 0)
    assert major == 2 and n is not None
    return item[i : i + n]


def uint(item: bytes) -> int:
    major, n, _ = _arg(item, 0)
    assert major == 0 and n is not None
    return n


# ---------------------------------------------------------------------------
# Bases
# ---------------------------------------------------------------------------


def _n2n_inner(name: str) -> bytes:
    """The header bytes inside a ``[era_index, #6.24(bytes)]`` N2N golden."""
    raw = (GOLDEN_N2N / name).read_bytes()
    outer = items(raw)
    assert outer[1][:2] == b"\xd8\x18"
    return unbstr(outer[1][2:])


def bases() -> dict[str, bytes]:
    """The real headers the cases are built from."""
    preview = json.loads(PREVIEW.read_text())["headers"][0]["header"]
    return {
        "preview": bytes.fromhex(preview),
        "golden_babbage": _n2n_inner("Header_Babbage"),
        "golden_conway": _n2n_inner("Header_Conway"),
    }


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    """One crafted header: ``id``, its bytes and what it probes."""

    id: str
    cbor: bytes
    why: str


Body = list[bytes]
Mutation = Callable[[Body, bytes], tuple[bytes, ...] | bytes]


def _header(body: bytes, sig: bytes) -> bytes:
    return lst([body, sig])


def _field(body: Body, i: int, new: bytes) -> bytes:
    b = list(body)
    b[i] = new
    return lst([*b])


def _sub(item: bytes, i: int, new: bytes) -> bytes:
    xs = items(item)
    xs[i] = new
    return lst(xs)


def _cases_for(base_id: str, base: bytes) -> list[Case]:
    hdr = items(base)
    body_raw, sig = hdr
    body = items(body_raw)
    sig_bytes = unbstr(sig)
    out: list[Case] = []

    def add(name: str, cbor: bytes, why: str) -> None:
        out.append(Case(f"{base_id}/{name}", cbor, why))

    add("canonical", base, "the header as Haskell wrote it")
    if base_id != "preview":
        return out

    add("body_9_fields", _header(lst(body[:9]), sig), "RecD length 10: one field short")
    add("body_11_fields", _header(lst([*body, b"\x00"]), sig), "RecD length 10: one extra")
    add("body_indef", _header(indef(body), sig), "RecD below 12 vs decodeRecordNamed from 12")
    add("header_indef", indef([body_raw, sig]), "HeaderRaw: RecD below 12, record from 12")
    add("header_3_fields", lst([body_raw, sig, b"\x00"]), "HeaderRaw length 2: one extra")
    add("header_1_field", lst([body_raw]), "HeaderRaw length 2: no signature")
    add("trailing_byte", base + b"\x00", "decodeFullDecoder: leftover bytes")
    add("tag24_wrapped", b"\xd8\x18" + bstr(base), "a tag-24 envelope is not a header")
    add("empty", b"", "no input")

    def wide(i: int, width: int = 8) -> bytes:
        return _field(body, i, head(0, uint(body[i]), width))

    add("block_no_wide", _header(wide(BLOCK_NO), sig), "non-minimal Word64 head (accepted)")
    add("slot_wide", _header(wide(SLOT), sig), "non-minimal Word64 head (accepted)")
    add("body_size_wide", _header(wide(BODY_SIZE), sig), "non-minimal Word32 head (accepted)")
    add("body_size_2_32", _header(_field(body, BODY_SIZE, head(0, 2**32)), sig), "Word32 overflow")
    add("body_size_negative", _header(_field(body, BODY_SIZE, b"\x20"), sig), "negative Word32")

    add("kes_sig_447", _header(body_raw, bstr(sig_bytes[:-1])), "SignedKES: decodeFixedSized 448")
    add("kes_sig_449", _header(body_raw, bstr(sig_bytes + b"\x00")), "SignedKES: 449 bytes")
    chunked = b"\x5f" + bstr(sig_bytes[:224]) + bstr(sig_bytes[224:]) + b"\xff"
    add("kes_sig_chunked", _header(body_raw, chunked), "indefinite bytes: decodeBytes from 12")

    vrf_vk = unbstr(body[VRF_VK])
    add("vrf_vk_31", _header(_field(body, VRF_VK, bstr(vrf_vk[:31])), sig), "VerKeyVRF 32 bytes")
    add("vrf_vk_33", _header(_field(body, VRF_VK, bstr(vrf_vk + b"\x00")), sig), "33 bytes")
    vk = unbstr(body[VK])
    add("issuer_vk_31", _header(_field(body, VK, bstr(vk[:31])), sig), "VKey: 32 bytes")

    out_, proof = items(body[VRF_RES])
    out_b, proof_b = unbstr(out_), unbstr(proof)
    add(
        "vrf_output_63",
        _header(_field(body, VRF_RES, lst([bstr(out_b[:63]), proof])), sig),
        "OutputVRF: any length below 12, 64 from 12",
    )
    add(
        "vrf_output_65",
        _header(_field(body, VRF_RES, lst([bstr(out_b + b"\x00"), proof])), sig),
        "OutputVRF: any length below 12, 64 from 12",
    )
    add(
        "vrf_proof_79",
        _header(_field(body, VRF_RES, lst([out_, bstr(proof_b[:79])])), sig),
        "CertVRF: decodeFixedSized 80",
    )
    add(
        "vrf_cert_indef",
        _header(_field(body, VRF_RES, indef([out_, proof])), sig),
        "CertifiedVRF: enforceSize below 12, decodeRecordNamed from 12",
    )
    add(
        "vrf_cert_3_fields",
        _header(_field(body, VRF_RES, lst([out_, proof, b"\x00"])), sig),
        "CertifiedVRF: size 2",
    )

    oc = items(body[OCERT])
    add("ocert_indef", _header(_field(body, OCERT, indef(oc)), sig), "CBORGroup: groupRecord")
    add("ocert_5_fields", _header(_field(body, OCERT, lst([*oc, b"\x00"])), sig), "listLen 4")
    add("ocert_3_fields", _header(_field(body, OCERT, lst(oc[:3])), sig), "listLen 4")
    add(
        "ocert_counter_wide",
        _header(_field(body, OCERT, _sub(body[OCERT], 1, head(0, uint(oc[1]), 8))), sig),
        "non-minimal Word64 head in the OCert (accepted)",
    )
    add(
        "ocert_kes_period_wide",
        _header(_field(body, OCERT, _sub(body[OCERT], 2, head(0, uint(oc[2]), 8))), sig),
        "non-minimal Word head in the OCert (accepted)",
    )
    sigma = unbstr(oc[3])
    add(
        "ocert_sigma_63",
        _header(_field(body, OCERT, _sub(body[OCERT], 3, bstr(sigma[:63]))), sig),
        "SignedDSIGN: decodeFixedSized 64",
    )

    pv = items(body[PROT_VER])
    add("protver_indef", _header(_field(body, PROT_VER, indef(pv)), sig), "CBORGroup ProtVer")
    add("protver_3_fields", _header(_field(body, PROT_VER, lst([*pv, b"\x00"])), sig), "size 2")
    add(
        "protver_major_13",
        _header(_field(body, PROT_VER, lst([head(0, 13), pv[1]])), sig),
        "mkVersion32: MaxVersion 13",
    )
    add(
        "protver_major_14",
        _header(_field(body, PROT_VER, lst([head(0, 14), pv[1]])), sig),
        "mkVersion32: above MaxVersion",
    )
    add(
        "protver_minor_2_32",
        _header(_field(body, PROT_VER, lst([pv[0], head(0, 2**32)])), sig),
        "pvMinor is a Word32",
    )
    add(
        "protver_major_wide",
        _header(_field(body, PROT_VER, lst([head(0, uint(pv[0]), 8), pv[1]])), sig),
        "non-minimal Word32 head (accepted)",
    )

    add("prev_null", _header(_field(body, PREV, b"\xf6"), sig), "PrevHash: GenesisHash")
    prev = unbstr(body[PREV])
    add("prev_31", _header(_field(body, PREV, bstr(prev[:31])), sig), "HashHeader: 32 bytes")
    add("prev_undef", _header(_field(body, PREV, b"\xf7"), sig), "undefined is not null")
    bh = unbstr(body[BODY_HASH])
    add("body_hash_33", _header(_field(body, BODY_HASH, bstr(bh + b"\x00")), sig), "32 bytes")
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
