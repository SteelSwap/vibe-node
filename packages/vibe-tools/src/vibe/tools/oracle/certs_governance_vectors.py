"""Freeze Haskell's verdicts on Conway certificates, votes and proposals (m7.1.9).

Every row is a Conway transaction body whose field 4 (certificates), 19 (voting
procedures) or 20 (proposal procedures) holds the case under test, and the rest
is a fixed well-formed body (one input, one output, a fee). The pinned 11.2.4
ledger oracle (infra/ledger-oracle, op ``decode``) answers each body at protocol
versions 9, 10 and 11, both as kind ``txbody`` and wrapped as kind ``tx``
(``[body, {}, true, null]``): ``decodeFullAnnotator`` at that version
(cardano-ledger-binary Decoding.hs:171-179). A refusal is cborg's
``DeserialiseFailure offset text``; the offset is recorded so vibe's decoders can
be held to the same byte.

The decoders under test (cardano-ledger 8af7a3a9):

* ``DecCBOR (ConwayTxCert era)`` and ``conwayTxCertDelegDecoder``
  (eras/conway/impl/src/Cardano/Ledger/Conway/TxCert.hs:713-778),
  ``shelleyTxCertDelegDecoder`` / ``poolTxCertDecoder``
  (eras/shelley/impl/src/Cardano/Ledger/Shelley/TxCert.hs:539-567),
  ``decodeStakePoolParamsFlat``, ``StakePoolRelay``, ``PoolMetadata``
  (libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:441-458, 668-760);
* ``Voter``, ``VotingProcedure``, ``VotingProcedures``, ``ProposalProcedure``,
  ``GovAction``, ``GovActionId``, ``Constitution``
  (eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Procedures.hs:181-196,
  384-392, 447-455, 495-512, 567-580, 935-985, 1044-1056);
* ``Anchor`` and ``Url`` (libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:679-686,
  1003-1010), ``DRep`` (libs/cardano-ledger-core/src/Cardano/Ledger/DRep.hs:90-110);
* the body's own guards on an empty field 4/19/20 (``fieldGuarded``,
  eras/conway/impl/src/Cardano/Ledger/Conway/TxBody.hs:199-253), which belong to the
  transaction-body decoder (m7.1.11) and are recorded so the test can tell them apart.

A second group, ``pparams_goldens``, gives the Conway ``pparams.json`` and
``pparams-update.json`` goldens (eras/conway/impl/golden) to the ``encode`` op as
JSON: Haskell's ``parseJSON`` then ``serialize'`` at versions 9 and 11.

Usage (needs the pinned image)::

    python -m vibe.tools.oracle.certs_governance_vectors          # write the vectors
    python -m vibe.tools.oracle.certs_governance_vectors --check  # compare with the oracle
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from decimal import Decimal
from pathlib import Path

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
GOLDEN = REPO / "packages/vibe-cardano/tests/ledger/golden"
OUT = GOLDEN / "certs_governance.oracle.jsonl"
META = GOLDEN / "certs_governance.oracle.meta.json"
CONWAY_GOLDEN = REPO / "vendor/cardano-ledger/eras/conway/impl/golden"
VERSIONS = (9, 10, 11)

# --- minimal CBOR writer (the exact bytes are recorded in the rows) ---------------


def head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * size):
            return bytes([major << 5 | ai]) + n.to_bytes(size, "big")
    raise ValueError(n)


def uint(n: int) -> bytes:
    return head(0, n) if n >= 0 else head(1, -1 - n)


def bstr(b: bytes) -> bytes:
    return head(2, len(b)) + b


def tstr(s: str) -> bytes:
    raw = s.encode()
    return head(3, len(raw)) + raw


def arr(*items: bytes) -> bytes:
    return head(4, len(items)) + b"".join(items)


def indef(*items: bytes) -> bytes:
    return b"\x9f" + b"".join(items) + b"\xff"


def cmap(*pairs: tuple[bytes, bytes]) -> bytes:
    return head(5, len(pairs)) + b"".join(k + v for k, v in pairs)


def tag(n: int, x: bytes) -> bytes:
    return head(6, n) + x


def set258(*items: bytes) -> bytes:
    return tag(258, arr(*items))


NULL = b"\xf6"


# --- leaves ------------------------------------------------------------------------


def h(n: int, size: int = 28) -> bytes:
    return bytes((n + i) % 256 for i in range(size))


def key(n: int) -> bytes:
    return arr(uint(0), bstr(h(n)))


def script(n: int) -> bytes:
    return arr(uint(1), bstr(h(n)))


POOL = bstr(h(0x50))
REWARD_ACCOUNT = bstr(b"\xe0" + h(0x70))  # testnet key-hash account address
URL = "https://example.com/a.json"
URL_128 = "https://e.co/" + "a" * (128 - len("https://e.co/"))
URL_129 = URL_128 + "a"


def anchor(url: str = URL, data_hash: bytes = h(0xA0, 32)) -> bytes:
    return arr(tstr(url), bstr(data_hash))


def gaid(n: int = 0xC0, ix: int = 0) -> bytes:
    return arr(bstr(h(n, 32)), uint(ix))


def unit_interval(n: int, d: int) -> bytes:
    return tag(30, arr(uint(n), uint(d)))


DREPS = {
    "drep key": arr(uint(0), bstr(h(0x30))),
    "drep script": arr(uint(1), bstr(h(0x31))),
    "drep abstain": arr(uint(2)),
    "drep no confidence": arr(uint(3)),
}


def pool_params(
    metadata: bytes | None = None,
    relays: bytes | None = None,
    margin: bytes | None = None,
    owners: bytes | None = None,
) -> list[bytes]:
    """The nine flat ``StakePoolParams`` fields (StakePool.hs:731-760)."""
    return [
        POOL,
        bstr(h(0x60, 32)),  # VRF key hash
        uint(500_000_000),  # pledge
        uint(340_000_000),  # cost
        unit_interval(1, 20) if margin is None else margin,
        REWARD_ACCOUNT,
        set258(bstr(h(0x70))) if owners is None else owners,
        arr(
            arr(uint(0), uint(3001), bstr(bytes([10, 0, 0, 1])), NULL),
            arr(uint(1), NULL, tstr("relay.example.com")),
            arr(uint(2), tstr("srv.example.com")),
        )
        if relays is None
        else relays,
        arr(tstr(URL), bstr(h(0xB0, 32))) if metadata is None else metadata,
    ]


def cert_cases() -> list[tuple[str, bytes]]:
    c = key(0x10)
    s = script(0x11)
    out: list[tuple[str, bytes]] = [
        ("cert 0 reg key", arr(uint(0), c)),
        ("cert 0 reg script", arr(uint(0), s)),
        ("cert 1 unreg", arr(uint(1), c)),
        ("cert 2 deleg stake", arr(uint(2), c, POOL)),
        ("cert 3 pool reg", arr(uint(3), *pool_params())),
        (
            "cert 3 pool reg short metadata hash",
            arr(uint(3), *pool_params(metadata=arr(tstr(URL), bstr(b"\x01\x02\x03")))),
        ),
        (
            "cert 3 pool reg empty metadata hash",
            arr(uint(3), *pool_params(metadata=arr(tstr(URL), bstr(b"")))),
        ),
        ("cert 3 pool reg null metadata", arr(uint(3), *pool_params(metadata=NULL))),
        (
            "cert 3 pool reg metadata url 128 bytes",
            arr(uint(3), *pool_params(metadata=arr(tstr(URL_128), bstr(h(0xB0, 32))))),
        ),
        (
            "cert 3 pool reg metadata url 129 bytes",
            arr(uint(3), *pool_params(metadata=arr(tstr(URL_129), bstr(h(0xB0, 32))))),
        ),
        ("cert 3 pool reg no relays", arr(uint(3), *pool_params(relays=arr()))),
        (
            "cert 3 pool reg margin above one",
            arr(uint(3), *pool_params(margin=unit_interval(3, 2))),
        ),
        (
            "cert 3 pool reg duplicate owner",
            arr(uint(3), *pool_params(owners=set258(bstr(h(0x70)), bstr(h(0x70))))),
        ),
        ("cert 3 pool reg one field short", arr(uint(3), *pool_params()[:-1])),
        ("cert 4 retire", arr(uint(4), POOL, uint(300))),
        ("cert 5 genesis delegation", arr(uint(5), bstr(h(1)), bstr(h(2)), bstr(h(3, 32)))),
        ("cert 6 mir", arr(uint(6), arr(uint(0), cmap((key(0x12), uint(5)))))),
        ("cert 7 reg deposit", arr(uint(7), c, uint(2_000_000))),
        ("cert 8 unreg deposit", arr(uint(8), c, uint(2_000_000))),
        *[(f"cert 9 vote deleg {n}", arr(uint(9), c, d)) for n, d in DREPS.items()],
        ("cert 10 stake vote deleg", arr(uint(10), c, POOL, DREPS["drep key"])),
        ("cert 11 reg deleg stake", arr(uint(11), c, POOL, uint(2_000_000))),
        ("cert 12 reg deleg vote", arr(uint(12), c, DREPS["drep abstain"], uint(2_000_000))),
        (
            "cert 13 reg deleg stake vote",
            arr(uint(13), c, POOL, DREPS["drep script"], uint(2_000_000)),
        ),
        ("cert 14 auth committee hot", arr(uint(14), key(0x20), script(0x21))),
        ("cert 15 resign committee null", arr(uint(15), key(0x20), NULL)),
        ("cert 15 resign committee anchor", arr(uint(15), key(0x20), anchor())),
        ("cert 16 reg drep null", arr(uint(16), key(0x30), uint(500_000_000), NULL)),
        ("cert 16 reg drep anchor", arr(uint(16), script(0x31), uint(500_000_000), anchor())),
        (
            "cert 16 reg drep url 128 bytes",
            arr(uint(16), key(0x30), uint(500_000_000), anchor(URL_128)),
        ),
        (
            "cert 16 reg drep url 129 bytes",
            arr(uint(16), key(0x30), uint(500_000_000), anchor(URL_129)),
        ),
        (
            "cert 16 reg drep anchor hash 31 bytes",
            arr(uint(16), key(0x30), uint(500_000_000), anchor(data_hash=h(0xA0, 31))),
        ),
        (
            "cert 16 reg drep indefinite anchor",
            arr(uint(16), key(0x30), uint(500_000_000), indef(tstr(URL), bstr(h(0xA0, 32)))),
        ),
        ("cert 17 unreg drep", arr(uint(17), key(0x30), uint(500_000_000))),
        ("cert 18 update drep null", arr(uint(18), key(0x30), NULL)),
        ("cert 18 update drep anchor", arr(uint(18), key(0x30), anchor())),
        ("cert 19 unknown tag", arr(uint(19), c)),
        ("cert 255 unknown tag", arr(uint(255), c)),
        ("cert 0 indefinite record", indef(uint(0), c)),
        ("cert 0 record too long", arr(uint(0), c, uint(1))),
        ("cert 2 record too short", arr(uint(2), c)),
        ("cert 7 record too long", arr(uint(7), c, uint(2_000_000), uint(0))),
        ("cert 13 record too short", arr(uint(13), c, POOL, DREPS["drep key"])),
        ("cert 9 drep tag 4", arr(uint(9), c, arr(uint(4), bstr(h(0x30))))),
        ("cert 9 drep record too long", arr(uint(9), c, arr(uint(2), uint(0)))),
        ("cert 0 credential tag 2", arr(uint(0), arr(uint(2), bstr(h(0x10))))),
        ("cert 0 key hash 27 bytes", arr(uint(0), arr(uint(0), bstr(h(0x10, 27))))),
        ("cert 7 negative deposit", arr(uint(7), c, uint(-1))),
        ("cert 4 epoch above word64", arr(uint(4), POOL, b"\xc2\x49" + b"\x01" + bytes(8))),
    ]
    lists: list[tuple[str, bytes]] = [
        ("cert list empty", arr()),
        ("cert list two", arr(arr(uint(0), c), arr(uint(4), POOL, uint(300)))),
        ("cert list tag 258", set258(arr(uint(0), c))),
        ("cert list duplicate", arr(arr(uint(0), c), arr(uint(0), c))),
    ]
    return [(n, arr(x)) for n, x in out] + lists


def voter(tag_: int, n: int = 0x40) -> bytes:
    return arr(uint(tag_), bstr(h(n)))


def vp(vote: int = 1, anchor_: bytes = NULL) -> bytes:
    return arr(uint(vote), anchor_)


def vote_cases() -> list[tuple[str, bytes]]:
    one = cmap((gaid(), vp()))
    out: list[tuple[str, bytes]] = [
        *[(f"votes voter tag {t}", cmap((voter(t), one))) for t in range(5)],
        ("votes voter tag 5 pool script", cmap((voter(5), one))),
        ("votes voter tag 6 unknown", cmap((voter(6), one))),
        ("votes voter record too long", cmap((arr(uint(2), bstr(h(0x40)), uint(0)), one))),
        ("votes vote no", cmap((voter(2), cmap((gaid(), vp(0)))))),
        ("votes abstain with anchor", cmap((voter(2), cmap((gaid(), vp(2, anchor())))))),
        ("votes vote 3", cmap((voter(2), cmap((gaid(), vp(3)))))),
        (
            "votes procedure record too long",
            cmap((voter(2), cmap((gaid(), arr(uint(1), NULL, NULL))))),
        ),
        ("votes indefinite procedure", cmap((voter(2), cmap((gaid(), indef(uint(1), NULL)))))),
        ("votes empty", cmap()),
        ("votes empty inner map", cmap((voter(2), cmap()))),
        ("votes second voter empty inner map", cmap((voter(2), one), (voter(3), cmap()))),
        ("votes duplicate voter", cmap((voter(2), one), (voter(2), one))),
        (
            "votes duplicate gov action id",
            cmap((voter(2), cmap((gaid(), vp(1)), (gaid(), vp(0))))),
        ),
        (
            "votes several voters and actions",
            cmap(
                (voter(4), cmap((gaid(0xC1, 3), vp(0)), (gaid(0xC0, 7), vp(1)))),
                (voter(0, 0x41), one),
                (voter(3, 0x42), cmap((gaid(0xC2, 0), vp(2, anchor())))),
            ),
        ),
        ("votes gov action index 65535", cmap((voter(2), cmap((gaid(ix=65535), vp()))))),
        ("votes gov action index 65536", cmap((voter(2), cmap((gaid(ix=65536), vp()))))),
        (
            "votes gov action tx id 31 bytes",
            cmap((voter(2), cmap((arr(bstr(h(0xC0, 31)), uint(0)), vp())))),
        ),
        (
            "votes indefinite gov action id",
            cmap((voter(2), cmap((indef(bstr(h(0xC0, 32)), uint(0)), vp())))),
        ),
        ("votes indefinite maps", b"\xbf" + voter(2) + b"\xbf" + gaid() + vp() + b"\xff\xff"),
    ]
    return out


def proposal(action: bytes, anchor_: bytes | None = None, deposit: bytes | None = None) -> bytes:
    return arr(
        uint(100_000_000_000) if deposit is None else deposit,
        REWARD_ACCOUNT,
        action,
        anchor() if anchor_ is None else anchor_,
    )


V1_COSTS = arr(*(uint(i) for i in range(166)))


def proposal_cases() -> list[tuple[str, bytes]]:
    pc = lambda ppu, prev=NULL, pol=NULL: arr(uint(0), prev, ppu, pol)  # noqa: E731
    uc = lambda remove, add, q=unit_interval(2, 3): arr(uint(4), NULL, remove, add, q)  # noqa: E731
    acts: list[tuple[str, bytes]] = [
        ("info", arr(uint(6))),
        ("no confidence null", arr(uint(3), NULL)),
        ("no confidence prev", arr(uint(3), gaid())),
        ("hard fork 10", arr(uint(1), NULL, arr(uint(10), uint(0)))),
        ("hard fork 12 prev", arr(uint(1), gaid(), arr(uint(12), uint(0)))),
        ("hard fork 13", arr(uint(1), NULL, arr(uint(13), uint(0)))),
        ("treasury withdrawals", arr(uint(2), cmap((REWARD_ACCOUNT, uint(5))), NULL)),
        (
            "treasury withdrawals policy",
            arr(uint(2), cmap((REWARD_ACCOUNT, uint(5))), bstr(h(0x90))),
        ),
        ("treasury withdrawals empty map", arr(uint(2), cmap(), NULL)),
        (
            "treasury withdrawals duplicate account",
            arr(uint(2), cmap((REWARD_ACCOUNT, uint(5)), (REWARD_ACCOUNT, uint(6))), NULL),
        ),
        (
            "treasury withdrawals bad account",
            arr(uint(2), cmap((bstr(b"\x00" + h(0x70)), uint(5))), NULL),
        ),
        ("update committee", uc(set258(key(0x20)), cmap((script(0x21), uint(200))))),
        ("update committee empty committee map", uc(set258(), cmap())),
        ("update committee no tag 258", uc(arr(key(0x20)), cmap())),
        ("update committee duplicate removal", uc(set258(key(0x20), key(0x20)), cmap())),
        (
            "update committee duplicate member",
            uc(set258(), cmap((key(0x22), uint(1)), (key(0x22), uint(2)))),
        ),
        ("update committee threshold above one", uc(set258(), cmap(), unit_interval(3, 2))),
        ("update committee threshold zero denominator", uc(set258(), cmap(), unit_interval(1, 0))),
        ("new constitution", arr(uint(5), NULL, arr(anchor(), NULL))),
        ("new constitution guardrails", arr(uint(5), gaid(), arr(anchor(), bstr(h(0x91))))),
        ("new constitution url 129 bytes", arr(uint(5), NULL, arr(anchor(URL_129), NULL))),
        ("parameter change", pc(cmap((uint(0), uint(44))))),
        (
            "parameter change prev and policy",
            pc(cmap((uint(1), uint(155381))), gaid(), bstr(h(0x92))),
        ),
        ("parameter change empty update", pc(cmap())),
        (
            "parameter change duplicate key",
            pc(cmap((uint(0), uint(44)), (uint(0), uint(45)))),
        ),
        ("parameter change unknown key", pc(cmap((uint(99), uint(1))))),
        ("parameter change protocol version key", pc(cmap((uint(14), arr(uint(10), uint(0)))))),
        ("parameter change cost models", pc(cmap((uint(18), cmap((uint(0), V1_COSTS)))))),
        ("parameter change indefinite update", pc(b"\xbf" + uint(0) + uint(44) + b"\xff")),
        ("gov action tag 7", arr(uint(7))),
        ("gov action info too long", arr(uint(6), NULL)),
        ("gov action no confidence too short", arr(uint(3))),
    ]
    out = [(f"proposal {n}", arr(proposal(a))) for n, a in acts]
    info = arr(uint(6))
    out += [
        ("proposal anchor url 129 bytes", arr(proposal(info, anchor(URL_129)))),
        ("proposal anchor url 128 bytes", arr(proposal(info, anchor(URL_128)))),
        ("proposal record too long", arr(arr(uint(1), REWARD_ACCOUNT, info, anchor(), NULL))),
        ("proposal indefinite record", arr(indef(uint(1), REWARD_ACCOUNT, info, anchor()))),
        ("proposal negative deposit", arr(proposal(info, deposit=uint(-5)))),
        ("proposal two", arr(proposal(info), proposal(arr(uint(3), NULL)))),
        ("proposal empty list", arr()),
        ("proposal duplicate", arr(proposal(info), proposal(info))),
        ("proposal tag 258 set", set258(proposal(info))),
    ]
    return out


# --- the body around a case ----------------------------------------------------------


def body_with(field: int, value: bytes) -> tuple[bytes, int]:
    """A Conway tx body with ``field`` set to ``value``; returns it and ``value``'s offset."""
    txin = arr(bstr(h(0xE0, 32)), uint(0))
    out = arr(bstr(b"\x60" + h(0xE1)), uint(5_000_000))
    prefix = head(5, 4) + uint(0) + set258(txin) + uint(1) + arr(out) + uint(2) + uint(200_000)
    prefix += uint(field)
    return prefix + value, len(prefix)


