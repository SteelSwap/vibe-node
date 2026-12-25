"""The aeson ``FromJSON`` instances of cardano-ledger-core types the genesis payloads use.

The Shelley genesis ``staking``/``extraConfig`` and the Conway genesis
``delegs``/``initialDReps`` carry stake pool parameters, credentials, DReps,
DRep states and delegatees. These decoders mirror the Haskell instances field
by field, in the same order (so the first failing field is the one reported),
with aeson's messages and JSON paths where the 11.2.4 node's behaviour is known:

* ``Credential`` as an object (``FromJSON``) and as a key text
  (``FromJSONKey``, ``parseCredential``):
  vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Credential.hs:159-190.
* ``AccountAddress``: vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Address.hs:231-237.
* ``StakePoolParams``, ``StakePoolRelay``, ``PoolMetadata``, ``BlsKey``:
  vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:345-394,
  502-515, 589-604.
* ``DRep`` (``parseDRep``) and ``DRepState``:
  vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/DRep.hs:142-155, 213-221.
* ``Anchor``: vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs
  (``Anchor`` ``FromJSON``, ``anchorUrl``/``anchorDataHash``).
* ``IPv4``/``IPv6``: cardano-base ``Cardano.Base.IP`` (``readMaybe`` of the text,
  ``"failed to read as IPv4 " ++ show txt``), cardano-base c42ce806
  cardano-base/src/Cardano/Base/IP.hs:63-67, 96-100.

Where aeson's own message could not be checked against the node (``asum``'s
``empty``, iproute's ``Read`` grammar, BLS point validity) the gap is recorded:
"Genesis files: injection payload errors are not checked against the node",
docs/specs/gap-analysis.md.

m7.4.18 (genesis-initial-state) writes these.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable
from typing import Any

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core._iproute import read_ipv4, read_ipv6
from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import DnsName, Network, Port, UnitInterval, Url
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import Credential, KeyHashObj, ScriptHashObj
from vibe.cardano.ledger.core.genesis_json import (
    base16_decode,
    parse_hash,
    parse_hash_key,
    parse_word,
)
from vibe.cardano.ledger.core.keys import KeyHash, ScriptHash, VRFVerKeyHash
from vibe.cardano.ledger.core.state.stake_pool import (
    BlsKey,
    MultiHostName,
    PoolMetadata,
    SingleHostAddr,
    SingleHostName,
    StakePoolParams,
    StakePoolRelay,
)

__all__ = [
    "parse_account_address",
    "parse_anchor",
    "parse_bls_key",
    "parse_credential",
    "parse_credential_key",
    "parse_drep",
    "parse_drep_key",
    "parse_drep_state",
    "parse_ipv4",
    "parse_ipv6",
    "parse_key_hash",
    "parse_key_hash_key",
    "parse_network",
    "parse_pool_metadata",
    "parse_stake_pool_params",
    "parse_stake_pool_relay",
    "parse_vrf_key_hash",
]

_HASH28 = 28
_HASH32 = 32
_BLS_VK_SIZE = 96  # VerKeyDSIGN BLS12381MinSigDSIGN (compressed G2)
_BLS_POP_SIZE = 48  # PossessionProofDSIGN BLS12381MinSigDSIGN (compressed G1)
_WORD16 = parse_word(16)
_WORD64 = parse_word(64)
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def _text(v: object, name: str = "Text") -> str:
    if not isinstance(v, str):
        raise a.JsonParseError(
            f"parsing {name} failed, expected String, but encountered {a._kind(v)}"
        )
    return v


def _list(v: object) -> list[Any]:
    """``parseJSON :: [a]`` (and the ``Set``/``StrictSeq`` instances built on it).

    aeson names it ``"[]"`` in the error (measured: ``parsing [] failed, expected
    Array, but encountered Null``, payloads.json).
    """
    return a.with_array("[]", v)


def _elements[T](v: object, parse: Callable[[object], T]) -> list[T]:
    return [a.element(i, x, parse) for i, x in enumerate(_list(v))]


def _empty() -> a.JsonParseError:
    """``empty`` of aeson's ``Parser`` (the last alternative of an ``asum``)."""
    return a.JsonParseError("empty")


