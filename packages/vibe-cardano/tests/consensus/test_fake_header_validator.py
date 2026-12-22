"""FakeHeaderValidator replays golden verdicts and refuses unknown headers.

The fake is a consumer-test tool (rework plan §2.1): these tests check the
fake's own contract, never header validation itself.
"""

from __future__ import annotations

import pytest

from vibe.cardano.consensus.header_validation import (
    AnnTip,
    HeaderEnvelopeFailure,
    HeaderState,
    TickedHeaderState,
    UnexpectedBlockNo,
)
from vibe.cardano.testing.fakes.header_validation import (
    FakeHeaderValidator,
    GoldenHeaderVerdict,
)

pytestmark = pytest.mark.unit

_ACCEPTED = b"\x01" * 32
_REJECTED = b"\x02" * 32
_ERROR = HeaderEnvelopeFailure(UnexpectedBlockNo(expected=5, actual=7))


def _validator() -> FakeHeaderValidator:
    return FakeHeaderValidator(
        header_hash=lambda hdr: hdr,
        verdicts=[
            GoldenHeaderVerdict(_ACCEPTED, slot_no=10, block_no=5),
            GoldenHeaderVerdict(_REJECTED, slot_no=11, block_no=7, error=_ERROR),
        ],
    )


def test_accepted_header_moves_the_tip() -> None:
    state = TickedHeaderState(unticked_header_state_tip=None, ticked_header_state_chain_dep="cds")
    new = _validator().validate_header(None, _ACCEPTED, state)
    assert new == HeaderState(AnnTip(10, 5, _ACCEPTED), "cds")


def test_rejected_header_raises_the_recorded_error() -> None:
    state = TickedHeaderState(unticked_header_state_tip=None, ticked_header_state_chain_dep="cds")
    with pytest.raises(HeaderEnvelopeFailure) as exc:
        _validator().validate_header(None, _REJECTED, state)
    assert exc.value is _ERROR


def test_unknown_header_is_an_error_not_a_pass() -> None:
    state = TickedHeaderState(unticked_header_state_tip=None, ticked_header_state_chain_dep="cds")
    v = _validator()
    with pytest.raises(LookupError):
        v.validate_header(None, b"\x03" * 32, state)
    assert v.seen == [b"\x03" * 32]