_FAILURE = re.compile(
    r'DecoderErrorDeserialiseFailure "(\w+)" \(DeserialiseFailure (\d+) "(.*)"\)$', re.S
)


def _answer(oracle: SubprocessLedgerOracle, kind: str, raw: bytes, v: int) -> dict:
    a = oracle.decode_detailed(kind, raw, era="conway", protocol_version=(v, 0))  # type: ignore[arg-type]
    row: dict[str, object] = {"ok": a.ok}
    if a.ok:
        row["reencode"] = a.canonical_reencode.hex() if a.canonical_reencode else None
    else:
        row["error"] = a.error
        m = _FAILURE.match(a.error or "")
        if m:
            row["offset"] = int(m.group(2))
    return row


def decode_rows(oracle: SubprocessLedgerOracle) -> list[dict]:
    rows: list[dict] = []
    groups = ((4, cert_cases()), (19, vote_cases()), (20, proposal_cases()))
    for field, cases in groups:
        for name, value in cases:
            body, start = body_with(field, value)
            tx = arr(body, cmap(), b"\xf5", NULL)
            for v in VERSIONS:
                rows.append(
                    {
                        "group": "decode",
                        "name": name,
                        "field": field,
                        "version": v,
                        "body": body.hex(),
                        "value_offset": start,
                        "txbody": _answer(oracle, "txbody", body, v),
                        "tx": _answer(oracle, "tx", tx, v),
                    }
                )
    return rows


