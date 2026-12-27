"""Freeze the ledger oracle's own acceptance run (module m7.0.8).

``tests/conformance/test_ledger_oracle_decode.py`` checks the oracle against
the Haskell goldens and against ``cardano-cli 11.2.4``. It needs Docker, so it
never runs in CI. This module records what that run asked and what Haskell
answered, so the evidence stays checkable offline:

* ``goldens.jsonl``: the oracle's answer to every ``decode`` the acceptance
  tests make: each consensus golden (``disk/Block_*``,
  ``CardanoNodeToNodeVersion2/{Block,Header,GenTx}_*``,
  ``QueryVersion3/CardanoNodeToClientVersion19/{GenTx,ApplyTxErr}_*``), each
  era's ``eras/<era>/impl/golden/tx.cbor``, and the Conway header list-length
  variants at decoder versions 9 to 12. Each row has the input's SHA-256.
* ``cli_mutations.jsonl.gz``: the Conway golden tx, its 17 short-signature-class
  mutations and 1,000 seeded byte mutations, each with
  ``cardano-cli conway transaction txid`` (toolbox image) and the oracle's
  ``tx`` decode. Nothing is frozen unless the two agree on every case.
* ``meta.json``: both pinned image IDs, the cardano-cli version line, the
  vendored ouroboros-consensus and cardano-ledger commits, the mutation seed,
  the counts and the SHA-256 of each file.

The mutation builders live here so that the oracle test and the offline test
build the same bytes. Usage (needs both pinned images)::

    python -m vibe.tools.oracle.decode_vectors          # write the vectors
    python -m vibe.tools.oracle.decode_vectors --check  # re-run and compare
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    LedgerDecodeAnswer,
    SubprocessLedgerOracle,
    require_freezable,
)
from vibe.tools.oracle.toolbox import DockerOracleToolbox

REPO = Path(__file__).resolve().parents[6]
CONSENSUS_GOLDEN = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
DISK = CONSENSUS_GOLDEN / "disk"
N2N = CONSENSUS_GOLDEN / "CardanoNodeToNodeVersion2"
N2C = CONSENSUS_GOLDEN / "QueryVersion3/CardanoNodeToClientVersion19"
LEDGER_ERAS = REPO / "vendor/cardano-ledger/eras"
LEDGER_TX_ERAS = ("shelley", "allegra", "mary", "alonzo", "babbage", "conway", "dijkstra")
HEADER_VERSIONS = (9, 10, 11, 12)

OUT_DIR = REPO / "tests/conformance/vectors/oracle-decode"
GOLDENS = OUT_DIR / "goldens.jsonl"
MUTATIONS = OUT_DIR / "cli_mutations.jsonl.gz"
META = OUT_DIR / "meta.json"

MUTATION_SEED = 20261221
MUTATION_COUNT = 1000


# ---------------------------------------------------------------------------
# CBOR item boundaries
# ---------------------------------------------------------------------------


def item_end(buf: bytes, pos: int) -> int:
    """Offset just past the CBOR item starting at ``pos``."""
    major, info = buf[pos] >> 5, buf[pos] & 0x1F
    pos += 1
    if info == 31 and major in (2, 3, 4, 5):  # indefinite length: items up to the break
        while buf[pos] != 0xFF:
            pos = item_end(buf, pos)
        return pos + 1
    if info < 24:
        arg = info
    elif info <= 27:
        n = 1 << (info - 24)
        arg = int.from_bytes(buf[pos : pos + n], "big")
        pos += n
    else:
        raise ValueError(f"unsupported additional info {info} at {pos - 1}")
    if major in (0, 1, 7):
        return pos
    if major in (2, 3):
        return pos + arg
    if major == 4:
        for _ in range(arg):
            pos = item_end(buf, pos)
        return pos
    if major == 5:
        for _ in range(2 * arg):
            pos = item_end(buf, pos)
        return pos
    return item_end(buf, pos)  # tag


# ---------------------------------------------------------------------------
# Header list length (rework plan §7.2 open question)
# ---------------------------------------------------------------------------


def conway_header() -> tuple[bytes, list[bytes], bytes]:
    """The Conway example header from the N2N golden, split into (header, body fields, sig).

    N2N header encoding for Shelley-based eras: ``[era_index, tag24(header bytes)]``.
    """
    n2n = (N2N / "Header_Conway").read_bytes()
    assert n2n[:2] == b"\x82\x06" and n2n[2:4] == b"\xd8\x18", n2n[:8].hex()
    start = 4
    info = n2n[start] & 0x1F
    hdr_start = start + 1 + (0 if info < 24 else 1 << (info - 24))
    header = n2n[hdr_start:]
    assert header[0] == 0x82 and header[1] == 0x8A, header[:2].hex()
    fields, pos = [], 2
    for _ in range(10):
        end = item_end(header, pos)
        fields.append(header[pos:end])
        pos = end
    sig = header[pos:]
    assert item_end(header, pos) == len(header)
    return header, fields, sig


def header_variants() -> dict[str, bytes]:
    """The Conway golden header and five list-length variants of it."""
    header, fields, sig = conway_header()
    body = b"".join(fields)
    return {
        "golden": header,
        "body-11-fields": b"\x82\x8b" + body + b"\x00" + sig,
        "body-9-fields": b"\x82\x89" + b"".join(fields[:9]) + sig,
        "body-indefinite": b"\x82\x9f" + body + b"\xff" + sig,
        "header-indefinite": b"\x9f\x8a" + body + sig + b"\xff",
        "header-3-fields": b"\x83\x8a" + body + sig + b"\x00",
    }


# Haskell 11.2.4's verdicts (ledger oracle run, 2026-12-21; re-run on the pinned
# e7 image, meta.json), keyed by (variant, decoder major version); True means
# accepted. Below version 12 the ``RecD`` coder counts the fields it consumed
# against the definite list length, so a wrong length fails ("Size mismatch
# when decoding Record RecD") and an indefinite-length list fails too ("Excess
# terms in array"). From version 12 ``decodeRecordNamed`` still rejects a wrong
# length but accepts indefinite-length lists. The node decodes Conway headers
# at ``eraProtVerLow @ConwayEra`` = 9 (``eraDecoder``), so on the Conway chain
# every one of these variants is rejected.
HEADER_LENGTH_VERDICTS: dict[tuple[str, int], bool] = {
    **{("golden", pv): True for pv in HEADER_VERSIONS},
    **{
        (v, pv): False
        for v in ("body-11-fields", "body-9-fields", "header-3-fields")
        for pv in HEADER_VERSIONS
    },
    **{(v, pv): False for v in ("body-indefinite", "header-indefinite") for pv in (9, 10, 11)},
    ("body-indefinite", 12): True,
    ("header-indefinite", 12): True,
}


# ---------------------------------------------------------------------------
# Conway golden tx mutations (cross-checked against cardano-cli)
# ---------------------------------------------------------------------------


def seeded_mutations(base: bytes, seed: int, count: int) -> list[bytes]:
    """Deterministic byte-level mutations of ``base`` (bit flips, cuts, inserts)."""
    rng = random.Random(seed)
    out: list[bytes] = []
    while len(out) < count:
        data = bytearray(base)
        op = rng.randrange(6)
        i = rng.randrange(len(data))
        if op == 0:
            data[i] ^= 1 << rng.randrange(8)
        elif op == 1:
            data[i] = rng.randrange(256)
        elif op == 2:
            del data[i]
        elif op == 3:
            data.insert(i, rng.randrange(256))
        elif op == 4:
            data = data[: rng.randrange(1, len(data))]
        else:
            data += bytes([rng.randrange(256)])
        out.append(bytes(data))
    return out


def short_signature_class_mutations(base: bytes) -> dict[str, bytes]:
    """Structural mutations of the Conway golden tx, one per short-signature-class defect.

    These are the malformed-input classes the conformance plan names (short
    and long signatures and keys, duplicate map keys, trailing bytes, sets
    with and without tag 258, empty sets, indefinite-length containers,
    non-minimal integers), applied by byte surgery so that each case differs
    from the golden in exactly one place. The verdict on each one is
    cardano-cli's, not ours: the test only checks that the oracle agrees.
    """
    assert base[0] == 0x84 and base[1] == 0xB4, base[:2].hex()  # [body{20}, wits, valid, aux]
    body_end = item_end(base, 1)
    wits_end = item_end(base, body_end)
    # body key 0 (inputs): d9 0102 (tag 258) 81 [txid, ix]
    assert base[2:6] == b"\x00\xd9\x01\x02", base[2:6].hex()
    inputs_end = item_end(base, 3)
    first_input = base[6:inputs_end]
    assert first_input[:2] == b"\x81\x82" and first_input[-1] == 0x00, first_input.hex()
    index_pos = inputs_end - 1
    first_key_end = item_end(base, item_end(base, 2))
    # witness set key 0 (vkey witnesses): d9 0102 82 [vkey, sig] [vkey, sig]
    w = body_end
    assert base[w] & 0xE0 == 0xA0 and base[w + 1 : w + 5] == b"\x00\xd9\x01\x02"
    vkeys_end = item_end(base, w + 2)
    assert base[w + 5] == 0x82
    first_wit_end = item_end(base, w + 6)
    first_wit = base[w + 6 : first_wit_end]
    assert first_wit[:3] == b"\x82\x58\x20" and first_wit[35:37] == b"\x58\x40"
    vkey, sig = first_wit[3:35], first_wit[37:101]

    def with_wit(new: bytes) -> bytes:
        return base[: w + 6] + new + base[first_wit_end:]

    assert base[wits_end] == 0xF5  # is_valid = true
    return {
        "sig-63-bytes": with_wit(b"\x82\x58\x20" + vkey + b"\x58\x3f" + sig[:63]),
        "sig-65-bytes": with_wit(b"\x82\x58\x20" + vkey + b"\x58\x41" + sig + b"\x00"),
        "vkey-31-bytes": with_wit(b"\x82\x58\x1f" + vkey[:31] + b"\x58\x40" + sig),
        "vkey-33-bytes": with_wit(b"\x82\x58\x21" + vkey + b"\x00\x58\x40" + sig),
        "trailing-byte": base + b"\x00",
        "body-duplicate-key-fee": base[:1] + b"\xb5\x02\x00" + base[2:],
        "body-duplicate-key-inputs": base[:1] + b"\xb5" + base[2:body_end] + base[2:first_key_end],
        "body-indefinite-map": base[:1] + b"\xbf" + base[2:body_end] + b"\xff" + base[body_end:],
        "tx-indefinite-array": b"\x9f" + base[1:] + b"\xff",
        "inputs-untagged-set": base[:3] + base[6:],
        "inputs-empty-tagged-set": base[:3] + b"\xd9\x01\x02\x80" + base[inputs_end:],
        "inputs-empty-untagged-set": base[:3] + b"\x80" + base[inputs_end:],
        "inputs-duplicate-element": base[:6] + b"\x82" + first_input[1:] * 2 + base[inputs_end:],
        "input-index-non-minimal": base[:index_pos] + b"\x18\x00" + base[index_pos + 1 :],
        "vkey-witnesses-empty-tagged-set": base[: w + 2] + b"\xd9\x01\x02\x80" + base[vkeys_end:],
        "vkey-witnesses-duplicate-element": base[: w + 5] + b"\x83" + first_wit + base[w + 6 :],
        "is-valid-as-int": base[:wits_end] + b"\x01" + base[wits_end + 1 :],
    }


def mutation_cases() -> list[tuple[str, bytes]]:
    """``(name, bytes)``: the Conway golden tx, then the structural, then the seeded mutations."""
    base = (LEDGER_ERAS / "conway/impl/golden/tx.cbor").read_bytes()
    structural = short_signature_class_mutations(base)
    seeded = seeded_mutations(base, MUTATION_SEED, MUTATION_COUNT)
    return [
        ("golden", base),
        *structural.items(),
        *((f"seeded-{i}", data) for i, data in enumerate(seeded)),
    ]


def cardano_cli_txids(
    toolbox: DockerOracleToolbox, cases: list[bytes]
) -> tuple[str, list[bytes | None]]:
    """``cardano-cli conway transaction txid`` of each case (None: rejected), and its version line."""
    with tempfile.TemporaryDirectory() as tmp:
        for n, data in enumerate(cases):
            envelope = {"type": "Tx ConwayEra", "description": "", "cborHex": data.hex()}
            Path(tmp, f"{n:04d}.json").write_text(json.dumps(envelope))
        script = (
            "cardano-cli --version | head -1; "
            "for f in /cases/*.json; do "
            'out=$(cardano-cli conway transaction txid --tx-file "$f" --output-text 2>/dev/null) '
            '&& echo "$(basename $f) ok $out" || echo "$(basename $f) err"; done'
        )
        proc = subprocess.run(
            ["docker", "run", "--rm", "-v", f"{tmp}:/cases:ro", "--entrypoint", "bash"]
            + [toolbox.image, "-c", script],
            capture_output=True,
            text=True,
            check=True,
            timeout=1800,
        )
    version, *lines = proc.stdout.splitlines()
    cli: dict[int, bytes | None] = {}
    for line in lines:
        name, verdict, *rest = line.split()
        cli[int(name.removesuffix(".json"))] = bytes.fromhex(rest[0]) if verdict == "ok" else None
    if sorted(cli) != list(range(len(cases))):
        raise RuntimeError(f"cardano-cli answered {len(cli)} of {len(cases)} cases")
    return version.strip(), [cli[n] for n in range(len(cases))]


# ---------------------------------------------------------------------------
# The decode questions of the acceptance tests
# ---------------------------------------------------------------------------


def golden_requests() -> list[dict]:
    """Every ``decode`` request the acceptance tests make, with its input."""
    reqs: list[dict] = []

    def add(kind: str, path: Path, **kw: object) -> None:
        reqs.append({"kind": kind, "input": str(path.relative_to(REPO)), **kw})

    for path in sorted(DISK.glob("Block_*")):
        add("disk-block", path)
    for path in sorted(N2N.glob("Block_*")):
        add("n2n-block", path)
    for path in sorted(N2N.glob("Header_*")):
        add("n2n-header", path)
    for path in sorted(N2N.glob("GenTx_*")):
        add("gentx", path)
    for path in sorted(N2C.glob("GenTx_*")):
        add("n2c-gentx", path)
    for path in sorted(N2C.glob("ApplyTxErr_*")):
        add("n2c-apply-tx-err", path)
    for era in LEDGER_TX_ERAS:
        add("tx", LEDGER_ERAS / era / "impl/golden/tx.cbor", era=era)
    for name in header_variants():
        for major in HEADER_VERSIONS:
            reqs.append(
                {"kind": "header", "input": f"variant:{name}", "era": "conway", "pv": major}
            )
    return reqs


def request_bytes(req: dict) -> bytes:
    """The CBOR a request sends."""
    if req["input"].startswith("variant:"):
        return header_variants()[req["input"].removeprefix("variant:")]
    return (REPO / req["input"]).read_bytes()


def _hex(b: bytes | None) -> str | None:
    return None if b is None else b.hex()


def answer_row(req: dict, data: bytes, a: LedgerDecodeAnswer) -> dict:
    """One frozen row: the request, its input's SHA-256 and the oracle's answer."""
    return {
        **req,
        "sha256": hashlib.sha256(data).hexdigest(),
        "ok": a.ok,
        "era_index": a.era_index,
        "hash": _hex(a.hash),
        "hash_kind": a.hash_kind,
        "reencode_identical": None
        if a.canonical_reencode is None
        else a.canonical_reencode == data,
        "extra": {k: v.hex() for k, v in sorted(a.extra.items())},
        "value_text": a.value_text,
        "error": a.error,
    }


def run_goldens(oracle: SubprocessLedgerOracle) -> list[dict]:
    rows = []
    for req in golden_requests():
        data = request_bytes(req)
        pv = req.get("pv")
        a = oracle.decode_detailed(
            req["kind"],  # type: ignore[arg-type]
            data,
            era=req.get("era"),
            protocol_version=None if pv is None else (pv, 0),
        )
        rows.append(answer_row(req, data, a))
    return rows


def run_mutations(
    oracle: SubprocessLedgerOracle, toolbox: DockerOracleToolbox
) -> tuple[str, list[dict]]:
    cases = mutation_cases()
    version, cli = cardano_cli_txids(toolbox, [data for _, data in cases])
    rows = []
    for n, ((name, data), cli_txid) in enumerate(zip(cases, cli, strict=True)):
        a = oracle.decode_detailed("tx", data, era="conway")
        rows.append(
            {
                "n": n,
                "name": name,
                "sha256": hashlib.sha256(data).hexdigest(),
                "cli_txid": _hex(cli_txid),
                "oracle_ok": a.ok,
                "oracle_txid": _hex(a.hash) if a.ok else None,
                "oracle_error": a.error,
            }
        )
    return version, rows


def _jsonl(rows: list[dict]) -> bytes:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode()


def _gzip(data: bytes) -> bytes:
    """Reproducible gzip: level 9, mtime 0, no file name."""
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", compresslevel=9, fileobj=buf, mtime=0) as f:
        f.write(data)
    return buf.getvalue()


def _git_head(path: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="re-run and compare with the vectors")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    args = p.parse_args(argv)
    toolbox = DockerOracleToolbox()
    if not toolbox.is_pinned():
        print(f"toolbox image {toolbox.image} is not pinned; nothing is checked", file=sys.stderr)
        return 2
    with SubprocessLedgerOracle(image=args.image) as oracle:
        goldens = run_goldens(oracle)
        cli_version, mutations = run_mutations(oracle, toolbox)
        oracle_id = oracle.image_id
    disagreements = [r["name"] for r in mutations if r["oracle_txid"] != r["cli_txid"]]
    goldens_bytes = _jsonl(goldens)
    mutations_bytes = _jsonl(mutations)
    if args.check:
        same = GOLDENS.read_bytes() == goldens_bytes and (
            gzip.decompress(MUTATIONS.read_bytes()) == mutations_bytes
        )
        print(
            f"{len(goldens)} decodes, {len(mutations)} cli cases, "
            f"{len(disagreements)} disagreements; " + ("identical" if same else "DIFFERENT")
        )
        return 0 if same and not disagreements else 1
    require_freezable(oracle_id)
    if disagreements:
        print(f"oracle and cardano-cli disagree on {disagreements[:5]}; nothing frozen")
        return 1
    gz = _gzip(mutations_bytes)
    meta = {
        "oracle": {"image": args.image, "image_id": oracle_id, "target": "cardano-node 11.2.4"},
        "toolbox": {
            "image": toolbox.image,
            "image_id": toolbox.image_id(),
            "cardano_cli": cli_version,
        },
        "vendor": {
            "ouroboros-consensus": _git_head(REPO / "vendor/ouroboros-consensus"),
            "cardano-ledger": _git_head(REPO / "vendor/cardano-ledger"),
        },
        "mutation_seed": MUTATION_SEED,
        "mutation_count": MUTATION_COUNT,
        "counts": {
            "decodes": len(goldens),
            "cli_cases": len(mutations),
            "cli_accepted": sum(r["cli_txid"] is not None for r in mutations),
            "disagreements": 0,
        },
        "files": {
            "goldens.jsonl": hashlib.sha256(goldens_bytes).hexdigest(),
            "cli_mutations.jsonl": hashlib.sha256(mutations_bytes).hexdigest(),
            "cli_mutations.jsonl.gz": hashlib.sha256(gz).hexdigest(),
        },
        "regenerate": "python -m vibe.tools.oracle.decode_vectors",
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    GOLDENS.write_bytes(goldens_bytes)
    MUTATIONS.write_bytes(gz)
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(
        f"{len(goldens)} decodes and {len(mutations)} cli cases written to {OUT_DIR.relative_to(REPO)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
