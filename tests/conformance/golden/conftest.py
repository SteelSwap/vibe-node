"""Golden corpus tests (m7.0.4): make ``golden_support`` and ``golden_adapters`` importable."""

from __future__ import annotations

import sys
from pathlib import Path

_HERE = str(Path(__file__).parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