class _ExactJson:
    """``json`` for the oracle transport, writing the goldens' numbers digit for digit.

    The goldens hold decimals with more digits than a double (``1.0124...e19``,
    ``7627502235451851.497``); Haskell's ``parseJSON`` reads them exactly
    (``Scientific``), so they are parsed as ``Decimal`` and written back verbatim.
    """

    loads = staticmethod(json.loads)

    @staticmethod
    def dumps(obj: object) -> str:
        raw: list[str] = []

        def default(o: object) -> str:
            if isinstance(o, Decimal):
                raw.append(str(o))
                return f"\x00{len(raw) - 1}\x00"
            raise TypeError(type(o).__name__)

        text = json.dumps(obj, default=default)
        for i, r in enumerate(raw):
            text = text.replace(json.dumps(f"\x00{i}\x00"), r, 1)
        return text


def pparams_rows(oracle: SubprocessLedgerOracle) -> list[dict]:
    from vibe.tools.oracle import ledger as transport

    rows: list[dict] = []
    for type_, file in (("pparams", "pparams.json"), ("pparams_update", "pparams-update.json")):
        value = json.loads((CONWAY_GOLDEN / file).read_text(), parse_float=Decimal)
        for v in (9, 11):
            saved = transport.json
            transport.json = _ExactJson  # type: ignore[assignment]
            try:
                a = oracle.encode(type_, v, value=value)
            finally:
                transport.json = saved
            rows.append(
                {
                    "group": "pparams_goldens",
                    "name": file,
                    "type": type_,
                    "version": v,
                    "cbor": a.cbor.hex(),
                }
            )
    return rows


def run(oracle: SubprocessLedgerOracle) -> list[dict]:
    rows = decode_rows(oracle) + pparams_rows(oracle)
    for i, r in enumerate(rows):
        r["case"] = i
    return rows


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="compare with the committed vectors")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    args = p.parse_args(argv)
    with SubprocessLedgerOracle(image=args.image) as oracle:
        rows = run(oracle)
        meta = {
            "oracle": {"image_id": oracle.image_id, "target": oracle.version().get("target")},
            "rows": len(rows),
            "regenerate": "python -m vibe.tools.oracle.certs_governance_vectors",
        }
    text = "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)
    if args.check:
        same = OUT.read_text() == text
        print(f"{len(rows)} rows; " + ("identical" if same else "DIFFERENT"))
        return 0 if same else 1
    require_freezable(meta["oracle"]["image_id"])
    GOLDEN.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text)
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"{len(rows)} rows written to {OUT.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
