"""Devnet acceptance for M7.8.15a (CPH-14, FORGE-5): the forge's KES period limits.

Haskell's forge evolves its ``HotKey`` to ``slot `div` slotsPerKESPeriod`` in
every slot (``updateForgeState`` of ``praosSharedBlockForging``,
ouroboros-consensus-cardano Shelley/Node/Praos.hs:82-84), refuses to forge
before the opcert's start period (``praosCheckCanForge``, ouroboros-consensus-
protocol Protocol/Praos.hs:697-717), poisons the key at ``kesEndPeriod = start +
maxKESEvolutions`` (``evolveKey``, Protocol/Ledger/HotKey.hs:385-418), and keeps
running. A Haskell peer validating a header outside ``[start, end)`` rejects it
with ``KESBeforeStartOCERT`` or ``KESAfterEndOCERT`` (``doValidateKESSignature``, Praos.hs:636-637).

This test reads the logs of a devnet run with a short ``slotsPerKESPeriod`` and
a small ``maxKESEvolutions`` that lasts past vibe-node's ``kesEndPeriod``:

* no Haskell node logs ``KESBeforeStartOCERT`` or ``KESAfterEndOCERT``;
* vibe-node traced ``TraceForgeStateUpdateError`` with ``KESCouldNotEvolve``
  (``Updating the forge state in slot N failed because: ...``) and kept checking
  leadership afterwards (``Checking for leadership in slot M``, M > N);
* every block vibe-node forged is in a KES period in ``[start, end)``.

Inputs (set by whoever runs the devnet; nothing here starts one):

* ``VIBE_DEVNET_KES_VIBE_LOG``: vibe-node's log of the run;
* ``VIBE_DEVNET_KES_HASKELL_LOG``: the Haskell nodes' logs of the same run;
* ``VIBE_DEVNET_KES_SLOTS_PER_KES_PERIOD``, ``VIBE_DEVNET_KES_MAX_EVOLUTIONS``
  and ``VIBE_DEVNET_KES_OCERT_START``: the genesis ``slotsPerKESPeriod`` and
  ``maxKESEvolutions`` and vibe-node's opcert start period.

Without them the test skips (a failure under ``--require-oracles``).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

_FORGED = re.compile(r"Forged block in slot (\d+)")
_CHECK = re.compile(r"Checking for leadership in slot (\d+)")
_UPDATE_ERROR = re.compile(r"Updating the forge state in slot (\d+) failed because: (.*)")


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.skip(f"{name} is not set: no devnet KES-period run to read")
    return value


def test_vibe_forges_only_inside_its_kes_period_range() -> None:
    vibe_log = Path(_env("VIBE_DEVNET_KES_VIBE_LOG")).read_text(errors="replace")
    haskell_log = Path(_env("VIBE_DEVNET_KES_HASKELL_LOG")).read_text(errors="replace")
    spkp = int(_env("VIBE_DEVNET_KES_SLOTS_PER_KES_PERIOD"))
    max_evo = int(_env("VIBE_DEVNET_KES_MAX_EVOLUTIONS"))
    start = int(_env("VIBE_DEVNET_KES_OCERT_START"))
    end = start + max_evo

    for needle in ("KESBeforeStartOCERT", "KESAfterEndOCERT"):
        hits = [line for line in haskell_log.splitlines() if needle in line]
        assert not hits, f"{len(hits)} Haskell lines with {needle}, first: {hits[0][:300]}"

    forged = [int(s) for s in _FORGED.findall(vibe_log)]
    assert forged, "vibe-node forged nothing in the run"
    outside = [s for s in forged if not start <= s // spkp < end]
    assert not outside, (
        f"vibe-node forged outside KES periods [{start}, {end}): slots {outside[:10]}"
    )

    errors = [(int(s), why) for s, why in _UPDATE_ERROR.findall(vibe_log)]
    assert errors, "the run never reached vibe-node's kesEndPeriod"
    first_slot, first_why = errors[0]
    assert "KESCouldNotEvolve" in first_why, first_why
    assert all("KESKeyAlreadyPoisoned" in why for _s, why in errors[1:])
    assert first_slot // spkp >= end
    later = [int(s) for s in _CHECK.findall(vibe_log) if int(s) > first_slot]
    assert later, "vibe-node stopped checking leadership after its key expired"
