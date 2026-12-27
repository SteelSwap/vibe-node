"""Capture Haskell's ``blockMatchesHeader`` on every Byron integrity row.

``test_byron_integrity.rows()`` holds the Haskell-written Byron blocks, their
mutations and the multi-transaction blocks of the Merkle rows. Each row's
block is sent, with its own header, to the ``golden`` mode of the pinned
``blockfetch-client-traces`` image (``infra/ledger-oracle/blockfetch-client-traces``),
which decodes the pair with ``decodeNodeToNode`` at ``CardanoNodeToNodeVersion2``
and answers ouroboros-consensus 5.5.0.0's own ``blockMatchesHeader`` (the hard
fork combinator's, HardFork/Combinator/Block.hs:62-71, which for a Byron pair
is ``CC.abobMatchesBody``, Byron/Ledger/Block.hs:180-181). The N2N forms are
the golden ones (golden/cardano/CardanoNodeToNodeVersion2/Header_Byron_regular):
the header ``[0, [[subtag, size hint], tag24(header bytes)]]`` (subtag 0 for
an EBB, 1 for a main block), the block ``tag24(disk block)``.

Run from the repository root with Docker and the pinned image present::

    uv run python packages/vibe-cardano/tests/consensus/capture_byron_matches_header.py

It rewrites ``tests/fixtures/haskell-db/byron-matches-header-blockfetch.json``.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "tests.consensus"

from vibe.cardano.ledger.eras.byron.chain.block.block import ABlock  # noqa: E402
from vibe.tools.oracle.blockfetch_client_traces import DEFAULT_IMAGE, is_pinned  # noqa: E402

from .test_byron_integrity import MATCHES_FIXTURE, _decode, rows  # noqa: E402


def _head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, width in ((24, 1), (25, 2), (26, 4)):
        if n < 1 << (8 * width):
            return bytes([major << 5 | ai]) + n.to_bytes(width, "big")
    raise ValueError(n)


def _tag24(data: bytes) -> bytes:
    return b"\xd8\x18" + _head(2, len(data)) + data


def n2n_pair(raw: bytes, epoch_slots: int) -> tuple[bytes, bytes]:
    """The N2N header and block of a Byron disk block."""
    blk = _decode(raw, epoch_slots)
    sub = 1 if isinstance(blk.raw, ABlock) else 0
    header = (
        b"\x82\x00\x82\x82"
        + _head(0, sub)
        + _head(0, len(raw))
        + _tag24(blk.raw.header.annotation)
    )
    return header, _tag24(raw)


def main() -> None:
    image_id = subprocess.run(
        ["docker", "image", "inspect", DEFAULT_IMAGE, "--format", "{{.Id}}"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if not is_pinned(image_id):
        raise SystemExit(f"{DEFAULT_IMAGE} is {image_id}, not a pinned build")
    row_list = rows()
    lines = []
    for i, r in enumerate(row_list):
        h, b = n2n_pair(r.raw, r.epoch_slots)
        req = {"id": i, "header": h.hex(), "block": b.hex(), "byron_epoch_slots": r.epoch_slots}
        lines.append(json.dumps(req))
    out = subprocess.run(
        ["docker", "run", "--rm", "-i", "--network", "none", image_id, "golden"],
        input=("\n".join(lines) + "\n").encode(),
        check=True,
        capture_output=True,
    ).stdout
    answers = {o["id"]: o for o in map(json.loads, out.decode().splitlines())}
    cases = []
    for i, r in enumerate(row_list):
        m = answers[i].get("matches")
        if not (isinstance(m, dict) and m.get("ok")):
            raise SystemExit(f"{r.name}: no blockMatchesHeader verdict: {answers[i]}")
        cases.append(
            {
                "case": r.name,
                "block_sha256": hashlib.sha256(r.raw).hexdigest(),
                "haskell": m["value"],
            }
        )
        print(r.name, m["value"])
    MATCHES_FIXTURE.write_text(
        json.dumps(
            {
                "image": DEFAULT_IMAGE,
                "image_id": image_id,
                "command": "blockfetch-client-traces golden (blockMatchesHeader of each row's pair)",
                "cases": cases,
            },
            indent=1,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
