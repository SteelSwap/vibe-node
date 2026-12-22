"""Reading the Shelley leader credentials from their text-envelope files.

The implementation behind :func:`vibe.cardano.node.protocol.shelley.read_leader_credentials`.
Haskell: ``Cardano.Node.Protocol.Shelley``
(vendor/cardano-node/cardano-node/src/Cardano/Node/Protocol/Shelley.hs, cited as
``Shelley.hs``). The envelope decoders are cardano-api's, ported in
:mod:`vibe.cardano.crypto.text_envelope`.

Nothing here invents a key, signs a certificate or substitutes a default: every
missing, unreadable or undecodable file is an error and the node does not start.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from vibe.cardano.consensus.protocol.praos_common import (
    PraosCanBeLeader,
    PraosCredentialsUnsound,
)
from vibe.cardano.crypto.kes import KesSecretKey, kes_derive_vk
from vibe.cardano.crypto.text_envelope import (
    OperationalCertificate,
    TextEnvelope,
    TextEnvelopeError,
    decode_kes_signing_key,
    decode_operational_certificate,
    decode_vrf_signing_key,
    parse_text_envelope,
)
from vibe.cardano.ledger.core.keys import VKey
from vibe.cardano.node.configuration import KESAgentSocketPath, ProtocolFilepaths
from vibe.cardano.node.protocol.shelley import (
    CredentialsReadError,
    EnvelopeParseError,
    FileError,
    KESKeyNotSpecified,
    MismatchedKesKey,
    OCertNotSpecified,
    PraosLeaderCredentialsError,
    ShelleyLeaderCredentials,
    VRFKeyNotSpecified,
)
from vibe.cardano.protocol.praos.header import OCert

__all__ = ["KESAgentNotSupported", "read_bulk", "read_singleton"]


class KESAgentNotSupported(PraosLeaderCredentialsError):
    """``--shelley-kes-agent-socket`` was given; the KES agent is NEW in vibe-node.

    Haskell reads the opcert and takes the key from the agent
    (Shelley.hs:191-198, ``PraosCredentialsAgent``). vibe-node has no KES-agent
    client, so it refuses to start rather than run without the key.
    """

    def __init__(self, socket_path: str) -> None:
        super().__init__(socket_path)
        self.socket_path = socket_path

    def __str__(self) -> str:
        return (
            f"--shelley-kes-agent-socket {self.socket_path!r}: vibe-node has no KES agent "
            "client; give the KES signing key with --shelley-kes-key instead"
        )


def _read_file_text_envelope[A](path: str, decode: Callable[[TextEnvelope], A]) -> A:
    """cardano-api ``readFileTextEnvelope``: read, parse, check the type, decode.

    Every failure is a ``FileError`` naming the file (Shelley.hs:346).
    """
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as exc:
        raise FileError(path, f"{type(exc).__name__}: {exc}") from exc
    try:
        return decode(parse_text_envelope(data))
    except TextEnvelopeError as exc:
        raise FileError(path, str(exc)) from exc


def _mk_praos_leader_credentials(
    opcert: OperationalCertificate, kes_sk: KesSecretKey, vrf_sk: bytes
) -> ShelleyLeaderCredentials:
    """Haskell: ``mkPraosLeaderCredentials`` (Shelley.hs:271-288) with
    ``PraosCredentialsUnsound`` as the source; the label is ``"Shelley"``.
    """
    oc = opcert.ocert
    ocert = OCert(
        vk_hot=oc.kes_vk, n=oc.cert_count, kes_period=oc.kes_period_start, sigma=oc.cold_sig
    )
    return ShelleyLeaderCredentials(
        can_be_leader=PraosCanBeLeader(
            praos_can_be_leader_cold_ver_key=VKey(opcert.cold_vk),
            praos_can_be_leader_sign_key_vrf=vrf_sk,
            praos_can_be_leader_credentials_source=PraosCredentialsUnsound(
                ocert=ocert, sign_key=kes_sk
            ),
        ),
        label="Shelley",
    )


def _op_cert_kes_key_check(
    kes_file: str, cert_file: str
) -> tuple[OperationalCertificate, KesSecretKey]:
    """Read the opcert, then the KES key, and require the opcert's hot key to be
    the KES key's verification key.

    Haskell: ``opCertKesKeyCheck`` (Shelley.hs:210-227), which compares the two
    verification-key hashes; comparing the keys is the same test.
    """
    opcert = _read_file_text_envelope(cert_file, decode_operational_certificate)
    kes_sk = _read_file_text_envelope(kes_file, decode_kes_signing_key)
    if kes_derive_vk(kes_sk) != opcert.ocert.kes_vk:
        raise MismatchedKesKey(kes_file, cert_file)
    return opcert, kes_sk


def read_singleton(files: ProtocolFilepaths) -> list[ShelleyLeaderCredentials]:
    """The credentials from ``--shelley-*`` flags.

    Haskell: ``readLeaderCredentialsSingleton`` (Shelley.hs:167-208): none of the
    three files gives ``[]``; all three give one credential; otherwise the first
    missing of opcert, VRF key, KES key is the error.
    """
    cert, vrf, kes = files.shelley_cert_file, files.shelley_vrf_file, files.shelley_kes_source
    if cert is None and vrf is None and kes is None:
        return []
    if cert is not None and vrf is not None and kes is not None:
        vrf_sk = _read_file_text_envelope(vrf, decode_vrf_signing_key)
        if isinstance(kes, KESAgentSocketPath):
            raise KESAgentNotSupported(kes.path)
        opcert, kes_sk = _op_cert_kes_key_check(kes.path, cert)
        return [_mk_praos_leader_credentials(opcert, kes_sk, vrf_sk)]
    if cert is None:
        raise OCertNotSpecified()
    if vrf is None:
        raise VRFKeyNotSpecified()
    raise KESKeyNotSpecified()


def read_bulk(files: ProtocolFilepaths) -> list[ShelleyLeaderCredentials]:
    """The credentials from ``--bulk-credentials-file``: a JSON list of
    ``[opcert, vrf, kes]`` text-envelope triples.

    Haskell: ``readLeaderCredentialsBulk`` (Shelley.hs:236-269). As in Haskell
    the bulk triples are not put through ``opCertKesKeyCheck``; an envelope that
    does not decode is a ``FileError`` located at ``<file>.<index><cert|vrf|kes>``.
    """
    path = files.shelley_bulk_creds_file
    if path is None:
        return []
    try:
        with open(path, "rb") as f:
            content = f.read()
    except OSError as exc:
        raise CredentialsReadError(path, exc) from exc
    try:
        triples = json.loads(content)
        if not isinstance(triples, list) or not all(
            isinstance(t, list) and len(t) == 3 and all(isinstance(e, dict) for e in t)
            for t in triples
        ):
            raise ValueError("expected a list of [cert, vrf, kes] text-envelope triples")
        envelopes = [
            tuple(parse_text_envelope(json.dumps(e)) for e in triple) for triple in triples
        ]
    except (ValueError, TextEnvelopeError) as exc:
        raise EnvelopeParseError(path, str(exc)) from exc

    def parse[A](env: TextEnvelope, loc: str, decode: Callable[[TextEnvelope], A]) -> A:
        try:
            return decode(env)
        except TextEnvelopeError as exc:
            raise FileError(loc, str(exc)) from exc

    creds = []
    for ix, (te_cert, te_vrf, te_kes) in enumerate(envelopes):
        opcert = parse(te_cert, f"{path}.{ix}cert", decode_operational_certificate)
        kes_sk = parse(te_kes, f"{path}.{ix}kes", decode_kes_signing_key)
        vrf_sk = parse(te_vrf, f"{path}.{ix}vrf", decode_vrf_signing_key)
        creds.append(_mk_praos_leader_credentials(opcert, kes_sk, vrf_sk))
    return creds
