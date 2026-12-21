"""Guard: ledger code never derives epochs from slots by hand.

The Haskell ledger converts slots and epochs only through ``EpochInfo``
(``epochInfoEpoch``/``epochInfoFirst`` in ``Globals``), which is correct
across era boundaries with different epoch lengths. ``slot // epoch_length``
is how the old ledger code went wrong; this test keeps it out of
``vibe.cardano.ledger``.
"""

from __future__ import annotations

import re
from pathlib import Path

import vibe.cardano.ledger as ledger_pkg

PATTERN = re.compile(r"(//|%)\s*[\w.]*epoch_length\b")


def test_no_slot_epoch_division_in_ledger():
    root = Path(ledger_pkg.__file__).parent
    offenders = [
        f"{p.relative_to(root)}:{i}"
        for p in sorted(root.rglob("*.py"))
        for i, line in enumerate(p.read_text().splitlines(), 1)
        if PATTERN.search(line)
    ]
    assert not offenders, f"use EpochInfo (Globals.epoch_info), not // epoch_length: {offenders}"