# ---------------------------------------------------------------------------
# Hashes, keys, credentials, networks
# ---------------------------------------------------------------------------


def parse_key_hash(v: object) -> KeyHash:
    """``parseJSON :: KeyHash r`` (newtype over ``Hash ADDRHASH``: ``withText "hash"``)."""
    return KeyHash(parse_hash(_HASH28)(v))


def parse_key_hash_key(text: str) -> KeyHash:
    """``FromJSONKey (KeyHash r)``: ``parseHash`` on the key text."""
    return KeyHash(parse_hash_key(_HASH28)(text))


def parse_vrf_key_hash(v: object) -> VRFVerKeyHash:
    """``parseJSON :: VRFVerKeyHash r`` (newtype over a 32-byte ``Hash``)."""
    return VRFVerKeyHash(parse_hash(_HASH32)(v))


def _hash_from_text_as_hex(text: str, size: int) -> bytes | None:
    """``hashFromTextAsHex``: ``Nothing`` for bad hex or a wrong size."""
    if len(text) % 2 or any(c not in _HEX_DIGITS for c in text):
        return None
    raw = bytes.fromhex(text)
    return raw if len(raw) == size else None


def parse_credential_key(text: str) -> Credential:
    """``parseCredential`` (Credential.hs:173-190): ``keyHash-<hex>`` or ``scriptHash-<hex>``.

    ``T.splitOn "-"`` must give exactly two parts; the hash goes through
    ``hashFromTextAsHex`` (28 bytes), else ``"Invalid hash: " <> show hash``.
    """
    parts = text.split("-")
    if len(parts) == 2 and parts[0] in ("keyHash", "scriptHash"):
        h = _hash_from_text_as_hex(parts[1], _HASH28)
        if h is None:
            raise a.JsonParseError(f"Invalid hash: {a.show_text(parts[1])}")
        return ScriptHashObj(ScriptHash(h)) if parts[0] == "scriptHash" else KeyHashObj(KeyHash(h))
    raise a.JsonParseError(f"Invalid credential: {a.show_text(text)}")


def parse_credential(v: object) -> Credential:
    """``parseJSON :: Credential kr`` (Credential.hs:159-165).

    ``withObject "Credential"`` then ``asum [parser1, parser2]``:
    ``ScriptHashObj <$> (o .: "scriptHash" <|> o .: "script hash")``, then the
    ``KeyHashObj`` pair; when both fail, ``empty``.
    """
    o = a.with_object("Credential", v)
    for keys, mk in (
        (("scriptHash", "script hash"), lambda h: ScriptHashObj(ScriptHash(h))),
        (("keyHash", "key hash"), lambda h: KeyHashObj(KeyHash(h))),
    ):
        for key in keys:
            try:
                return mk(a.field(o, key, parse_hash(_HASH28)))
            except a.JsonParseError:
                continue
    raise _empty()


def parse_network(v: object) -> Network:
    """``parseJSON :: Network``: the generic instance over ``Testnet | Mainnet``.

    All-nullary constructors are string tags (aeson ``allNullaryToStringTag``).
    """
    name = "Cardano.Ledger.BaseTypes.Network"
    if not isinstance(v, str):
        raise a.JsonParseError(
            f"parsing {name} failed, expected String, but encountered {a._kind(v)}"
        )
    if v == "Testnet":
        return Network.TESTNET
    if v == "Mainnet":
        return Network.MAINNET
    raise a.JsonParseError(
        f'parsing {name} failed, expected one of the tags ["Testnet","Mainnet"], but found tag '
        f"{a.show_text(v)}"
    )


