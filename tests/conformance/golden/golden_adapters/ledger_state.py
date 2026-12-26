"""Ledger-state system (S4b) adapters: the Leios committee codecs of m7.4.4.

``LeiosCommittee`` is the list of ``LeiosSeat`` records
(cardano-ledger-binary EncCBOR.hs:487-496, DecCBOR.hs:739-746); the
``LeiosSeatPV*`` golden is one seat, so it is read and written through the
same codec as a one-seat committee (the list header ``0x81`` is added before
decoding and dropped after encoding). ``LeiosCert`` has no vibe codec.

The cardano-ledger-api query goldens (``ledger-api/cbor``, m7.4.20) are
``serialize eraProtVerHigh [examples]`` (QuerySpec.hs:92-151): a list of the
results of the query named by the file stem, through
``ledger.api.query_codec.QUERY_RESULT_CODECS``. Only the Conway ones: the
Dijkstra results (``eraProtVerHigh`` 12, with BLS keys and Dijkstra parameters)
are the upgrade track's (VNODE-598), so they stay "no vibe codec".
"""

from __future__ import annotations

from pathlib import PurePosixPath

from golden_adapters._base import Adapter
from vibe.cardano.binary.decoder import decode_full, decode_list
from vibe.cardano.ledger.api.query_codec import QUERY_RESULT_CODECS
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.state_codec import dec_leios_committee, enc_leios_committee
from vibe.tools.conformance.golden import MissingCodecError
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


def _query(case: GoldenCase) -> tuple[str, object, object]:
    if case.era != "conway":
        raise MissingCodecError(f"{case.path}: vibe has the Conway query result codecs only")
    name = PurePosixPath(case.path).stem
    dec, enc = QUERY_RESULT_CODECS[name]
    return name, dec, enc


def _dec_query_results(case: GoldenCase) -> object:
    name, dec, _ = _query(case)
    return decode_full(_version(case), name, lambda d: decode_list(d, dec), case.data)  # type: ignore[arg-type]


def _enc_query_results(value: object, case: GoldenCase) -> bytes:
    _, _, enc = _query(case)
    e = Enc(_version(case))
    e.list_(value, enc)  # type: ignore[arg-type]
    return e.result()


register_codec(
    Adapter(kinds=frozenset({"ledger-api/cbor"}), dec=_dec_query_results, enc=_enc_query_results)
)
