"""The CBOR codec driver shared by the N2C protocol codecs.

Haskell: ``Network.TypedProtocol.Codec.CBOR.mkCodecCborLazyBS`` (typed-protocols,
a Hackage dependency of ouroboros-network, not vendored), which every codec in
``Ouroboros.Network.Protocol.{LocalTxSubmission,LocalTxMonitor,LocalStateQuery}.Codec``
is built with (LocalTxSubmission/Codec.hs:253, LocalTxMonitor/Codec.hs:55;
``Stateful.mkCodecCborLazyBS`` in LocalStateQuery/Codec.hs:59). It runs the
message's cborg ``Encoding``/``Decoder`` and, on success, hands the bytes after
the message to the next decode (``DecodeDone msg trailing``); a cborg failure
is the codec's ``DeserialiseFailure``.

Here an encoding is the bytes of one message and a decoder reads one message
from a :class:`~vibe.cardano.binary.decoding.Decoder` positioned at its first
byte. The decoder is the cborg token reader
(:class:`~vibe.cardano.binary.decoder.VersionedDecoder` at version 0, whose
primitives are cborg's plain ones), so every acceptance rule (non-canonical
heads accepted, definite-only lengths and strings, range-checked words) is
cborg's.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import NoReturn, TypeVar

from vibe.cardano.binary.decoding import (
    MIN_VERSION,
    Decoder,
    DecoderError,
    DecoderErrorDeserialiseFailure,
)
from vibe.cardano.binary.encoder import Encoder
from vibe.core.protocols.agency import Agency
from vibe.core.protocols.codec import CodecError

__all__ = ["new_encoder", "run_decoder", "unexpected_key"]

M = TypeVar("M")


def new_encoder() -> Encoder:
    """A cborg token sink. The version is irrelevant: only plain tokens are written."""
    return Encoder(MIN_VERSION)


def unexpected_key(
    d: Decoder, codec: str, agency: Agency, state: str, key: int, length: int
) -> NoReturn:
    """Fail a message decode the way each codec's catch-all branch does.

    Haskell: ``fail (formatToString fmterr (activeAgency :: ActiveAgency st) stok key len)``
    with ``fmterr = codec %+ parenthesised (shown % "," %+ shown) %+ "unexpected key"
    %+ parenthesised (int % "," %+ int)`` (LocalTxSubmission/Codec.hs:169-175,
    LocalTxMonitor/Codec.hs:173-181, LocalStateQuery/Codec.hs:197-213). The text
    reaches only the node's own trace, never the wire; the ``ActiveAgency`` names
    are typed-protocols' (not vendored).
    """
    shown = "ClientHasAgency" if agency is Agency.Client else "ServerHasAgency"
    d.fail(f"{codec} ({shown}, {state}) unexpected key ({key}, {length})")


def run_decoder(read: Callable[[Decoder], M], data: bytes) -> tuple[M, bytes]:
    """Decode one message from the start of ``data``; return it and the bytes after it.

    A cborg failure, including one raised by a payload decoder, becomes
    :class:`~vibe.core.protocols.codec.CodecError` (Haskell's
    ``DeserialiseFailure``) whose text is cborg's derived ``Show``:
    ``DeserialiseFailure <offset> <message as a Haskell string literal>``. A
    ``DecoderError`` raised inside a decoder (``enforceSize``'s
    ``DecoderErrorSizeMismatch``, for one) is ``cborError = fail .
    formatToString build`` (cardano-base cardano-binary FromCBOR.hs:191-201, 639-640;
    ``decodeNS`` uses it, AcrossEras.hs:80, 145-150): a ``DeserialiseFailure`` at the decoder's
    offset with the error's ``Buildable`` text, as ``decode_full`` reports it.
    The pinned 11.2.4-e7 oracle's ``n2c-gentx`` answers fix both
    (``tests/conformance/test_decode_edge_vectors.py``, the ``era`` group's
    ``envelope_arity_*`` cases and every escaped ``\\n``; m7.0.8c).
    """
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.term_show import show_string

    d = VersionedDecoder(data, MIN_VERSION)
    try:
        msg = read(d)
    except DecoderErrorDeserialiseFailure as e:
        raise CodecError(f"DeserialiseFailure {e.offset} {show_string(e.message)}") from e
    except DecoderError as e:
        raise CodecError(f"DeserialiseFailure {d.offset()} {show_string(str(e))}") from e
    return msg, bytes(data[d.offset() :])
