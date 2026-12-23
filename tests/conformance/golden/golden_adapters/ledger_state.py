"""Ledger-state system (S4b) adapters: the Leios committee codecs of m7.4.4.

``LeiosCommittee`` is the list of ``LeiosSeat`` records
(cardano-ledger-binary EncCBOR.hs:487-496, DecCBOR.hs:739-746); the
``LeiosSeatPV*`` golden is one seat, so it is read and written through the
same codec as a one-seat committee (the list header ``0x81`` is added before
decoding and dropped after encoding). ``LeiosCert`` has no vibe codec.
"""

from __future__ import annotations

from golden_adapters._base import Adapter
from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.state_codec import dec_leios_committee, enc_leios_committee
from vibe.tools.oracle.types import GoldenCase, register_codec


def _version(case: GoldenCase) -> int:
    return int(case.version.removeprefix("pv"))


def _enc(value: object, case: GoldenCase) -> bytes:
    e = Enc(_version(case))
    enc_leios_committee(e, value)  # type: ignore[arg-type]
    return e.result()


def _dec_seat(case: GoldenCase) -> object:
    return decode_full(_version(case), "LeiosSeat", dec_leios_committee, b"\x81" + case.data)


def _enc_seat(value: object, case: GoldenCase) -> bytes:
    raw = _enc(value, case)
    assert raw[:1] == b"\x81"
    return raw[1:]


register_codec(
    Adapter(
        kinds=frozenset({"ledger-binary/LeiosCommittee"}),
        dec=lambda case: decode_full(
            _version(case), "LeiosCommittee", dec_leios_committee, case.data
        ),
        enc=_enc,
    )
)
register_codec(Adapter(kinds=frozenset({"ledger-binary/LeiosSeat"}), dec=_dec_seat, enc=_enc_seat))
