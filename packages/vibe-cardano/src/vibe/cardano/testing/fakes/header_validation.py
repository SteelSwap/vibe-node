"""FakeHeaderValidator: a golden-verdict :class:`~vibe.cardano.consensus.header_validation.HeaderValidator`.

Owner: m7.3.0a (contract ``vibe.cardano.consensus.header_validation``). The fake
validates nothing. It looks each header up by hash in a table of verdicts taken
from golden headers (headers Haskell 11.2.4 accepted or rejected, with the
error it gave) and replays the verdict:

* an accepted header returns ``HeaderState(NotOrigin(AnnTip slot block_no hash),
  chain_dep_state)``, as ``validateHeader`` does (HeaderValidation.hs:514-535);
* a rejected header raises the recorded ``HeaderError``;
* a header with no verdict raises ``LookupError``, so a consumer test can never
  pass on a header nobody recorded.

Consumers (ChainSync m7.7.x, ChainSel m7.6.x) use it to unit-test their own
logic around header validation.

**A test that uses this fake never counts as verified against Haskell**
(plan §2.1); the real validator (plan modules 3.8 and 3.9) is verified against
generated-header vectors and the oracle.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from vibe.cardano.consensus.header_validation import (
    AnnTip,
    HeaderError,
    HeaderState,
    TickedHeaderState,
)

__all__ = ["FakeHeaderValidator", "GoldenHeaderVerdict"]


@dataclass(frozen=True, slots=True)
class GoldenHeaderVerdict:
    """What Haskell did with one golden header.

    Attributes:
        header_hash: The header's hash (the lookup key).
        slot_no: The header's slot.
        block_no: The header's block number.
        error: The ``HeaderError`` Haskell raised, or ``None`` if it accepted the header.
        chain_dep_state: The chain-dependent state after the header, or ``None`` to
            reuse the ticked state given to ``validate_header`` unchanged.
    """

    header_hash: bytes
    slot_no: int
    block_no: int
    error: HeaderError | None = None
    chain_dep_state: object | None = None


class FakeHeaderValidator:
    """Replays golden verdicts; satisfies the ``HeaderValidator`` protocol.

    Args:
        header_hash: Reads a header's hash (e.g. ``shelley_header_hash``).
        verdicts: The golden verdicts.
    """

    def __init__(
        self, header_hash: Callable[[object], bytes], verdicts: Iterable[GoldenHeaderVerdict]
    ) -> None:
        self._header_hash = header_hash
        self._verdicts = {v.header_hash: v for v in verdicts}
        self.seen: list[bytes] = []

    def validate_header(
        self, ledger_view: object, hdr: object, state: TickedHeaderState[object]
    ) -> HeaderState[object]:
        """Return the recorded new state or raise the recorded error."""
        h = self._header_hash(hdr)
        self.seen.append(h)
        try:
            verdict = self._verdicts[h]
        except KeyError:
            raise LookupError(f"FakeHeaderValidator: no golden verdict for {h.hex()}") from None
        if verdict.error is not None:
            raise verdict.error
        chain_dep = (
            verdict.chain_dep_state
            if verdict.chain_dep_state is not None
            else state.ticked_header_state_chain_dep
        )
        return HeaderState(
            header_state_tip=AnnTip(verdict.slot_no, verdict.block_no, verdict.header_hash),
            header_state_chain_dep=chain_dep,
        )
