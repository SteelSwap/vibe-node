"""``Cardano.Ledger.Mary.Value``: ``MaryValue``, the value the UTXO rule balances and reports.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9), from
vendor/cardano-ledger/eras/mary/impl/src/Cardano/Ledger/Mary/Value.hs (``V`` below):

* ``data MaryValue = MaryValue !Coin !MultiAsset`` (V:193) and ``newtype MultiAsset =
  MultiAsset (Map PolicyID (Map AssetName Integer))`` (V:163), kept canonical as
  Haskell's ``Semigroup``/``Group`` instances keep it (``canonicalMapUnion`` drops a zero
  quantity and an empty policy, V:174-183): :class:`MaryValue`;
* ``Eq MultiAsset`` is ``pointwise (==)`` over the canonical maps (V:166-167), so two
  canonical values are equal exactly when their maps are;
* ``Val.pointwise`` (V:239-242, ``Data.CanonicalMaps.pointWise``: a key missing on one
  side is its zero): :meth:`MaryValue.pointwise`;
* ``EncCBOR MaryValue`` (V:354-362): the coin alone when the multi-asset map is empty,
  else ``[coin, multiAsset]``; ``EncCBOR MultiAsset`` is the derived ``Map`` encoding
  (``encodeMap``: ascending keys, indefinite above 23 entries from version 2), quantities
  ``encodeInteger``. ``PolicyID`` (a ``ScriptHash``) and ``AssetName`` (a
  ``ShortByteString``) order as their bytes (V:108-115);
* ``from`` of the compact multi-asset representation (V:613-741, the inverse of
  :func:`vibe.cardano.ledger.core.tx_out.compact_multi_asset_rep`), to read the value of
  a ``CompactTxOut`` in the UTxO.

Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.binary.encoder import Encoder, encode_map

__all__ = [
    "MaryValue",
    "burned_multi_assets",
    "minted_multi_assets",
    "multi_asset_of",
    "sum_values",
    "value_of_compact_tx_out",
    "value_of_wire",
]

MultiAssetMap = Mapping[bytes, Mapping[bytes, int]]

_HASH28 = 28


def _canonical(
    ma: Iterable[tuple[bytes, Iterable[tuple[bytes, int]]]],
) -> dict[bytes, dict[bytes, int]]:
    out: dict[bytes, dict[bytes, int]] = {}
    for pid, assets in ma:
        kept = {bytes(n): int(q) for n, q in assets if q != 0}
        if kept:
            out[bytes(pid)] = kept
    return out


def _union_with(
    a: MultiAssetMap, b: MultiAssetMap, op: Callable[[int, int], int]
) -> dict[bytes, dict[bytes, int]]:
    """``canonicalMapUnion (canonicalMapUnion op)``: zero results and empty policies dropped."""
    out: dict[bytes, dict[bytes, int]] = {pid: dict(assets) for pid, assets in a.items()}
    for pid, assets in b.items():
        inner = out.setdefault(pid, {})
        for name, q in assets.items():
            v = op(inner.get(name, 0), q)
            if v == 0:
                inner.pop(name, None)
            else:
                inner[name] = v
        if not inner:
            out.pop(pid)
    return out


@dataclass(frozen=True, slots=True)
class MaryValue:
    """``MaryValue !Coin !MultiAsset`` (V:193), canonical: no zero quantity, no empty policy.

    ``coin`` is the lovelace (an ``Integer`` here, as ``Coin`` is); ``multi_asset`` maps a
    policy id's 28 bytes to its asset names' quantities.
    """

    coin: int
    multi_asset: Mapping[bytes, Mapping[bytes, int]] = field(default_factory=dict)

    @classmethod
    def inject(cls, coin: int) -> MaryValue:
        """``inject c = MaryValue c (MultiAsset Map.empty)`` (V:221)."""
        return cls(int(coin), {})

    @classmethod
    def of(cls, coin: int, ma: MultiAssetMap) -> MaryValue:
        """A canonical value from any multi-asset map (zeros pruned, ``pruneZeroMultiAsset``)."""
        return cls(int(coin), _canonical((p, a.items()) for p, a in ma.items()))

    def __add__(self, other: MaryValue) -> MaryValue:
        """``<>`` (V:203-205): coins added, multi-assets ``canonicalMapUnion (+)``."""
        return MaryValue(
            self.coin + other.coin, _union_with(self.multi_asset, other.multi_asset, int.__add__)
        )

    def __sub__(self, other: MaryValue) -> MaryValue:
        """``<->``: ``x <> invert y`` (``Group``, V:181-183, 207-209)."""
        return MaryValue(
            self.coin - other.coin, _union_with(self.multi_asset, other.multi_asset, int.__sub__)
        )

    def __eq__(self, other: object) -> bool:
        """``Eq MaryValue``: coins equal and ``pointwise (pointwise (==))`` (V:166-167, 195)."""
        if not isinstance(other, MaryValue):
            return NotImplemented
        return self.coin == other.coin and _norm(self.multi_asset) == _norm(other.multi_asset)

    def __hash__(self) -> int:
        return hash(
            (
                self.coin,
                tuple(
                    sorted(
                        (p, tuple(sorted(a.items()))) for p, a in _norm(self.multi_asset).items()
                    )
                ),
            )
        )

    def is_ada_only(self) -> bool:
        """``isAdaOnly (MaryValue _ (MultiAsset m)) = Map.null m`` (V:250-251)."""
        return not _norm(self.multi_asset)

    def pointwise(self, p: Callable[[int, int], bool], other: MaryValue) -> bool:
        """``pointwise p (MaryValue c x) (MaryValue d y) = p c d && pointWise (pointWise p) x y``
        (V:239-242): every key of either side, a missing one counting as zero
        (``Data.CanonicalMaps.pointWise``).
        """
        if not p(self.coin, other.coin):
            return False
        a, b = self.multi_asset, other.multi_asset
        for pid in set(a) | set(b):
            ia, ib = a.get(pid, {}), b.get(pid, {})
            for name in set(ia) | set(ib):
                if not p(ia.get(name, 0), ib.get(name, 0)):
                    return False
        return True

    def enc_cbor(self, e: Encoder) -> None:
        """``EncCBOR MaryValue`` (V:354-362): the coin, or ``[coin, multiAsset]``."""
        ma = _norm(self.multi_asset)
        if not ma:
            e.encode_integer(self.coin)
            return
        e.encode_list_len(2)
        e.encode_integer(self.coin)
        enc_multi_asset(e, ma)


def _norm(ma: MultiAssetMap) -> dict[bytes, dict[bytes, int]]:
    return _canonical((p, a.items()) for p, a in ma.items())


def enc_multi_asset(e: Encoder, ma: MultiAssetMap) -> None:
    """``EncCBOR MultiAsset``: ``Map PolicyID (Map AssetName Integer)`` (V:163-164)."""

    def enc_assets(e: Encoder, assets: Mapping[bytes, int]) -> None:
        encode_map(e, lambda e, n: e.encode_bytes(n), lambda e, q: e.encode_integer(q), assets)

    encode_map(e, lambda e, p: e.encode_bytes(p), enc_assets, ma)


def multi_asset_of(ma: Any) -> dict[bytes, dict[bytes, int]]:
    """The facade's (pycardano fork's) ``MultiAsset`` as a canonical bytes map."""
    if not ma:
        return {}
    return _canonical(
        (bytes(pid), ((bytes(getattr(n, "payload", n)), int(q)) for n, q in assets.items()))
        for pid, assets in ma.items()
    )


def value_of_wire(amount: Any) -> MaryValue:
    """``txOut ^. valueTxOutL`` of a decoded output: its ``amount`` (an ``int`` or a fork ``Value``)."""
    coin = getattr(amount, "coin", amount)
    return MaryValue(int(coin), multi_asset_of(getattr(amount, "multi_asset", None)))


def _from_rep(n: int, rep: bytes) -> dict[bytes, dict[bytes, int]]:
    """``from``'s reading of a ``CompactValueMultiAsset`` rep (V:613-741).

    Region A ``n`` little-endian ``Word64`` quantities, B ``n`` ``Word16`` policy-id offsets,
    C ``n`` ``Word16`` asset-name offsets; the names in region E are placed one after the
    other, so a name's length runs to the next distinct offset (or the end).
    """
    quantities = [int.from_bytes(rep[8 * i : 8 * i + 8], "little") for i in range(n)]
    pid_offs = [int.from_bytes(rep[8 * n + 2 * i : 8 * n + 2 * i + 2], "little") for i in range(n)]
    name_offs = [
        int.from_bytes(rep[10 * n + 2 * i : 10 * n + 2 * i + 2], "little") for i in range(n)
    ]
    distinct = sorted(set(name_offs))
    ends = {
        o: (distinct[k + 1] if k + 1 < len(distinct) else len(rep)) for k, o in enumerate(distinct)
    }
    # Region D (the policy ids) ends where region E starts; a name may be empty, so its
    # offset can equal the next one.
    out: dict[bytes, dict[bytes, int]] = {}
    for q, po, no in zip(quantities, pid_offs, name_offs, strict=True):
        pid = rep[po : po + _HASH28]
        name = rep[no : ends[no]]
        out.setdefault(pid, {})[name] = q
    return _canonical((p, a.items()) for p, a in out.items())


def value_of_compact_tx_out(out: Any) -> MaryValue:
    """``txOut ^. valueTxOutL`` of an in-state ``CompactTxOut`` (``fromCompact`` of its value)."""
    from vibe.cardano.ledger.core.tx_out import compact_value_fields

    coin, n, rep = compact_value_fields(out)
    if n == 0:
        return MaryValue(coin, {})
    return MaryValue(coin, _from_rep(n, rep))


def sum_values(values: Iterable[MaryValue]) -> MaryValue:
    """``fold`` / ``sumAllValue``: ``mempty`` is ``MaryValue 0 mempty``."""
    total = MaryValue(0, {})
    for v in values:
        total = total + v
    return total


def minted_multi_assets(mint: Any) -> dict[bytes, dict[bytes, int]]:
    """``filterMultiAsset (\\_ _ -> (> 0)) mint`` (Mary/UTxO.hs:75)."""
    return {
        p: kept
        for p, a in multi_asset_of(mint).items()
        if (kept := {n: q for n, q in a.items() if q > 0})
    }


def burned_multi_assets(mint: Any) -> dict[bytes, dict[bytes, int]]:
    """``burnedMultiAssets``: ``mapMaybeMultiAsset (\\_ _ v -> if v < 0 then Just (negate v)
    else Nothing)`` of the mint (Mary/UTxO.hs:92-96).
    """
    return {
        p: kept
        for p, a in multi_asset_of(mint).items()
        if (kept := {n: -q for n, q in a.items() if q < 0})
    }
