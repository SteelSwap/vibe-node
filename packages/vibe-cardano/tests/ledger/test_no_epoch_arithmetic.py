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

#: A slot/epoch-size name: epoch_length, EPOCH_LEN, epoch_size, slots_per_epoch, ...
_EPOCH_SIZE = r"[\w.]*(?:epoch_?(?:length|len|size)|slots_?per_?epoch)\w*"
#: ``x // size``, ``x % size`` or ``divmod(x, size)``, case-insensitive.
PATTERN = re.compile(
    rf"(?:(?://|%)\s*\(?\s*{_EPOCH_SIZE}|divmod\([^)]*,\s*{_EPOCH_SIZE})",
    re.IGNORECASE,
)


def test_pattern_catches_the_known_spellings():
    for line in (
        "epoch = slot // epoch_length",
        "e = s // self.epoch_length",
        "e = s // EPOCH_LENGTH",
        "e = s // genesis.epoch_len",
        "off = s % slots_per_epoch",
        "e, off = divmod(slot, epoch_size)",
        "e = s // (cfg.slotsPerEpoch)",
    ):
        assert PATTERN.search(line), line
    assert not PATTERN.search("first = epoch_info.epoch_info_first(epoch)")


def test_no_slot_epoch_division_in_ledger():
    root = Path(ledger_pkg.__file__).parent
    offenders = [
        f"{p.relative_to(root)}:{i}"
        for p in sorted(root.rglob("*.py"))
        for i, line in enumerate(p.read_text().splitlines(), 1)
        if PATTERN.search(line)
    ]
    assert not offenders, f"use EpochInfo (Globals.epoch_info), not // epoch_length: {offenders}"
