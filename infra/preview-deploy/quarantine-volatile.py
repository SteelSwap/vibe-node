"""Move VolatileDB block files past the ChainDB tip into a quarantine directory.

Ops workaround for a restart bug: ChainDB's volatile reload parser
(``ChainDB._parse_header`` in ``storage/chaindb.py``) rebuilds ``BlockInfo``
without ``vrf_output``. Blocks that were fetched but never adopted, sitting
ahead of the tip, come back with an empty VRF output. Chain selection then
walks into them, ``_process_block`` refuses the candidate ("has no VRF
output"), and the node stops adopting. Moving the not-yet-adopted files aside
lets the node re-fetch them from its peer with VRF outputs intact.

Nothing is deleted. Run with vibe-node STOPPED, in a throwaway container from
the node image on the data volume (dry run first, then ``--apply``)::

    docker run --rm -i --entrypoint /app/.venv/bin/python \\
        -v preview-sync_vibe-preview-data:/data preview-sync-vibe-node \\
        - [TIP_SLOT] [--apply] < quarantine-volatile.py

Without TIP_SLOT the script finds the tip itself: ``/data/praos_state.cache.json``
is rewritten on every tip advance, and its ``lab_nonce`` is the tip block's
``prev_hash``, so the tip is the VolatileDB block whose header has that
``prev_hash``. Prefer this over reading the slot from the log: ChainDB logs an
adoption at INFO at most once every 10 s, so the last "Chain extended" or
"Syncing" line can be hundreds of blocks behind the real tip.
"""

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from vibe.cardano.serialization.block import decode_block_header

# Header decoding goes through the recursive CBOR decoder. Valid preview blocks
# nest Plutus Data and metadata up to 16,053 levels deep (see the known issues
# in docs/reference/preview-deployment.md), so give it room.
sys.setrecursionlimit(100_000)

DATA = Path("/data")
vol = DATA / "volatile"
apply = "--apply" in sys.argv
args = [a for a in sys.argv[1:] if a != "--apply"]

headers: dict[str, tuple[int, int, bytes | None]] = {}  # file name -> (slot, block_no, prev_hash)
bad: list[tuple[str, str]] = []
for name in os.listdir(vol):
    if not name.endswith(".block"):
        continue
    try:
        h = decode_block_header((vol / name).read_bytes())
    except Exception as exc:  # Byron or corrupt: leave in place, report
        bad.append((name, repr(exc)[:80]))
        continue
    headers[name] = (h.slot, h.block_number, h.prev_hash)

if args:
    tip_slot = int(args[0])
    print(f"tip_slot={tip_slot} (given)")
else:
    lab = bytes.fromhex(json.loads((DATA / "praos_state.cache.json").read_text())["lab_nonce"])
    tips = [(s, bn, n) for n, (s, bn, prev) in headers.items() if prev == lab]
    if len(tips) != 1:
        sys.exit(
            f"cannot derive the tip: {len(tips)} volatile blocks have prev_hash = lab_nonce; pass TIP_SLOT"
        )
    tip_slot, tip_bn, tip_name = tips[0]
    print(f"tip_slot={tip_slot} (derived: block #{tip_bn}, {tip_name.removesuffix('.block')})")

move = sorted((s, n) for n, (s, _, _) in headers.items() if s > tip_slot)
print(f"keep={len(headers) - len(move)} move={len(move)} undecodable={len(bad)}")
if move:
    print(f"move slot range: {move[0][0]} .. {move[-1][0]}")
for b in bad[:5]:
    print("undecodable:", b)
if apply and move:
    quar = DATA / f"volatile.quarantine-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
    quar.mkdir()
    for _, name in move:
        os.rename(vol / name, quar / name)
    print(f"moved {len(move)} files to {quar}")
