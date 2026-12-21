"""``FakeLedgerOracle``: a ``LedgerOracle`` that replays recorded answers.

Owner: m7.0.2-haskell-oracle-toolbox (contract ``vibe.tools.oracle.types``).

For consumer unit tests only: a test that uses this fake never counts as
verified against Haskell. The answers it serves must have been recorded from
the real ledger oracle (or the toolbox); it never invents one. A request with
no recorded answer raises ``KeyError``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping
from typing import Literal

from vibe.tools.oracle.types import (
    ApplyBlockResult,
    ApplyTxResult,
    DecodeResult,
    Era,
    LedgerDigests,
    ModelTrace,
)

__all__ = ["FakeLedgerOracle", "request_key"]


def request_key(*parts: object) -> str:
    """Key of a recorded answer: byte arguments are replaced by their sha256."""
    return "|".join(
        hashlib.sha256(p).hexdigest() if isinstance(p, bytes) else str(p) for p in parts
    )


class FakeLedgerOracle:
    """Serves recorded oracle answers keyed by :func:`request_key` of the call.

    Keys: ``decode``: ``(kind, era, (major, minor), cbor)``; ``apply_tx``:
    ``(state_id, tx_cbor)``; ``apply_block``: ``(state_id, block_cbor, mode)``;
    ``tick``: ``(state_id, slot)``; ``load_snapshot``: ``(path,)``;
    ``digests``: ``(state_id,)``; ``model_traces``: ``(model, seed)``.
    """

    def __init__(self, answers: Mapping[str, Mapping[str, object]]) -> None:
        self._answers = {name: dict(table) for name, table in answers.items()}

    def _get(self, name: str, *parts: object) -> object:
        try:
            return self._answers[name][request_key(*parts)]
        except KeyError:
            raise KeyError(f"no recorded {name} answer for {parts!r}") from None

    def decode(
        self, kind: str, era: Era, protocol_version: tuple[int, int], cbor: bytes
    ) -> DecodeResult:
        """Recorded strict-decode verdict."""
        return self._get("decode", kind, era, protocol_version, cbor)  # type: ignore[return-value]

    def load_snapshot(self, path: str) -> str:
        """Recorded state id for a snapshot path."""
        return self._get("load_snapshot", path)  # type: ignore[return-value]

    def tick(self, state_id: str, slot: int) -> str:
        """Recorded state id after a tick."""
        return self._get("tick", state_id, slot)  # type: ignore[return-value]

    def apply_tx(self, state_id: str, tx_cbor: bytes) -> tuple[ApplyTxResult, str | None]:
        """Recorded applyTx verdict and new state id."""
        return self._get("apply_tx", state_id, tx_cbor)  # type: ignore[return-value]

    def apply_block(
        self, state_id: str, block_cbor: bytes, mode: Literal["validate", "reapply"]
    ) -> ApplyBlockResult:
        """Recorded block application verdict."""
        return self._get("apply_block", state_id, block_cbor, mode)  # type: ignore[return-value]

    def digests(self, state_id: str) -> LedgerDigests:
        """Recorded ledger digests."""
        return self._get("digests", state_id)  # type: ignore[return-value]

    def model_traces(
        self,
        model: Literal["chaindb", "ledgerdb", "immutabledb", "volatiledb"],
        seed: int,
        count: int,
    ) -> Iterator[ModelTrace]:
        """The first ``count`` recorded traces for ``(model, seed)``."""
        traces: list[ModelTrace] = self._get("model_traces", model, seed)  # type: ignore[assignment]
        yield from traces[:count]