def parse_account_address(v: object) -> AccountAddress:
    """``parseJSON :: AccountAddress`` (Address.hs:231-237): ``network``, then ``credential``."""
    o = a.with_object("AccountAddress", v)
    network = a.field(o, "network", parse_network)
    cred = a.field(o, "credential", parse_credential)
    return AccountAddress(int(network), AccountId(cred))


# ---------------------------------------------------------------------------
# Stake pool parameters (Cardano.Ledger.State.StakePool)
# ---------------------------------------------------------------------------


def _port(v: object) -> Port:
    """``parseJSON :: Port`` (newtype over ``Word16``, BaseTypes.hs:700-702)."""
    return Port(_WORD16(v))


def parse_ipv4(v: object) -> ipaddress.IPv4Address:
    """``parseJSON :: IPv4`` (Cardano.Base.IP, IP.hs:63-67): ``readMaybe`` of the text.

    iproute's ``Read`` (:func:`vibe.cardano.ledger.core._iproute.read_ipv4`), not
    Python's address grammar: leading and trailing ``' '`` are allowed, nothing else.
    """
    txt = _text(v, "IPv4")
    ip = read_ipv4(txt)
    if ip is None:
        raise a.JsonParseError(f"failed to read as IPv4 {a.show_text(txt)}")
    return ip


def parse_ipv6(v: object) -> ipaddress.IPv6Address:
    """``parseJSON :: IPv6`` (Cardano.Base.IP, IP.hs:96-100): ``readMaybe`` of the text.

    iproute's ``Read`` (:func:`vibe.cardano.ledger.core._iproute.read_ipv6`): no
    zone index, leading ``' '``, trailing Haskell ``isSpace``, and appar's
    backtracking (``"::1:"`` reads as ``::1``).
    """
    txt = _text(v, "IPv6")
    ip = read_ipv6(txt)
    if ip is None:
        raise a.JsonParseError(f"failed to read as IPv6 {a.show_text(txt)}")
    return ip


def _maybe_field[T](o: dict[str, Any], key: str, parse: Callable[[object], T]) -> T | None:
    """``o .:? key .!= SNothing`` for a ``StrictMaybe`` field (absent or ``null``: ``SNothing``)."""
    return a.field_maybe(o, key, parse)


def _strict_maybe[T](parse: Callable[[object], T]) -> Callable[[object], T | None]:
    """``parseJSON :: StrictMaybe a``: ``null`` is ``SNothing``, anything else ``SJust``."""

    def p(v: object) -> T | None:
        return None if v is None else parse(v)

    return p


def _single_host_addr(v: object) -> SingleHostAddr:
    o = a.with_object("SingleHostAddr", v)
    return SingleHostAddr(
        port=_maybe_field(o, "port", _port),
        ipv4=_maybe_field(o, "IPv4", parse_ipv4),
        ipv6=_maybe_field(o, "IPv6", parse_ipv6),
    )


def _single_host_name(v: object) -> SingleHostName:
    o = a.with_object("SingleHostName", v)
    port = _maybe_field(o, "port", _port)
    return SingleHostName(port=port, dns_name=a.field(o, "dnsName", _dns_name))


def _multi_host_name(v: object) -> MultiHostName:
    o = a.with_object("MultiHostName", v)
    return MultiHostName(dns_name=a.field(o, "dnsName", _dns_name))


def _dns_name(v: object) -> DnsName:
    """``parseJSON :: DnsName``: newtype-derived ``Text``, no length check (BaseTypes.hs:688-690)."""
    return DnsName(_text(v))


def _url(v: object) -> Url:
    """``parseJSON :: Url``: newtype-derived ``Text``, no length check (BaseTypes.hs:675-677)."""
    return Url(_text(v))


