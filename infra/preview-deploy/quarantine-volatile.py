"""Move VolatileDB block files past the ChainDB tip into a quarantine directory.

Ops workaround for a restart bug: ChainDB's volatile reload parser
(``ChainDB._parse_header`` in ``storage/chaindb.py``) rebuilds ``BlockInfo``
without ``vrf_output``. Blocks that were fetched but never adopted, sitting
ahead of the tip, come back with an empty VRF output. Chain selection then
walks into them, ``_process_block`` refuses the candidate ("has no VRF
output"), and the shared block processor task exits. Moving the not-yet-adopted
files aside lets the node re-fetch them from its peer with VRF outputs intact.

Nothing is deleted. Run with vibe-node STOPPED, in a throwaway container from
the node image on the data volume (dry run first, then ``--apply``)::

    docker run --rm -i --entrypoint /app/.venv/bin/python \\
        -v preview-sync_vibe-preview-data:/data preview-sync-vibe-node \\
        - <TIP_SLOT> [--apply] < quarantine-volatile.py

TIP_SLOT is the slot of the last "Chain extended" / "Syncing" log line.
"""

import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from vibe.cardano.serialization.block import decode_block_header

tip_slot = int(sys.argv[1])
apply = "--apply" in sys.argv
vol = Path("/data/volatile")
quar = Path(f"/data/volatile.quarantine-{datetime.now(UTC):%Y-%m-%d}")

move: list[tuple[int, str]] = []
keep = 0
bad: list[tuple[str, str]] = []
for name in os.listdir(vol):
    if not name.endswith(".block"):
        continue
    try:
        slot = decode_block_header((vol / name).read_bytes()).slot
    except Exception as exc:  # Byron or corrupt: leave in place, report
        bad.append((name, repr(exc)[:80]))
        continue
    if slot > tip_slot:
        move.append((slot, name))
    else:
        keep += 1

move.sort()
print(f"tip_slot={tip_slot} keep={keep} move={len(move)} undecodable={len(bad)}")
if move:
    print(f"move slot range: {move[0][0]} .. {move[-1][0]}")
for b in bad[:5]:
    print("undecodable:", b)
if apply:
    quar.mkdir(exist_ok=False)
    for _, name in move:
        os.rename(vol / name, quar / name)
    print(f"moved {len(move)} files to {quar}")