def parse_stake_pool_relay(v: object) -> StakePoolRelay:
    """``parseJSON :: StakePoolRelay`` (StakePool.hs:374-394).

    ``asum`` over ``explicitParseField`` of the three keys, in this order; if
    none parses, ``empty``.
    """
    o = a.with_object("StakePoolRelay", v)
    parsers: tuple[tuple[str, Callable[[object], StakePoolRelay]], ...] = (
        ("single host address", _single_host_addr),
        ("single host name", _single_host_name),
        ("multi host name", _multi_host_name),
    )
    for key, parse in parsers:
        try:
            return a.field(o, key, parse)
        except a.JsonParseError:
            continue
    raise _empty()


def _json_base16(v: object) -> bytes:
    """``parseJsonBase16`` (StakePool.hs:352-358): ASCII text, then ``Base16.decode``."""
    txt = _text(v)
    if not txt.isascii():
        raise a.JsonParseError(f"Supplied text contains non-ASCII characters: {a.show_text(txt)}")
    return base16_decode(txt)


def parse_pool_metadata(v: object) -> PoolMetadata:
    """``parseJSON :: PoolMetadata`` (StakePool.hs:345-350): ``url``, then ``hash``."""
    o = a.with_object("PoolMetadata", v)
    url = a.field(o, "url", _url)
    return PoolMetadata(pm_url=url, pm_hash=a.field(o, "hash", _json_base16))


def parse_bls_key(v: object) -> BlsKey:
    """``parseJSON :: BlsKey`` (StakePool.hs:502-515).

    ``B16.decode`` then ``rawDecodeFixedSized``: the size, then the compressed
    point uncompressed and group-checked (G2 for the key, G1 for the proof), the
    point at infinity refused, as the CBOR decoder does
    (:func:`vibe.cardano.ledger.core.state_codec._dec_bls_point`; cardano-crypto-class
    DSIGN/BLS12381/Internal.hs:403-412, 564-577). Measured: payloads.json.
    Pre-Dijkstra genesis files carry ``null``.
    """
    o = a.with_object("BlsKey", v)
    pk_hex = a.field(o, "blsPubKey", _text)
    pop_hex = a.field(o, "blsPossessionProof", _text)
    pk = _bls_point(pk_hex, _BLS_VK_SIZE, "G2")
    if pk is None:
        raise a.JsonParseError("Invalid hex for BlsPubKey")
    pop = _bls_point(pop_hex, _BLS_POP_SIZE, "G1")
    if pop is None:
        raise a.JsonParseError("Invalid hex for PossessionProof")
    return BlsKey(pk, pop)


def _bls_point(text: str, size: int, group: str) -> bytes | None:
    """``rawDecodeFixedSized =<< either (const Nothing) Just (B16.decode hex)``."""
    import pyblst

    raw = _hex_of_size(text, size)
    if raw is None or raw[0] & 0x40:  # the compressed infinity flag
        return None
    element = pyblst.BlstP2Element() if group == "G2" else pyblst.BlstP1Element()
    try:
        element.uncompress(raw)
    except Exception:  # pyblst raises on a bad encoding or a point outside the group
        return None
    return raw


def _hex_of_size(text: str, size: int) -> bytes | None:
    if len(text) % 2 or any(c not in _HEX_DIGITS for c in text):
        return None
    raw = bytes.fromhex(text)
    return raw if len(raw) == size else None


def parse_stake_pool_params(v: object) -> StakePoolParams:
    """``parseJSON :: StakePoolParams era`` (StakePool.hs:589-604), fields in this order.

    ``poolId`` (or the legacy ``publicKey``), ``vrf``, ``blsKey`` (``.:?``),
    ``pledge``, ``cost``, ``margin``, ``accountAddress`` (or the legacy
    ``rewardAccount``), ``owners``, ``relays``, ``metadata`` (``null`` for none).
    """
    o = a.with_object("StakePoolParams", v)
    f = a.field
    pool_id = a.alternative(
        lambda: f(o, "poolId", parse_key_hash), lambda: f(o, "publicKey", parse_key_hash)
    )
    vrf = f(o, "vrf", parse_vrf_key_hash)
    bls = _maybe_field(o, "blsKey", parse_bls_key)
    pledge = f(o, "pledge", Coin.from_json)
    cost = f(o, "cost", Coin.from_json)
    margin = f(o, "margin", UnitInterval.from_json)
    account = a.alternative(
        lambda: f(o, "accountAddress", parse_account_address),
        lambda: f(o, "rewardAccount", parse_account_address),
    )
    owners = f(o, "owners", lambda x: frozenset(_elements(x, parse_key_hash)))
    relays = f(o, "relays", lambda x: tuple(_elements(x, parse_stake_pool_relay)))
    metadata = f(o, "metadata", _strict_maybe(parse_pool_metadata))
    return StakePoolParams(
        spp_id=pool_id,
        spp_vrf=vrf,
        spp_bls_key=bls,
        spp_pledge=pledge,
        spp_cost=cost,
        spp_margin=margin,
        spp_account_address=account,
        spp_owners=owners,
        spp_relays=relays,
        spp_metadata=metadata,
    )


# ---------------------------------------------------------------------------
# DReps (Cardano.Ledger.DRep) and anchors
# ---------------------------------------------------------------------------


def parse_drep_key(text: str) -> Any:
    """``parseDRep`` (DRep.hs:148-155).

    ``T.span (/= '-')`` must give ``"drep"``; the rest is ``-alwaysAbstain``,
    ``-alwaysNoConfidence`` or a single ``-`` and a ``parseCredential`` text.
    """
    from vibe.cardano.ledger.eras.conway.tx_cert import (
        DRepAlwaysAbstain,
        DRepAlwaysNoConfidence,
        DRepKeyHash,
        DRepScriptHash,
    )

    head, _, _ = text.partition("-")
    rest_with_dash = text[len(head) :]
    if head == "drep":
        if rest_with_dash == "-alwaysAbstain":
            return DRepAlwaysAbstain()
        if rest_with_dash == "-alwaysNoConfidence":
            return DRepAlwaysNoConfidence()
        dashes = len(rest_with_dash) - len(rest_with_dash.lstrip("-"))
        if dashes == 1:
            cred = parse_credential_key(rest_with_dash[1:])
            if isinstance(cred, ScriptHashObj):
                return DRepScriptHash(cred.script_hash)
            return DRepKeyHash(cred.key_hash)
    raise a.JsonParseError(f"Invalid DRep: {a.show_text(text)}")


def parse_drep(v: object) -> Any:
    """``parseJSON :: DRep`` = ``withText "DRep" parseDRep`` (DRep.hs:142-143)."""
    return parse_drep_key(_text(v, "DRep"))


def parse_anchor(v: object) -> Any:
    """``parseJSON :: Anchor``: ``withObject "Anchor"``, ``url`` then ``dataHash``.

    The ``url`` is the newtype-derived ``Text`` (no length check in JSON); the
    hash is the 32-byte ``SafeHash``.
    """
    from vibe.cardano.binary.memo_bytes import SafeHash
    from vibe.cardano.ledger.eras.conway.governance.procedures import Anchor

    o = a.with_object("Anchor", v)
    url = a.field(o, "url", _text)
    return Anchor(url=url, data_hash=SafeHash(a.field(o, "dataHash", parse_hash(_HASH32))))


def parse_drep_state(v: object) -> Any:
    """``parseJSON :: DRepState`` (DRep.hs:213-221): ``expiry``, ``anchor`` (``.:?``), ``deposit``.

    The delegators are always empty (``pure mempty``): a genesis DRep state never
    carries delegations.
    """
    from vibe.cardano.ledger.eras.conway.state.vstate import DRepState

    o = a.with_object("DRepState", v)
    expiry = a.field(o, "expiry", _WORD64)
    anchor = _maybe_field(o, "anchor", parse_anchor)
    deposit = a.field(o, "deposit", CompactCoin.from_json)
    return DRepState(
        drep_expiry=expiry, drep_anchor=anchor, drep_deposit=deposit, drep_delegs=frozenset()
    )
